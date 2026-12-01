"""stockx/strategy_screens.py — M2 策略筛选层：趋势跟随 / 红利低估值 / 可转债双低

【01 模块定位】
  层归属：M2 股票池层的策略归类层，位置在硬约束闸门之后、评分合成之前。
  上游依赖：stockx/db.py（connect）、stockx/hard_constraints.py（共用阈值与 amount_to_yi）。
  下游引用：UniverseFilter 适配层、推荐引擎、_cli() 自检入口。
  唯一性：三条策略的判定逻辑只允许在本文件实现一份；
          适配层与推荐引擎禁止各自重写判定（SSM 25-60）。

【02 作用与目的】
  策略筛选回答「这只标的属于哪一类赚钱逻辑」，只输出候选集与策略分，
  不参与组合权重分配（那是 M5 的职责），也不替代硬约束闸门（闸门是入场券）。
  与闸门的关系（SSM 25-10）：策略只在**已过闸**标的集合内做二次归类与加分；
  禁止用策略命中把未过闸标的拉回候选池。

【03 输入 / 输出】
  输入：conn（DuckDB 只读连接）、trade_date、symbols（可限定范围，None 为全市场）、
        include_cb（是否附带转债榜单）。
  输出：dict[str, list[StrategyHit]]，键为策略名，值为命中列表；
        StrategyHit 携带 symbol / score / 指标明细 / 判定理由文本。
  辅助函数：hits_by_symbol() 反转成按标的聚合；priority_bonus() / strategy_bonus_for()
        把命中折算为综合评分加分。
  副作用：_cli() 会打印统计；判定函数本身只读库、不写库。

【04 三条策略的经济学依据】
  1. 趋势跟随（Stage-2 突破跟随）
     Weinstein 第二阶段 / O'Neil CANSLIM：价格站上 MA200 且 MA200 上行，代表机构
     完成吸筹开始推升。顺势持有的期望收益来自趋势延续，而非均值回归；因此它必须
     与「估值便宜」独立打分，否则会被价值因子系统性压制。
  2. 红利低估值（红利 + 低估值，胜率最高、最省心）
     股息率是唯一能被真实现金流验证的估值锚；只取高股息会掉进「一次性大比例分红 /
     借债分红 / 周期顶部高分红」的陷阱。因此必须叠加四层交叉验证：分红连续性
     （不是偶然派现）、利润含金量（经营现金流要跟得上账面利润）、ROE 稳定性
     （盈利不能忽高忽低）、杠杆可控（低负债才撑得住长期分红），并叠加 PE 历史
     分位（估值不处在自身高位）作为估值锚。
  3. 可转债双低
     价格接近债底提供下行保护，低转股溢价率保留股性向上弹性。双低值
     = 转债价格 + 转股溢价率（百分点），越小越好。
     这是债性资产：禁止与股票池混池打分，禁止参与股票跨维奖金与涨停奖金（SSM 25-70）。

【05 数据依赖（均为本地已有维度）】
  bars_1d          → 均线、动量、量能、换手
  adj_factors      → 现金分红（每 10 股派息口径，需除以 10）
  valuation        → PE / PB 及其历史序列（PE 5 年分位）
  financials_raw   → 归母净利润 / 股东权益（ROE）、经营现金流、资产总计 / 负债合计
  stock_info       → 行业（金融行业豁免资产负债率）
  cb_bond_daily    → 转债价格 / 转股价值 / 转股溢价率（独立榜单专用）

【06 关键口径】
  fail-closed —— 任一关键字段缺失即不入选，不插值、不零填充（SSM 10-10 / 25-50）。
  基准日分离 —— 转债榜单必须单独取 cb_bond_daily 的最新日，禁止沿用股票基准日
               （两表交易日不必同日，SSM 25-71）。
  溢价率自算 —— 转股溢价率按「转债价格 / 转股价值 − 1」本地计算，
               禁止直接采用外部接口给出的溢价率字段（SSM 25-71）。
  历史价不复权 —— 历史日转债价与正股价必须同取不复权收盘；
               前复权价与未复权转股价错配会系统性扭曲转股价值与溢价率（SSM 25-71）。
  加分上限 —— 单条命中加分不超过 STRATEGY_PRIORITY_MAX；
               高优先级策略的加分区间禁止与低优先级重叠（SSM 25-40）。

【07 限制与已知缺陷】
  - screen_all() 的 include_cb 默认值为 True，而 SSM 25-72 要求股票流程必须以
    include_cb=False 调用（转债独立成榜）。CLI 已显式传 False，但默认值仍是隐患：
    新调用方若省略该参数，会把转债混进股票结果。
  - 转股价 / 评级 / 剩余规模取东财元数据的**当前**快照；历史日若发生转股价调整
    （分红送股触发），该日转股价值与溢价率带偏差。此偏差禁止插值或反推修正，
    必须在报告口径说明中标注（SSM 25-71）。
  - 股息率用 adj_factors 的每 10 股派息除以收盘价，隐含假设「最近一次分红可代表
    年度分红水平」；一年多次分红或特别股息的标的会高估或低估。
  - ROE 稳定性以年度标准差衡量，样本年限不足即判缺失淘汰；
    次新股因此几乎不可能入选红利策略，属有意取舍。
  - 策略分是启发式打分，未做样本外验证，不应视为期望收益预测。

【08 维护指引】
  - 改阈值 → 只改本文件常量区或 stockx/hard_constraints.py，并同步 SSM 25 章表与
    docs/CHANGELOG.md。
  - 新增策略 → 必须同时在 screen_all() 注册、在 STRATEGY_PRIORITY_BASE 登记基准分，
    并补边界单测；否则加分口径会错位。
  - 本文件禁止写库、禁止改表结构、禁止做组合权重分配。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Sequence

from .db import connect
from .hard_constraints import (
    MA_LONG,
    MA_SHORT,
    MA200_SLOPE_EPS,
    MAX_TURNOVER_PCT,
    MIN_PE_SAMPLES,
    TURNOVER_HOT_PCT,
    VOL_RATIO_HOT,
    amount_to_yi,
)

# ============================================================================
# 限值常量（唯一来源；文档只登记常量名，不复制数值 —— PRM 20-40）
# ============================================================================

# ---- 趋势跟随 ----
TREND_WINDOW_DAYS = 420          # 取数回看窗口（自然日，约 280 交易日）
TREND_MIN_BARS = 250             # 最少 K 线样本（不足 MA200 判定即判缺失）
TREND_MA_FAST = MA_SHORT         # 短期均线（50）
TREND_MA_SLOW = MA_LONG          # 长期均线（200）
TREND_SLOPE_LOOKBACK = 20        # MA200 斜率比较窗口（交易日）
TREND_SLOPE_FULL_PCT = 3.0       # 斜率满分对应的 MA200 区间升幅（%）
TREND_MOMENTUM_WINDOW = 60       # 动量窗口（交易日）
TREND_MIN_MOMENTUM_PCT = 10.0    # 60 日涨幅下限（%）
TREND_MOMENTUM_FULL_PCT = 30.0   # 动量满分对应涨幅（%）
TREND_RS_WINDOW = 120            # 相对强度窗口（交易日）
TREND_MIN_RS_PCT = 0.0           # 120 日涨幅下限（%）
TREND_RS_FULL_PCT = 30.0         # 相对强度满分对应涨幅（%）
TREND_MAX_DRAWDOWN_PCT = 15.0    # 距窗口内最高收盘的回撤上限（%）
TREND_MAX_VOL_RATIO = VOL_RATIO_HOT   # 量比上限（爆量不追）
TREND_VOL_HEALTHY_LOW = 1.0      # 健康量比下限
TREND_VOL_HEALTHY_HIGH = 3.0     # 健康量比上限
TREND_MIN_AVG_AMOUNT_YI = 1.0    # 20 日均成交额下限（亿元）
TREND_AMOUNT_WINDOW = 20         # 成交额均线窗口
TREND_VOL_BASE_WINDOW = 5        # 量比基准窗口

# ---- 红利低估值（红利 + 低估值；胜率最高、最省心的一类）----
DIV_WINDOW_DAYS = 365            # 股息率统计窗口（自然日）
DIV_MIN_YIELD_PCT = 4.0          # 股息率下限（%）
DIV_YIELD_FULL_PCT = 8.0         # 股息率满分对应值（%）
DIV_CONTINUITY_YEARS = 3         # 连续分红考察的完整年度数
DIV_PE_QUANTILE_YEARS = 5        # PE 分位回看年数
DIV_MAX_PE_QUANTILE_PCT = 30.0   # PE 5 年分位上限（越低越便宜）
DIV_MIN_PE_SAMPLES = MIN_PE_SAMPLES   # 分位样本下限（与硬约束 C4 同口径）
DIV_MIN_OCF_TO_NP = 1.0          # 经营现金流 / 净利润 下限（利润含金量）
DIV_OCF_FULL_RATIO = 2.0         # 现金流质量满分对应比值
DIV_ROE_YEARS = 5                # ROE 稳定性考察年度数
DIV_MIN_ROE_SAMPLES = 5          # ROE 年度样本下限
DIV_MAX_ROE_STD_PCT = 5.0        # ROE 标准差上限（百分点）
DIV_MAX_DEBT_RATIO_PCT = 60.0    # 资产负债率上限（%）
DIV_DEBT_FULL_PCT = 20.0         # 负债率满分对应值（%）
DIV_FINANCE_INDUSTRIES = ("银行", "非银金融", "保险", "证券", "多元金融")
DIV_MIN_PRICE = 0.0              # 价格有效性下限

# ---- 可转债双低 ----
CB_MAX_PRICE = 120.0             # 转债价格上限（元）
CB_MAX_PREMIUM_PCT = 20.0        # 转股溢价率上限（%）
CB_MAX_DOUBLE_LOW = 140.0        # 双低值上限（价格 + 溢价率百分点）
CB_MIN_SCALE_YI = 1.0            # 剩余规模下限（亿元，流动性）
CB_SCALE_FULL_YI = 10.0          # 规模满分对应值（亿元）
CB_RATING_ORDER = {
    "AAA": 7, "AA+": 6, "AA": 5, "AA-": 4, "A+": 3, "A": 2, "A-": 1,
}
CB_MIN_RATING = "A+"             # 评级下限
CB_GOOD_RATING = {"AAA", "AA+"}  # 评级满分档

# ---- 优先级（接入推荐引擎时的加分口径）----
STRATEGY_PRIORITY_BASE = {
    "dividend_low_valuation": 12.0,
    "trend_following": 8.0,
    "momentum": 6.0,
}
STRATEGY_PRIORITY_SCORE_WEIGHT = 0.04
STRATEGY_PRIORITY_MAX = 16.0

STRATEGY_LABELS = {
    "trend_following": "趋势跟随",
    "dividend_low_valuation": "红利低估值",
    "cb_double_low": "可转债双低",
    "momentum": "动量",
}


# ============================================================================
# 结果结构
# ============================================================================

@dataclass
class StrategyHit:
    """单只标的在某条策略上的命中结果。"""

    symbol: str
    strategy: str
    score: float
    name: str = ""
    metrics: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return STRATEGY_LABELS.get(self.strategy, self.strategy)

    def reason_text(self) -> str:
        return " / ".join(self.reasons)


def _clip(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _symbol_pred(symbols: Sequence[str] | None) -> str:
    if not symbols:
        return ""
    clean = [str(s).replace("'", "").strip() for s in symbols if s]
    if not clean:
        return ""
    return " AND symbol IN (" + ", ".join(f"'{s}'" for s in clean) + ")"


# ============================================================================
# 策略一：趋势跟随
# ============================================================================

def screen_trend_following(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> list[StrategyHit]:
    """Stage-2 突破跟随筛选。

    入场条件（全部满足才入选）：
      1. 样本充足：窗口内 K 线 ≥ TREND_MIN_BARS
      2. 趋势结构：收盘价 > MA200，且 MA50 > MA200（多头排列）
      3. 均线上行：MA200 近 TREND_SLOPE_LOOKBACK 日升幅 > MA200_SLOPE_EPS
      4. 动量：近 TREND_MOMENTUM_WINDOW 日涨幅 ≥ TREND_MIN_MOMENTUM_PCT
      5. 相对强度：近 TREND_RS_WINDOW 日涨幅 > TREND_MIN_RS_PCT
      6. 不追高：距窗口最高收盘回撤 ≤ TREND_MAX_DRAWDOWN_PCT
      7. 量能健康：量比 ≤ TREND_MAX_VOL_RATIO，换手 < MAX_TURNOVER_PCT
      8. 流动性：20 日均成交额 > TREND_MIN_AVG_AMOUNT_YI 亿元
    """
    pred = _symbol_pred(symbols)
    rows = conn.execute(
        f"""
        WITH k AS (
            SELECT symbol, "close" AS c, volume AS v, amount AS a,
                   turnover_rate AS t,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {TREND_WINDOW_DAYS} DAY{pred}
        )
        SELECT symbol,
               COUNT(*) AS n,
               MAX(CASE WHEN rn = 1 THEN c END) AS close_now,
               MAX(CASE WHEN rn = 1 THEN t END) AS turnover,
               MAX(CASE WHEN rn = 1 THEN v END) AS vol_now,
               AVG(CASE WHEN rn <= {TREND_MA_FAST} THEN c END) AS ma_fast,
               AVG(CASE WHEN rn <= {TREND_MA_SLOW} THEN c END) AS ma_slow,
               AVG(CASE WHEN rn BETWEEN {TREND_MA_SLOW + 1}
                        AND {TREND_MA_SLOW + TREND_SLOPE_LOOKBACK} THEN c END) AS ma_slow_prev,
               MAX(CASE WHEN rn = {TREND_MOMENTUM_WINDOW + 1} THEN c END) AS c_mom,
               MAX(CASE WHEN rn = {TREND_RS_WINDOW + 1} THEN c END) AS c_rs,
               MAX(CASE WHEN rn <= {TREND_RS_WINDOW} THEN c END) AS high_rs,
               AVG(CASE WHEN rn <= {TREND_AMOUNT_WINDOW} THEN a END) AS amt20,
               COUNT(CASE WHEN rn <= {TREND_AMOUNT_WINDOW} THEN a END) AS n_amt20,
               AVG(CASE WHEN rn BETWEEN 2 AND {TREND_VOL_BASE_WINDOW + 1} THEN v END) AS v_base,
               COUNT(CASE WHEN rn BETWEEN 2 AND {TREND_VOL_BASE_WINDOW + 1} THEN v END) AS n_base
        FROM k
        GROUP BY symbol
        """,
        (trade_date, trade_date),
    ).fetchall()

    hits: list[StrategyHit] = []
    for r in rows:
        (sym, n, close_now, turnover, vol_now,
         ma_fast, ma_slow, ma_slow_prev,
         c_mom, c_rs, high_rs, amt20, n_amt20, v_base, n_base) = r

        if n is None or n < TREND_MIN_BARS:
            continue
        if not close_now or close_now <= DIV_MIN_PRICE:
            continue
        if ma_slow is None or ma_slow_prev is None or ma_fast is None:
            continue
        if not c_mom or not c_rs or not high_rs:
            continue

        slope_pct = (ma_slow / ma_slow_prev - 1) * 100
        mom_pct = (close_now / c_mom - 1) * 100
        rs_pct = (close_now / c_rs - 1) * 100
        drawdown_pct = (close_now / high_rs - 1) * 100
        avg_amount_yi = amount_to_yi(amt20) if (n_amt20 and n_amt20 >= TREND_AMOUNT_WINDOW) else None
        vol_ratio = (vol_now / v_base) if (vol_now and v_base and n_base and v_base > 0) else None

        if close_now <= ma_slow:
            continue
        if ma_fast <= ma_slow:
            continue
        if slope_pct <= MA200_SLOPE_EPS * 100:
            continue
        if mom_pct < TREND_MIN_MOMENTUM_PCT:
            continue
        if rs_pct <= TREND_MIN_RS_PCT:
            continue
        if drawdown_pct < -TREND_MAX_DRAWDOWN_PCT:
            continue
        if turnover is None or turnover >= MAX_TURNOVER_PCT:
            continue
        if vol_ratio is None or vol_ratio > TREND_MAX_VOL_RATIO:
            continue
        if avg_amount_yi is None or avg_amount_yi <= TREND_MIN_AVG_AMOUNT_YI:
            continue

        s_structure = 30.0 if ma_fast > ma_slow else 20.0
        s_slope = _clip(slope_pct / TREND_SLOPE_FULL_PCT) * 20.0
        s_momentum = _clip(mom_pct / TREND_MOMENTUM_FULL_PCT) * 25.0
        s_rs = _clip(rs_pct / TREND_RS_FULL_PCT) * 15.0
        if TREND_VOL_HEALTHY_LOW <= vol_ratio <= TREND_VOL_HEALTHY_HIGH:
            s_volume = 10.0
        elif vol_ratio < TREND_VOL_HEALTHY_LOW:
            s_volume = 7.0
        else:
            s_volume = 4.0
        score = s_structure + s_slope + s_momentum + s_rs + s_volume

        reasons = [
            f"多头排列(收盘{close_now:.2f}>MA{TREND_MA_SLOW}{ma_slow:.2f}, MA{TREND_MA_FAST}>MA{TREND_MA_SLOW})",
            f"MA{TREND_MA_SLOW}近{TREND_SLOPE_LOOKBACK}日上行{slope_pct:+.2f}%",
            f"{TREND_MOMENTUM_WINDOW}日动量{mom_pct:+.1f}%",
            f"{TREND_RS_WINDOW}日相对强度{rs_pct:+.1f}%",
            f"距{TREND_RS_WINDOW}日高点{drawdown_pct:.1f}%",
            f"量比{vol_ratio:.2f}",
        ]
        hits.append(StrategyHit(
            symbol=sym,
            strategy="trend_following",
            score=round(score, 1),
            metrics={
                "close": close_now, "ma_fast": ma_fast, "ma_slow": ma_slow,
                "slope_pct": round(slope_pct, 2), "momentum_pct": round(mom_pct, 2),
                "rs_pct": round(rs_pct, 2), "drawdown_pct": round(drawdown_pct, 2),
                "vol_ratio": round(vol_ratio, 2), "turnover": turnover,
                "avg_amount_yi": round(avg_amount_yi, 2),
            },
            reasons=reasons,
        ))

    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_n] if top_n else hits


# ============================================================================
# 策略二：红利低估值（红利 + 低估值）
# ============================================================================

def screen_dividend(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> list[StrategyHit]:
    """红利低估值筛选：红利 + 低估值（胜率最高、最省心的一类）。

    入场条件（全部满足才入选，任一关键字段缺失即淘汰 —— fail-closed，SSM 10-10）：
      1. 股息率：近 DIV_WINDOW_DAYS 现金分红 / 收盘价 ≥ DIV_MIN_YIELD_PCT
      2. 连续分红：最近 DIV_CONTINUITY_YEARS 个完整年度每年都有现金分红
      3. 估值分位：PE 处 DIV_PE_QUANTILE_YEARS 年分位 < DIV_MAX_PE_QUANTILE_PCT，
         且分位样本 ≥ DIV_MIN_PE_SAMPLES
      4. 利润含金量：最近年报 经营现金流 / 净利润 ≥ DIV_MIN_OCF_TO_NP（净利润须 > 0）
      5. ROE 稳定：近 DIV_ROE_YEARS 个年度 ROE 标准差 < DIV_MAX_ROE_STD_PCT，
         年度样本 ≥ DIV_MIN_ROE_SAMPLES
      6. 杠杆可控：资产负债率 < DIV_MAX_DEBT_RATIO_PCT，金融行业豁免
         （DIV_FINANCE_INDUSTRIES：银行/保险/证券负债率天然高，不能与工商企业同尺）
      7. 不追过热：换手 < MAX_TURNOVER_PCT；估值有效性 0 < PE、0 < PB

    口径说明：
      - adj_factors.cash_div 为「每 10 股派息」，需除以 10 得到每股分红
      - ROE = 归母净利润 / 归母股东权益（期末摊薄）；缺失时退回 净利润 / 所有者权益合计
      - 经营现金流与净利润取最近一个年度报告期（12-31），避免季报季节性失真
    """
    pred = _symbol_pred(symbols)
    ref = date.fromisoformat(str(trade_date)) if isinstance(trade_date, str) else trade_date
    end_year = ref.year - 1
    start_year = end_year - DIV_CONTINUITY_YEARS + 1
    roe_start_year = ref.year - DIV_ROE_YEARS
    ann_items_sql = ", ".join(
        f"'{i}'" for i in (
            "归属于母公司所有者的净利润",
            "归属于母公司的净利润",
            "净利润",
            "归属于母公司股东权益合计",
            "所有者权益(或股东权益)合计",
        )
    )
    rows = conn.execute(
        f"""
        WITH px AS (
            SELECT symbol, "close" AS c, turnover_rate AS t,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {TREND_WINDOW_DAYS} DAY{pred}
        ), cur AS (
            SELECT symbol, c, t FROM px WHERE rn = 1
        ), d12 AS (
            SELECT symbol, SUM(cash_div) AS div12
            FROM adj_factors
            WHERE ex_date <= CAST(? AS DATE)
              AND ex_date >= CAST(? AS DATE) - INTERVAL {DIV_WINDOW_DAYS} DAY
            GROUP BY symbol
        ), cont AS (
            SELECT symbol, COUNT(DISTINCT YEAR(ex_date)) AS years_paid
            FROM adj_factors
            WHERE cash_div > 0
              AND YEAR(ex_date) BETWEEN {start_year} AND {end_year}
            GROUP BY symbol
        ), v AS (
            SELECT symbol, pe_ttm, pb_mrq,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM valuation
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL 90 DAY
        ), vcur AS (
            SELECT symbol, pe_ttm, pb_mrq FROM v WHERE rn = 1
        ), peq AS (
            SELECT h.symbol, COUNT(*) AS npe,
                   AVG(CASE WHEN h.pe_ttm < c.pe_ttm THEN 1.0 ELSE 0.0 END) * 100 AS pe_pct
            FROM valuation h
            JOIN vcur c ON c.symbol = h.symbol
            WHERE h.date <= CAST(? AS DATE)
              AND h.date >= CAST(? AS DATE) - INTERVAL {DIV_PE_QUANTILE_YEARS * 365} DAY
              AND h.pe_ttm > 0
            GROUP BY h.symbol
        ), ann AS (
            SELECT symbol, YEAR(report_date) AS y,
                   MAX(CASE WHEN item_code IN ('归属于母公司所有者的净利润',
                                               '归属于母公司的净利润')
                            THEN value END) AS np_parent,
                   MAX(CASE WHEN item_code = '净利润' THEN value END) AS np_all,
                   MAX(CASE WHEN item_code = '归属于母公司股东权益合计'
                            THEN value END) AS eq_parent,
                   MAX(CASE WHEN item_code = '所有者权益(或股东权益)合计'
                            THEN value END) AS eq_all
            FROM financials_raw
            WHERE MONTH(report_date) = 12 AND DAY(report_date) = 31
              AND report_date <= CAST(? AS DATE)
              AND YEAR(report_date) >= {roe_start_year}
              AND item_code IN ({ann_items_sql})
            GROUP BY symbol, YEAR(report_date)
        ), roe AS (
            SELECT symbol, COUNT(roe) AS n_roe,
                   STDDEV_SAMP(roe) AS roe_std, AVG(roe) AS roe_avg
            FROM (
                SELECT symbol, y,
                       COALESCE(np_parent, np_all) /
                       NULLIF(COALESCE(eq_parent, eq_all), 0) * 100 AS roe
                FROM ann
            )
            WHERE roe IS NOT NULL
            GROUP BY symbol
        ), ann_last AS (
            SELECT symbol, MAX(report_date) AS rd
            FROM financials_raw
            WHERE MONTH(report_date) = 12 AND DAY(report_date) = 31
              AND report_date <= CAST(? AS DATE)
            GROUP BY symbol
        ), cf AS (
            SELECT f.symbol,
                   MAX(CASE WHEN f.item_code = '经营活动产生的现金流量净额'
                            THEN f.value END) AS ocf,
                   MAX(CASE WHEN f.item_code = '净利润' THEN f.value END) AS np
            FROM financials_raw f
            JOIN ann_last a ON a.symbol = f.symbol AND a.rd = f.report_date
            WHERE f.item_code IN ('经营活动产生的现金流量净额', '净利润')
            GROUP BY f.symbol
        ), fin_last AS (
            SELECT symbol, MAX(report_date) AS rd
            FROM financials_raw
            WHERE report_date <= CAST(? AS DATE)
            GROUP BY symbol
        ), bs AS (
            SELECT f.symbol,
                   MAX(CASE WHEN f.item_code = '资产总计' THEN f.value END) AS ta,
                   MAX(CASE WHEN f.item_code = '负债合计' THEN f.value END) AS tl
            FROM financials_raw f
            JOIN fin_last l ON l.symbol = f.symbol AND l.rd = f.report_date
            WHERE f.item_code IN ('资产总计', '负债合计')
            GROUP BY f.symbol
        )
        SELECT cur.symbol, cur.c, cur.t,
               d12.div12, cont.years_paid,
               vcur.pe_ttm, vcur.pb_mrq,
               peq.pe_pct, peq.npe,
               roe.roe_std, roe.roe_avg, roe.n_roe,
               cf.ocf, cf.np,
               bs.ta, bs.tl,
               si.industry
        FROM cur
        LEFT JOIN d12   ON d12.symbol   = cur.symbol
        LEFT JOIN cont  ON cont.symbol  = cur.symbol
        LEFT JOIN vcur  ON vcur.symbol  = cur.symbol
        LEFT JOIN peq   ON peq.symbol   = cur.symbol
        LEFT JOIN roe   ON roe.symbol   = cur.symbol
        LEFT JOIN cf    ON cf.symbol    = cur.symbol
        LEFT JOIN bs    ON bs.symbol    = cur.symbol
        LEFT JOIN stock_info si ON si.code = cur.symbol
        """,
        (trade_date,) * 11,
    ).fetchall()

    hits: list[StrategyHit] = []
    for (sym, close_now, turnover, div12, years_paid, pe, pb,
         pe_pct, npe, roe_std, roe_avg, n_roe, ocf, np_, ta, tl, industry) in rows:
        if not close_now or close_now <= DIV_MIN_PRICE:
            continue
        if turnover is None or turnover >= MAX_TURNOVER_PCT:
            continue
        if div12 is None or div12 <= 0:
            continue
        if years_paid is None or years_paid < DIV_CONTINUITY_YEARS:
            continue
        if pe is None or pb is None or pe <= 0 or pb <= 0:
            continue
        if pe_pct is None or (npe or 0) < DIV_MIN_PE_SAMPLES:
            continue
        if pe_pct >= DIV_MAX_PE_QUANTILE_PCT:
            continue
        if n_roe is None or n_roe < DIV_MIN_ROE_SAMPLES or roe_std is None:
            continue
        if roe_std >= DIV_MAX_ROE_STD_PCT:
            continue
        if ocf is None or np_ is None or np_ <= 0:
            continue
        ocf_np = ocf / np_
        if ocf_np < DIV_MIN_OCF_TO_NP:
            continue

        debt_pct = (tl / ta * 100.0) if (ta and tl and ta > 0) else None
        is_finance = (industry or "") in DIV_FINANCE_INDUSTRIES
        if not is_finance and (debt_pct is None or debt_pct >= DIV_MAX_DEBT_RATIO_PCT):
            continue

        dps = div12 / 10.0
        yield_pct = dps / close_now * 100
        if yield_pct < DIV_MIN_YIELD_PCT:
            continue

        s_yield = _clip(yield_pct / DIV_YIELD_FULL_PCT) * 30.0
        s_val = _clip((DIV_MAX_PE_QUANTILE_PCT - pe_pct) / DIV_MAX_PE_QUANTILE_PCT) * 20.0
        s_roe = _clip((DIV_MAX_ROE_STD_PCT - roe_std) / DIV_MAX_ROE_STD_PCT) * 20.0
        s_cash = _clip(
            (ocf_np - DIV_MIN_OCF_TO_NP) / (DIV_OCF_FULL_RATIO - DIV_MIN_OCF_TO_NP)
        ) * 15.0
        if is_finance:
            s_debt = 15.0
        else:
            s_debt = _clip(
                (DIV_MAX_DEBT_RATIO_PCT - debt_pct) / (DIV_MAX_DEBT_RATIO_PCT - DIV_DEBT_FULL_PCT)
            ) * 15.0
        score = s_yield + s_val + s_roe + s_cash + s_debt

        reasons = [
            f"股息率{yield_pct:.2f}%",
            f"连续{years_paid}年分红",
            f"PE{pe:.1f}处{DIV_PE_QUANTILE_YEARS}年分位{pe_pct:.0f}%",
            f"ROE {DIV_ROE_YEARS}年均{roe_avg:.1f}%/标准差{roe_std:.1f}pct",
            f"经营现金流/净利润{ocf_np:.2f}",
            "负债率(金融豁免)" if is_finance else f"负债率{debt_pct:.0f}%",
        ]
        hits.append(StrategyHit(
            symbol=sym,
            strategy="dividend_low_valuation",
            score=round(score, 1),
            metrics={
                "close": close_now, "div_per_share": round(dps, 4),
                "yield_pct": round(yield_pct, 2), "years_paid": int(years_paid),
                "pe": pe, "pb": pb, "pe_quantile": round(pe_pct, 1),
                "roe_avg": round(roe_avg, 2), "roe_std": round(roe_std, 2),
                "ocf_to_np": round(ocf_np, 2),
                "debt_ratio": round(debt_pct, 1) if debt_pct is not None else None,
                "finance_exempt": is_finance,
            },
            reasons=reasons,
        ))

    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_n] if top_n else hits


# ============================================================================
# 策略三：可转债双低
# ============================================================================

def cb_table_exists(conn) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'cb_bond_daily'"
    ).fetchone()
    return bool(row and row[0])


def _rating_ok(rating: str | None) -> bool:
    if not rating:
        return False
    return CB_RATING_ORDER.get(rating, 0) >= CB_RATING_ORDER.get(CB_MIN_RATING, 0)


def screen_cb_double_low(
    conn,
    trade_date: date | str,
    top_n: int | None = None,
) -> list[StrategyHit]:
    """可转债双低筛选（债性资产，与股票池并列输出）。

    入场条件（全部满足才入选）：
      1. 转债价格 ≤ CB_MAX_PRICE
      2. 转股溢价率 ≤ CB_MAX_PREMIUM_PCT
      3. 双低值 = 价格 + 溢价率 ≤ CB_MAX_DOUBLE_LOW
      4. 剩余规模 ≥ CB_MIN_SCALE_YI（流动性）
      5. 评级 ≥ CB_MIN_RATING（信用风险下限）

    数据缺失（未同步 cb_bond_daily）时返回空列表，不伪造候选。
    """
    if not cb_table_exists(conn):
        return []

    latest = conn.execute(
        "SELECT MAX(date) FROM cb_bond_daily WHERE date <= CAST(? AS DATE)",
        (trade_date,),
    ).fetchone()
    if not latest or latest[0] is None:
        return []

    rows = conn.execute(
        """
        SELECT symbol, name, stock_code, price, conv_value, premium_pct,
               double_low, rating, remain_scale_yi
        FROM cb_bond_daily
        WHERE date = ?
        """,
        (latest[0],),
    ).fetchall()

    hits: list[StrategyHit] = []
    for (sym, name, stock_code, price, conv_value, premium_pct,
         double_low, rating, scale) in rows:
        if price is None or conv_value is None or premium_pct is None:
            continue
        if price <= 0 or conv_value <= 0:
            continue
        if price > CB_MAX_PRICE:
            continue
        if premium_pct > CB_MAX_PREMIUM_PCT:
            continue
        if double_low is None:
            double_low = price + premium_pct
        if double_low > CB_MAX_DOUBLE_LOW:
            continue
        if scale is None or scale < CB_MIN_SCALE_YI:
            continue
        if not _rating_ok(rating):
            continue

        s_price = _clip((CB_MAX_PRICE - price) / CB_MAX_PRICE) * 35.0
        s_prem = _clip((CB_MAX_PREMIUM_PCT - premium_pct) / CB_MAX_PREMIUM_PCT) * 40.0
        s_scale = _clip(scale / CB_SCALE_FULL_YI) * 15.0
        s_rating = 10.0 if rating in CB_GOOD_RATING else 6.0
        score = s_price + s_prem + s_scale + s_rating

        reasons = [
            f"债价{price:.2f}",
            f"转股价值{conv_value:.2f}",
            f"溢价率{premium_pct:.1f}%",
            f"双低{double_low:.1f}",
            f"规模{scale:.1f}亿",
            f"评级{rating}",
        ]
        hits.append(StrategyHit(
            symbol=sym,
            strategy="cb_double_low",
            score=round(score, 1),
            name=name or "",
            metrics={
                "price": price, "conv_value": conv_value,
                "premium_pct": round(premium_pct, 2),
                "double_low": round(double_low, 2),
                "remain_scale_yi": scale, "rating": rating,
                "stock_code": stock_code,
            },
            reasons=reasons,
        ))

    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_n] if top_n else hits


# ============================================================================
# 统一入口与优先级
# ============================================================================

# ============================================================================
# 策略五：动量
# ============================================================================

def screen_momentum(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> list[StrategyHit]:
    """
    动量策略筛选。

    入场条件（全部满足才入选）：
      1. 样本充足：窗口内 K 线 ≥ 60 交易日
      2. 动量：近 60 日涨幅 ≥ 5%

    该策略仅用于演示结构，实际使用时请根据需要调整查询 SQL 与阈值。
    """
    # 确保 trade_date 是 date 对象
    if isinstance(trade_date, str):
        from datetime import date
        trade_date = date.fromisoformat(trade_date)

    # ---- 占位返回，实际请替换为 DuckDB 查询 ----
    return []
    # -----------------------------------------------------
def screen_all(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    include_cb: bool = True,
) -> dict[str, list[StrategyHit]]:
    """跑全部策略，返回 {strategy_name: [StrategyHit, ...]}。"""
    out: dict[str, list[StrategyHit]] = {
        "trend_following": screen_trend_following(conn, trade_date, symbols),
        "dividend_low_valuation": screen_dividend(conn, trade_date, symbols),
        "momentum": screen_momentum(conn, trade_date, symbols),
    }
    out["cb_double_low"] = screen_cb_double_low(conn, trade_date) if include_cb else []
    return out


def hits_by_symbol(results: dict[str, list[StrategyHit]]) -> dict[str, list[StrategyHit]]:
    """把 {strategy: hits} 反转成 {symbol: [hits]}（仅股票策略，转债另列）。"""
    out: dict[str, list[StrategyHit]] = {}
    for strategy, hits in results.items():
        if strategy == "cb_double_low":
            continue
        for h in hits:
            out.setdefault(h.symbol, []).append(h)
    return out


def priority_bonus(hit: StrategyHit) -> float:
    """策略命中折算到综合评分的优先加分（高优先级推荐的口径）。

    加分 = 策略基准分 + 策略分 × 权重，上限 STRATEGY_PRIORITY_MAX。
    多策略同时命中时由调用方累加，但单条不超过上限。
    """
    base = STRATEGY_PRIORITY_BASE.get(hit.strategy, 0.0)
    if base <= 0:
        return 0.0
    return min(STRATEGY_PRIORITY_MAX, base + hit.score * STRATEGY_PRIORITY_SCORE_WEIGHT)


def strategy_bonus_for(hits: Iterable[StrategyHit]) -> float:
    return sum(priority_bonus(h) for h in hits)


def _cli() -> None:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with connect(read_only=True) as conn:
        td = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()[0]
        if not td:
            print("bars_1d 为空，无法运行策略筛选")
            return
        print(f"股票策略基准日: {td}")
        results = screen_all(conn, td, include_cb=False)
        if cb_table_exists(conn):
            cb_td = conn.execute("SELECT MAX(date) FROM cb_bond_daily").fetchone()[0]
            if cb_td:
                print(f"可转债基准日: {cb_td}")
                results["cb_double_low"] = screen_cb_double_low(conn, cb_td)

        for strategy, hits in results.items():
            label = STRATEGY_LABELS.get(strategy, strategy)
            print(f"\n== {label} ({strategy}) 命中 {len(hits)} 只 ==")
            for i, h in enumerate(hits[:10], 1):
                print(f"  {i:>2}. {h.symbol} {h.name:<8} 得分{h.score:>5.1f}  {h.reason_text()}")


if __name__ == "__main__":
    _cli()