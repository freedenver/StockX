"""stockx/m5_portfolio/allocators.py — 权重分配器（M5 组合层 · 权重）

【01 模块定位】
  层归属：M5 组合层 · 权重分配（把已排序的候选集转成可执行的持仓权重）。
  上游依赖：M4 模型层输出的 composite 得分 Series（按 symbol 索引）。
  下游引用：M5 optimizer（做约束优化）、rebalance（换手与调仓）、M6 风控。
  一句话原则：组合层**不选股、不预测** —— 只负责「给定得分，怎么分配权重」。

【02 作用与目的】
  四种分配哲学，对应不同的集中度偏好：
    TopNSoftmaxAllocator（topn_softmax）—— 取前 N，按 softmax 分配；
        temperature 越低越集中（趋近 winner-take-all），越高越平均。
    ProportionalAllocator（proportional）—— 所有**正得分**按比例分配，
        负分直接不参与（等价「只做多、不做空」）。
    EqualWeightAllocator（equal_weight）—— 前 N 等权，最朴素的基准。
    EqualDollarAllocator（equal_dollar）—— 按资金等额分配，为整手下单预留字段。

【03 输入 / 输出】
  allocate(scores, constraints=None, as_of=...) → pd.DataFrame
    列：symbol / score / weight（equal_dollar 额外带 allocated_capital）
    无可用标的时返回**空表**（列名固定，便于下游统一处理）。
  ALLOCATORS 字典：{'topn_softmax' / 'proportional' / 'equal_weight' / 'equal_dollar'}。

【04 关键口径】
  - 所有分配器先 `dropna()` 再按得分降序取前 N —— **缺失得分直接剔除**（符合 fail-closed）。
  - 权重归一化：softmax 用 `exp(x−max)` 保证数值稳定；比例/等权均归一为 1。
  - Softmax 的 temperature 是**绝对温度**（作用于原始得分），得分量纲变化会改变集中度；
    因此得分必须先经 M3 pipeline 标准化，否则不同批次的集中度不可比。
  - `constraints` 参数在**所有分配器中均未被使用**（仅占位，供 optimizer 接管）。
  - `as_of` 参数同样未被使用（时间边界由上游保证）。

【05 限制与已知缺陷】
  - `constraints` 形同虚设：调用方若以为传入约束（如单票上限、行业上限）会被生效，
    实际会被**静默忽略** —— 这是本模块最容易踩的坑，约束必须走 optimizer。
  - EqualDollarAllocator 是**占位实现**：不查价格、不算整手股数，
    `allocated_capital` 只是「总资金 / N」，真实下单还需 M1 价格与 board_lot 取整。
    函数内 `board_lot` 完全未使用。
  - TopNSoftmaxAllocator 的 `constraints` 默认 None，而其它三个分配器签名一致但
    `as_of` 一个是 `date | None`、其余是 `date` —— 签名不严格统一。
  - ProportionalAllocator 只取正分：若全市场得分皆负，返回空表（不做兜底）。
  - 权重归一化后**不含现金仓位**：weights 之和恒为 1，无法表达「只买一半仓位」。
  - 各分配器无共同基类，ALLOCATORS 内为模块级单例（参数改动会污染全局）。
  - 无单票权重上限保护：TopNSoftmax 在 temperature 极低时会给出接近 1 的单票权重。

【06 维护指引】
  - 新增分配器 → 实现 allocate(scores, constraints, as_of) 同签名方法，并登记 ALLOCATORS。
  - 真正需要约束（单票上限 / 行业上限 / 换手上限）→ 走 optimizer，禁止在此处加逻辑。
  - 修改 softmax 温度 → 属策略变更，需重跑 M7 回测并记录 docs/CHANGELOG.md。
"""
from __future__ import annotations

from datetime import date
from typing import Dict, Optional

import numpy as np
import pandas as pd


