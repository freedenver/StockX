"""analyzer/strategies/composite.py — 组合策略（v3 架构 · 策略层）

【01 模块定位】
  层归属：v3 架构「策略域」· 复合加权层（策略的聚合器）。
  上游依赖：`strategies/base.py`（BaseStrategy / StrategyResult）+ 任意子策略实例。
  下游引用：`AnalysisEngine` 主入口 —— 引擎只调 `CompositeStrategy.evaluate()`，
            不再单独调用各子策略。
  一句话原则：**复合层只做「加权平均 + 汇总理由」，不做任何业务判定改写 ——
  子策略的分与信号原样透出到 factor_details，便于回溯。**

【02 作用与目的】
  把 N 个子策略（momentum / value / capital_flow / 可选 llm）的评分按权重融合：
    weighted_score = Σ(score_i × w_i) / Σ(w_i)
    weighted_conf  = Σ(conf_i  × w_i) / Σ(w_i)
  并按 `min_score` 阈值把加权分映射为 bullish / bearish / neutral。

  设计意图：单一策略各有盲区（动量不看估值、价值不看价格），
  加权融合能平滑单一策略的极端信号。

【03 输入 / 输出】
  构造参数：
    strategies: 子策略列表（可为空，为空时 evaluate 直接返回中性）
    weights:    {策略名: 权重}（缺省键按 1.0 处理）
    min_score:  信号分档阈值（默认 40.0）
    min_confidence: 置信度下限（**构造时保存但 evaluate 中从未使用**，见 05 节）
  输出：
    StrategyResult —— score = 加权均分，signal 由 min_score 分档，
    reasons = 每个子策略的理由前加 "[策略名] " 前缀，
    factor_details = {策略名: {score, signal, confidence}}

【04 关键口径】
  - **子结果过滤**：只有 `sr.score != 0 or sr.reasons` 的子结果才计入加权
    （即「零分且无理由」的子策略被剔除，分母随之缩小）。
  - **权重重归一化**：分母是「参与加权的子结果权重之和」，不是全量权重之和
    —— 因此某策略被剔除时，其余策略权重自动放大。
  - 权重查找：`self._weights.get(name, 1.0)` —— 未注册的策略默认权重 1.0。
  - 信号分档：`weighted_score > min_score` → bullish；
    `weighted_score < -min_score` → bearish；否则 neutral（**对称**）。
  - `min_confidence` **不参与任何判定**（仅存储）。

【05 限制与已知缺陷】
  - **`except Exception: pass` 静默吞异常**（最高优先缺陷）：任一子策略抛出异常
    （如数据列缺失、除零），该策略被**静默剔除**，加权分母随之变化，
    最终分数仍会正常输出 —— 用户无法感知「某策略实际没跑」。
    与 PRM/SSM 的 fail-closed 精神相反（缺失应显式不通过，而非静默降级）。
  - **`min_confidence` 是死参数**：构造可传、保存为 `_min_confidence`，但
    evaluate 中从不读取，传参无效（典型「看起来能配、实际不生效」）。
  - **权重未校验**：负权重、NaN 权重都不报错，会产生反向加权或 NaN 分数。
  - **total_weight == 0 直接返回空结果**：若所有权重为 0，静默返回中性，
    无任何日志提示（属静默降级）。
  - **`add_strategy` 不去重**：同名策略重复添加会被 evaluate 执行多次，
    而 weights 字典按名覆盖（最后一次生效），导致「执行 N 次但只算 1 份权重」。
  - **子结果零分但有权重**：若子策略 score=0 但 reasons 非空（如仅记录「数据缺失」），
    仍会进入加权，拉低/拉平总分 —— 过滤条件 `score != 0 or reasons` 过宽。
  - **分数尺度不一致**：各子策略分档阈值不同（动量 ±30、价值 40/−20、资金 ±30），
    加权前未做尺度归一，高方差策略会主导结果。
  - **reasons 拼接为字符串**：`"[name] a; b"` 无法机器解析，报告层只能原样展示。
  - 无子策略数量下限：仅 1 个子策略时，复合层退化为「直通」，加权毫无意义。

【06 维护指引】
  - 静默吞异常 → 建议改为「记录到 factor_details 的 errors 字段」或按 fail-closed 抛错，
    至少写入 logger.warning，禁止无声剔除。
  - `min_confidence` → 要么真正用于判定（如 conf 低于阈值降级为 neutral），
    要么从构造签名中删除，避免误导。
  - 权重校验 → 建议在 add_strategy 中校验 w > 0 且有限。
  - 尺度归一 → 建议在子策略侧统一到 [-1,1]（见 base.py 06 节建议）。
"""
from __future__ import annotations

