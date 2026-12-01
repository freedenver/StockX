"""backfill_kline_history.py — 用 baostock 补齐 CSV 层缺失的早期历史 K 线

【01 模块定位】
  层归属：运维回补工具（**只写 CSV 层** `data/csv/a_daily_kline/`，不写库）。
  上游依赖：`data_manager.sources.baostock.BaoStockSource`、
           `data/tmp/hist_gap_codes.json`（由 `find_hist_gap.py` 生成的目标集）。
  下游引用：人工执行；回补完成后由 `sync_to_v3.py` / `backfill_bars_range.py`
           把 CSV 导入 DuckDB。

【02 作用与目的】
  解决「历史起点缺口」：bars_1d 在 2020-01 ~ 2026-09 期间日均只有约
  2,700~3,870 行，而全市场非 BSE 股票约 5,226 只。核查发现 **861 只老股票**
  （已上市于 2020 前）的 CSV 起点是 2021-01-04 或更晚 —— 例如 300010 在
  2009-10-30 上市，但 CSV 从 2021-01-04 才开始。这不是新股，而是历史缺口，
  导致这批股票的**长周期因子（60 日涨幅、年线突破等）无法计算**。

  **为什么用 baostock 而不是腾讯（关键选型依据）**：
    腾讯日 K 只返回 `date/open/close/high/low/volume`，**没有 `amount`（成交额）
    和 `turn`（换手率）**。`bars_1d` 的换手率是选股打分的关键输入，缺列会让
    这批股票的因子全线失效。baostock 的 `query_history_k_data_plus` 一次返回
    `date,open,high,low,close,volume,amount,turn,pctChg`，与 CSV 列一一对应，
    且实测前复权价格与腾讯源一致（300595 2026-10-12 收盘 10.2093 vs 10.208）。

  **目标集怎么来**：
    `data/tmp/hist_gap_codes.json` 由 `find_hist_gap.py` 生成：
    以 baostock `query_stock_basic` 的 `ipoDate` 为准，只保留
    「`ipoDate <= 2020-01-02` 但 CSV 起点 `> 2020-01-02`」的代码，
    从而把**合法新股排除在外**（不浪费 3.5 小时去抓空数据）。

  **做法**：
    对每个目标 CSV，取其已有最早日期 `min_date`，向 baostock 抓
    `[2020-01-01, min_date-1]`，合并后按日期排序重写 CSV。
    baostock 返回的日期就是该股**真实交易日**，故停牌、退市等区间不会误补。
    `state` 文件记录已完成代码，**可反复执行、天然幂等**。

  性能：baostock 是**单会话串行接口**，故用单线程；单只约 4.7s，861 只约 68 分钟。

【03 输入 / 输出】
  CLI：`[--start 2020-01-01] [--limit N] [--dry-run]`
  输入：`hist_gap_codes.json` + 现有 CSV。
  输出：原地重写 CSV（`utf-8-sig`）+ 日志 `data/tmp/_backfill_kline_history.log`
       + 状态 `data/tmp/_backfill_kline_history.state.json`。
  退出码：恒 0（**单只失败不改变退出码**，见 05 节）。

【04 关键口径】
  - **`FLOOR = '2020-01-02'`**：CSV 的**目标起点**，只回补到这一天，不更早；
  - **`end = min_date - 1 天`**：只补「现有最早日期之前」的区间，
    **不覆盖已有行**（已有行可能含估值列 `pe_ttm/pb_mrq/ps_ttm`，回补行这三列留空）；
  - **`turn` 来自 baostock**（腾讯无此列）——这是选 baostock 的唯一原因；
  - **`pe_ttm/pb_mrq/ps_ttm` 一律置空**：baostock 的 K 线接口不返回估值，
    这三列由后续 `sync_valuation_*` 补齐；
  - **去重按 `date` 集合**：`have = {r['date'] ...}`，只插 CSV 里缺的日期；
  - **`fmt()` 的格式规则**：整数去 `.0`，小数保留 4 位再去尾零
    （`f'{f:.4f}'.rstrip('0').rstrip('.')`）—— 与既有 CSV 风格一致；
  - **每 20 只存一次 state**：中途崩溃最多丢 20 只的进度；
  - **`end < start` 直接跳过并标记 done**：CSV 起点已早于 `FLOOR`，无需回补。

【05 限制与已知缺陷】
  - **baostock 会接管 stdout**：`print` 内容在部分终端下不可见，
    故进度**全部写日志文件**，须以日志为准（不是 bug，是接口特性）；
  - **无 `__main__` 保护**：文件末尾直接调用 `main()`（见文件尾部），
    import 本模块即会执行回补 —— **不可被其他脚本 import**；
  - **单线程串行**：861 只约 68 分钟，无法并行（baostock 会话不支持并发）；
  - **CSV 整体重写无原子性**：`write_csv` 直接 `open('w')` 覆盖，
    写到一半崩溃 → CSV 截断损坏（**无临时文件 + rename**）；
  - **失败只计数不重试**：`except Exception` 后 `fail += 1` 并继续，
    失败的代码**不进 state**（下次会重试，这点是对的），但本轮无重试；
  - **`args.start` 与 `FLOOR` 两个起点并存**：`--start` 默认 `2020-01-01`，
    而 `FLOOR` 是 `2020-01-02`，两者相差一天，语义重叠易混淆；
  - **`--limit` 只截断 pending 不截断 dry-run 列表**（dry-run 用 `args.limit or 20`）；
  - **无行数校验**：写入后不核对行数，静默截断不可发现。

【06 维护指引】
  - **必修**：`write_csv` 改为「写 `.tmp` + `os.replace`」原子替换，
    避免中途崩溃损坏 CSV。
  - **必修**：补 `if __name__ == '__main__': sys.exit(main())` 保护。
  - 目标集变更 → 先跑 `find_hist_gap.py` 重生成 `hist_gap_codes.json`。
  - 若 baostock 失效 → 备选 `pytdx`（但需确认能取到 `turn`）。
  - 本脚本属回补工具，回补完成后可归档；不应进入日常流水线。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

from data_manager.schemas import DataType
from data_manager.sources.baostock import BaoStockSource

CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
LOG_PATH = BASE / 'data' / 'tmp' / '_backfill_kline_history.log'
STATE_PATH = BASE / 'data' / 'tmp' / '_backfill_kline_history.state.json'
CODES_PATH = BASE / 'data' / 'tmp' / 'hist_gap_codes.json'

COLS = ['code', 'date', 'open', 'high', 'low', 'close', 'volume', 'amount',
        'turn', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pct_chg']
FLOOR = '2020-01-02'


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def fmt(v) -> str:
    if v is None:
        return ''
    s = str(v).strip()
    if not s or s.lower() == 'nan':
        return ''
    try:
        f = float(s)
    except ValueError:
        return s
    return f'{f:.4f}'.rstrip('0').rstrip('.') if f != int(f) else str(int(f))


def load_state() -> set[str]:
    if STATE_PATH.exists():
        try:
            return set(json.loads(STATE_PATH.read_text(encoding='utf-8')))
        except (json.JSONDecodeError, OSError):
            return set()
    return set()


def save_state(done: set[str]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(sorted(done), ensure_ascii=False), encoding='utf-8')


def read_csv(path: Path) -> list[dict]:
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        return [dict(r) for r in csv.DictReader(f)]


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in COLS})


def build_targets() -> list[tuple[str, str]]:
    codes = json.loads(CODES_PATH.read_text(encoding='utf-8'))
    out = []
    for code in codes:
        path = CSV_DIR / f'{code}.csv'
        if not path.exists():
            continue
        rows = read_csv(path)
        if not rows:
            continue
        out.append((code, min(r.get('date', '') for r in rows)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='用 baostock 补齐 CSV 早期历史 K 线')
    ap.add_argument('--start', default='2020-01-01')
    ap.add_argument('--limit', type=int, default=0, help='只处理前 N 只（调试用）')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    targets = build_targets()
    log(f'目标集 {len(targets)} 只（来自 {CODES_PATH.name}）')
    if args.dry_run:
        for code, md in targets[:args.limit or 20]:
            log(f'  {code} 现有最早日期 {md}')
        return 0

    done = load_state()
    pending = [(c, md) for c, md in targets if c not in done]
    if args.limit:
        pending = pending[:args.limit]
    log(f'已完成 {len(done)} 只，本次待处理 {len(pending)} 只')

    src = BaoStockSource()
    ok = fail = added = 0
    t0 = time.time()
    for i, (code, min_date) in enumerate(pending, 1):
        path = CSV_DIR / f'{code}.csv'
        end = (datetime.strptime(min_date, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
        if end < args.start:
            done.add(code)
            continue
        try:
            df = src.fetch(DataType.A_DAILY_KLINE, code=code,
                           start_date=args.start, end_date=end)
        except Exception as e:
            fail += 1
            log(f'ERR {code}: {e}')
            continue
        if df is None or df.empty:
            done.add(code)
            continue

        new_rows = []
        for _, r in df.iterrows():
            new_rows.append({
                'code': code, 'date': str(r['date']),
                'open': fmt(r.get('open')), 'high': fmt(r.get('high')),
                'low': fmt(r.get('low')), 'close': fmt(r.get('close')),
                'volume': fmt(r.get('volume')), 'amount': fmt(r.get('amount')),
                'turn': fmt(r.get('turn')), 'pe_ttm': '', 'pb_mrq': '', 'ps_ttm': '',
                'pct_chg': fmt(r.get('pct_chg')),
            })

        existing = read_csv(path)
        have = {r.get('date', '') for r in existing}
        new_rows = [r for r in new_rows if r['date'] not in have]
        if not new_rows:
            done.add(code)
            continue

        write_csv(path, sorted(existing + new_rows, key=lambda r: r.get('date', '')))
        added += len(new_rows)
        ok += 1
        done.add(code)

        if ok % 20 == 0:
            save_state(done)
        if i % 20 == 0:
            log(f'{i}/{len(pending)} 成功 {ok} 只 / 补 {added:,} 行，失败 {fail}'
                f'（{time.time() - t0:.0f}s）')

    save_state(done)
    log(f'完成：回补 {ok} 只，新增 {added:,} 行，失败 {fail}，耗时 {time.time() - t0:.0f}s')
    return 0


if __name__ == '__main__':
    sys.exit(main())