"""stockx/m1_data/schemas.py — M1 数据层表结构定义（唯一 Schema 事实源）

【01 模块定位】
  层归属：M1 数据层的「数据长什么样」定义层，位于存储实现（storage/）之上、业务模块之下。
  上游依赖：仅标准库 enum / dataclasses / typing，无第三方依赖、无 I/O。
  下游引用：stockx/m1_data/storage/duckdb.py（建表/写入）、stockx/m1_data/views.py、
            stockx/m1_data/migrate.py、各 sync_*.py（写入前取列定义）。
  权威性：本文件是全项目表结构的唯一事实源。SQL 里的表名与列名以本文件为准，
          `SCHEMA.md` 是它的文档镜像，两者不一致时以本文件为准并修文档。

【02 作用与目的】
  Schema 只回答「数据长什么样」：列名、类型、主键、日期列。
  它刻意不包含任何策略相关列（评分、排名、阈值、信号），
  以此保证同一张表可被不同策略复用，且数据层与策略层不产生耦合。
  设计收益：来源（腾讯/东财/通达信）与增量策略变化时，下游查询代码无需改动。

【03 输入 / 输出】
  输入：无。纯声明式定义，模块 import 时不建表、不连库。
  输出：① DataType 枚举（跨市场数据类型中枢）；
        ② TableSchema 冻结数据类（单表结构）；
        ③ 若干 TABLE_* 实例；
        ④ 汇总索引 ALL_SCHEMAS / AUX_SCHEMAS / SCHEMA_BY_NAME / SCHEMA_BY_TYPE。

【04 关键口径】
  三张清单的职责分工（易混，务必区分）：
    ALL_SCHEMAS —— 核心表（12 张）。init_schema 只按此清单建表。
    AUX_SCHEMAS —— 辅助表（15 张）。不参与自动建表，由各自同步脚本自行建/写。
    两者互不重叠，同一张表禁止同时出现在两个清单里。
  SCHEMA_BY_NAME / SCHEMA_BY_TYPE —— 只索引 ALL_SCHEMAS，即查不到辅助表。
    按名查辅助表会 KeyError，调用方必须自行处理。
  SCHEMA_BY_TYPE 排除 sync_watermark：水位表不承载业务数据类型，
    若纳入会与 A_STOCK_LIST 等类型发生一对一映射冲突。
  主键口径 —— primary_key 必须覆盖全部业务唯一维度：
    日频表 (symbol, date)；大宗交易额外加 seq（同日同股多笔成交）；
    快照类表（stock_snapshot）无日期维度，每日覆盖写，主键仅 symbol。
  复权口径 —— bars_1d / bars_1w 存原始价，复权因子单独存 adj_factors，
    查询时动态复权；禁止在 K 线表内混存前复权价。
  退市口径 —— securities 保留已退市标的的 list_date / delist_date / status，
    以保证历史成分可追溯，禁止物理删除退市记录。

【05 限制与已知缺陷】
  - TableSchema.columns 的类型标注写成了 `tuple[str, ...]`，实际承载的是
    (列名, SQL 类型) 二元组序列，标注与实际不符（历史遗留，未修改以免影响类型检查下游）。
  - AUX_SCHEMAS 中的表没有 date_column 全量校验，辅助表的时间口径由各自同步脚本负责，
    本文件不提供统一校验。
  - TABLE_CB_BOND_DAILY 的 data_type 借用 A_STOCK_LIST，因为转债没有独立枚举值；
    这会导致 SCHEMA_BY_TYPE 无法按类型反查转债表，需要按名查。
  - remain_scale_yi 是「发行规模」近似「剩余规模」，转债部分回售/转股后实际剩余会偏小，
    双低筛选使用时须知晓该偏差（SSM 25-71 已在报告口径中标注）。
  - block_trade 的 seq 依赖上游 SQLite 的行序，跨源重建时 seq 可能变化，
    不适合作为跨源比对的稳定键。

【06 维护指引】
  - 新增表：① 在本文件定义 TableSchema；② 决定归 ALL_SCHEMAS 还是 AUX_SCHEMAS；
    ③ 同步 stockx/db.py 的 TABLE_* 常量；④ 更新 SCHEMA.md；⑤ 写入 docs/CHANGELOG.md。
  - 改列：必须同步 SCHEMA.md、对应同步脚本的写入列、以及依赖该列的查询。
  - 禁止在本文件加入任何策略列（评分/排名/阈值/信号），策略字段应留在策略层或结果表。
"""
from __future__ import annotations

