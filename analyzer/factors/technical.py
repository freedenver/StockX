"""analyzer/factors/technical.py — 技术面因子族（v3 架构 · 因子层）

【01 模块定位】
  层归属：v3 架构「因子域」· 技术面因子集合（纯 K 线派生，不含基本面 / 资金流）。
  上游依赖：`factors/base.py`（BaseFactor / FactorResult）、pandas、numpy。
  下游引用：`strategies/momentum.py`（MA / MACD / RSI / VolumeRatio 四个因子）。
  一句话原则：**每个因子只输出「单指标值 + 单指标多空信号」，
  多因子投票与加权在 strategies 层完成（本模块不做合成）。**

【02 作用与目的】
  以 `TechnicalFactors` 命名空间组织 6 个技术因子（嵌套类，便于按族调用）：
    MA（移动平均偏离） / MACD / RSI / KDJ / BollingerBands / VolumeRatio
  每个因子的 compute(df) 从日 K 线中取出所需列，计算指标，
  并按固定阈值给出 signal（bullish / neutral / bearish）与 confidence。

  设计意图：因子是「原子」，同族因子共享同一命名空间，
  既避免模块级命名污染，又能在策略层按需挑选。

【03 输入 / 输出】
  输入：df —— 日 K 线 DataFrame，需含列：
        close（全部因子必需）；high / low（仅 KDJ 必需）；volume（仅 VolumeRatio 必需）
  输出：FactorResult（name / value / rank / signal / confidence / detail）

  各因子 value 语义：
    MA      → 均线值（detail 含 current / deviation_pct）
    MACD    → MACD 柱值（detail 含 DIF / DEA / MACD_bar / golden_cross）
    RSI     → RSI 值 0~100
    KDJ     → J 值（detail 含 K / D / J）
    BOLL    → %B（收盘价在布林带中的相对位置，detail 含上中下轨 / bandwidth）
    VOL_RATIO → 量比（当日量 / 前 5 日均量）

【04 关键口径】
  样本门槛（不足即返回无效 FactorResult，value=None）：
    MA: `len < period`；MACD: `len < 35`；RSI: `len < period+1`；
    KDJ: `len < 9`；BOLL: `len < period`；VOL_RATIO: `len < 6`
  判定阈值（**全部为硬编码魔数，见 05 节**）：
    MA:      偏离 ±2% 判多 / 空（confidence = min(|dev|×5, 1.0)）
    MACD:    金叉 或 (DIF>DEA 且 柱>0) → bullish；反向 → bearish
    RSI:     <30 超卖 → bullish；>70 超买 → bearish
    KDJ:     K>D 且 J<100 → bullish；K<D 且 J>0 → bearish
    BOLL:    %B < 0.2 → bullish（触下轨）；%B > 0.8 → bearish（触上轨）
    VOL_RATIO: 量比 > 2.0 → bullish（放量）；< 0.5 → bearish（缩量）
  置信度：各因子自带固定档位（0.2~0.8），不是统计显著性，仅用于加权排序。

【05 限制与已知缺陷】
  - **全部阈值为函数内魔数**（2%、30/70、0.2/0.8、2.0/0.5、EMA 12/26/9、KDJ 9 日等），
    未收敛到常量区（PRM 20-40）；调参需改代码而非改配置。
  - **`close.iloc[-1]` 返回 numpy 标量而非 None**：`if ma is None or cur is None` 的
    None 检查形同虚设（NaN 由 `ma == 0` 与后续运算间接暴露），
    若窗口内全为 NaN，`ma` 为 NaN，`deviation` 为 NaN，
    `signal` 比较恒为 False → 落到 neutral 而**不是**无效 —— 静默给中性。
  - **MA 的 value 存的是「均线值」而非「偏离度」**：rank 存偏离度，
    字段语义与其它因子不一致（下游若按 value 排序会得到不同量纲）。
  - **KDJ 用 Python 逐行循环**（`for i in range(len(df))`）：O(n) 次 pandas 切片，
    全市场逐票计算时是明显性能热点；且初值 K=D=50 会让前若干根 K 线失真。
  - **MACD 的 golden_cross 判定读 `dif.iloc[-2]`**：未校验 `dea` 长度，
    仅在 `len(dif) > 1` 时短路，若数据含 NaN 会得到 False（静默不判金叉）。
  - **RSI 用 `loss.replace(0, np.nan)`**：连续上涨（loss=0）时 rs=NaN → rsi=NaN
    → 返回无效因子，导致强趋势股**反而没有 RSI 信号**（系统性缺失）。
  - **BOLL 的 `cur_ma` 为 0 时 bandwidth=0**：除零被静默吞成 0，不报错。
  - **VOL_RATIO 的「前 5 日均量」是 `iloc[-6:-1]`**：硬编码 5 日窗口，
    与 SSM 的 `VOL_BASE_DAYS` 常量不一致（口径漂移风险）。
  - **`self.name` 被实例属性覆盖**：MA 在 `__init__` 里写 `self.name = f"MA{period}"`，
    覆盖了类级 name；其余因子用类级 name，实例化后行为不一致。
  - **无除权 / 复权校验**：未复权 K 线在除权日会产生价格跳空，
    MA / MACD / BOLL 全部失真（需上游保证传入复权价）。
  - **无停牌处理**：停牌缺行时「近 N 日」按行数而非日历日计算，窗口错位。
  - **无单位 / 无因子方向声明**：value 的语义各因子不同（值 / 位置 / 比值），
    下游无法统一消费，只能靠 detail 约定。

【06 维护指引】
  - 调整阈值 → 必须提到模块顶部常量区（如 `MA_DEVIATION_PCT = 0.02`、
    `RSI_OVERSOLD = 30`、`VOL_RATIO_HOT = 2.0`），并与 SSM 的 `VOL_RATIO_*` 对齐。
  - 性能优化 → KDJ 建议改写为 pandas rolling 的向量化实现。
  - 修 RSI 缺失 → 连续上涨时应判 RSI=100（而非 NaN），避免强趋势股丢信号。
  - 新增技术因子 → 在 TechnicalFactors 内新增嵌套类，继承 BaseFactor，
    实现 compute 并返回 FactorResult；缺失一律返回 value=None。
  - 复权 → 本模块假定入参已复权，若上游未复权必须在调用侧显式转换并注明。
"""
from __future__ import annotations

