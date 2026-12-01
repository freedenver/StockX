"""v3_reader.py — v3 架构统一数据读取层（DuckDB 只读门面）

【01 模块定位】
  层归属：**跨层读取门面**（v3 架构的「读侧唯一入口」）。
  上游依赖：`stockx.db` 的 `connect` / `DB_PATH`（PRM 20-10 唯一连接入口）。
  下游引用：`stock_screener_v3.py` / `stock_recommend_v2.py` /
           `deep_analyze_top10_v2.py` / `sync_fund_flow_v2.py` 等 v3 脚本。
  **v3 脚本一律经本模块读 `stockx.duckdb`，禁止各自拼 SQL 直连**
  —— 这是本模块存在的唯一理由（口径与表名集中一处）。

【02 作用与目的】
  把 DuckDB 的读操作收敛为一组**语义化函数**（`load_kline` / `load_valuation` /
  `load_capital_flow` / `load_peg` / `get_distinct_codes` 等），
  使上层脚本无需知道表名、列名与连接细节。

  函数分组（模块内以分隔线标注）：
    1. **代码列表**：`get_distinct_codes` / `get_all_kline_codes` /
       `get_all_valuation_codes` / `get_all_capital_flow_codes` / `get_all_fund_flow_codes`；
    2. **K 线**：`load_kline`（日线，**LEFT JOIN `valuation` 取换手与涨跌幅**）、
       `load_weekly_kline`（周线）；
    3. **估值**：`load_valuation` / `load_latest_valuation` / `load_all_latest_valuations`；
    4. **资金流**：`load_capital_flow`（净流入口径）/ `load_fund_flow_daily`
       （金额+占比口径）/ `load_etf_share_flow`；
    5. **PEG / 推荐**：`load_peg` / `load_all_peg` / `load_recommendations`；
    6. **两融 / 其他**：`load_margin_trading` / `load_block_trades` /
       `load_dividend_history` / `load_financial_data` / `load_holder_number`；
    7. **元信息**：`get_stock_name` / `get_db_stats` / `get_latest_date`；
    8. **CLI**：`python v3_reader.py` 打印各表行数与标的分数的概览。

【03 输入 / 输出】
  CLI：`python v3_reader.py`（无参数，打印 DB 统计）。
  输出：各 `load_*` 返回 `pandas.DataFrame`（**空数据返回空 DataFrame，不返回 None**）；
       `load_latest_valuation` / `load_peg` / `get_stock_name` 返回 `Optional[dict|str]`。
  退出码：恒 0。

【04 关键口径】
  - **所有查询走 `connect(read_only=True)`**（PRM 20-10：只读场景必须只读打开，
    避免与写入进程争锁）；
  - **`_query` / `_read_sql` 每次调用新建连接（`with` 上下文自动关闭）**：
    **不缓存连接** —— DuckDB 多进程写入时连接不宜长驻，但**单次批量读取会有
    连接建立开销**（批量场景应自行批处理，而非逐只调用 `load_kline`）；
  - **`load_kline` 用 `LEFT JOIN valuation`**：`turn`（换手）与 `pct_chg`
    **来自 `valuation` 表而非 `bars_1d`** —— 因为 `bars_1d` 这两列常为空
    （`sync_kline_tdx.py` 不填估值列）。`LEFT JOIN` 保证 K 线行不因缺估值而丢；
  - **`ORDER BY date DESC LIMIT ?` 再 `sort_values` 升序**：
    **先取最近 N 行、再翻正序** —— 若直接 `ASC LIMIT N` 会取到**最早** N 行；
  - **`get_distinct_codes` 的 `except: return []`**：表缺失时返回空列表（**静默**）；
  - **`load_*` 的 `except: return pd.DataFrame()`**：查询失败与「无数据」**不可区分**
    （这是本模块最大的语义模糊点，见 05 节）；
  - **`DB_PATH` 仅用于 CLI 打印 DB 文件大小**。

【05 限制与已知缺陷】
  - **`except Exception: return pd.DataFrame()` 吞掉所有错误**：
    表名拼错、列不存在、DB 被锁 —— **全部表现为「空数据」**；
    上层无法区分「今天没数据」与「SQL 写错了」（**排障成本极高**）；
  - **`get_distinct_codes` 的 `table` 直接拼进 f-string**（`f'... FROM "{table}"'`）：
    虽加了双引号，但**未做白名单校验**，属**SQL 注入面**
    （当前调用方都是硬编码表名，风险有限但应加白名单）；
  - **无 `as_of` / point-in-time 参数**：所有 `load_*` 都取「最近 N 条」，
    **无法按历史截面读取** —— 回测/复现历史结论**必须**另写查询，
    这使本门面在 point-in-time 场景下**不可用**（与 M 层的 as_of 守卫不兼容）；
  - **`load_kline` 的 `LEFT JOIN` 无 `valuation` 表缺失保护**：表不存在时整条 SQL 抛错
    → 被 `except` 吞成空 DataFrame（表现为「所有股票都没 K 线」，极难排查）；
  - **`days` / `weeks` 参数无上限**：传 `days=10**6` 会把全表读进内存；
  - **`load_all_latest_valuations` / `load_all_peg` 全市场读**：无分页、无缓存，
    每次调用都全表扫描（批量脚本反复调用会显著拖慢）。

【06 维护指引】
  - **必修**：把 `except: return 空` 改为**区分「表/列不存在」（raise）与
    「无数据」（返回空）** —— 当前是排障最大的坑。
  - **必修**：`get_distinct_codes` 的 `table` 加白名单常量（防注入 + 防拼错）。
  - **必修**：如需支持回测，增加 `as_of` 参数版本（`load_kline_as_of` 等），
    与 M 层 point-in-time 守卫口径对齐。
  - **建议**：`days` / `weeks` 加 `min(..., MAX_ROWS)` 上限保护。
  - 新增读取函数**必须**在本模块实现（禁止上层脚本各自拼 SQL），
    并在 `docs/architecture.md` 登记（PRM 10-20）。
"""