from enum import Enum
from dataclasses import dataclass
from typing import Sequence


# ============================================================================
# 数据类型枚举（中枢）
# ============================================================================
class DataType(str, Enum):
    """所有数据类型的中枢枚举。下游模块通过此枚举引用数据，不关心来源。"""
    # A股
    A_STOCK_LIST = "a_stock_list"
    A_DAILY_KLINE = "a_daily_kline"
    A_WEEKLY_KLINE = "a_weekly_kline"
    A_MONTHLY_KLINE = "a_monthly_kline"
    A_ADJ_FACTOR = "a_adj_factor"
    A_VALUATION = "a_valuation"
    A_FINANCIALS = "a_financials"
    A_CAPITAL_FLOW = "a_capital_flow"
    A_ETF_SHARE_FLOW = "a_etf_share_flow"
    A_NORTH_FLOW = "a_north_flow"
    A_MARGIN = "a_margin"
    A_LHB = "a_lhb"
    A_INDUSTRY_BOARD = "a_industry_board"
    A_CONCEPT_BOARD = "a_concept_board"
    A_HOT_STOCKS = "a_hot_stocks"
    # 港股
    H_STOCK_LIST = "h_stock_list"
    H_DAILY_KLINE = "h_daily_kline"
    # 美股
    U_STOCK_LIST = "u_stock_list"
    U_DAILY_KLINE = "u_daily_kline"
    # 元数据
    SYNC_WATERMARK = "sync_watermark"


# ============================================================================
# 表结构定义
# ============================================================================

@dataclass(frozen=True)
class TableSchema:
    """一个本地数据表的结构定义。

    下游模块不关心来源、不关心增量/全量策略——只关心这里定义的列。
    """
    name: str
    data_type: DataType
    primary_key: tuple[str, ...]
    columns: tuple[str, ...]  # (col_name, sql_type) pairs
    date_column: str | None = None
    description: str = ""


# ============================================================================
# 核心表定义
# ============================================================================

TABLE_BARS_1D = TableSchema(
    name="bars_1d",
    data_type=DataType.A_DAILY_KLINE,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",   "VARCHAR NOT NULL"),
        ("date",     "DATE NOT NULL"),
        ("open",     "DOUBLE"),
        ("high",     "DOUBLE"),
        ("low",      "DOUBLE"),
        ("close",    "DOUBLE"),
        ("volume",   "DOUBLE"),
        ("amount",   "DOUBLE"),
        ("turnover_rate", "DOUBLE"),
        ("pct_chg",  "DOUBLE"),
    ),
    description="A股日K线。复权因子单独维护于adj_factors表，查询时动态复权。",
)

TABLE_BARS_1W = TableSchema(
    name="bars_1w",
    data_type=DataType.A_WEEKLY_KLINE,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",   "VARCHAR NOT NULL"),
        ("date",     "DATE NOT NULL"),
        ("open",     "DOUBLE"),
        ("high",     "DOUBLE"),
        ("low",      "DOUBLE"),
        ("close",    "DOUBLE"),
        ("volume",   "DOUBLE"),
        ("amount",   "DOUBLE"),
    ),
    description="A股周K线。从日K线聚合或直接从源获取。",
)

TABLE_SECURITIES = TableSchema(
    name="securities",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol",),
    date_column=None,
    columns=(
        ("symbol",      "VARCHAR NOT NULL"),
        ("name",        "VARCHAR"),
        ("industry",    "VARCHAR"),
        ("list_date",   "DATE"),
        ("delist_date", "DATE"),
        ("status",      "INTEGER"),  # 1=正常, 0=退市
        ("market",      "VARCHAR"),  # "SH" / "SZ" / "BJ"
        ("updated_at",  "DATE"),
    ),
    description="A股证券主数据。历史成分可追溯（保留已退市标的的list_date/delist_date）。",
)

TABLE_ADJ_FACTORS = TableSchema(
    name="adj_factors",
    data_type=DataType.A_ADJ_FACTOR,
    primary_key=("symbol", "ex_date"),
    date_column="ex_date",
    columns=(
        ("symbol",          "VARCHAR NOT NULL"),
        ("ex_date",         "DATE NOT NULL"),
        ("cash_div",        "DOUBLE"),
        ("share_div_ratio", "DOUBLE"),
        ("sg_ratio",        "DOUBLE"),
        ("adj_factor_pre",  "DOUBLE"),
        ("adj_factor_post", "DOUBLE"),
    ),
    description=(
        "复权因子表。由pytdx get_xdxr_info获取除权除息数据，本地推算前后复权因子。"
        "**单位**：cash_div 是「每 10 股派现（元，税前）」，不是每股 —— 转股息率必须 "
        "÷10÷股价（见 stockx.units.CASH_DIV_PER_SHARES）；share_div_ratio / sg_ratio 是「每 10 股」。"
    ),
)

