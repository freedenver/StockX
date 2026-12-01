"""stockx/m1_data/migrate.py — SQLite → DuckDB 迁移与对账修复（M1 数据层 · 一次性搬迁工具）

【01 模块定位】
  层归属：M1 数据层 · 运维工具（非日常链路，属一次性/按需执行的数据搬迁器）。
  上游依赖：sqlite3（源库只读）、duckdb（目标库直连）、pandas、m1_data/schemas 的表定义。
  下游引用：人工执行（CLI）或迁移脚本调用；日常同步链路不依赖本模块。
  一句话原则：只做列映射 + 批量搬迁，不计算策略相关数据（任何因子/评分都不在此产生）。

【02 作用与目的】
  把历史 SQLite 库中的行情、估值、两融、资金流、龙虎榜等表搬进 DuckDB，并做**行数对账**：
  1. 有日期维度的表：逐日比对源/目标行数，只重灌「不一致的日期」。
     这既能修历史脏数据（如 bars_1d 的 2026-10-27 整日污染），
     又不必每次全量重扫 500 万行。
  2. 无日期维度的表（securities / concept_blocks / stock_snapshot）：
     行数一致则跳过，否则整表重灌。
  3. 搬迁完成后写 sync_watermark，记录每张表写入行数与迁移时间。

  源表列错位说明（重要）：`dividend_history` 与 `block_trade` 在 SQLite 中
  整体右移了一列（首列是自增 id），真实语义需按位置重映射，见对应 transform 的注释。

【03 输入 / 输出】
  migrate(sqlite_path, duckdb_path) → dict[str, int]（{目标表名: 最终行数}）
  main() → CLI 入口：`python -m stockx.m1_data.migrate <sqlite> <duckdb>`，
         参数缺失时回退到 stockx.db 的 SQLITE_PATH / DB_PATH 默认值。
  副作用：目标库内会建表、删行、写 sync_watermark。

【04 关键口径】
  - 分批粒度：CHUNK_SIZE=200,000 行（整表重灌的 chunksize）；DATE_CHUNK=20（逐日修复的批量）。
  - 源行过滤：STOCK_ROWS = 代码 6 位数字 AND 日期 YYYY-MM-DD，用于剔除源库中的
    指数/异常行，避免污染 bars 系列表。
  - 「不一致日期占多数」时（bad_dates 超过源日期数一半）自动改整表重灌：
    逐日 IN 查询在无索引的 SQLite 上会退化为 O(n²)，整表顺序读反而快一个数量级。
  - schema 新增列后（added_cols 非空）强制整表重灌：历史行的新列是 NULL，
    不重灌就填不上（这是「扩列即重灌」的代价，属已知行为）。
  - 同名视图处理：目标表若是 VIEW（如 peg_valuation 空壳），先 DROP VIEW 再建实表。
  - 水位写入：每张表一行，symbol 固定 '*'，source='sqlite_migration'。

【05 限制与已知缺陷】
  - **列错位靠位置重映射**：dividend_history / block_trade 的 transform 用 rename
    把列名整体挪一位，本质是对源库 bug 的补偿；一旦源库被修复（列位正确），
    这些 transform 会**反向破坏**数据且无任何校验能发现。
  - block_trade 源表已丢失成交均价，transform 中明确不臆造 —— 但下游若期待
    avg_price 会拿到空值，需自行确认。
  - 日期比对用 CAST(... AS VARCHAR) 后按字符串 group by：源库日期若混有
    '2026-1-5' 这种非补零格式，会与目标库的 '2026-01-05' 判为不同，造成误重灌。
  - _reload_full 先 DELETE 全表再流式写入：中途异常会留下**半张表**，
    且水位不会写（因为 migrate 抛异常中断），需要人工重跑。
  - 迁移期间无锁保护：源 SQLite 与目标 DuckDB 同时被其他进程写会读到不一致快照。
  - 任一表失败即 raise 中断整批（fail-fast），不会跳过继续 —— 这对「数据完整性」
    是对的，但对「只想补某张表」的场景不友好，需手工改 _plans()。
  - 未实现增量水位续传：每次执行都从头按行数比对，大库首次执行耗时较长。

【06 维护指引】
  - 新增迁移表 → 只在 _plans() 追加一条 dict，字段语义见既有条目。
  - 新增源表列错位补偿 → 写成独立 _transform_* 并在 docstring 中标明「按位置重映射」。
  - 禁止在本模块内做任何因子计算或策略判断（属 M3+ 职责）。
  - 表结构变更优先改 schemas.py，本模块靠 _ensure_target 自动补列，无需手写 ALTER。
"""
from __future__ import annotations

