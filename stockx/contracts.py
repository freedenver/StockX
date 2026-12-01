"""stockx/contracts.py — M1–M8 层间接口契约（Protocol 定义，无实现）

【01 模块定位】
  层归属：跨层契约层，被所有层引用、但不引用任何层。
  上游依赖：仅标准库 typing / datetime；运行期还需要 pandas（见 05 节缺陷 1）。
  下游引用：各层实现类在类型标注与运行期 isinstance 检查中引用本文件。
  设计原则（金字塔原理）：模块之间只通过这些显式契约通信，
            禁止跨层直接读表、禁止访问其他层内部变量；
            实现可替换而不改调用方。

【02 作用与目的】
  把「每一层对上下游承诺了什么」写成可被类型检查器与 isinstance 校验的结构化声明。
  收益：① 换数据源 / 换存储 / 换优化器时，只要满足契约即可插拔；
        ② runtime_checkable 使运行期也能校验对象是否满足契约，避免鸭子类型失控；
        ③ 契约集中在一处，架构评审时可直接对照 docs/architecture.md 的层序。

【03 输入 / 输出】
  本文件不执行任何逻辑：所有方法体均为 `...`（仅声明签名）。
  输入 / 输出体现在各契约方法的签名与返回列约定中，详见各 Protocol 的 docstring。

【04 各层契约一览（层 → 契约 → 一句话职责）】
  M1 数据源  DataSource      只做获取、清洗、落盘，不计算任何策略相关判断
  M1 存储    DataStorage     只关心如何写入与读取，Schema 由上层定义
  M2 股票池  UniverseFilter  不判断"哪只会涨"，只判断"哪只属于某种投资哲学允许的范围"
  M3 因子    Factor          只生产因子并如实报告 IC/ICIR，不筛选、不裁决、不选股
  M4 模型    Model           只用滚动 ICIR 把已批准因子合成为一个截面得分
  M5 组合    PortfolioConstructor  不选股、不预测，只把已排序候选集转成可执行权重
  M6 风控    RiskController  不生成收益，只限制损失（止损、仓位上限、行业集中度）
  M7 验证    Validator       不优化、不做决策，只给结论打可信度分数
  M8 可观测  Monitor / AlertChannel  回答"是否正常"；告警通道只分发不判断
  另有 MonitorResult —— M8 检查结果载体（非契约，是数据类）。

【05 限制与已知缺陷】
  - 本文件使用 pandas 类型标注（pd.DataFrame / pd.Series），但**没有 import pandas**。
    由于 `from __future__ import annotations` 使标注延迟求值，运行期不会 NameError；
    但任何在运行期解析标注的工具（如 typing.get_type_hints）会抛 NameError。
  - Protocol 方法体为 `...`，静态检查器无法校验返回列名是否正确；
    「必须返回 symbol/date/open/... 列」这类约定仅靠文档，无强制力。
  - MonitorResult 是普通类而非 dataclass，缺少相等性/不可变语义，
    也不参与 Monitor 契约的类型约束（check() 返回类型仅靠标注）。
  - M3/M4 契约标注为 "for future Phase 3"，当前 pipeline 并不按此契约调用因子与模型层，
    契约与实际调用路径存在偏差。
  - 本文件只声明不实现：新增契约不会自动被任何实现遵守，
    必须同步 docs/architecture.md 并补对应实现与测试。

【06 维护指引】
  - 改任何契约签名 → 必须同步全部实现类、docs/architecture.md 与 docs/CHANGELOG.md。
  - 新增层或新增契约 → 在本文件按 M1..M8 分区追加，并在 04 节一览表中登记。
  - 禁止在本文件写任何实现逻辑或数据访问代码。
"""
from __future__ import annotations

from typing import Protocol, Set, Sequence, runtime_checkable
from datetime import date, datetime


# ============================================================================
# M1 Data Contracts
# ============================================================================