TABLE_VALUATION = TableSchema(
    name="valuation",
    data_type=DataType.A_VALUATION,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("date",         "DATE NOT NULL"),
        ("pe_ttm",       "DOUBLE"),
        ("pb_mrq",       "DOUBLE"),
        ("ps_ttm",       "DOUBLE"),
        ("pcf_ttm",      "DOUBLE"),
        ("total_mv",     "DOUBLE"),
        ("circ_mv",      "DOUBLE"),
        ("turnover_rate","DOUBLE"),
        ("pct_chg",      "DOUBLE"),
        ("amplitude",    "DOUBLE"),
    ),
    description=(
        "A股日频估值指标。PE/PB/市值/换手率等。"
        "**单位**：total_mv / circ_mv 是「亿元」（不是元）；turnover_rate / pct_chg / amplitude 是百分数。"
        "与 financials_raw.value（元）混算前必须经 stockx.units 换算。"
    ),
)

TABLE_FINANCIALS = TableSchema(
    name="financials",
    data_type=DataType.A_FINANCIALS,
    primary_key=("symbol", "report_date"),
    date_column="report_date",
    columns=(
        ("symbol",         "VARCHAR NOT NULL"),
        ("report_date",    "DATE NOT NULL"),
        ("roe",            "DOUBLE"),
        ("net_margin",     "DOUBLE"),
        ("gross_margin",   "DOUBLE"),
        ("revenue",        "DOUBLE"),
        ("net_profit",     "DOUBLE"),
        ("revenue_growth", "DOUBLE"),
        ("eps",            "DOUBLE"),
        ("bps",            "DOUBLE"),
        ("debt_ratio",     "DOUBLE"),
        ("current_ratio",  "DOUBLE"),
        # v5.5.7 新增：口径标注列（见 scripts/build_financials_wide.py 04 节）
        ("revenue_growth_ttm", "DOUBLE"),
        ("flow_basis",     "VARCHAR"),
    ),
    description=(
        "A股财务报表宽表。按报告期存储；流量科目优先 TTM，TTM 不可算时回退同期累计并由 "
        "flow_basis 标注；revenue_growth 恒为累计同比（YTD YoY）。"
    ),
)

TABLE_WATERMARK = TableSchema(
    name="sync_watermark",
    data_type=DataType.SYNC_WATERMARK,
    primary_key=("data_type", "symbol"),
    date_column=None,
    columns=(
        ("data_type",  "VARCHAR NOT NULL"),
        ("symbol",     "VARCHAR NOT NULL DEFAULT '*'"),
        ("last_date",  "DATE"),
        ("source",     "VARCHAR"),
        ("rows_written","INTEGER"),
        ("updated_at", "TIMESTAMP"),
    ),
    description="同步水位线。M8可观测性层通过此表监控数据新鲜度。'*'=全量类数据。",
)

TABLE_MARGIN = TableSchema(
    name="margin",
    data_type=DataType.A_MARGIN,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",        "VARCHAR NOT NULL"),
        ("date",          "DATE NOT NULL"),
        ("margin_balance", "DOUBLE"),
        ("short_balance", "DOUBLE"),
        ("rzmre",         "DOUBLE"),
        ("rzche",         "DOUBLE"),
        ("rzrqjyzl",     "DOUBLE"),
    ),
    description="融资融券数据。包含融资余额、融券余额、融资买入额。",
)

TABLE_CAPITAL_FLOW = TableSchema(
    name="capital_flow",
    data_type=DataType.A_CAPITAL_FLOW,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",               "VARCHAR NOT NULL"),
        ("date",                 "DATE NOT NULL"),
        ("main_net_inflow",      "DOUBLE"),
        ("main_inflow",          "DOUBLE"),
        ("main_outflow",         "DOUBLE"),
        ("small_net_inflow",     "DOUBLE"),
        ("mid_net_inflow",       "DOUBLE"),
        ("large_net_inflow",     "DOUBLE"),
        ("super_large_net_inflow","DOUBLE"),
    ),
    description="A股资金流向（旧版 schema，保留兼容）。新版见 TABLE_FUND_FLOW_DAILY。",
)

