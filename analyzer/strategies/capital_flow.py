"""analyzer/strategies/capital_flow.py — 资金流入策略（v3 架构 · 策略层）

【01 模块定位】
  层归属：v3 架构「策略域」· 资金流策略（筹码 / 资金面打分）。
  上游依赖：`strategies/base.py`、`factors/capital.py`
            （MainNetInflow / LargeVsSmall / CapitalFlowTrend / MarginFactor 因子）。
  下游引用：`AnalysisEngine` 默认策略组合（权重 0.20）、`CompositeStrategy`。
  一句话原则：**资金流是「果」不是「因」—— 低换手的高流入多为大宗/协议转让，
  高位的高流入多为派发对手盘（SSM 20-10）。**

【02 作用与目的】
  对单只标的的资金流数据做四因子投票：
    主力净流入 / 大单与散户对比 / 资金流趋势（连续流入天数）/ 融资融券占优
  按净多空占比给分，并输出人类可读理由（如「主力净流入(5.2%)」）。

  设计意图：资金流提供「谁在买」的信息，与动量（价格）、价值（估值）形成三维互补。

【03 输入 / 输出】
  输入：
    capital: 资金流表（**必填**，None 或空表直接返回中性空结果）
    kline / fundamental: **本策略不使用**（签名兼容基类）
  输出：
    StrategyResult —— score ∈ [-100, 100]，signal ∈ {bullish, neutral, bearish}

【04 关键口径】
  - **capital 缺失即返回中性空结果**（score=0 / signal=neutral）。
  - 因子有效性由各因子 `is_valid` 决定；无效因子不进入投票分母。
  - 分数公式：净多空占比 × 100。
  - 信号分档：`score > 30` → bullish；`score < -30` → bearish；否则 neutral（对称）。
  - `detail` 字段约定（由 factors/capital.py 决定）：
      main_net: {ratio}；large_vs_small: {pattern}；
      cap_trend: {positive_days, total_days}；margin: {rz_ratio}。

【05 限制与已知缺陷】
  - **完全未应用 SSM 20-10 的资金流调节规则**：SSM 要求「低换手 → 打折、
    高 PE 分位 → 打折」，而本策略**不读换手率、不读估值分位**，
    直接用绝对资金流给分 —— 与选股手册口径直接冲突（本模块最高优先缺陷）。
  - **±30 分档阈值为魔数**，未收敛到常量区（PRM 20-40）。
  - **`detail.get(..., 0)` 默认值掩盖缺失**：`ratio` / `rz_ratio` 缺失时理由里
    显示 0%，看起来像「流入为 0」而非「数据缺失」。
  - **`f_lvs` 的 else 分支无条件记理由**：只要 pattern 非空就 append
    「资金格局: xxx」，即使该因子为 bearish 也会写入 reasons，
    导致 reasons 里混入非命中信息（报告层易误读）。
  - **四因子高度相关**：主力净流入、大单优势、资金趋势本质都是「近期资金方向」，
    投票时同一逻辑被计 3 票，资金维度权重被放大。
  - **无数据窗口声明**：不校验 capital 表覆盖天数（资金趋势因子需要多日数据，
    若只有 1 行则 trend 因子 invalid 或结论脆弱）。
  - **无「资金流与价格背离」检测**：高位放量流入但价格滞涨（派发特征）不会被识别。
  - **无停牌 / 除权处理**：资金流按日累积，除权日前后金额不可比。
  - `signal` 为字符串裸值，同基类的拼写风险。

【06 维护指引】
  - **必须补齐 SSM 20-10 调节**：引入换手率与 PE 分位入参，
    按 FLOW_DISCOUNT_LOW_TURNOVER / FLOW_DISCOUNT_HIGH_VALUATION 打折。
  - 修 `f_lvs` 理由污染 → 把 else 分支的 append 移到单独的非命中说明列表。
  - 若要修重复计票 → 把三只资金方向因子合成单一「资金方向」复合因子。
  - 调整分档 → 提到模块常量区。
"""
from __future__ import annotations

