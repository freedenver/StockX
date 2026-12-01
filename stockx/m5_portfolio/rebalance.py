"""stockx/m5_portfolio/rebalance.py — 调仓执行器（M5 组合层 · 换手）

【01 模块定位】
  层归属：M5 组合层 · 调仓（「昨日持仓 vs 今日目标」的差异计算）。
  上游依赖：当前持仓表（symbol/weight）、目标组合表（symbol/weight）。
  下游引用：交易执行 / 报告层；换手率同时供 M6 风控与 M8 审计引用。
  一句话原则：调仓**只算差异、不决策方向** —— 输出买卖清单，买卖判断已在上游完成。

【02 作用与目的】
  两个调仓器，代表「换手」与「贴合度」的取舍：
    TurnoverMinimizingRebalancer（turnover_minimizing）—— 尽量保留已有持仓，
        只对「新进 / 清仓 / 权重变动」产生交易，用于控制换手成本。
    FullRebalancer（full_rebalance）—— 直接按目标权重重建，不保留任何仓位，
        适合月度 / 季度低频再平衡（此时贴合目标比省换手更重要）。

【03 输入 / 输出】
  TurnoverMinimizingRebalancer.rebalance(current_holdings, target_portfolio) → dict
    {'buy': list[dict], 'sell': list[dict], 'hold': list[dict],
     'turnover': float, 'turnover_exceeds_limit': bool}
  FullRebalancer.rebalance(current_holdings, target_portfolio) → dict
    {'trades': list[dict], 'turnover': float}
  两者输出结构**不同**（前者三分组，后者单一 trades 列表），下游需分支处理。

【04 关键口径】
  - 换手率口径为**单边换手**：`sum(|Δweight|) / 2`。
    除以 2 是因为一次买入 + 一次卖出构成一个完整换手，双边相加会重复计数。
  - 最小换手器把差异拆成三段：清仓（sell）、新建（buy）、存量调权（hold 中的 delta），
    三段绝对值之和再除以 2 得到总换手。
  - `hold` 分组里**包含需要调权**的标的（含 delta 字段），不是「完全不动的标的」——
    命名易误解，见 05 节。
  - 全量调仓器的交易阈值 `abs(cw - tw) > 1e-8`：用于过滤浮点噪声，避免产生无意义交易。
  - 最大换手阈值 `max_turnover` 默认 0.50（50% 单边）。

【05 限制与已知缺陷】
  - **`max_turnover` 只做提示、不做拦截**：超限时仅置 `turnover_exceeds_limit=True`，
    调用方若忽略该标志就会照常下单。若策略要求「换手硬上限」，必须由调用方显式检查。
  - **`hold` 命名误导**：其中既有「原样持有」也有「需要调权」的标的（通过 delta 区分），
    下游若直接把 hold 当作「无需交易」会漏调仓位。
  - `current_holdings.get("symbol", [])` 在列缺失时返回空列表 → `dict(zip([], []))` 得空字典，
    **静默吞掉「列名写错」的错误**（应为 KeyError 或显式列校验）。
  - 未校验 weight 之和是否为 1；若目标权重未归一，换手率会按绝对差额被放大。
  - 未考虑**整手取整**与最小交易金额：算出的 delta 落到实盘还需按 board_lot 取整，
    取整后的实际换手与返回值会有偏差。
  - 未考虑涨跌停 / 停牌导致的**不可成交**：清单是理想清单，不保证可执行。
  - 两套返回结构不一致（见 03 节），下游必须写两套解析逻辑，违反接口一致性。
  - `buy` / `sell` / `hold` 在空输入时返回 `[]`（list），而非空 DataFrame，
    与其它字段（float/bool）混合，类型不统一。

【06 维护指引】
  - 需要「换手硬上限」→ 在调用方检查 `turnover_exceeds_limit` 并拒绝下单，
    或在 rebalance 内直接抛异常（改动前需确认下游行为）。
  - 新增调仓器 → 建议统一返回结构（trades 单一列表），避免继续分叉。
  - 修改换手口径 → 属策略变更，须重跑 M7 回测并写入 docs/CHANGELOG.md。
"""
from __future__ import annotations

from typing import Dict, List, Optional

import pandas as pd