TABLE_FUND_FLOW_DAILY = TableSchema(
    name="fund_flow_daily",
    data_type=DataType.A_CAPITAL_FLOW,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("date",         "DATE NOT NULL"),
        ("main_amount",  "DOUBLE"),   # 主力净流入（元）
        ("main_pct",     "DOUBLE"),   # 主力净流入占比（%）
        ("super_amount", "DOUBLE"),   # 超大单净流入（元）
        ("super_pct",    "DOUBLE"),   # 超大单净流入占比（%）
        ("big_amount",   "DOUBLE"),   # 大单净流入（元）
        ("big_pct",      "DOUBLE"),   # 大单净流入占比（%）
        ("mid_amount",   "DOUBLE"),   # 中单净流入（元）
        ("mid_pct",      "DOUBLE"),   # 中单净流入占比（%）
        ("sml_amount",   "DOUBLE"),   # 小单净流入（元）
        ("sml_pct",      "DOUBLE"),   # 小单净流入占比（%）
    ),
    description="A股个股资金流日线。双源降级：AKShare优先 → EM直连兜底。单位：元。",
)

TABLE_ETF_SHARE_FLOW = TableSchema(
    name="etf_share_flow",
    data_type=DataType.A_ETF_SHARE_FLOW,
    primary_key=("fund_code", "date"),
    date_column="date",
    columns=(
        ("fund_code",            "VARCHAR NOT NULL"),
        ("date",                 "DATE NOT NULL"),
        ("share_total",          "DOUBLE"),   # 当日总份额
        ("share_change",         "DOUBLE"),   # 份额变化（正=申购，负=赎回）
        ("est_net_flow",         "DOUBLE"),   # 估算净流入（份额变化×净值，待接入净值数据后填充）
        ("share_unit_verified",  "INTEGER"),  # 量纲是否已验证（1=是, 0=否）
        ("market",               "VARCHAR"),  # SSE / SZSE
        ("fund_name",            "VARCHAR"),  # 基金名称
    ),
    description="ETF份额日度变化。源：上交所fund_etf_scale_sse + 深交所fund_scale_daily_szse。排除货币ETF。",
)

TABLE_HOT_STOCKS = TableSchema(
    name="hot_stocks",
    data_type=DataType("a_hot_stocks"),
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",     "VARCHAR NOT NULL"),
        ("date",       "DATE NOT NULL"),
        ("topic_tags", "VARCHAR"),
        ("source",     "VARCHAR"),
        ("reason",     "VARCHAR"),
        ("rank",       "INTEGER"),
        ("popularity", "DOUBLE"),
    ),
    description="热门股票/人气榜单。topic_tags 为原始涨停题材标签；reason 保留旧字段兼容。",
)


# ============================================================================
# 辅助表定义（SQLite 遗留表 → DuckDB 的落点）
#
# 这些表不属于 M1 核心 schema 契约（不进 ALL_SCHEMAS），仅由
# stockx/m1_data/migrate.py 创建与写入，供策略层按需查询。
# ============================================================================

TABLE_CONCEPT_BLOCKS = TableSchema(
    name="concept_blocks",
    data_type=DataType.A_CONCEPT_BOARD,
    primary_key=("symbol", "concept_type", "concept_name"),
    date_column=None,
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("concept_type", "VARCHAR NOT NULL"),
        ("concept_name", "VARCHAR NOT NULL"),
        ("change_pct",   "DOUBLE"),
        ("source",       "VARCHAR"),
        ("updated_at",   "VARCHAR"),
    ),
    description="个股所属概念/行业板块。concept_type 区分 concept 与 industry。",
)

TABLE_FINANCIALS_RAW = TableSchema(
    name="financials_raw",
    data_type=DataType.A_FINANCIALS,
    primary_key=("symbol", "report_date", "item_code"),
    date_column="report_date",
    columns=(
        ("symbol",      "VARCHAR NOT NULL"),
        ("report_date", "DATE NOT NULL"),
        ("item_code",   "VARCHAR NOT NULL"),
        ("value",       "DOUBLE"),
        ("yoy_change",  "DOUBLE"),
    ),
    description="财务科目明细（EAV 形式）。item_code 为中文科目名，供 financials 派生。",
)