from .base import BaseFactor, FactorResult

import pandas as pd
import numpy as np


class TechnicalFactors:
    """技术面因子族命名空间（内部嵌套 6 个因子类）。

    仅作命名空间用，不实例化；调用方式：`TechnicalFactors.MA(20).compute(df)`。
    """

    class MA(BaseFactor):
        """移动平均线偏离因子。

        口径：收盘价相对 N 日均线的偏离度，±2% 以上判多空。
        value = 均线值（**不是偏离度**，偏离度在 rank 与 detail 中）。
        """

        name = "MA"
        description = "移动平均线"

        def __init__(self, period: int = 20):
            """记录周期并改写实例 name（类级 name 被覆盖，见模块 05 节）。"""
            self.period = period
            self.name = f"MA{period}"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算均线偏离；样本不足 period 根即返回无效结果。"""
            close = self._safe_series(df, "close")
            # 样本不足：无法形成 N 日均线，直接判无效
            if close.empty or len(close) < self.period:
                return FactorResult(name=self.name)
            ma = close.rolling(self.period).mean().iloc[-1]
            cur = close.iloc[-1]
            # 均线为 0 无法算偏离率（None 检查对 numpy 标量无效，见模块 05 节）
            if ma is None or cur is None or ma == 0:
                return FactorResult(name=self.name)
            # 相对偏离度（用 abs(ma) 兜底负均线的极端情形）
            deviation = (cur - ma) / abs(ma)
            # ±2% 判多空（魔数，见模块 05 节）
            signal = "bullish" if deviation > 0.02 else ("bearish" if deviation < -0.02 else "neutral")
            return FactorResult(
                name=self.name, value=round(ma, 3),
                rank=round(deviation, 4), signal=signal,
                # 置信度 = 偏离度的 5 倍，上限 1.0
                confidence=min(abs(deviation) * 5, 1.0),
                detail={"current": round(cur, 3), "deviation_pct": round(deviation * 100, 2)},
            )

    class MACD(BaseFactor):
        """MACD 因子（EMA12 − EMA26 = DIF，DIF 的 EMA9 = DEA，柱 = 2×(DIF−DEA)）。

        口径：金叉 或「DIF>DEA 且 柱>0」判 bullish；反向判 bearish。
        """

        name = "MACD"
        description = "MACD指标"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 MACD；样本不足 35 根即返回无效结果（EMA26+EMA9 收敛所需）。"""
            close = self._safe_series(df, "close")
            # 35 根是最低收敛样本（魔数，见模块 05 节）
            if close.empty or len(close) < 35:
                return FactorResult(name=self.name)
            ema12 = close.ewm(span=12, adjust=False).mean()
            ema26 = close.ewm(span=26, adjust=False).mean()
            dif = ema12 - ema26
            dea = dif.ewm(span=9, adjust=False).mean()
            macd_bar = 2 * (dif - dea)
            cur_dif = dif.iloc[-1]
            cur_dea = dea.iloc[-1]
            cur_macd = macd_bar.iloc[-1]
            prev_macd = macd_bar.iloc[-2] if len(macd_bar) > 1 else 0
            # 金叉：今日 DIF 上穿 DEA（昨日 DIF ≤ DEA）；长度不足 2 根时不判金叉
            golden_cross = cur_dif > cur_dea and dif.iloc[-2] <= dea.iloc[-2] if len(dif) > 1 else False
            signal = "bullish" if golden_cross or (cur_dif > cur_dea and cur_macd > 0) else (
                "bearish" if cur_dif < cur_dea and cur_macd < 0 else "neutral")
            return FactorResult(
                name=self.name, value=round(cur_macd, 4),
                signal=signal,
                # 金叉给高置信度 0.8，普通多头/空头给 0.4
                confidence=0.8 if golden_cross else 0.4,
                detail={"DIF": round(cur_dif, 4), "DEA": round(cur_dea, 4),
                        "MACD_bar": round(cur_macd, 4), "golden_cross": golden_cross},
            )

    class RSI(BaseFactor):
        """RSI 相对强弱指标（Wilder 平滑的简化版：简单均值）。

        口径：<30 超卖判 bullish（反转做多），>70 超买判 bearish。
        """

        name = "RSI"
        description = "相对强弱指标"

        def __init__(self, period: int = 14):
            """记录 RSI 周期（默认 14 日）。"""
            self.period = period

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 RSI；样本不足 period+1 根或结果为 NaN 时返回无效。"""
            close = self._safe_series(df, "close")
            # diff 会少一行，故需要 period+1 根样本
            if close.empty or len(close) < self.period + 1:
                return FactorResult(name=self.name)
            delta = close.diff().dropna()
            gain = delta.where(delta > 0, 0).rolling(self.period).mean()
            # loss 取负后置 0，再求均值；replace(0, NaN) 避免除零（但会致强趋势股 NaN）
            loss = (-delta.where(delta < 0, 0)).rolling(self.period).mean()
            rs = gain / loss.replace(0, np.nan)
            rsi = 100 - (100 / (1 + rs))
            cur_rsi = rsi.iloc[-1]
            # 连续上涨（loss=0）导致 rs=NaN → 返回无效（见模块 05 节）
            if np.isnan(cur_rsi):
                return FactorResult(name=self.name)
            signal = "bullish" if cur_rsi < 30 else ("bearish" if cur_rsi > 70 else "neutral")
            return FactorResult(
                name=self.name, value=round(cur_rsi, 2),
                # rank 用 RSI/100 表达「在 0~1 区间的位置」，与 BOLL 的 %B 同量纲
                rank=round(cur_rsi / 100, 4), signal=signal,
                confidence=0.7 if cur_rsi < 30 or cur_rsi > 70 else 0.3,
                detail={"RSI": round(cur_rsi, 2)},
            )

    class KDJ(BaseFactor):
        """KDJ 随机指标（9 日 RSV，K/D 各按 2/3 权重平滑，J = 3K − 2D）。

        口径：K>D 且 J<100 判 bullish；K<D 且 J>0 判 bearish。
        """

        name = "KDJ"
        description = "KDJ随机指标"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """逐行递推 K/D（性能热点，见模块 05 节）；缺列或样本不足 9 根即无效。"""
            # KDJ 需要 high / low / close 三列，缺任一即无效
            for col in ("high", "low", "close"):
                if col not in df.columns or df.empty:
                    return FactorResult(name=self.name)
            low_list = pd.to_numeric(df["low"], errors="coerce")
            high_list = pd.to_numeric(df["high"], errors="coerce")
            close_list = pd.to_numeric(df["close"], errors="coerce")
            if len(df) < 9:
                return FactorResult(name=self.name)
            # K/D 初值 50（会让前若干根失真，见模块 05 节）
            k, d = 50.0, 50.0
            for i in range(len(df)):
                # 9 日窗口（含当日）
                start = max(0, i - 8)
                low_n = low_list.iloc[start:i + 1].min()
                high_n = high_list.iloc[start:i + 1].max()
                # 高低点相同（一字板 / 无波动）时 RSV 取中值 50
                if high_n == low_n:
                    rsv = 50.0
                else:
                    rsv = (close_list.iloc[i] - low_n) / (high_n - low_n) * 100
                k = 2 / 3 * k + 1 / 3 * rsv
                d = 2 / 3 * d + 1 / 3 * k
            j = 3 * k - 2 * d
            signal = "bullish" if k > d and j < 100 else ("bearish" if k < d and j > 0 else "neutral")
            return FactorResult(
                name=self.name, value=round(j, 2),
                signal=signal,
                # 极值区（J<20 或 J>80）给 0.6，普通区给 0.3
                confidence=0.6 if (k > d and j < 20) or (k < d and j > 80) else 0.3,
                detail={"K": round(k, 2), "D": round(d, 2), "J": round(j, 2)},
            )

    class BollingerBands(BaseFactor):
        """布林带因子（N 日均线 ± num_std 倍标准差）。

        口径：%B < 0.2 判 bullish（触下轨，均值回归做多）；
              %B > 0.8 判 bearish（触上轨，回落风险）。
        """

        name = "BOLL"
        description = "布林带"

        def __init__(self, period: int = 20, num_std: float = 2.0):
            """记录周期与带宽倍数（默认 20 日 / 2 倍标准差）。"""
            self.period = period
            self.num_std = num_std

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算 %B 与带宽；样本不足或轨线为 NaN 即无效。"""
            close = self._safe_series(df, "close")
            if close.empty or len(close) < self.period:
                return FactorResult(name=self.name)
            ma = close.rolling(self.period).mean()
            std = close.rolling(self.period).std()
            upper = ma + self.num_std * std
            lower = ma - self.num_std * std
            cur_close = close.iloc[-1]
            cur_upper = upper.iloc[-1]
            cur_lower = lower.iloc[-1]
            cur_ma = ma.iloc[-1]
            # 轨线 NaN（窗口内数据不足或全 NaN）：无效
            if np.isnan(cur_upper) or np.isnan(cur_lower):
                return FactorResult(name=self.name)
            # 带宽 = (上轨 − 下轨) / 中轨；中轨为 0 时静默置 0（除零兜底）
            bandwidth = (cur_upper - cur_lower) / cur_ma if cur_ma else 0
            # %B = (收盘 − 下轨) / (上轨 − 下轨)；上下轨重合（无波动）时取 0.5
            pct_b = (cur_close - cur_lower) / (cur_upper - cur_lower) if cur_upper != cur_lower else 0.5
            signal = "bullish" if pct_b < 0.2 else ("bearish" if pct_b > 0.8 else "neutral")
            return FactorResult(
                name=self.name, value=round(pct_b, 4),
                signal=signal,
                # 极值区 0.5，普通区 0.2
                confidence=0.5 if pct_b < 0.2 or pct_b > 0.8 else 0.2,
                detail={"upper": round(cur_upper, 3), "middle": round(cur_ma, 3),
                        "lower": round(cur_lower, 3), "%B": round(pct_b, 4),
                        "bandwidth": round(bandwidth, 4)},
            )

    class VolumeRatio(BaseFactor):
        """量比因子（当日成交量 / 前 5 日均量）。

        口径：量比 > 2.0 判 bullish（放量）；< 0.5 判 bearish（缩量）。
        """

        name = "VOL_RATIO"
        description = "量比"

        def compute(self, df: pd.DataFrame, **kwargs) -> FactorResult:
            """计算量比；样本不足 6 根或均量为 0 / NaN 即无效。"""
            vol = self._safe_series(df, "volume")
            # 需要 1 根当日 + 5 根基准，共 6 根
            if vol.empty or len(vol) < 6:
                return FactorResult(name=self.name)
            cur_vol = vol.iloc[-1]
            # 基准窗口硬编码为前 5 日（与 SSM VOL_BASE_DAYS 不一致，见模块 05 节）
            avg_vol = vol.iloc[-6:-1].mean()
            if avg_vol == 0 or np.isnan(avg_vol):
                return FactorResult(name=self.name)
            ratio = cur_vol / avg_vol
            signal = "bullish" if ratio > 2.0 else ("bearish" if ratio < 0.5 else "neutral")
            return FactorResult(
                name=self.name, value=round(ratio, 2),
                signal=signal,
                # 量比 > 1.5 时置信度 = min(ratio/3, 1.0)，否则 0.2
                confidence=min(ratio / 3, 1.0) if ratio > 1.5 else 0.2,
                detail={"current_vol": round(cur_vol, 0), "avg_vol": round(avg_vol, 0),
                        "ratio": round(ratio, 2)},
            )