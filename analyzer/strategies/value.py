"""analyzer/strategies/value.py — 价值低估策略（v3 架构 · 策略层）

【01 模块定位】
  层归属：v3 架构「策略域」· 价值策略（基本面 / 估值面打分）。
  上游依赖：`strategies/base.py`、`factors/fundamental.py`
            （PE / PB / PS / ROE / RevenueGrowth / ValuationComposite 因子）。
  下游引用：`AnalysisEngine` 默认策略组合（权重 0.40）、`CompositeStrategy`。
  一句话原则：**价值策略只回答「相对同行是否便宜且质地尚可」，
  不回答「能否买」—— 能否买由硬约束闸门（C1–C7）决定。**

【02 作用与目的】
  对单只标的的估值 / 基本面因子做多空投票：
    PE / PB / PS / ROE / 营收增长 五个基础因子 + 估值综合评分（ValuationComposite）
  按净多空占比给分，并输出人类可读理由（如「低PE(12.3)」「高ROE(18.5%)」）。

  与动量策略的差异：本策略**不读 K 线**（kline 参数仅签名兼容），
  纯用 fundamental 截面数据，因此与动量策略相关性低，加权合成时具备互补性。

【03 输入 / 输出】
  输入：
    fundamental: 估值 / 基本面表（**必填**，None 或空表直接返回中性空结果）
    kline / capital: **本策略不使用**（签名兼容基类）
  输出：
    StrategyResult —— score ∈ [-100, 100]，signal ∈ {bullish, neutral, bearish}

【04 关键口径】
  - **fundamental 缺失即返回中性空结果**（score=0 / signal=neutral），符合 fail-closed 方向
    （但不进池，不会误放行）。
  - 因子有效性由各因子 `is_valid` 决定；无效因子不进入投票分母。
  - 估值综合因子（`f_val`）只有在 `is_valid` 时才加入投票，
    且 `value > 60` 时额外记一条理由（60 为魔数，见 05 节）。
  - 分数公式：净多空占比 × 100。
  - 信号分档：`score > 40` → bullish；`score < -20` → bearish；否则 neutral
    （**分档阈值非对称**，见 05 节）。

【05 限制与已知缺陷】
  - **分档阈值 40 / −20 非对称且为魔数**，未收敛到常量区（PRM 20-40）。
    非对称意味着「做多门槛高、做空门槛低」，需在文档中明确这是刻意设计还是笔误。
  - **估值综合分 60 分门槛是魔数**，且 `f_val.value and ...` 的写法把 0 当作假值
    （`value == 0` 时不判理由，虽然结果无害但语义模糊）。
  - **PE / PB / PS 三者高度相关**：低估值标的通常三项同时「便宜」，
    投票时同一逻辑被计 3 票，估值维度权重被严重放大（与动量策略的重复计票同源问题）。
  - **无行业中性化**：不同行业的 PE / PB 中枢差异极大（银行 PB≈1、科技 PB≈5），
    绝对阈值判「低」会系统性偏向传统行业；SSM 25-30 的红利低估值用的是
    「PE 历史分位」而非绝对阈值，本策略口径与之不同。
  - **不校验负值 PE**：亏损股 PE 为负时，因子内部若判为「低 PE」会给出伪低估信号
    （需确认 FundamentalFactors.PE 的实现，见 06 节）。
  - **ROE / 营收增长来自哪一期报表不明确**：无「报告期」对齐逻辑，
    若 fundamental 表混入多期数据（如按行取最新），跨期比较会失真。
  - **`fundamental` 若只含部分列**：对应因子返回 invalid 后静默退出分母，
    最终可能仅凭 1~2 个因子给出 ±100 分（无最小有效因子数下限）。
  - `signal` 为字符串裸值，同基类的拼写风险。
  - 无 point-in-time 守卫：用最新报表数据回填历史截面会引入未来函数。

【06 维护指引】
  - 调整分档 → 提到模块常量区；若非对称是刻意设计，必须在 docs 中写明理由。
  - 若要修行业偏差 → 建议改为「行业内 PE / PB 分位」口径（与 SSM 25-30 对齐）。
  - 若要修重复计票 → 建议把 PE / PB / PS 合成单一「估值便宜度」因子。
  - 负 PE 处理 → 必须与 SSM C1「PE_TTM > 0 且 PB_MRQ > 0」保持一致，禁止伪低估。
"""
from __future__ import annotations