@runtime_checkable
class DataSource(Protocol):
    """一句话原则：数据源只做获取、清洗、落盘——不计算任何策略相关判断。

    所有数据源必须实现本契约。主程序通过注册表选择主源，
    禁止业务模块直接 import 具体数据源实现（PRM 20-20 数据源优先级同理）。
    """

    name: str

    def fetch_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        adjust: str = "none",
    ) -> pd.DataFrame:
        """取指定标的在 [start, end] 区间的 OHLCV 日线。

        返回列：symbol, date, open, high, low, close, volume, amount。
        adjust：none（不复权）| qfq（前复权）| hfq（后复权）。
        复权必须由数据源或存储层统一处理，禁止在调用方各自折算。
        """
        ...

    def fetch_securities(self, as_of: date | None = None) -> pd.DataFrame:
        """取证券主数据（股票列表），含历史成分。

        返回列：symbol, name, industry（申万）, list_date, delist_date, status。
        传入 as_of 时必须返回「该日已知的成分」，即 point-in-time 口径，
        禁止返回今日列表 —— 否则回测会引入幸存者偏差。
        """
        ...

    def fetch_financials(
        self,
        symbols: Sequence[str],
        fields: Sequence[str],
        report_dates: Sequence[date] | None = None,
    ) -> pd.DataFrame:
        """取财务报表数据。

        返回列：symbol, report_date，外加调用方在 fields 中请求的字段。
        报告期口径（report_date）须为原始披露报告期，禁止用「最近可得」替代，
        以保证财务因子在回测中不引入未来数据。
        """
        ...

    def is_available(self) -> bool:
        """健康检查：数据源可达返回 True。禁止在此方法内抛异常。"""
        ...

    def fetch_adj_factors(
        self,
        symbols: Sequence[str],
        start: date | None = None,
        end: date | None = None,
    ) -> pd.DataFrame:
        """取除权除息因子，供本地计算复权价。

        返回列：symbol, ex_date, cash_div, share_div_ratio, sg_ratio,
        adj_factor_pre, adj_factor_post。
        """
        ...


@runtime_checkable
class DataStorage(Protocol):
    """一句话原则：存储层只关心如何写入和读取——Schema 由上层定义，存储只执行。

    默认实现选 DuckDB：Phase 1 数据量约 400M 行（5700 只 × 约 3 万根 K 线），
    DuckDB 无需服务进程即可高效处理，适合单机研究场景。
    """

    def write_bars(self, df: pd.DataFrame, freq: str = "1d") -> int:
        """写入 K 线。freq：'1d' / '1w' / '1M'。返回实际写入行数（含幂等覆盖）。"""
        ...

    def read_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        freq: str = "1d",
        adjust: str = "none",
    ) -> pd.DataFrame:
        """读取 K 线，可选在读取时按 fq 因子即时复权。"""
        ...

    def write_securities(self, df: pd.DataFrame) -> int:
        """写入/更新证券主数据（upsert 语义）。"""
        ...

    def read_securities(self, as_of: date | None = None) -> pd.DataFrame:
        """读取证券主数据，可选 point-in-time 口径。"""
        ...

    def write_watermark(self, data_type: str, last_date: date,
                        source: str, rows: int = 0) -> None:
        """登记同步水位（供数据新鲜度监控使用）。"""
        ...

    def read_watermarks(self) -> dict[str, dict]:
        """读取全部水位。返回 {data_type: {last_date, source, rows, updated_at}}。"""
        ...

    def write_financials(self, df: pd.DataFrame) -> int:
        """写入财务报表数据。"""
        ...

    def read_financials(
        self,
        symbols: Sequence[str],
        fields: Sequence[str],
        report_dates: Sequence[date] | None = None,
    ) -> pd.DataFrame:
        """读取财务数据（带标的 / 字段 / 报告期过滤）。"""
        ...

    def close(self) -> None:
        """关闭连接并释放资源。"""
        ...


# ============================================================================
# M2 Universe / Stock Pool Contracts
# ============================================================================

@runtime_checkable
class UniverseFilter(Protocol):
    """一句话原则：股票池模块不判断"哪只股票会涨"——只判断"哪只股票属于某种可理解的投资哲学所允许的范围"。

    它是候选集的收敛器，不是收益的预测器。
    """

    name: str
    description: str = ""

    def eligible(self, as_of: date) -> Set[str]:
        """返回在 as_of 时点满足该哲学标准的 symbol 集合。

        实现必须保证 point-in-time：只使用 as_of 当日及之前可获得的数据。
        """
        ...


# ============================================================================
# M3 Factor Contracts (for future Phase 3)
# ============================================================================

