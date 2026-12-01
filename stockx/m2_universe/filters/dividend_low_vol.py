"""stockx/m2_universe/filters/dividend_low_vol.py — 红利低估值筛选器（M2 股票池 · 策略适配器）

【01 模块定位】
  层归属：M2 股票池层 · 策略适配器（UniverseFilter 契约 → strategy_screens 实现）。
  上游依赖：stockx/strategy_screens.py 的 screen_dividend（**唯一判定实现**）、
        stockx/db.py 的 connect（只读连接）、registries.FILTER_REGISTRY。
  下游引用：UniverseBuilder.get_universe('dividend_low_vol')。
  一句话原则：股息率是唯一能被真实现金流验证的估值锚。

【02 作用与目的】
  只保留「现金分红可被真实现金流验证、且估值不贵」的标的。
  只取高股息会掉进「一次性大比例分红 / 借债分红 / 周期顶部高分红」的陷阱，
  因此必须叠加分红连续性、利润含金量、ROE 稳定性与杠杆水平四层交叉验证。

  本文件**只做契约适配**（name + eligible(as_of) → Set[symbol]），
  判定逻辑全部在 strategy_screens.screen_dividend —— 遵循 SSM 25-60 口径一致性：
  策略判定只允许在 strategy_screens.py 实现一份，适配层禁止重写判定。

【03 输入 / 输出】
  DividendLowVolFilter.eligible(as_of) → Set[str]
  内部：connect(read_only=True) → screen_dividend(conn, as_of) → 取 h.symbol。
  构造参数 storage 目前**未被使用**（历史遗留，判定走独立连接）。

【04 关键口径】
  入场条件（阈值常量全部在 hard_constraints.py，此处只列条目名）：
    1. 股息率 ≥ DIV_MIN_YIELD_PCT（近 DIV_WINDOW_DAYS 现金分红 / 收盘价）
    2. 最近 DIV_CONTINUITY_YEARS 个完整年度连续现金分红
    3. PE 分位（DIV_PE_QUANTILE_YEARS 年）< DIV_MAX_PE_QUANTILE_PCT，样本 ≥ DIV_MIN_PE_SAMPLES
    4. 最近年报 经营现金流 / 净利润 ≥ DIV_MIN_OCF_TO_NP（利润有现金支撑）
    5. 近 DIV_ROE_YEARS 年 ROE 标准差 < DIV_MAX_ROE_STD_PCT，样本 ≥ DIV_MIN_ROE_SAMPLES
    6. 资产负债率 < DIV_MAX_DEBT_RATIO_PCT（DIV_FINANCE_INDUSTRIES 豁免）
    7. 换手率 < MAX_TURNOVER_PCT，且 0<PE、0<PB
  任一关键字段缺失即不入选（fail-closed，SSM 10-10 / 25-50）。

【05 限制与已知缺陷】
  - `except Exception: return set()` 吞掉全部异常：连接失败、表缺失、判定内部报错
    都表现为「空池」，与「当日确实无符合标的」不可区分 —— 排障困难。
  - 构造参数 storage 完全未使用，形成「看起来可注入依赖、实际走全局连接」的
    隐性不一致：测试中无法用内存库替换。
  - 每次 eligible 都新建只读连接，多池组合（N 个池）会重复建连，无连接复用。
  - 返回 set 丢失命中原因，无法区分「不满足」与「数据缺失」（SSM 00-20 三态）。

【06 维护指引】
  - 修改判定口径 → 只改 strategy_screens.screen_dividend 与 hard_constraints 常量，
    **禁止**在本文件内新增判定分支（SSM 25-60）。
  - 新增策略适配器 → 复制本文件结构（契约薄壳 + 自注册），不要复制判定逻辑。
"""
from __future__ import annotations

from datetime import date
from typing import Set

from ...db import connect
from ...registries import FILTER_REGISTRY
from ...strategy_screens import screen_dividend


class DividendLowVolFilter:
    """红利低估值筛选器。

    入场条件（由 screen_dividend 统一实现）：
      1. 股息率 ≥ DIV_MIN_YIELD_PCT（近 DIV_WINDOW_DAYS 现金分红 / 收盘价）
      2. 最近 DIV_CONTINUITY_YEARS 个完整年度连续现金分红
      3. PE 处 DIV_PE_QUANTILE_YEARS 年分位 < DIV_MAX_PE_QUANTILE_PCT（估值分位不贵）
      4. 最近年报 经营现金流 / 净利润 ≥ DIV_MIN_OCF_TO_NP（利润有现金支撑）
      5. 近 DIV_ROE_YEARS 年 ROE 标准差 < DIV_MAX_ROE_STD_PCT（盈利不忽高忽低）
      6. 资产负债率 < DIV_MAX_DEBT_RATIO_PCT（金融行业豁免）
      7. 换手率 < MAX_TURNOVER_PCT（不追情绪过热）

    任一关键字段缺失即不入选（fail-closed，SSM 10-10）。
    """

    name = "dividend_low_vol"
    description = "红利低估值：股息率达标 + 连续分红 + 低 PE 分位 + 现金流扎实 + 低杠杆"

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回 as_of 时点满足红利/低估值条件的 symbol 集合。

        走只读连接（PRM 20-10），判定全部委托 screen_dividend；
        任何异常都退化为空集（已知缺陷，见模块 05 节）。
        """
        try:
            with connect(read_only=True) as conn:
                hits = screen_dividend(conn, as_of)
        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            return set()
        return {h.symbol for h in hits}


# 模块级自注册（导入即写入注册表）
dividend_low_vol = DividendLowVolFilter()
FILTER_REGISTRY[dividend_low_vol.name] = dividend_low_vol