"""stockx/m2_universe/filters/lynch_garp.py — 彼得·林奇 GARP 筛选器（M2 股票池 · 哲学家筛选器）

【01 模块定位】
  层归属：M2 股票池层 · 哲学家筛选器（成长与估值平衡型）。
  上游依赖：storage（read_securities / read_valuation / read_financials）、
        registries.FILTER_REGISTRY（自注册）。
  下游引用：UniverseBuilder.get_universe('lynch_garp')。
  一句话原则：GARP = 以合理价格买成长，核心约束 PEG ≤ 1.0。

【02 作用与目的】
  用林奇对 PEG 的定义（市盈率 ÷ 盈利增长率）把「成长」与「价格」合成单一坐标：
    PEG < 0.5 → 极其吸引人；0.5 < PEG ≤ 1.0 → 合理；> 1.0 → 透支。
  同时施加财务纪律以排除伪成长：
    1. PEG ≤ MAX_PEG
    2. 营收 / 净利润增长率落在 [MIN_GROWTH, MAX_GROWTH] 区间
    3. PE 落在 [MIN_PE, MAX_PE]（排除极端低 PE 价值陷阱与泡沫 PE）
    4. 前置排除周期行业（林奇明确说 PEG 不适用于钢铁/有色/煤炭等）

  林奇十三类中与本筛选器相关的是：稳增长型（核心领地）、快增长型（重点关注）；
  慢增长型不关注、周期型被排除、困境反转与资产隐蔽型另属其他筛选器。

【03 输入 / 输出】
  LynchGARPFilter.eligible(as_of) → Set[str]
  构造参数 storage=None 时返回空集。模块底部自注册 'lynch_garp'。

【04 关键口径】
  - 阈值集中在类常量区：MIN_GROWTH=10、MAX_GROWTH=50、MAX_PEG=1.0、
    MIN_PE=10、MAX_PE=40。
  - 增长率 = 净利润 CAGR 与营收 CAGR 的**算术平均**（注释声称几何平均，实现是平均）。
  - CAGR 的 n = 样本数 − 1，`recent = sym_fin.tail(4)` 取最近 4 期（约 4 个季度），
    因此实际得到的是**季度增长率**，而非年化 —— 与「3 年 CAGR」的宣称不符。
  - PEG = PE / growth（growth 单位为百分点，与林奇「增长率 × 100」的口径一致）。
  - growth ≤ 0 时 PEG 视为无穷大（直接淘汰，避免除零）。
  - 净利润 CAGR 只取正利润样本（profits_clean），负利润期被跳过。

【05 限制与已知缺陷】
  - **异常被完全吞掉**（`except Exception: pass`）：数据错误与「无符合标的」
    都表现为空集，排障不可区分。
  - 注释说「用最近 3 个年报」，代码实际取 `tail(4)` 且**未按报告期类型筛选**，
    季报与年报混算，增长率严重失真（这是本模块最实质的缺陷）。
  - 注释说增长率取「几何平均」，代码是 `(growth + rev_growth) / 2` 算术平均。
  - MAX_GROWTH=50 与注释「林奇说 > 25% 要小心」不一致，实际放宽了一倍。
  - PE 取值 `val_df.loc[...].values[0]` 依赖「同一 symbol 只有一行」的隐含假设；
    若当日有多行（重复写入），会取到任意一行。
  - `if oldest_p <= 0 or oldest_p == newest_p: continue` 中，oldest_p 已保证 > 0
    （来自 profits_clean），首个判断是冗余的。
  - 周期行业排除依赖 industry 列，列缺失时静默不排除。

【06 维护指引】
  - 修「季度 vs 年度」口径 → 在 tail(4) 之前先按 report_date 的月日筛出年报，
    或明确改称「季度增长率」并同步更新 SSM 与类 docstring。
  - 阈值调整 → 只改类常量区，不要散落在函数体内。
  - 禁止在此实现硬约束 C1–C7（入场券在 hard_constraints.py）。
"""
from __future__ import annotations

from datetime import date
from typing import Set

import numpy as np

from ...registries import FILTER_REGISTRY


