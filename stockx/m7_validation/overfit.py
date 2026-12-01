"""stockx/m7_validation/overfit.py — 过拟合检测（M7 验证层 · 核心产出）

【01 模块定位】
  层归属：M7 验证层 · 过拟合检测（把「回测好看」折算成「未来可信」）。
  上游依赖：多组试验的收益序列（trial_returns）、样本内外 ICIR、参数扫描绩效曲线。
  下游引用：报告层的过拟合警示章节；任何参数调优结论必须带本模块的判定。
  一句话原则：**验证层的核心产出是过拟合概率，不是净值曲线。**

【02 作用与目的】
  四类过拟合检测：
    PBO  —— Probability of Backtest Overfitting（Bailey et al., 2014）
            多次试验中「样本内最优」在样本外排名靠后的比例。
    DSR  —— Deflated Sharpe Ratio（Lopez de Prado）：对多重检验与
            非正态分布（偏度 / 峰度）做惩罚后的夏普。
    ICIR Gap —— 样本内 vs 样本外 ICIR 的衰减幅度（需求口径：> 30% 报警）。
    Plateau Score —— 参数稳定性（平台优于尖峰），值越高越稳健。

  需求文档阈值：
    - ICIR gap > 30% → 过拟合警告
    - PBO > 0.50    → 很可能过拟合

【03 输入 / 输出】
  compute_pbo(trial_returns, test_ratio=0.30, metric="sharpe") → float ∈ [0,1]
  deflated_sharpe_ratio(returns, n_trials=100, skewness=0.0, kurtosis=3.0, ...) → float
  icir_gap(icir_in_sample, icir_out_sample) → float（相对衰减比例）
  is_overfit(gap, threshold=0.30) → bool
  plateau_score(performance_curve, window=None) → float ∈ [0,1]
  _compute_metric(rets, metric) → float（内部辅助：sharpe / calmar）

【04 关键口径】
  - PBO 的时间切分：前 `1 - test_ratio` 为样本内，其后为样本外，**单次切分**（非滚动）。
    样本内 ≥ 20 点、样本外 ≥ 10 点的试验才参与统计；有效试验 < 3 个直接返回 0.0。
  - DSR 中 `sr` 用 ddof=1 标准差并年化（×√252）；`sr_hat = sr × √(n/252)` 折算到
    观测尺度。`n_trials` 缺省 100（假设「尝试过 100 次」的保守惩罚）。
  - `kurtosis` 参数入参口径是**原始峰度**（正态 = 3），函数内 `excess_kurt = kurtosis - 3`。
  - `skewness` / `kurtosis` 默认 0.0 / 3.0，即**默认假设正态**；
    实际调用方若不显式传入，DSR 退化为「仅多重检验惩罚」。
  - ICIR gap 分母取 `max(|ICIR_in|, 0.01)`，避免样本内 ICIR 接近 0 时除零爆炸。
  - Plateau：`cv = std(ddof=1) / |mean|`，`score = 1/(1+cv)`；
    尖峰惩罚：若峰值不在两端，`peak_ratio = (peak - max(左均值, 右均值)) / mean`，
    `score *= max(0.2, 1 - peak_ratio)`；最终 clip 到 [0,1]。
  - `_compute_metric` 的 calmar 用**算术年化**（`mean × 252`），与 metrics.py 的
    几何年化口径**不一致**（见 05 节）。

【05 限制与已知缺陷】
  - **PBO 实现偏离论文且存在死代码**：`is_ranks`、`median_oos_rank`、`best_is_idx`
    三个变量计算后**完全未被使用**；真正的判定循环用的是另一套（`is_ranks[i] >= n/2`
    且 `oos_rank <= n/2`），这不是 Bailey 原文的「最优 IS 模型在 OOS 的中位排名」定义，
    而是「IS 上半区 且 OOS 下半区」的**联合计数**，语义与文档描述不符，数值偏大。
  - `oos_rank = np.sum(oos_sharpe[i] <= np.array(oos_sharpe))` 每次循环重算全数组，
    O(n²) 复杂度；且 `<=` 含自身，排名口径与 `argsort` 不完全一致。
  - **PBO 只做单次静态切分**，不做滚动 / 组合切分（CSCV），样本少时结果方差极大。
  - **DSR 的注释自相矛盾**：函数体内保留了 5 行推导草稿（`# ... no, that's not right`
    / `# Actually:` / `# Simplest:`），最终只用了 `expected_max_sr` 那一版；
    `psr` 算出来后**未被使用**（Edgeworth 修正整体失效），DSR 实际退化为
    「SR − √(2 ln n) / √(n/252)」这一粗糙近似，与论文公式不符。
  - `n_trials = 0` 时 `np.log(max(n_trials, 1))` 得 0，DSR 退化为原始 SR（无惩罚）。
  - `returns.std(ddof=1)` 为 0 时 `sr` 产生 inf/nan，**未做防护**（`n < 10` 是唯一守卫）。
  - `icir_gap` 分母下限 0.01 是魔数：样本内 ICIR 为 0.005 时 gap 被压缩到 0.5 倍以下，
    可能掩盖真实的巨大衰减（应改为绝对差 + 相对差双口径）。
  - `is_overfit` 的 0.30 是**函数默认参数里的魔数**，未收敛到常量区（违反 PRM 20-40）。
  - `plateau_score` 的 `window` 参数**完全未使用**（签名承诺了局部变异性，实现没有）。
  - `plateau_score` 在 `mean <= 0` 时直接返回 0.0：绩效为负的曲线一律判「不稳健」，
    但负均值本身可能非常稳定 —— 语义上混淆了「稳健」与「好」。
  - `_compute_metric` 的 calmar 与 metrics.calmar_ratio 口径不同（算术 vs 几何年化），
    同一策略在两处会得到不同 calmar，横向比较失真。
  - `_compute_metric` 中 `rets.std() < 1e-12` 与 `abs(max_dd) < 1e-6` 均为魔数。

【06 维护指引】
  - 修复 PBO → 严格按 Bailey CSCV 定义重写（需同步单元测试与 docs/CHANGELOG.md）。
  - 修复 DSR → 删除草稿注释，按 Lopez de Prado 原文实现 PSR（用上 Edgeworth 修正）。
  - 阈值（0.30 / 0.50 / 1e-12 / 1e-6 / 0.01）建议统一收敛到模块顶部常量区。
  - 若要让 `window` 生效 → 改为「局部 cv 均值」而非全局 cv，属口径变更。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import norm


# ============================================================================
# PBO
# ============================================================================

def compute_pbo(
    trial_returns: list[pd.Series],
    test_ratio: float = 0.30,
    metric: str = "sharpe",
) -> float:
    """Compute Probability of Backtest Overfitting.

    PBO = fraction of trials where the best in-sample model ranks
    worse than median in the out-of-sample period.

    Args:
        trial_returns: List of return series for each trial/model.
        test_ratio: Fraction of data reserved for out-of-sample.
        metric: "sharpe" or "calmar".

    Returns:
        PBO value in [0, 1]. Higher = more likely overfit.
    """
    is_sharpe = []
    oos_sharpe = []

    for rets in trial_returns:
        n = len(rets)
        # 单次静态切分：前段样本内，后段样本外（非 CSCV 组合切分，见模块 05 节）
        split = int(n * (1 - test_ratio))
        # 样本量门槛：IS ≥ 20 点、OOS ≥ 10 点，否则该试验不参与统计
        if split < 20 or n - split < 10:
            continue

        train = rets.iloc[:split]
        test = rets.iloc[split:]

        train_metric = _compute_metric(train, metric)
        test_metric = _compute_metric(test, metric)

        is_sharpe.append(train_metric)
        oos_sharpe.append(test_metric)

    # 有效试验不足 3 个：统计无意义，直接返回 0（不报警，见模块 05 节）
    if len(is_sharpe) < 3:
        return 0.0

    # 以下三行变量计算后未被使用（死代码，见模块 05 节）
    # Rank models by in-sample performance
    is_ranks = np.argsort(np.argsort(is_sharpe))  # ascending rank
    median_oos_rank = np.median(np.argsort(oos_sharpe))

    # PBO: fraction where best IS model has worse-than-median OOS rank
    best_is_idx = np.argmax(is_sharpe)
    overfit_count = 0
    for i in range(len(is_sharpe)):
        # OOS 排名：用「有多少个 OOS 值 ≤ 当前值」计数（含自身，见模块 05 节）
        oos_rank = np.sum(oos_sharpe[i] <= np.array(oos_sharpe))
        # 判定口径实为「IS 上半区 且 OOS 下半区」，与文档的 Bailey 定义不同
        if is_ranks[i] >= len(is_sharpe) / 2 and oos_rank <= len(oos_sharpe) / 2:
            overfit_count += 1

    return overfit_count / len(is_sharpe)


# ============================================================================
# DSR (Deflated Sharpe Ratio)
# ============================================================================

def deflated_sharpe_ratio(
    returns: pd.Series,
    n_trials: int = 100,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: int = 252,
) -> float:
    """Compute Deflated Sharpe Ratio (Lopez de Prado).

    DSR adjusts the standard Sharpe Ratio for:
      - Non-normal returns (skewness, excess kurtosis)
      - Multiple testing (n_trials)

    PSR = Prob(Sharpe > 0) using Edgeworth expansion.
    DSR = PSR adjusted for n_trials.

    Args:
        returns: Strategy return series.
        n_trials: Number of independent trials attempted.
        skewness: Return skewness.
        kurtosis: Return kurtosis (excess = kurtosis - 3).

    Returns:
        Deflated Sharpe Ratio.
    """
    n = len(returns)
    # 样本下限守卫（唯一的数值守卫，见模块 05 节）
    if n < 10:
        return 0.0

    # 年化夏普（ddof=1）；std=0 时会产生 inf/nan，未做防护
    sr = float(returns.mean() / returns.std(ddof=1) * np.sqrt(periods_per_year))

    # PSR using Edgeworth expansion
    # PSR = Prob(SR > 0) under non-normal distribution
    # 把年化夏普折算回观测尺度（单期）
    sr_hat = sr * np.sqrt(n / periods_per_year)

    gamma = skewness
    excess_kurt = kurtosis - 3

    # Edgeworth corrections
    z = sr_hat
    # Edgeworth expansion: adjust for skewness and kurtosis
    # PSR = Phi(z - gamma*z^2/6 - excess_kurt*z^3/24 + gamma^2*z^3/18)
    adjustment = (
        - gamma * z**2 / 6
        - excess_kurt * z**3 / 24
        + gamma**2 * z**3 / 18
    )

    # psr 计算后未被使用（Edgeworth 修正实际失效，见模块 05 节）
    psr = norm.cdf(z + adjustment)

    # DSR = PSR with multiple testing adjustment
    # 以下为历史推导草稿，保留但不参与计算（见模块 05 节）
    # DSR = 1 - (1 - PSR)^(1/n_trials) ... no, that's not right
    # Standard approach: DSR = max(0, SR) * (1 - (1 - PSR)^(1/n_trials))
    # Actually: DSR = PSR - (1 - PSR) * log(n_trials) / (2 * sqrt(n))
    # Simplest: DSR = SR * (1 - (1-psr)^(1/n_trials))
    # Let me use the standard formulation:
    # Expected max SR = E[max(SR)] ≈ sqrt(2 * log(n_trials))
    # DSR = max(0, sr - expected_max_sr / sqrt(n/252))
    # 实际采用的粗糙近似：以「多重检验期望最大夏普」直接扣减
    expected_max_sr = np.sqrt(2 * np.log(max(n_trials, 1)))
    dsr = max(0.0, sr - expected_max_sr / np.sqrt(n / periods_per_year))

    return float(dsr)


# ============================================================================
# ICIR Gap
# ============================================================================

def icir_gap(icir_in_sample: float, icir_out_sample: float) -> float:
    """Compute ICIR gap between in-sample and out-of-sample.

    gap = |ICIR_in - ICIR_out| / max(|ICIR_in|, 0.01)

    Requirements doc: gap > 30% → overfit signal.
    """
    # 分母下限 0.01 防止样本内 ICIR 接近 0 时除零爆炸（会压缩真实衰减，见模块 05 节）
    denom = max(abs(icir_in_sample), 0.01)
    return abs(icir_in_sample - icir_out_sample) / denom


def is_overfit(gap: float, threshold: float = 0.30) -> bool:
    """ICIR gap 是否超过过拟合阈值（阈值是默认参数里的魔数，见模块 05 节）。"""
    return gap > threshold


# ============================================================================
# Parameter Plateau Score
# ============================================================================

def plateau_score(
    performance_curve: list[float],
    window: int | None = None,
) -> float:
    """Score how "plateau-like" a parameter performance curve is.

    A plateau (stable across parameters) scores high → robust.
    A single sharp peak scores low → likely overfit.

    score = 1 / (1 + coefficient_of_variation)

    Args:
        performance_curve: Performance metric for each parameter value.
        window: Rolling window for local variability. Default: len//3.

    Returns:
        Plateau score in [0, 1]. Higher = more plateau-like (better).
    """
    arr = np.array(performance_curve, dtype=float)
    # 剔除 inf/nan，只保留有限绩效点
    arr = arr[np.isfinite(arr)]

    # 有效参数点 < 3：无法判断平台形态，返回中性值 0.5
    if len(arr) < 3:
        return 0.5

    # Coefficient of variation: std/mean
    mean = np.mean(arr)
    std = np.std(arr, ddof=1)

    # 均值为负直接判不稳健（混淆「稳健」与「好」，见模块 05 节）
    if mean <= 0:
        return 0.0

    cv = std / abs(mean)
    # cv → score: low cv (stable) → high score
    score = 1.0 / (1.0 + cv)

    # Bonus penalty for single-peak patterns
    # 尖峰惩罚：峰值不在两端时，按「峰高相对左右两侧均值」打折
    peak_idx = int(np.argmax(arr))
    if 0 < peak_idx < len(arr) - 1:
        left = np.mean(arr[:peak_idx])
        right = np.mean(arr[peak_idx + 1:])
        peak_height = arr[peak_idx] - max(left, right)
        plateau = max(mean, 0.001)
        peak_ratio = peak_height / plateau
        # 惩罚下限 0.2：避免单峰把分数直接压到 0
        score *= max(0.2, 1.0 - peak_ratio)

    return float(np.clip(score, 0.0, 1.0))


# ============================================================================
# Helpers
# ============================================================================

def _compute_metric(rets: pd.Series, metric: str) -> float:
    """内部辅助：把收益序列折算成单一绩效值（供 PBO 排序用）。

    metric 支持 "sharpe" / "calmar"，其它值一律返回 0.0（静默兜底）。
    注意 calmar 用算术年化（mean × 252），与 metrics.py 几何年化口径不一致。
    """
    # 样本过短或收益恒定（std 接近 0）时无意义，返回 0
    if len(rets) < 2 or rets.std() < 1e-12:
        return 0.0

    if metric == "sharpe":
        return float(rets.mean() / rets.std() * np.sqrt(252))
    elif metric == "calmar":
        # 算术年化（非几何，口径与 metrics.calmar_ratio 不同，见模块 05 节）
        annual_return = float(rets.mean() * 252)
        cum = (1 + rets).cumprod()
        running_max = cum.expanding().max()
        drawdown = (cum - running_max) / running_max
        max_dd = float(drawdown.min())
        # 无回撤时 calmar 无定义，返回 0（而非 inf，避免污染排序）
        if abs(max_dd) < 1e-6:
            return 0.0
        return annual_return / abs(max_dd)
    return 0.0