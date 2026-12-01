"""stockx/m3_factors/momentum_factors.py — 动量因子族（M3 因子层 · 趋势维度）

【01 模块定位】
  层归属：M3 因子层 · 动量（momentum）维度因子。
  上游依赖：storage.read_bars（M1 日 K 线）、base.normalize_factor、
        registries.FACTOR_REGISTRY。
  下游引用：M4 模型层（composite 按名合成）、M7 验证层（算 IC）。
  一句话原则：动量因子衡量「强者恒强」—— 近期涨幅大的股票倾向维持强势。

【02 作用与目的】
  三个因子：
    momentum_20d    —— 约 20 个交易日累计收益（跳过最近 1 日）
    momentum_60d    —— 约 60 个交易日累计收益（中期动量）
    momentum_20m_60d—— 20 日动量 − 60 日动量（短期加速 / 减速信号）

  **跳过最近 1 日（SKIP=1）的原因**：T 日收盘价含当日买卖价差与冲击成本反弹，
  用 T 日作为区间端点会把「日内反弹」误读为动量。学术上称 skip-a-day 处理。

【03 输入 / 输出】
  compute_one_day(symbols, as_of) → pd.Series（按 symbol 索引，rank 标准化到 [-1,1]）
  三个类实例化后注册，注册键 'momentum_20d' / 'momentum_60d' / 'momentum_20m_60d'。

【04 关键口径】
  - 窗口以**交易日**计（LOOKBACK），但取数起点用**日历日**回推并加缓冲：
    20 日因子回推 42 天（21×2），60 日因子回推 180 天（60×3）——
    缓冲系数是为覆盖周末与节假日，属经验值。
  - 收益口径：`recent[-1] / recent[0] − 1`，即区间首末收盘价比值（非对数收益）。
  - 样本不足（closes 长度不够 LOOKBACK）时保持 NaN，不做截断计算（fail-closed）。
  - 20 日因子的窗口切片为 `usable[-(LOOKBACK - SKIP):]`，即 21−1 = 20 个交易日。
  - 20−60 动量差直接对两个**已 rank 标准化**的因子做差，再二次 rank 标准化。

【05 限制与已知缺陷】
  - **收益口径是价格比而非对数收益**：跨股票比较时，高波动股在同样对数收益下
    算术收益更大，会系统性偏向高波动标的。
  - **未做复权**：直接读 bars_1d 的原始 close。若窗口内发生除权除息，
    区间收益会被「跳空」污染（除权缺口被误读为下跌）。这是本模块最实质的缺陷，
    正确做法是用 adj_factors 动态复权（见 schemas.py 04 节复权口径）。
  - 20−60 动量差对「已标准化」的两个因子做差：标准化是单调变换但非线性，
    做差后的经济含义不再等价于「原始动量之差」（顺序保持，幅度失真）。
  - `diff = m20_raw.sub(m60_raw, fill_value=0.0)`：任一侧为 NaN 时按 0 处理，
    等于把「缺失」当作「动量 0」，违反 fail-closed（SSM 10-10）。
  - `if sym in result.index` 判断冗余（groupby 来源即请求列表）。
  - 逐票 Python 循环 + groupby 切片，全市场性能一般。
  - LOOKBACK 与实际切片长度存在差 1 的隐式约定（21 vs 20），易在改动时出错。

【06 维护指引】
  - 修复权 → 读 bars 后与 adj_factors 合并算复权价再取收益；改后必须重跑 M7 IC。
  - 修改窗口 → 同时调整 LOOKBACK 与日历日回推倍数，并在 CHANGELOG 记录。
  - 禁止把 SKIP 设为 0 而不评估（会引入日内反弹偏差）。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Sequence, Set

import pandas as pd
import numpy as np

from .base import BaseFactor, normalize_factor
from ..registries import FACTOR_REGISTRY


class Momentum20DFactor(BaseFactor):
    """20 日动量因子：过去 20 个交易日的累计收益率。

    跳过最近 1 日（skip_today=1）以规避买卖价差反弹效应。
    """

    name = "momentum_20d"
    category = "momentum"
    description = "20 日动量因子（跳过 T 日以规避反弹效应）"

    LOOKBACK = 21  # 20 trading days + 1 skip
    SKIP = 1

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 20 日动量（跳过 T 日）并做截面 rank 标准化。

        取数起点用日历日回推 2×窗口，为周末/节假日留缓冲。
        """
        start = as_of - timedelta(days=self.LOOKBACK * 2)  # 日历日缓冲，覆盖周末
        bars = self._storage.read_bars(
            list(symbols),
            fields=["symbol", "date", "close"],
            start=start,
            end=as_of,
        )
        if bars.empty:
            return pd.Series(float("nan"), index=list(symbols))

        result = pd.Series(float("nan"), index=list(symbols))
        for sym, group in bars.groupby("symbol"):
            group = group.sort_values("date")
            closes = group["close"].values
            # 至少需要 SKIP + 2 个收盘价才能构成区间
            if len(closes) <= self.SKIP + 1:
                continue
            # 去掉最近 SKIP 日（规避 T 日买卖价差反弹）
            usable = closes[: -self.SKIP] if self.SKIP > 0 else closes
            if len(usable) < 2:
                continue
            # 从 usable 末尾取 LOOKBACK − SKIP 个交易日（21 − 1 = 20）
            recent = usable[-self.LOOKBACK + self.SKIP:]
            if len(recent) < 2:
                continue
            # 区间首末收盘价比值（非对数收益，见模块 05 节）
            ret = (recent[-1] / recent[0]) - 1
            if sym in result.index:
                result[sym] = ret

        return normalize_factor(result, method="rank")


