"""stockx/m2_universe/filters/trend_follower.py — 趋势跟随筛选器（M2 股票池 · 策略适配器）

【01 模块定位】
  层归属：M2 股票池层 · 策略适配器（UniverseFilter 契约 → strategy_screens 实现）。
  上游依赖：stockx/strategy_screens.py 的 screen_trend_following（**唯一判定实现**）、
        stockx/db.py 的 connect（只读连接）、registries.FILTER_REGISTRY。
  下游引用：UniverseBuilder.get_universe('trend_follower')。
  一句话原则：只保留「价格站上长期均线且长期均线上行」的标的。

【02 作用与目的】
  趋势跟随的收益来源是**趋势延续**，而不是均值回归，因此它必须与「估值便宜」
  独立成池，不能被价值因子系统性压制（SSM 25-20 的经济学依据：Weinstein 第二阶段 /
  CANSLIM —— 机构完成吸筹后推升，期望收益来自趋势延续）。

  本文件**只做契约适配**（name + eligible(as_of) → Set[symbol]），
  判定逻辑全部在 strategy_screens.screen_trend_following —— 遵循 SSM 25-60：
  策略判定只允许实现一份，适配层禁止重写。

【03 输入 / 输出】
  TrendFollowerFilter.eligible(as_of) → Set[str]
  内部：connect(read_only=True) → screen_trend_following(conn, as_of) → 取 h.symbol。
  构造参数 storage 目前**未被使用**（历史遗留，判定走独立连接）。

【04 关键口径】
  入场条件（阈值常量全部在 hard_constraints.py，此处只列条目名）：
    1. K 线样本充足（窗口内 ≥ TREND_MIN_BARS）
    2. 收盘价 > MA_LONG 且 MA_SHORT > MA_LONG（多头排列）
    3. 长期均线近端上行幅度 > TREND_MA_SLOPE_MIN_PCT
    4. 中期动量 ≥ TREND_MIN_MOMENTUM_PCT
    5. 相对强度 > TREND_MIN_RS_PCT
    6. 距窗口高点回撤 ≤ TREND_MAX_DRAWDOWN_PCT（不追高）
    7. 量比落在健康区间 / 换手 < MAX_TURNOVER_PCT
    8. 日均成交额 > TREND_MIN_AVG_AMOUNT_YI
  任一关键字段缺失即不入选（fail-closed，SSM 10-10 / 25-50）。

【05 限制与已知缺陷】
  - `except Exception: return set()` 吞掉全部异常：连接失败、表缺失、判定内部报错
    都表现为「空池」，与「当日确实无符合标的」不可区分。
  - 构造参数 storage 完全未使用，测试中无法用内存库替换（依赖全局连接）。
  - 每次 eligible 新建只读连接，多池组合时重复建连。
  - 返回 set 丢失命中原因与缺失明细（SSM 00-20 三态判定无法在适配层还原）。

【06 维护指引】
  - 修改判定口径 → 只改 strategy_screens.screen_trend_following 与 hard_constraints 常量，
    **禁止**在本文件内新增判定分支（SSM 25-60）。
  - 新增策略适配器 → 复制本文件结构（契约薄壳 + 自注册），不要复制判定逻辑。
"""
from __future__ import annotations

from datetime import date
from typing import Set

from ...db import connect
from ...registries import FILTER_REGISTRY
from ...strategy_screens import screen_trend_following


class TrendFollowerFilter:
    """趋势跟随筛选器。

    入场条件（由 screen_trend_following 统一实现）：
      1. K 线样本充足（窗口内 ≥ TREND_MIN_BARS）
      2. 收盘价 > MA200 且 MA50 > MA200（多头排列）
      3. MA200 近端上行幅度 > MA200_SLOPE_EPS
      4. 中期动量 ≥ TREND_MIN_MOMENTUM_PCT
      5. 相对强度 > TREND_MIN_RS_PCT
      6. 距窗口高点回撤 ≤ TREND_MAX_DRAWDOWN_PCT
      7. 量比 ≤ TREND_MAX_VOL_RATIO，换手 < MAX_TURNOVER_PCT
      8. 20 日均成交额 > TREND_MIN_AVG_AMOUNT_YI

    任一关键字段缺失即不入选（fail-closed，SSM 10-10）。
    """

    name = "trend_follower"
    description = "趋势跟随：MA200 上行 + 多头排列 + 动量与量能健康"

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """返回 as_of 时点满足趋势跟随条件的 symbol 集合。

        走只读连接（PRM 20-10），判定全部委托 screen_trend_following；
        任何异常都退化为空集（已知缺陷，见模块 05 节）。
        """
        try:
            with connect(read_only=True) as conn:
                hits = screen_trend_following(conn, as_of)
        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            return set()
        return {h.symbol for h in hits}


# 模块级自注册（导入即写入注册表）
trend_follower = TrendFollowerFilter()
FILTER_REGISTRY[trend_follower.name] = trend_follower