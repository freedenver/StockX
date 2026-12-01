"""stockx/m2_universe/filters/buffett_munger.py — 巴菲特/芒格质量筛选器（M2 股票池 · 哲学家筛选器）

【01 模块定位】
  层归属：M2 股票池层 · 哲学家筛选器（正向质量筛选 + 逆向排除两件套）。
  上游依赖：storage（M1 写入门面：read_securities / read_financials）、
        registries.FILTER_REGISTRY（自注册）。
  下游引用：UniverseBuilder.get_universe('buffett_munger' / 'munger_anti_pattern')。
  一句话原则：巴菲特/芒格框架的核心不是「便宜」，而是质量优先于价格。

【02 作用与目的】
  用三层量化表达「质量优先于价格」：
  1. 护城河：ROE > 15%、毛利率 > 15%（ROIC 与资本成本对比未实现）；
  2. 能力圈：行业聚焦（EXCLUDED_INDUSTRIES 目前为空集，预留可配置位）；
  3. 安全边际：以所有者收益估值（未实现，当前只用财务质量做门槛）。
  另有芒格「什么会杀死这家公司」逆向排除器（MungerAntiPatternFilter）：
  高杠杆、盈利波动过大两类硬排除，独立于正向筛选器运行。

【03 输入 / 输出】
  BuffettMungerFilter.eligible(as_of) → Set[str]（质量达标集合）
  MungerAntiPatternFilter.eligible(as_of) → Set[str]（**幸存者集合**，非被排除集合）
  构造参数 storage=None 时返回空集。模块底部自注册两个 id。

【04 关键口径】
  - point-in-time：财报、价格、行业分类都必须按决策日重建（本实现只对齐了 as_of，
    财报实际取「每只票最新一期」，未严格按 as_of 截断）。
  - 正向阈值：MIN_ROE=15、MIN_GROSS_MARGIN=15、MAX_DEBT_RATIO=60（类常量区）。
  - 逆向排除阈值：杠杆 > 80 排除；ROE 标准差 > 30 排除（硬编码在函数体内）。
  - 所有比较用 >= / <=（含边界），与「严格大于」的口径差异需在报告中说明。
  - 反向筛选器语义易混淆：返回的是**没有被排除的**股票，而非被排除的股票。

【05 限制与已知缺陷】
  - **异常被完全吞掉**（`except Exception: pass`）：数据错误与「无符合标的」
    都表现为空集，排障不可区分。
  - 正向筛选的「FCF 一致性检查」用「净利润从未为负」替代，与芒格原意
    （自由现金流长期为正）不同口径；且只要**任一历史期**净利润为负即剔除，
    条件极严，会大量误杀正常公司。
  - 逆向排除器的「盈利波动」用 ROE 标准差 > 30 判定，阈值硬编码、
    未区分行业（周期股天然高波动），会系统性剔除周期行业。
  - 逆向排除器的杠杆排除用 `groupby.last()` 取最后一行，**不保证是 as_of 当期**
    （依赖输入行序），存在前视风险。
  - ROIC、所有者收益、能力圈行业配置均**未实现**，类 docstring 宣称的三层
    只有第一层部分落地。
  - EXCLUDED_INDUSTRIES 为空集，行业排除实际不生效。

【06 维护指引】
  - 新增排除条件 → 追加到 MungerAntiPatternFilter.eligible 的编号步骤，
    并同步更新模块 04 节的阈值清单。
  - 阈值收敛：把逆向排除器的 80 / 30 提升到类常量区（PRM 20-40）。
  - 禁止在此实现硬约束 C1–C7（那是入场券，见 hard_constraints.py）。
"""
from __future__ import annotations

from datetime import date
from typing import Set

from ...registries import FILTER_REGISTRY