from .base import BaseStrategy, StrategyResult

import pandas as pd


class CompositeStrategy(BaseStrategy):
    """组合策略：按权重融合多个子策略的评分与置信度。

    类级 name 与引擎 / 报告层的 "composite" 标识对应。
    """

    name = "composite"
    description = "组合策略：加权融合多策略评分"
    weight = 1.0

    def __init__(self, strategies: list[BaseStrategy] | None = None,
                 weights: dict[str, float] | None = None,
                 min_score: float = 40.0,
                 min_confidence: float = 0.3):
        """初始化复合策略。

        Args:
            strategies: 子策略列表（默认空，空时 evaluate 返回中性）。
            weights: {策略名: 权重}，未命中键按 1.0 处理。
            min_score: 信号分档阈值（对称，默认 40.0）。
            min_confidence: 置信度下限 —— **当前未使用，仅存储（见模块 05 节）**。
        """
        self._strategies = strategies or []
        self._weights = weights or {}
        self._min_score = min_score
        self._min_confidence = min_confidence

    def add_strategy(self, strategy: BaseStrategy, weight: float = 1.0):
        """追加子策略并登记权重（同名重复添加会重复执行，见模块 05 节）。"""
        self._strategies.append(strategy)
        self._weights[strategy.name] = weight

    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """逐子策略求值后按权重融合（口径见模块 04 节）。"""
        result = StrategyResult(strategy_name=self.name, code=code)
        # 无子策略：直接返回中性空结果
        if not self._strategies:
            return result

        sub_results: list[StrategyResult] = []
        for s in self._strategies:
            try:
                sr = s.evaluate(code, kline, fundamental, capital, **kwargs)
                # 只保留「有分或有理由」的子结果（注意此过滤过宽，见模块 05 节）
                if sr.score != 0 or sr.reasons:
                    sub_results.append(sr)
            except Exception:
                # 静默吞异常：该子策略被无声剔除（最高优先缺陷，见模块 05 节）
                pass

        # 全部子策略都被剔除：返回中性空结果
        if not sub_results:
            return result

        # 分母为「参与加权的子结果权重和」→ 某策略剔除时其余权重自动放大
        total_weight = sum(self._weights.get(sr.strategy_name, 1.0) for sr in sub_results)
        if total_weight == 0:
            return result

        weighted_score = 0.0
        weighted_conf = 0.0
        all_reasons: list[str] = []
        all_details: dict = {}

        # 逐子结果累加加权分与加权置信度，并汇总理由 / 明细
        for sr in sub_results:
            w = self._weights.get(sr.strategy_name, 1.0)
            weighted_score += sr.score * w
            weighted_conf += sr.confidence * w
            if sr.reasons:
                all_reasons.append(f"[{sr.strategy_name}] " + "; ".join(sr.reasons))
            all_details[sr.strategy_name] = {
                "score": sr.score, "signal": sr.signal,
                "confidence": sr.confidence,
            }

        # 加权平均（除以参与加权的权重和）
        weighted_score /= total_weight
        weighted_conf /= total_weight

        # 对称分档：|score| > min_score 才给方向，否则中性
        result.score = round(weighted_score, 1)
        result.signal = "bullish" if weighted_score > self._min_score else (
            "bearish" if weighted_score < -self._min_score else "neutral")
        result.confidence = round(weighted_conf, 3)
        result.reasons = all_reasons
        result.factor_details = all_details
        return result