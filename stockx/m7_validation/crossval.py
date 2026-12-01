"""stockx/m7_validation/crossval.py — 滚动窗口交叉验证（M7 验证层 · 样本外检验）

【01 模块定位】
  层归属：M7 验证层 · 交叉验证（把历史切成「训练段 / 测试段」，检验模型稳健性）。
  上游依赖：交易日索引、因子面板（index=date, columns=symbol）、远期收益面板、
        M3 base.spearman_ic。
  下游引用：M7 overfit（结合 CV 结论判过拟合）、报告层的稳健性章节。
  一句话原则：交叉验证**不是为了找到「最好的结果」** ——
  是为了确认模型在**任何时段都不会离谱地差**（稳健性优先于最优性）。

【02 作用与目的】
  三个工具：
    RollingWindowCV   —— 固定长度滚动窗口（训练 36 月 / 测试 1 月 / 步长 1 月）
    ExpandingWindowCV —— 扩展窗口（训练集从起点累积到当前，测试下一期）
    factor_ic_decay   —— 因子 IC 随持有期（1d / 5d / 20d）的衰减曲线
    factor_correlation_matrix —— 因子间横截面平均相关矩阵（识别冗余因子）

  好因子特征：IC 随持有期先升后降（最佳持有期在 5–20 天）；
  坏因子特征：IC 单调衰减或剧烈波动。

【03 输入 / 输出】
  RollingWindowCV.split(dates) → List[(train_dates, test_dates)]（DatetimeIndex 切片）
  ExpandingWindowCV.split(dates) → 同上
  factor_ic_decay(factor_values, fwd_1d, fwd_5d, fwd_20d) → dict
      {'1d': {...}, '5d': {...}, '20d': {...}}，每项含 mean_ic / std_ic / icir / positive_ratio
  factor_correlation_matrix(factor_panel) → pd.DataFrame（对称相关矩阵，NaN 表示样本不足）

【04 关键口径】
  - **月份 → 交易日的换算固定为 21 天/月**（`train_months * 21`），是近似值；
    实际月份交易日 19–23 天不等，故「36 个月」实际是 756 个交易日而非精确 36 个自然月。
  - 切分合法性门槛：训练段 ≥ 60 个交易日、测试段 ≥ 5 个交易日，否则该切分被丢弃。
  - Rolling 的切分是**左闭右开**切片：`dates[start:train_end]` 与 `dates[train_end:test_end]`，
    训练与测试**不重叠**（无泄漏）。
  - Expanding 的步进固定为 `test_size`（不参数化），即每次只向前滚动一个测试窗。
  - IC 用 Spearman rank 相关（经 `spearman_ic`），与 M3 base 口径一致。
  - 单日有效标的 < 10 的日期被跳过；有效日 < 20 时整体返回 NaN。
  - 相关性用**逐日截面 Pearson**（`Series.corr` 默认 pearson）再对日期取平均，
    不是对全样本做一次相关。
  - 相关矩阵对称填充（`corr_matrix.loc[fb, fa] = avg_corr`），只算上三角。

【05 限制与已知缺陷】
  - **`from ...m3_factors.base import spearman_ic` 是函数内导入**，且用了三层相对导入
    `...`（越出 m7_validation 包），依赖 `stockx.m7_validation` 的父包结构；
    若单独以脚本方式加载本模块会 ImportError。
  - **21 天/月近似**导致窗口边界与自然月不对齐；做「月度调仓」回测时切分点会漂移。
  - Expanding 的步长不可配（硬编码为 test_size），无法做「隔月测试」等变体。
  - `factor_ic_decay` 只支持硬编码的 1d / 5d / 20d 三档，新增持有期需改函数体。
  - 三个 horizon 各自独立调用 `compute_horizon_ic`，**重复做索引交集与逐日循环**，
    同一因子被扫描 3 遍（性能浪费）。
  - `icir` 用 `ic_arr.std()`（ddof=0 总体标准差），与 M3 `compute_icir` 的 ddof 约定
    可能不一致（口径需核对，见 base.py 05 节）。
  - `positive_ratio` 只统计「IC > 0」，未考虑因子方向（负向因子应看 IC < 0 比例）。
  - 相关矩阵中 `if i > j: continue` 配合双向填充是正确的，但若出现 NaN（样本不足），
    后续 `|ρ| > 0.7` 的阈值判断需调用方自行跳过 NaN。
  - 逐日相关系数取**算术平均**而非 Fisher z 变换后取均值再反变换：
    相关系数不满足算术可加性，平均后的值系统性偏低（接近 0 的偏差更大）。
  - 逐日 Python 循环（`for dt in common`）在长历史上很慢，可向量化。
  - 无「测试段结论汇总」接口：split 只产切分，聚合指标需调用方自行实现。
  - 未做**特征泄漏检查**（如因子计算窗口是否跨入测试段），该职责在 holdout / overfit。

【06 维护指引】
  - 新增持有期 → 把 horizon 列表提为参数或常量区，避免改函数体。
  - 修改窗口长度 → 需同步重跑 M7 全量验证并记录 docs/CHANGELOG.md。
  - 若要精确自然月切分 → 改用 `pd.offsets.MonthEnd` 而非 21 天近似（属口径变更）。
"""
from __future__ import annotations

