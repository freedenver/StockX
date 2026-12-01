"""stockx/m4_models/composite.py — 因子合成模型（M4 模型层 · 截面打分）

【01 模块定位】
  层归属：M4 模型层 · 因子合成（把多个因子按权重合成为单一截面得分）。
  上游依赖：M3 因子层输出的截面因子值、各因子的 IC 历史序列（M7 产出）。
  下游引用：M5 组合层（按得分排序取前 N）、M6 风控（权重暴露检查）。
  一句话原则：模型层只做一件事 —— 用滚动 ICIR 把**已批准的因子**合成为一个截面得分。

【02 作用与目的】
  三个模型，代表三种「因子配权哲学」：
    ICIRWeightedModel（icir_weighted）—— 按 max(0, ICIR) 加权：历史稳定有效的因子多给权重，
        负 ICIR 的因子权重直接压到 0（等价剔除）。
    EqualWeightModel（equal_weight）—— 等权，作为**基准对照**：若复杂模型跑不过等权，
        说明配权逻辑没有增量价值。
    ICDecayModel（ic_decay）—— 按指数衰减加权近期 IC：假设因子有效性会衰减，
        越近期的 IC 更能反映当下。

  参考：Grinold & Kahn, Active Portfolio Management, Ch. 7（ICIR 与主动权重的关系）。

【03 输入 / 输出】
  score(factors, ic_history, as_of) → (composite: pd.Series, weights: dict[str, float])
    factors    —— {因子名: 按 symbol 索引的因子值 Series}
    ic_history —— {因子名: IC 时间序列}
    composite  —— 按 symbol 索引的合成分
    weights    —— 归一化后的因子权重（供审计与报告展示）
  MODELS 字典：{'icir_weighted', 'equal_weight', 'ic_decay'} → 已实例化的模型。

【04 关键口径】
  - **ICIR 口径**：`mean_ic / std_ic`（全历史 IC 均值/标准差），不是滚动 ICIR；
    与 M3 base.compute_icir 的「滚动窗口 ICIR」口径不同（见 05 节）。
  - 有效 IC 点 < 20 时该因子 ICIR 记 0（等价不参与加权）。
  - 权重归一化：先取 max(ICIR, min_icir)，再除以总和；总和 ≤ 0 时**降级为等权**。
  - IC_Decay 的衰减：w_t = exp(−λ·(T−t))，λ 默认 0.05，回看窗口 60；
    有效点 < 10 则该因子权重 0。
  - 合成时对因子值 `fillna(0.0)`：缺失按「中性 0」处理（见 05 节）。
  - as_of 参数在三个模型中均**未被使用**（时间边界由上游保证）。

【05 限制与已知缺陷】
  - **fillna(0.0) 违反 fail-closed**：因子缺失被当作中性分参与合成，
    缺数据的票仍可能进入前列。正确做法应是标记缺失并在 M5 剔除。
  - `pd.Series(0.0, index=list(next(iter(factors.values())).index))` 用**第一个因子**
    的索引作为全集：若某因子索引更全（含第一个因子没有的票），这些票会被丢弃；
    若 factors 为空字典则 `next(iter(...))` 抛 StopIteration（未保护）。
  - ICIR 用全历史均值/标准差，未做滚动窗口，**无法反映因子近期失效**；
    与 M3 的滚动 ICIR 口径不一致（同名不同义，易误用）。
  - `std_ic = ic.std() or 1e-8`：std 为 NaN 时 `NaN or 1e-8` 返回 NaN（NaN 为真值），
    除 NaN 会得到 NaN ICIR，而 weights 侧 max(NaN, 0) 结果依平台而定。
  - 降级等权时 `weights = {name: 1.0 for name in factors}`，但随后按 total_weight=n
    归一化 —— 逻辑正确但依赖 n == len(factors) 的隐式一致。
  - EqualWeightModel 无 min_icir 参数，与 ICIR 模型签名不一致（接口未统一抽象基类）。
  - 三个模型的 score 签名相同但无共同基类/协议，M5 只能靠鸭子类型调用。
  - 合成前**未检查因子之间的共线性**：高度相关因子在 ICIR 加权下会被重复计入，
    等效放大该风格的暴露（M7 overfit 负责诊断，但本层无保护）。

【06 维护指引】
  - 新增模型 → 实现 score(factors, ic_history, as_of) 同签名方法，并加入 MODELS 字典。
  - 修改配权口径 → 属策略变更，必须重跑 M7 验证并写入 docs/CHANGELOG.md。
  - 修复 fillna(0.0) → 改为保留 NaN 并在 M5 剔除，需同步修改下游取前 N 的逻辑。
"""
from __future__ import annotations

from datetime import date
from typing import Dict

import numpy as np
import pandas as pd