class TopNSoftmaxAllocator:
    """Top N softmax 权重分配。

    策略：
    1. 按 composite score 取前 N 只股票
    2. 用 softmax(scores / temperature) 分配权重
    3. temperature 越低 → 越集中在最高分股票
    """

    name = "topn_softmax"

    def __init__(self, top_n: int = 30, temperature: float = 0.2):
        self.top_n = top_n
        self.temperature = temperature

    def allocate(
        self,
        scores: pd.Series,
        constraints: dict | None = None,
        *,
        as_of: date | None = None,
    ) -> pd.DataFrame:
        """取前 N 并按 softmax 分配权重。

        注意 constraints 入参在本实现中未被使用（约束请走 optimizer，见模块 05 节）。
        """
        # 缺失得分剔除 + 降序排序（fail-closed：无分不参与）
        scores = scores.dropna().sort_values(ascending=False)
        if scores.empty:
            return pd.DataFrame(columns=["symbol", "weight"])

        # 截取前 N
        top = scores.head(self.top_n)
        if top.empty:
            return pd.DataFrame(columns=["symbol", "weight"])

        # softmax(scores / T)，先减最大值保证数值稳定
        x = top.values / self.temperature
        x = x - x.max()  # 数值稳定：避免 exp 溢出
        exp_x = np.exp(x)
        weights = exp_x / exp_x.sum()

        result = pd.DataFrame({
            "symbol": top.index,
            "score": top.values,
            "weight": weights,
        }).reset_index(drop=True)

        return result


class ProportionalAllocator:
    """比例分配——正向得分按比例分配权重。

    负分股票不参与分配。
    """

    name = "proportional"

    def __init__(self, max_stocks: int = 50):
        self.max_stocks = max_stocks

    def allocate(
        self,
        scores: pd.Series,
        constraints: dict | None = None,
        *,
        as_of: date,
    ) -> pd.DataFrame:
        """按正得分比例分配权重（负分不参与，等价只做多）。"""
        # 只保留正得分：负分在「只做多」框架下无意义
        positive = scores[scores > 0].dropna().sort_values(ascending=False)
        if positive.empty:
            return pd.DataFrame(columns=["symbol", "weight"])

        top = positive.head(self.max_stocks)
        # 按得分占比归一化（和恒为 1）
        weights = top.values / top.values.sum()

        return pd.DataFrame({
            "symbol": top.index,
            "score": top.values,
            "weight": weights,
        }).reset_index(drop=True)


class EqualWeightAllocator:
    """等权分配——每只股票 1/N 权重。"""

    name = "equal_weight"

    def __init__(self, max_stocks: int = 30):
        self.max_stocks = max_stocks

    def allocate(
        self,
        scores: pd.Series,
        constraints: dict | None = None,
        *,
        as_of: date,
    ) -> pd.DataFrame:
        """前 N 等权分配（每票 1/N）。"""
        top = scores.dropna().sort_values(ascending=False).head(self.max_stocks)
        n = len(top)
        if n == 0:
            return pd.DataFrame(columns=["symbol", "weight"])

        # 等权：权重只与只数有关，与得分高低无关
        w = 1.0 / n

        return pd.DataFrame({
            "symbol": top.index,
            "score": top.values,
            "weight": [w] * n,
        }).reset_index(drop=True)


class EqualDollarAllocator:
    """等金额分配——给定总资金，每只等金额，算到最低交易单位（100 股/手）。

    A 股最低 1 手 = 100 股（科创板 200 股暂不考虑）。
    """

    name = "equal_dollar"

    def __init__(
        self,
        max_stocks: int = 20,
        total_capital: float = 1_000_000,
        board_lot: int = 100,
    ):
        self.max_stocks = max_stocks
        self.total_capital = total_capital
        self.board_lot = board_lot

    def allocate(
        self,
        scores: pd.Series,
        constraints: dict | None = None,
        *,
        as_of: date,
    ) -> pd.DataFrame:
        """等金额分配（占位实现：不算整手股数，见模块 05 节）。"""
        top = scores.dropna().sort_values(ascending=False).head(self.max_stocks)
        n = len(top)
        if n == 0:
            return pd.DataFrame(columns=["symbol", "weight", "shares"])

        # 每只标的可分资金 = 总资金 / 只数（未考虑整手取整）
        capital_per_stock = self.total_capital / n
        weight = 1.0 / n

        # 占位：真实股数需查 M1 价格后按 board_lot 取整，当前未实现
        return pd.DataFrame({
            "symbol": top.index,
            "score": top.values,
            "weight": [weight] * n,
            "allocated_capital": [capital_per_stock] * n,
        }).reset_index(drop=True)


# 按名取分配器的便捷表（M5 编排 / 报告层按名调用）
ALLOCATORS = {
    "topn_softmax": TopNSoftmaxAllocator(),
    "proportional": ProportionalAllocator(),
    "equal_weight": EqualWeightAllocator(),
    "equal_dollar": EqualDollarAllocator(),
}