"""analyzer/strategies/base.py — 策略基类与结果契约（v3 架构 · 策略层）

【01 模块定位】
  层归属：v3 架构「策略域」的抽象基类与统一返回结构。
  上游依赖：pandas（K 线 / 基本面 / 资金流入参类型）。
  下游引用：momentum / value / capital_flow / composite / llm_strategy 全部继承
            `BaseStrategy` 并返回 `StrategyResult`。
  一句话原则：**所有策略必须返回同一结构（StrategyResult），
  上层（CompositeStrategy / Screener）只认这个契约，不认策略内部细节。**

【02 作用与目的】
  定义两件事：
    1. `StrategyResult` —— 单策略对单只标的的打分结果（分数 / 信号 / 置信度 / 理由）
    2. `BaseStrategy` —— 抽象接口：`evaluate(code, kline, fundamental, capital)`，
       由子类实现具体评分逻辑；类级元数据 `name / description / weight`。

  目的：让策略可插拔 —— 新增策略只需实现 evaluate 并注册到复合策略，
  上层编排（AnalysisEngine）完全无需改动。

【03 输入 / 输出】
  StrategyResult 字段：
    strategy_name: 策略标识（与 CompositeStrategy 的权重键对应）
    code: 标的代码
    score: 综合分（可为负）
    signal: "bullish" / "neutral" / "bearish"（字符串枚举，无强制校验）
    confidence: 置信度 0~1（无强制校验）
    reasons: 命中理由列表（人类可读）
    factor_details: 因子明细（结构由各策略自定义，无统一 schema）

  BaseStrategy.evaluate(...) -> StrategyResult（抽象方法，子类必须实现）

【04 关键口径】
  - `is_bullish` 的判定为 **`signal == "bullish"` 且 `score > 0`** 双条件同时成立；
    仅 signal 为 bullish 但分数非正 → 不算看多。
  - `score` 允许为负（便于表达「看空强度」），但 `is_bullish` 会因此为 False。
  - 类级 `weight` 默认 1.0，实际权重以 CompositeStrategy 传入的 weights 为准
    （本字段**不被复合策略使用**，见 05 节）。
  - `fundamental` / `capital` 参数可为 None —— 子类必须自行处理缺失
    （按 SSM 10-10，缺失应导致不入选，而非默认通过）。

【05 限制与已知缺陷】
  - **signal 是裸字符串**：无枚举 / 无常量 / 无校验，拼错（"Bullish"、"buy"）
    不会报错，只会让 `is_bullish` 静默为 False —— 属典型的静默失效。
  - **`weight` 字段是死字段**：BaseStrategy 声明 `weight: float = 1.0`，
    但 CompositeStrategy 用自己的 weights 字典，类级 weight 无任何读取点。
  - `confidence` 无 [0,1] 区间约束；`score` 无量纲约定（各策略自定尺度），
    导致复合加权时不同策略的分数不可比。
  - `factor_details` 无 schema：dict[str, Any] 完全自由，下游无法统一消费。
  - `reasons` 无结构化编码（只有自然语言串），无法做机器统计（如「命中次数」）。
  - `evaluate` 的 `**kwargs` 是开放逃逸口：子类可接受任意参数，
    上层无法静态得知真实签名，契约实际不可静态校验。
  - 抽象方法体为 `...`（Ellipsis）：类型检查器可见，但运行期若不实现会抛
    NotImplementedError 而非明确提示。
  - 无「策略版本号 / 口径版本」字段，无法追溯某次推荐用的是哪一版评分规则。

【06 维护指引】
  - 新增 signal 取值 → 必须同步更新 `is_bullish` 与所有消费方（引擎 / 筛选器 / 报告）。
  - 若要收敛尺度 → 建议在 StrategyResult 增加 `score_range` 或统一到 [-1, 1]。
  - 若要可追溯 → 建议增加 `strategy_version` 字段。
  - 子类实现约定 → 缺失数据必须返回 `score=0, signal="neutral"`（而非给默认分）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class StrategyResult:
    """单策略对单只标的的评分结果（策略层统一契约）。

    is_bullish 为只读派生属性，判定口径见模块 04 节。
    """

    strategy_name: str
    code: str
    score: float = 0.0
    signal: str = "neutral"
    confidence: float = 0.0
    reasons: list[str] = field(default_factory=list)
    factor_details: dict[str, Any] = field(default_factory=dict)

    @property
    def is_bullish(self) -> bool:
        """是否构成看多信号：**signal 为 bullish 且 score > 0**（双条件）。"""
        return self.signal == "bullish" and self.score > 0


class BaseStrategy(ABC):
    """策略抽象基类：子类实现 evaluate() 即可接入复合打分。

    类级元数据：
      name        策略标识（应与 CompositeStrategy 的 weights 键一致）
      description 人类可读描述（用于报告 / 日志）
      weight      默认权重（**当前无读取点，见模块 05 节**）
    """

    name: str = ""
    description: str = ""
    weight: float = 1.0

    @abstractmethod
    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """对单只标的打分（抽象方法，子类必须实现）。

        Args:
            code: 标的代码（带或不带市场前缀，由子类自行规范化）。
            kline: 日 K 线（列含 date / open / high / low / close / volume 等）。
            fundamental: 基本面 / 估值数据，可为 None（缺失须按 fail-closed 处理）。
            capital: 资金流数据，可为 None。

        Returns:
            StrategyResult（策略名 / 分数 / 信号 / 置信度 / 理由 / 因子明细）。
        """
        ...