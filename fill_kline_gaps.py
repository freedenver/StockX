"""fill_kline_gaps.py — 补齐 CSV 层 K 线的历史日期缺口（按日期区间插空）

【01 模块定位】
  层归属：运维回补工具（**只写 CSV 层** `data/csv/a_daily_kline/`，不写库）。
  上游依赖：`sync_kline_tx.py` 的三个函数（`fetch_tx_kline` / `is_bse` / `tx_code`，
           通过临时改写 `sys.argv` 后 import 复用以防其 argparse 抢参数）；
           `data/db/stockx.duckdb` 的 `bars_1d`（取基准集）。
  下游引用：人工执行；回补完成后需 `sync_to_v3.py` 把 CSV 增量导入 DuckDB。

【02 作用与目的】
  解决「区间内日期缺口」：bars_1d 在 2026-10-12 ~ 10-26 长期只有约 3,870 行/日，
  而全市场非 BSE 股票约 5,226 只。原因是这批股票的 CSV 从未被增量脚本覆盖
  （新纳入证券池但未回补历史）。11-02 全量跑过之后才到 5,215 行，
  中间 10-27~10-30 的行数是逐日爬升的残留状态。

  **与 `backfill_kline_history.py` 的分工（易混淆，务必区分）**：
    - 本脚本：补「**中间区间**的日期缺口」（`--start`/`--end` 显式指定，
      目标集 = 基准日有 K 线的全部非 BSE 股票）；
    - 后者：补「**历史起点**之前的缺口」（目标集来自 `hist_gap_codes.json`，
      用 baostock 取 `turn`）。
    两者都写同一批 CSV，**不可同时运行**（否则互相覆盖）。

  **做法**：
    以「`anchor` 日（默认 = `--end`）有 K 线」的股票为基准集，逐只读 CSV
    得到已有日期集合，再向腾讯抓 `[start, end]` 区间的日 K，
    **只把 CSV 里缺的日期插进去**，按日期排序后整体重写。
    腾讯返回的日期就是该股**真实交易日**，所以新上市股票的上市前区间不会误补。

【03 输入 / 输出】
  CLI：`--start <必填> --end <必填> [--anchor D] [--workers 8] [--dry-run]`
  输入：DuckDB `bars_1d`（基准集）+ 现有 CSV + 腾讯日 K 接口。
  输出：原地重写 CSV + 日志 `data/tmp/_fill_kline_gaps.log`。
  退出码：`main()` 恒返回 0（**失败只计数**，见 05 节）。

【04 关键口径】
  - **`missing = [b for b in bars if b[0] not in have and start <= b[0] <= end]`**：
    双重过滤 —— 既排除 CSV 已有日期，又**限定在请求区间内**
    （防腾讯返回区间外的 bar 被误插）；
  - **`pct_chg` 二次重算**：新插入行的 `pct_chg` 先置空，
    合并排序后**遍历全表**用「前一交易日收盘」重算（`prev` 滚动），
    保证插入后涨跌幅仍然连续正确；
  - **`bar_to_row` 的 `volume = lots * 100`**：腾讯返回的是**手**，
    CSV 存的是**股**，故乘 100；
  - **`amount` / `turn` / `pe_ttm` / `pb_mrq` / `ps_ttm` 一律留空**：
    腾讯日 K 无这些列，留空由后续 `sync_valuation_*` / `sync_cap_*` 补齐；
  - **`--anchor` 默认等于 `--end`**：以区间末日有 K 线的股票为基准集
    （若该日数据不全，基准集会偏小 → 漏补）；
  - **`--workers` 默认 8**：线程池并发抓腾讯（网络 IO 密集，线程足够）；
  - **`is_bse()` 排除北交所**：基准集过滤掉 BSE 代码（口径与全项目一致）；
  - **`--dry-run` 只统计缺口行数**，不写任何文件。

【05 限制与已知缺陷】
  - **`sys.argv` 临时改写 hack**：`sys.argv = ['fill_kline_gaps.py']` 再 import
    `sync_kline_tx`，是为了**阻止其 argparse 解析本脚本的 `--start`**
    —— 脆弱写法，一旦 `sync_kline_tx` 改为模块级解析即失效；
  - **直接 `import duckdb`**（`load_base_codes` 内 `duckdb.connect`）：
    **违反 PRM 20-10**（业务模块禁止直连 duckdb，应经 `stockx.db`）；
  - **CSV 整体重写无原子性**：`open('w')` 直接覆盖，中途崩溃 → CSV 损坏；
  - **`--dry-run` 与正式跑各遍历一遍全市场**（两次网络请求，耗时翻倍）；
  - **`_count_gap` 定义在 `main()` 之后**：靠 Python 运行期解析才可用
    （`main()` 内引用它时函数已定义，因 `main()` 只在末尾调用），可读性差；
  - **`fail` 只计数不重试、不落盘清单**：失败代码需人工重新指定区间重跑；
  - **`bar_to_row` 的 `prev_close` 参数恒传 `None`**：参数实际未使用
    （`pct` 计算分支永远走不到），属死代码；
  - **无行数校验**：重写后不核对行数，静默丢行不可发现；
  - **硬编码 `BASE = Path(r'd:/Python/StockX')`**：违反路径集中约定。

【06 维护指引】
  - **必修**：`load_base_codes` 改用 `stockx.db.get_connection(read_only=True)`。
  - **必修**：CSV 重写改为「写 `.tmp` + `os.replace`」原子替换。
  - **必修**：把 `sys.argv` hack 改为在 `sync_kline_tx` 中
    `if __name__ == '__main__'` 内解析参数（根治）。
  - 补完区间后**必须**跑 `sync_to_v3.py`，否则 DuckDB 里仍缺这些行。
  - 与 `backfill_kline_history.py` 的执行顺序：先补起点、再补区间，
    且两者不可并发。
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

import duckdb

_argv = sys.argv
sys.argv = ['fill_kline_gaps.py']
from sync_kline_tx import fetch_tx_kline, is_bse, tx_code
sys.argv = _argv

CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
DB_PATH = BASE / 'data' / 'db' / 'stockx.duckdb'
LOG_PATH = BASE / 'data' / 'tmp' / '_fill_kline_gaps.log'

COLS = ['code', 'date', 'open', 'high', 'low', 'close', 'volume', 'amount',
        'turn', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pct_chg']


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def _sf(v):
    try:
        if v in (None, '', '-'):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def load_base_codes(anchor: str) -> list[str]:
    conn = duckdb.connect(str(DB_PATH), read_only=True)
    rows = conn.execute(
        'SELECT DISTINCT symbol FROM bars_1d WHERE date = CAST(? AS DATE)', [anchor]
    ).fetchall()
    conn.close()
    return [r[0] for r in rows if not is_bse(r[0])]


def read_csv_rows(code: str) -> list[dict]:
    path = CSV_DIR / f'{code}.csv'
    if not path.exists():
        return []
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        return [dict(r) for r in csv.DictReader(f)]


def bar_to_row(code: str, bar: list, prev_close: float | None) -> dict:
    d = bar[0]
    o, c, h, l = (_sf(bar[1]), _sf(bar[2]), _sf(bar[3]), _sf(bar[4]))
    lots = _sf(bar[5]) if len(bar) > 5 else None
    vol = str(int(lots * 100)) if lots else ''
    pct = None
    if prev_close and prev_close > 0 and c:
        pct = round((c - prev_close) / prev_close * 100, 4)
    return {
        'code': code, 'date': d,
        'open': '' if o is None else f'{o:g}',
        'high': '' if h is None else f'{h:g}',
        'low': '' if l is None else f'{l:g}',
        'close': '' if c is None else f'{c:g}',
        'volume': vol, 'amount': '', 'turn': '',
        'pe_ttm': '', 'pb_mrq': '', 'ps_ttm': '',
        'pct_chg': '' if pct is None else f'{pct:g}',
    }


def process_one(code: str, start: str, end: str) -> tuple[str, int, str]:
    rows = read_csv_rows(code)
    have = {r.get('date', '') for r in rows}
    bars = fetch_tx_kline(tx_code(code), start, end)
    if not bars:
        return ('fail', 0, 'no bars')
    missing = [b for b in bars if b[0] not in have and start <= b[0] <= end]
    if not missing:
        return ('ok', 0, f'{len(bars)} bars, no gap')

    new_rows = [bar_to_row(code, b, None) for b in missing]
    merged = sorted(rows + new_rows, key=lambda r: r.get('date', ''))

    new_dates = {r['date'] for r in new_rows}
    prev = None
    for r in merged:
        if r['date'] in new_dates:
            c = _sf(r.get('close'))
            if prev and prev > 0 and c:
                r['pct_chg'] = f'{(c - prev) / prev * 100:.4f}'
        pc = _sf(r.get('close'))
        if pc:
            prev = pc

    path = CSV_DIR / f'{code}.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction='ignore')
        w.writeheader()
        for r in merged:
            w.writerow({k: r.get(k, '') for k in COLS})
    return ('ok', len(missing), ','.join(sorted(new_dates)))


def main() -> int:
    ap = argparse.ArgumentParser(description='补齐 CSV 层 K 线历史日期缺口')
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--anchor', default=None, help='基准集日期，默认取 --end')
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    anchor = args.anchor or args.end

    codes = load_base_codes(anchor)
    log(f'基准集（{anchor} 有 K 线）: {len(codes)} 只；区间 {args.start}~{args.end}；'
        f'workers={args.workers}')

    if args.dry_run:
        gaps = 0
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(_count_gap, c, args.start, args.end): c for c in codes}
            for i, fut in enumerate(as_completed(futs), 1):
                gaps += fut.result()
                if i % 500 == 0:
                    log(f'dry-run {i}/{len(codes)} 累计缺口 {gaps}（{time.time() - t0:.0f}s）')
        log(f'dry-run 完成：总缺口 {gaps} 行')
        return 0

    fixed_codes = fixed_rows = fail = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(process_one, c, args.start, args.end): c for c in codes}
        for i, fut in enumerate(as_completed(futs), 1):
            status, n, detail = fut.result()
            if status == 'fail':
                fail += 1
            elif n:
                fixed_codes += 1
                fixed_rows += n
            if i % 500 == 0:
                log(f'{i}/{len(codes)} 修复 {fixed_codes} 只 / {fixed_rows} 行，'
                    f'失败 {fail}（{time.time() - t0:.0f}s）')
    log(f'完成：修复 {fixed_codes} 只股票，补 {fixed_rows} 行，失败 {fail}，'
        f'耗时 {time.time() - t0:.0f}s')
    return 0


def _count_gap(code: str, start: str, end: str) -> int:
    rows = read_csv_rows(code)
    have = {r.get('date', '') for r in rows}
    bars = fetch_tx_kline(tx_code(code), start, end)
    return len([b for b in bars if b[0] not in have and start <= b[0] <= end])


if __name__ == '__main__':
    sys.exit(main())