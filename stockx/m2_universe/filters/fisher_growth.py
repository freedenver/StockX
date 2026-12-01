"""stockx/m2_universe/filters/fisher_growth.py — 费雪成长质量筛选器（M2 股票池 · 哲学家筛选器）

【01 模块定位】
  层归属：M2 股票池层 · 哲学家筛选器（成长质量正向筛选 + 辅助标签集）。
  上游依赖：storage（M1 写入门面：read_securities / read_financials）、
        registries.FILTER_REGISTRY（仅注册筛选器，标签集不注册）。
  下游引用：UniverseBuilder.get_universe('fisher_growth')；标签集供人工复核。
  一句话原则：费雪的精髓是「什么是很少人做得很好的事情」——超额利润来自
  研发/技术护城河 + 管理卓越 + 长期耐心持有，而非低价买入。

【02 作用与目的】
  费雪十五原则在 A 股落地：其中 8 条可量化、7 条需人工复核。
  本模块实现 8 条可量化部分：
    1. 毛利率 ≥ MIN_GROSS_MARGIN（3 年不降未真正校验）
    2. 净利率趋势向上（**未实现**）
    3. ROE ≥ MIN_ROE
    4. 营收 CAGR ≥ MIN_REV_CAGR
    5. 净利润 CAGR ≥ MIN_PROFIT_CAGR
    6. 资产负债率 ≤ MAX_DEBT_RATIO
    7. 经营现金流 / 净利润 ≥ MIN_OCF_NP_RATIO（排除纸面利润）
    8. 研发/营收比同业前 1/3（**未实现**）
  另有 FisherTagSet：给通过筛选的股票打「待人工复核」标签（空实现）。

【03 输入 / 输出】
  FisherGrowthFilter.eligible(as_of) → Set[str]
  FisherTagSet.tag(symbol, as_of) → Dict[str, str]（当前全部返回 'pending_review'）
  FisherTagSet.batch_tag(symbols, as_of) → DataFrame
  构造参数 storage=None 时返回空集。仅 'fisher_growth' 注册为筛选器。

【04 关键口径】
  - 阈值集中在类常量区（MIN_GROSS_MARGIN=30 / MIN_ROE=15 / MIN_REV_CAGR=10 /
    MIN_PROFIT_CAGR=10 / MAX_DEBT_RATIO=50 / MIN_OCF_NP_RATIO=0.80 /
    MIN_EPS_STABILITY=0.70）。
  - 财报序列按 report_date 升序，latest = iloc[-1]、oldest = iloc[0]。
  - CAGR 用「首末值几何平均」近似，n = 样本数 − 1（**不是年数**）：
    若样本为季报，实际得到的是「季度 CAGR」，与「年化」口径不同。
  - 净利润 CAGR 只取正利润样本（profits > 0），会剔除由负转正的改善型公司。
  - 财报样本 < 3 期直接跳过（fail-closed 的样本量门槛）。
  - 只要求「任一条件不满足即 continue」，属 AND 语义。

【05 限制与已知缺陷】
  - **异常被完全吞掉**（`except Exception: pass`）：数据错误与「无符合标的」
    都表现为空集，排障不可区分。
  - 类 docstring 宣称 8 条，实际只落地 6 条（净利率趋势、研发占比未实现）。
  - `dr = latest.get("debt_ratio") or latest.get("debt_ratio")` 是**重复取值**，
    疑似历史笔误（原意可能是 debt_ratio 与另一字段二选一），当前逻辑冗余。
  - read_financials 的列清单里 `"net_profit"` 出现两次（重复列名）。
  - `rev_cagr` / `profit_cagr` 的指数用 1/n，n 为样本数 − 1，未区分报告期频率
    （季报/半年报/年报混用时，CAGR 结果不可比）。
  - MIN_EPS_STABILITY 定义了但**从未使用**（EPS 断崖检查未实现）。
  - NON_QUANTIFIABLE_TAGS 是 defaultdict(list)，作为类属性存在**跨实例共享**隐患
    （虽然当前未被写入）。
  - 财务数据按「每只票的现有序列」计算，未按 as_of 截断，存在前视风险。

【06 维护指引】
  - 新增量化条件 → 在 _screen_fisher 内按编号追加检查，并在类 docstring 同步条数。
  - 补实现「净利率趋势」「研发占比」「EPS 断崖」→ 先确认财务表有对应字段。
  - 禁止把 CAGR 的 n 改成年数而不校验报告期频率，否则会放大成长率。
"""
from __future__ import annotations

