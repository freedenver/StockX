"""stockx/m3_factors/base.py — 因子基类与 IC/ICIR 滚动计算工具（M3 因子层 · 公共基础）

【01 模块定位】
  层归属：M3 因子层 · 公共基础（不注册任何因子，只提供工具与基类）。
  上游依赖：numpy / pandas（纯计算，无数据库访问）。
  下游引用：value_factors / quality_factors / momentum_factors（继承 BaseFactor）、
        M7 验证层（用 IC 序列评估因子有效性）、M8（因子健康度监控）。
  一句话原则：因子层只生产因子并如实报告 IC/ICIR —— 不筛选、不裁决、不参与选股。

【02 作用与目的】
  提供三块能力：
    1. IC 工具：spearman_ic（单截面）/ rolling_ic_seq（滚动序列）/ compute_icir（汇总）。
    2. 归一化：normalize_factor（rank / zscore / minmax 三选一）。
    3. 基类：BaseFactor —— 子类只需实现 compute_one_day() 与 factor_def()。

  指标定义：
    IC   = corr(factor_values, forward_returns)，同截面上取 Spearman rank 相关
    ICIR = mean(IC) / std(IC)，衡量因子稳定性
  Spearman 而非 Pearson 的原因：rank 相关对极端值鲁棒，A 股财报/估值字段常有
  异常值（负 PE、极端市值），Pearson 会被单点噪声主导。

【03 输入 / 输出】
  spearman_ic(factor: Series, fwd_ret: Series) → float（有效对 < 10 时返回 NaN）
  rolling_ic_seq(factor_panel, fwd_ret_panel, window=60) → Series（按日期索引）
  compute_icir(ic_series, window=252) → dict{mean_ic, std_ic, icir, positive_ratio, last_ic}
  normalize_factor(values, method) → Series（与入参同索引）
  BaseFactor.compute(symbols, as_of, universe=None) → Series（按 symbol 索引，缺失为 NaN）

【04 关键口径】
  - **符号约定**：因子值越大 → 预期收益越高。故 PE 类因子必须取倒数或取负，
    使得「低 PE」对应「高因子值」；方向错误会让 IC 变号而不报错。
  - 有效样本门槛：单截面 < 10 对返回 NaN；IC 序列 < 30 个点则整组统计返回 NaN。
  - 滚动窗口默认 60（约一季度）；ICIR 的滚动窗口默认 252（约一年），min_periods=30。
  - 归一化三种方法映射区间：rank → [-1,1]（分位中位为 0）；zscore → 裁剪 ±3 后除以 3；
    minmax → [0,1]。三种方法的量纲不同，**禁止**混用后再比较。
  - universe 过滤在 compute() 内做（先算再截断），不改变原始计算。

【05 限制与已知缺陷】
  - `rolling_ic_seq` 名义上是「滚动窗口 IC」，实现实际是「用最近 window 个交易日
    的**面板**做一次截面相关」——即把整段窗口的样本堆叠成一个大截面，
    而不是逐日算 IC 再滚动。二者统计含义不同（后者会高估样本量、低估 IC 波动）。
  - `rolling_ic_seq` 的循环为 O(n·window) 的 DataFrame 切片，大面板上很慢。
  - `compute_icir` 的 icir 表达式嵌套三元判断，可读性差；且当 `ic.std()==0` 时
    回退到 0.0（而非 NaN），会把「零波动」误报为「中性」。
  - `normalize_factor` 在有效样本 < 2 时返回全 1.0（**不是** 0），语义上是
    「全部同分」而非「中性」；若下游按「1 = 最优」解释会出错。
  - `normalize_factor` 的 minmax 分支在 max==min 时会除零（未做保护）。
  - `BaseFactor.rolling_ic` 是空实现（stub），调用方误用会得到空 Series 而不报错。
  - `BaseFactor.compute` 在 storage=None 时返回全 NaN 而非报错 —— 依赖缺失被静默吞掉。
  - forward_returns 的前视边界由调用方保证；本模块不校验「未来收益是否真的在未来」。

【06 维护指引】
  - 新增归一化方法 → 在 normalize_factor 加分支并同步文档，**禁止**在因子子类内实现。
  - 修改 IC 定义 → 会同时改变 M7 的因子评估结论，必须同步 docs/CHANGELOG.md。
  - 因子子类禁止覆盖 compute()（会绕过 universe 过滤与 NaN 契约）。
"""
from __future__ import annotations

