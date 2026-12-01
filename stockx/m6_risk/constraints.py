"""stockx/m6_risk/constraints.py — 风控约束（M6 风控层 · 组合级与个股级限制）

【01 模块定位】
  层归属：M6 风控层（对 M5 产出的权重做**独立**校验与纠偏）。
  上游依赖：M5 的目标组合（symbol / weight）、可选的行业映射、当日价格、估值表。
  下游引用：交易执行前的最后一道闸门；M8 审计与告警读取其判定结果。
  一句话原则：风控层**不生成收益，只限制损失** —— 不做选股、不做择时，只砍超限暴露。

  职责边界：M5 求权重、M6 验权重，两者必须独立实现（见 optimizer.py 01 节）。

【02 作用与目的】
  六类约束（参考巴克莱风险报告框架）：
    1. MaxPosition     —— 单票仓位上限（默认 10%）
    2. MaxIndustry     —— 单行业总仓位上限（默认 30%）
    3. MaxDrawdown     —— 组合最大回撤止损线（默认 −25%，**本模块只存参数不执行**）
    4. SingleStopLoss  —— 单股止损（默认 −20% / 独立类默认 −15%）
    5. MaxTurnover     —— 单次调仓换手上限（默认 50%，**本模块只存参数不执行**）
    6. LiquidityFilter —— 剔除日成交额低于阈值（默认 500 万）的标的

  `infeasible_behavior` 定义「不可行时怎么办」：
    "reject" —— 直接抛 ValueError（**推荐**，符合 SSM 10-30 不可静默降级精神）
    "warn"   —— 仅跳过前置校验（默认值，等于不拦）
    "clip"   —— 当前实现下与 warn 行为相同（见 05 节）

【03 输入 / 输出】
  RiskConstraintEngine.apply(portfolio, as_of, *, industry_map, current_prices, valuations)
      → pd.DataFrame（已按约束裁剪并重新归一化权重）
  RiskConstraintEngine.check_constraints(portfolio) → dict[str, bool]（逐项是否通过）
  register_stop_loss(symbol, entry_price, stop_pct) → None（登记止损价）
  check_stop_loss(symbol, current_price) → bool
  SingleStockStopLoss：register / check / triggered_symbols（独立可用的极简止损器）

【04 关键口径】
  - 执行顺序固定：不可行校验 → 流动性过滤 → 止损剔除 → 单票上限 → 行业上限。
    顺序影响结果：先剔标的再压权重，可避免「被剔除标的仍占用权重预算」。
  - 权重裁剪后**必然重新归一化**到 sum=1，因此单票上限与行业上限在归一化后会被
    轻微突破（与 optimizer.py 同一类问题，见 05 节）。
  - 止损价 = `entry_price × (1 + stop_pct)`，stop_pct 为负数（如 −0.20 → 止损价 80%）。
  - 未分类标的归入伪行业 `"Other"`（注意与 optimizer 的 `"其他"` **不一致**，见 05 节）。
  - 流动性阈值口径为**日成交额绝对金额**（元），非市值或换手率。

【05 限制与已知缺陷】
  - **`max_turnover` 与 `max_drawdown_pct` 只存不用**：本模块无任何换手与回撤的实际检查，
    二者仅为参数占位。调用方若以为传入即生效，会得到「无保护」的组合。
  - **`infeasible_behavior="clip"` 未实现**：代码只有 `"reject"` 分支，
    `"warn"` 与 `"clip"` 走同一路径（什么都不做），枚举值与行为不匹配。
  - **归一化突破边界**：单票/行业裁剪后除以 sum，实际权重可超出上限，
    `check_constraints()` 随后会判为不通过 —— apply 与 check 自相矛盾。
  - `check_constraints()` 只校验两项（单票上限、权重和），
    **不校验行业暴露、流动性、换手、回撤** —— 覆盖度远小于 apply 的承诺。
  - 行业名 `"Other"` 与 M5 optimizer 的 `"其他"` 不一致：跨层拼接时同一批未分类标的
    会被分到两个不同行业桶，行业暴露统计失真。
  - 止损状态（`_stop_loss_prices` / `_cost_basis`）是**实例级可变状态**：
    引擎被多组合复用时止损记录会串味；无持久化，进程重启即丢失。
  - 止损触发后会 `pop` 掉记录，同一标的**无法重复触发**（重新建仓需重新登记）。
  - `industry_map` 分支用 `df.iterrows()` + `apply(lambda)` 逐行处理，大组合性能差。
  - `as_of` 参数未被使用（无时点校验，依赖上游保证）。
  - 流动性过滤要求 `valuations` 含 `symbol` 与 `amount` 列，列缺失时**静默跳过**
    （不报错），易造成「以为过滤了其实没过滤」。
  - 单股止损两个实现（Engine 内 −20% 默认 / SingleStockStopLoss −15% 默认）口径不同，
    同时使用会出现两套止损线。

【06 维护指引】
  - 真正需要换手/回撤控制 → 在 rebalance 与回测层实现，或在本模块补齐（需同步 CHANGELOG）。
  - 修复归一化突破 → 改用迭代缩放/投影到单纯形，勿只改上限数值。
  - 统一未分类行业名 → 需同时修改 M5 optimizer，属跨层口径变更，必须记录文档。
  - 新增约束 → 同步扩展 check_constraints() 的覆盖项，避免 apply/check 能力不对等。
"""
from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