from .base import BaseStrategy, StrategyResult
from ..factors.fundamental import FundamentalFactors

import pandas as pd


class ValueStrategy(BaseStrategy):
    """价值低估策略：低 PE + 低 PB + 高 ROE + 营收增长 多因子投票。

    类级 name 与 CompositeStrategy 的权重键 "value" 对应。
    """

    name = "value"
    description = "价值低估策略：低PE+低PB+高ROE+营收增长"
    weight = 1.0

    def __init__(self):
        """预实例化各基本面因子（无状态，可复用）。"""
        self.pe = FundamentalFactors.PE()
        self.pb = FundamentalFactors.PB()
        self.ps = FundamentalFactors.PS()
        self.roe = FundamentalFactors.ROE()
        self.rev_growth = FundamentalFactors.RevenueGrowth()
        self.val_comp = FundamentalFactors.ValuationComposite()

    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """按基本面多因子投票给价值分（口径见模块 04 节）。

        kline / capital 参数仅为签名兼容，本策略**不使用**。
        """
        result = StrategyResult(strategy_name=self.name, code=code)
        # 无基本面数据：返回中性空结果（fail-closed 方向，不进池）
        if fundamental is None or fundamental.empty:
            return result

        factors = []
        reasons = []

        # 逐因子计算（各因子自行判断数据充分性）
        f_pe = self.pe.compute(fundamental)
        f_pb = self.pb.compute(fundamental)
        f_ps = self.ps.compute(fundamental)
        f_roe = self.roe.compute(fundamental)
        f_rev = self.rev_growth.compute(fundamental)
        f_val = self.val_comp.compute(fundamental)

        # 五个基础因子：仅有效者进入投票（注意 PE/PB/PS 同源，存在重复计票）
        for f in [f_pe, f_pb, f_ps, f_roe, f_rev]:
            if f.is_valid:
                factors.append(f)

        # 理由生成：只为 bullish 因子记理由（与动量策略一致）
        if f_pe.is_valid and f_pe.signal == "bullish":
            reasons.append(f"低PE({f_pe.value})")
        if f_pb.is_valid and f_pb.signal == "bullish":
            reasons.append(f"低PB({f_pb.value})")
        if f_roe.is_valid and f_roe.signal == "bullish":
            reasons.append(f"高ROE({f_roe.value}%)")
        if f_rev.is_valid and f_rev.signal == "bullish":
            reasons.append(f"营收增长({f_rev.value}%)")

        # 估值综合因子：有效才入投票；>60 分额外记理由（60 为魔数）
        if f_val.is_valid:
            factors.append(f_val)
            if f_val.value and f_val.value > 60:
                reasons.append(f"估值综合评分高({f_val.value})")

        # 全部因子无效：返回中性空结果
        if not factors:
            return result

        # 净多空占比打分（分母为有效因子数）
        bullish_count = sum(1 for f in factors if f.signal == "bullish")
        bearish_count = sum(1 for f in factors if f.signal == "bearish")
        total = len(factors)
        score = (bullish_count - bearish_count) / total * 100
        avg_conf = sum(f.confidence for f in factors) / total

        # 非对称分档（40 / −20，魔数，见模块 05 节）
        result.score = round(score, 1)
        result.signal = "bullish" if score > 40 else ("bearish" if score < -20 else "neutral")
        result.confidence = round(avg_conf, 3)
        result.reasons = reasons
        result.factor_details = {f.name: {"value": f.value, "signal": f.signal} for f in factors}
        return result