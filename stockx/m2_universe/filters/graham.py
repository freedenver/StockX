"""stockx/m2_universe/filters/graham.py — 格雷厄姆防御型 / NCAV 烟蒂筛选器（M2 股票池 · 哲学家筛选器）

【01 模块定位】
  层归属：M2 股票池层 · 哲学家筛选器（池构建的原子实现）。
  上游依赖：storage（M1 写入门面，提供 read_securities / read_valuation / read_financials）、
        registries.FILTER_REGISTRY（自注册）。
  下游引用：UniverseBuilder.get_universe('graham' / 'graham_ncav')。
  一句话原则：格雷厄姆防御型标准是「可完全规则化」的量化起点。

【02 作用与目的】
  以格雷厄姆《聪明的投资者》的两套标准构建候选池：
  1. 防御型（GrahamDefensiveFilter）：PE ≤ 15、PB ≤ 1.5 或 PE×PB ≤ 22.5，
     流动比率 ≥ 2、长期债务 ≤ 净营运资本、10 年盈利稳定、持续分红；
     并前置排除金融、地产、纯控股壳公司（这三类天然不适用该标准）。
  2. 烟蒂（GrahamNCAVFilter）：NCAV（净流动资产价值）折价策略 ——
     市值 < NCAV × 2/3 时，相当于以清算价值六折买入、固定资产被白送。
     NCAV ≈ 现金100% + 应收账款75% + 存货50% + 其他流动资产25% − 全部负债。

【03 输入 / 输出】
  两个筛选器均实现 eligible(as_of: date) → Set[str]（6 位代码集合）。
  构造参数 storage：传 None 时一律返回空集（依赖缺失即空池，不报错）。
  模块底部自注册到 FILTER_REGISTRY：'graham' / 'graham_ncav'。

【04 关键口径】
  - point-in-time：所有读取都带 as_of，禁止用「最新」数据回填历史截面。
  - PE / PB 双重条件用「且」：pe_mask & pb_mask & pepb_mask，三者必须同时成立。
  - PE、PB 必须 > 0（亏损或负净资产无法用估值锚定，与硬约束 C1 同口径）。
  - NCAV 为**近似代理**：用 bps × (current_ratio − 1) 估算，
    未按科目权重（应收 75% / 存货 50% / 其他 25%）逐项拆分 —— 精度有限。
  - 财报取「每只股票最新一期」（groupby.last），不做年度对齐。
  - 自注册在模块导入时发生：导入本模块即产生副作用（写入注册表）。

【05 限制与已知缺陷】
  - **异常被完全吞掉**：两处 `except Exception: pass` 使任何数据错误都表现为
    「返回空集」，与「确实没有符合标准的股票」无法区分 —— 排障极难。
  - 防御型只实现了 PE / PB / PE×PB 三项；流动比率、长期债务、10 年盈利稳定、
    持续分红、行业排除（EXCLUDED_INDUSTRIES 已定义但仅在行业列存在时生效）
    均**未真正实现**，与类 docstring 宣称的 7 条不一致。
  - 防御型使用「最新一期财报」而非格雷厄姆要求的「过去三年平均盈利」。
  - NCAV 的 debt_ratio 取了但未参与计算（dr 变量赋值后未使用），属死变量；
    circ_mv 为空时回退 total_mv，两者口径不同（流通市值 vs 总市值）混用。
  - NCAV 未做行业排除，金融/地产会混入（与其 docstring 的「前置排除」不符）。
  - 两个筛选器均为**单日截面**判定，无历史稳定性检验。

【06 维护指引】
  - 新增条件 → 在 _screen_* 内追加 mask，并在类 docstring 与 SSM 中登记口径。
  - 禁止把 `except Exception: pass` 扩展为更宽范围的静默 —— 应改为记日志后返回空集。
  - 阈值属「哲学家标准」，可在此文件顶部常量区集中（PRM 20-40），
    但不要与 hard_constraints 的 C1–C7 阈值混淆（那是入场券，不可放宽）。
"""
from __future__ import annotations

from datetime import date
from typing import Set, Optional

from ...registries import FILTER_REGISTRY, register_filter