from pathlib import Path
from typing import Optional
import pandas as pd

from stockx.db import connect, DB_PATH


def _query(sql: str, params=None) -> list:
    """Execute a read-only query against DuckDB."""
    with connect(read_only=True) as conn:
        if params is not None:
            return conn.execute(sql, params).fetchall()
        return conn.execute(sql).fetchall()


def _read_sql(sql: str, params=None) -> pd.DataFrame:
    """Execute a query and return as DataFrame."""
    with connect(read_only=True) as conn:
        if params is not None:
            return conn.execute(sql, params).df()
        return conn.execute(sql).df()


# ============================================================================
# 代码列表
# ============================================================================

def get_distinct_codes(table: str) -> list[str]:
    """Get all distinct symbol codes from a DuckDB table."""
    try:
        rows = _query(f'SELECT DISTINCT symbol FROM "{table}" ORDER BY symbol')
        return [r[0] for r in rows]
    except Exception:
        return []


def get_all_kline_codes() -> list[str]:
    return get_distinct_codes('bars_1d')


def get_all_valuation_codes() -> list[str]:
    return get_distinct_codes('valuation')


def get_all_capital_flow_codes() -> list[str]:
    return get_distinct_codes('capital_flow')


# ============================================================================
# K线数据
# ============================================================================

def load_kline(code: str, days: int = 120) -> pd.DataFrame:
    """Load recent N days of daily kline.

    Returns DataFrame: date, open, high, low, close, volume, amount, turn, pct_chg
    """
    try:
        df = _read_sql("""
            SELECT
                b.date, b.open, b.high, b.low, b.close, b.volume, b.amount,
                v.turnover_rate AS turn, v.pct_chg
            FROM bars_1d b
            LEFT JOIN valuation v ON b.symbol = v.symbol AND b.date = v.date
            WHERE b.symbol = ?
            ORDER BY b.date DESC
            LIMIT ?
        """, params=[code, days])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


def load_weekly_kline(code: str, weeks: int = 120) -> pd.DataFrame:
    """Load recent N weeks of weekly kline.

    Returns DataFrame: date, open, high, low, close, volume, amount
    """
    try:
        df = _read_sql("""
            SELECT date, open, high, low, close, volume, amount
            FROM bars_1w
            WHERE symbol = ?
            ORDER BY date DESC
            LIMIT ?
        """, params=[code, weeks])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


# ============================================================================
# 估值数据
# ============================================================================

def load_valuation(code: str, days: int = 250) -> pd.DataFrame:
    """Load valuation history. Returns: date, pe_ttm, pb_mrq, ps_ttm, pcf_ttm"""
    try:
        df = _read_sql("""
            SELECT date, pe_ttm, pb_mrq, ps_ttm, pcf_ttm
            FROM valuation
            WHERE symbol = ?
            ORDER BY date DESC
            LIMIT ?
        """, params=[code, days])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


def load_latest_valuation(code: str) -> Optional[dict]:
    """Get the most recent valuation snapshot."""
    try:
        rows = _query("""
            SELECT pe_ttm, pb_mrq, ps_ttm, pcf_ttm
            FROM valuation WHERE symbol = ?
            ORDER BY date DESC LIMIT 1
        """, [code])
        if rows:
            r = rows[0]
            return {'pe_ttm': r[0], 'pb_mrq': r[1], 'ps_ttm': r[2], 'pcf_ttm': r[3]}
        return None
    except Exception:
        return None


def load_all_latest_valuations() -> dict:
    """Load latest valuation for all stocks in one query."""
    result = {}
    try:
        rows = _query("""
            SELECT v.symbol, v.pe_ttm, v.pb_mrq, v.ps_ttm, v.pcf_ttm
            FROM valuation v
            INNER JOIN (
                SELECT symbol, MAX(date) AS max_date
                FROM valuation GROUP BY symbol
            ) latest ON v.symbol = latest.symbol AND v.date = latest.max_date
        """)
        for r in rows:
            result[r[0]] = {'pe_ttm': r[1], 'pb_mrq': r[2], 'ps_ttm': r[3], 'pcf_ttm': r[4]}
    except Exception:
        pass
    return result