TABLE_HOLDER_NUMBER = TableSchema(
    name="holder_number",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "report_date"),
    date_column="report_date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("report_date",  "DATE NOT NULL"),
        ("holder_count", "INTEGER"),
        ("change_num",   "INTEGER"),
        ("change_ratio", "DOUBLE"),
        ("avg_shares",   "DOUBLE"),
    ),
    description="股东户数。report_date 为披露截止日。",
)

TABLE_HSGT_FLOW = TableSchema(
    name="hsgt_flow",
    data_type=DataType.A_NORTH_FLOW,
    primary_key=("date",),
    date_column="date",
    columns=(
        ("date",               "DATE NOT NULL"),
        ("net_buy_amount",     "DOUBLE"),
        ("buy_turnover",       "DOUBLE"),
        ("sell_turnover",      "DOUBLE"),
        ("cumulative_net_buy", "DOUBLE"),
        ("daily_inflow",       "DOUBLE"),
        ("balance",            "DOUBLE"),
        ("market_value",       "DOUBLE"),
        ("hs300",              "DOUBLE"),
        ("hs300_change",       "DOUBLE"),
    ),
    description="沪深港通（北向）资金流日线，含沪深300同步指标。",
)

TABLE_LOCKUP_EXPIRY = TableSchema(
    name="lockup_expiry",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "unlock_date", "unlock_type", "source"),
    date_column="unlock_date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("unlock_date",  "DATE NOT NULL"),
        ("unlock_type",  "VARCHAR NOT NULL"),
        ("unlock_ratio", "DOUBLE"),
        ("source",       "VARCHAR NOT NULL"),
    ),
    description="限售股解禁日历。unlock_ratio 为解禁比例（占总股本）。",
)

TABLE_PEG_VALUATION = TableSchema(
    name="peg_valuation",
    data_type=DataType.A_VALUATION,
    primary_key=("symbol", "calc_date"),
    date_column="calc_date",
    columns=(
        ("symbol",     "VARCHAR NOT NULL"),
        ("calc_date",  "DATE NOT NULL"),
        ("peg",        "DOUBLE"),
        ("eps_yoy",    "DOUBLE"),
        ("latest_eps", "DOUBLE"),
    ),
    description="PEG 估值快照。原为 DuckDB 中的空壳视图，迁移后改为实表。",
)

TABLE_PROFIT_FORECAST = TableSchema(
    name="profit_forecast",
    data_type=DataType.A_FINANCIALS,
    primary_key=("symbol", "retrieved_date", "fiscal_year"),
    date_column="retrieved_date",
    columns=(
        ("symbol",         "VARCHAR NOT NULL"),
        ("retrieved_date", "DATE NOT NULL"),
        ("fiscal_year",    "DOUBLE NOT NULL"),
        ("eps_avg",        "DOUBLE"),
        ("eps_low",        "DOUBLE"),
        ("eps_high",       "DOUBLE"),
        ("analysts",       "INTEGER"),
        ("source",         "VARCHAR"),
    ),
    description="机构一致预期 EPS（按预测年度）。",
)

TABLE_STOCK_RECOMMENDATION = TableSchema(
    name="stock_recommendation",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "rank_date"),
    date_column="rank_date",
    columns=(
        ("symbol",          "VARCHAR NOT NULL"),
        ("rank_date",       "DATE NOT NULL"),
        ("name",            "VARCHAR"),
        ("price",           "DOUBLE"),
        ("pe_ttm",          "DOUBLE"),
        ("pb_mrq",          "DOUBLE"),
        ("peg",             "DOUBLE"),
        ("growth_rate",     "DOUBLE"),
        ("main_net_inflow", "DOUBLE"),
        ("pct_5d",          "DOUBLE"),
        ("pct_20d",         "DOUBLE"),
        ("total_score",     "DOUBLE"),
        ("reasons",         "VARCHAR"),
        ("analysis_date",   "DATE"),
    ),
    description="选股器每日推荐结果（含评分与理由）。",
)