@runtime_checkable
class Factor(Protocol):
    """一句话原则：因子层的职责是生产因子并如实报告其 IC/ICIR 序列——不筛选、不裁决、不参与选股。"""

    name: str
    category: str  # "value", "momentum", "quality", "growth", "volatility", etc.

    def compute(
        self,
        symbols: Sequence[str],
        as_of: date,
        *,
        universe: Set[str] | None = None,
    ) -> pd.Series:
        """计算给定标的在 as_of 时点的因子值。

        返回以 symbol 为索引的 Series；必须 point-in-time 安全。
        传入 universe 时只在股票池内计算（池外标的返回 NaN 而非剔除）。
        """
        ...

    def rolling_ic(
        self,
        symbols: Sequence[str],
        forward_returns: pd.DataFrame,
        window: int = 60,
    ) -> pd.Series:
        """计算因子对远期收益的滚动 IC（信息系数）序列。"""
        ...


# ============================================================================
# M4 Model Contracts (for future Phase 3)
# ============================================================================

@runtime_checkable
class Model(Protocol):
    """一句话原则：模型层只做一件事——用滚动 ICIR 把已批准的因子合成为一个截面得分。"""

    name: str

    def score(
        self,
        factors: dict[str, pd.Series],
        ic_history: dict[str, pd.Series],
        as_of: date,
    ) -> tuple[pd.Series, dict[str, float]]:
        """返回 (每标的综合得分 Series, 本次使用的因子权重 dict)。"""
        ...


# ============================================================================
# M5 Portfolio Construction Contracts
# ============================================================================

@runtime_checkable
class PortfolioConstructor(Protocol):
    """一句话原则：组合层不选股、不预测——只把已排序的候选集转成可执行的持仓权重序列。"""

    name: str

    def allocate(
        self,
        scores: pd.Series,
        constraints: dict | None = None,
        *,
        as_of: date,
    ) -> pd.DataFrame:
        """把得分 Series 转成组合权重。

        返回列：symbol, weight（可选 shares）。
        权重之和与单票上限由 constraints 约束，禁止在调用方二次归一化。
        """
        ...


# ============================================================================
# M6 Risk Control Contracts
# ============================================================================

@runtime_checkable
class RiskController(Protocol):
    """一句话原则：风控层不生成收益——只限制损失。止损、仓位上限、行业集中度。"""

    name: str

    def apply(
        self,
        portfolio: pd.DataFrame,
        as_of: date,
    ) -> pd.DataFrame:
        """对组合施加风控约束。

        返回调整后的组合 DataFrame；允许删仓或按比例缩仓。
        """
        ...

    def check_constraints(
        self,
        portfolio: pd.DataFrame,
    ) -> dict[str, bool]:
        """检查风控约束是否全部满足。返回 {约束名: 是否通过}。"""
        ...


# ============================================================================
# M7 Validation Contracts
# ============================================================================

@runtime_checkable
class Validator(Protocol):
    """一句话原则：验证层不优化、不做决策——只给结论打可信度分数。"""

    name: str

    def validate(
        self,
        portfolio_returns: pd.Series,
        benchmark_returns: pd.Series | None = None,
    ) -> dict:
        """返回验证指标 dict：sharpe, max_drawdown, calmar 等。

        基准为 None 时只做绝对收益口径的验证，禁止用空基准冒充相对收益。
        """
        ...


# ============================================================================
# M8 Observability Contracts
# ============================================================================

@runtime_checkable
class Monitor(Protocol):
    """一句话原则：没有监控的管道等于没有管道。每个 Monitor 回答一个具体的"是否正常"问题。"""

    name: str

    def check(self) -> MonitorResult:
        """执行一次单项健康检查。禁止抛异常 —— 永远返回结果对象。"""
        ...


class MonitorResult:
    """单项监控检查的结果载体。

    status 三态：ok / warning / error。
    detail 存放结构化证据（阈值、实测值、样本数等），供报告与告警正文复用。
    """

    def __init__(
        self,
        name: str,
        status: str,  # "ok" | "warning" | "error"
        message: str = "",
        detail: dict | None = None,
        checked_at: str = "",
    ):
        self.name = name
        self.status = status
        self.message = message
        self.detail = detail or {}
        self.checked_at = checked_at or datetime.now().isoformat()

    def __repr__(self) -> str:
        return f"MonitorResult({self.name}: {self.status})"


@runtime_checkable
class AlertChannel(Protocol):
    """一句话原则：告警通道只负责分发，不做判断——判断逻辑属于 Monitor。"""

    name: str

    def send(self, message: str, level: str = "warning") -> bool:
        """发送告警消息。成功分发返回 True（不代表对端已读）。"""
        ...