import logging
import sqlite3 as _sqlite3
import time
from pathlib import Path

import duckdb
import pandas as pd

from .schemas import (
    TABLE_BARS_1D, TABLE_BARS_1W, TABLE_SECURITIES,
    TABLE_ADJ_FACTORS, TABLE_VALUATION, TABLE_MARGIN,
    TABLE_CAPITAL_FLOW, TABLE_FUND_FLOW_DAILY, TABLE_ETF_SHARE_FLOW,
    TABLE_HOT_STOCKS, TABLE_WATERMARK,
    TABLE_CONCEPT_BLOCKS, TABLE_FINANCIALS_RAW, TABLE_HOLDER_NUMBER,
    TABLE_HSGT_FLOW, TABLE_LOCKUP_EXPIRY, TABLE_PEG_VALUATION,
    TABLE_PROFIT_FORECAST, TABLE_STOCK_RECOMMENDATION,
    TABLE_STOCK_SNAPSHOT, TABLE_BLOCK_TRADE,
)

logger = logging.getLogger(__name__)

CHUNK_SIZE = 200_000
DATE_CHUNK = 20

CODE6 = "[0-9][0-9][0-9][0-9][0-9][0-9]"
DATE10 = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
STOCK_ROWS = f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'"


# ========================================================================
# DDL / 写入辅助
# ========================================================================

def _build_create_ddl(schema) -> str:
    """按 TableSchema 拼建表语句（列名与主键都加双引号，避免与 SQL 关键字冲突）。"""
    cols = [f'"{name}" {col_type}' for name, col_type in schema.columns]
    pk = ", ".join(f'"{c}"' for c in schema.primary_key)
    return f'CREATE TABLE IF NOT EXISTS "{schema.name}" ({", ".join(cols)}, PRIMARY KEY ({pk}))'


def _ensure_target(duck_conn, schema):
    """目标表不存在则建表；若是同名视图（如 peg_valuation 空壳）则先删视图。

    已存在的实表会做一次列漂移对齐：schema 中新增但表里缺失的列自动 ALTER 补上，
    这样扩展 schema（如给 bars_1d 加 pct_chg/turnover_rate）无需手工改库。
    """
    row = duck_conn.execute(
        "SELECT table_type FROM information_schema.tables WHERE table_name = ?",
        [schema.name],
    ).fetchone()
    if row and row[0] == "VIEW":
        duck_conn.execute(f'DROP VIEW "{schema.name}"')
        logger.info(f"    已删除同名视图 {schema.name}，改建实表")
    duck_conn.execute(_build_create_ddl(schema))

    existing = {r[0] for r in duck_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
        [schema.name],
    ).fetchall()}
    added = []
    for name, col_type in schema.columns:
        if name not in existing:
            # 扩列策略：只增不删不改类型 —— 历史数据不会被破坏，但旧类型不会自动修正
            duck_conn.execute(f'ALTER TABLE "{schema.name}" ADD COLUMN "{name}" {col_type}')
            logger.info(f"    {schema.name}: 补列 {name} {col_type}")
            added.append(name)
    return added


def ensure_tables(duck_conn, schemas) -> None:
    """按给定 TableSchema 列表幂等建表并补齐新增列（公开入口）。

    供「旁路直写 DuckDB」的应用层脚本复用：AUX_SCHEMAS 中的辅助表不参与
    `DuckDBStore._init_schema()` 自动建表，直写前须先确保表结构就位。
    """
    for schema in schemas:
        _ensure_target(duck_conn, schema)