class Momentum60DFactor(BaseFactor):
    """60 日动量因子：中期趋势动量。"""

    name = "momentum_60d"
    category = "momentum"
    description = "60 日动量因子（中期趋势）"

    LOOKBACK = 60
    SKIP = 1

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 60 日中期动量（跳过 T 日）并做截面 rank 标准化。"""
        start = as_of - timedelta(days=self.LOOKBACK * 3)  # 日历日缓冲（约 3 个月）
        bars = self._storage.read_bars(
            list(symbols),
            fields=["symbol", "date", "close"],
            start=start,
            end=as_of,
        )
        if bars.empty:
            return pd.Series(float("nan"), index=list(symbols))

        result = pd.Series(float("nan"), index=list(symbols))
        for sym, group in bars.groupby("symbol"):
            group = group.sort_values("date")
            closes = group["close"].values
            if len(closes) <= self.SKIP + 1:
                continue
            usable = closes[: -self.SKIP]
            # 样本不足 LOOKBACK 个交易日：不截断计算，保持 NaN（fail-closed）
            if len(usable) < self.LOOKBACK:
                continue
            recent = usable[-self.LOOKBACK:]
            if len(recent) < 2:
                continue
            ret = (recent[-1] / recent[0]) - 1
            if sym in result.index:
                result[sym] = ret

        return normalize_factor(result, method="rank")


class MomentumShortLongFactor(BaseFactor):
    """短期加速因子：20 日动量 - 60 日动量。

    正值 = 短期加速（动量增强）
    负值 = 短期减速（动量衰减，可能是反转信号）
    """

    name = "momentum_20m_60d"
    category = "momentum"
    description = "20 日 − 60 日动量差（短期加速信号）"

    def __init__(self, storage=None):
        super().__init__(storage)
        self._m20 = Momentum20DFactor(storage)
        self._m60 = Momentum60DFactor(storage)

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 20 日动量与 60 日动量之差（短期加速信号）。

        注意：两个分量都是**已 rank 标准化**的值，做差后经济含义不等于原始动量差；
        且 fill_value=0.0 会把缺失当作「动量 0」（违反 fail-closed，见模块 05 节）。
        """
        m20_raw = self._m20.compute_one_day(symbols, as_of)
        m60_raw = self._m60.compute_one_day(symbols, as_of)
        diff = m20_raw.sub(m60_raw, fill_value=0.0)
        return normalize_factor(diff, method="rank")


# 三个动量因子实例化并注册（注册键 = 类的 name 属性）
for f in [
    Momentum20DFactor(),
    Momentum60DFactor(),
    MomentumShortLongFactor(),
]:
    FACTOR_REGISTRY[f.name] = f