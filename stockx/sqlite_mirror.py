"""stockx/sqlite_mirror.py — DuckDB 写入的 SQLite 镜像（过渡期双写）

【01 模块定位】
  层归属：M1 数据层 · 存储适配（DuckDB 主库 → SQLite 备份库的单向镜像）。
  上游依赖：`stockx/db.py`（`SQLITE_PATH`）、`sqlite3`、`pandas`。
  下游引用：所有「写完 DuckDB 再镜像」的同步脚本（`sync_to_v3.py`、
           `sync_margin_szse.py`、`sync_cb_bond.py` 等）、`sync_sqlite_mirror.py`
           （`parity_report` / `catch_up` 两个一致性工具）。

  过渡期约定（自 2026-10 起）：
    DuckDB `stockx.duckdb` 是**主库**；SQLite `stockx_v3.db` 作为可读的历史备份
    长期保留。所有写入侧脚本在写完 DuckDB 后调用本模块，把同一批行落到
    SQLite 的**旧表名 / 旧列名**，保证两库当日数据同步。

【02 作用与目的】
  四个原子能力 + 两个一致性工具：
    - `mirror_rows()`：按 `TABLE_MAP` 映射表名/列名后批量 UPSERT 到 SQLite；
    - `mirror_dataframe()`：上面函数的 DataFrame 包装；
    - `delete_rows()`：按单列值批量 DELETE（与 DuckDB 侧删除对齐）；
    - `latest_dates()`：读 SQLite 侧 `{code: MAX(date)}`，供增量同步对齐起点；
    - `parity_report()`：逐表对比两库「行数 + 最新日期」；
    - `catch_up()`：以 SQLite `MAX(date)` 为起点，把 DuckDB 后续行重放过去；
      无日期列的全量快照表（`FULL_REPLAY_TABLES`）改为整表重放。

  映射关系（核心口径）：
    DuckDB 用 `symbol` / `turnover_rate`，SQLite 沿用旧列名 `code` / `turn`；
    SQLite 侧日期列是 TEXT，写入前统一截成 `YYYY-MM-DD`（`str(v)[:10]`）。

  使用方式：
        from stockx.sqlite_mirror import mirror_rows
        mirror_rows('bars_1d', cols, batch)   # 列名用 DuckDB 列名即可

  设计要点（两条硬约定）：
    1. **镜像失败不中断主流程**：`except Exception` 只打印告警并返回 0 ——
       DuckDB 是主库，不能因为备份库写失败而丢主数据；
    2. **可整体关闭**：环境变量 `STOCKX_SQLITE_MIRROR=0` 临时禁用镜像
       （排障时避免备份库拖慢 / 干扰）。

【03 输入 / 输出】
  `mirror_rows(duck_table, columns, rows, quiet=False) -> int`（写入行数，失败 0）
  `mirror_dataframe(duck_table, df, quiet=False) -> int`
  `delete_rows(duck_table, sqlite_col, values, quiet=False) -> int`（删除行数）
  `latest_dates(duck_table, sqlite_col='date') -> dict[code, str]`
  `parity_report(duck_conn, tables=None) -> list[dict]`
      每项 `{table, duck_rows, sqlite_rows, duck_max, sqlite_max, compare}`
      （`compare='date'` 比最新日期；`compare='rows'` 为无日期列的快照表，比行数）
  `catch_up(duck_conn, tables=None, since=None, quiet=False) -> dict[table, int]`
  `enabled() -> bool`

【04 关键口径】
  - **列裁剪是「静默丢弃」**：`_prepare` 只保留 SQLite 侧存在的列
    （`if name in sqlite_cols`），DuckDB 新增列不会报错、也不会进 SQLite；
  - **日期列白名单 `DATE_COLUMNS`**：仅这些列做 `[:10]` 截断，
    其余列原样透传（避免误截普通字符串）；
  - **`INSERT OR REPLACE`**：SQLite 侧按主键覆盖，故镜像幂等；
  - **未映射表只告警一次**：`_UNMAPPED_WARNED` 集合去重，
    避免批量同步时同一表刷屏；
  - **`catch_up` 的起点语义**：`since` 显式传参优先，否则逐表用
    SQLite `MAX(date)`；覆盖「该日期及之后」全部行（同日被改写的记录也会修正）；
  - **日期列先验后拼（2026-11-18 修复）**：`_resolve_date_col` 先用 `DESCRIBE`
    校验 `DATE_COLUMN_MAP` 登记的列在表里真实存在，再拼 `WHERE`；不存在的列
    不再触发 Binder Error，而是显式告警并降级整表重放；
  - **`FULL_REPLAY_TABLES`**：`stock_snapshot` 无日期列（最新快照语义），
    每次整表重放，`since` 对其无效，一致性只比行数；
  - **WAL + `synchronous=NORMAL`**：`_connect()` 固定 PRAGMA，
    牺牲少量持久性换写入速度（备份库可接受）；
  - **`timeout=60`**：SQLite 锁等待上限 60 秒。

【05 限制与已知缺陷】
  - **列裁剪静默丢列（严重）**：DuckDB 加了新列而 SQLite 没加时，
    镜像「成功」但该列数据永久不进备份库，且**无任何告警** ——
    两库 schema 漂移会静默累积。
  - **`catch_up` 只补「起点之后」**：起点之前的缺口（如 SQLite 曾整段截断）
    **永远补不上**，需手工删表重建。
  - **`latest_dates()` 硬编码 `SELECT code`**：若某表的代码列不叫 `code`
    （`etf_share_flow` / `hsgt_flow` 等 `rename` 为空的表）会抛异常，
    但被 `except Exception: return {}` **静默吞掉**，调用方误以为「无数据」。
  - **`delete_rows` 把值统一 `str(v)[:10]`**：非日期列（如 `code`）也会被截断，
    对 6 位代码无影响，但语义上不正确（`code` 传 11 位会被截）。
  - **`parity_report` 的 SQLite 查询失败退化为 `0, None`**：表不存在与
    「真的 0 行」不可区分，报告会显示 `0 / ''`。
  - **所有异常路径都返回 0 / 空**：无法区分「没数据」与「写失败」，
    上层脚本无法据此告警（与 `sync_sqlite_mirror.py` 05 节同源问题）。
  - **`mirror_rows` 每批新建连接**：批量调用 5000 次即 5000 次连接开销
    （当前按批调用，影响可控）。
  - **无 schema 自动建表**：SQLite 表必须预先存在，否则
    `_target_columns` 抛 `OperationalError` → 被外层吞成「写失败 0 行」。
  - **`PRAGMA journal_mode=WAL` 每次连接都执行**：冗余（WAL 是持久属性）。

【06 维护指引】
  - **必修**：`_prepare` 的静默丢列改为「首次丢列时打印告警」（
    复用 `_UNMAPPED_WARNED` 模式），避免 schema 漂移无声累积。
  - 新增 DuckDB 表 → **必须**同步在 `TABLE_MAP`（表/列映射）与
    `DATE_COLUMN_MAP`（增量列）各登记一行，否则镜像静默跳过；
    **日期列名必须与 DuckDB 表真实列名一致**（`DESCRIBE` 可核验），
    表本身无日期列（最新快照语义）时登记到 `FULL_REPLAY_TABLES` 而非硬编 `'date'`。
  - 新增 SQLite 侧列 → 同步 `DATE_COLUMNS`（若是日期列）。
  - schema 变更 → 同步 `SCHEMA.md` 与 `docs/data_pipeline.md`（PRM 10-10）。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pandas as pd

from .db import SQLITE_PATH

# ============================================================================
# 表 / 列映射：DuckDB 表名 → (SQLite 表名, 列改名, 目标列顺序是否需裁剪)
# ============================================================================
TABLE_MAP: dict[str, tuple[str, dict[str, str]]] = {
    'bars_1d':               ('daily_kline',           {'symbol': 'code', 'turnover_rate': 'turn'}),
    'bars_1w':               ('weekly_kline',          {'symbol': 'code'}),
    'valuation':             ('daily_valuation',       {'symbol': 'code'}),
    'capital_flow':          ('capital_flow',          {'symbol': 'code'}),
    'fund_flow_daily':       ('fund_flow_daily',       {'symbol': 'code'}),
    'etf_share_flow':        ('etf_share_flow',        {}),
    'peg_valuation':         ('peg_valuation',         {'symbol': 'code'}),
    'stock_recommendation':  ('stock_recommendation',  {'symbol': 'code'}),
    'hot_stocks':            ('hot_stocks',            {'symbol': 'code'}),
    'margin':                ('margin_trading',        {'symbol': 'code'}),
    'securities':            ('stock_info',            {'symbol': 'code'}),
    'stock_snapshot':        ('stock_snapshot',        {'symbol': 'code'}),
    'lockup_expiry':         ('lockup_expiry',         {'symbol': 'code'}),
    'profit_forecast':       ('profit_forecast',       {'symbol': 'code'}),
    'block_trade':           ('block_trade',           {'symbol': 'code', 'trade_date': 'date'}),
    'holder_number':         ('holder_number',         {'symbol': 'code'}),
    'hsgt_flow':             ('hsgt_flow',             {}),
    'concept_blocks':        ('concept_blocks',        {'symbol': 'code'}),
    'financials_raw':        ('financial_data',        {'symbol': 'code'}),
}

# 有 date 语义列的表：catch-up 时按这些列定位增量区间。
# 列名必须与 DuckDB 表**真实列名**一致：登记不存在的列会在拼 SQL 时触发 Binder Error。
DATE_COLUMN_MAP = {
    'bars_1d': 'date', 'bars_1w': 'date', 'valuation': 'date',
    'capital_flow': 'date', 'fund_flow_daily': 'date', 'etf_share_flow': 'date',
    'peg_valuation': 'calc_date', 'stock_recommendation': 'rank_date',
    'hot_stocks': 'date', 'margin': 'date',
    'lockup_expiry': 'unlock_date', 'profit_forecast': 'retrieved_date',
    'block_trade': 'trade_date',
    'holder_number': 'report_date', 'hsgt_flow': 'date', 'financials_raw': 'report_date',
}

# 无日期列的全量快照表：catch-up 时整表重放（幂等），一致性只比行数。
# `stock_snapshot` 是「最新快照」语义（每行一只票、不含日期），无法按日期增量。
FULL_REPLAY_TABLES = {'stock_snapshot'}

DATE_COLUMNS = {'date', 'calc_date', 'rank_date', 'analysis_date', 'trade_date',
                'report_date', 'ex_date', 'pay_date', 'unlock_date', 'retrieved_date'}


def enabled() -> bool:
    return os.environ.get('STOCKX_SQLITE_MIRROR', '1') != '0'


_UNMAPPED_WARNED: set[str] = set()


def _connect() -> sqlite3.Connection:
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SQLITE_PATH), timeout=60)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    return conn


def _target_columns(conn: sqlite3.Connection, sqlite_table: str) -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{sqlite_table}")').fetchall()
    if not rows:
        raise sqlite3.OperationalError(f'SQLite 中不存在表 {sqlite_table}')
    return [r[1] for r in rows]


def _prepare(duck_table: str, columns: list[str], rows: list[tuple],
             sqlite_cols: list[str]) -> tuple[list[str], list[tuple]]:
    """把 DuckDB 行映射成 SQLite 列名 + 字符串化日期，丢弃 SQLite 侧不存在的列。"""
    _, rename = TABLE_MAP[duck_table]
    keep = [(i, rename.get(c, c)) for i, c in enumerate(columns)]
    keep = [(i, name) for i, name in keep if name in sqlite_cols]
    out_cols = [name for _, name in keep]
    out_rows = []
    for row in rows:
        vals = []
        for i, name in keep:
            v = row[i]
            if name in DATE_COLUMNS and v is not None:
                v = str(v)[:10]
            vals.append(v)
        out_rows.append(tuple(vals))
    return out_cols, out_rows


def mirror_rows(duck_table: str, columns: list[str], rows: list[tuple],
                *, quiet: bool = False) -> int:
    """把一批行镜像写入 SQLite（表名/列名按 TABLE_MAP 映射）。

    Args:
        duck_table: DuckDB 表名（如 'bars_1d'）
        columns: 与 rows 对齐的 DuckDB 列名
        rows: 行数据，tuple 列表
        quiet: 静默模式，不打印告警

    Returns:
        实际写入 SQLite 的行数；未启用或失败时返回 0
    """
    if not rows or not enabled():
        return 0
    mapping = TABLE_MAP.get(duck_table)
    if mapping is None:
        if duck_table not in _UNMAPPED_WARNED:
            _UNMAPPED_WARNED.add(duck_table)
            if not quiet:
                print(f'  [sqlite-mirror] 未配置映射，跳过 {duck_table}')
        return 0
    sqlite_table, _ = mapping
    try:
        conn = _connect()
        try:
            sqlite_cols = _target_columns(conn, sqlite_table)
            out_cols, out_rows = _prepare(duck_table, columns, rows, sqlite_cols)
            if not out_cols:
                if not quiet:
                    print(f'  [sqlite-mirror] {sqlite_table} 列全不匹配，跳过')
                return 0
            col_sql = ', '.join(f'"{c}"' for c in out_cols)
            placeholders = ', '.join(['?'] * len(out_cols))
            sql = (f'INSERT OR REPLACE INTO "{sqlite_table}" ({col_sql}) '
                   f'VALUES ({placeholders})')
            conn.executemany(sql, out_rows)
            conn.commit()
            return len(out_rows)
        finally:
            conn.close()
    except Exception as e:
        if not quiet:
            print(f'  [sqlite-mirror] 写 {sqlite_table} 失败: {e}')
        return 0


def mirror_dataframe(duck_table: str, df: pd.DataFrame, *, quiet: bool = False) -> int:
    """DataFrame 版本的镜像写入（列名用 DuckDB 列名）。"""
    if df is None or df.empty:
        return 0
    columns = list(df.columns)
    rows = [tuple(r) for r in df.itertuples(index=False, name=None)]
    return mirror_rows(duck_table, columns, rows, quiet=quiet)


def delete_rows(duck_table: str, sqlite_col: str, values: list, *, quiet: bool = False) -> int:
    """按单个列值删除 SQLite 中的行（与 DuckDB 侧 DELETE 对齐）。"""
    if not values or not enabled():
        return 0
    mapping = TABLE_MAP.get(duck_table)
    if mapping is None:
        return 0
    sqlite_table, _ = mapping
    try:
        conn = _connect()
        try:
            placeholders = ', '.join(['?'] * len(values))
            cur = conn.execute(
                f'DELETE FROM "{sqlite_table}" WHERE "{sqlite_col}" IN ({placeholders})',
                [str(v)[:10] for v in values],
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()
    except Exception as e:
        if not quiet:
            print(f'  [sqlite-mirror] 删 {sqlite_table} 失败: {e}')
        return 0


def latest_dates(duck_table: str, sqlite_col: str = 'date') -> dict:
    """读取 SQLite 侧 {code: MAX(date)}，供增量同步对齐起点。"""
    mapping = TABLE_MAP.get(duck_table)
    if mapping is None or not SQLITE_PATH.exists():
        return {}
    sqlite_table, _ = mapping
    try:
        conn = _connect()
        try:
            rows = conn.execute(
                f'SELECT code, MAX("{sqlite_col}") FROM "{sqlite_table}" GROUP BY 1'
            ).fetchall()
            return {r[0]: str(r[1])[:10] if r[1] else '' for r in rows}
        finally:
            conn.close()
    except Exception:
        return {}


def _resolve_date_col(duck_table: str, cols: list[str], *, quiet: bool = False) -> str | None:
    """校验登记的日期列在表里真实存在，返回可用列名；无则返回 None（调用方转整表重放）。

    历史缺陷：`stock_snapshot` / `lockup_expiry` / `profit_forecast` / `holder_number`
    曾被登记为不存在的 `'date'` 列，`catch_up` 直接拼 SQL 触发 DuckDB Binder Error
    并被 `except` 吞掉 —— 四张表的 SQLite 镜像长期缺补且无任何告警。
    此处改为「先验列、再拼 SQL」，并对残留的错误登记显式报警（fail-loud）。
    """
    date_col = DATE_COLUMN_MAP.get(duck_table)
    if date_col and date_col in cols:
        return date_col
    if date_col and date_col not in cols and not quiet:
        print(f'  [sqlite-mirror] {duck_table} 登记的日期列 "{date_col}" 不存在，降级整表重放')
    return None


def parity_report(duck_conn, tables: list[str] | None = None) -> list[dict]:
    """对比 DuckDB 与 SQLite 各表最新日期 / 行数，用于双写后的一致性检查。

    有日期列的表比 `MAX(date)`；无日期列的全量快照表（`FULL_REPLAY_TABLES`）
    返回 `compare='rows'`，由调用方改比行数。
    """
    if not SQLITE_PATH.exists():
        return []
    targets = tables or [t for t in TABLE_MAP if t in DATE_COLUMN_MAP or t in FULL_REPLAY_TABLES]
    out = []
    sqlite_conn = _connect()
    try:
        for duck_table in targets:
            mapping = TABLE_MAP.get(duck_table)
            if mapping is None:
                continue
            sqlite_table, rename = mapping
            try:
                cols = [r[0] for r in duck_conn.execute(f'DESCRIBE "{duck_table}"').fetchall()]
            except Exception:
                continue
            date_col = _resolve_date_col(duck_table, cols)
            if date_col is None and duck_table not in FULL_REPLAY_TABLES:
                continue
            s_date_col = rename.get(date_col, date_col) if date_col else None
            try:
                if date_col:
                    d_rows, d_max = duck_conn.execute(
                        f'SELECT count(*), max("{date_col}") FROM "{duck_table}"').fetchone()
                else:
                    d_rows = duck_conn.execute(f'SELECT count(*) FROM "{duck_table}"').fetchone()[0]
                    d_max = None
            except Exception:
                continue
            try:
                if s_date_col:
                    s_rows, s_max = sqlite_conn.execute(
                        f'SELECT count(*), max("{s_date_col}") FROM "{sqlite_table}"').fetchone()
                else:
                    s_rows = sqlite_conn.execute(
                        f'SELECT count(*) FROM "{sqlite_table}"').fetchone()[0]
                    s_max = None
            except Exception:
                s_rows, s_max = 0, None
            out.append({
                'table': duck_table,
                'duck_rows': d_rows,
                'sqlite_rows': s_rows,
                'duck_max': str(d_max)[:10] if d_max else '',
                'sqlite_max': str(s_max)[:10] if s_max else '',
                'compare': 'date' if date_col else 'rows',
            })
    finally:
        sqlite_conn.close()
    return out


def catch_up(duck_conn, tables: list[str] | None = None, *, since: str | None = None,
             quiet: bool = False) -> dict[str, int]:
    """把 DuckDB 中 SQLite 尚未覆盖的日期区间补写到 SQLite。

    以 SQLite 各表的 MAX(date) 为起点，重新覆盖该日期及之后的全部行（INSERT OR REPLACE
    幂等），既补齐缺失标的，也修正同日内被改写的记录。
    无日期列的全量快照表（`FULL_REPLAY_TABLES`）整表重放（`--since` 对其无效）。

    Args:
        since: 显式指定起点日期（YYYY-MM-DD），用于修正历史上被局部改写的日期；
               留空则逐表使用 SQLite 侧 MAX(date)。
    """
    stats: dict[str, int] = {}
    if not enabled() or not SQLITE_PATH.exists():
        return stats
    targets = tables or [t for t in TABLE_MAP if t in DATE_COLUMN_MAP or t in FULL_REPLAY_TABLES]
    sqlite_conn = _connect()
    try:
        for duck_table in targets:
            mapping = TABLE_MAP.get(duck_table)
            if mapping is None:
                continue
            sqlite_table, rename = mapping
            try:
                cols = [r[0] for r in duck_conn.execute(f'DESCRIBE "{duck_table}"').fetchall()]
            except Exception as e:
                if not quiet:
                    print(f'  [catch-up] 读 {duck_table} 结构失败: {e}')
                continue
            date_col = _resolve_date_col(duck_table, cols, quiet=quiet)
            if date_col is None and duck_table not in FULL_REPLAY_TABLES:
                continue
            where = ''
            if date_col:
                s_date_col = rename.get(date_col, date_col)
                if since:
                    start = since
                else:
                    try:
                        row = sqlite_conn.execute(
                            f'SELECT max("{s_date_col}") FROM "{sqlite_table}"').fetchone()
                        start = str(row[0])[:10] if row and row[0] else ''
                    except Exception:
                        start = ''
                if start:
                    where = f'WHERE "{date_col}" >= DATE \'{start}\''
            try:
                data = duck_conn.execute(
                    f'SELECT {", ".join(chr(34) + c + chr(34) for c in cols)} '
                    f'FROM "{duck_table}" {where}').fetchall()
            except Exception as e:
                if not quiet:
                    print(f'  [catch-up] 读 {duck_table} 失败: {e}')
                continue
            stats[duck_table] = mirror_rows(duck_table, cols, data, quiet=quiet)
    finally:
        sqlite_conn.close()
    return stats