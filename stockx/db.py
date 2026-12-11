"""stockx/db.py — 全项目唯一的 DuckDB 连接入口

【01 模块定位】
  层归属：M1 数据层的访问闸门，位于所有业务模块与物理库文件之间。
  上游依赖：duckdb 驱动、标准库 contextlib / pathlib。
  下游引用：几乎全部业务模块与运维脚本（选股、组合、同步、回补、自检）。
  唯一性：本项目禁止业务模块直接 `import duckdb`，一律经本模块取连接（PRM 20-10）。

【02 作用与目的】
  把「库在哪、怎么开、开成什么模式、用完怎么关」四处细节收口到一个文件，
  使库路径变更、连接参数调整、并发策略调整都只改这一处。
  核心价值：只读模式的统一出口 —— 只读连接允许多进程并发读取，
  是多个同步脚本与选股任务同时运行而不互相锁库的前提。

【03 输入 / 输出】
  输入：read_only 布尔开关（默认 False，即可写）。
  输出：duckdb.DuckDBPyConnection 对象；connect() 额外提供上下文管理器语义。
  副作用：会创建/打开磁盘库文件；调用方负责关闭（connect() 自动关闭，get_connection() 不会）。

【04 关键口径】
  路径    —— DB_PATH 与 stockx/m1_data/config.py 的 DUCKDB_PATH 指向同一物理文件
             （data/db/stockx.duckdb）。两处必须始终一致，改动需同步。
  只读    —— 纯查询、报表、自检、选股一律传 read_only=True：
             ① 避免误写；② 多进程并发读不加写锁。
  列名映射 —— 旧 SQLite 用 code，新 DuckDB 用 symbol；COLUMN_MAP 只服务于迁移期
             的列名翻译，新代码禁止依赖它做业务判断。
  表名常量 —— TABLE_* 是防拼写错误的表名常量，禁止在 SQL 里手写表名字符串。

【05 限制与已知缺陷】
  - get_connection() 返回的连接必须由调用方 close()，异常路径易漏关导致句柄泄漏；
    长生命周期代码应优先用 connect() 上下文管理器。
  - 只读模式要求库文件已存在且未被其他进程以可写方式独占打开；
    首次建库（库文件不存在）时不能传 read_only=True。
  - DuckDB 同一时刻只允许一个可写连接。两个 --apply 同步任务并发会冲突，
    需靠上层脚本的进程锁（如 sync_cb_bond.py 的 lock）规避，本模块不提供锁。
  - COLUMN_MAP 目前只有 code→symbol 一条，迁移完成后应删除。

【06 维护指引】
  - 改 DB_PATH → 必须同步 stockx/m1_data/config.py 的 DUCKDB_PATH，并更新 SCHEMA.md。
  - 新增表名常量 → 同步 stockx/m1_data/schemas.py 的建表语句与 SCHEMA.md。
  - 本模块不得引入任何业务逻辑或数据清洗逻辑，只做连接管理。
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import duckdb

# ============================================================================
# 路径
# ============================================================================
# 项目根：本文件位于 <root>/stockx/db.py，向上两级即根
_BASE = Path(__file__).resolve().parent.parent
DB_PATH = _BASE / 'data' / 'db' / 'stockx.duckdb'
# 旧 SQLite 路径，仅保留用于迁移
SQLITE_PATH = _BASE / 'data' / 'db' / 'stockx_v3.db'


def get_connection(*, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """获取 DuckDB 数据库连接。

    Args:
        read_only: 是否以只读模式打开（并发安全，允许多个读进程同时访问）。
                   纯查询场景必须传 True（PRM 20-10）。

    Returns:
        duckdb.DuckDBPyConnection —— 调用方负责 close()。

    注意：
        - 不再需要 PRAGMA journal_mode / synchronous 等 SQLite 专有配置
        - DuckDB 自带写入优化，无需手动调优
        - 库文件尚不存在时不可传 read_only=True，否则打开失败
    """
    return duckdb.connect(str(DB_PATH), read_only=read_only)


@contextmanager
def connect(*, read_only: bool = False):
    """上下文管理器形式的数据库连接，退出时保证关闭（含异常路径）。

    Usage:
        with connect(read_only=True) as conn:
            rows = conn.execute(...).fetchall()
    """
    conn = get_connection(read_only=read_only)
    try:
        yield conn
    finally:
        # 无论正常退出还是抛异常都关闭，避免句柄泄漏
        conn.close()


# ============================================================================
# 列名映射：旧 SQLite 列名 → 新 DuckDB 列名
# ============================================================================
# DuckDB schema (schemas.py) 中主键名为 symbol，旧 SQLite 用 code。
# 仅迁移期使用，新代码禁止依赖。
COLUMN_MAP = {
    'code': 'symbol',
}

# 常用表名常量，防止拼写错误。新增表必须在此登记并在 schemas.py 建表。
TABLE_BARS_1D = 'bars_1d'
TABLE_BARS_1W = 'bars_1w'
TABLE_VALUATION = 'valuation'
TABLE_MARGIN = 'margin'
TABLE_ADJ_FACTORS = 'adj_factors'
TABLE_SECURITIES = 'securities'
TABLE_FUND_FLOW_DAILY = 'fund_flow_daily'
TABLE_ETF_SHARE_FLOW = 'etf_share_flow'
TABLE_CAPITAL_FLOW = 'capital_flow'
TABLE_FINANCIALS = 'financials'
TABLE_HOT_STOCKS = 'hot_stocks'
TABLE_RECOMMEND_POOL = 'recommend_pool'
TABLE_UZI_REVIEW = 'uzi_review'
TABLE_STOCK_RECOMMEND_V2 = 'stock_recommend_v2'