TABLE_RECOMMEND_POOL = TableSchema(
    name="recommend_pool",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "rec_date", "logic_code"),
    date_column="rec_date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("rec_date",     "DATE NOT NULL"),
        ("logic_code",   "VARCHAR NOT NULL"),
        ("logic_text",   "VARCHAR"),
        ("name",         "VARCHAR"),
        ("price",        "DOUBLE"),
        ("entry_low",    "DOUBLE"),
        ("entry_high",   "DOUBLE"),
        ("stop_loss",    "DOUBLE"),
        ("target1",      "DOUBLE"),
        ("target2",      "DOUBLE"),
        ("risk_reward",  "DOUBLE"),
        ("pe_ttm",       "DOUBLE"),
        ("pe_pct",       "DOUBLE"),
        ("div_yield",    "DOUBLE"),
        ("roe",          "DOUBLE"),
        ("total_shares", "DOUBLE"),
        ("eps",          "DOUBLE"),
        ("bps",          "DOUBLE"),
        ("score",        "DOUBLE"),
        ("created_at",   "TIMESTAMP"),
    ),
    description=(
        "推荐股票池（`stockx/recommend_pool.py` 产出）：按「推荐日 + 选股逻辑」记录"
        "标的与价位方案（现价 / 买入区间 / 止损 / 目标1 / 目标2 / 盈亏比）及估值质量"
        "（PE / PE 分位 / 股息率 / ROE / 总股本 / EPS / BPS）。"
        "同一标的同一推荐日可因多条逻辑各占一行，故主键含 logic_code。"
        "PE 分位为 0~100 的百分数；股息率为百分数；总股本单位为亿股。"
    ),
)

TABLE_STOCK_SNAPSHOT = TableSchema(
    name="stock_snapshot",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol",),
    date_column=None,
    columns=(
        ("symbol",     "VARCHAR NOT NULL"),
        ("name",       "VARCHAR"),
        ("close",      "DOUBLE"),
        ("change",     "DOUBLE"),
        ("change_pct", "DOUBLE"),
        ("volume",     "DOUBLE"),
        ("amount",     "DOUBLE"),
        ("turnover",   "DOUBLE"),
        ("pe_ttm",     "DOUBLE"),
        ("pb",         "DOUBLE"),
        ("total_mv",   "DOUBLE"),
        ("circ_mv",    "DOUBLE"),
    ),
    description="个股最新行情快照（无日期维度，每日覆盖）。",
)

TABLE_BLOCK_TRADE = TableSchema(
    name="block_trade",
    data_type=DataType.A_LHB,
    primary_key=("symbol", "trade_date", "seq"),
    date_column="trade_date",
    columns=(
        ("symbol",     "VARCHAR NOT NULL"),
        ("trade_date", "DATE NOT NULL"),
        ("seq",        "INTEGER NOT NULL"),
        ("volume",     "DOUBLE"),
        ("amount",     "DOUBLE"),
    ),
    description=(
        "大宗交易明细。SQLite 源表存在整体右移一列的问题（首列为自增 id），"
        "迁移时按实际语义重映射；同日同股存在多笔成交，故用 seq 作为组内序号保证主键唯一。"
    ),
)


TABLE_CB_BOND_DAILY = TableSchema(
    name="cb_bond_daily",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "date"),
    date_column="date",
    columns=(
        ("symbol",          "VARCHAR NOT NULL"),
        ("date",            "DATE NOT NULL"),
        ("name",            "VARCHAR"),
        ("stock_code",      "VARCHAR"),
        ("price",           "DOUBLE"),
        ("conv_price",      "DOUBLE"),
        ("conv_value",      "DOUBLE"),
        ("premium_pct",     "DOUBLE"),
        ("double_low",      "DOUBLE"),
        ("rating",          "VARCHAR"),
        ("remain_scale_yi", "DOUBLE"),
    ),
    description=(
        "可转债日度快照（东财 RPT_BOND_CB_LIST 全量）。双低策略输入："
        "价格 + 转股溢价率 = 双低值。remain_scale_yi 取发行规模作为剩余规模近似值。"
    ),
)


TABLE_LHB_DETAIL = TableSchema(
    name="lhb_detail",
    data_type=DataType.A_LHB,
    primary_key=("symbol", "trade_date", "seq"),
    date_column="trade_date",
    columns=(
        ("symbol",        "VARCHAR NOT NULL"),
        ("trade_date",    "DATE NOT NULL"),
        ("seq",           "INTEGER NOT NULL"),
        ("name",          "VARCHAR"),
        ("close",         "DOUBLE"),
        ("change_pct",    "DOUBLE"),
        ("turnover_rate", "DOUBLE"),
        ("net_buy_amt",   "DOUBLE"),
        ("buy_amt",       "DOUBLE"),
        ("sell_amt",      "DOUBLE"),
        ("deal_amt",      "DOUBLE"),
        ("reason",        "VARCHAR"),
        ("explain",       "VARCHAR"),
        ("market",        "VARCHAR"),
        ("source",        "VARCHAR"),
    ),
    description=(
        "龙虎榜明细（东财 RPT_DAILYBILLBOARD_DETAILSNEW）。同一标的同一交易日"
        "可因不同上榜原因产生多条明细，故用 seq 作为组内序号保证主键唯一；"
        "「上榜次数」按 (symbol, trade_date) 去重后统计，不按明细行数统计。"
    ),
)

