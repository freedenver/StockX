"""analyzer/strategies/momentum.py — 动量突破策略（v3 架构 · 策略层）

【01 模块定位】
  层归属：v3 架构「策略域」· 动量策略（技术面打分）。
  上游依赖：`strategies/base.py`（BaseStrategy / StrategyResult）、
            `factors/technical.py`（MA / MACD / RSI / VolumeRatio 因子）。
  下游引用：`AnalysisEngine` 默认策略组合（权重 0.40）、`CompositeStrategy` 加权合成。
  一句话原则：**动量策略只统计「技术因子多空个数」，不做基本面判断 ——
  基本面与资金面的否决权在硬约束与其它策略，不在本策略。**

【02 作用与目的】
  对单只标的的 K 线计算 5 个技术因子（MA5 / MA20 / MACD / RSI / 量比），
  统计其中「看多因子数」与「看空因子数」，按净多空占比给分：
    score = (bullish_count − bearish_count) / total × 100
  并生成人类可读的命中理由（如「MACD金叉」「RSI超卖」）。

  设计意图：用「多因子投票」代替单指标触发，降低单一指标噪声
  （与 SSM 20-20「量能联合分档、禁止单指标给分」同一哲学）。

【03 输入 / 输出】
  输入：
    code: 标的代码（仅透传进结果，不参与计算）
    kline: 日 K 线（需含 close / volume 等列；由各因子自行解析）
    fundamental / capital: **本策略不使用**（签名兼容基类）
  输出：
    StrategyResult —— score ∈ [-100, 100]，signal ∈ {bullish, neutral, bearish}，
    confidence = 各因子置信度均值，factor_details = 各因子 {value, signal}

【04 关键口径】
  - **最少 30 根 K 线**才参与计算（`len(kline) < 30` 直接返回中性空结果）。
  - 因子有效性由各因子自身 `is_valid` 决定：无效因子**不进入投票分母**。
  - 分数公式：净多空占比 × 100；分母为**有效因子个数**（不是固定 5）。
  - 信号分档阈值：`score > 30` → bullish；`score < -30` → bearish；否则 neutral。
  - 置信度 = 有效因子 confidence 的算术平均。
  - MA 参数默认 5 / 20 日，可在构造时覆盖（`ma_short` / `ma_long`）。

【05 限制与已知缺陷】
  - **±30 分档阈值是函数内魔数**，未收敛到常量区（PRM 20-40）。
  - **无因子权重**：MA / MACD / RSI / 量比四类因子等权投票，
    但信息含量差异显著（MACD 与 MA 高度相关，实际等价于 MA 类因子双计）。
  - **无因子相关性去重**：MA5/MA20 同时加入 factors 列表，
    一次「均线多头」实际贡献 2 票（bullish_count +2），存在重复计数偏差。
  - **`reasons` 与信号可能矛盾**：某因子 bearish 时也会写理由（如「RSI超买」），
    但理由列表最终直接透出，报告层若不解析容易误读为「命中原因」。
  - **`fundamental` / `capital` 完全忽略**：估值极端高估、资金大幅流出都不影响
    本策略分数（策略层不设否决权，依赖上层硬约束兜底）。
  - **`len(kline) < 30` 与因子自身窗口可能不一致**：若 MA 周期被调到 60，
    30 根 K 线仍会进入计算，因子返回 invalid 后总分为 0（静默中性）。
  - **无停牌 / 缺口处理**：K 线行号即时间轴，停牌缺行会让「近 N 日」错位。
  - **`round(score, 1)` 后才判档**：边界值（30.04 → 30.0）可能因四舍五入
    跨档，判定顺序为「先 round 再比阈值」。
  - `signal` 为字符串裸值，与基类同样的拼写风险。
  - 无「最小有效因子数」下限：仅 1 个因子有效时，单因子即可决定 ±100 分。

【06 维护指引】
  - 调整分档阈值 → 提到模块顶部常量（如 `MOMENTUM_BULLISH_MIN = 30.0`）。
  - 若要去重 → 建议把 MA5/MA20 合并为一个「均线排列」复合因子。
  - 若要引入否决 → 建议在复合层（CompositeStrategy）做跨策略否决，
    而不是在本策略内读 fundamental（保持策略单一职责）。
  - 因子窗口变更 → 必须同步调整 `len(kline) < 30` 的最小样本门槛。
"""
from __future__ import annotations

