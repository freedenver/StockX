"""analyzer/factors/capital.py — 资金面因子族（v3 架构 · 因子层）

【01 模块定位】
  层归属：v3 架构「因子域」· 资金面因子集合（主力 / 大单 / 趋势 / 北向 / 两融）。
  上游依赖：`factors/base.py`（BaseFactor / FactorResult）、pandas、numpy。
  下游引用：`strategies/capital_flow.py`（MainNetInflow / LargeVsSmall /
            CapitalFlowTrend / MarginFactor 四个因子）。
  一句话原则：**资金面因子只描述「钱往哪走」，不判断「这钱该不该跟」——
  换手率与估值分位的打折规则属策略层（SSM 20-10），本层不实现。**

【02 作用与目的】
  以 `CapitalFactors` 命名空间组织 5 个资金因子：
    MainNetInflow（主力净流入占比） / LargeVsSmall（大单 vs 散户格局）
    / CapitalFlowTrend（近 5 日资金流方向） / NorthFlow（北向资金净额）
    / MarginFactor（融资余额占比）

  设计意图：把「谁在买」拆成多个可量化的原子指标，
  供资金流策略做投票，并与动量（价格）、价值（估值）形成互补。

【03 输入 / 输出】
  输入：df —— 资金流 DataFrame，需含列（按因子取用，缺列即该因子无效）：
        main_net_inflow / main_inflow / main_outflow
        large_net_inflow / small_net_inflow
        total_net_inflow / rzye / rqye
        （取值走 `_safe_get` 取最后一行；CapitalFlowTrend 例外，取末 5 行）
  输出：FactorResult（value / signal / confidence / detail）

  各因子 value 语义：
    MAIN_NET    → 主力净流入额（元）；detail.ratio 为占总额百分比
    LARGE_VS_SMALL → 大单与散户的差额占比（−1~1）；detail.pattern 为格局文字
    CAP_TREND   → 近 5 日净流入为正的天数占比（0~1）
    NORTH_FLOW  → 北向净流入额（元）
    MARGIN      → 融资余额占两融总额比例（0~1）；detail.rz_ratio 为百分比

【04 关键口径】
  判定阈值（**全部硬编码魔数，见 05 节**）：
    MAIN_NET:   ratio > 0.1 → bullish；< −0.1 → bearish（占比 ±10%）
    LARGE_VS_SMALL: ratio > 0.3 → bullish；< −0.3 → bearish
    CAP_TREND:  trend_score > 0.7 → bullish；< 0.3 → bearish（近 5 日胜率）
    NORTH_FLOW: 净额 > 0 → bullish；< 0 → bearish（**零阈值，无强度分级**）
    MARGIN:     rz_ratio > 0.9 → bullish；否则一律 neutral（**无 bearish 档**）
  缺口处理：
    - `main_inflow` / `main_outflow` 缺失时按 0 处理（`or 0`），
      导致 total=0 → ratio=0 → 中性（**静默吞缺失**）。
    - `CapitalFlowTrend` 至少需 3 行才计算（`len(df) < 3` 即无效），
      但取窗口是 `tail(5)`，即 3~4 行时窗口不足 5 日（口径不一致）。
    - `MarginFactor` 的 `rqye` 缺失按 0 处理 → rz_ratio=1.0 → 必然 bullish
      （**缺失导致系统性看多，属 fail-closed 违反**）。

【05 限制与已知缺陷】
  - **`MarginFactor` 缺 `rqye` 时 rz_ratio=1.0 → bullish**（最高优先缺陷）：
    融券余额缺失本应判无效，实际却给出「融资占优」的看多信号，
    与 SSM 10-10 fail-closed 直接冲突。
  - **`MainNetInflow` 的 `or 0` 静默吞缺失**：流入 / 流出字段缺失时
    total=0 → ratio=0 → neutral，用户无法区分「资金均衡」与「数据缺失」。
  - **`NorthFlow` 用 0 作分界**：净流入 1 万元与 10 亿元同判 bullish，
    无强度分级；confidence 用 `abs(north)/1e8`（1 亿为满置信）也是硬编码魔数。
  - **`CapitalFlowTrend` 的样本门槛与窗口不一致**：`len < 3` 才判无效，
    但窗口 `tail(5)` —— 3 行时实际只统计 3 天却当成「近 5 日趋势」。
  - **`CapitalFlowTrend` 的 `cum_net` 只用于展示**：不参与信号，
    净额巨大但方向交替（3 正 2 负）仍按天数占比判 bullish。
  - **`MarginFactor` 只有 bullish / neutral 两档**：rz_ratio < 0.9（含 0.5 均衡、
    甚至融券占绝对主导）都不会给出 bearish，方向性缺失。
  - **`MarginFactor` 的 confidence 恒为 0.3**：不随数据质量或偏离程度变化。
  - **全部阈值为魔数**（0.1 / 0.3 / 0.7 / 0.9 / 1e8 / ×5 / ×2），未收敛到常量区。
  - **无窗口声明**：除趋势因子外，其余因子都是「最后一行」快照，
    单日资金流噪声极大（易被大宗 / 协议转让污染），无平滑处理。
  - **无单位声明**：value 有的是「元」有的是「比例」，下游排序不可比。
  - **无停牌 / 除权处理**：资金流按日累积，除权日前后金额口径不一致。
  - **未应用 SSM 20-10 调节**：低换手的高流入（大宗转让）、
    高分位的高流入（派发）在本层无法打折，需策略层补。

【06 维护指引】
  - **必须修 `MarginFactor` 的 fail-closed**：`rqye` 缺失应返回无效（value=None），
    而非按 0 处理得出看多。
  - 修 `or 0` 吞缺失 → 改为显式 `None` 判断，缺失即无效。
  - 调阈值 → 提到模块常量区（如 `MAIN_NET_RATIO_BULL = 0.1`、`MARGIN_RZ_BULL = 0.9`）。
  - 若要平滑噪声 → 建议增加「近 N 日主力净流入均值」因子，替代单日快照。
  - 新增因子 → 在 CapitalFactors 内新增嵌套类，继承 BaseFactor。
"""
from __future__ import annotations