class LynchGARPFilter:
    """彼得·林奇 GARP（Growth at Reasonable Price）筛选器。

    核心约束：
    1. PEG ≤ 1.0（PE / 盈利增长率 × 100）
    2. 营收 3 年 CAGR 10-30%（排除伪增长和过热增长）
    3. 净利润 3 年 CAGR 10-30%
    4. PE 10-40x（排除极端低 PE 价值陷阱和泡沫 PE）
    5. 排除周期性行业（钢铁、有色、煤炭、水泥）
    """

    name = "lynch_garp"
    description = "彼得·林奇 GARP 筛选器（PEG ≤ 1.0 + 盈利增长 10-30%）"

    MIN_GROWTH = 10.0       # 盈利增长率下限 %
    MAX_GROWTH = 50.0       # 盈利增长率上限 %（林奇说 > 25% 要小心，设为 50% 约束）
    MAX_PEG = 1.0           # PEG 上限
    MIN_PE = 10.0           # PE 下限（排除价值陷阱）
    MAX_PE = 40.0           # PE 上限

    # 林奇明确说 PEG 不适用的行业
    CYCLICAL_INDUSTRIES = {
        "钢铁", "有色金属", "煤炭", "石油石化", "基础化工",
        "建筑材料", "水泥", "工程机械", "航运", "航空",
    }

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回通过林奇 GARP 标准的代码集合；依赖缺失时返回空集。"""
        if self._storage is None:
            return set()
        return self._screen_lynch(as_of)

    def _screen_lynch(self, as_of: date) -> Set[str]:
        """核心筛选：周期行业排除 → PE 区间 → 增长率区间 → PEG 门槛。

        逐票循环的原因同 fisher_growth：需按报告期排序取首末值算 CAGR。
        """
        candidates: Set[str] = set()

        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()

            # 前置排除周期行业（林奇明确 PEG 不适用）；无 industry 列则静默不排除
            if "industry" in sec.columns:
                sec = sec[~sec["industry"].isin(self.CYCLICAL_INDUSTRIES)]
            symbols = set(sec["symbol"].tolist())
            if not symbols:
                return set()

            val_df = self._storage.read_valuation(list(symbols), dates=[as_of])
            if val_df.empty:
                return set()

            # PE 区间约束：先剔极端低 PE（价值陷阱）与极端高 PE（泡沫）
            pe_mask = (val_df["pe_ttm"] >= self.MIN_PE) & (val_df["pe_ttm"] <= self.MAX_PE)
            val_df = val_df[pe_mask]
            if val_df.empty:
                return set()

            targets = set(val_df["symbol"].tolist())

            # 取财报算增长率（3 年 CAGR 近似；实际为季度口径，见模块 05 节）
            fin_df = self._storage.read_financials(
                list(targets),
                ["symbol", "report_date", "net_profit", "revenue"],
            )
            if fin_df.empty:
                return set()

            # 营收列名归一：不同源可能用 revenue 或 total_revenue
            rev_col = "total_revenue" if "total_revenue" in fin_df.columns else "revenue"

            for sym in targets:
                sym_fin = fin_df[fin_df["symbol"] == sym].sort_values("report_date")
                if sym_fin.empty or len(sym_fin) < 2:
                    continue

                # 取最近 4 期（约 4 个季度）做增长率近似；
                # 注意：未筛选报告期类型，季报与年报混算会失真
                recent = sym_fin.tail(4)
                if len(recent) < 3:
                    continue

                profits = recent["net_profit"].values
                revenues = recent[rev_col].values if rev_col in recent.columns else None

                # 只保留正利润样本（负利润期无法算几何增长）
                profits_clean = [p for p in profits if p and p > 0]
                if len(profits_clean) < 2:
                    continue

                # 净利润增长率：首末值几何平均，n = 样本数 − 1
                oldest_p = profits_clean[0]
                newest_p = profits_clean[-1]
                if oldest_p <= 0 or oldest_p == newest_p:
                    continue

                n_periods = len(profits_clean) - 1
                if n_periods <= 0:
                    continue

                growth = ((newest_p / oldest_p) ** (1.0 / n_periods) - 1) * 100

                # 营收增长率：与净利润增长率取算术平均（注释称几何平均，实现为算术）
                if revenues is not None:
                    rev_clean = [r for r in revenues if r and r > 0]
                    if len(rev_clean) >= 2:
                        try:
                            rev_growth = (
                                (rev_clean[-1] / rev_clean[0]) ** (1.0 / (len(rev_clean) - 1)) - 1
                            ) * 100
                            growth = (growth + rev_growth) / 2
                        except (ValueError, ZeroDivisionError):
                            # 营收侧异常不影响净利润侧的结论
                            pass

                # 增长率必须落在合理区间（过低=伪成长，过高=不可持续）
                if not (self.MIN_GROWTH <= growth <= self.MAX_GROWTH):
                    continue

                # 取当日 PE（隐含假设：同一 symbol 当日只有一行）
                pe = val_df.loc[val_df["symbol"] == sym, "pe_ttm"].values[0]
                # PEG 定义：PE ÷ 增长率（growth 已是百分点，等价于林奇的 ×100 口径）
                peg = pe / growth if growth > 0 else float("inf")

                if peg <= self.MAX_PEG:
                    candidates.add(sym)

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            pass

        return candidates


# 模块级自注册（导入即写入注册表）
lynch_garp = LynchGARPFilter()
FILTER_REGISTRY[lynch_garp.name] = lynch_garp