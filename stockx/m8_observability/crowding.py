"""stockx/m8_observability/crowding.py — 拥挤度监测（M8 可观测性 · 同行重叠）

【01 模块定位】
  层归属：M8 可观测性层 · 拥挤度（衡量「我的持仓与同行有多重合」）。
  上游依赖：自身持仓代码列表、同行持仓字典（{同行名: [symbols]}）。
  下游引用：报告层风险提示；拥挤度高时提示「踩踏风险」。
  一句话原则：**策略拥挤度的核心衡量是持仓与同行重叠率。**

  需求原文：「M8 可观测性层必须包含拥挤度、行数守恒、权重偏差。」
  注：本模块只实现「拥挤度」一项；「行数守恒」与「权重偏差」分别在
  freshness（部分）与 drift.py。

【02 作用与目的】
  `overlap = mean(|my ∩ peer_i| / |my|)`：逐个同行计算交集占我方持仓的比例，
  再对所有同行取算术平均。拥挤度高意味着「大家都买了同样的票」——
  一旦有人撤，卖出会集中踩踏。

【03 输入 / 输出】
  compute_overlap_ratio(my_holdings, peer_holdings) → float ∈ [0, 1]
  is_crowded(overlap_ratio, threshold=0.50) → bool

【04 关键口径】
  - 分母是**我方持仓数量** `|my|`，不是并集数量 —— 语义是「我有多少比例被同行共有」。
  - 同行持仓为空的条目被跳过（不拉低平均）。
  - 我方持仓或同行字典为空时返回 0.0（**判为不拥挤**，见 05 节）。
  - 拥挤阈值默认 0.50，即「平均有一半以上持仓与同行重合」判为拥挤。
  - 只按**标的代码**比较，**不区分权重**：1% 仓位与 10% 仓位的重合计为同一分。

【05 限制与已知缺陷】
  - **空输入返回 0.0 是危险的默认值**：没有同行数据 ≠ 不拥挤。
    在数据缺失场景下会给出「不拥挤」的乐观结论，违背 fail-closed 精神。
  - **忽略权重**：只做集合交并，一只小仓位票与重仓票等权计入，
    真实的经济敞口重叠被严重高估或低估（取决于仓位分布）。
  - 分母 `|my|` 未考虑「我方持仓为空集」以外的退化情形：若 `my_set` 非空但
    所有同行都无有效数据（`ratios` 为空），返回 0.0 同样掩盖缺失。
  - 同行的选取**完全由调用方决定**（无内置同行清单 / 无同业分类依据），
    同行选得少则重叠率天然偏高，选得多则偏低 —— 结果对样本集极敏感。
  - 阈值 `0.50` 是**函数默认参数里的魔数**，未收敛到常量区（PRM 20-40）。
  - 无「按标的明细」输出：不知道具体哪只票是拥挤来源。
  - 无时间序列视角：无法观察拥挤度变化趋势（是否在快速上升）。
  - 只支持股票代码，不支持转债 / 期货等其它品种的重叠判定。
  - 无去重校验：`my_holdings` 若有重复代码，`set()` 会静默去重，
    分母 `len(my_set)` 与调用方预期（`len(my_holdings)`）可能不一致。

【06 维护指引】
  - 修 fail-closed → 建议无数据时返回 NaN 而非 0.0，由调用方显式处理。
  - 若要按权重 → 新增 `compute_weighted_overlap()`（Σ min(w_my, w_peer)）。
  - 阈值常量 → 提到模块顶部 `CROWDING_OVERLAP_THRESHOLD = 0.50`。
"""
from __future__ import annotations


def compute_overlap_ratio(
    my_holdings: list[str],
    peer_holdings: dict[str, list[str]],
) -> float:
    """Compute average overlap ratio with peer portfolios.

    overlap = mean(|my ∩ peer_i| / |my|)

    Args:
        my_holdings: My portfolio symbols.
        peer_holdings: {peer_name: [symbols]}.

    Returns:
        Overlap ratio in [0, 1].
    """
    # 空输入返回 0.0（「不拥挤」）—— 掩盖数据缺失，见模块 05 节
    if not my_holdings or not peer_holdings:
        return 0.0

    # 用 set 去重：重复代码只计一次（分母随之变化，见模块 05 节）
    my_set = set(my_holdings)
    ratios = []
    for peer_symbols in peer_holdings.values():
        # 空持仓的同行跳过，不拉低平均
        if not peer_symbols:
            continue
        intersection = my_set & set(peer_symbols)
        # 分母为「我方持仓数」，即「我有多少比例被该同行共有」
        ratio = len(intersection) / len(my_set)
        ratios.append(ratio)

    # 所有同行都无有效持仓时返回 0.0（同样掩盖缺失）
    if not ratios:
        return 0.0

    # 对同行取算术平均（不做加权，同行之间等权）
    return sum(ratios) / len(ratios)


def is_crowded(overlap_ratio: float, threshold: float = 0.50) -> bool:
    """重叠率是否超过拥挤阈值（默认 0.50，魔数见模块 05 节）。"""
    return overlap_ratio > threshold