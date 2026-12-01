"""_repair_aux_tables.py — 四张辅助表一次性修复（block_trade / holder_number / lockup_expiry / hsgt_flow）

【01 模块定位】
  层归属：M1 数据层的**一次性修复工具**（运维目录 `scripts/`，`_` 前缀为历史遗留命名）。
  上游依赖：`stockx.db.get_connection` / `SQLITE_PATH`、
  `stockx.sqlite_mirror.mirror_rows`、东财 `datacenter-web.eastmoney.com`、
  新浪指数 `CN_MarketData.getKLineData`。
  落点：DuckDB 四张表 + SQLite 镜像 + `sync_watermark` 水位登记。

  写入链路（模块头原文）：
  东财/新浪 → DataFrame → DuckDB（整表替换或 INSERT）→ sqlite_mirror → sync_watermark

【02 作用与目的】
  **体检结论（2026-11-03）** —— 本脚本的存在理由，逐表修复上游字段错位：

  1. **`block_trade`**：表内 `volume/amount` 实际存的是「成交价 / 收盘价」，
     真实成交量与成交额从未入库；最新数据只到 2026-10-23。
     → 全量重拉 `RPT_DATA_BLOCKTRADE`：`volume=DEAL_VOLUME`（股）、
     `amount=DEAL_AMT`（元）。东财该接口最早 2000-08-29、共 684,610 行，
     与库内起始日期一致，**整表替换不丢历史**。
  2. **`holder_number`**：除 `holder_count` 外全部为 NULL ——
     旧同步读的是已废弃列 `AVG_FREE_SHARES`。
     → 全量重拉 `RPT_HOLDERNUMLATEST`：`change_num=HOLDER_NUM_CHANGE`、
     `change_ratio=HOLDER_NUM_RATIO`、`avg_shares=AVG_HOLD_NUM`。
  3. **`lockup_expiry`**：`unlock_type` 恒为空串 ——
     旧同步读的是已废弃列 `LIMITED_STOCK_TYPE`。
     → 全量重拉 `RPT_LIFT_STAGE`：`unlock_type=FREE_SHARES_TYPE`、
     `unlock_ratio=FREE_RATIO`。
  4. **`hsgt_flow`**：`hs300` 列存的其实是**上证指数收盘价**
     （2026-09-28 校验 3823.62 = sh000001 收盘，同期沪深300 为 4340），
     `hs300_change` 为上证涨跌幅；**北向流量字段自 2024-08 起上游断供，无法补齐**。
     → **沿用既有口径**，用新浪 `sh000001` 把 `hs300 / hs300_change` 补到最新交易日。

  两个 `block_trade` 子命令分工：
    - `--fetch`：**只抓取**，分页 JSON 落盘 `data/tmp/repair_block_trade/p*.json`，
      状态存 `_state.json`（`next_page / pages / total_count`）→ **断点续跑**；
    - `--build`：**只入库**，读全部分页文件 → 校验行数 → 事务整表替换。

【03 输入 / 输出】
  CLI：
    `python scripts/_repair_aux_tables.py block-trade --fetch [--max-pages N]`
    `python scripts/_repair_aux_tables.py block-trade --build`
    `python scripts/_repair_aux_tables.py holder-number | lockup-expiry | hsgt-flow | all`
  输入：东财分页接口、新浪指数 K 线、已落盘的分页 JSON。
  输出：日志 `data/tmp/_repair_aux_tables.log`（**追加写**）+ DuckDB + SQLite 镜像
        + `sync_watermark` 水位。
  退出码：`main()` 恒返回 `0`；行数校验失败/无分页文件时 `raise SystemExit`（非 0）。

【04 关键口径】
  - **`EM_MIN_INTERVAL` / `EM_PAGE_SIZE` 取环境变量**（默认 1.0s / 1000 行）：
    可运行时调节，**`page_size=1000` 远大于其它同步脚本的 50**
    （这也是本脚本能整表重拉 68 万行的原因）；
  - **`em_page()` 三重保护**：`throttle()` 限流 + `Retry(total=4, backoff_factor=1.5)`
    适配器 + **应用层 3 次重试**（`2 + attempt*2` 秒退避）；
    **失败最终 `raise RuntimeError`**（不静默返回空，优于其它同步脚本）；
  - **分页真翻页**：`em_page` 返回 `(data, count, pages)`，
    调用方按 `pages` 循环至末页 —— **这是本项目唯一正确翻页的实现**；
  - **`block_trade` 行数校验**：`build` 时 `len(df) != state['total_count']`
    即 `raise SystemExit` **中止写入**（防止半截数据覆盖整表）；
  - **`seq` 由 `groupby(['symbol','trade_date']).cumcount()` 生成**：
    解决同股同日多笔大宗交易的**主键去重**问题；
  - **`replace_duck_table` 事务整表替换**：`BEGIN` → `DELETE` → `INSERT` → `COMMIT`，
    **失败即回滚**（不残留空表）；
  - **`mirror_chunked` 分块镜像**：`MIRROR_CHUNK = 20000` 行/批，避免大表一次性
    写 SQLite 撑爆内存；
  - **`upsert_watermark`**：先 `UPDATE`，未命中再 `INSERT ... WHERE NOT EXISTS`
    —— 保证 `(data_type, symbol='*')` **唯一一行水位**；
  - **`hsgt_flow` 增量补齐**：`d <= max_d` 或 `d in existing` 则只更新 `prev` 不写；
    `hs300_change = (close/prev - 1) * 100`，**`prev` 为 0 时写 `None`**；
  - **`fetch_index_closes`**：`scale=240`（日线）、`datalen=60`（近 60 个交易日）。

【05 限制与已知缺陷】
  - **`hsgt_flow` 的字段语义仍错**：`hs300` 列存的**依旧是上证指数**，
    只是「把错误口径补齐到最新」—— **列名与内容不符的问题被继承而非修复**；
    北向流量字段自 2024-08 断供后**永久缺失**，无替代数据源；
  - **`cmd_hsgt_flow` 的 `prev` 初始化依赖 `last_hs300`**：若库内 `hs300` 为 `None`
    则 `float(closes[days[0]])` 兜底，**首个新增行的涨跌幅口径会与历史不一致**；
  - **`lockup_expiry` / `holder_number` 为全量重拉**：无 `--limit` / `--codes`，
    **每次运行都覆盖全表**，`EM_MIN_INTERVAL=1.0` 下耗时较长；
  - **`cmd_block_trade_build` 的 `state['total_count']` 依赖 fetch 阶段写入**：
    若 `_state.json` 丢失或 `total_count=0`，**行数校验被跳过**（`if expected and ...`），
    整表替换在无校验下执行；
  - **`_save_bt_state` 非原子写**（`write_text` 直接覆写）：进程中断可能留半截 JSON，
    下次 `_load_bt_state` 的 `json.loads` 会抛异常（**未捕获**）；
  - **`BT_RAW_DIR` / `LOG_PATH` 落在 `data/tmp/`**：`tmp` 目录按 PRM 10-30 属临时区，
    但分页 JSON 是**断点续跑的必要状态**（生命周期跨越多次运行），
    **与「临时文件即时清除」规则存在张力**；
  - **`replace_duck_table` 的 `BEGIN TRANSACTION` 在 DuckDB 中显式开启**：
    若 `INSERT` 抛异常，**`COMMIT` 不会执行**，连接若不复用会留下未提交事务
    （`with get_connection()` 的上下文管理器需确认有回滚语义）；
  - **`cmd_lockup_expiry` / `cmd_holder_number` 无断点**：中断需全量重来；
  - **`main()` 的 `all` 分支**：`block_trade` 有分页文件则**跳过 fetch 直接 build**，
    但若分页文件是**旧版本残留**（字段口径已变），会**用旧数据覆盖新表**。

【06 维护指引】
  - **参考价值**：本脚本是 `scripts/` 下**工程质量最高的样本** ——
    `main()` + `argparse` + 真翻页 + 应用层重试 + 行数校验 + 事务整表替换 +
    分块镜像 + 水位登记，**其余同步脚本宜向此对齐**。
  - **必修**：`hsgt_flow` 的 `hs300` 列**改名为 `index_close` 或新增正确沪深300 数据源**，
    消除「列名即错误」的语义陷阱（当前仅靠本模块文档记录，下游易误用）。
  - **必修**：`_save_bt_state` 改**原子写**（临时文件 + `os.replace`），
    并给 `_load_bt_state` 的 `json.loads` 加异常兜底。
  - **必修**：`block_trade build` 在 `total_count=0` 时**也要做基本校验**
    （如非空、日期范围合理），不能因状态缺失就跳过校验。
  - **建议**：`all` 分支增加「分页文件版本标记」（写入 `_state.json` 的
    `schema_version`），避免旧残留覆盖新表。
  - **建议**：`data/tmp/` 下需长期保留的分页文件迁到 `data/repair/`，
    并在 `docs/architecture.md` 登记表说明其生命周期。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from stockx.db import SQLITE_PATH, get_connection
from stockx.sqlite_mirror import mirror_rows

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_PATH = BASE_DIR / 'data' / 'tmp' / '_repair_aux_tables.log'
BT_RAW_DIR = BASE_DIR / 'data' / 'tmp' / 'repair_block_trade'

EM_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
EM_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'),
    'Referer': 'https://data.eastmoney.com/',
    'Accept': 'application/json, text/plain, */*',
}
EM_BASE = {'source': 'WEB', 'client': 'WEB', 'v': '0.1.0.1'}

SINA_INDEX_URL = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                  'CN_MarketData.getKLineData')

EM_MIN_INTERVAL = float(os.environ.get('EM_MIN_INTERVAL', '1.0'))
EM_PAGE_SIZE = int(os.environ.get('EM_PAGE_SIZE', '1000'))
MIRROR_CHUNK = 20000

_LAST_CALL = 0.0
_SESSION: requests.Session | None = None


# ============================================================================
# 基础设施
# ============================================================================
def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as fh:
            fh.write(line + '\n')
    except OSError:
        pass


def session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        s = requests.Session()
        retry = Retry(total=4, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=('GET',))
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        s.mount('https://', adapter)
        s.mount('http://', adapter)
        s.headers.update(EM_HEADERS)
        _SESSION = s
    return _SESSION


def throttle() -> None:
    global _LAST_CALL
    wait = EM_MIN_INTERVAL + random.uniform(0.0, 0.3) - (time.time() - _LAST_CALL)
    if wait > 0:
        time.sleep(wait)
    _LAST_CALL = time.time()


def _sf(v) -> float | None:
    if v is None or v == '' or v == '-':
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _si(v) -> int | None:
    f = _sf(v)
    return None if f is None else int(f)


def em_page(report: str, page: int, page_size: int, sort_columns: str,
            sort_types: str, filter_str: str = '') -> tuple[list[dict], int, int]:
    params = {
        **EM_BASE, 'reportName': report, 'columns': 'ALL',
        'pageNumber': str(page), 'pageSize': str(page_size),
        'sortColumns': sort_columns, 'sortTypes': sort_types, 'filter': filter_str,
    }
    last_err: Exception | None = None
    for attempt in range(3):
        throttle()
        try:
            r = session().get(EM_URL, params=params, timeout=25)
            r.raise_for_status()
            body = r.json()
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            log(f'  ! {report} p{page} 请求失败({attempt + 1}/3): {exc}')
            time.sleep(2 + attempt * 2)
            continue
        if not body.get('success', True) and body.get('code') not in (0, None):
            last_err = RuntimeError(f'API code={body.get("code")} message={body.get("message")}')
            log(f'  ! {report} p{page} 返回错误: {last_err}')
            time.sleep(2 + attempt * 2)
            continue
        res = body.get('result') or {}
        return (res.get('data') or [], int(res.get('count') or 0), int(res.get('pages') or 0))
    raise RuntimeError(f'{report} p{page} 抓取失败: {last_err}')


def upsert_watermark(conn, data_type: str, last_date, source: str, rows: int) -> None:
    now = datetime.now()
    conn.execute(
        'UPDATE sync_watermark SET last_date=?, source=?, rows_written=?, updated_at=? '
        "WHERE data_type=? AND symbol='*'",
        (last_date, source, rows, now, data_type))
    conn.execute(
        'INSERT INTO sync_watermark (data_type,symbol,last_date,source,rows_written,updated_at) '
        "SELECT ?, '*', ?, ?, ?, ? WHERE NOT EXISTS "
        "(SELECT 1 FROM sync_watermark WHERE data_type=? AND symbol='*')",
        (data_type, last_date, source, rows, now, data_type))


def replace_duck_table(conn, table: str, df: pd.DataFrame, select_sql: str) -> None:
    conn.execute('BEGIN TRANSACTION')
    conn.execute(f'DELETE FROM {table}')
    conn.register('_stg_new', df)
    conn.execute(f'INSERT INTO {table} {select_sql}')
    conn.execute('COMMIT')


def truncate_sqlite(table: str) -> None:
    con = sqlite3.connect(str(SQLITE_PATH), timeout=60)
    try:
        con.execute(f'DELETE FROM "{table}"')
        con.commit()
    finally:
        con.close()


def mirror_chunked(table: str, columns: list[str], rows: list[tuple]) -> int:
    total = 0
    for i in range(0, len(rows), MIRROR_CHUNK):
        total += mirror_rows(table, columns, rows[i:i + MIRROR_CHUNK], quiet=True)
    return total


# ============================================================================
# 1. block_trade
# ============================================================================
BT_STATE = BT_RAW_DIR / '_state.json'


def _load_bt_state() -> dict:
    if BT_STATE.exists():
        return json.loads(BT_STATE.read_text(encoding='utf-8'))
    return {'next_page': 1, 'pages': 0, 'total_count': 0}


def _save_bt_state(state: dict) -> None:
    BT_STATE.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')


def cmd_block_trade_fetch(max_pages: int = 0) -> None:
    BT_RAW_DIR.mkdir(parents=True, exist_ok=True)
    state = _load_bt_state()
    page = int(state.get('next_page') or 1)
    pages = int(state.get('pages') or 0)
    start = page
    log(f'block_trade fetch: 从 p{page} 开始（已抓 {len(list(BT_RAW_DIR.glob("p*.json")))} 页, '
        f'total_count={state.get("total_count")}, pages={pages}）')
    while True:
        if pages and page > pages:
            log(f'block_trade fetch: 全部 {pages} 页已完成')
            break
        if max_pages and page - start >= max_pages:
            log(f'block_trade fetch: 达到 max_pages={max_pages}，暂停在 p{page}')
            break
        data, count, total_pages = em_page('RPT_DATA_BLOCKTRADE', page, EM_PAGE_SIZE,
                                           'TRADE_DATE', '1')
        if not data:
            log(f'block_trade fetch: p{page} 返回空，视为结束')
            break
        rows = []
        for r in data:
            code = str(r.get('SECURITY_CODE') or '').strip()
            td = str(r.get('TRADE_DATE') or '')[:10]
            if not code or not td:
                continue
            rows.append([code, td, _sf(r.get('DEAL_VOLUME')), _sf(r.get('DEAL_AMT'))])
        (BT_RAW_DIR / f'p{page:05d}.json').write_text(
            json.dumps(rows, ensure_ascii=False), encoding='utf-8')
        state.update(next_page=page + 1, pages=total_pages, total_count=count)
        _save_bt_state(state)
        if page % 25 == 0 or page == 1:
            log(f'block_trade fetch: p{page}/{total_pages} rows+={len(rows)} '
                f'count={count}')
        page += 1


def cmd_block_trade_build() -> None:
    files = sorted(BT_RAW_DIR.glob('p*.json'))
    if not files:
        raise SystemExit('block_trade build: 没有抓到任何分页文件，请先 --fetch')
    state = _load_bt_state()
    rows: list[list] = []
    for f in files:
        rows.extend(json.loads(f.read_text(encoding='utf-8')))
    df = pd.DataFrame(rows, columns=['symbol', 'trade_date', 'volume', 'amount'])
    df['volume'] = pd.to_numeric(df['volume'], errors='coerce')
    df['amount'] = pd.to_numeric(df['amount'], errors='coerce')
    df = df.dropna(subset=['symbol', 'trade_date'])
    df['seq'] = df.groupby(['symbol', 'trade_date'], sort=False).cumcount()

    expected = int(state.get('total_count') or 0)
    log(f'block_trade build: {len(files)} 页 / {len(df)} 行（API count={expected}）')
    if expected and len(df) != expected:
        raise SystemExit(f'block_trade build: 行数校验失败 {len(df)} != {expected}，中止写入')

    min_d, max_d = df['trade_date'].min(), df['trade_date'].max()
    n_dup = int(df.duplicated(['symbol', 'trade_date', 'seq']).sum())
    log(f'block_trade build: 日期 {min_d} ~ {max_d}，主键重复 {n_dup}')

    with get_connection() as conn:
        replace_duck_table(
            conn, 'block_trade', df[['symbol', 'trade_date', 'seq', 'volume', 'amount']],
            '(symbol, trade_date, seq, volume, amount) SELECT symbol, CAST(trade_date AS DATE), '
            'CAST(seq AS INTEGER), CAST(volume AS DOUBLE), CAST(amount AS DOUBLE) FROM _stg_new')
        conn.unregister('_stg_new')
        n = conn.execute('SELECT COUNT(*) FROM block_trade').fetchone()[0]
        log(f'block_trade build: DuckDB 写入完成 {n} 行')
        upsert_watermark(conn, 'block_trade', max_d, 'eastmoney_repair', n)

    truncate_sqlite('block_trade')
    out_rows = list(df[['symbol', 'trade_date', 'seq', 'volume', 'amount']]
                    .itertuples(index=False, name=None))
    mirrored = mirror_chunked('block_trade',
                              ['symbol', 'trade_date', 'seq', 'volume', 'amount'], out_rows)
    log(f'block_trade build: SQLite 镜像 {mirrored} 行')


# ============================================================================
# 2. holder_number
# ============================================================================
def cmd_holder_number() -> None:
    rows: list[tuple] = []
    page, pages, expected = 1, 0, 0
    while True:
        data, count, total_pages = em_page('RPT_HOLDERNUMLATEST', page, EM_PAGE_SIZE,
                                           'END_DATE', '-1')
        if page == 1:
            expected, pages = count, total_pages
            log(f'holder_number: API count={count} pages={total_pages}')
        if not data:
            break
        for r in data:
            code = str(r.get('SECURITY_CODE') or '').strip()
            rd = str(r.get('END_DATE') or '')[:10]
            if not code or not rd:
                continue
            rows.append((code, rd, _si(r.get('HOLDER_NUM')), _si(r.get('HOLDER_NUM_CHANGE')),
                         _sf(r.get('HOLDER_NUM_RATIO')), _sf(r.get('AVG_HOLD_NUM'))))
        if page >= total_pages:
            break
        page += 1

    df = pd.DataFrame(rows, columns=['symbol', 'report_date', 'holder_count',
                                     'change_num', 'change_ratio', 'avg_shares'])
    df = df.drop_duplicates(subset=['symbol', 'report_date'], keep='first')
    log(f'holder_number: 抓取 {len(rows)} 行 → 去重后 {len(df)} 行（API count={expected}）')
    if expected and len(df) < expected:
        log(f'  ! 去重后少于 API count（{expected - len(df)} 行重复/缺日期），继续写入')
    filled = int(df['avg_shares'].notna().sum())
    log(f'holder_number: avg_shares 非空 {filled}/{len(df)}，'
        f'change_ratio 非空 {int(df["change_ratio"].notna().sum())}/{len(df)}')

    max_d = df['report_date'].max()
    with get_connection() as conn:
        conn.register('_stg_new', df)
        conn.execute(
            'INSERT OR REPLACE INTO holder_number '
            '(symbol, report_date, holder_count, change_num, change_ratio, avg_shares) '
            'SELECT symbol, CAST(report_date AS DATE), CAST(holder_count AS BIGINT), '
            'CAST(change_num AS BIGINT), CAST(change_ratio AS DOUBLE), '
            'CAST(avg_shares AS DOUBLE) FROM _stg_new')
        conn.unregister('_stg_new')
        n = conn.execute('SELECT COUNT(*) FROM holder_number').fetchone()[0]
        log(f'holder_number: DuckDB 写入完成，表内共 {n} 行')
        upsert_watermark(conn, 'holder_number', max_d, 'eastmoney_repair', n)

    mirrored = mirror_chunked('holder_number',
                              ['symbol', 'report_date', 'holder_count', 'change_num',
                               'change_ratio', 'avg_shares'],
                              list(df.itertuples(index=False, name=None)))
    log(f'holder_number: SQLite 镜像 {mirrored} 行')


# ============================================================================
# 3. lockup_expiry
# ============================================================================
def cmd_lockup_expiry() -> None:
    rows: list[tuple] = []
    page, pages, expected = 1, 0, 0
    while True:
        data, count, total_pages = em_page('RPT_LIFT_STAGE', page, EM_PAGE_SIZE,
                                           'FREE_DATE', '-1')
        if page == 1:
            expected, pages = count, total_pages
            log(f'lockup_expiry: API count={count} pages={total_pages}')
        if not data:
            break
        for r in data:
            code = str(r.get('SECURITY_CODE') or '').strip()
            fd = str(r.get('FREE_DATE') or '')[:10]
            if not code or not fd:
                continue
            rows.append((code, fd, str(r.get('FREE_SHARES_TYPE') or '').strip(),
                         _sf(r.get('FREE_RATIO')), 'eastmoney'))
        if page >= total_pages:
            break
        page += 1

    df = pd.DataFrame(rows, columns=['symbol', 'unlock_date', 'unlock_type',
                                     'unlock_ratio', 'source'])
    df = df.drop_duplicates(subset=['symbol', 'unlock_date', 'unlock_type', 'source'],
                            keep='first')
    log(f'lockup_expiry: 抓取 {len(rows)} 行 → 去重后 {len(df)} 行（API count={expected}）')
    typed = int((df['unlock_type'] != '').sum())
    log(f'lockup_expiry: 有解禁类型 {typed}/{len(df)}，ratio 非空 '
        f'{int(df["unlock_ratio"].notna().sum())}/{len(df)}')
    max_d = df['unlock_date'].max()

    with get_connection() as conn:
        replace_duck_table(
            conn, 'lockup_expiry', df,
            '(symbol, unlock_date, unlock_type, unlock_ratio, source) '
            'SELECT symbol, CAST(unlock_date AS DATE), unlock_type, '
            'CAST(unlock_ratio AS DOUBLE), source FROM _stg_new')
        conn.unregister('_stg_new')
        n = conn.execute('SELECT COUNT(*) FROM lockup_expiry').fetchone()[0]
        log(f'lockup_expiry: DuckDB 整表替换完成，共 {n} 行')
        upsert_watermark(conn, 'lockup_expiry', max_d, 'eastmoney_repair', n)

    truncate_sqlite('lockup_expiry')
    mirrored = mirror_chunked('lockup_expiry',
                              ['symbol', 'unlock_date', 'unlock_type', 'unlock_ratio', 'source'],
                              list(df.itertuples(index=False, name=None)))
    log(f'lockup_expiry: SQLite 镜像 {mirrored} 行')


# ============================================================================
# 4. hsgt_flow（仅补 hs300 / hs300_change）
# ============================================================================
def fetch_index_closes(symbol: str = 'sh000001', datalen: int = 60) -> dict[str, float]:
    params = {'symbol': symbol, 'scale': '240', 'ma': 'no', 'datalen': str(datalen)}
    r = session().get(SINA_INDEX_URL, params=params, timeout=20)
    r.raise_for_status()
    text = r.text.strip()
    if not text or text in ('null', '[]'):
        raise RuntimeError(f'新浪 {symbol} 返回空')
    payload = json.loads(text)
    out: dict[str, float] = {}
    for bar in payload:
        day = str(bar.get('day') or '')[:10]
        close = _sf(bar.get('close'))
        if day and close:
            out[day] = close
    return out


def cmd_hsgt_flow() -> None:
    with get_connection(read_only=True) as conn:
        max_d = conn.execute('SELECT MAX(date) FROM hsgt_flow').fetchone()[0]
        last_hs300 = conn.execute(
            'SELECT hs300 FROM hsgt_flow WHERE date=?', (max_d,)).fetchone()[0]
        existing = {r[0] for r in conn.execute('SELECT date FROM hsgt_flow').fetchall()}
    closes = fetch_index_closes()
    if not closes:
        raise SystemExit('hsgt_flow: 新浪指数无数据')
    days = sorted(closes)
    log(f'hsgt_flow: 库内最新 {max_d}(hs300={last_hs300})，新浪指数 {days[0]} ~ {days[-1]} '
        f'共 {len(days)} 个交易日')

    prev = float(last_hs300 or closes[days[0]])
    new_rows: list[tuple] = []
    for d in days:
        close = closes[d]
        if d <= str(max_d):
            prev = close
            continue
        if d in existing:
            prev = close
            continue
        chg = round((close / prev - 1) * 100, 2) if prev else None
        new_rows.append((d, close, chg))
        prev = close

    if not new_rows:
        log('hsgt_flow: 已是最新，无需补写')
        return
    log(f'hsgt_flow: 待补 {len(new_rows)} 行 {new_rows[0][0]} ~ {new_rows[-1][0]}')

    df = pd.DataFrame(new_rows, columns=['date', 'hs300', 'hs300_change'])
    with get_connection() as conn:
        conn.register('_stg_new', df)
        conn.execute(
            'INSERT INTO hsgt_flow (date, hs300, hs300_change) '
            'SELECT CAST(date AS DATE), CAST(hs300 AS DOUBLE), CAST(hs300_change AS DOUBLE) '
            'FROM _stg_new WHERE CAST(date AS DATE) NOT IN (SELECT date FROM hsgt_flow)')
        conn.unregister('_stg_new')
        n, mx = conn.execute('SELECT COUNT(*), MAX(date) FROM hsgt_flow').fetchone()
        log(f'hsgt_flow: DuckDB 写入完成，表内共 {n} 行，最新 {mx}')
        upsert_watermark(conn, 'hsgt_flow', mx, 'sina_index_repair', n)

    mirrored = mirror_chunked('hsgt_flow', ['date', 'hs300', 'hs300_change'],
                              [(r[0], r[1], r[2]) for r in new_rows])
    log(f'hsgt_flow: SQLite 镜像 {mirrored} 行')


# ============================================================================
# 入口
# ============================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description='一次性修复 4 张辅助表')
    ap.add_argument('task', choices=['block-trade', 'holder-number', 'lockup-expiry',
                                     'hsgt-flow', 'all'])
    ap.add_argument('--fetch', action='store_true', help='block_trade 仅抓取')
    ap.add_argument('--build', action='store_true', help='block_trade 仅入库')
    ap.add_argument('--max-pages', type=int, default=0, help='block_trade 单次最多抓多少页')
    args = ap.parse_args()

    t0 = time.time()
    log(f'=== 开始 {args.task}（page_size={EM_PAGE_SIZE}, interval={EM_MIN_INTERVAL}s）===')

    if args.task == 'block-trade':
        if args.fetch:
            cmd_block_trade_fetch(args.max_pages)
        if args.build:
            cmd_block_trade_build()
        if not (args.fetch or args.build):
            cmd_block_trade_fetch(args.max_pages)
            cmd_block_trade_build()
    elif args.task == 'holder-number':
        cmd_holder_number()
    elif args.task == 'lockup-expiry':
        cmd_lockup_expiry()
    elif args.task == 'hsgt-flow':
        cmd_hsgt_flow()
    else:
        if not BT_STATE.exists() or len(list(BT_RAW_DIR.glob('p*.json'))) == 0:
            cmd_block_trade_fetch(args.max_pages)
        cmd_block_trade_build()
        cmd_holder_number()
        cmd_lockup_expiry()
        cmd_hsgt_flow()

    log(f'=== 结束 {args.task}，耗时 {time.time() - t0:.0f}s ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())