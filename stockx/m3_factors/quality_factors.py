"""stockx/m3_factors/quality_factors.py — 质量因子族（M3 因子层 · 财务健康维度）

【01 模块定位】
  层归属：M3 因子层 · 质量（quality）维度因子。
  上游依赖：storage.read_financials（M1 财报表）、base.normalize_factor、
        registries.FACTOR_REGISTRY。
  下游引用：M4 模型层（composite 按名合成）、M7 验证层（算 IC）。
  一句话原则：质量因子衡量财务健康度与盈利能力 —— 高 ROE、高毛利率、低杠杆得高分。

【02 作用与目的】
  四个因子：
    roe               —— ROE（净资产收益率），越高越好
    gross_margin      —— 毛利率，越高越好
    debt_ratio_inverse—— 权益比率代理（1 − 资产负债率），低杠杆得高分
    roe_stability     —— 最近 N 期 ROE 标准差的**负值**，越稳定得分越高
  质量维度存在的意义：与价值维度正交 —— 便宜的差公司（价值陷阱）应被质量因子压低，
  贵的好公司应被质量因子抬高；两维度独立后由 M4 合成，避免单一维度主导。

【03 输入 / 输出】
  compute_one_day(symbols, as_of) → pd.Series（按 symbol 索引，rank 标准化到 [-1,1]）
  四个类实例化后注册，注册键 'roe' / 'gross_margin' / 'debt_ratio_inverse' / 'roe_stability'。

【04 关键口径】
  - **取「最新一期」的口径**：`sort_values("report_date").groupby("symbol").last()`
    —— 即每只票现有财报序列中的最后一期，**不是** as_of 当日可得的最近一期。
    as_of 参数在 roe / gross_margin / debt_ratio_inverse 中未被使用（见 05 节前视风险）。
  - debt_ratio 缺失时用 50 填充（等价「假设负债率 50%」），再转权益比率。
  - roe_stability 要求至少 MIN_PERIODS=4 期财报，不足则保持 NaN（fail-closed）。
  - 所有输出最后都走 normalize_factor(method="rank")，为截面分位而非原始值。

【05 限制与已知缺陷】
  - **前视风险（最实质缺陷）**：roe / gross_margin / debt_ratio_inverse 取的是
    「本地库中的最后一期财报」，若库内已含 as_of 之后发布的财报，会用到未来数据。
    as_of 形参未被使用，point-in-time 语义在此失效。
  - `groupby("symbol").last()` 依赖排序后的行序；若同一 report_date 有重复行，
    last() 取到的可能是任意一行（未定义「最新」的平局规则）。
  - debt_ratio 缺失填 50 属**主观先验**，会把「数据缺失」误判为「中性杠杆」，
    与 SSM 10-10 fail-closed 精神冲突（缺失应不通过而非填中值）。
  - roe_stability 逐票 Python 循环，全市场约 5000 次 groupby 切片，性能一般。
  - roe_stability 用「全历史」样本算 std，未限制窗口；上市越久样本越多，
    std 估计越稳定，长历史公司与次新股之间可比性受损。
  - `result[sym] = stability` 前判断 `if sym in result.index`，只过滤非请求代码，
    逻辑冗余（grouped 已来自请求列表）。
  - 无 storage 时由基类兜底为全 NaN（静默）。

【06 维护指引】
  - 修前视风险 → 在 read_financials 后按 `report_date <= as_of` 截断，再取最新一期；
    改动后必须重跑 M7 IC 评估（截断会显著改变因子值与 IC）。
  - 新增质量因子 → 复制任一类结构 + 在底部注册循环加一项。
  - 修改 debt_ratio 缺失填充值 → 需评估对全市场因子分布的影响并记录到 CHANGELOG。
"""
from __future__ import annotations

from datetime import date
from typing import Sequence, Set

import pandas as pd
import numpy as np

from .base import BaseFactor, normalize_factor
from ..registries import FACTOR_REGISTRY