class RiskConstraintEngine:
    """风险约束引擎——集中管理所有约束，apply() 一次性执行全部。"""

    name = "risk_engine"

    def __init__(
        self,
        max_single_position: float = 0.10,      # 单只 ≤ 10%
        max_industry_exposure: float = 0.30,     # 单行业 ≤ 30%
        max_turnover: float = 0.50,              # 换手率 ≤ 50%
        stop_loss_pct: float = -0.20,            # 单股止损线 -20%
        min_daily_amount: float = 5_000_000,     # 日成交额 ≥ 500 万
        max_drawdown_pct: float = -0.25,         # 组合最大回撤 -25%（供外部调用）
        infeasible_behavior: str = "warn",       # "reject" | "warn" | "clip"
    ):
        self.max_single_position = max_single_position
        self.max_industry_exposure = max_industry_exposure
        self.max_turnover = max_turnover
        self.stop_loss_pct = stop_loss_pct
        self.min_daily_amount = min_daily_amount
        self.max_drawdown_pct = max_drawdown_pct
        self.infeasible_behavior = infeasible_behavior

        # Track stop-loss prices for active positions
        self._stop_loss_prices: dict[str, float] = {}
        # Track cost basis
        self._cost_basis: dict[str, float] = {}

    def apply(
        self,
        portfolio: pd.DataFrame,
        as_of: date | None = None,
        *,
        industry_map: dict[str, str] | None = None,
        current_prices: dict[str, float] | None = None,
        valuations: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        """依次执行全部风控约束，返回裁剪并归一化后的组合。

        步骤：
          0. 不可行校验（仅 reject 模式生效）
          1. 流动性过滤（剔除成交额不足标的）
          2. 止损剔除（触及止损价的标的清仓）
          3. 单票仓位上限（裁剪后归一化）
          4. 行业暴露上限（缩放后归一化）
        """
        if portfolio.empty:
            return portfolio

        df = portfolio.copy()

        # ---- 0. 不可行校验（仅 reject 模式）----
        if "weight" in df.columns and self.infeasible_behavior == "reject":
            violations: list[str] = []
            # 单票已超上限：属 M5 输出错误，不应由 M6 静默压平
            if df["weight"].max() > self.max_single_position + 1e-6:
                violations.append(
                    f"max_single_position={self.max_single_position} "
                    f"(actual max={df['weight'].max():.4f})"
                )
            # 权重和不为 1：归一化口径已坏，后续裁剪无意义
            total_w = df["weight"].sum()
            if abs(total_w - 1.0) > 1e-4:
                violations.append(f"weights_sum_to_1 (actual sum={total_w:.4f})")
            if violations:
                # 显式失败：不静默放宽约束（SSM 10-30 精神）
                raise ValueError(
                    f"M6: Portfolio infeasible — {', '.join(violations)}. "
                    f"Constraints are NOT silently relaxed. "
                    f"Fix M5 output or adjust constraint parameters."
                )

        # ---- 1. 流动性过滤 ----
        if valuations is not None and "symbol" in valuations.columns:
            liq = valuations.set_index("symbol")
            # amount 列缺失时静默跳过（见模块 05 节）
            if "amount" in liq.columns:
                valid = liq[liq["amount"] >= self.min_daily_amount].index
                df = df[df["symbol"].isin(valid)]

        # ---- 2. 止损剔除 ----
        if current_prices and self._stop_loss_prices:
            triggered = []
            for sym, stop_price in self._stop_loss_prices.items():
                current = current_prices.get(sym)
                # 现价 ≤ 止损价即触发（含等于）
                if current and current <= stop_price:
                    triggered.append(sym)
            if triggered:
                df = df[~df["symbol"].isin(triggered)]
                # 清理已触发记录，避免重复触发（重新建仓需重新登记）
                for sym in triggered:
                    self._stop_loss_prices.pop(sym, None)
                    self._cost_basis.pop(sym, None)

        # ---- 3. 单票仓位上限 ----
        if "weight" in df.columns and self.max_single_position > 0:
            df["weight"] = df["weight"].clip(upper=self.max_single_position)
            # 归一化会使被压平的单票实际权重略高于上限（见模块 05 节）
            w_sum = df["weight"].sum()
            if w_sum > 0:
                df["weight"] = df["weight"] / w_sum

        # ---- 4. 行业暴露上限 ----
        if industry_map and "weight" in df.columns:
            # 先统计各行业当前总权重
            industry_weights: dict[str, float] = {}
            for _, row in df.iterrows():
                ind = industry_map.get(row["symbol"], "Other")
                industry_weights[ind] = industry_weights.get(ind, 0.0) + row["weight"]

            for ind, total_w in industry_weights.items():
                # 超限行业整体按比例缩放（等比压缩，不改变行业内相对权重）
                if total_w > self.max_industry_exposure:
                    scale = self.max_industry_exposure / total_w
                    mask = df["symbol"].apply(
                        lambda s, m=industry_map, i=ind: m.get(s, "Other") == i
                    )
                    df.loc[mask, "weight"] *= scale

            # 归一化（同样会轻微突破上限）
            w_sum = df["weight"].sum()
            if w_sum > 0:
                df["weight"] = df["weight"] / w_sum

        return df

    def check_constraints(self, portfolio: pd.DataFrame) -> dict[str, bool]:
        """逐项校验约束是否满足，返回 {约束名: 是否通过}。

        注意：当前仅校验单票上限与权重和两项，未覆盖行业/流动性/换手/回撤（见 05 节）。
        """
        results: dict[str, bool] = {}

        if portfolio.empty:
            return {"empty_portfolio": True}

        if "weight" in portfolio.columns:
            results["max_single_position"] = (
                portfolio["weight"].max() <= self.max_single_position + 1e-6
            )
            results["weights_sum_to_1"] = abs(portfolio["weight"].sum() - 1.0) < 1e-4

        return results

    def register_stop_loss(
        self,
        symbol: str,
        entry_price: float,
        stop_pct: float | None = None,
    ):
        """登记新建仓位的止损价。

        止损价 = 买入价 × (1 + stop_pct)，stop_pct 为负值。
        """
        pct = stop_pct if stop_pct is not None else self.stop_loss_pct
        self._cost_basis[symbol] = entry_price
        self._stop_loss_prices[symbol] = entry_price * (1.0 + pct)

    def check_stop_loss(
        self,
        symbol: str,
        current_price: float,
    ) -> bool:
        """判断该标的是否触及止损（未登记过则视为未触发）。"""
        stop = self._stop_loss_prices.get(symbol)
        if stop is None:
            return False
        return current_price <= stop


class SingleStockStopLoss:
    """单股止损器——最简单的风险控制：买入价下跌 X% 即清仓。

    独立于 RiskConstraintEngine 运行，也可以嵌入 Engine 使用。
    """

    name = "single_stop_loss"

    def __init__(self, stop_pct: float = -0.15):
        self.stop_pct = stop_pct
        self._entries: dict[str, float] = {}
        self._stops: dict[str, float] = {}

    def register(self, symbol: str, entry_price: float):
        """登记买入价，并据此算出止损价。"""
        self._entries[symbol] = entry_price
        self._stops[symbol] = entry_price * (1.0 + self.stop_pct)

    def check(self, symbol: str, current_price: float) -> bool:
        """判断该标的是否触及止损（未登记则视为未触发）。"""
        stop = self._stops.get(symbol)
        return stop is not None and current_price <= stop

    def triggered_symbols(
        self, prices: dict[str, float]
    ) -> list[str]:
        """从价格字典中筛出已触发止损的标的清单。"""
        return [s for s, p in prices.items() if self.check(s, p)]