class TurnoverMinimizingRebalancer:
    """最小化换手率的调仓器。

    策略：
    1. 已有持仓中仍在新目标中的，保留
    2. 只有'应该卖'和'应该买'的新仓位才产生交易
    3. 计算换手率 = sum(|delta_weight|) / 2
    """

    name = "turnover_minimizing"

    def __init__(self, max_turnover: float = 0.50):
        self.max_turnover = max_turnover

    def rebalance(
        self,
        current_holdings: pd.DataFrame,  # columns: symbol, weight
        target_portfolio: pd.DataFrame,   # columns: symbol, weight
    ) -> dict:
        """计算调仓交易清单。

        返回 dict：
          buy    —— 新建仓标的（带目标权重）
          sell   —— 清仓标的
          hold   —— 存量标的（含调权 delta，见模块 05 节）
          turnover —— 单边换手率
          turnover_exceeds_limit —— 是否超过 max_turnover（仅提示，不拦截）
        """
        if current_holdings.empty and target_portfolio.empty:
            return {"buy": [], "sell": [], "hold": [], "turnover": 0.0}

        # 列名缺失时 get 返回空列表，会静默得空字典（见模块 05 节）
        current = dict(zip(current_holdings.get("symbol", []),
                          current_holdings.get("weight", [])))
        target = dict(zip(target_portfolio.get("symbol", []),
                         target_portfolio.get("weight", [])))

        current_symbols = set(current.keys())
        target_symbols = set(target.keys())

        # 清仓：在旧持仓中但不在新目标中
        sell_symbols = current_symbols - target_symbols
        sells = [{"symbol": s, "current_weight": current[s], "target_weight": 0.0}
                 for s in sell_symbols]

        # 新建：在新目标中但旧持仓没有
        buy_symbols = target_symbols - current_symbols
        buys = [{"symbol": s, "current_weight": 0.0, "target_weight": target[s]}
                for s in buy_symbols]

        # 存量：两边都有，记录需要调权的幅度 delta
        common = current_symbols & target_symbols
        holds = []
        for s in common:
            delta = abs(target[s] - current[s])
            holds.append({
                "symbol": s,
                "current_weight": current[s],
                "target_weight": target[s],
                "delta": delta,
            })

        # 单边换手 = (清仓 + 新建 + 调权) 绝对值之和 / 2
        sell_turnover = sum(abs(current[s]) for s in sell_symbols)
        buy_turnover = sum(abs(target[s]) for s in buy_symbols)
        adjust_turnover = sum(abs(target[s] - current[s]) for s in common)
        turnover = (sell_turnover + buy_turnover + adjust_turnover) / 2

        return {
            "buy": buys,
            "sell": sells,
            "hold": holds,
            "turnover": turnover,
            # 仅提示，不做拦截（见模块 05 节）
            "turnover_exceeds_limit": turnover > self.max_turnover,
        }


class FullRebalancer:
    """全量调仓器——直接按目标权重重建，不保留已有仓位。

    适合低频再平衡场景（月度/季度）。
    """

    name = "full_rebalance"

    def rebalance(
        self,
        current_holdings: pd.DataFrame,
        target_portfolio: pd.DataFrame,
    ) -> dict:
        """全量调仓：凡与目标权重不一致的标的都产生一笔交易。"""
        # 与目标权重不同即交易（含「清仓」cw>0/tw=0 与「新建」cw=0/tw>0）
        current_map = dict(zip(
            current_holdings.get("symbol", []),
            current_holdings.get("weight", [])
        ))
        target_map = dict(zip(
            target_portfolio.get("symbol", []),
            target_portfolio.get("weight", [])
        ))

        trades = []
        for sym in set(list(current_map.keys()) + list(target_map.keys())):
            cw = current_map.get(sym, 0.0)
            tw = target_map.get(sym, 0.0)
            # 1e-8 阈值用于过滤浮点噪声，避免产生无意义交易
            if abs(cw - tw) > 1e-8:
                trades.append({
                    "symbol": sym,
                    "current_weight": cw,
                    "target_weight": tw,
                    "delta": tw - cw,
                    "action": "buy" if tw > cw else "sell",
                })

        # 单边换手：双边差额之和 / 2
        turnover = sum(abs(t["delta"]) for t in trades) / 2

        return {
            "trades": trades,
            "turnover": turnover,
        }