class ROEFactor(BaseFactor):
    """ROE 因子：净资产收益率越高，因子值越高。"""

    name = "roe"
    category = "quality"
    description = "ROE 因子（净资产收益率）"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 ROE 因子值（最新一期 ROE 的截面分位）。

        注意：取的是库内最后一期财报，未按 as_of 截断（前视风险，见模块 05 节）。
        """
        fin = self._storage.read_financials(
            list(symbols),
            ["symbol", "report_date", "roe"],
        )
        if fin.empty:
            return pd.Series(float("nan"), index=list(symbols))

        # 按报告期升序后取每只票的最后一行 = 最新一期
        latest = fin.sort_values("report_date").groupby("symbol").last()
        roe = latest["roe"].reindex(symbols)
        return normalize_factor(roe, method="rank")


class GrossMarginFactor(BaseFactor):
    """毛利率因子：毛利率越高，因子值越高。"""

    name = "gross_margin"
    category = "quality"
    description = "毛利率因子"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算毛利率因子值（最新一期毛利率的截面分位）。

        注意：同样未按 as_of 截断财报（前视风险，见模块 05 节）。
        """
        fin = self._storage.read_financials(
            list(symbols),
            ["symbol", "report_date", "gross_margin"],
        )
        if fin.empty:
            return pd.Series(float("nan"), index=list(symbols))

        latest = fin.sort_values("report_date").groupby("symbol").last()
        gm = latest["gross_margin"].reindex(symbols)
        return normalize_factor(gm, method="rank")


class DebtRatioInverseFactor(BaseFactor):
    """负资产负债率因子：杠杆越低，因子值越高。

    资产负债率 = 总负债 / 总资产。
    因子值 = 1 - 资产负债率（即权益比率）。
    """

    name = "debt_ratio_inverse"
    category = "quality"
    description = "负资产负债率因子（低杠杆得分高）"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算权益比率代理因子值（100 − 资产负债率，再除以 100）。

        缺失的 debt_ratio 用 50 填充（把「缺数据」当作「中等杠杆」，见模块 05 节）。
        """
        fin = self._storage.read_financials(
            list(symbols),
            ["symbol", "report_date", "debt_ratio"],
        )
        if fin.empty:
            return pd.Series(float("nan"), index=list(symbols))

        latest = fin.sort_values("report_date").groupby("symbol").last()
        dr = latest["debt_ratio"].reindex(symbols)
        # 权益比率代理：负债率 50% → 0.5；缺失值按 50 处理（主观先验）
        equity_ratio = (100.0 - dr.fillna(50)) / 100.0  # Equity ratio proxy
        return normalize_factor(equity_ratio, method="rank")


class ROEStabilityFactor(BaseFactor):
    """ROE 稳定性因子：ROE 波动性越低，因子值越高。

    取最近 N 期 ROE 的 std 的负数作为因子值。
    标准差越小 = 盈利越稳定 = 因子值越高。
    """

    name = "roe_stability"
    category = "quality"
    description = "ROE 稳定性因子（盈利波动越低得分越高）"

    MIN_PERIODS = 4  # Minimum financial reports needed

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 ROE 稳定性因子值（−std(ROE) 的截面分位）。

        财报期数 < MIN_PERIODS 的票保持 NaN（样本不足不评估，fail-closed）。
        """
        fin = self._storage.read_financials(
            list(symbols),
            ["symbol", "report_date", "roe"],
        )
        if fin.empty:
            return pd.Series(float("nan"), index=list(symbols))

        result = pd.Series(float("nan"), index=list(symbols))
        grouped = fin.groupby("symbol")
        for sym, group in grouped:
            # 期数不足：无法判断波动性，保持 NaN（不填 0，避免伪「最稳定」）
            if len(group) < self.MIN_PERIODS:
                continue
            roe_std = group["roe"].std()
            # 取负值：std 越小 → 负值越接近 0 → 因子值越高（越稳定）
            stability = -roe_std if pd.notna(roe_std) else np.nan
            if sym in result.index:
                result[sym] = stability

        return normalize_factor(result, method="rank")


# 四个质量因子实例化并注册（注册键 = 类的 name 属性）
for f in [
    ROEFactor(),
    GrossMarginFactor(),
    DebtRatioInverseFactor(),
    ROEStabilityFactor(),
]:
    FACTOR_REGISTRY[f.name] = f