class GrahamDefensiveFilter:
    """格雷厄姆防御型筛选器。

    硬条件（可完全量化）：
    1. PE(tTM) ≤ 15（基于过去三年平均盈利）
    2. PB ≤ 1.5，或 PE × PB ≤ 22.5
    3. 流动比率 ≥ 2
    4. 长期债务 ≤ 净营运资本
    5. 10 年盈利稳定（EPS 每年 > 0）
    6. 长期持续分红（近 10 年每年分红 > 0）
    7. 排除金融、地产、壳公司行业

    烟蒂标准（NCAV）：
    市值 < NCAV × 2/3
    """

    name = "graham"
    description = "格雷厄姆防御型深度价值筛选器"

    # 不适用格雷厄姆标准的行业：金融/地产的负债结构与流动资产口径天然失真，
    # 综合类多为控股壳公司，三项均前置排除
    EXCLUDED_INDUSTRIES = {
        "银行", "非银金融", "金融", "银行/金融",
        "房地产", "综合",
    }

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回通过格雷厄姆防御型标准的代码集合。

        point-in-time 安全：只使用 as_of 当日或更早可得的数据。
        依赖缺失（storage=None）时返回空集，而不是抛出异常。
        """
        if self._storage is None:
            return set()  # 无 storage = 无结果（依赖 M1）
        return self._screen_graham(as_of)

    def _screen_graham(self, as_of: date) -> Set[str]:
        """核心筛选逻辑：活跃证券 → 行业排除 → PE/PB/PE×PB 三重过滤。"""
        candidates: Set[str] = set()

        try:
            # 第 1 步：取 as_of 当日全部活跃证券（已退市的不在截面内）
            all_sec = self._storage.read_securities(as_of=as_of)
            if all_sec.empty:
                return set()

            # 排除不适用行业（无 industry 列时跳过排除，退化为全市场）
            if "industry" in all_sec.columns:
                valid = all_sec[
                    ~all_sec["industry"].isin(self.EXCLUDED_INDUSTRIES)
                ]
                symbols = set(valid["symbol"].tolist())
            else:
                symbols = set(all_sec["symbol"].tolist())

            if not symbols:
                return set()

            # 第 2 步：估值口径（PE ≤ 15、PB ≤ 1.5、PE×PB ≤ 22.5）
            val_df = self._storage.read_valuation(
                list(symbols), dates=[as_of]
            )
            if val_df.empty:
                return set()

            # 三重条件必须同时成立；PE/PB 先要求 > 0 以剔除亏损与负净资产
            pe_mask = (val_df["pe_ttm"] > 0) & (val_df["pe_ttm"] <= 15)
            pb_mask = (val_df["pb_mrq"] > 0) & (val_df["pb_mrq"] <= 1.5)
            pepb_mask = (val_df["pe_ttm"] * val_df["pb_mrq"] <= 22.5)

            qualified = val_df[pe_mask & pb_mask & pepb_mask]
            candidates = set(qualified["symbol"].tolist())

        except Exception:
            # 已知缺陷：异常被静默吞掉，结果为「空池」，与「无符合标的」不可区分
            pass

        return candidates


class GrahamNCAVFilter:
    """格雷厄姆烟蒂筛选器：NCAV（净流动资产价值）策略。

    市值 < NCAV × 2/3 视为"以清算价值六折买入，固定资产被白送"。
    """

    name = "graham_ncav"
    description = "格雷厄姆 NCAV 烟蒂深度价值筛选器"

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回市值 < NCAV × 2/3 的代码集合（清算价值折价买入）。"""
        if self._storage is None:
            return set()

        candidates: Set[str] = set()
        try:
            # NCAV 需要财报科目：流动资产 − 全部负债。
            # 本实现用 (流动比率 × 总负债 − 总负债) 作为 NCAV 的近似代理，
            # 即 bps × (current_ratio − 1)，精度有限（见模块 05 节）。
            fin_df = self._storage.read_financials(
                list(self._get_active_symbols(as_of)),
                ["symbol", "report_date", "current_ratio", "debt_ratio", "bps"],
                report_dates=None,  # 取最新可得期（注意：非 as_of 对齐）
            )
            if fin_df.empty:
                return set()

            # 每只股票只留最新一期财报
            latest = fin_df.sort_values("report_date").groupby("symbol").last()
            latest = latest[latest["current_ratio"] > 1.0]  # 流动比率 > 1 才有正 NCAV
            latest = latest[latest["bps"] > 0]  # 净资产为正

            sym_list = list(latest.index)
            if not sym_list:
                return set()

            # 与当日市值比对：市值 < NCAV × 2/3 即入选
            val_df = self._storage.read_valuation(sym_list, dates=[as_of])
            if val_df.empty:
                return set()

            for _, row in val_df.iterrows():
                sym = row["symbol"]
                if sym not in latest.index:
                    continue
                bps = latest.loc[sym, "bps"]
                cr = latest.loc[sym, "current_ratio"]
                dr = latest.loc[sym, "debt_ratio"]  # 已知缺陷：取而未用（死变量）
                # 流通市值优先，缺失时回退总市值（口径不同，见模块 05 节）
                circ_mv = row.get("circ_mv") or row.get("total_mv")
                if not circ_mv or circ_mv <= 0:
                    continue

                # NCAV 近似 = bps × (流动比率 − 1)，下限截断到 0
                ncav_approx = bps * max(cr - 1, 0)
                if ncav_approx > 0 and circ_mv < ncav_approx * 2 / 3:
                    candidates.add(sym)

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            pass

        return candidates

    def _get_active_symbols(self, as_of: date) -> Set[str]:
        """取 as_of 当日全部活跃（未退市）代码；读取失败时返回空集。"""
        try:
            sec = self._storage.read_securities(as_of=as_of)
            return set(sec["symbol"].tolist()) if not sec.empty else set()
        except Exception:
            return set()


# 模块级自注册：实例在此创建并写入注册表（导入即生效，属有意的副作用）
graham_defensive = GrahamDefensiveFilter()
graham_ncav = GrahamNCAVFilter()
FILTER_REGISTRY[graham_defensive.name] = graham_defensive
FILTER_REGISTRY[graham_ncav.name] = graham_ncav