from .base import BaseFactor, FactorResult

import pandas as pd
import numpy as np


class CapitalFactors:
    """资金面因子族命名空间（内部嵌套 5 个因子类）。

    仅作命名空间用，不实例化；调用方式：`CapitalFactors.MainNetInflow().compute(df)`。
    """

    class MainNetInflow(BaseFactor):
        """主力净流入因子：净流入占「流入+流出」总额的比例。

        口径：占比 > 10% 判 bullish，< −10% 判 bearish。
        """

        name = "MAIN_NET"
        description = "主力净流入"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算主力净流入占比；净额缺失即无效（流入/流出缺失按 0 处理）。"""
            net = self._safe_get(df, "main_net_inflow")
            if net is None:
                return FactorResult(name=self.name, value=net, signal="neutral")
            # 流入 / 流出缺失时按 0 处理（静默吞缺失，见模块 05 节）
            inflow = self._safe_get(df, "main_inflow") or 0
            outflow = self._safe_get(df, "main_outflow") or 0
            total = inflow + outflow
            # 总额为 0（数据缺失或完全对冲）：ratio 记 0，最终判中性
            ratio = net / total if total > 0 else 0
            signal = "bullish" if ratio > 0.1 else ("bearish" if ratio < -0.1 else "neutral")
            return FactorResult(
                name=self.name, value=round(net, 0), signal=signal,
                # 置信度 = |ratio|×5，上限 1.0
                confidence=min(abs(ratio) * 5, 1.0),
                detail={"net_inflow": round(net, 0), "ratio": round(ratio * 100, 2)},
            )

    class LargeVsSmall(BaseFactor):
        """大单 vs 散户因子：大单净额与散户净额的差额占比，并给出资金格局文字。

        口径：差额占比 > 0.3 判 bullish（大单主导），< −0.3 判 bearish。
        """

        name = "LARGE_VS_SMALL"
        description = "大单vs散户资金对比"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算大单 / 散户差额占比；任一字段缺失即无效。"""
            large = self._safe_get(df, "large_net_inflow")
            small = self._safe_get(df, "small_net_inflow")
            if large is None or small is None:
                return FactorResult(name=self.name)
            diff = large - small
            total = abs(large) + abs(small)
            # 两者皆 0 时 ratio 记 0（避免除零）
            ratio = diff / total if total > 0 else 0
            # 四象限格局判定（仅作文字展示，不参与打分）
            if large > 0 and small < 0:
                pattern = "主力吸筹散户出逃"
            elif large < 0 and small > 0:
                pattern = "主力出逃散户接盘"
            elif large > 0 and small > 0:
                pattern = "资金一致流入"
            else:
                pattern = "资金一致流出"
            signal = "bullish" if ratio > 0.3 else ("bearish" if ratio < -0.3 else "neutral")
            return FactorResult(
                name=self.name, value=round(ratio, 4), signal=signal,
                # 置信度 = |ratio|×2，上限 1.0
                confidence=min(abs(ratio) * 2, 1.0),
                detail={"large_net": round(large, 0), "small_net": round(small, 0),
                        "pattern": pattern},
            )

    class CapitalFlowTrend(BaseFactor):
        """资金流向趋势因子：近 5 日主力净流入为正的天数占比。

        口径：胜率 > 0.7 判 bullish，< 0.3 判 bearish。
        """

        name = "CAP_TREND"
        description = "资金流向趋势(近5日)"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """统计末 5 日正流入胜率；样本 < 3 行或全为 NaN 即无效。"""
            net_col = "main_net_inflow"
            # 至少 3 行才可谈「趋势」（但窗口是 5 行，口径不一致，见模块 05 节）
            if net_col not in df.columns or len(df) < 3:
                return FactorResult(name=self.name)
            net = pd.to_numeric(df[net_col], errors="coerce").tail(5)
            if net.empty or net.isna().all():
                return FactorResult(name=self.name)
            positive_days = (net > 0).sum()
            # 分母为有效（非 NaN）天数，避免缺失拉低胜率
            total_days = len(net.dropna())
            trend_score = positive_days / total_days if total_days > 0 else 0.5
            cum_net = net.sum()
            signal = "bullish" if trend_score > 0.7 else ("bearish" if trend_score < 0.3 else "neutral")
            return FactorResult(
                name=self.name, value=round(trend_score, 4), signal=signal,
                # 置信度 = 偏离 0.5 的程度（0~1）
                confidence=abs(trend_score - 0.5) * 2,
                detail={"positive_days": int(positive_days), "total_days": total_days,
                        "cumulative_net": round(cum_net, 0)},
            )

    class NorthFlow(BaseFactor):
        """北向资金因子：北向净流入额（正为净买入，负为净卖出）。

        口径：> 0 判 bullish，< 0 判 bearish（**零阈值，无强度分级**）。
        """

        name = "NORTH_FLOW"
        description = "北向资金"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """按净额符号判方向；缺失即无效。"""
            north = self._safe_get(df, "total_net_inflow")
            if north is None:
                return FactorResult(name=self.name, value=north, signal="neutral")
            signal = "bullish" if north > 0 else ("bearish" if north < 0 else "neutral")
            return FactorResult(
                name=self.name, value=round(north, 0), signal=signal,
                # 置信度 = |净额| / 1 亿（1 亿为满置信，硬编码魔数）
                confidence=min(abs(north) / 1e8, 1.0),
                detail={"total_net_inflow": round(north, 0)},
            )

    class MarginFactor(BaseFactor):
        """融资融券因子：融资余额占两融总额比例。

        口径：rz_ratio > 0.9 判 bullish，否则一律 neutral（无 bearish 档）。
        """

        name = "MARGIN"
        description = "融资融券因子"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算融资占比；融资余额缺失即无效，**融券缺失按 0 处理（缺陷）**。"""
            rzye = self._safe_get(df, "rzye")
            rqye = self._safe_get(df, "rqye")
            if rzye is None:
                return FactorResult(name=self.name)
            # 融券缺失按 0 → rz_ratio=1.0 → 必然 bullish（fail-closed 违反，见模块 05 节）
            rqye = rqye or 0
            total = rzye + rqye
            # 总额为 0 时取 0.5（中性均衡），避免除零
            rz_ratio = rzye / total if total > 0 else 0.5
            signal = "bullish" if rz_ratio > 0.9 else "neutral"
            return FactorResult(
                name=self.name, value=round(rz_ratio, 4), signal=signal,
                # 置信度固定 0.3（不随数据质量变化）
                confidence=0.3,
                detail={"rzye": round(rzye, 0), "rqye": round(rqye, 0),
                        "rz_ratio": round(rz_ratio * 100, 2)},
            )