TABLE_SCREEN_PEG_RESULT = TableSchema(
    name="screen_peg_result",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "trade_date"),
    date_column="trade_date",
    columns=(
        ("symbol",            "VARCHAR NOT NULL"),
        ("trade_date",        "DATE NOT NULL"),
        ("name",              "VARCHAR"),
        ("price",             "DOUBLE"),
        ("pe_ttm",            "DOUBLE"),
        ("peg",               "DOUBLE"),
        ("digest_years",      "DOUBLE"),
        ("analyst_count",     "INTEGER"),
        ("topic_tags",        "VARCHAR"),
        ("main_net_inflow",   "DOUBLE"),
        ("lhb_times",         "INTEGER"),
        ("lockup_warning",    "VARCHAR"),
        ("margin_balance",    "DOUBLE"),
        ("holder_change_pct", "DOUBLE"),
        ("rank",              "INTEGER"),
        ("generated_at",      "VARCHAR"),
    ),
    description=(
        "PEG 优先口径选股结果（`screen_peg_export.py` 产出）：C1–C7 闸门通过后"
        "叠加六条附加闸门的最终名单，含排序名次与生成时间戳；金额列单位为元。"
    ),
)


TABLE_UZI_REVIEW = TableSchema(
    name="uzi_review",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "rec_date"),
    date_column="rec_date",
    columns=(
        ("symbol",                 "VARCHAR NOT NULL"),
        ("rec_date",               "DATE NOT NULL"),
        ("name",                   "VARCHAR"),
        ("industry",               "VARCHAR"),
        ("price",                  "DOUBLE"),
        ("pe_ttm",                 "DOUBLE"),
        ("pb",                     "DOUBLE"),
        ("market_cap_yi",          "DOUBLE"),
        ("turnover",               "DOUBLE"),
        ("pe_quantile",            "VARCHAR"),
        ("pe_5y_median",           "DOUBLE"),
        ("revenue_ttm_yi",         "DOUBLE"),
        ("net_profit_ttm_yi",      "DOUBLE"),
        ("roe",                    "VARCHAR"),
        ("net_margin",             "VARCHAR"),
        ("debt_ratio",             "DOUBLE"),
        ("revenue_growth",         "VARCHAR"),
        ("stage",                  "VARCHAR"),
        ("rsi",                    "VARCHAR"),
        ("trap_level",             "VARCHAR"),
        ("uzi_fundamental_score",  "DOUBLE"),
        ("uzi_consensus",          "DOUBLE"),
        ("uzi_verdict",            "VARCHAR"),
        ("consensus_valid",        "BOOLEAN"),
        ("consensus_warning",      "VARCHAR"),
        ("hollow_pct",             "DOUBLE"),
        ("signal_bullish",         "INTEGER"),
        ("signal_neutral",         "INTEGER"),
        ("signal_bearish",         "INTEGER"),
        ("signal_skip",            "INTEGER"),
        ("vote_strongly_buy",      "INTEGER"),
        ("vote_buy",               "INTEGER"),
        ("vote_watch",             "INTEGER"),
        ("vote_wait",              "INTEGER"),
        ("vote_avoid",             "INTEGER"),
        ("vote_na",                "INTEGER"),
        ("vote_skip",              "INTEGER"),
        ("uzi_mark",               "VARCHAR"),
        ("uzi_pass",               "BOOLEAN"),
        ("uzi_dir_mark",           "VARCHAR"),
        ("uzi_dir_pass",           "BOOLEAN"),
        ("model_invalid",          "BOOLEAN"),
        ("excluded_investors",     "INTEGER"),
        ("consensus_before_prune", "DOUBLE"),
        ("dcf_intrinsic",          "DOUBLE"),
        ("dcf_safety_margin_pct",  "DOUBLE"),
        ("lbo_irr_pct",            "DOUBLE"),
        ("research_rating",        "VARCHAR"),
        ("target_price",           "DOUBLE"),
        ("upside_pct",             "DOUBLE"),
        ("uzi_pass_checks",        "VARCHAR"),
        ("uzi_dir_checks",         "VARCHAR"),
        ("school_scores",          "VARCHAR"),
        ("top_bullish",            "VARCHAR"),
        ("top_bearish",            "VARCHAR"),
        ("model_invalid_flags",    "VARCHAR"),
        ("generated_at",           "TIMESTAMP"),
    ),
    description=(
        "UZI 66 人评委复核结果（`_uzi_local_eval.py` 产出，由 `stockx/result_store.py` 落库）："
        "按 (标的, 推荐日) 记录 UZI 基本面分、66 人共识分、两套标记（U 动作口径 / D 方向口径）、"
        "方向票与动作票分布、DCF/研究目标价，以及 checks / school_scores / top 投资人等 JSON 明细。"
        "共识分与 recommend_pool.score 是两套独立体系，禁止加权合并。"
    ),
)