class ICIRWeightedModel:
    """ICIR 加权线性合成模型。

    权重策略：
    - w_i = max(0, ICIR_i) / sum(max(0, ICIR_j))
    - 即：负 ICIR 的因子不参与合成（等于权重为 0）
    - 如果所有因子 ICIR 都为负，降级为等权

    参考：Grinold & Kahn, Active Portfolio Management, Ch. 7
    """

    name = "icir_weighted"
    description = "ICIR 加权线性合成（负 ICIR 因子降权为 0）"

    def __init__(self, min_icir: float = 0.0):
        self._min_icir = min_icir

    def score(
        self,
        factors: dict[str, pd.Series],
        ic_history: dict[str, pd.Series],
        as_of: date,
    ) -> tuple[pd.Series, dict[str, float]]:
        """按 ICIR 加权合成截面得分。

        返回 (每标的合成分, 归一化后的因子权重)。
        as_of 仅保留签名一致性，函数内部不使用（时间边界由上游保证）。
        """
        # 逐因子算 ICIR（全历史口径，见模块 04 / 05 节）
        weights: dict[str, float] = {}
        icirs: dict[str, float] = {}

        for name, ic_series in ic_history.items():
            # ic_history 里有但 factors 里没有的因子：无法合成，跳过
            if name not in factors:
                continue
            ic = ic_series.dropna()
            # 有效 IC 点不足 20：ICIR 记 0，等价不参与加权
            if len(ic) < 20:
                icirs[name] = 0.0
            else:
                mean_ic = ic.mean()
                std_ic = ic.std() or 1e-8
                icirs[name] = mean_ic / std_ic

            # 负 ICIR 压到 min_icir（默认 0），即负向因子被剔除
            weights[name] = max(icirs[name], self._min_icir)

        total_weight = sum(weights.values())
        if total_weight <= 0:
            # 全部因子 ICIR ≤ 0：无有效信号，降级为等权
            n = len(factors)
            total_weight = n
            weights = {name: 1.0 for name in factors}

        # 归一化权重
        weights = {k: v / total_weight for k, v in weights.items()}

        # 以第一个因子的索引作为合成结果的标的全集（见模块 05 节）
        composite = pd.Series(0.0, index=list(next(iter(factors.values())).index))
        for name, series in factors.items():
            w = weights.get(name, 0.0)
            if w > 0 and name in factors:
                # 缺失因子值按 0 处理（与 fail-closed 冲突，见模块 05 节）
                composite = composite.fillna(0.0) + series.fillna(0.0) * w

        return composite, weights


class EqualWeightModel:
    """等权合成模型——最简单的基准线。"""

    name = "equal_weight"
    description = "等权因子合成（基准对照模型）"

    def score(
        self,
        factors: dict[str, pd.Series],
        ic_history: dict[str, pd.Series],
        as_of: date,
    ) -> tuple[pd.Series, dict[str, float]]:
        """等权合成截面得分（基准对照）。

        不读取 ic_history（等权模型无需 IC 信息），入参仅为与其它模型签名一致。
        """
        n = len(factors) or 1
        weight = 1.0 / n
        weights = {name: weight for name in factors}

        composite = pd.Series(0.0, index=list(next(iter(factors.values())).index))
        for name, series in factors.items():
            composite = composite.fillna(0.0) + series.fillna(0.0) * weight

        return composite, weights


class ICDecayModel:
    """IC 衰减加权模型。

    越近期的 IC 权重越高（指数衰减：w_t = exp(-λ * (T - t))）。
    使得近期表现更好的因子获得更高权重。
    """

    name = "ic_decay"
    description = "IC 衰减加权（近期 IC 权重更高）"

    def __init__(self, decay_lambda: float = 0.05, lookback: int = 60):
        self._lambda = decay_lambda
        self._lookback = lookback

    def score(
        self,
        factors: dict[str, pd.Series],
        ic_history: dict[str, pd.Series],
        as_of: date,
    ) -> tuple[pd.Series, dict[str, float]]:
        """按「近期 IC 指数衰减加权」合成截面得分。

        先算每因子在回看窗口内的衰减加权 IC（近似 IC 均值），
        再按该值归一化为权重；全部 ≤ 0 时降级为等权。
        """
        weights: dict[str, float] = {}

        for name, ic_series in ic_history.items():
            if name not in factors:
                continue

            # 只取最近 lookback 个 IC 点
            recent = ic_series.tail(self._lookback).dropna()
            # 有效点不足 10：样本不足，权重记 0
            if len(recent) < 10:
                weights[name] = 0.0
                continue

            # 时间衰减权重：越近（索引越大）权重越高
            T = len(recent)
            time_weights = np.exp(-self._lambda * np.arange(T)[::-1])
            weighted_ic = (recent.values * time_weights).sum() / time_weights.sum()
            # 负的衰减 IC 视为无信号，压到 0
            weights[name] = max(weighted_ic, 0.0)

        total = sum(weights.values())
        if total <= 0:
            # 全部因子无正向衰减 IC：降级等权
            weights = {name: 1.0 / len(factors) for name in factors}
        else:
            weights = {k: v / total for k, v in weights.items()}

        composite = pd.Series(0.0, index=list(next(iter(factors.values())).index))
        for name, series in factors.items():
            w = weights.get(name, 0.0)
            if w > 0:
                # 缺失因子值按 0 处理（与 fail-closed 冲突，见模块 05 节）
                composite = composite.fillna(0.0) + series.fillna(0.0) * w

        return composite, weights


# 按名字取模型的便捷表（M5 / 报告层按名调用）
MODELS = {
    "icir_weighted": ICIRWeightedModel(),
    "equal_weight": EqualWeightModel(),
    "ic_decay": ICDecayModel(),
}