from typing import Callable, Dict, List, Tuple

import numpy as np
import pandas as pd


class RollingWindowCV:
    """滚动窗口交叉验证。

    训练集 = 过去 N 个月，测试集 = 接下来 M 个月。
    典型用法：N=36 个月训练，M=1 个月测试，每月滚动。
    """

    def __init__(
        self,
        train_months: int = 36,
        test_months: int = 1,
        step_months: int = 1,
    ):
        self.train_months = train_months
        self.test_months = test_months
        self.step_months = step_months

    def split(
        self,
        dates: pd.DatetimeIndex,
    ) -> List[Tuple[pd.DatetimeIndex, pd.DatetimeIndex]]:
        """生成滚动切分 (train_dates, test_dates) 列表。

        入参 dates 必须为**升序**交易日索引；长度不足一个训练窗 + 一个测试窗时返回空列表。
        """
        # 总长度不够「训练 + 测试」一个完整窗：无法切分
        if len(dates) < self.train_months * 21 + self.test_months * 21:
            return []

        splits = []
        # 月份按 21 交易日/月近似折算（见模块 04 节）
        min_train = self.train_months * 21  # Approx trading days
        min_test = self.test_months * 21
        step = self.step_months * 21

        start = 0
        while start + min_train + min_test <= len(dates):
            train_end = start + min_train
            test_end = train_end + min_test

            # 左闭右开切片：训练段与测试段不重叠（无信息泄漏）
            train_dates = dates[start:train_end]
            test_dates = dates[train_end:test_end]

            # 样本下限门槛：训练 ≥ 60 日、测试 ≥ 5 日，否则丢弃该切分
            if len(train_dates) >= 60 and len(test_dates) >= 5:
                splits.append((train_dates, test_dates))

            start += step

        return splits


class ExpandingWindowCV:
    """扩展窗口交叉验证。

    训练集从起点到当前，测试集为下一期。
    适合评估模型在数据量增长时的表现稳定性。
    """

    def __init__(self, min_train_months: int = 24, test_months: int = 1):
        self.min_train_months = min_train_months
        self.test_months = test_months

    def split(
        self,
        dates: pd.DatetimeIndex,
    ) -> List[Tuple[pd.DatetimeIndex, pd.DatetimeIndex]]:
        """生成扩展窗口切分：训练段始终从起点累积，测试段紧随其后。

        步进固定为一个测试窗（不参数化，见模块 05 节）。
        """
        min_train = self.min_train_months * 21
        test_size = self.test_months * 21

        splits = []
        # i 为切分点：训练段 = dates[:i]，测试段 = dates[i:i+test_size]
        for i in range(min_train, len(dates) - test_size, test_size):
            train_dates = dates[:i]
            test_dates = dates[i:i + test_size]
            if len(train_dates) >= 60 and len(test_dates) >= 5:
                splits.append((train_dates, test_dates))

        return splits