def _insert_df(duck_conn, table_name: str, df: pd.DataFrame):
    """把 DataFrame 整批 upsert 进目标表（按主键覆盖）。

    显式列出列名（cols），不依赖 DataFrame 与表的列顺序一致 ——
    这是与 storage/duckdb.py 的 `SELECT *` 写法的主要差异，更安全。
    """
    if df.empty:
        return
    duck_conn.register("_tmp_batch", df)
    cols = ", ".join(f'"{c}"' for c in df.columns)
    duck_conn.execute(
        f'INSERT OR REPLACE INTO "{table_name}" ({cols}) SELECT {cols} FROM _tmp_batch'
    )
    duck_conn.unregister("_tmp_batch")


# ========================================================================
# 迁移计划
# ========================================================================

def _plans() -> list[dict]:
    """迁移计划表：每条 dict 描述「源表 → 目标表」的一次搬迁。

    字段语义：
      src / dst       源表名 / 目标表名
      schema          目标表 TableSchema（建表与补列依据）
      read_cols       从源表读取的列（按源表列名，transform 内再改名）
      transform       源 DataFrame → 目标 DataFrame 的映射函数
      src_filter      源表行过滤（默认 1=1，行情类用 STOCK_ROWS 剔除异常行）
      src_date/dst_date  日期列名；两者都为 None 表示该表无日期维度，走整表行数比对
      count_expr      可选的计数表达式（默认 COUNT(*)，用于特殊表按权重计行）
    """
    return [
        # ---------------------------------------------------- 核心行情/估值
        dict(src="stock_info", dst="securities", schema=TABLE_SECURITIES,
             read_cols=["code", "name", "industry", "market", "list_date", "delist_date", "is_st"],
             transform=_transform_securities, src_filter="1=1", src_date=None, dst_date=None),

        dict(src="daily_kline", dst="bars_1d", schema=TABLE_BARS_1D,
             read_cols=["code", "date", "open", "high", "low", "close", "volume", "amount",
                        "turn", "pct_chg"],
             transform=_transform_bars_1d, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        dict(src="weekly_kline", dst="bars_1w", schema=TABLE_BARS_1W,
             read_cols=["code", "date", "open", "high", "low", "close", "volume", "amount"],
             transform=_rename_symbol, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        dict(src="daily_valuation", dst="valuation", schema=TABLE_VALUATION,
             read_cols=["code", "date", "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm",
                        "total_mv", "circ_mv", "turnover_rate", "pct_chg", "amplitude"],
             transform=_rename_symbol, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        dict(src="margin_trading", dst="margin", schema=TABLE_MARGIN,
             read_cols=["code", "date", "margin_balance", "short_balance", "rzmre", "rzche"],
             transform=_transform_margin, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        # 源表整体右移一列：code 列存的是自增 id，真实代码在 ex_date 列
        dict(src="dividend_history", dst="adj_factors", schema=TABLE_ADJ_FACTORS,
             read_cols=["code", "ex_date", "cash_div", "share_div", "bonus_share_ratio"],
             transform=_transform_dividends,
             src_filter=f"ex_date GLOB '{CODE6}' AND cash_div GLOB '{DATE10}'",
             src_date="cash_div", dst_date="ex_date",
             count_expr="COUNT(DISTINCT [ex_date])"),

        # ---------------------------------------------------- 资金面
        dict(src="capital_flow", dst="capital_flow", schema=TABLE_CAPITAL_FLOW,
             read_cols=["code", "date", "main_net_inflow", "main_inflow", "main_outflow",
                        "small_net_inflow", "mid_net_inflow", "large_net_inflow",
                        "super_large_net_inflow"],
             transform=_rename_symbol, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        dict(src="fund_flow_daily", dst="fund_flow_daily", schema=TABLE_FUND_FLOW_DAILY,
             read_cols=["code", "date", "main_amount", "main_pct", "super_amount", "super_pct",
                        "big_amount", "big_pct", "mid_amount", "mid_pct", "sml_amount", "sml_pct"],
             transform=_rename_symbol, src_filter=STOCK_ROWS, src_date="date", dst_date="date"),

        dict(src="etf_share_flow", dst="etf_share_flow", schema=TABLE_ETF_SHARE_FLOW,
             read_cols=["fund_code", "date", "share_total", "share_change", "est_net_flow",
                        "share_unit_verified", "market", "fund_name"],
             transform=_identity, src_filter="1=1", src_date="date", dst_date="date"),

        dict(src="hsgt_flow", dst="hsgt_flow", schema=TABLE_HSGT_FLOW,
             read_cols=["date", "net_buy_amount", "buy_turnover", "sell_turnover",
                        "cumulative_net_buy", "daily_inflow", "balance", "market_value",
                        "hs300", "hs300_change"],
             transform=_identity, src_filter=f"date GLOB '{DATE10}'",
             src_date="date", dst_date="date"),

        # ---------------------------------------------------- 财务/股东
        dict(src="financial_data", dst="financials_raw", schema=TABLE_FINANCIALS_RAW,
             read_cols=["code", "report_date", "item_code", "value", "yoy_change"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND report_date GLOB '{DATE10}'",
             src_date="report_date", dst_date="report_date"),

        dict(src="holder_number", dst="holder_number", schema=TABLE_HOLDER_NUMBER,
             read_cols=["code", "report_date", "holder_count", "change_num",
                        "change_ratio", "avg_shares"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND report_date GLOB '{DATE10}'",
             src_date="report_date", dst_date="report_date"),

        dict(src="profit_forecast", dst="profit_forecast", schema=TABLE_PROFIT_FORECAST,
             read_cols=["code", "retrieved_date", "fiscal_year", "eps_avg", "eps_low",
                        "eps_high", "analysts", "source"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND retrieved_date GLOB '{DATE10}'",
             src_date="retrieved_date", dst_date="retrieved_date"),

        # ---------------------------------------------------- 板块/情绪/事件
        dict(src="concept_blocks", dst="concept_blocks", schema=TABLE_CONCEPT_BLOCKS,
             read_cols=["code", "concept_type", "concept_name", "change_pct",
                        "source", "updated_at"],
             transform=_rename_symbol, src_filter=f"code GLOB '{CODE6}'",
             src_date=None, dst_date=None),

        dict(src="hot_stocks", dst="hot_stocks", schema=TABLE_HOT_STOCKS,
             read_cols=["date", "code", "topic_tags", "source"],
             transform=_transform_hot_stocks,
             src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
             src_date="date", dst_date="date"),

        dict(src="lockup_expiry", dst="lockup_expiry", schema=TABLE_LOCKUP_EXPIRY,
             read_cols=["code", "unlock_date", "unlock_type", "unlock_ratio", "source"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND unlock_date GLOB '{DATE10}'",
             src_date="unlock_date", dst_date="unlock_date"),

        dict(src="peg_valuation", dst="peg_valuation", schema=TABLE_PEG_VALUATION,
             read_cols=["code", "calc_date", "peg", "eps_yoy", "latest_eps"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND calc_date GLOB '{DATE10}'",
             src_date="calc_date", dst_date="calc_date"),

        dict(src="stock_recommendation", dst="stock_recommendation",
             schema=TABLE_STOCK_RECOMMENDATION,
             read_cols=["code", "rank_date", "name", "price", "pe_ttm", "pb_mrq", "peg",
                        "growth_rate", "main_net_inflow", "pct_5d", "pct_20d",
                        "total_score", "reasons", "analysis_date"],
             transform=_rename_symbol,
             src_filter=f"code GLOB '{CODE6}' AND rank_date GLOB '{DATE10}'",
             src_date="rank_date", dst_date="rank_date"),

        dict(src="stock_snapshot", dst="stock_snapshot", schema=TABLE_STOCK_SNAPSHOT,
             read_cols=["code", "name", "close", "change", "change_pct", "volume", "amount",
                        "turnover", "pe_ttm", "pb", "total_mv", "circ_mv"],
             transform=_rename_symbol, src_filter=f"code GLOB '{CODE6}'",
             src_date=None, dst_date=None),

        # 源表当前为正常布局（code/date/seq/volume/amount）；历史版本曾整体
        # 右移一列，`_transform_block_trade` 内按是否含 seq 列自适应两种布局
        dict(src="block_trade", dst="block_trade", schema=TABLE_BLOCK_TRADE,
             read_cols=["code", "date", "seq", "volume", "amount"],
             transform=_transform_block_trade,
             src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
             src_date="date", dst_date="trade_date"),
    ]


# ========================================================================
# 主流程
# ========================================================================

def migrate(sqlite_path: str | Path, duckdb_path: str | Path) -> dict[str, int]:
    """执行完整迁移：逐表对账 + 重灌 + 写水位。

    流程要点：
      1. 源库不存在直接抛 FileNotFoundError（不做静默跳过）；
      2. SQLite 开 read_uncommitted=1，允许在源库有其他写入时读取（读快照，不加锁）；
      3. 任一表失败即 raise 中断整批（fail-fast），已写入的表不回滚；
      4. 全部成功后统一写 sync_watermark，source 标记为 'sqlite_migration'。

    Returns:
        {目标表名: 最终行数}
    """
    sqlite_path = Path(sqlite_path)
    duckdb_path = Path(duckdb_path)
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite not found: {sqlite_path}")
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)

    t_start = time.time()
    results: dict[str, int] = {}

    sql_conn = _sqlite3.connect(str(sqlite_path), timeout=60)
    # 允许读取未提交数据：迁移属离线工具，优先「能读」而非严格事务隔离
    sql_conn.execute("PRAGMA read_uncommitted=1")
    duck_conn = duckdb.connect(str(duckdb_path))

    try:
        for i, plan in enumerate(_plans(), 1):
            dst = plan["dst"]
            try:
                results[dst] = _sync_table(duck_conn, sql_conn, plan)
            except Exception as exc:
                # 单表失败即中断：避免后续表基于不一致的前置数据继续搬迁
                logger.error(f"  [{i}] {plan['src']} → {dst} 失败: {exc}")
                raise

        # 水位表单独建（不在 ALL_SCHEMAS 的建表流程里，避免重复建）
        duck_conn.execute(_build_create_ddl(TABLE_WATERMARK))
        now_ts = time.strftime("%Y-%m-%d %H:%M:%S")
        for dst, rows in results.items():
            # 每表一行水位：last_date 取迁移当天，source 标记来源为 sqlite_migration
            duck_conn.execute(
                "INSERT OR REPLACE INTO sync_watermark VALUES "
                "(?, '*', CURRENT_DATE, 'sqlite_migration', ?, ?)",
                [dst, rows, now_ts],
            )
    finally:
        # 无论成功失败都释放两侧连接，避免 DuckDB 文件被长期占用
        sql_conn.close()
        duck_conn.close()

    elapsed = time.time() - t_start
    logger.info(f"Done: {len(results)} tables, {sum(results.values()):,} rows in {elapsed:.1f}s")
    return results


def _sync_table(duck_conn, sql_conn, plan) -> int:
    """单表对账 + 修复：逐日比对行数，只重灌不一致的日期；多数不一致时整表重灌。

    三条分支：
      1. 无日期维度表：行数一致且无新增列 → 跳过；否则整表重灌。
      2. 有日期维度表：逐日比对，得到 bad_dates（源/目标计数不等 或 有新增列）。
      3. bad_dates 占多数（>= 源日期数一半）→ 整表重灌（避免逐日 IN 全表扫描）。

    返回目标表最终行数（注意：跳过分支返回的是 dst_counts 合计，可能与源行数不同）。
    """
    src, dst, schema = plan["src"], plan["dst"], plan["schema"]
    src_date, dst_date = plan["src_date"], plan["dst_date"]
    src_filter = plan.get("src_filter", "1=1")
    count_expr = plan.get("count_expr", "COUNT(*)")

    added_cols = _ensure_target(duck_conn, schema)
    if added_cols:
        # 表结构刚扩展过，历史行的新列为 NULL，必须整表重灌才能填上
        logger.info(f"  {src} → {dst}: schema 新增列 {added_cols}，强制重灌")

    # ---- 分支 1：无日期维度表，按总行数比对 ----
    if src_date is None:
        src_n = sql_conn.execute(f"SELECT COUNT(*) FROM [{src}] WHERE {src_filter}").fetchone()[0]
        dst_n = duck_conn.execute(f'SELECT COUNT(*) FROM "{dst}"').fetchone()[0]
        # 三条件全部满足才跳过：行数相等、非空、且没有新增列
        if src_n == dst_n and src_n > 0 and not added_cols:
            logger.info(f"  {src} → {dst}: {src_n:,} 行，一致，跳过")
            return dst_n
        logger.info(f"  {src} → {dst}: 整表重灌（源 {src_n:,} / 目标 {dst_n:,}）")
        return _reload_full(duck_conn, sql_conn, plan)

    # ---- 分支 2：有日期维度表，逐日比对 ----
    src_counts = dict(sql_conn.execute(
        f"SELECT [{src_date}], {count_expr} FROM [{src}] WHERE {src_filter} GROUP BY [{src_date}]"
    ).fetchall())
    # 目标侧日期统一转 VARCHAR，保证与源库的字符串日期可比（注意非补零日期会误判）
    dst_counts = dict(duck_conn.execute(
        f'SELECT CAST("{dst_date}" AS VARCHAR), COUNT(*) FROM "{dst}" GROUP BY 1'
    ).fetchall())

    # 取源/目标日期并集后筛出计数不一致的日期；有新增列时全部日期都算不一致
    bad_dates = sorted(
        d for d in set(src_counts) | set(dst_counts)
        if added_cols or src_counts.get(d, 0) != dst_counts.get(d, 0)
    )

    if not bad_dates:
        logger.info(f"  {src} → {dst}: {sum(src_counts.values()):,} 行，逐日一致，跳过")
        return sum(dst_counts.values())

    # ---- 分支 3：不一致日期占多数 → 整表重灌 ----
    # 逐日 IN 查询要反复全表扫描源库（SQLite 无索引时极慢），整表顺序读通常快一个数量级
    if len(bad_dates) * 2 >= len(src_counts):
        logger.info(
            f"  {src} → {dst}: {len(bad_dates)}/{len(src_counts)} 个日期不一致，"
            f"改为整表重灌"
        )
        return _reload_full(duck_conn, sql_conn, plan)

    logger.info(
        f"  {src} → {dst}: 修复 {len(bad_dates)} 个不一致日期 "
        f"({bad_dates[0]} … {bad_dates[-1]})"
    )

    # 逐日修复：先删目标侧该日期全部行，再按源库该日期重灌（delete-then-insert 保证无残留）
    for chunk in _batched(bad_dates, DATE_CHUNK):
        in_list = ", ".join(f"'{d}'" for d in chunk)
        duck_conn.execute(f'DELETE FROM "{dst}" WHERE "{dst_date}" IN ({in_list})')
        df = pd.read_sql_query(
            f'SELECT {", ".join(plan["read_cols"])} FROM [{src}] '
            f'WHERE ({src_filter}) AND [{src_date}] IN ({in_list})',
            sql_conn,
        )
        _insert_df(duck_conn, dst, plan["transform"](df))

    total = duck_conn.execute(f'SELECT COUNT(*) FROM "{dst}"').fetchone()[0]
    logger.info(f"    → {total:,} 行（修复 {len(bad_dates)} 天）")
    return total


def _reload_full(duck_conn, sql_conn, plan) -> int:
    """清空目标表后顺序流式读取源表并写入。

    用 pandas chunksize 而非 LIMIT/OFFSET：后者在 SQLite 上每批都要从头扫描，
    整表 500 万行会退化成 O(n²)；chunksize 走 fetchmany，是真正的顺序读。
    """
    src, dst = plan["src"], plan["dst"]
    src_filter = plan.get("src_filter", "1=1")
    duck_conn.execute(f'DELETE FROM "{dst}"')
    total = 0
    reader = pd.read_sql_query(
        f'SELECT {", ".join(plan["read_cols"])} FROM [{src}] WHERE {src_filter}',
        sql_conn,
        chunksize=CHUNK_SIZE,
    )
    for df in reader:
        _insert_df(duck_conn, dst, plan["transform"](df))
        total += len(df)
        # 每写入 CHUNK_SIZE*10（200 万）行打一次进度，避免日志刷屏
        if total % (CHUNK_SIZE * 10) == 0:
            logger.info(f"    {dst}: 已写入 {total:,} 行")
    logger.info(f"    {dst}: 整表重灌完成 {total:,} 行")
    return total


def _batched(items, size):
    """把列表切成固定大小的批次（用于逐日修复的 IN 列表控制长度）。"""
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ========================================================================
# Transform helpers
# ========================================================================

def _identity(df: pd.DataFrame) -> pd.DataFrame:
    """恒等变换：源列名与目标列名完全一致时使用。"""
    return df


def _rename_symbol(df: pd.DataFrame) -> pd.DataFrame:
    """仅把 code 改名为 symbol（无其他口径差异的表使用）。"""
    return df.rename(columns={"code": "symbol"})


def _transform_bars_1d(df: pd.DataFrame) -> pd.DataFrame:
    """daily_kline → bars_1d：code→symbol，turn→turnover_rate。

    注意：pct_chg / turnover_rate 必须取源表自身的列，不能用 valuation 的同名列——
    valuation 的 pct_chg / turnover_rate 整体错位一个交易日（实测 002249 的
    valuation 2026-10-28 pct_chg=3.24 实际是 10-29 的涨幅），直接套用会污染动量评分。
    """
    df = df.rename(columns={"code": "symbol", "turn": "turnover_rate"})
    return df[["symbol", "date", "open", "high", "low", "close",
               "volume", "amount", "turnover_rate", "pct_chg"]]


def _transform_securities(df: pd.DataFrame) -> pd.DataFrame:
    """stock_info → securities：code→symbol，is_st 反转成 status，日期空串转 None。

    status 语义：0=ST（停牌/风险警示口径），1=正常 —— 由 is_st 布尔值取反得到。
    空日期（""）转 None 而非保留空串：DuckDB 的 DATE 列无法存空串。
    缺失列统一补 None，保证输出列集合固定。
    """
    df = df.rename(columns={"code": "symbol"})
    df["status"] = df["is_st"].apply(lambda x: 0 if x else 1)
    df.drop(columns=["is_st"], inplace=True)
    df["updated_at"] = pd.Timestamp.now().strftime("%Y-%m-%d")
    for date_col in ["list_date", "delist_date"]:
        if date_col in df.columns:
            # 空串必须转 None，否则 DATE 类型写入失败
            df[date_col] = df[date_col].replace("", None)
    for c in ["name", "industry", "market", "list_date", "delist_date", "status", "updated_at"]:
        if c not in df.columns:
            df[c] = None
    return df[["symbol", "name", "industry", "market", "list_date", "delist_date", "status", "updated_at"]]


def _transform_dividends(df: pd.DataFrame) -> pd.DataFrame:
    """dividend_history 列整体右移一列，按位置重映射：

        code             → 自增 id（丢弃）
        ex_date          → 真实股票代码
        cash_div         → 真实除权日
        stock_div        → 分红方案文本（丢弃）
        share_div        → 每股现金分红
        bonus_share_ratio→ 每股送股比例
    """
    df = df.rename(columns={"ex_date": "symbol"})
    df["ex_date"] = df["cash_div"]
    # 双重合法性校验：除权日必须是 YYYY-MM-DD，代码必须是 6 位数字；
    # 不满足的行说明列位仍然错乱，直接丢弃（宁缺勿错）
    mask = (
        df["ex_date"].notna()
        & df["ex_date"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$")
        & df["symbol"].astype(str).str.match(r"^\d{6}$")
    )
    df = df[mask].copy()
    df["cash_div"] = pd.to_numeric(df["share_div"], errors="coerce").fillna(0.0)
    df["share_div_ratio"] = pd.to_numeric(df["bonus_share_ratio"], errors="coerce").fillna(0.0)
    # 同一股票同一除权日可能有多条分红记录，合并为一条复权因子记录
    df = df.groupby(["symbol", "ex_date"], as_index=False).agg(
        cash_div=("cash_div", "sum"),
        share_div_ratio=("share_div_ratio", "sum"),
    )
    # 复权因子留空：本模块不计算复权，由下游按需生成
    df["sg_ratio"] = 0.0
    df["adj_factor_pre"] = None
    df["adj_factor_post"] = None
    return df[["symbol", "ex_date", "cash_div", "share_div_ratio",
               "sg_ratio", "adj_factor_pre", "adj_factor_post"]]


def _transform_block_trade(df: pd.DataFrame) -> pd.DataFrame:
    """block_trade 迁移：兼容两种源表布局。

    正常布局（当前 SQLite）：code / date / seq / volume / amount —— 直接改名。
    历史右移布局：code=自增 id，date=真实代码，volume=真实日期，
    amount=真实成交量，avg_price=真实成交额 —— 按位置重映射并重排 seq。
    """
    if "seq" in df.columns:
        df = df.rename(columns={"code": "symbol", "date": "trade_date"})
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
        df["seq"] = pd.to_numeric(df["seq"], errors="coerce").fillna(0).astype(int)
        return df[["symbol", "trade_date", "seq", "volume", "amount"]]

    # ---- 历史右移布局兜底 ----
    df = df.rename(columns={
        "date": "symbol",
        "volume": "trade_date",
        "amount": "volume",
        "avg_price": "amount",
    })
    mask = (
        df["trade_date"].notna()
        & df["trade_date"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$")
        & df["symbol"].astype(str).str.match(r"^\d{6}$")
    )
    df = df[mask].copy()
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    # 同一天同一只票可能有多笔大宗交易：按 (成交量, 成交额) 排序后用 seq 编号，
    # 与目标表主键 (symbol, trade_date, seq) 对齐
    df = df.sort_values(["symbol", "trade_date", "volume", "amount"], na_position="last")
    df["seq"] = df.groupby(["symbol", "trade_date"]).cumcount()
    return df[["symbol", "trade_date", "seq", "volume", "amount"]]


def _transform_margin(df: pd.DataFrame) -> pd.DataFrame:
    """margin_trading → margin：code→symbol，数值列强制转数值。

    rzrqjyzl（两融交易总额）在源表不存在，统一置 None（不臆造）。
    """
    df = df.rename(columns={"code": "symbol"})
    df["rzrqjyzl"] = None
    for nc in ["margin_balance", "short_balance", "rzmre", "rzche"]:
        if nc in df.columns:
            # errors='coerce'：非法文本转 NaN，不中断整批
            df[nc] = pd.to_numeric(df[nc], errors="coerce")
    return df[["symbol", "date", "margin_balance", "short_balance", "rzmre", "rzche", "rzrqjyzl"]]


def _transform_hot_stocks(df: pd.DataFrame) -> pd.DataFrame:
    """hot_stocks → hot_stocks：code→symbol，reason 由 topic_tags 同步填充。

    rank / popularity 在源表不存在，统一置 None（不臆造热度排名）。
    """
    df = df.rename(columns={"code": "symbol"})
    # topic_tags 是源表原始列，必须原样保留（消费方 top10_recommend 直接读它）；
    # reason 是早期误把 topic_tags 改名后的字段，保留并同步填充以兼容旧读取方。
    df["reason"] = df["topic_tags"]
    df["rank"] = None
    df["popularity"] = None
    return df[["symbol", "date", "topic_tags", "source", "reason", "rank", "popularity"]]


# ========================================================================
# CLI
# ========================================================================

def main():
    """CLI 入口：可显式传两个路径，也可省略走 stockx.db 的默认路径。"""
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if len(sys.argv) >= 3:
        sqlite_path, duckdb_path = sys.argv[1], sys.argv[2]
    else:
        # 默认路径来自 stockx.db（全项目路径唯一事实源，禁止在此硬编码）
        from stockx.db import SQLITE_PATH, DB_PATH
        sqlite_path, duckdb_path = SQLITE_PATH, DB_PATH

    results = migrate(sqlite_path, duckdb_path)
    print(f"\nTotal: {sum(results.values()):,} rows across {len(results)} tables")


if __name__ == "__main__":
    main()