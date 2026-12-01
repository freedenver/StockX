"""stockx/m1_data/views.py — 旧表名 / 旧列名兼容视图（M1 数据层 · 兼容桥）

【01 模块定位】
  层归属：M1 数据层 · 兼容适配层（视图层，无数据写入）。
  上游依赖：stockx/db.py 的 get_connection()（全项目唯一连接入口，PRM 20-10）。
  下游引用：仍按旧表名（daily_kline / stock_info / ff_daily ...）与旧列名（code）
        查询的历史脚本；新代码应直接用新表名与 symbol 列。
  一句话原则：DuckDB 实表用新命名（bars_1d / valuation / margin ...），
  历史脚本仍按旧表名与旧列名（code）查询，兼容视图是两者之间唯一的桥。

【02 作用与目的】
  表结构重构后（code → symbol、daily_kline → bars_1d 等），若直接改所有历史脚本
  风险高、回归面大。本模块用 CREATE OR REPLACE VIEW 把新表「投影」成旧形状，
  使旧脚本零改动即可继续运行：
    - 列名映射：symbol AS code
    - 表名映射：daily_kline ← bars_1d、weekly_kline ← bars_1w ...
    - 派生列：stock_info 的 is_st 由名称含 "ST" 推断（实表 securities 无该列）
  视图是只读投影，不复制数据，因此不会产生「第二份真相」。

【03 输入 / 输出】
  ensure_views(conn=None) → list[str]（已就绪的视图名列表）
  conn 为 None 时自行取连接并在结束时关闭；传入则复用调用方连接，不关闭。
  直接运行本文件（__main__）会打印就绪的视图清单。

【04 关键口径】
  - 只对「旧表名 ≠ 实表名」的表建视图。同名表（capital_flow / concept_blocks /
    block_trade / peg_valuation ...）无法建同名视图，调用方必须改用新列名 symbol。
  - daily_kline 视图的 turn / pct_chg 取自 **bars_1d 实列**（源自 daily_kline，
    填充率 99.7% / 99.9%），**禁止**改用 valuation 的同名列 ——
    valuation 的 pct_chg / turnover_rate 相对行情错位一个交易日，会造成前视偏差。
  - margin_trading 视图同时暴露两套命名：margin_balance / short_balance（旧）
    与 rzye / rqye（东财），后者是前者的别名，值完全相同。
  - stock_info 的 is_st 是**名称推断**而非真实字段：改名摘帽后历史截面会失真，
    需要精确 ST 状态时须用真实 ST 名单表。
  - 幂等：CREATE OR REPLACE VIEW，可反复执行，不会报「已存在」。

【05 限制与已知缺陷】
  - 视图只是名字映射，**不改变语义**：旧脚本若依赖旧表的列顺序或额外列，
    视图可能缺列而报错，需逐个核对。
  - stock_info 的 is_st 推断用 LIKE '%ST%'，会同时命中 "SST" 等变体，
    也可能误命中名称中恰好含 "ST" 的非 ST 标的（如英文名含 ST 的个股）。
  - ensure_views 失败时（如库被其他进程独占写锁）异常直接抛出，无重试。
  - 视图一旦建立，实表改名/删列会导致视图失效并报错；表结构变更后必须重跑本模块。
  - 本模块不负责删除废弃视图，旧视图会长期留在库中，`information_schema` 会越来越脏。

【06 维护指引】
  - 新增旧表名兼容 → 只在 _VIEWS 字典加一条，禁止在调用方写 IF 判断。
  - 实表改名/改列 → 必须同步更新 _VIEWS 与 docs/architecture.md 的表映射说明。
  - 新增视图前先确认不与实表重名（重名会导致 DROP/建表冲突）。
  - 本模块禁止写入任何数据，只允许 DDL（CREATE OR REPLACE VIEW）。
"""
from __future__ import annotations

from stockx.db import get_connection

# ============================================================================
# 视图定义：键为旧表名，值为 SELECT 语句
# ============================================================================
# 只对"旧表名与实表名不同"的表建视图；同名表（capital_flow / concept_blocks /
# block_trade / peg_valuation ...）无法建同名视图，调用方须改用新列名 symbol。
_VIEWS: dict[str, str] = {
    # pct_chg / turnover_rate 直接取自 bars_1d 实列（源自 daily_kline，填充率 99.7%/99.9%）。
    # 切勿改用 valuation 的同名列：valuation 的 pct_chg / turnover_rate 错位一个交易日。
    "daily_kline": """
        SELECT
            b.symbol AS code,
            b.date,
            b.open,
            b.high,
            b.low,
            b."close",
            b.volume,
            b.amount,
            b.turnover_rate AS turn,
            b.pct_chg
        FROM bars_1d b
    """,
    "weekly_kline": """
        SELECT symbol AS code, date, open, high, low, "close", volume, amount
        FROM bars_1w
    """,
    "daily_valuation": """
        SELECT
            symbol AS code, date,
            pe_ttm, pb_mrq, ps_ttm, pcf_ttm,
            total_mv, circ_mv, turnover_rate, pct_chg, amplitude
        FROM valuation
    """,
    # 旧列名 margin_balance / short_balance / rzmre / rzche 与东财列名 rzye / rqye 并存
    "margin_trading": """
        SELECT
            symbol AS code, date,
            margin_balance, short_balance, rzmre, rzche,
            margin_balance AS rzye,
            short_balance AS rqye,
            rzrqjyzl
        FROM margin
    """,
    # securities 无 is_st，用名称推断（*ST / ST / SST 均含 "ST"）
    "stock_info": """
        SELECT
            symbol AS code, "name", industry, market,
            list_date, delist_date,
            CASE WHEN "name" LIKE '%ST%' THEN 1 ELSE 0 END AS is_st,
            status
        FROM securities
    """,
    "ff_daily": """
        SELECT
            symbol AS code, date,
            main_amount, main_pct, super_amount, super_pct,
            big_amount, big_pct, mid_amount, mid_pct, sml_amount, sml_pct
        FROM fund_flow_daily
    """,
}


def ensure_views(conn=None) -> list[str]:
    """创建（或重建）全部兼容视图，返回已就绪的视图名。

    连接归属约定：conn=None 时本函数自己取连接并负责关闭（own=True）；
    调用方传入 conn 时只复用不关闭 —— 避免关闭上层正在使用的连接。
    commit 是必需的：DuckDB 的 DDL 同样需要提交才能对其他连接可见。
    """
    own = conn is None
    if own:
        conn = get_connection()
    try:
        for name, select in _VIEWS.items():
            # CREATE OR REPLACE 保证幂等：已存在则重建为最新定义
            conn.execute(f'CREATE OR REPLACE VIEW "{name}" AS {select}')
        conn.commit()
        return list(_VIEWS)
    finally:
        # 只关闭自己创建的连接，不越权关闭调用方的连接
        if own:
            conn.close()


if __name__ == "__main__":
    # 自检入口：建视图后打印清单，便于确认桥接是否就绪
    ready = ensure_views()
    print(f"兼容视图就绪（{len(ready)} 个）: {', '.join(ready)}")