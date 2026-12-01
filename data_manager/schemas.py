"""data_manager/schemas.py — v3 数据层数据类型登记表（契约层）

【01 模块定位】
  层归属：v3 架构「数据域」契约层 —— 定义「有哪些数据类型、每类长什么样」。
  上游依赖：无（仅标准库 dataclasses / enum / typing）。
  下游引用：`data_manager/core.py`（按类型调度同步）、`updater.py`（判断更新模式）、
            `storage/*`（建表主键）、`sources/*`（列名对齐）。
  一句话原则：**本文件是数据类型的「唯一事实来源」——
  列名、主键、更新模式、源优先级一旦定在此处，下游禁止各自再写一份。**

【02 作用与目的】
  用 `DataTypeMeta` 把一个数据类型需要的全部元信息打包成不可变记录：
    - 更新语义：`update_mode`（incremental / full_refresh / incremental_by_report）
    - 时间轴与标的轴：`date_column` / `code_column`
    - 抓取粒度：`per_stock`（逐只股票拉，还是全市场一次性拉）
    - 源优先级：`source_preference`（**有序元组，越靠前越优先**，PRM 20-20）
    - 列契约：`columns`（顺序即落盘列顺序）
    - 落盘主键：`sql_primary_key`（去重 / UPSERT 依据）
  并以 `MARKET_DATA_TYPES` 给出「按市场（A / H / U）该同步哪些类型」的清单。

【03 输入 / 输出】
  无输入；输出 `DataType`（枚举）、`DataTypeMeta`（不可变数据类）、
  `DATA_TYPES`（类型 → 元信息的映射）、`MARKET_DATA_TYPES`（市场 → 类型清单）。

【04 关键口径】
  - **`full_refresh`**：全量覆盖式刷新，但必须用 UPSERT 保留历史退市记录
    （见 `A_STOCK_LIST` 的 description），禁止 DELETE + INSERT。
  - **`incremental`**：按 `date_column` 取上次水位之后的新数据。
  - **`incremental_by_report`**：财报类，按报告期增量（非按交易日）。
  - **`per_stock=True`** 表示需要逐只标的请求（批量小、耗时长）；
    `False` 表示全市场一次拉取（批量大、单次耗时）。
  - **`source_preference` 顺序即优先级**，取值须与 `config.SOURCE_MIN_INTERVALS`
    中的键名一致，否则限流参数取不到。
  - `A_DAILY_KLINE` 自带 `pe_ttm` / `pb_mrq` / `ps_ttm` 估值列，
    与独立 `A_VALUATION` 表存在**数据重叠**（见 05 节）。

【05 限制与已知缺陷】
  - **`columns` 只是声明，不做校验**：源返回多列 / 少列时由上层静默裁剪或补 NaN，
    本文件无法发现契约漂移。
  - **估值列双写**：`A_DAILY_KLINE` 与 `A_VALUATION` 都含 PE/PB/PS，
    两处数据可能不同步，取数时须明确以哪张表为准（当前无口径声明）。
  - **`date_column` 空串表示「无时间轴」**（如列表 / 板块类），
    但类型上没有用 `Optional[str]`，语义靠约定而非类型约束。
  - **无单位声明**：金额是元还是亿元、比例是小数还是百分数，均未标注，
    只能从 description 或下游代码推断（`amount` 元、`turn` 百分比是隐含约定）。
  - **无数据质量下限**：不声明「最小行数 / 最大缺失率」，
    空表同步成功也会被视为正常完成（fail-closed 只在选股侧生效）。
  - **`MARKET_DATA_TYPES` 与 `DATA_TYPES` 手工同步**：新增类型若忘记登记到市场清单，
    按市场同步会静默漏掉该类数据。

【06 维护指引】
  - 新增数据类型 → 四步：加 `DataType` 枚举值、加 `DATA_TYPES` 元信息、
    加入对应 `MARKET_DATA_TYPES` 清单、在 `config.SOURCE_MIN_INTERVALS` 登记新源间隔。
  - 改列名 → 必须同步 `docs/data_pipeline.md` 与 `SCHEMA.md`（PRM 10-10）。
  - 补单位 → 建议给 `DataTypeMeta` 增加 `units: dict[str, str]` 字段，
    由本文件统一声明，下游报告直接引用，避免口头约定。
  - 若消除估值双写 → 需先确认下游（因子层 / 硬约束 C4）读的是哪张表，
    再决定删列还是保留冗余，**禁止**未经排查直接删。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

# 更新模式：增量（按交易日）/ 全量刷新 / 按报告期增量
UpdateMode = Literal["incremental", "full_refresh", "incremental_by_report"]


class DataType(Enum):
    """全部受管数据类型（A 股 / 港股 / 美股三类市场）。

    枚举值即落盘表名后缀，**改名会破坏已有数据目录结构**。
    """

    A_STOCK_LIST = "a_stock_list"
    A_DAILY_KLINE = "a_daily_kline"
    A_WEEKLY_KLINE = "a_weekly_kline"
    A_MONTHLY_KLINE = "a_monthly_kline"
    A_ADJ_FACTOR = "a_adj_factor"
    A_VALUATION = "a_valuation"
    A_FINANCIALS = "a_financials"
    A_CAPITAL_FLOW = "a_capital_flow"
    A_NORTH_FLOW = "a_north_flow"
    A_MARGIN = "a_margin"
    A_LHB = "a_lhb"
    A_INDUSTRY_BOARD = "a_industry_board"
    A_CONCEPT_BOARD = "a_concept_board"
    H_STOCK_LIST = "h_stock_list"
    H_DAILY_KLINE = "h_daily_kline"
    H_BASIC = "h_basic"
    U_STOCK_LIST = "u_stock_list"
    U_DAILY_KLINE = "u_daily_kline"
    U_FINANCIALS = "u_financials"


@dataclass(frozen=True)
class DataTypeMeta:
    """单个数据类型的元信息（不可变，防止运行期被篡改）。

    字段语义见模块 02 / 04 节；`frozen=True` 保证下游不能修改全局契约。
    """

    name: str
    market: str
    update_mode: UpdateMode
    date_column: str
    code_column: str
    per_stock: bool
    source_preference: tuple[str, ...]
    columns: tuple[str, ...]
    description: str = ""
    sql_primary_key: tuple[str, ...] = ()


DATA_TYPES: dict[DataType, DataTypeMeta] = {
    DataType.A_STOCK_LIST: DataTypeMeta(
        name="A股列表", market="A", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=False,
        source_preference=("easy_tdx", "akshare", "baostock"),
        columns=("code", "name", "industry", "list_date", "delist_date",
                 "market", "list_status"),
        sql_primary_key=("code",),
        description="list_status: 1=正常交易, 0=已退市; 全量刷新用UPSERT保留历史退市记录",
    ),
    DataType.A_DAILY_KLINE: DataTypeMeta(
        name="A股日K线", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("easy_tdx", "baostock", "akshare", "eastmoney"),
        columns=("code", "date", "open", "high", "low", "close", "volume",
                 "amount", "turn", "pe_ttm", "pb_mrq", "ps_ttm", "pct_chg"),
        sql_primary_key=("code", "date"),
        description="easy_tdx=TCP直连通达信，不走HTTP不受反爬；复权因子见a_adj_factor表",
    ),
    DataType.A_WEEKLY_KLINE: DataTypeMeta(
        name="A股周K线", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("easy_tdx", "baostock"),
        columns=("code", "date", "open", "high", "low", "close", "volume", "amount"),
        sql_primary_key=("code", "date"),
    ),
    DataType.A_MONTHLY_KLINE: DataTypeMeta(
        name="A股月K线", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("easy_tdx", "baostock"),
        columns=("code", "date", "open", "high", "low", "close", "volume", "amount"),
        sql_primary_key=("code", "date"),
    ),
    DataType.A_ADJ_FACTOR: DataTypeMeta(
        name="A股复权因子", market="A", update_mode="incremental",
        date_column="ex_date", code_column="code", per_stock=True,
        source_preference=("easy_tdx",),
        columns=("code", "ex_date", "cash_div", "share_div_ratio",
                 "sg_ratio", "adj_factor_pre", "adj_factor_post"),
        sql_primary_key=("code", "ex_date"),
        description="由pytdx get_xdxr_info获取除权除息，本地推算前后复权因子",
    ),
    DataType.A_VALUATION: DataTypeMeta(
        name="A股估值", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("baostock", "tushare"),
        columns=("code", "date", "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"),
        sql_primary_key=("code", "date"),
    ),
    DataType.A_FINANCIALS: DataTypeMeta(
        name="A股财报", market="A", update_mode="incremental_by_report",
        date_column="report_date", code_column="code", per_stock=True,
        source_preference=("akshare", "tushare"),
        columns=("code", "report_date", "roe", "net_margin", "gross_margin",
                 "revenue", "net_profit", "revenue_growth", "eps", "bps",
                 "debt_ratio", "current_ratio"),
        sql_primary_key=("code", "report_date"),
    ),
    DataType.A_CAPITAL_FLOW: DataTypeMeta(
        name="A股资金流向", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("eastmoney", "akshare"),
        columns=("code", "date", "main_net_inflow", "main_inflow", "main_outflow",
                 "small_net_inflow", "mid_net_inflow", "large_net_inflow",
                 "super_large_net_inflow"),
        sql_primary_key=("code", "date"),
    ),
    DataType.A_NORTH_FLOW: DataTypeMeta(
        name="北向资金", market="A", update_mode="incremental",
        date_column="date", code_column="", per_stock=False,
        source_preference=("eastmoney", "akshare"),
        columns=("date", "sh_net_inflow", "sz_net_inflow", "total_net_inflow"),
        sql_primary_key=("date",),
    ),
    DataType.A_MARGIN: DataTypeMeta(
        name="融资融券", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("akshare",),
        columns=("code", "date", "rzye", "rqye", "rz_buy", "rq_sell", "rz_balance"),
        sql_primary_key=("code", "date"),
    ),
    DataType.A_LHB: DataTypeMeta(
        name="龙虎榜", market="A", update_mode="incremental",
        date_column="date", code_column="code", per_stock=False,
        source_preference=("akshare",),
        columns=("date", "code", "name", "reason", "buy_amount", "sell_amount",
                 "net_amount", "buy_rate", "sell_rate"),
        sql_primary_key=("date", "code"),
    ),
    DataType.A_INDUSTRY_BOARD: DataTypeMeta(
        name="行业板块", market="A", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=False,
        source_preference=("akshare", "eastmoney"),
        columns=("board_name", "board_code", "code", "name"),
        sql_primary_key=("board_code", "code"),
    ),
    DataType.A_CONCEPT_BOARD: DataTypeMeta(
        name="概念板块", market="A", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=False,
        source_preference=("akshare", "eastmoney"),
        columns=("board_name", "board_code", "code", "name"),
        sql_primary_key=("board_code", "code"),
    ),
    DataType.H_STOCK_LIST: DataTypeMeta(
        name="港股列表", market="H", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=False,
        source_preference=("akshare", "easy_tdx"),
        columns=("code", "name", "industry", "list_date"),
        sql_primary_key=("code",),
    ),
    DataType.H_DAILY_KLINE: DataTypeMeta(
        name="港股日K线", market="H", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("akshare", "yfinance", "easy_tdx"),
        columns=("code", "date", "open", "high", "low", "close", "volume", "amount"),
        sql_primary_key=("code", "date"),
    ),
    DataType.H_BASIC: DataTypeMeta(
        name="港股基本信息", market="H", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=True,
        source_preference=("akshare",),
        columns=("code", "name", "industry", "chairman", "list_date", "main_business"),
        sql_primary_key=("code",),
    ),
    DataType.U_STOCK_LIST: DataTypeMeta(
        name="美股列表", market="U", update_mode="full_refresh",
        date_column="", code_column="code", per_stock=False,
        source_preference=("yfinance",),
        columns=("code", "name", "industry", "market_cap"),
        sql_primary_key=("code",),
    ),
    DataType.U_DAILY_KLINE: DataTypeMeta(
        name="美股日K线", market="U", update_mode="incremental",
        date_column="date", code_column="code", per_stock=True,
        source_preference=("yfinance",),
        columns=("code", "date", "open", "high", "low", "close", "volume", "amount"),
        sql_primary_key=("code", "date"),
    ),
    DataType.U_FINANCIALS: DataTypeMeta(
        name="美股财报", market="U", update_mode="incremental_by_report",
        date_column="report_date", code_column="code", per_stock=True,
        source_preference=("yfinance",),
        columns=("code", "report_date", "revenue", "net_income", "eps",
                 "gross_margin", "operating_margin", "net_margin"),
        sql_primary_key=("code", "report_date"),
    ),
}

MARKET_DATA_TYPES: dict[str, list[DataType]] = {
    "A": [
        DataType.A_STOCK_LIST, DataType.A_DAILY_KLINE, DataType.A_WEEKLY_KLINE,
        DataType.A_MONTHLY_KLINE, DataType.A_ADJ_FACTOR, DataType.A_VALUATION,
        DataType.A_FINANCIALS, DataType.A_CAPITAL_FLOW, DataType.A_NORTH_FLOW,
        DataType.A_MARGIN, DataType.A_LHB,
        DataType.A_INDUSTRY_BOARD, DataType.A_CONCEPT_BOARD,
    ],
    "H": [DataType.H_STOCK_LIST, DataType.H_DAILY_KLINE, DataType.H_BASIC],
    "U": [DataType.U_STOCK_LIST, DataType.U_DAILY_KLINE, DataType.U_FINANCIALS],
}