from .base import BaseStrategy, StrategyResult
from ..factors.capital import CapitalFactors

import pandas as pd


class CapitalFlowStrategy(BaseStrategy):
    """资金流入策略：主力净流入 + 大单 vs 散户 + 资金趋势 + 融资占优 多因子投票。

    类级 name 与 CompositeStrategy 的权重键 "capital_flow" 对应。
    """

    name = "capital_flow"
    description = "资金流入策略：主力净流入+大单vs散户+资金趋势"
    weight = 1.0

    def __init__(self):
        """预实例化各资金流因子（无状态，可复用）。"""
        self.main_net = CapitalFactors.MainNetInflow()
        self.large_vs_small = CapitalFactors.LargeVsSmall()
        self.cap_trend = CapitalFactors.CapitalFlowTrend()
        self.margin = CapitalFactors.MarginFactor()

    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """按资金流多因子投票给分（口径见模块 04 节）。

        kline / fundamental 参数仅为签名兼容，本策略**不使用**
        （因此未应用 SSM 20-10 的换手/估值打折规则，见模块 05 节）。
        """
        result = StrategyResult(strategy_name=self.name, code=code)
        # 无资金流数据：返回中性空结果（fail-closed 方向，不进池）
        if capital is None or capital.empty:
            return result

        factors = []
        reasons = []

        # 逐因子计算（各因子自行判断数据充分性）
        f_main = self.main_net.compute(capital)
        f_lvs = self.large_vs_small.compute(capital)
        f_trend = self.cap_trend.compute(capital)
        f_margin = self.margin.compute(capital)

        # 主力净流入：bullish 记流入比例，bearish 记流出（detail 缺失时显示 0%）
        if f_main.is_valid:
            factors.append(f_main)
            if f_main.signal == "bullish":
                reasons.append(f"主力净流入({f_main.detail.get('ratio', 0)}%)")
            elif f_main.signal == "bearish":
                reasons.append(f"主力净流出")

        # 大单 vs 散户：bullish 记「大单优势」，其它只要有 pattern 也记（理由污染点）
        if f_lvs.is_valid:
            factors.append(f_lvs)
            pattern = f_lvs.detail.get("pattern", "")
            if f_lvs.signal == "bullish":
                reasons.append(f"大单优势: {pattern}")
            elif pattern:
                reasons.append(f"资金格局: {pattern}")

        # 资金趋势：连续流入天数 / 总天数
        if f_trend.is_valid:
            factors.append(f_trend)
            if f_trend.signal == "bullish":
                reasons.append(f"连续资金流入({f_trend.detail.get('positive_days', 0)}/{f_trend.detail.get('total_days', 0)}日)")
            elif f_trend.signal == "bearish":
                reasons.append("资金持续流出")

        # 融资融券：只看 bullish（融资占优）
        if f_margin.is_valid:
            factors.append(f_margin)
            if f_margin.signal == "bullish":
                reasons.append(f"融资占优({f_margin.detail.get('rz_ratio', 0)}%)")

        # 全部因子无效：返回中性空结果
        if not factors:
            return result

        # 净多空占比打分（分母为有效因子数）
        bullish_count = sum(1 for f in factors if f.signal == "bullish")
        bearish_count = sum(1 for f in factors if f.signal == "bearish")
        total = len(factors)
        score = (bullish_count - bearish_count) / total * 100
        avg_conf = sum(f.confidence for f in factors) / total

        # 对称分档（±30 为魔数，见模块 05 节）
        result.score = round(score, 1)
        result.signal = "bullish" if score > 30 else ("bearish" if score < -30 else "neutral")
        result.confidence = round(avg_conf, 3)
        result.reasons = reasons
        result.factor_details = {f.name: {"value": f.value, "signal": f.signal} for f in factors}
        return result