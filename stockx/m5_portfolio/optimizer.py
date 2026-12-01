"""stockx/m5_portfolio/optimizer.py — 约束感知的权重分配（M5 组合层 · 优化）

【01 模块定位】
  层归属：M5 组合层 · 权重优化（在约束下求目标权重）。
  上游依赖：M4 模型层的 composite 得分 Series；可选的行业映射与基准行业权重。
  下游引用：M6 风控层（**独立验证**权重确实落在约束内）。
  一句话原则：超额收益的来源是**选股本身**，不是行业/风格偏离 ——
  因此本层的职责是「把偏离压到约束内」，而非「主动制造偏离」。

  职责边界（项目口径）：M5 负责在约束下**求**权重，M6 负责**验证**权重确实在约束内。
  两者必须相互独立，禁止把 M6 的校验逻辑合并进 M5（否则等于自己判自己合格）。

【02 作用与目的】
  两条路径，按是否提供行业中性入参分流：
    路径 A（无 industry_map 或 无 benchmark_weights）→ `_simple_softmax_allocate`
        只做 TopN + softmax + 单票上下限裁剪。
    路径 B（两者都提供）→ `_industry_neutral_allocate`
        TopN 后按行业内得分占比分配，再缩放到行业目标权重，最后做单票裁剪。

【03 输入 / 输出】
  allocate_with_constraints(scores, top_n=30, *, industry_map, benchmark_weights,
      max_industry_deviation=0.03, max_single_weight=0.10, min_single_weight=0.005)
      → pd.DataFrame（index=symbol，列 weight / score，按 weight 降序）
  空输入返回空表（列名固定）。

【04 关键口径】
  - TopN 截断在**全局**层面完成（`nlargest(top_n)`），不是逐行业截断。
  - softmax 温度硬编码为 `temp = 0.5`（模块内魔数，未参数化）。
  - 单票权重先 clip 到 [min_single, max_single]，**再归一化** —— 归一化会使裁剪后的
    上下限被轻微突破（见 05 节）。
  - 行业内得分全部 ≤ 0 时，该行业退化为**等权**（避免负分导致权重反向）。
  - 未分类标的归入伪行业 `"其他"`。
  - 行业目标权重：`benchmark_weights.get(ind, 0.05)` —— 基准里没有的行业默认 5%。
  - 行业中性建议从 ±3% 起步（`max_industry_deviation` 默认 0.03）。

【05 限制与已知缺陷】
  - **`max_industry_deviation` 参数从未被使用**：函数体内没有任何「行业权重偏离基准
    不超过 X%」的约束逻辑。行业目标权重直接取 `benchmark_weights[ind]` 原值，
    等于「完全复制基准行业权重」，而非「限制偏离幅度」。这是本模块最严重的名不副实项。
  - **归一化会突破裁剪边界**：clip 后除以 sum，若原 sum ≠ 1，实际权重会超出
    [min_single, max_single]，M6 校验时会判为违规。正确做法是迭代缩放或投影到单纯形。
  - `min_single_weight` 若大于 `1/top_n`（如 N=30 时 0.005 < 1/30≈0.033 尚可，
    但 N=200 时 0.005 会导致 sum(clip 下限) > 1），clip 下限之和可能超过 1。
  - 温度 `temp = 0.5` 是魔数（违反 PRM 20-40 常量集中原则）。
  - 两条路径的权重生成哲学不同（A 按得分 softmax，B 按行业内得分占比），
    结果量纲与集中度不可直接对比。
  - `_simple_softmax_allocate` 未处理 `scores_arr` 为全 NaN（`nlargest` 已过滤 NaN，
    但若入参含 inf 会破坏 exp 计算）。
  - 无换手约束、无流动性约束、无最小持仓数约束（这些依赖 M6 / rebalance 层）。
  - 未做「权重和为 1 且不为负」的终检断言（SSM 10-30 精神应在此体现，当前缺失）。

【06 维护指引】
  - 实现行业偏离约束 → 需引入带约束的优化（投影/迭代缩放），不能只靠 clip + 归一化。
  - 修改单票上下限 / 温度 → 属策略变更，须重跑 M7 回测并写入 docs/CHANGELOG.md。
  - 禁止把 M6 的校验逻辑搬进本模块（违反 01 节的职责边界）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def allocate_with_constraints(
    scores: pd.Series,
    top_n: int = 30,
    *,
    industry_map: dict[str, str] | None = None,
    benchmark_weights: dict[str, float] | None = None,
    max_industry_deviation: float = 0.03,
    max_single_weight: float = 0.10,
    min_single_weight: float = 0.005,
) -> pd.DataFrame:
    """在约束下分配组合权重（可选行业中性约束）。

    算法：
      1. 按合成分全局取 TopN（截断在全局层面，非逐行业）。
      2. 若同时提供行业映射与基准行业权重 → 走行业内中性路径；
         否则走简化 softmax 路径。
      3. 两条路径都做单票权重上下限裁剪。

    注意：max_industry_deviation 目前**未生效**（见模块 05 节第一条）。
    """
    if scores.empty:
        return pd.DataFrame(columns=["weight", "score"])

    # 全局 TopN 截断（nlargest 自动丢弃 NaN）
    top_scores = scores.nlargest(top_n)
    top_symbols = list(top_scores.index)

    # 行业中性需要「行业映射 + 基准行业权重」两者齐备，缺一即退化
    if industry_map is not None and benchmark_weights is not None:
        return _industry_neutral_allocate(
            top_scores, top_symbols, industry_map, benchmark_weights,
            max_industry_deviation, max_single_weight, min_single_weight,
        )
    else:
        return _simple_softmax_allocate(
            top_scores, top_symbols, max_single_weight, min_single_weight,
        )


def _simple_softmax_allocate(
    top_scores, top_symbols, max_single, min_single,
):
    """路径 A：纯 softmax + 单票裁剪（无行业中性）。"""
    # 温度 0.5 为模块内硬编码魔数（见模块 05 节）
    temp = 0.5
    scores_arr = top_scores.values
    # 减最大值保证数值稳定
    safe_scores = scores_arr - scores_arr.max()
    exp_scores = np.exp(safe_scores / temp)
    raw_weights = exp_scores / exp_scores.sum()
    # 先裁剪到单票上下限
    weights = np.clip(raw_weights, min_single, max_single)
    # 再归一化：此步会使裁剪边界被轻微突破（见模块 05 节）
    weights = weights / weights.sum()

    result = pd.DataFrame({
        "weight": weights,
        "score": top_scores.values,
    }, index=top_symbols)
    result.index.name = "symbol"
    return result.sort_values("weight", ascending=False)


def _industry_neutral_allocate(
    top_scores, top_symbols, industry_map, benchmark_weights,
    max_deviation, max_single, min_single,
):
    """路径 B：行业内按得分占比分配，再缩放到行业目标权重。

    注意 max_deviation 入参在本实现中**未被使用**（见模块 05 节第一条）。
    """
    # 未分类标的统一归入伪行业「其他」
    stock_to_ind = {s: industry_map.get(s, "其他") for s in top_symbols}

    # 按行业分组
    groups = {}
    for s in top_symbols:
        ind = stock_to_ind[s]
        groups.setdefault(ind, []).append(s)

    # 第一层：行业内按得分占比分配（负分或无正分时退化为等权）
    industry_raw_weights = {}
    for ind, stocks in groups.items():
        ind_scores = top_scores[stocks]
        if ind_scores.sum() > 0:
            ind_weights = ind_scores / ind_scores.sum()
        else:
            # 行业内无正得分：等权，避免负分导致权重方向反转
            ind_weights = pd.Series(1.0 / len(stocks), index=stocks)
        industry_raw_weights[ind] = ind_weights

    # 第二层：把行业内权重缩放到该行业的目标权重（基准缺失时默认 5%）
    all_weights = {}
    for ind, stock_weights in industry_raw_weights.items():
        target = benchmark_weights.get(ind, 0.05)
        for s in stock_weights.index:
            all_weights[s] = float(stock_weights[s] * target)

    # 全局归一化（因为「只取 TopN」时行业目标权重之和不一定为 1）
    total = sum(all_weights.values())
    if total > 0:
        for s in all_weights:
            all_weights[s] = all_weights[s] / total

    # 单票裁剪后再归一化（同样会轻微突破边界，见模块 05 节）
    for s in all_weights:
        all_weights[s] = np.clip(all_weights[s], min_single, max_single)
    total2 = sum(all_weights.values())
    if total2 > 0:
        for s in all_weights:
            all_weights[s] = all_weights[s] / total2

    result = pd.DataFrame({
        "weight": list(all_weights.values()),
        "score": [top_scores.get(s, 0.0) for s in all_weights],
    }, index=list(all_weights.keys()))
    result.index.name = "symbol"
    return result.sort_values("weight", ascending=False)