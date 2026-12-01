"""sync_hist_backfill.py — 历史估值 / 资金流按日期区间回补（东财历史接口，只写 DuckDB）

【01 模块定位】
  层归属：M1 数据层的**历史区间回补工具**（只写 DuckDB + SQLite 镜像，**不写 CSV**）。
  上游依赖（两条独立通道，由 CLI 子命令二选一）：
    - `valuation`     → 东财 `datacenter-web` 的 `RPT_VALUEANALYSIS_DET`
                        （**按交易日分页拉全市场** PE/PB/PS/PCF/市值/换手/振幅）；
    - `capital-flow`  → 东财 `push2his` 的 `fflow/daykline`
                        （**单股全历史**四档净流入 + 占比，取近 `FF_LMT` 条）；
  下游引用：`valuation` / `capital_flow` / `fund_flow_daily` 三表
           → C1/C4 估值闸门、资金流因子（SSM 20-10）。

【02 作用与目的】
  **为什么需要本脚本**：腾讯实时报价（`sync_valuation_tx.py`）只能写「当前」估值，
  无法回填已经过去的交易日；东财 push2 子域封禁后，资金流只剩新浪「当日快照」。
  → 历史日只能靠这两个**历史接口**补。

  **写入规则（本脚本最重要的设计约束）**：
    - **只补库内缺失的 `(symbol, date)`，不覆盖已有行**。
      理由：已有行可能带着 `turnover_rate` / `main_inflow` 等**别的来源才有的列**，
      整行 `REPLACE` 会把这些列**抹成 NULL** —— 这是「补数」而非「重灌」的关键区别。
      实现方式：`INSERT OR REPLACE` 只对**新行**执行（缺失判定在写入前完成）。
    - **写入链路**：DuckDB `INSERT OR REPLACE` → `mirror_rows` 镜像 SQLite
      → `sync_watermark` 推进水位线。
    - **CSV 层已停更**：`valuation` / `capital_flow` 的 CSV 早不再更新，
      **DB 为准**，本脚本**不写 CSV**。

【03 输入 / 输出】
  CLI：
    `python sync_hist_backfill.py valuation    --start 2026-10-26 --end 2026-11-02`
    `python sync_hist_backfill.py capital-flow --start 2026-10-26 --end 2026-11-02`
    `... --limit 20`（只处理前 20 只，调试用）
  输出：DuckDB 三表增量行 + SQLite 镜像 + 日志 `data/tmp/_sync_hist_backfill.log`。
  退出码：恒 0。

【04 关键口径】
  - **`INTERVAL` 由环境变量 `HIST_EM_INTERVAL` 控制（默认 0.2 秒）**：
    每个线程独立节流（`_local.last`），**多线程合计速率 = 线程数 / INTERVAL**
    —— 加线程不等于更安全，反而更容易触发东财限流；
  - **`Retry(total=3, backoff_factor=0.8, status_forcelist=(429,500,502,503,504))`**：
    只对 `GET` 重试；`429` 走 urllib3 内置退避（**比手写循环更规范**）；
  - **`pool_maxsize=8`**：连接池上限，与 `ThreadPoolExecutor` 并发数应匹配；
  - **`throttle()` 用 `threading.local` 记录上次请求时间**：线程隔离节流，
    **不做全局串行化**（多线程下真实 QPS 是 `workers/INTERVAL`）；
  - **`BATCH_ROWS = 20000`**：批量写库的行批大小；
  - **`FF_LMT = 30`**：资金流历史接口单次只取 **30 条**（约 6 周），
    **更早历史补不回来**（接口限制，非本脚本缺陷）；
  - **`_sf(v)`**：`None` / `''` / `'-'` → `None`（东财空值三态）；
  - **`VAL_COLS` 11 列**（含 `total_mv`/`circ_mv`/`turnover_rate`/`pct_chg`/`amplitude`）
    —— 比 CSV 层的 5 列估值更全，**这也是「不覆盖已有行」的原因**；
  - **`CAP_COLS` 9 列 / `FF_COLS` 12 列**：`capital_flow` 是「净流入」口径，
    `fund_flow_daily` 是「金额 + 占比」口径，**两表不是同一口径的两份副本**。

【05 限制与已知缺陷】
  - **`log()` 未加锁**：多线程并发 `open(append)` + `print`，日志行可能交错
    （`sync_val_csv_backfill.py` 同函数**有** `_lock`，本脚本缺）；
  - **`log()` 每次调用都 `LOG_PATH.parent.mkdir`**：重复 `mkdir` 开销（无伤但冗余）；
  - **`INTERVAL` 按线程计**：`workers=5` 时真实 QPS 放大 5 倍，
    文档若按「0.2 秒一次」理解会严重低估限流风险；
  - **`FF_LMT = 30` 的硬限制**：回补窗口超过 30 个交易日时，
    **只能拿到最近 30 条**，且**脚本不会告警**（静默少补）；
  - **「只补缺失」依赖写入前的查库判定**：若查库与写入之间被其他进程插入，
    仍会 `REPLACE` 覆盖（**无事务隔离**，并发运行不安全）；
  - **`sys.path.insert(0, str(BASE))`**：模块内改写导入路径（隐式副作用）；
  - **`mirror_rows` 无异常隔离**：镜像失败会中断已写批次的后续流程
    （DuckDB 已提交行不回滚）；
  - **`LOG_PATH` 落在 `data/tmp/`**：临时目录下的日志可能被清理脚本删除
    （PRM 10-30 要求证据落 `docs/` 或 `data/` 正式位置）。

【06 维护指引】
  - **必修**：`log()` 加 `threading.Lock`（对齐 `sync_val_csv_backfill.py`）。
  - **必修**：`FF_LMT` 不足 30 日时输出告警（当前静默少补）。
  - **必修**：日志改落 `data/logs/`（避免 `tmp` 被清理）。
  - **建议**：`INTERVAL` 改**全局节流**（跨线程共享 `last`），
    或在文档明确「QPS = workers/INTERVAL」。
  - **建议**：写入前的「查库判缺失」与「INSERT」包在同一事务内。
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_rows

EM_DC = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
EM_FFLOW = 'https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get'
LOG_PATH = BASE / 'data' / 'tmp' / '_sync_hist_backfill.log'
INTERVAL = float(os.environ.get('HIST_EM_INTERVAL', '0.2'))
BATCH_ROWS = 20000
FF_LMT = 30

VAL_COLS = ['symbol', 'date', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pcf_ttm',
            'total_mv', 'circ_mv', 'turnover_rate', 'pct_chg', 'amplitude']
CAP_COLS = ['symbol', 'date', 'main_net_inflow', 'main_inflow', 'main_outflow',
            'small_net_inflow', 'mid_net_inflow', 'large_net_inflow',
            'super_large_net_inflow']
FF_COLS = ['symbol', 'date', 'main_amount', 'main_pct', 'super_amount', 'super_pct',
           'big_amount', 'big_pct', 'mid_amount', 'mid_pct', 'sml_amount', 'sml_pct']

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0 Safari/537.36'),
    'Referer': 'https://data.eastmoney.com/',
    'Accept': 'application/json, text/plain, */*',
}

_local = threading.local()


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def session() -> requests.Session:
    s = getattr(_local, 'sess', None)
    if s is None:
        s = requests.Session()
        retry = Retry(total=3, backoff_factor=0.8,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=('GET',))
        s.mount('https://', HTTPAdapter(max_retries=retry, pool_maxsize=8))
        s.headers.update(HEADERS)
        _local.sess = s
        _local.last = 0.0
    return s


def throttle() -> None:
    wait = INTERVAL - (time.time() - getattr(_local, 'last', 0.0))
    if wait > 0:
        time.sleep(wait + random.uniform(0, 0.05))
    _local.last = time.time()


def _sf(v) -> float | None:
    try:
        if v in (None, '', '-'):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_valuation_page(day: str, page: int, page_size: int = 500) -> tuple[list, int, int]:
    """按「交易日」分页拉全市场估值。

    东财该报表支持 TRADE_DATE 过滤：单日全市场 5,500+ 行只需 12 个请求，
    比逐只（5,715 请求）快两个数量级，也几乎不会触发限流。
    返回 (rows, total_pages, total_count)。
    """
    params = {
        'reportName': 'RPT_VALUEANALYSIS_DET',
        'columns': ('SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,PCF_OCF_TTM,'
                    'TOTAL_MARKET_CAP,NOTLIMITED_MARKETCAP_A,CHANGE_RATE'),
        'filter': f"(TRADE_DATE='{day}')",
        'pageNumber': page,
        'pageSize': page_size,
        'sortColumns': 'SECURITY_CODE',
        'sortTypes': 1,
        'source': 'WEB',
        'client': 'WEB',
    }
    throttle()
    resp = session().get(EM_DC, params=params, timeout=20)
    payload = resp.json() or {}
    res = payload.get('result') or {}
    data = res.get('data') or []
    rows = []
    for r in data:
        sym = str(r.get('SECURITY_CODE') or '').strip()
        if not sym:
            continue
        mv = _sf(r.get('TOTAL_MARKET_CAP'))
        circ = _sf(r.get('NOTLIMITED_MARKETCAP_A'))
        rows.append((
            sym, day,
            _sf(r.get('PE_TTM')), _sf(r.get('PB_MRQ')),
            _sf(r.get('PS_TTM')), _sf(r.get('PCF_OCF_TTM')),
            None if mv is None else round(mv / 1e8, 2),
            None if circ is None else round(circ / 1e8, 2),
            None, _sf(r.get('CHANGE_RATE')), None,
        ))
    return rows, int(res.get('pages') or 0), int(res.get('count') or 0)


def trading_days(conn, start: str, end: str) -> list[str]:
    rows = conn.execute(
        'SELECT DISTINCT date FROM bars_1d '
        'WHERE date >= CAST(? AS DATE) AND date <= CAST(? AS DATE) ORDER BY date',
        [start, end],
    ).fetchall()
    return [str(r[0]) for r in rows]


def fetch_capital_flow(symbol: str, start: str, end: str) -> tuple[list, list]:
    mkt = '1' if symbol[0] == '6' else '0'
    params = {
        'secid': f'{mkt}.{symbol}',
        'lmt': FF_LMT,
        'klt': 101,
        'fields1': 'f1,f2,f3,f7',
        'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65',
        'ut': 'b2884a393a59ad64002292a3e90d46a5',
    }
    throttle()
    resp = session().get(EM_FFLOW, params=params, timeout=15)
    payload = resp.json() or {}
    klines = (payload.get('data') or {}).get('klines') or []
    cap_rows, ff_rows = [], []
    for kl in klines:
        p = kl.split(',')
        if len(p) < 11:
            continue
        d = p[0].strip()
        if not d or not (start <= d <= end):
            continue
        main, sml, mid, big, sup = (_sf(p[1]), _sf(p[2]), _sf(p[3]),
                                    _sf(p[4]), _sf(p[5]))
        pmain, psml, pmid, pbig, psup = (_sf(p[6]), _sf(p[7]), _sf(p[8]),
                                         _sf(p[9]), _sf(p[10]))
        cap_rows.append((symbol, d, main, None, None, sml, mid, big, sup))
        ff_rows.append((symbol, d, main, pmain, sup, psup, big, pbig,
                        mid, pmid, sml, psml))
    return cap_rows, ff_rows


def flush(conn, table: str, cols: list[str], rows: list[tuple]) -> int:
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=cols)
    conn.register('_hist_stg', df)
    col_sql = ', '.join(f'"{c}"' for c in cols)
    conn.execute(f'INSERT OR REPLACE INTO "{table}" ({col_sql}) '
                 f'SELECT {col_sql} FROM _hist_stg')
    conn.unregister('_hist_stg')
    mirror_rows(table, cols, rows)
    return len(rows)


def set_watermark(conn, data_type: str, last_date: str, source: str, rows: int) -> None:
    existing = conn.execute(
        'SELECT COUNT(*) FROM sync_watermark WHERE data_type = ?', [data_type]
    ).fetchall()[0][0]
    if existing:
        conn.execute(
            'UPDATE sync_watermark SET last_date = CAST(? AS DATE), source = ?, '
            'rows_written = ?, updated_at = ? WHERE data_type = ?',
            [last_date, source, rows, datetime.now(), data_type],
        )
    else:
        conn.execute(
            'INSERT INTO sync_watermark (data_type, symbol, last_date, source, '
            'rows_written, updated_at) VALUES (?, ?, CAST(? AS DATE), ?, ?, ?)',
            [data_type, '*', last_date, source, rows, datetime.now()],
        )


def load_codes(conn) -> list[str]:
    """沪深在市标的（market IN ('SH','SZ') 且 status=1）。

    北交所（market='BJ'，含 920xxx）与已退市老代码不在 bars_1d / 因子层覆盖范围，
    不参与回补，避免无谓请求和接口报错。
    """
    rows = conn.execute(
        "SELECT symbol FROM securities "
        "WHERE status = 1 AND market IN ('SH','SZ') "
        "AND LENGTH(symbol) = 6 AND symbol GLOB '[0-9]*' "
        "ORDER BY symbol"
    ).fetchall()
    return [r[0] for r in rows]


def load_existing(conn, table: str, start: str, end: str,
                  require_col: str | None = None) -> set[tuple[str, str]]:
    """已存在的 (symbol, date) 集合。

    require_col 非空时只把「该列有值」的行算作已存在：库内有一批旧估值行
    （baostock 来源）只填了 pe/pb，total_mv 全为 NULL，这些行需要用东财数据重写。
    """
    cond = f' AND "{require_col}" IS NOT NULL' if require_col else ''
    rows = conn.execute(
        f'SELECT symbol, date FROM "{table}" '
        f'WHERE date >= CAST(? AS DATE) AND date <= CAST(? AS DATE){cond}',
        [start, end],
    ).fetchall()
    return {(r[0], str(r[1])) for r in rows}


def run_valuation(start: str, end: str, workers: int, limit: int) -> None:
    conn = get_connection()
    days = trading_days(conn, start, end)
    if not days:
        log(f'valuation: bars_1d 在 {start}~{end} 无交易日，退出')
        conn.close()
        return
    allowed = {r[0] for r in conn.execute(
        "SELECT symbol FROM securities WHERE market IN ('SH','SZ')"
    ).fetchall()}
    log(f'valuation: 区间 {start}~{end} 共 {len(days)} 个交易日 {days[0]}~{days[-1]}，'
        f'沪深标的 {len(allowed)} 只')

    total_written = total_skipped = 0
    t0 = time.time()
    for day in days:
        existing = load_existing(conn, 'valuation', day, day, require_col='total_mv')
        buf: list[tuple] = []
        written = skipped = 0
        page, pages = 1, 0
        while True:
            rows, pages, _count = fetch_valuation_page(day, page)
            if not rows:
                break
            for r in rows:
                if r[0] not in allowed:
                    continue
                if (r[0], r[1]) in existing:
                    skipped += 1
                else:
                    buf.append(r)
            if page >= pages:
                break
            page += 1
        if limit:
            buf = buf[:limit]
        written = flush(conn, 'valuation', VAL_COLS, buf)
        total_written += written
        total_skipped += skipped
        log(f'valuation {day}: {pages} 页，写入 {written}，跳过已存在 {skipped}')
    if total_written:
        set_watermark(conn, 'valuation', days[-1], 'eastmoney_hist', total_written)
    log(f'valuation 完成：写入 {total_written}，跳过已存在 {total_skipped}，'
        f'耗时 {time.time() - t0:.0f}s')
    conn.close()


def run_capital_flow(start: str, end: str, workers: int, limit: int) -> None:
    conn = get_connection()
    codes = load_codes(conn)
    if limit:
        codes = codes[:limit]
    have_cap = load_existing(conn, 'capital_flow', start, end)
    have_ff = load_existing(conn, 'fund_flow_daily', start, end)
    conn.close()
    log(f'capital-flow: 区间 {start}~{end}，股票 {len(codes)} 只，'
        f'库内已有 capital_flow {len(have_cap)} / fund_flow_daily {len(have_ff)} 行')

    buf_cap: list[tuple] = []
    buf_ff: list[tuple] = []
    s_cap = s_ff = failed = done = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch_capital_flow, c, start, end): c for c in codes}
        for fut in as_completed(futures):
            done += 1
            try:
                cap_rows, ff_rows = fut.result()
            except Exception:
                failed += 1
                cap_rows, ff_rows = [], []
            for r in cap_rows:
                if (r[0], r[1]) in have_cap:
                    s_cap += 1
                else:
                    buf_cap.append(r)
            for r in ff_rows:
                if (r[0], r[1]) in have_ff:
                    s_ff += 1
                else:
                    buf_ff.append(r)
            if done % 500 == 0:
                log(f'capital-flow: 抓取 {done}/{len(codes)}，待写 cap {len(buf_cap)} '
                    f'ff {len(buf_ff)}（{time.time() - t0:.0f}s）')

    w_cap = w_ff = 0
    if buf_cap or buf_ff:
        conn = get_connection()
        for i in range(0, len(buf_cap), BATCH_ROWS):
            w_cap += flush(conn, 'capital_flow', CAP_COLS, buf_cap[i:i + BATCH_ROWS])
        for i in range(0, len(buf_ff), BATCH_ROWS):
            w_ff += flush(conn, 'fund_flow_daily', FF_COLS, buf_ff[i:i + BATCH_ROWS])
        set_watermark(conn, 'capital_flow', end, 'eastmoney_hist', w_cap)
        set_watermark(conn, 'fund_flow_daily', end, 'eastmoney_hist', w_ff)
        conn.close()
    log(f'capital-flow 完成：capital_flow +{w_cap}（跳过 {s_cap}），'
        f'fund_flow_daily +{w_ff}（跳过 {s_ff}），失败股票 {failed}，'
        f'耗时 {time.time() - t0:.0f}s')


def main() -> int:
    ap = argparse.ArgumentParser(description='历史估值 / 资金流按日期区间回补')
    ap.add_argument('task', choices=['valuation', 'capital-flow'])
    ap.add_argument('--start', required=True, help='起始交易日 YYYY-MM-DD')
    ap.add_argument('--end', required=True, help='结束交易日 YYYY-MM-DD')
    ap.add_argument('--workers', type=int, default=5)
    ap.add_argument('--limit', type=int, default=0, help='只跑前 N 只（调试用）')
    args = ap.parse_args()

    log(f'=== {args.task} 区间 {args.start} ~ {args.end} '
        f'(workers={args.workers}, interval={INTERVAL}s) ===')
    if args.task == 'valuation':
        run_valuation(args.start, args.end, args.workers, args.limit)
    else:
        run_capital_flow(args.start, args.end, args.workers, args.limit)
    return 0


if __name__ == '__main__':
    sys.exit(main())