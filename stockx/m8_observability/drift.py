"""stockx/m8_observability/drift.py — 权重偏差监测（M8 可观测性 · 组合漂移）

【01 模块定位】
  层归属：M8 可观测性层 · 权重漂移（比较「目标权重」与「实际权重」偏离多少）。
  上游依赖：目标权重 dict、实际权重 dict（{symbol: weight}，小数形式）。
  下游引用：调仓流程在提交前调用，判断是否必须触发再平衡。
  一句话原则：**偏离目标权重超过 20bp 就必须报警 —— 组合漂移不是调仓失误的借口。**

  需求原文：
    「权重偏差：实际 vs 目标组合权重偏差。」
    「警报阈值：20bp。」

【02 作用与目的】
  用「半周转率」度量漂移：`drift = 0.5 × Σ|w_target − w_actual|`。
  该指标天然落在 [0, 1]：完全一致 = 0，完全换掉 = 1。
  超过阈值（默认 0.002 = 20bp）即视为需要干预。

【03 输入 / 输出】
  compute_weight_drift(target, actual) → float ∈ [0, 1]
  is_drift_alert(drift, threshold=0.002) → bool

【04 关键口径】
  - 标的集合取两侧**并集**：只出现在一侧的标的按 0 处理（新买入 / 已清仓）。
  - 漂移是**对称**的（不区分超配 / 低配方向），只看绝对偏离。
  - 20bp 阈值对应 `0.002`（小数形式，非百分数）。
  - 不做权重归一化：若入参权重之和不为 1（如含现金仓未计入），漂移会被放大。

【05 限制与已知缺陷】
  - **不校验权重和**：`target` / `actual` 之和若为 0.95（缺现金仓），
    漂移会凭空多出 0.05 × 0.5 = 0.025（远超 20bp 阈值）—— 属最常见的误报来源。
  - **不校验非负性**：含负权重（融券 / 空头）时绝对值求和仍正确，
    但 `0.5 × Σ|Δ|` 的「周转率」语义在多头空头混合时不再成立。
  - **不处理数值精度**：入参若为浮点累加结果（如 0.10000000000000001），
    会产生极小但非零的漂移；无 epsilon 容差。
  - 阈值 `0.002` 是**函数默认参数里的魔数**，未收敛到常量区（PRM 20-40）；
    且「20bp」这一业务口径只存在于 docstring，代码里没有具名常量。
  - 无「按标的明细」输出：只有汇总标量，无法定位是哪只票漂了
    （排障必须自己再算一遍差值）。
  - 无「按行业 / 板块聚合漂移」视图。
  - 无多期漂移累积（如自上次调仓以来的累计偏离）。
  - 漂移与「换手率」是两个不同概念（换手率通常为 `Σ|Δw| / 2` 的双边口径），
    本模块只有单边语义，若下游把它当换手率使用会低估一半。

【06 维护指引】
  - 若需定位漂移来源 → 增加 `weight_drift_detail()` 返回按标的的差值排序。
  - 阈值常量 → 建议提到模块顶部 `DRIFT_ALERT_THRESHOLD = 0.002` 并在 docstring 引用。
  - 入参校验 → 建议在 compute_weight_drift 内断言 `abs(sum(w) - 1) < 1e-6`（可选开关）。
"""
from __future__ import annotations


def compute_weight_drift(
    target: dict[str, float],
    actual: dict[str, float],
) -> float:
    """Compute weight drift as half the sum of absolute differences.

    drift = 0.5 * Σ |w_target - w_actual|

    This is the standard portfolio turnover / drift metric
    bounded in [0, 1].

    Args:
        target: Target weights {symbol: weight}.
        actual: Actual weights {symbol: weight}.

    Returns:
        Drift in [0, 1].
    """
    # 取两侧并集：只在一侧出现的标的按 0 权重处理（新买入 / 已清仓）
    all_symbols = set(target.keys()) | set(actual.keys())
    total_diff = 0.0
    for s in all_symbols:
        w_t = target.get(s, 0.0)
        w_a = actual.get(s, 0.0)
        # 累加绝对偏离（不区分超配 / 低配方向）
        total_diff += abs(w_t - w_a)

    # 乘 0.5：把「双边绝对偏离之和」折算成半周转率，使结果落在 [0, 1]
    return 0.5 * total_diff


def is_drift_alert(drift: float, threshold: float = 0.002) -> bool:
    """漂移是否超过告警阈值（默认 0.002 = 20bp，魔数见模块 05 节）。

    Args:
        drift: Drift value in [0, 1].
        threshold: Alert threshold (default 20bp = 0.002).

    Returns:
        True if drift exceeds threshold.
    """
    return drift > threshold