from datetime import date
from typing import Sequence, Set, Optional

import numpy as np
import pandas as pd


def spearman_ic(
    factor_values: pd.Series,
    forward_returns: pd.Series,
) -> float:
    """计算单截面的 Spearman rank IC。

    先按 index 对齐并丢弃任一为 NaN 的记录（**不做零填充**，避免把缺失当成中性分）；
    有效对不足 10 时返回 NaN，表示「样本不足，无法评估」，而不是「IC=0」。
    """
    df = pd.DataFrame({"factor": factor_values, "fwd_ret": forward_returns}).dropna()
    if len(df) < 10:
        return float("nan")
    return df["factor"].corr(df["fwd_ret"], method="spearman")


def rolling_ic_seq(
    factor_values: pd.DataFrame,  # index=date, columns=symbol
    forward_returns: pd.DataFrame,  # index=date, columns=symbol
    window: int = 60,
) -> pd.Series:
    """计算滚动 IC 序列。

    factor_values: index=date, columns=symbol 的因子面板
    forward_returns: 同结构的前瞻收益面板（日期已对齐）
    window: 滚动窗口（交易日）

    注意（已知缺陷）：实现是把窗口内全部日期×股票堆叠成一个大截面算一次相关，
    并非「逐日算 IC 再滚动平均」。见模块 05 节。
    """
    # 只保留两个面板都存在的日期，避免错位对齐
    common_dates = factor_values.index.intersection(forward_returns.index)
    # 窗口不足时返回空序列（不是 NaN 序列），调用方需判空
    if len(common_dates) < window:
        return pd.Series(dtype=float)

    ic_series = pd.Series(index=common_dates, dtype=float)
    for i, dt in enumerate(common_dates):
        # 前 window-1 个日期没有完整窗口，跳过（保留 NaN 以便后续 dropna）
        if i < window - 1:
            continue
        window_dates = common_dates[i - window + 1 : i + 1]
        # stack 把宽表压成长表，得到 (date, symbol) 多级索引，便于按 symbol 对齐
        fv = factor_values.loc[window_dates].stack()
        fr = forward_returns.loc[window_dates].stack()
        # 对齐 index 后丢弃缺失对
        aligned = pd.concat([fv, fr], axis=1, keys=["factor", "fwd_ret"]).dropna()
        if len(aligned) < 10:
            ic_series[dt] = float("nan")
            continue
        ic_series[dt] = aligned["factor"].corr(aligned["fwd_ret"], method="spearman")

    return ic_series.dropna()


def compute_icir(
    ic_series: pd.Series,
    window: int = 252,
) -> dict[str, float]:
    """从 IC 时间序列汇总统计量。

    返回 {mean_ic, std_ic, icir, positive_ratio, last_ic}。
    有效点 < 30 时整组返回 NaN（样本不足不下结论）。
    """
    ic = ic_series.dropna()
    if len(ic) < 30:
        return {"mean_ic": float("nan"), "std_ic": float("nan"),
                "icir": float("nan"), "positive_ratio": float("nan"),
                "last_ic": float("nan")}

    # 滚动口径的 ICIR：以最近 window 个点的均值/标准差衡量当前稳定性
    rolling_std = ic.rolling(window=window, min_periods=30).std()
    rolling_mean = ic.rolling(window=window, min_periods=30).mean()
    icir = rolling_mean / rolling_std

    return {
        "mean_ic": float(ic.mean()),
        "std_ic": float(ic.std()),
        # 优先取滚动序列末值；滚动不足时回退到全样本 ICIR；std=0 时回退 0.0（已知缺陷）
        "icir": float(icir.iloc[-1]) if not icir.dropna().empty else float(ic.mean() / ic.std()) if ic.std() > 0 else 0.0,
        "positive_ratio": float((ic > 0).sum() / len(ic)),
        "last_ic": float(ic.iloc[-1]) if len(ic) > 0 else float("nan"),
    }