from .base import BaseStrategy, StrategyResult
from ..factors.technical import TechnicalFactors

import pandas as pd


class MomentumStrategy(BaseStrategy):
    """动量突破策略：MA 金叉 + MACD + 量比 + RSI 多因子投票。

    类级 name 与 CompositeStrategy 的权重键 "momentum" 对应。
    """

    name = "momentum"
    description = "动量突破策略：MA金叉+MACD+量比+RSI"
    weight = 1.0

    def __init__(self, ma_short: int = 5, ma_long: int = 20):
        """构造策略并预实例化各技术因子。

        Args:
            ma_short: 短均线周期（默认 5）。
            ma_long: 长均线周期（默认 20）。
        """
        # 因子实例在构造期一次性建好，evaluate 时复用（无状态计算，线程安全前提）
        self.ma5 = TechnicalFactors.MA(ma_short)
        self.ma20 = TechnicalFactors.MA(ma_long)
        self.macd = TechnicalFactors.MACD()
        self.rsi = TechnicalFactors.RSI()
        self.vol = TechnicalFactors.VolumeRatio()

    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """按多因子投票给动量分（口径见模块 04 节）。

        fundamental / capital 参数仅为签名兼容，本策略**不使用**。
        """
        result = StrategyResult(strategy_name=self.name, code=code)
        # 样本不足 30 根：直接返回中性空结果（不报错、不打分）
        if kline.empty or len(kline) < 30:
            return result

        factors = []
        reasons = []

        # 逐因子计算（各因子自行判断数据是否足够，无效则 is_valid=False）
        f_ma5 = self.ma5.compute(kline)
        f_ma20 = self.ma20.compute(kline)
        f_macd = self.macd.compute(kline)
        f_rsi = self.rsi.compute(kline)
        f_vol = self.vol.compute(kline)

        # MA 因子：两条均线均有效才计入（注意二者同源，存在重复计票，见模块 05 节）
        if f_ma5.is_valid and f_ma20.is_valid:
            factors.append(f_ma5)
            factors.append(f_ma20)
            if f_ma5.signal == "bullish" and f_ma20.signal == "bullish":
                reasons.append(f"MA{self.ma5.period}上穿MA{self.ma20.period}均线多头")
            elif f_ma5.signal == "bearish":
                reasons.append(f"MA{self.ma5.period}跌破均线")

        # MACD：优先报金叉（比单纯多头更强的信号），其次多头 / 空头
        if f_macd.is_valid:
            factors.append(f_macd)
            if f_macd.detail.get("golden_cross"):
                reasons.append("MACD金叉")
            elif f_macd.signal == "bullish":
                reasons.append("MACD多头")
            elif f_macd.signal == "bearish":
                reasons.append("MACD空头")

        # RSI：bullish = 超卖（反转做多），bearish = 超买
        if f_rsi.is_valid:
            factors.append(f_rsi)
            if f_rsi.signal == "bullish":
                reasons.append(f"RSI超卖({f_rsi.value})")
            elif f_rsi.signal == "bearish":
                reasons.append(f"RSI超买({f_rsi.value})")

        # 量比：只看 bullish（放量），缩量不单独记理由
        if f_vol.is_valid:
            factors.append(f_vol)
            if f_vol.signal == "bullish":
                reasons.append(f"放量(量比{f_vol.value})")

        # 全部因子无效：返回中性空结果（分数保持 0）
        if not factors:
            return result

        # 净多空占比打分：分母为有效因子数（不是固定 5）
        bullish_count = sum(1 for f in factors if f.signal == "bullish")
        bearish_count = sum(1 for f in factors if f.signal == "bearish")
        total = len(factors)
        score = (bullish_count - bearish_count) / total * 100
        avg_conf = sum(f.confidence for f in factors) / total

        # 先 round 再判档（±30 为魔数，见模块 05 节）
        result.score = round(score, 1)
        result.signal = "bullish" if score > 30 else ("bearish" if score < -30 else "neutral")
        result.confidence = round(avg_conf, 3)
        result.reasons = reasons
        # 因子明细：{因子名: {value, signal}}，供报告层展示
        result.factor_details = {f.name: {"value": f.value, "signal": f.signal} for f in factors}
        return result