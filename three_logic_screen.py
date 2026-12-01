"""three_logic_screen.py — 三套选股逻辑筛选器：深度价值 / 质量成长 / 短线突破

【01 模块定位】
  层归属：应用层（同 `stock_screener_v3.py`），只消费数据层，不改任何数据。
  上游依赖：`stockx.db.connect`（只读连接）。
  下游引用：无（命令行工具）。
  与 `stock_screener_v3.py` 的区别：不做 7 维加权评分，只做**三套硬条件筛选**，
  且每套逻辑强制输出「入场区间 / 止损价 / 目标价 / 风险回报比」四件套，
  让「资金安全优先」成为可执行约束而非口号。

【02 作用与目的】
  三套逻辑对应三种资金属性：
    A 深度价值（求稳，6~24 个月）—— 低估值 + 高股息 + 盈利稳定，赚估值修复的钱；
    B 质量成长（求稳，12~36 个月）—— 高 ROE + 中速增长 + 合理估值，赚业绩增长的钱；
    C 短线突破（激进，1~5 个交易日）—— 平台突破 + 量能确认 + 主力净流入，赚情绪的钱。
  A/B 可重仓（单票 ≤ 10%），C 必须轻仓（单票 ≤ 3%）且持有不超过 5 个交易日。

【03 输入 / 输出】
  CLI：`python three_logic_screen.py [--date YYYY-MM-DD] [--top 8] [--logic A|B|C|all] [--csv PATH]`
  无 `--date` 时自动取 `bars_1d` 最后一个交易日。
  输出：三张榜单（含入场区间/止损/目标/盈亏比）+ 可选 CSV。

【04 关键口径】
  - 价格类（均线/新高/回撤/量比/涨幅）来自 `bars_1d`；
  - 估值分位来自 `valuation` 近 3 年 `pe_ttm>0` 样本，「当前值在历史中的分位」，越低越便宜；
    `total_mv` / `circ_mv` 单位是**亿元**（统一走 `stockx.units`，不在此硬编码）；
  - 股息率 = `stockx.units.dividend_yield_pct(Σcash_div, close)`，即
    「近 365 天 `adj_factors.cash_div` 之和 ÷ 10 ÷ 收盘价 × 100」
    （`cash_div` 是**每 10 股派现**，漏掉 ÷10 会把股息率放大 10 倍）；
    分红年数 = 近 3 年有现金分红的年份数，用于排除「一次性高股息陷阱」；
  - **增速口径（v5.5.7 已修）**：`financials.revenue_growth` 此前因 TTM 静默回退被污染
    （全市场同比中位数曾达 354%），`scripts/build_financials_wide.py` 已修好，
    现在该列恒为「累计同比（YTD YoY）」。但本模块**仍优先用 `profit_forecast` 的
    分析师一致预期**做 B 逻辑的增速/PEG，原因不是口径脏，而是：
    ① 一致预期是「前瞻」增速，与「当前价位是否适合入手」的问题更匹配；
    ② `revenue_growth` 在 2025Q1/H1 仅覆盖约 300 只（库内 2024Q1/H1 原始数据缺口），
       而 `profit_forecast` 覆盖约 680 只且集中于中大市值；
    ③ 若需回退到财报自身增速，请用 `financials.revenue_growth`（累计同比），
       **禁止**混用 `revenue_growth_ttm` 与 `revenue_growth` 做同一条时间序列比较；
  - 现金含量 = 年报「经营活动现金流量净额 / 净利润」，取 `financials_raw` 的 2025-12-31；
  - 资金流 = `fund_flow_daily.main_amount`（东财主力净流入，元）；
  - 解禁压力 = 未来 90 天 `lockup_expiry.unlock_ratio` 最大值（%）；
  - **大盘环境** = 沪深 300 收盘价相对其 20 日均线（`hsgt_flow.hs300`），
    短线逻辑只在指数站上 20 日线时启用，否则空仓。

【05 限制与已知缺陷】
  - 停牌、次新、ST 在 pandas 层粗过滤，`stock_info.is_st` 缺失时以 `name` 含 ST 兜底；
  - `financials` 最新一期覆盖度低于全市场，故取「每只票最新一期」并强制 `>= 2026-06-30`；
  - `profit_forecast` 只覆盖约 680 只（有卖方跟踪的中大市值），B 逻辑因此天然偏向有机构覆盖的票；
  - 止损价是**静态技术位**，不含跳空保护：一字跌停/停牌复牌时静态止损失效，
    实盘须叠加「单笔亏损 ≥ 总资金 2% 无条件清仓」的账户级熔断；
  - 目标价用历史 PE 中位数反推，隐含「估值回中枢」假设，业绩下修时失效；
  - 本模块只负责筛选，不做回测（回测请走 M7 验证层）。

【06 维护指引】
  - 阈值全部集中在顶部常量区（A_* / B_* / C_*），改阈值只改常量；
  - 新增逻辑 → 复制 `screen_x()` 结构并在 `SCREENS` 注册，不改主流程；
  - 若后续要把 B 逻辑的增速换回财报自身口径，请用 `financials.revenue_growth`
    （累计同比，已修）+ `flow_basis='TTM'` 过滤，**必须**先用「同一报告期 / 滞后 4 个季度」
    自算验证与分析师预期的一致性。

"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stockx.db import connect  # noqa: E402
from stockx.units import CASH_DIV_PER_SHARES, YI  # noqa: E402

# ---- v5.6.3 控制台编码兜底 ----
# 第 502 行打印 "⚠️"（含 U+26A0 + U+FE0F 变体选择符）在 stdout 被重定向时
# （后台 run / 管道 / 日志落盘）会抛 UnicodeEncodeError，恰好落在「大盘跌破
# 20 日线 → 短线停手」这条最关键的结论上：崩溃即丢失当日策略定性。
# 同款处置见同步链路的 `sync_kline_tx.py` / `sync_all.py`。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ============================================================================
# 常量区：三套逻辑全部阈值（改阈值只改这里）
# ============================================================================

# --- 全市场公共流动性/风险门槛 ---
MIN_MV_YI = 80.0            # 总市值下限（亿元）：过小流动性差、易被操纵
MIN_AMOUNT20_YI = 1.0       # 20 日均成交额下限（亿元）：保证可进可退
MIN_LIST_DAYS = 365 * 3     # 上市满 3 年，跨过一轮周期，避开次新杀估值
MAX_UNLOCK_90D = 3.0        # 未来 90 天解禁比例上限（%）

# --- A：深度价值（求稳） ---
A_PE_MAX = 18.0
A_PB_MAX = 2.5
A_PE_PCT_MAX = 0.35         # PE 近 3 年分位上限：只在便宜区间买
A_DIV_MIN = 3.5             # 股息率下限（%）：现金回报托底
A_ROE_MIN = 9.0
A_DEBT_MAX = 65.0
A_DD_MIN = 8.0              # 距 250 日高点最小回撤（%）：不追高
A_MA120_FLOOR = 0.98        # 收盘不得低于 120 日线 2% 以上（中期已止跌）
A_DIV_YEARS_MIN = 2         # 近 3 年至少 2 年有现金分红：排除一次性高股息陷阱

# --- B：质量成长（求稳） ---
B_ROE_MIN = 15.0
B_GROSS_MIN = 25.0          # 毛利率下限：定价权
B_DEBT_MAX = 55.0
B_GFWD_MIN = 10.0           # 分析师一致预期 2027 增速下限（%）
B_GFWD_MAX = 80.0           # 上限：超 80% 多为低基数，不可持续
B_PE_MAX = 35.0
B_PEG_MAX = 1.5             # PE_TTM / 前瞻增速（%）上限
B_PE_PCT_MAX = 0.60
B_OCF_NP_MIN = 0.7          # 现金含量：利润必须收到现金
B_TREND_MA120_FLOOR = 0.90  # 收盘不低于 120 日线 10%：中期未深跌
B_TREND_LOW60 = 1.02        # 收盘高于 60 日低点 2%：已从底部抬头
B_DD_MIN, B_DD_MAX = 8.0, 45.0   # 回撤区间：不追高、也不接自由落体
# 无分析师覆盖的第二车道：用「更高 ROE + 更低估值分位」替代增速
B_ALT_ROE_MIN = 18.0
B_ALT_PE_PCT_MAX = 0.30
B_ALT_PE_MAX = 25.0

# --- C：短线突破（快进快出） ---
C_MV_MIN, C_MV_MAX = 50.0, 500.0   # 流通市值区间（亿元）
C_AMOUNT20_MIN = 2.0
C_BREAK_TOL = 0.995         # 收盘 ≥ 前 59 日最高价 × 该系数 视为有效突破
C_PCT_MIN, C_PCT_MAX = 2.5, 9.5    # 当日涨幅区间：过低无动能，接近涨停买不到
C_VOL_RATIO_MIN = 1.3       # 量比下限（当日量 / 前 5 日均量）
C_TURN_MIN, C_TURN_MAX = 2.0, 20.0  # 换手率区间：太低没资金，太高是击鼓传花
C_RET60_MAX = 45.0          # 60 日涨幅上限：避免接最后一棒
C_FLOW5_MIN = 0.0           # 近 5 日主力净流入下限（亿元）
C_REGIME_MA = 20            # 大盘闸门：沪深300 需站上 20 日线

# --- 交易参数 ---
STOP_BUFFER = 0.97          # 支撑位下方 3% 作为止损缓冲（避开插针）
STOP_MIN_GAP_AB = 0.04      # A/B 止损至少距入场 4%：给正常波动留呼吸空间
STOP_MIN_GAP_C = 0.03       # C 止损至少距入场 3%
MIN_RR_AB = 2.0             # A/B 最低风险回报比
MIN_RR_C = 1.5              # C 最低风险回报比


# ============================================================================
# 数据装载：一次 SQL 取全市场截面特征
# ============================================================================

def latest_trade_date(conn) -> str:
    """取 bars_1d 最后一个交易日。"""
    return str(conn.execute("SELECT max(date) FROM bars_1d").fetchone()[0])


def build_features(conn, dt: str) -> pd.DataFrame:
    """构造全市场特征表（一只票一行）。口径见模块 docstring 04 节。"""
    dt_d = datetime.strptime(dt, "%Y-%m-%d")
    d400 = (dt_d - timedelta(days=420)).strftime("%Y-%m-%d")
    d3y = (dt_d - timedelta(days=365 * 3)).strftime("%Y-%m-%d")
    d365 = (dt_d - timedelta(days=365)).strftime("%Y-%m-%d")
    d90 = (dt_d + timedelta(days=90)).strftime("%Y-%m-%d")

    sql_price = f"""
    WITH px AS (
        SELECT symbol, date, close, high, low, volume, amount, turnover_rate, pct_chg,
               row_number() OVER (PARTITION BY symbol ORDER BY date DESC) rn
        FROM bars_1d WHERE date <= '{dt}' AND date >= '{d400}'
    ), agg AS (
        SELECT symbol,
               max(CASE WHEN rn=1 THEN close END) close,
               max(CASE WHEN rn=1 THEN pct_chg END) pct_chg,
               max(CASE WHEN rn=1 THEN turnover_rate END) turn,
               max(CASE WHEN rn=1 THEN volume END) vol,
               max(CASE WHEN rn=1 THEN low END) low,
               avg(close) FILTER (WHERE rn<=20) ma20,
               avg(close) FILTER (WHERE rn<=60) ma60,
               avg(close) FILTER (WHERE rn<=120) ma120,
               avg(close) FILTER (WHERE rn<=250) ma250,
               avg(amount) FILTER (WHERE rn<=20)/{YI} amt20,
               avg(volume) FILTER (WHERE rn BETWEEN 2 AND 6) vol5,
               max(high) FILTER (WHERE rn<=250) high250,
               max(high) FILTER (WHERE rn BETWEEN 2 AND 60) high60,  -- 不含当日，才叫突破
               min(low) FILTER (WHERE rn<=60) low60,
               max(CASE WHEN rn=61 THEN close END) close61,
               count(*) n_bars
        FROM px GROUP BY symbol
    )
    SELECT *,
           CASE WHEN vol5>0 THEN vol/vol5 END vol_ratio,
           CASE WHEN high250>0 THEN (high250-close)/high250*100 END dd250,
           CASE WHEN close61>0 THEN (close/close61-1)*100 END ret60
    FROM agg WHERE n_bars>=120
    """

    sql_val = f"""
    WITH v AS (
        SELECT symbol, date, pe_ttm FROM valuation
        WHERE date <= '{dt}' AND date >= '{d3y}' AND pe_ttm > 0
    ), cv AS (SELECT symbol, pe_ttm cur_pe FROM v WHERE date='{dt}')
    SELECT v.symbol,
           avg(CASE WHEN v.pe_ttm <= cv.cur_pe THEN 1.0 ELSE 0.0 END) pe_pct3y,
           median(v.pe_ttm) pe_med3y,
           count(*) pe_n
    FROM v JOIN cv USING (symbol) GROUP BY 1 HAVING count(*)>=250
    """

    sql_misc = f"""
    SELECT symbol, pe_ttm, pb_mrq, total_mv, circ_mv
    FROM valuation WHERE date='{dt}'
    """

    sql_div = f"""
    WITH d1 AS (
        SELECT symbol, sum(cash_div) div_ps10 FROM adj_factors
        WHERE ex_date >= '{d365}' AND ex_date <= '{dt}' GROUP BY 1
    ), d3 AS (
        SELECT symbol, count(DISTINCT EXTRACT(year FROM ex_date)) div_years3
        FROM adj_factors
        WHERE ex_date >= '{d3y}' AND ex_date <= '{dt}' AND cash_div > 0 GROUP BY 1
    )
    SELECT coalesce(d1.symbol, d3.symbol) symbol,
           -- cash_div 是「每 10 股派现」，先归一到每股（口径见 stockx.units）
           coalesce(d1.div_ps10, 0) / {CASH_DIV_PER_SHARES} div_ps,
           coalesce(d3.div_years3, 0) div_years3
    FROM d1 FULL OUTER JOIN d3 ON d1.symbol = d3.symbol
    """

    sql_fcast = """
    WITH p AS (
        SELECT symbol,
               max(CASE WHEN fiscal_year=2026 THEN eps_avg END) eps26,
               max(CASE WHEN fiscal_year=2027 THEN eps_avg END) eps27
        FROM profit_forecast WHERE fiscal_year IN (2026, 2027) GROUP BY 1
    )
    SELECT symbol, eps26, eps27,
           CASE WHEN eps26>0 AND eps27>0 THEN (eps27/eps26-1)*100 END g_fwd
    FROM p
    """

    sql_fin = """
    WITH f AS (
        SELECT symbol, report_date, roe, net_margin, gross_margin, revenue_growth,
               debt_ratio, current_ratio,
               row_number() OVER (PARTITION BY symbol ORDER BY report_date DESC) rn
        FROM financials
    )
    SELECT symbol, report_date, roe, net_margin, gross_margin, revenue_growth,
           debt_ratio, current_ratio
    FROM f WHERE rn=1 AND report_date >= '2026-06-30'
    """

    sql_cash = """
    SELECT symbol,
           max(CASE WHEN item_code='经营活动产生的现金流量净额' THEN value END) ocf,
           max(CASE WHEN item_code='净利润' THEN value END) np
    FROM financials_raw WHERE report_date='2025-12-31' GROUP BY 1
    """

    sql_flow = f"""
    SELECT symbol,
           sum(main_amount) FILTER (WHERE date >= DATE '{dt}' - INTERVAL 7 DAY)/{YI} flow5,
           sum(main_amount)/{YI} flow20
    FROM fund_flow_daily WHERE date >= DATE '{dt}' - INTERVAL 25 DAY AND date <= '{dt}'
    GROUP BY 1
    """

    sql_unlock = f"""
    SELECT symbol, max(unlock_ratio) unlock90
    FROM lockup_expiry WHERE unlock_date > '{dt}' AND unlock_date <= '{d90}' GROUP BY 1
    """

    sql_info = """
    SELECT s.symbol, s.name, s.industry, s.market, s.list_date, s.status, si.is_st
    FROM securities s LEFT JOIN stock_info si ON si.code = s.symbol
    """

    df = conn.execute(sql_price).df()
    for sql in (sql_misc, sql_val, sql_div, sql_fcast, sql_fin, sql_cash,
                sql_flow, sql_unlock, sql_info):
        df = df.merge(conn.execute(sql).df(), on="symbol", how="left")

    # ---- 派生指标 ----
    df["div_yield"] = df["div_ps"] / df["close"] * 100
    df["eps_ttm"] = df["close"] / df["pe_ttm"]
    df["peg_fwd"] = df["pe_ttm"] / df["g_fwd"]      # PE / 前瞻增速(%)，仅 forecast 覆盖股有值
    df["ocf_np"] = df["ocf"] / df["np"].replace(0, pd.NA)
    list_dt = pd.to_datetime(df["list_date"], errors="coerce")
    df["list_days"] = (pd.Timestamp(dt) - list_dt).dt.days
    df["list_days"] = df["list_days"].fillna(0).astype(int)
    df["st_flag"] = (df["is_st"].fillna(0).astype(float) == 1) | \
                    df["name"].fillna("").str.contains("ST", case=False)
    return df


def base_universe(df: pd.DataFrame) -> pd.DataFrame:
    """公共前置门槛：非 ST、沪深两市、流动性、上市年限、解禁压力、市值。"""
    m = (
        (df["close"] > 0) & (df["pe_ttm"] > 0) & (df["n_bars"] >= 120)
        & (~df["st_flag"])
        & (df["status"].fillna("1") != "0")
        & df["market"].isin(["SH", "SZ"])
        & (df["total_mv"] >= MIN_MV_YI)
        & (df["amt20"] >= MIN_AMOUNT20_YI)
        & (df["list_days"] >= MIN_LIST_DAYS)
        & (df["unlock90"].fillna(0) <= MAX_UNLOCK_90D)
    )
    return df[m].copy()


def market_regime(conn, dt: str) -> dict:
    """沪深300 相对 20 日线的位置，决定短线逻辑是否开闸。"""
    df = conn.execute(f"""
        SELECT date, hs300 FROM hsgt_flow
        WHERE date <= '{dt}' AND hs300 IS NOT NULL
        ORDER BY date DESC LIMIT 40
    """).df().sort_values("date")
    if df.empty:
        return {"hs300": float("nan"), "ma": float("nan"), "regime_ok": False, "ret20": float("nan")}
    close = float(df["hs300"].iloc[-1])
    ma = float(df["hs300"].tail(C_REGIME_MA).mean())
    ret20 = (close / float(df["hs300"].iloc[-1 - C_REGIME_MA]) - 1) * 100 if len(df) > C_REGIME_MA else float("nan")
    return {"hs300": close, "ma": ma, "regime_ok": close > ma, "ret20": ret20}


# ============================================================================
# 价格判断：入场区间 / 止损 / 目标 / 风险回报比
# ============================================================================

def _entry_zone(close: float, anchor: float, gap: float) -> tuple[float, float]:
    """入场区间：现价离技术锚不超过 gap 时按现价买；超过 gap 则等回踩到锚上方 2%~5%。"""
    if close > anchor * (1 + gap):
        return anchor * 1.02, anchor * 1.05
    return close * 0.97, close * 1.01


def price_plan_a(r: pd.Series) -> dict:
    """A 逻辑：120 日线附近分批买；跌破 120 日线 3%（或破 60 日低点）认错。"""
    entry_low, entry_high = _entry_zone(r.close, r.ma120, 0.08)
    stop = min(r.low60, r.ma120 * STOP_BUFFER, entry_high * (1 - STOP_MIN_GAP_AB))
    target = r.eps_ttm * r.pe_med3y          # 估值修复到 3 年中位数
    target2 = r.high250                      # 次目标：前高
    return {
        "entry_low": entry_low, "entry_high": entry_high, "stop": stop,
        "target": target, "target2": target2,
        "rr": (target - entry_high) / max(entry_high - stop, 1e-6),
    }


def price_plan_b(r: pd.Series) -> dict:
    """B 逻辑：回踩 60 日线买；跌破 120 日线 5%（或破 60 日低点）认错。"""
    entry_low, entry_high = _entry_zone(r.close, r.ma60, 0.06)
    stop = min(r.ma120 * 0.95, r.low60, entry_high * (1 - STOP_MIN_GAP_AB))
    target = r.high250
    target2 = r.eps_ttm * min(r.pe_med3y * 1.2, B_PE_MAX)
    return {
        "entry_low": entry_low, "entry_high": entry_high, "stop": stop,
        "target": target, "target2": target2,
        "rr": (target - entry_high) / max(entry_high - stop, 1e-6),
    }


def price_plan_c(r: pd.Series) -> dict:
    """C 逻辑：突破位上方 2% 内买入；跌破突破日最低价离场；+8%/+12% 分批止盈。"""
    entry = r.close
    entry_low, entry_high = r.high60, r.close * 1.02
    stop = max(r.low, r.close * (1 - 0.05))   # 取更近的那个止损
    stop = min(stop, entry * (1 - STOP_MIN_GAP_C))
    return {
        "entry_low": entry_low, "entry_high": entry_high, "stop": stop,
        "target": entry * 1.08, "target2": entry * 1.12,
        "rr": (entry * 1.08 - entry) / max(entry - stop, 1e-6),
    }


# ============================================================================
# 三套逻辑
# ============================================================================

def screen_a(df: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """A 深度价值：低估值 + 高股息（且分红连续）+ 盈利稳定 + 中期止跌 + 不追高。"""
    m = (
        (df["pe_ttm"] > 0) & (df["pe_ttm"] <= A_PE_MAX)
        & (df["pb_mrq"] > 0) & (df["pb_mrq"] <= A_PB_MAX)
        & (df["pe_pct3y"] <= A_PE_PCT_MAX)
        & (df["div_yield"] >= A_DIV_MIN)
        & (df["div_years3"] >= A_DIV_YEARS_MIN)
        & (df["roe"] >= A_ROE_MIN)
        & (df["debt_ratio"] <= A_DEBT_MAX)
        & (df["dd250"] >= A_DD_MIN)
        & (df["close"] >= df["ma120"] * A_MA120_FLOOR)
    )
    out = df[m].copy()
    if out.empty:
        return out
    out = pd.concat([out, out.apply(price_plan_a, axis=1, result_type="expand")], axis=1)
    out = out[out["rr"] >= MIN_RR_AB]
    if out.empty:
        return out
    out["gap_pct"] = (out["entry_high"] / out["close"] - 1) * 100   # 入场区上沿距现价
    # 打分：便宜程度 40% + 股息 30% + 盈利质量 30%
    out["score"] = (
        (1 - out["pe_pct3y"]) * 40
        + out["div_yield"].clip(0, 8) / 8 * 30
        + out["roe"].clip(0, 30) / 30 * 30
    )
    return out.sort_values("score", ascending=False)


def screen_b(df: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """B 质量成长：高 ROE + 前瞻增速（或无覆盖时用低估补偿）+ 现金含量好 + 中期止跌。"""
    fund = (
        (df["roe"] >= B_ROE_MIN)
        & (df["gross_margin"] >= B_GROSS_MIN)
        & (df["debt_ratio"] <= B_DEBT_MAX)
        & (df["pe_ttm"] > 0) & (df["pe_ttm"] <= B_PE_MAX)
        & (df["pe_pct3y"] <= B_PE_PCT_MAX)
        & (df["ocf_np"] >= B_OCF_NP_MIN)
    )
    lane_growth = df["g_fwd"].between(B_GFWD_MIN, B_GFWD_MAX) & (df["peg_fwd"] <= B_PEG_MAX)
    lane_value = (
        df["g_fwd"].isna()
        & (df["roe"] >= B_ALT_ROE_MIN)
        & (df["pe_ttm"] <= B_ALT_PE_MAX)
        & (df["pe_pct3y"] <= B_ALT_PE_PCT_MAX)
    )
    trend = (
        (df["close"] >= df["ma120"] * B_TREND_MA120_FLOOR)
        & (df["close"] >= df["low60"] * B_TREND_LOW60)
        & df["dd250"].between(B_DD_MIN, B_DD_MAX)
    )
    out = df[fund & (lane_growth | lane_value) & trend].copy()
    if out.empty:
        return out
    out["tag"] = out["g_fwd"].notna().map({True: "机构覆盖", False: "低估补偿"})
    out = pd.concat([out, out.apply(price_plan_b, axis=1, result_type="expand")], axis=1)
    out = out[out["rr"] >= MIN_RR_AB]
    if out.empty:
        return out
    out["gap_pct"] = (out["entry_high"] / out["close"] - 1) * 100   # 入场区上沿距现价
    out["score"] = (
        out["roe"].clip(0, 35) / 35 * 40
        + (1 - out["peg_fwd"].fillna(1.0).clip(0, 1.5) / 1.5) * 20
        + out["ocf_np"].clip(0, 1.5) / 1.5 * 20
        + (1 - out["pe_pct3y"]) * 10
        + (out["flow20"].fillna(0) > 0).astype(float) * 10   # 资金面只加分，不做硬门槛
    )
    return out.sort_values("score", ascending=False)


def screen_c(df: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """C 短线突破：60 日新高 + 放量 + 主力净流入 + 不过度透支；大盘破 20 日线则停手。"""
    if not ctx.get("regime_ok", True):
        return df.iloc[0:0]
    m = (
        df["circ_mv"].between(C_MV_MIN, C_MV_MAX)
        & (df["amt20"] >= C_AMOUNT20_MIN)
        & (df["close"] >= df["high60"] * C_BREAK_TOL)
        & (df["pct_chg"].between(C_PCT_MIN, C_PCT_MAX))
        & (df["vol_ratio"] >= C_VOL_RATIO_MIN)
        & (df["turn"].between(C_TURN_MIN, C_TURN_MAX))
        & (df["ret60"] <= C_RET60_MAX)
        & (df["flow5"].fillna(0) > C_FLOW5_MIN)
    )
    out = df[m].copy()
    if out.empty:
        return out
    out = pd.concat([out, out.apply(price_plan_c, axis=1, result_type="expand")], axis=1)
    out = out[out["rr"] >= MIN_RR_C]
    if out.empty:
        return out
    out["score"] = (
        out["vol_ratio"].clip(0, 4) / 4 * 40
        + out["flow5"].clip(0, 3) / 3 * 35
        + (1 - out["ret60"].clip(0, 45) / 45) * 25
    )
    return out.sort_values("score", ascending=False)


# ============================================================================
# X Sequoia-X 技术动量：汇总 TurtleTrade / MaVolume / RpsBreakout / HighTightFlag
# 的等效条件（取并集），适合追踪强势趋势与突破机会。
# ============================================================================

def price_plan_x(r: pd.Series) -> dict:
    """X 价位计划：入场区 ±2%~5%，静止损 5%，目标 +10%/+15%。"""
    entry = r.close
    entry_low = entry * 0.97
    entry_high = entry * 1.01
    stop = min(r.low, entry * (1 - 0.05))
    stop = min(stop, entry_high * (1 - 0.04))
    return {
        "entry_low": entry_low,
        "entry_high": entry_high,
        "stop": stop,
        "target": entry * 1.10,
        "target2": entry * 1.15,
        "rr": (entry * 1.10 - entry_high) / max(entry_high - stop, 1e-6),
    }


def screen_x(df: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """X Sequoia-X 技术动量选股（取并集）。

    等效条件（任一满足即入选）：
    1. 趋势突破（类 TurtleTrade）：接近 60 日新高 + 成交额过亿 + 阳线真涨
    2. 均线金叉放量（类 MaVolume）：多头排列 + vol_ratio ≥ 1.5
    3. RPS 强势（类 RpsBreakout）：60 日涨幅为正 + 接近 250 日高点 + 估值不过贵
    4. 高位整理缩量（类 HighTightFlag）：接近 250 日高点 + vol_ratio < 0.6
    """
    # 1. 趋势突破：接近60日新高 + 成交额过亿 + 阳线真涨（pct_chg>0）
    turtle = (
        (df["close"] >= df["high60"] * 0.995)
        & (df["amt20"] >= 1.0)
        & (df["pct_chg"] > 0)
    )

    # 2. 均线金叉放量：多头排列 + 放量
    ma_vol = (
        (df["close"] > df["ma20"])
        & (df["ma20"] > df["ma60"])
        & (df["vol_ratio"] >= 1.5)
    )

    # 3. RPS 强势：60日涨幅为正 + 接近250日高点 + 估值不过贵
    rps = (
        (df["ret60"] > 0)
        & (df["dd250"] < 20)
        & (df["pe_pct3y"] <= 0.4)
    )

    # 4. 高位整理缩量：接近250日高点 + 缩量
    ht_flag = (
        (df["dd250"] < 15)
        & (df["vol_ratio"] < 0.6)
    )

    m = turtle | ma_vol | rps | ht_flag
    out = df[m].copy()
    if out.empty:
        return out

    out = pd.concat([out, out.apply(price_plan_x, axis=1, result_type="expand")], axis=1)
    out = out[out["rr"] >= MIN_RR_C]
    if out.empty:
        return out

    out["gap_pct"] = (out["entry_high"] / out["close"] - 1) * 100
    out["score"] = (
        out["vol_ratio"].clip(0, 5) / 5 * 30
        + (out["flow5"].fillna(0) > 0).astype(float) * 20
        + (1 - out["dd250"].clip(0, 50) / 50) * 25
        + (1 - out["pe_pct3y"].fillna(1)) * 15
        + (out["turn"].fillna(0) > 0).astype(float) * 10
    )
    return out.sort_values("score", ascending=False)


SCREENS = {
    "A": ("A 深度价值（求稳 · 6~24 个月）", screen_a),
    "B": ("B 质量成长（求稳 · 12~36 个月）", screen_b),
    "C": ("C 短线突破（激进 · 1~5 个交易日）", screen_c),
    "X": ("X Sequoia-X 技术动量（强势突破 / 均线金叉放量 / RPS 强势 / 高位整理）", screen_x),
}


# ============================================================================
# 输出
# ============================================================================

SHOW_COLS = {
    "A": ["name", "industry", "close", "entry_low", "entry_high", "gap_pct", "stop", "target",
          "rr", "pe_ttm", "pe_pct3y", "div_yield", "roe", "dd250", "score"],
    "B": ["name", "industry", "tag", "close", "entry_low", "entry_high", "gap_pct", "stop",
          "target", "rr", "pe_ttm", "peg_fwd", "g_fwd", "roe", "ocf_np", "score"],
    "C": ["name", "industry", "close", "entry_low", "entry_high", "stop", "target",
          "rr", "turn", "vol_ratio", "ret60", "flow5", "circ_mv", "score"],
    "X": ["name", "industry", "close", "entry_low", "entry_high", "stop", "target",
          "rr", "turn", "vol_ratio", "ret60", "flow5", "circ_mv", "score"],
}

POSITION_HINT = {
    "A": "单票≤10%，总仓≤60%，分 2~3 批建仓；跌破止损无条件离场",
    "B": "单票≤10%，总仓≤60%，分 2~3 批建仓；跌破止损无条件离场",
    "C": "单票≤3%，总仓≤20%，持有≤5 个交易日；止盈 +8% 减半、+12% 清仓",
    "X": "单票≤5%，总仓≤30%，分批建仓；跌破止损无条件离场；适合追踪强势趋势与突破机会",
}


def render(tag: str, out: pd.DataFrame, top: int, ctx: dict) -> pd.DataFrame:
    """打印榜单并返回截断后的 DataFrame。"""
    title, _ = SCREENS[tag]
    print(f"\n{'='*104}")
    print(f"{title}   命中 {len(out)} 只，展示前 {min(top, len(out))}")
    print("=" * 104)
    if out.empty:
        if tag == "C" and not ctx.get("regime_ok", True):
            print("⚠️ 沪深300 已跌破 20 日线，短线逻辑今日停手（空仓也是一种仓位）。")
        else:
            print("（无符合条件的标的：宁缺勿滥，不要为了交易而交易）")
        return out
    cols = [c for c in SHOW_COLS[tag] if c in out.columns]
    view = out[cols].head(top).copy()
    for c in view.columns:
        if view[c].dtype.kind == "f":
            view[c] = view[c].round(1 if c == "score" else 2)
    print(view.to_string(index=False))
    print(f"仓位建议：{POSITION_HINT[tag]}")
    return out.head(top)


def main() -> None:
    ap = argparse.ArgumentParser(description="三逻辑选股（价值/成长/短线）+ 止损与目标价")
    ap.add_argument("--date", help="交易日 YYYY-MM-DD，默认最新")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--logic", default="all", choices=["A", "B", "C", "X", "all"])
    ap.add_argument("--csv", help="导出 CSV 路径")
    args = ap.parse_args()

    with connect(read_only=True) as conn:
        dt = args.date or latest_trade_date(conn)
        print(f"基准交易日：{dt}")
        regime = market_regime(conn, dt)
        df = build_features(conn, dt)
    print(f"大盘环境：沪深300 {regime['hs300']:.0f} / 20日线 {regime['ma']:.0f} / "
          f"近20日 {regime['ret20']:+.1f}% → "
          f"{'站上，短线可开闸' if regime['regime_ok'] else '跌破，短线暂停'}")
    print(f"全市场特征表：{len(df)} 只")
    base = base_universe(df)
    print(f"公共门槛后：{len(base)} 只（非ST / 市值≥{MIN_MV_YI}亿 / 20日均额≥{MIN_AMOUNT20_YI}亿 / "
          f"上市≥3年 / 90天解禁≤{MAX_UNLOCK_90D}%）")

    ctx = {"dt": dt, **regime}
    tags = ["A", "B", "C"] if args.logic == "all" else [args.logic]
    results = {}
    for t in tags:
        results[t] = render(t, SCREENS[t][1](base, ctx), args.top, ctx)

    if args.csv:
        frames = []
        for t, out in results.items():
            if out.empty:
                continue
            o = out.copy()
            o.insert(0, "logic", t)
            frames.append(o)
        if frames:
            pd.concat(frames).to_csv(args.csv, index=False, encoding="utf-8-sig")
            print(f"\n已导出：{args.csv}")


if __name__ == "__main__":
    main()