def normalize_factor(values: pd.Series, method: str = "rank") -> pd.Series:
    """把因子值截面标准化到统一量纲。

    method:
        "rank"   → 截面分位，映射到 [-1, 1]（中位为 0）
        "zscore" → z 分数，裁剪 ±3 后再除以 3，映射到 [-1, 1]
        "minmax" → 最小最大缩放，映射到 [0, 1]
    """
    valid = values.dropna()
    # 有效样本 < 2 时无法排序/标准化：返回全 1.0（语义为「同分」，见模块 05 节）
    if len(valid) < 2:
        return pd.Series(1.0, index=values.index).where(values.notna(), np.nan)

    if method == "rank":
        ranked = valid.rank(pct=True)
        # 分位 [0,1] → [-1,1]，使 0 成为截面中位
        result = (ranked - 0.5) * 2
    elif method == "zscore":
        z = (valid - valid.mean()) / valid.std()
        result = z.clip(-3, 3) / 3  # 裁剪极值后统一量纲到 [-1, 1]
    elif method == "minmax":
        # 注意：max==min 时此处除零（已知缺陷）
        result = (valid - valid.min()) / (valid.max() - valid.min())
    else:
        raise ValueError(f"Unknown normalization method: {method}")

    # reindex 保证输出与入参同索引、同长度（NaN 位置保留 NaN）
    return pd.Series(result, index=values.index).reindex(values.index)


# ============================================================================
# 因子基类
# ============================================================================

class BaseFactor:
    """所有因子的基类。

    子类只需实现 compute_one_day() 与 factor_def()；
    IC/ICIR 计算、归一化、universe 过滤均由基类提供，子类不得覆盖 compute()。
    """

    name: str = "base_factor"
    category: str = "unknown"
    description: str = ""

    def __init__(self, storage=None):
        self._storage = storage

    def compute(
        self,
        symbols: Sequence[str],
        as_of: date,
        *,
        universe: Set[str] | None = None,
    ) -> pd.Series:
        """计算指定日期、指定代码集合的因子值。

        返回按 symbol 索引的 Series，无数据的位置为 NaN（不填充 0）。
        universe 非空时先算后截断，保证因子原始定义不受池影响。
        """
        # storage 缺失时返回全 NaN（已知缺陷：依赖缺失被静默吞掉，不抛错）
        if self._storage is None:
            return pd.Series(float("nan"), index=list(symbols))

        raw = self.compute_one_day(symbols, as_of)
        if universe is not None:
            # 只保留池内代码，不改变取值
            raw = raw[raw.index.isin(universe)]
        return raw

    def compute_one_day(
        self,
        symbols: Sequence[str],
        as_of: date,
    ) -> pd.Series:
        """子类实现：计算单日原始因子值，返回按 symbol 索引的 Series。"""
        raise NotImplementedError

    def rolling_ic(
        self,
        symbols: Sequence[str],
        forward_returns: pd.DataFrame,
        window: int = 60,
    ) -> pd.Series:
        """滚动 IC（空实现 stub）。

        生产使用请直接调用 rolling_ic_seq() 并传入已算好的因子面板；
        本方法保留仅为接口占位，误用会得到空 Series 而不报错。
        """
        return pd.Series(dtype=float)

    @classmethod
    def factor_def(cls) -> dict:
        """返回因子元数据（供注册表与文档展示）。"""
        return {
            "name": cls.name,
            "category": cls.category,
            "description": cls.description,
        }