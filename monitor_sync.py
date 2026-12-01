"""monitor_sync.py — 轮询数据同步状态，完成后自动核对 bars_1d 完整性

【01 模块定位】
  层归属：运维**旁路监控**工具（只读日志与 DuckDB，不写任何数据）。
  上游依赖：两个被监控脚本的日志与状态文件
           （`_backfill_kline_history.log` / `.state.json`、
            `_run_after_backfill.log`）、`hist_gap_codes.json`、DuckDB。
  下游引用：人工在长任务运行时挂一个窗口观察；核对结论供人工判断是否收工。

【02 作用与目的】
  监控两个长任务，完成后自动做三项核对：
    1. `backfill_kline_history.py` 的进度（baostock 回补 861 只老股票 2020 起的历史）；
    2. `run_after_backfill.py` 的进度（区间回填 bars_1d → 当日 K 线 → 标准流水线）；
    3. DuckDB 各表最新日期与当日行数。

  **完成判定**：两个日志同时出现终态标记
  （`「完成：回补」` + `「全部完成」`）即视为同步完毕，随后自动执行核对：
    A. bars_1d 2020-01-01 ~ 2026-11-02 的逐日行数与日均值，
       **列出低于峰值 80% 水位的日期**（识别残留缺口日）；
    B. 861 只目标股票的历史跨度（`MIN/MAX date`、行数中位数、是否覆盖 2020-01）；
    C. `amount` / `turnover_rate` 非空覆盖率，**按年份切片**，
       确认长周期因子所需字段不再缺失。

  **为什么不复用 `check_sync_full.py`**：
    后者只报各表行数与最新日期，**不回答**「2020–2026 的日均行数是否达到全市场」
    与「这 861 只的 amount/turn 是否补齐」这两个具体问题，故单独实现核对逻辑。

  设计要点：
    - **日志文本匹配判定完成**：靠 `in s` 匹配中文标记，**属脆弱耦合**
      （改一行日志文案即失效，见 05 节）；
    - **DB 打开带重试**：回填/同步脚本会**独占文件锁**，
      `connect()` 重试 8 次 × 20 秒；仍失败返回 `None`，由调用方跳过统计
      （**监控不因锁失败而崩溃**，这是刻意的降级设计）；
    - **三项核对各用一条聚合 SQL**：861 只代码用 `IN (...)` 一次查完
      （而非逐只查询）。

【03 输入 / 输出】
  CLI：`[--interval 900] [--once] [--verify-only]`
  输出：控制台 + 日志 `data/tmp/_monitor_sync.log`（追加写）。
  退出码：见文件尾部（循环模式下按是否完成决定）。

【04 关键口径】
  - **`FLOOR = '2020-01-01'` / `CEIL = '2026-11-02'`**：核对区间**硬编码**；
  - **水位阈值 = `峰值 × 0.8`**：低于该值的日期列为「弱日」
    （峰值取区间内单日最大行数，即全市场满编水平）；
  - **`TABLES` 七张表**：`bars_1d` / `valuation` / `capital_flow` /
    `fund_flow_daily` / `margin` / `block_trade` / `hot_stocks`，
    每张带自己的日期列名（`block_trade` 用 `trade_date`）；
  - **`起点覆盖 2020-01` 的判据是 `r[1] <= '2020-01-05'`**：
    留 4 天缓冲（首个交易日可能是 01-02）；
  - **`state_n = -1` 表示 state 文件损坏**（JSON 解析失败），与「0 只」区分；
  - **`tail_last()` 只读最后 3~5 行**：判定完成只需看尾部标记，无需全量解析。

【05 限制与已知缺陷】
  - **完成判定依赖日志中文文案**（脆弱耦合）：`'完成：回补'` / `'全部完成'`
    是字符串硬匹配，**上游改文案即监控永久显示「未完成」**；
  - **直接 `import duckdb`**（`connect()` 内）——违反 PRM 20-10；
  - **日期硬编码**（`FLOOR` / `CEIL`），跨周期复用需手改；
  - **`verify_codes` 的 SQL 拼 861 个字符串**：
    `','.join("'" + c + "'" for c in codes)` 生成超长 SQL，
    接近 DuckDB 语句长度上限时有风险（应改用临时表或参数化）；
  - **`log()` 同时 print + 追加写文件**：长跑时日志文件无限增长（无轮转）；
  - **`--once` 与 `--verify-only` 的互斥未校验**：两者同时传时行为由代码顺序决定；
  - **`except Exception: log(...)` 在表统计里**：单表失败不影响其余（这点是对的），
    但失败被降级成一行日志，无汇总告警；
  - **无并发/多进程协调**：多个 monitor 同时跑会重复写同一日志文件。

【06 维护指引】
  - **必修**：完成判定改为读**状态文件**（`state.json` 的代码数 +
    流水线的结构化完成标记），禁止依赖日志中文文案。
  - **必修**：改经 `stockx.db` 取连接（去掉裸 `duckdb`）。
  - `FLOOR` / `CEIL` → 提为 CLI 参数（默认取 `MAX(date)` 与 `MIN(date)`）。
  - 本工具是**一次性排障期**的监控器，回补收工后可归档，不必进入日常流水线。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

DB_PATH = BASE / 'data' / 'db' / 'stockx.duckdb'
BACKFILL_LOG = BASE / 'data' / 'tmp' / '_backfill_kline_history.log'
BACKFILL_STATE = BASE / 'data' / 'tmp' / '_backfill_kline_history.state.json'
RUN_LOG = BASE / 'data' / 'tmp' / '_run_after_backfill.log'
CODES_PATH = BASE / 'data' / 'tmp' / 'hist_gap_codes.json'
MON_LOG = BASE / 'data' / 'tmp' / '_monitor_sync.log'

TABLES = [
    ('bars_1d', 'date'), ('valuation', 'date'), ('capital_flow', 'date'),
    ('fund_flow_daily', 'date'), ('margin', 'date'),
    ('block_trade', 'trade_date'), ('hot_stocks', 'date'),
]
FLOOR = '2020-01-01'
CEIL = '2026-11-02'


def log(msg: str) -> None:
    line = f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}'
    print(line, flush=True)
    MON_LOG.parent.mkdir(parents=True, exist_ok=True)
    with MON_LOG.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def tail_last(path: Path, n: int = 3) -> list[str]:
    if not path.exists():
        return []
    lines = path.read_text(encoding='utf-8', errors='ignore').strip().splitlines()
    return lines[-n:]


def connect(read_only: bool = True, retries: int = 8, wait: int = 20):
    """打开 DuckDB。回填/同步脚本会独占文件锁，故此处重试；仍失败则返回 None 由调用方跳过。"""
    import duckdb
    last = None
    for i in range(retries):
        try:
            return duckdb.connect(str(DB_PATH), read_only=read_only)
        except Exception as e:
            last = e
            if i < retries - 1:
                log(f'DB 被其他进程占用，{wait}s 后重试（{i + 1}/{retries}）')
                time.sleep(wait)
    log(f'DB 本轮无法打开，跳过统计：{str(last).splitlines()[0]}')
    return None


def sync_flags() -> tuple[bool, bool]:
    hist_done = any('完成：回补' in s for s in tail_last(BACKFILL_LOG, 5))
    pipe_done = any('全部完成' in s for s in tail_last(RUN_LOG, 5))
    return hist_done, pipe_done


def status_snapshot() -> dict:
    hist_done, pipe_done = sync_flags()
    state_n = 0
    if BACKFILL_STATE.exists():
        try:
            state_n = len(json.loads(BACKFILL_STATE.read_text(encoding='utf-8')))
        except (json.JSONDecodeError, OSError):
            state_n = -1

    log('=' * 78)
    log(f'状态快照 | 历史回补 {"完成" if hist_done else "进行中"}'
        f'（state 已记录 {state_n} 只）| 收尾流水线 {"完成" if pipe_done else "未完成"}')
    for s in tail_last(BACKFILL_LOG, 1):
        log(f'  回补 {s}')
    for s in tail_last(RUN_LOG, 2):
        log(f'  流水 {s}')

    conn = connect()
    latest = {}
    if conn is None:
        log('  各表统计跳过（DB 被占用）')
        return {'hist_done': hist_done, 'pipe_done': pipe_done, 'latest': latest}
    for t, dc in TABLES:
        try:
            mx = conn.execute(f'SELECT MAX({dc}) FROM "{t}"').fetchone()[0]
            n = conn.execute(f'SELECT COUNT(*) FROM "{t}" WHERE {dc}=?', [mx]).fetchone()[0]
            latest[t] = (mx, n)
            log(f'  {t:18s} 最新 {mx} 当日 {n:,} 行')
        except Exception as e:
            log(f'  {t} 查询失败：{e}')
    conn.close()
    return {'hist_done': hist_done, 'pipe_done': pipe_done, 'latest': latest}


def verify_bars(conn) -> None:
    log('-' * 78)
    log(f'核对 A：bars_1d 逐日行数（{FLOOR} ~ {CEIL}）')
    rows = conn.execute(
        'SELECT CAST(date AS VARCHAR) AS d, COUNT(*) AS n FROM bars_1d '
        'WHERE date >= ? AND date <= ? GROUP BY 1 ORDER BY 1', [FLOOR, CEIL]
    ).fetchall()
    if not rows:
        log('  区间内无数据')
        return
    counts = [n for _, n in rows]
    total = sum(counts)
    log(f'  交易日 {len(rows)} 天，总行数 {total:,}，日均 {total / len(rows):,.0f} 行')
    log(f'  单日最少 {min(counts):,} / 最多 {max(counts):,} / 中位 {int(statistics.median(counts)):,}')
    peak = max(counts)
    threshold = peak * 0.8
    weak = [(d, n) for d, n in rows if n < threshold]
    log(f'  低于峰值 80%（{threshold:,.0f} 行）的日期：{len(weak)} 天')
    for d, n in weak[-15:]:
        log(f'    {d} {n:,} 行')
    by_year: dict[str, list[int]] = {}
    for d, n in rows:
        by_year.setdefault(d[:4], []).append(n)
    for y in sorted(by_year):
        v = by_year[y]
        log(f'    {y}: {len(v)} 天，日均 {sum(v) / len(v):,.0f} 行，最低 {min(v):,} 行')


def verify_codes(conn) -> None:
    log('-' * 78)
    codes = json.loads(CODES_PATH.read_text(encoding='utf-8'))
    log(f'核对 B：861 只目标股票的历史跨度（{len(codes)} 只）')
    rows = conn.execute(
        'SELECT symbol, CAST(MIN(date) AS VARCHAR), CAST(MAX(date) AS VARCHAR), COUNT(*), '
        'COUNT(*) FILTER (WHERE amount IS NOT NULL), COUNT(*) FILTER (WHERE turnover_rate IS NOT NULL) '
        'FROM bars_1d WHERE symbol IN ('
        + ','.join("'" + c + "'" for c in codes) + ') GROUP BY symbol'
    ).fetchall()
    log(f'  DB 内有数据的股票 {len(rows)} 只（缺失 {len(codes) - len(rows)} 只）')
    if not rows:
        return
    spans = [r[3] for r in rows]
    log(f'  行数中位 {int(statistics.median(spans)):,}，最少 {min(spans):,}，最多 {max(spans):,}')
    early = [r for r in rows if r[1] <= '2020-01-05']
    log(f'  起点覆盖 2020-01 的股票 {len(early)} 只 / {len(rows)} 只')
    late = sorted([r for r in rows if r[1] > '2020-01-05'], key=lambda r: r[1])
    log(f'  起点仍晚于 2020-01 的股票 {len(late)} 只')
    for r in late[:10]:
        log(f'    {r[0]} 起点 {r[1]} 终点 {r[2]} 行数 {r[3]:,}')
    no_amt = [r for r in rows if r[4] < r[3]]
    no_turn = [r for r in rows if r[5] < r[3]]
    log(f'  amount 有缺行的股票 {len(no_amt)} 只；turnover_rate 有缺行的股票 {len(no_turn)} 只')
    for r in no_amt[:8]:
        log(f'    {r[0]} 行数 {r[3]:,} amount 非空 {r[4]:,}')
    for r in no_turn[:8]:
        log(f'    {r[0]} 行数 {r[3]:,} turnover_rate 非空 {r[5]:,}')


def verify_fields(conn) -> None:
    log('-' * 78)
    log('核对 C：2020–2026 分年 amount / turnover_rate 非空覆盖率（全市场）')
    rows = conn.execute(
        "SELECT CAST(strftime(date, '%Y') AS VARCHAR) AS y, COUNT(*), "
        'COUNT(*) FILTER (WHERE amount IS NOT NULL), '
        'COUNT(*) FILTER (WHERE turnover_rate IS NOT NULL) '
        'FROM bars_1d WHERE date >= ? AND date <= ? GROUP BY 1 ORDER BY 1', [FLOOR, CEIL]
    ).fetchall()
    log(f'  {"年份":<6s}{"行数":>12s}{"amount覆盖":>12s}{"turnover覆盖":>14s}')
    for y, n, a, t in rows:
        log(f'  {y:<6s}{n:>12,}{a / n:>11.1%}{t / n:>13.1%}')


def verify_all() -> bool:
    conn = connect()
    if conn is None:
        log('DB 仍被占用，核对推迟到下一轮')
        return False
    try:
        verify_bars(conn)
        verify_codes(conn)
        verify_fields(conn)
    finally:
        conn.close()
    log('=' * 78)
    log('核对完成，结论见上方 A/B/C 三段')
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description='数据同步状态监控 + bars_1d 完整性核对')
    ap.add_argument('--interval', type=int, default=900, help='轮询间隔秒数，默认 900（15 分钟）')
    ap.add_argument('--once', action='store_true', help='只检查一轮状态，不进入循环')
    ap.add_argument('--verify-only', action='store_true', help='跳过监控，直接核对')
    ap.add_argument('--max-hours', type=float, default=6.0, help='最长监控小时数，默认 6')
    args = ap.parse_args()

    if args.verify_only:
        return 0 if verify_all() else 1

    deadline = time.time() + args.max_hours * 3600
    rounds = 0
    while True:
        rounds += 1
        snap = status_snapshot()
        if snap['hist_done'] and snap['pipe_done']:
            log(f'第 {rounds} 轮：同步已完毕，开始核对')
            if verify_all():
                return 0
            if args.once:
                return 1
        else:
            if args.once:
                log('单轮模式结束（同步尚未完毕）')
                return 0
        if time.time() > deadline:
            log(f'已达最长监控时长 {args.max_hours}h，退出')
            return 1
        log(f'第 {rounds} 轮：继续等待，{args.interval}s 后再查')
        time.sleep(args.interval)


if __name__ == '__main__':
    sys.exit(main())