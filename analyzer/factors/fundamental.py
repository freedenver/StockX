"""analyzer/factors/fundamental.py — 基本面 / 估值因子族（v3 架构 · 因子层）

【01 模块定位】
  层归属：v3 架构「因子域」· 基本面因子集合（纯截面估值 / 财务指标）。
  上游依赖：`factors/base.py`（BaseFactor / FactorResult）、pandas、numpy。
  下游引用：`strategies/value.py`（PE / PB / PS / ROE / RevenueGrowth / ValuationComposite）。
  一句话原则：**本层只把「报表数字」翻译成「单指标多空信号」，
  不做行业中性化、不做历史分位、不做跨因子合成。**

【02 作用与目的】
  以 `FundamentalFactors` 命名空间组织 6 个因子：
    PE（滚动市盈率） / PB（市净率） / PS（市销率） / ROE（净资产收益率）
    / RevenueGrowth（营收增长率） / ValuationComposite（PE+PB+ROE 加权估值综合分）

  设计意图：把估值与质地的判断原子化，供价值策略做投票；
  综合因子则提供「一眼看估值贵不贵」的聚合分数（0~100）。

【03 输入 / 输出】
  输入：df —— 基本面 DataFrame，需含列（按因子取用，缺列即该因子无效）：
        pe_ttm / pb_mrq / ps_ttm / roe / revenue_growth
        （取值走 `_safe_get`，默认取最后一行，依赖行序，见 base.py 05 节）
  输出：FactorResult（value / signal / confidence / detail）

  各因子 value 语义：
    PE → PE_TTM 值；PB → PB_MRQ 值；PS → PS_TTM 值；
    ROE → ROE 百分数（如 15 表示 15%）；RevenueGrowth → 营收增长率百分数；
    VAL_COMP → 0~100 的加权综合分

【04 关键口径】
  判定阈值（**全部硬编码魔数，见 05 节**）：
    PE:  `0 < PE < 25` → bullish；`PE > 60` → bearish
    PB:  `0 < PB < 1.5` → bullish；`PB > 8` → bearish
    PS:  `0 < PS < 3` → bullish；`PS > 10` → bearish
    ROE: `ROE > 15` → bullish；`ROE < 5` → bearish
    REV: `增长 > 20%` → bullish；`增长 < −10%` → bearish
    VAL_COMP（三项加权，缺项则该项不进分母但权重也不补）：
      pe_score = clamp(100 − PE×2, 0, 100) × 0.4
      pb_score = clamp(100 − PB×10, 0, 100) × 0.3
      roe_score = clamp(ROE×4, 0, 100) × 0.3
      total > 60 → bullish；total < 30 → bearish
  **PE / PB / PS 的负值与非正值**：PE ≤ 0 时直接返回 `value=pe, signal=neutral`，
  即「有值但无效」——注意此时 `is_valid` 为 True（value 非 None），
  策略层会把它当作有效因子计入分母（口径缺陷，见 05 节）。

【05 限制与已知缺陷】
  - **全部阈值为魔数**（25/60、1.5/8、3/10、15/5、20/−10、2/10/4、0.4/0.3/0.3），
    未收敛到常量区（PRM 20-40）。
  - **绝对阈值无行业中性化**：银行 PB≈1、科技 PB≈5，用统一阈值判「便宜」
    会系统性偏向传统行业；SSM 25-30 的红利低估值用的是 PE 历史分位，口径不一致。
  - **负 PE 返回 `value=pe`（非 None）→ is_valid=True**：策略层会把亏损股
    （PE=−10）当作「有效因子」计入投票分母，且其 signal 为 neutral ——
    等于「白占一个名额」，稀释其它因子的权重。与 SSM C1（PE_TTM > 0）精神冲突。
  - **PB 的 bearish 不判负值**：`pb = −2` 时 `0 < pb < 1.5` 为 False，
    `pb > 8` 也为 False → 落到 neutral，负净资产公司被判「中性」而非无效。
  - **ValuationComposite 的权重不重归一**：只有 PE 一项有效时，total 最大仅 40，
    永远达不到 60 的 bullish 门槛 → **缺项即系统性不可能看多**（偏保守但不可控）。
  - **ValuationComposite 的 clamp 上限掩盖极端**：PE=5 与 PE=0.1 的 pe_score 都是 90，
    极低估值无法体现优势。
  - **PE / PB / PS 口径混杂**：TTM 与 MRQ 混用（PE_TTM / PB_MRQ / PS_TTM），
    跨标的比较时分子分母的时间口径不一致。
  - **ROE 未标注是单季还是年报**：若上游给的是单季 ROE，15% 的阈值完全失真
    （年报 ROE 与单季 ROE 差 4 倍量级）。
  - **RevenueGrowth 未标注同比 / 环比 / 单季**，阈值 20% 的语义不明确。
  - **无历史分位**：PE 25 在牛市顶部与熊市底部含义完全不同，
    绝对阈值无法识别「低 PE 陷阱」（周期股盈利高点 PE 极低）。
  - **无报告期对齐**：取最后一行即「最新一期」，不做 point-in-time 校验，
    用最新报表回填历史截面会引入未来函数。
  - `detail` 的键名与因子名不统一（`PE_TTM` vs `pe_score`），下游难统一消费。

【06 维护指引】
  - 调阈值 → 必须提到模块常量区（如 `PE_LOW_MAX = 25`、`PE_HIGH_MIN = 60`），
    并与 `stockx/hard_constraints.py` 的估值常量对齐，避免两套口径。
  - 修负 PE → 建议 PE ≤ 0 时返回 `value=None`（判无效），
    或在策略层按 SSM C1 直接淘汰，禁止把负 PE 计入投票分母。
  - 若要行业中性 → 建议新增「行业内分位」因子，而非改本层绝对阈值。
  - 若要 point-in-time → 必须由调用方传入已裁剪到 as_of 的 fundamental 表。
  - 新增因子 → 在 FundamentalFactors 内新增嵌套类，继承 BaseFactor。
"""
from __future__ import annotations