from datetime import date
from typing import Set, Dict, List
from collections import defaultdict

import pandas as pd

from ...registries import FILTER_REGISTRY


class FisherGrowthFilter:
    """费雪成长质量筛选器。

    八条可量化核心指标：
    1. 毛利率 ≥ 30% 且 3 年不降
    2. 净利率趋势向上（最近一期 > 3 年前同期）
    3. ROE ≥ 15%
    4. 营收 3 年 CAGR ≥ 10%
    5. 净利润 3 年 CAGR ≥ 10%
    6. 资产负债率 ≤ 50%
    7. 经营现金流/净利润 ≥ 80%（排除纸面利润）
    8. 研发/营收比在同业前 1/3（如果在财务表中可得）
    """

    name = "fisher_growth"
    description = "费雪成长质量筛选器（研发护城河+管理卓越+长期成长）"

    MIN_GROSS_MARGIN = 30.0    # 毛利率 ≥ 30%
    MIN_ROE = 15.0              # ROE ≥ 15%
    MIN_REV_CAGR = 10.0         # 营收 CAGR ≥ 10%
    MIN_PROFIT_CAGR = 10.0      # 净利润 CAGR ≥ 10%
    MAX_DEBT_RATIO = 50.0       # 资产负债率 ≤ 50%
    MIN_OCF_NP_RATIO = 0.80     # OCF/NP ≥ 80%
    MIN_EPS_STABILITY = 0.70    # 任何一期 EPS 不跌破前期 70%

    # 标签：费雪十五条中不可量化的部分
    NON_QUANTIFIABLE_TAGS: Dict[str, List[str]] = defaultdict(list)

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回通过费雪成长质量标准的代码集合；依赖缺失时返回空集。"""
        if self._storage is None:
            return set()
        return self._screen_fisher(as_of)

    def _screen_fisher(self, as_of: date) -> Set[str]:
        """核心筛选：逐票遍历财报序列，六项量化条件全部满足才入选。

        逐票循环（而非向量化）的原因：需要按 report_date 排序后取首末值算 CAGR，
        向量化表达反而更难维护；代价是全市场 O(n) 次 DataFrame 切片。
        """
        candidates: Set[str] = set()

        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()

            symbols = set(sec["symbol"].tolist())
            if not symbols:
                return set()

            fin_df = self._storage.read_financials(
                list(symbols),
                [
                    "symbol", "report_date", "roe", "gross_margin",
                    "net_profit", "revenue", "debt_ratio",
                ],
            )
            if fin_df.empty:
                return set()

            # 营收列优先取 total_revenue，缺失时回退 revenue（两者口径可能不同）
            rev_col = "total_revenue" if "total_revenue" in fin_df.columns else "revenue"

            for sym in symbols:
                # 按报告期升序排列，保证 iloc[-1] 是最新、iloc[0] 是最早
                sym_fin = fin_df[fin_df["symbol"] == sym].sort_values("report_date")
                # 样本 < 3 期直接跳过（fail-closed：样本不足即不通过）
                if sym_fin.empty or len(sym_fin) < 3:
                    continue

                latest = sym_fin.iloc[-1]
                oldest = sym_fin.iloc[0]

                # 条件 1：毛利率门槛
                gm = latest.get("gross_margin")
                if gm is None or gm < self.MIN_GROSS_MARGIN:
                    continue

                # 条件 2（编号沿用类 docstring 第 3 条）：ROE 门槛
                roe = latest.get("roe")
                if roe is None or roe < self.MIN_ROE:
                    continue

                # 条件 3（第 6 条）：资产负债率上限（缺失时视为不约束）
                dr = latest.get("debt_ratio") or latest.get("debt_ratio")
                if dr is not None and dr > self.MAX_DEBT_RATIO:
                    continue

                # 条件 4（第 4 条）：营收 CAGR（n = 样本数 − 1，非年数）
                rev_values = sym_fin[rev_col].dropna() if rev_col in sym_fin.columns else None
                if rev_values is not None and len(rev_values) >= 2:
                    try:
                        n = len(rev_values) - 1
                        rev_cagr = (
                            (rev_values.iloc[-1] / rev_values.iloc[0]) ** (1.0 / n) - 1
                        ) * 100
                        if rev_cagr < self.MIN_REV_CAGR:
                            continue
                    except (ValueError, ZeroDivisionError, TypeError):
                        # 除零/负值/非法类型：无法计算 CAGR 时不做否决（宽松处理）
                        pass

                # 条件 5（第 5 条）：净利润 CAGR，只取正利润样本
                profits = sym_fin["net_profit"].dropna()
                if len(profits) >= 2:
                    profits_clean = profits[profits > 0]
                    if len(profits_clean) >= 2:
                        try:
                            n = len(profits_clean) - 1
                            profit_cagr = (
                                (profits_clean.iloc[-1] / profits_clean.iloc[0]) ** (1.0 / n) - 1
                            ) * 100
                            if profit_cagr < self.MIN_PROFIT_CAGR:
                                continue
                        except (ValueError, ZeroDivisionError, TypeError):
                            pass

                # 条件 6（第 7 条）：经营现金流 / 净利润，识别纸面利润
                if "ocf" in sym_fin.columns:
                    ocf = latest.get("ocf")
                    np_val = latest.get("net_profit")
                    if ocf is not None and np_val is not None and np_val > 0:
                        if abs(ocf / np_val) < self.MIN_OCF_NP_RATIO:
                            continue

                candidates.add(sym)

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            pass

        return candidates


class FisherTagSet:
    """费雪成长标签集：对通过 Fisher 筛选的股票打标签。

    输出不可量化的七条原则标签，供人工复核参考。
    """

    name = "fisher_tags"
    description = "费雪成长质量标签集（不可量化的七条原则标记）"

    TAGS = [
        "management_determination",       # 管理层决心（第 2 条）
        "sales_organization",             # 销售组织（第 4 条）
        "profit_sustainability",          # 利润可持续性（第 6 条）
        "labor_relations",                # 劳资关系（第 7 条）
        "management_depth",               # 管理深度（第 9 条）
        "equity_dilution",                # 股权稀释（第 13 条）
        "management_communication",       # 管理层沟通（第 14 条）
    ]

    def __init__(self, storage=None):
        self._storage = storage

    def tag(self, symbol: str, as_of: date) -> Dict[str, str]:
        """返回单只股票的标签集合。

        空实现：真实打标需要公告/互动易文本挖掘，当前一律返回 'pending_review'，
        即「已知需人工复核、系统未自动判定」。禁止把该结果当作「通过」使用。
        """
        return {tag: "pending_review" for tag in self.TAGS}

    def batch_tag(self, symbols: Set[str], as_of: date) -> pd.DataFrame:
        """批量打标：逐票调用 tag() 后拼成 DataFrame（列 = 标签 + symbol）。"""
        records = []
        for sym in symbols:
            tags = self.tag(sym, as_of)
            tags["symbol"] = sym
            records.append(tags)
        return pd.DataFrame(records)


# 只注册筛选器：标签集是辅助信息，不参与池构建，故不入注册表
fisher_growth = FisherGrowthFilter()
FILTER_REGISTRY[fisher_growth.name] = fisher_growth