class BuffettMungerFilter:
    """巴菲特/芒格质量筛选器。

    核心：ROE > 15% + 营业利润率 > 15% + 排除高杠杆 + 排除盈利波动。
    """

    name = "buffett_munger"
    description = "巴菲特/芒格质量优先筛选器（护城河+能力圈+安全边际）"

    # 巴菲特明确表示「看不懂」的行业。当前留空（A 股语境下科技/航空/壳公司
    # 的界定主观性强），保留可配置位，避免把主观判断硬编码进判定逻辑
    EXCLUDED_INDUSTRIES = {
        # A 股语境：商业模式不清的科技公司、强周期航空、纯壳公司
    }

    # 芒格「什么会杀死这家公司」的排除阈值
    MAX_DEBT_RATIO = 60.0  # 资产负债率 ≤ 60%
    MIN_ROE = 15.0          # ROE ≥ 15%
    MIN_GROSS_MARGIN = 15.0 # 毛利率 ≥ 15%

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回通过巴菲特/芒格质量标准的代码集合；依赖缺失时返回空集。"""
        if self._storage is None:
            return set()
        return self._screen_buffett(as_of)

    def _screen_buffett(self, as_of: date) -> Set[str]:
        """核心质量筛选：活跃证券 → ROE/毛利率/杠杆三重门槛 → 净利润一致性剔除。"""
        candidates: Set[str] = set()

        try:
            # 第 1 步：取当日活跃证券全集
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()
            symbols = set(sec["symbol"].tolist())

            # 第 2 步：财务质量（ROE、毛利率、资产负债率）
            fin_df = self._storage.read_financials(
                list(symbols),
                ["symbol", "report_date", "roe", "gross_margin", "debt_ratio"],
            )
            if fin_df.empty:
                return set()

            # 每只股票取最新一期财报（注意：未按 as_of 截断，见模块 05 节）
            latest = (
                fin_df.sort_values("report_date")
                .groupby("symbol")
                .last()
                .reset_index()
            )

            # 三重阈值同时成立才入选（含边界）
            qual_mask = (
                (latest["roe"] >= self.MIN_ROE)
                & (latest["gross_margin"] >= self.MIN_GROSS_MARGIN)
                & (latest["debt_ratio"] <= self.MAX_DEBT_RATIO)
            )
            candidates = set(latest.loc[qual_mask, "symbol"].tolist())

            # 第 3 步：芒格排除 —— FCF 一致性检查
            # 现状：用「净利润从未为负」替代自由现金流检查（口径不同，见模块 05 节）
            if "net_profit" in fin_df.columns:
                fin_df = fin_df[fin_df["symbol"].isin(candidates)]
                for sym in candidates.copy():
                    sym_fin = fin_df[fin_df["symbol"] == sym]
                    if sym_fin.empty:
                        continue
                    # 任一期净利润为负即剔除（条件极严，会误杀正常公司）
                    neg_count = (sym_fin["net_profit"] < 0).sum()
                    if neg_count > 0:
                        candidates.discard(sym)

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            pass

        return candidates


class MungerAntiPatternFilter:
    """芒格逆向思维排除器。

    独立于正向筛选器运行，提供一组纯排除条件：
    - 高杠杆排除
    - 盈利波动率过高排除
    - FCF长期为负排除
    - 护城河指标趋势性下滑排除
    """

    name = "munger_anti_pattern"
    description = "芒格逆向思维排除器（'什么会杀死这家公司'）"

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回**未触发任何反向模式**的股票（幸存者集合，非被排除集合）。

        注意语义：从全市场活跃股票出发，逐步剔除触犯排除条件的标的，
        最终返回剩下的部分 —— 与「排除器」这个名字的第一直觉相反。
        """
        if self._storage is None:
            return set()

        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()
            symbols = set(sec["symbol"].tolist())

            # 排除 1：高杠杆（资产负债率 > 80%）
            fin_df = self._storage.read_financials(
                list(symbols), ["symbol", "report_date", "debt_ratio"]
            )
            if not fin_df.empty:
                # 已知缺陷：last() 依赖输入行序，不保证是 as_of 当期
                latest = fin_df.groupby("symbol")["debt_ratio"].last()
                high_leverage = set(latest[latest > 80].index)
                symbols -= high_leverage

            # 排除 2：盈利波动过大（ROE 标准差 > 30）
            # 阈值硬编码且未区分行业，周期股会被系统性剔除
            fin_full = self._storage.read_financials(
                list(symbols), ["symbol", "report_date", "roe"]
            )
            if not fin_full.empty:
                roe_stats = fin_full.groupby("symbol")["roe"].agg(["min", "max", "std"])
                volatile = set(roe_stats[roe_stats["std"] > 30].index)
                symbols -= volatile

            return symbols

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            return set()


# 模块级自注册：正向质量筛选 + 逆向排除器（导入即写入注册表）
buffett_munger = BuffettMungerFilter()
munger_anti = MungerAntiPatternFilter()
FILTER_REGISTRY[buffett_munger.name] = buffett_munger
FILTER_REGISTRY[munger_anti.name] = munger_anti