TABLE_STOCK_RECOMMEND_V2 = TableSchema(
    name="stock_recommend_v2",
    data_type=DataType.A_STOCK_LIST,
    primary_key=("symbol", "rank_date"),
    date_column="rank_date",
    columns=(
        ("symbol",       "VARCHAR NOT NULL"),
        ("rank_date",    "DATE NOT NULL"),
        ("code_full",    "VARCHAR"),
        ("value_score",  "DOUBLE"),
        ("profit_score", "DOUBLE"),
        ("momentum_score", "DOUBLE"),
        ("capital_score",  "DOUBLE"),
        ("trap_risk",      "DOUBLE"),
        ("composite",      "DOUBLE"),
        ("signal",         "VARCHAR"),
        ("reasons",        "VARCHAR"),
        ("pe_ttm",         "DOUBLE"),
        ("pb_mrq",         "DOUBLE"),
        ("ps_ttm",         "DOUBLE"),
        ("pcf_ttm",        "DOUBLE"),
        ("close",          "DOUBLE"),
        ("pct_chg",        "DOUBLE"),
        ("amount",         "DOUBLE"),
        ("rank",           "INTEGER"),
        ("generated_at",   "TIMESTAMP"),
    ),
    description=(
        "多因子全量选股结果（`stock_recommend_v2.py` 产出的 `data/stock_recommend_v2.csv`，"
        "由 `stockx/result_store.py` 落库）：估值/盈利/动量/资金/安全五维分 + 综合分 + 信号 + 理由，"
        "覆盖全市场评分截面（数千行）。与 recommend_pool 的三逻辑推荐池是两套不同体系。"
    ),
)


AUX_SCHEMAS: list[TableSchema] = [
    TABLE_CONCEPT_BLOCKS,
    TABLE_FINANCIALS_RAW,
    TABLE_HOLDER_NUMBER,
    TABLE_HSGT_FLOW,
    TABLE_LOCKUP_EXPIRY,
    TABLE_PEG_VALUATION,
    TABLE_PROFIT_FORECAST,
    TABLE_STOCK_RECOMMENDATION,
    TABLE_RECOMMEND_POOL,
    TABLE_STOCK_SNAPSHOT,
    TABLE_BLOCK_TRADE,
    TABLE_CB_BOND_DAILY,
    TABLE_LHB_DETAIL,
    TABLE_SCREEN_PEG_RESULT,
    TABLE_UZI_REVIEW,
    TABLE_STOCK_RECOMMEND_V2,
]


# ============================================================================
# 所有表汇总（供初始化使用）
# ============================================================================
ALL_SCHEMAS: list[TableSchema] = [
    TABLE_BARS_1D,
    TABLE_BARS_1W,
    TABLE_SECURITIES,
    TABLE_ADJ_FACTORS,
    TABLE_VALUATION,
    TABLE_FINANCIALS,
    TABLE_WATERMARK,
    TABLE_MARGIN,
    TABLE_CAPITAL_FLOW,
    TABLE_FUND_FLOW_DAILY,
    TABLE_ETF_SHARE_FLOW,
    TABLE_HOT_STOCKS,
]

# 按名称快速查找
SCHEMA_BY_NAME: dict[str, TableSchema] = {s.name: s for s in ALL_SCHEMAS}
# 按 DataType 快速查找
SCHEMA_BY_TYPE: dict[DataType, TableSchema] = {s.data_type: s for s in ALL_SCHEMAS if s.data_type.value != "sync_watermark"}