# ============================================================================
# 资金流向
# ============================================================================

def load_capital_flow(code: str, days: int = 10) -> pd.DataFrame:
    """Load recent N days of capital flow (legacy schema)."""
    try:
        df = _read_sql("""
            SELECT date, main_net_inflow, main_inflow AS main_net_pct,
                   large_net_inflow, super_large_net_inflow,
                   small_net_inflow, mid_net_inflow
            FROM capital_flow WHERE symbol = ?
            ORDER BY date DESC LIMIT ?
        """, params=[code, days])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


def load_fund_flow_daily(code: str, days: int = 10) -> pd.DataFrame:
    """Load recent N days of fund flow daily."""
    try:
        df = _read_sql("""
            SELECT date, main_amount, main_pct,
                   super_amount, super_pct,
                   big_amount, big_pct,
                   mid_amount, mid_pct,
                   sml_amount, sml_pct
            FROM fund_flow_daily WHERE symbol = ?
            ORDER BY date DESC LIMIT ?
        """, params=[code, days])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


def load_etf_share_flow(days: int = 5) -> pd.DataFrame:
    """Load recent N days of ETF share flow."""
    try:
        df = _read_sql("""
            SELECT fund_code, date, share_total, share_change,
                   est_net_flow, share_unit_verified, market, fund_name
            FROM etf_share_flow
            ORDER BY date DESC, fund_code
            LIMIT ?
        """, params=[days * 1000])
        return df
    except Exception:
        return pd.DataFrame()


def get_all_fund_flow_codes() -> list[str]:
    return get_distinct_codes('fund_flow_daily')


# ============================================================================
# PEG & 推荐（尚未迁移到 DuckDB，未来补充 schema 后启用）
# ============================================================================

def load_peg(code: str) -> Optional[dict]:
    """Load PEG data. (Table peg_valuation not in DuckDB yet.)"""
    return None


def load_all_peg() -> dict:
    return {}


def load_recommendations(limit: int = 100) -> pd.DataFrame:
    return pd.DataFrame()


# ============================================================================
# 融资融券
# ============================================================================

def load_margin_trading(code: str, days: int = 60) -> pd.DataFrame:
    """Load margin trading history for a stock."""
    try:
        df = _read_sql("""
            SELECT date, margin_balance AS rzye, short_balance AS rqye,
                   rzmre AS rzjyts
            FROM margin WHERE symbol = ?
            ORDER BY date DESC LIMIT ?
        """, params=[code, days])
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


# ============================================================================
# 尚未迁移的表（临时返回空结果）
# ============================================================================

def load_block_trades(code: str, days: int = 60) -> pd.DataFrame:
    return pd.DataFrame()


def load_dividend_history(code: str, limit: int = 20) -> pd.DataFrame:
    return pd.DataFrame()


def load_financial_data(code: str, items: Optional[list] = None) -> pd.DataFrame:
    return pd.DataFrame()


def load_holder_number(code: str) -> pd.DataFrame:
    return pd.DataFrame()


# ============================================================================
# 股票名称
# ============================================================================

def get_stock_name(code: str) -> Optional[str]:
    """Get stock name from securities table."""
    try:
        rows = _query("SELECT name FROM securities WHERE symbol = ?", [code])
        return rows[0][0] if rows else None
    except Exception:
        return None


# ============================================================================
# 数据库统计
# ============================================================================

def get_db_stats() -> dict:
    """Get database statistics for all DuckDB tables."""
    stats = {}
    tables_in_duckdb = [
        'bars_1d', 'bars_1w', 'valuation', 'capital_flow',
        'fund_flow_daily', 'etf_share_flow', 'margin',
        'securities', 'adj_factors', 'financials',
    ]
    try:
        with connect(read_only=True) as conn:
            for tbl in tables_in_duckdb:
                try:
                    cnt = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                    try:
                        dc = conn.execute(f'SELECT COUNT(DISTINCT symbol) FROM "{tbl}"').fetchone()[0]
                    except Exception:
                        dc = '-'
                    stats[tbl] = {'rows': cnt, 'stocks': dc}
                except Exception:
                    stats[tbl] = {'rows': 0, 'stocks': 0}
    except Exception:
        pass
    return stats


def get_latest_date(table: str) -> Optional[str]:
    """Get the most recent date in a time-series table."""
    try:
        rows = _query(f'SELECT MAX(date) FROM "{table}"')
        if rows and rows[0][0]:
            d = rows[0][0]
            return str(d) if hasattr(d, 'strftime') else str(d)
        return None
    except Exception:
        return None


# ============================================================================
# CLI stats
# ============================================================================

if __name__ == '__main__':
    stats = get_db_stats()
    print("StockX DuckDB Stats:")
    total = 0
    for t, s in stats.items():
        total += s['rows']
        print(f"  {t:<25s} {s['rows']:>10,d} rows, {str(s['stocks']):>5s} stocks")
    print(f"  {'TOTAL':25s} {total:>10,d}")
    sz = DB_PATH.stat().st_size / 1048576
    print(f"  DB size: {sz:.1f} MB")