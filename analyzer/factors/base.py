"""analyzer/factors/base.py — 因子基类与结果契约（v3 架构 · 因子层）

【01 模块定位】
  层归属：v3 架构「因子域」的抽象基类与统一返回结构。
  上游依赖：pandas。
  下游引用：`factors/technical.py` / `factors/fundamental.py` / `factors/capital.py`
            全部因子类继承 `BaseFactor` 并返回 `FactorResult`。
  一句话原则：**因子只做「单指标计算 + 单指标多空判定」，
  不做跨因子合成、不做组合加权 —— 合成在 strategies 层。**

【02 作用与目的】
  定义两件事：
    1. `FactorResult` —— 单因子对单只标的的计算结果
       （值 / 截面排名 / 信号 / 置信度 / 明细）
    2. `BaseFactor` —— 抽象接口 `compute(df)`，并提供两个安全取值工具：
       `_safe_get`（取最后一行单列，容错返回 None）
       `_safe_series`（取整列并转数值，缺失列返回空 Series）

  目的：把「数据缺失如何优雅地变成 None」这一重复劳动收敛到基类，
  子类只需关心「拿到数之后怎么判」。

【03 输入 / 输出】
  FactorResult 字段：
    name: 因子名（与 strategy 的 factor_details 键对应）
    value: 主值（None 表示不可计算）
    rank: 截面排名（0~1 或百分位，口径由子类自定）
    signal: "bullish" / "neutral" / "bearish"（裸字符串，无校验）
    confidence: 置信度（无区间约束）
    detail: 因子自定义明细字典（无统一 schema）

  BaseFactor.compute(df, **kwargs) -> FactorResult（抽象方法）
  _safe_get(df, col, idx=-1) -> float | None
  _safe_series(df, col) -> pd.Series（缺失列返回空 float Series）

【04 关键口径】
  - **`is_valid` 判定**：`value is not None` 且**不是 NaN**
    （`value != value` 是 NaN 的标准判定；对 float 类型生效，
    对 int / Decimal 等非 float 类型该 NaN 检测不触发）。
  - `_safe_get` 默认取 `iloc[-1]`（最后一行）—— 依赖上游按时间正序排列，
    若上游倒序则取到的是最老一行（口径错误，见 05 节）。
  - `_safe_get` 的 `except (ValueError, TypeError, IndexError)` 不捕获 KeyError：
    列存在性已前置判断，但若 df 是非标准结构（如 MultiIndex）仍可能抛出未捕获异常。
  - `_safe_series` 用 `pd.to_numeric(errors="coerce")`：不可转数值一律变 NaN，
    不做插值、不做零填充（符合 SSM 10-10 fail-closed 精神）。

【05 限制与已知缺陷】
  - **`_safe_get` 硬依赖行序**：`iloc[-1]` 假设「最后一行 = 最新一期」，
    但本层不校验 `df` 是否按时间升序 —— 上游若未排序，静默取到旧值。
    这是全因子层最隐蔽的错值来源。
  - **`_safe_get` 只取单行单列**：无法表达「近 N 期均值 / 同比」等口径，
    子类需自行实现，导致同类工具在多个子类里重复出现。
  - **`is_valid` 的 NaN 判定对 int 值无效**：`isinstance(value, float)` 守卫使
    int / Decimal / numpy 标量走不到 NaN 检查（numpy.float64 是 float 子类，
    能命中；但 np.int64 不能）。
  - **`rank` 字段无定义**：由谁填、填 0~1 还是百分位、是截面排名还是历史排名，
    基类完全未约定，各子类各自为政。
  - **`signal` 与 `confidence` 无校验**：拼写错误静默失效（同 StrategyResult 问题）。
  - **`detail` 无 schema**：下游（策略层）用 `detail.get("ratio", 0)` 这类
    带默认值的取法，缺字段时显示 0 而非「缺失」，掩盖数据缺口。
  - **抽象方法体为 `...`**：未实现时抛 NotImplementedError，错误信息不含因子名。
  - 无因子元数据（单位 / 方向 / 窗口 / 数据源 / 版本），无法自动生成因子字典。

【06 维护指引】
  - 若要修行序风险 → 建议在 `_safe_get` 内对含 date 列的 df 先做排序，
    或在文档中强制声明「入参必须按 date 升序」。
  - 若要统一 rank 口径 → 建议在 FactorResult 明确 `rank` 的语义（如「截面百分位 0~100」）。
  - 新增因子 → 继承 BaseFactor，实现 compute，返回 FactorResult；
    缺失数据必须返回 `value=None`（is_valid=False），禁止返回 0 冒充有效。
  - 重复工具 → 若多个子类都需要「近 N 期均值」，建议提到基类做受保护方法。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class FactorResult:
    """单因子计算结果（因子层统一契约）。

    is_valid 为只读派生属性，判定口径见模块 04 节。
    """

    name: str
    value: float | None = None
    rank: float | None = None
    signal: str = "neutral"
    confidence: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        """值存在且非 NaN 才算有效（NaN 判定仅对 float 生效，见模块 05 节）。"""
        return self.value is not None and not (isinstance(self.value, float) and self.value != self.value)


class BaseFactor(ABC):
    """因子抽象基类：子类实现 compute() 即可被策略层消费。

    类级元数据：name（因子标识）/ description（人类可读描述）。
    """

    name: str = ""
    description: str = ""

    @abstractmethod
    def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
        """计算单因子并返回 FactorResult（抽象方法，子类必须实现）。"""
        ...

    def _safe_get(self, df: pd.DataFrame, col: str, idx: int = -1) -> float | None:
        """安全取单行单列数值；列缺失 / 空表 / 不可转数值 / 越界均返回 None。

        注意：默认 idx=-1 取最后一行，**依赖 df 按时间升序**（见模块 05 节）。
        """
        # 列不存在或空表：直接判缺失（fail-closed 方向）
        if col not in df.columns or df.empty:
            return None
        try:
            val = float(df.iloc[idx][col])
            # NaN 检测：val != val 为 True 时说明是 NaN，统一归为缺失
            return val if val == val else None
        except (ValueError, TypeError, IndexError):
            # 不可转数值 / 类型不符 / 索引越界：一律按缺失处理
            return None

    def _safe_series(self, df: pd.DataFrame, col: str) -> pd.Series:
        """安全取整列并转数值；列缺失返回空 float Series（不插值、不填充）。"""
        if col not in df.columns:
            return pd.Series(dtype=float)
        return pd.to_numeric(df[col], errors="coerce")