def factor_ic_decay(
    factor_values: pd.DataFrame,       # index=date, columns=symbol
    forward_returns_1d: pd.DataFrame,  # T+1 收益
    forward_returns_5d: pd.DataFrame,  # T+5 收益
    forward_returns_20d: pd.DataFrame, # T+20 收益
) -> dict:
    """因子 IC 衰减分析：IC 在不同持有期的变化。

    好的因子：IC 随持有期延长先升后降（最佳持有期在 5-20 天）。
    坏的因子：IC 随持有期单调衰减或波动剧烈。

    Returns dict with IC stats at each horizon.
    """
    # 函数内三层相对导入：避免顶层循环依赖，但依赖父包结构（见模块 05 节）
    from ...m3_factors.base import spearman_ic

    def compute_horizon_ic(fv: pd.DataFrame, fwd: pd.DataFrame, label: str) -> dict:
        """计算单一持有期的 IC 统计（mean_ic / std_ic / icir / positive_ratio）。"""
        # 只保留因子与远期收益都有数据的日期
        common = fv.index.intersection(fwd.index)
        if len(common) < 20:
            return {"horizon": label, "mean_ic": float("nan"), "positive_ratio": float("nan")}

        ic_list = []
        for dt in common:
            # 逐日截面：因子值与该日远期收益都要非空
            fv_day = fv.loc[dt].dropna()
            fwd_day = fwd.loc[dt].dropna()
            common_sym = fv_day.index.intersection(fwd_day.index)
            # 单日有效标的 < 10：截面太窄，IC 不可信，跳过
            if len(common_sym) < 10:
                continue
            ic_val = spearman_ic(fv_day[common_sym], fwd_day[common_sym])
            if not np.isnan(ic_val):
                ic_list.append(ic_val)

        if not ic_list:
            return {"horizon": label, "mean_ic": float("nan"), "positive_ratio": float("nan")}

        ic_arr = np.array(ic_list)
        return {
            "horizon": label,
            "mean_ic": float(ic_arr.mean()),
            "std_ic": float(ic_arr.std()),
            # std=0 时 ICIR 无定义，返回 0（避免除零）
            "icir": float(ic_arr.mean() / ic_arr.std()) if ic_arr.std() > 0 else 0.0,
            "positive_ratio": float((ic_arr > 0).sum() / len(ic_arr)),
        }

    return {
        "1d": compute_horizon_ic(factor_values, forward_returns_1d, "1d"),
        "5d": compute_horizon_ic(factor_values, forward_returns_5d, "5d"),
        "20d": compute_horizon_ic(factor_values, forward_returns_20d, "20d"),
    }


def factor_correlation_matrix(
    factor_panel: dict[str, pd.DataFrame],  # {factor_name: DataFrame(index=date, cols=symbol)}
) -> pd.DataFrame:
    """计算因子之间的横截面平均相关性矩阵。

    高相关因子（|ρ| > 0.7）不应同时获得高权重（冗余）。
    """
    factor_names = list(factor_panel.keys())
    # 预建对称空矩阵；未填充的位置保留 NaN（表示样本不足）
    corr_matrix = pd.DataFrame(index=factor_names, columns=factor_names, dtype=float)

    for i, fa in enumerate(factor_names):
        for j, fb in enumerate(factor_names):
            # 只算上三角（含对角），下三角由对称填充得到
            if i > j:
                continue
            df_a = factor_panel[fa]
            df_b = factor_panel[fb]
            common_dates = df_a.index.intersection(df_b.index)
            cors = []
            for dt in common_dates:
                # 逐日截面相关：两因子当日都要非空
                a = df_a.loc[dt].dropna()
                b = df_b.loc[dt].dropna()
                common_sym = a.index.intersection(b.index)
                # 截面 < 10 只标的：相关性不可信，跳过
                if len(common_sym) < 10:
                    continue
                corr = a[common_sym].corr(b[common_sym])
                if not np.isnan(corr):
                    cors.append(corr)
            # 对逐日相关系数取算术平均（非 Fisher z 变换，见模块 05 节）
            avg_corr = np.mean(cors) if cors else float("nan")
            corr_matrix.loc[fa, fb] = avg_corr
            # 对称填充
            corr_matrix.loc[fb, fa] = avg_corr

    return corr_matrix