from .base import BaseFactor, FactorResult

import pandas as pd
import numpy as np


class FundamentalFactors:
    """基本面 / 估值因子族命名空间（内部嵌套 6 个因子类）。

    仅作命名空间用，不实例化；调用方式：`FundamentalFactors.PE().compute(df)`。
    """

    class PE(BaseFactor):
        """滚动市盈率因子：低 PE 判便宜，高 PE 判昂贵。

        注意 PE ≤ 0（亏损）时返回 `value=pe, signal=neutral` ——
        value 非 None 故 is_valid 为 True（口径缺陷，见模块 05 节）。
        """

        name = "PE_TTM"
        description = "滚动市盈率"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 PE 分档；PE ≤ 0 或缺失时返回中性（负值仍算有效，见模块 05 节）。"""
            pe = self._safe_get(df, "pe_ttm")
            # PE ≤ 0（亏损或缺失）：给中性，但 value 保留 → 仍会被策略层计入分母
            if pe is None or pe <= 0:
                return FactorResult(name=self.name, value=pe, signal="neutral")
            # <25 便宜、>60 昂贵（魔数，见模块 05 节）
            signal = "bullish" if pe < 25 else ("bearish" if pe > 60 else "neutral")
            confidence = 0.6 if pe < 25 or pe > 60 else 0.3
            return FactorResult(name=self.name, value=round(pe, 2), signal=signal,
                                confidence=confidence, detail={"PE_TTM": round(pe, 2)})

    class PB(BaseFactor):
        """市净率因子：0<PB<1.5 判便宜，PB>8 判昂贵。

        负 PB（负净资产）不判 bearish 也不判无效，落到 neutral（见模块 05 节）。
        """

        name = "PB_MRQ"
        description = "市净率"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 PB 分档；缺失即无效（value=None）。"""
            pb = self._safe_get(df, "pb_mrq")
            if pb is None:
                return FactorResult(name=self.name, value=pb, signal="neutral")
            # 负 PB 两个条件都不满足 → neutral（未识别负净资产）
            signal = "bullish" if 0 < pb < 1.5 else ("bearish" if pb > 8 else "neutral")
            return FactorResult(name=self.name, value=round(pb, 2), signal=signal,
                                confidence=0.5 if 0 < pb < 1.5 else 0.2,
                                detail={"PB_MRQ": round(pb, 2)})

    class PS(BaseFactor):
        """市销率因子：0<PS<3 判便宜，PS>10 判昂贵。"""

        name = "PS_TTM"
        description = "市销率"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 PS 分档；缺失即无效（value=None）。"""
            ps = self._safe_get(df, "ps_ttm")
            if ps is None:
                return FactorResult(name=self.name, value=ps, signal="neutral")
            signal = "bullish" if 0 < ps < 3 else ("bearish" if ps > 10 else "neutral")
            return FactorResult(name=self.name, value=round(ps, 2), signal=signal,
                                confidence=0.4 if 0 < ps < 3 else 0.2,
                                detail={"PS_TTM": round(ps, 2)})

    class ROE(BaseFactor):
        """净资产收益率因子：ROE>15 判优质，ROE<5 判低质（单位：百分数）。"""

        name = "ROE"
        description = "净资产收益率"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 ROE 分档；缺失即无效（value=None）。"""
            roe = self._safe_get(df, "roe")
            if roe is None:
                return FactorResult(name=self.name, value=roe, signal="neutral")
            signal = "bullish" if roe > 15 else ("bearish" if roe < 5 else "neutral")
            return FactorResult(name=self.name, value=round(roe, 2), signal=signal,
                                confidence=0.6 if roe > 15 else 0.2,
                                detail={"ROE": round(roe, 2)})

    class RevenueGrowth(BaseFactor):
        """营收增长率因子：>20% 判高增长，<−10% 判收缩（单位：百分数）。"""

        name = "REV_GROWTH"
        description = "营收增长率"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算营收增长分档；缺失即无效（value=None）。"""
            growth = self._safe_get(df, "revenue_growth")
            if growth is None:
                return FactorResult(name=self.name, value=growth, signal="neutral")
            signal = "bullish" if growth > 20 else ("bearish" if growth < -10 else "neutral")
            return FactorResult(name=self.name, value=round(growth, 2), signal=signal,
                                confidence=0.5 if growth > 20 else 0.2,
                                detail={"revenue_growth_pct": round(growth, 2)})

    class ValuationComposite(BaseFactor):
        """估值综合评分因子：PE(0.4) + PB(0.3) + ROE(0.3) 加权成 0~100 分。

        缺项时该项不参与，权重**不重归一** → 缺项会系统性压低总分（见模块 05 节）。
        """

        name = "VAL_COMP"
        description = "估值综合评分"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算加权估值综合分；三项全缺则返回无效结果。"""
            scores = []
            details = {}
            # PE 分项：越低越好，100 − PE×2，clamp 到 [0,100]，权重 0.4
            pe = self._safe_get(df, "pe_ttm")
            if pe is not None and pe > 0:
                pe_score = max(0, min(100, 100 - pe * 2))
                scores.append(pe_score * 0.4)
                details["pe_score"] = round(pe_score, 1)
            # PB 分项：越低越好，100 − PB×10，clamp 到 [0,100]，权重 0.3
            pb = self._safe_get(df, "pb_mrq")
            if pb is not None and pb > 0:
                pb_score = max(0, min(100, 100 - pb * 10))
                scores.append(pb_score * 0.3)
                details["pb_score"] = round(pb_score, 1)
            # ROE 分项：越高越好，ROE×4，clamp 到 [0,100]，权重 0.3
            roe = self._safe_get(df, "roe")
            if roe is not None:
                roe_score = max(0, min(100, roe * 4))
                scores.append(roe_score * 0.3)
                details["roe_score"] = round(roe_score, 1)
            # 三项全缺：无法给综合分，返回无效
            if not scores:
                return FactorResult(name=self.name)
            # 直接求和（权重不重归一 → 缺项即上限被压低，见模块 05 节）
            total = sum(scores)
            signal = "bullish" if total > 60 else ("bearish" if total < 30 else "neutral")
            return FactorResult(name=self.name, value=round(total, 1), signal=signal,
                                confidence=total / 100, detail=details)