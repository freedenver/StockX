"""backfill_bars_range.py — 把 CSV 层指定日期区间的 K 线整段覆盖写入 bars_1d

【01 模块定位】
  层归属：M1 数据层 · 运维补数脚本（CSV → DuckDB 的「区间覆盖」补丁）。
  上游依赖：`sync_to_v3.py`（复用其 `BATCH` / `CSV_DIR` / `_flush` /
           `normalize_date` / `safe_float`）、`stockx/db.py`（`get_connection`）。
  下游引用：`run_after_backfill.py`（回补完成后的第 2 步）。

【02 作用与目的】
  为什么需要单独脚本（核心设计动机）：
    `sync_to_v3.sync_daily_kline` 用「每只股票 DB 里的 `MAX(date)`」做增量水位，
    **只导入 `d > db_max` 的行**。当 CSV 层被回补了历史缺口（`fill_kline_gaps.py`
    的产物）而 DB 里该股已有更晚的日期时，这些历史行会被永久跳过，
    **DB 缺口无法自愈**。
  本脚本按日期区间全量读 CSV，用 `INSERT OR REPLACE` 覆盖写入，
  专门解决这种「CSV 有、DB 无」的历史缺口。日常增量同步仍走 `sync_to_v3`。

  设计要点：
    - **区间双闭**：`args.start <= d <= args.end`，两端都包含；
    - **`--codes-file` 白名单**：只回填缺口清单内的标的，避免全市场重写；
    - **`INSERT OR REPLACE`**：区间内重复运行幂等（同主键覆盖，不重复插入）。

【03 输入 / 输出】
  CLI：`--start`（必填）、`--end`（必填）、`--codes-file`（可选，JSON 代码数组）。
  输入：`data/csv/a_daily_kline/*.csv`（`utf-8-sig`）。
  输出：DuckDB `bars_1d`；日志 `data/tmp/_backfill_bars_range.log`（追加）。
  返回：0 成功。

【04 关键口径】
  - **CSV 列名映射**：`turn` → `turnover_rate`（CSV 用 `turn`，DB 用 `turnover_rate`），
    其余 `open/high/low/close/volume/amount/pct_chg` 同名；
  - **`normalize_date()` 统一日期格式**：兼容 CSV 里 `2026/11/03` 之类的变体；
  - **`safe_float()` 空值 → `None`**（不做零填充，SSM 10-10 精神）；
  - **文件名即代码**：`f.stem` 必须 6 位纯数字，否则跳过（过滤辅助文件）；
  - **分批 `_flush()`**：复用 `sync_to_v3` 的批大小与注册临时表机制。

【05 限制与已知缺陷】
  - **区间外数据完全不管**：`--end` 之后的缺口不会自愈，
    需要另跑一次（或调大 `--end`）。
  - **`keep` 为 `None` 时不限代码**：误传空 `--codes-file`（文件不存在会抛异常）
    或省略参数，即对全市场 5000 只做区间重写，耗时可观。
  - **`codes-file` 读失败无友好提示**：`Path(...).read_text` 直接抛异常。
  - **无进度百分比**：只打印文件总数，长任务中途看不出进度。
  - **无失败计数汇总**：单个 CSV 解析异常被 `try` 吞掉（见文件尾部），
    最终只报总行数，看不出「有几只被跳过」。
  - **日志追加写**：多轮运行日志混在同一文件，需按时间戳人工切分。

【06 维护指引】
  - 若需「自动发现缺口」→ 先跑 `find_hist_gap.py` 产出 codes-file，
    再调本脚本（当前 `run_after_backfill.py` 就是这么串的）。
  - 改动 `sync_to_v3` 的列映射 → 同步本文件 `COLS` 与 04 节。
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

from stockx.db import get_connection
from sync_to_v3 import BATCH, CSV_DIR, _flush, normalize_date, safe_float

COLS = ['symbol', 'date', 'open', 'high', 'low', 'close',
        'volume', 'amount', 'turnover_rate', 'pct_chg']
LOG_PATH = BASE / 'data' / 'tmp' / '_backfill_bars_range.log'


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def main() -> int:
    ap = argparse.ArgumentParser(description='按区间把 CSV K 线覆盖写入 bars_1d')
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--codes-file', default='', help='只处理该 JSON 文件里的股票代码列表')
    args = ap.parse_args()

    keep = None
    if args.codes_file:
        import json
        keep = set(json.loads(Path(args.codes_file).read_text(encoding='utf-8')))

    src_dir = CSV_DIR / 'a_daily_kline'
    files = sorted(src_dir.glob('*.csv'))
    if keep is not None:
        files = [f for f in files if f.stem in keep]
    log(f'区间 {args.start}~{args.end}，CSV 文件 {len(files)} 个')

    conn = get_connection()
    total = 0
    t0 = time.time()
    for i, f in enumerate(files, 1):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        batch = []
        try:
            with f.open('r', encoding='utf-8-sig') as fh:
                for row in csv.DictReader(fh):
                    d = normalize_date(row.get('date', ''))
                    if not d or not (args.start <= d <= args.end):
                        continue
                    batch.append((
                        code, d,
                        safe_float(row.get('open')), safe_float(row.get('high')),
                        safe_float(row.get('low')), safe_float(row.get('close')),
                        safe_float(row.get('volume')), safe_float(row.get('amount')),
                        safe_float(row.get('turn')), safe_float(row.get('pct_chg')),
                    ))
                    if len(batch) >= BATCH:
                        total += _flush(conn, 'bars_1d', COLS, batch)
                        batch.clear()
                total += _flush(conn, 'bars_1d', COLS, batch)
        except Exception as e:
            log(f'ERR {code}: {e}')
        if i % 1000 == 0:
            log(f'{i}/{len(files)}，累计写入 {total:,d} 行（{time.time() - t0:.0f}s）')

    log(f'完成：写入 {total:,d} 行，耗时 {time.time() - t0:.0f}s')
    conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())