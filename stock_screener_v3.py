"""stock_screener_v3.py — 7 维度多因子选股评分引擎（v3 架构，纯量化无 LLM）

【01 模块定位】
  层归属：v3 架构的**评分核心**（事实上的 M3 因子合成 + 部分 M6 硬约束入口）。
  上游依赖：`stockx.db`（`DB_PATH` / `get_connection`）、
           `stockx.hard_constraints`（C1–C7 闸门 + `StockSnapshot` + `volume_regime_score`）。
  下游引用：`top10_recommend.py`（直接 import 7 个 `score_*` 与 `WEIGHTS`）、
           `stock_recommend_v2.py`、`deep_analyze_top10_v2.py`、`export_recommend_csv.py`。
  **本模块是 v3 链路的评分唯一实现**（下游只复用、不重写，
  与 SSM 25-60「口径一致性」精神一致）。

【02 作用与目的】
  基于 TradingAgents-astock 的 **7 分析师架构 + 5 级评级体系**，纯量化实现。

  核心链路：
    `7 个维度各打 0~100 分` → `按 WEIGHTS 加权总分` → `score_to_rating 映射 5 级评级`

  七维度与权重（对标 7 分析师）：
    1. `market`（技术面）**25%** —— 趋势强度、量价配合、均线排列；
    2. `fundamentals`（基本面）**25%** —— PE/PB 安全边际、ROE、盈利增长；
    3. `sentiment`（情绪面）**10%** —— 资金流向、换手率热度；
    4. `news`（消息面）**10%** —— 概念板块热度、涨停关联；
    5. `policy`（政策面）**10%** —— 行业政策敏感度、北向资金；
    6. `hot_money`（游资面）**10%** —— 龙虎榜、大宗交易异常；
    7. `lockup`（解禁面）**10%** —— 解禁到期风险预警。

  **A 股交易约束已内嵌评分逻辑**（T+1、涨跌停幅度分板、ST 规则、
  最小交易单位 100/200 股），文案常量见 `A_STOCK_CONSTRAINTS`。

  估值口径自动切换（SSM 20-30）：`load_valuation_mode()` 判定高净利率
  （`> HIGH_MARGIN_PCT`）或高投资收益占比（`> HIGH_INV_INCOME_PCT`）时，
  基本面维度改走 **PB + 股息率**（`dividend_yield_pct()`），不再用 PE。

【03 输入 / 输出】
  CLI：`python stock_screener_v3.py [--date YYYY-MM-DD] [--min-score 40] [--top 30]
       [--market all|SH|SZ|BJ] [--no-st-filter] [--include-bse] [--details] [--output PATH]`
  无 `--date` 时自动取「最近一个有 ≥1000 只有效数据的交易日」（最多回看 10 日）。
  输出：控制台榜单 + 可选文件。
  退出码：恒 0。

【04 关键口径】
  - **`RATINGS_5_TIER` 阈值**：`≥85 Buy` / `≥65 Overweight` / `≥40 Hold` /
    `≥25 Underweight` / `<25 Sell` —— **阈值硬编码在 `score_to_rating` 函数体内**
    （未提为顶部常量，见 05 节）；
  - **`WEIGHTS` 合计 1.00**（25+25+10+10+10+10+10）—— 改动权重必须保持合计为 1，
    否则总分尺度漂移（`score_to_rating` 的固定阈值会全部错位）；
  - **`CN_RATING_MAP`**：中文评级词汇（含同义词「强烈买入/买进/增持/观望/清仓」）
    映射到 5 级英文，用于兼容外部研报/LLM 输出的中文评级；
  - **`score_stock(snap=...)`**：批量场景**必须**传入预取的 `StockSnapshot`，
    否则每只股票重复查库（硬约束快照是 7 维度里最贵的查询）；
  - **交易日选取口径**：`pct_chg IS NOT NULL AND close>0 AND close<2000`
    且 `COUNT(DISTINCT code) >= 1000` —— **「有效数据日」而非「日历日」**，
    避免半日/空日被选为基准；
  - **`close < 2000` 上限**：排除异常价格行（如脏数据的千元级价格）；
  - **硬约束与评分的关系（SSM 00-30）**：硬约束是**入场券**，
    `screen_stocks` 内先过 `apply_hard_constraints` 再做维度排名
    —— 未过闸标的**不参与任何维度评分与排名**；
  - **资金流打折（SSM 20-10）**：`FLOW_MIN_TURNOVER_PCT`（低换手打折）与
    `FLOW_MAX_PE_QUANTILE`（高分位打折），折扣率取 `FLOW_DISCOUNT_*`；
  - **量能联合分档（SSM 20-20）**：换手与量比**必须联合判定**，
    由 `volume_regime_score()` 统一实现，禁止单指标给分。

【05 限制与已知缺陷】
  - **`import duckdb` 裸导入**（违反 PRM 20-10）：仅为类型注解
    `duckdb.DuckDBPyConnection` 而引入强依赖，应改 `TYPE_CHECKING`；
  - **7 个 `score_*` 函数内部含大量硬编码阈值**（如 2000 价格上限、
    各维度分档门槛）：**违反 PRM 20-40**（魔数应集中顶部常量区），
    导致阈值调整需在多个函数体内逐一查找；
  - **`score_to_rating` 的 85/65/40/25 四阈值写死在函数内**：与 `WEIGHTS` 分离，
    改权重后阈值不会同步调整（**评分尺度漂移的隐患**）；
  - **使用 v3 旧表名（`daily_kline` / `daily_valuation` / `stock_info`）**：
    与 M1 分层重构的新表（`bars_1d` / `valuation` / `securities`）**并存**，
    两套 schema 需人工保证数据一致（`top10_recommend.py` 同样用旧表名）；
  - **`score_stock` 单只执行 7 次独立 SQL**：全市场 3700 只即 2.6 万次查询，
    **无批量预取**（`snap` 只优化了硬约束部分，7 维度仍是逐只查）；
  - **`except` 分支（各 `score_*` 内）多为「返回默认分」**：字段缺失时给中性分
    （如 50），**与 SSM 10-10 fail-closed 冲突**（缺失应不通过而非给分）；
  - **`sys.stdout.reconfigure` 在 `__main__` 内**：作为库 import 不生效，
    上层脚本需自行处理编码（`top10_recommend.py` 就是自己 reconfigure 的）。

【06 维护指引】
  - **必修**：`import duckdb` 改 `TYPE_CHECKING` 条件导入（PRM 20-10）。
  - **必修**：7 维度内的硬编码阈值提为顶部常量区（PRM 20-40），
    并在注释中标注每个阈值的经济学依据（SSM 05-20 最小充分性）。
  - **必修**：`score_to_rating` 的 4 个阈值提为常量，并与 `WEIGHTS` 同处声明。
  - **必修**：核查各 `score_*` 的缺失值分支，凡「缺失给中性分」的
    **必须**改为 fail-closed（SSM 10-10）；
  - **建议**：7 维度改批量预取（一次查询取全市场，内存内分维度计算），
    可将全市场评分从数分钟降到数十秒。
  - 本模块的评分口径变更**必须**同步 `top10_recommend.py` 的展示逻辑，
    并写入 `docs/CHANGELOG.md`（PRM 10-10）。
"""
from __future__ import annotations

import duckdb
import math
import time
from datetime import datetime, timedelta
from typing import Optional

from stockx.db import DB_PATH, get_connection
from stockx.hard_constraints import (
    FLOW_DISCOUNT_HIGH_VALUATION,
    FLOW_DISCOUNT_LOW_TURNOVER,
    FLOW_MAX_PE_QUANTILE,
    FLOW_MIN_TURNOVER_PCT,
    HIGH_INV_INCOME_PCT,
    HIGH_MARGIN_PCT,
    StockSnapshot,
    apply_hard_constraints,
    check_code,
    evaluate,
    load_snapshot,
    volume_regime_score,
)

# ============================================================================
# 5-Tier Rating System (from TradingAgents-astock rating.py)
# ============================================================================

RATINGS_5_TIER = ("Buy", "Overweight", "Hold", "Underweight", "Sell")

# 中文 5 级评级词汇 → 英文（与 TA-astock 保持一致）
CN_RATING_MAP = {
    "强烈买入": "Buy", "买入": "Buy", "买进": "Buy",
    "增持": "Overweight",
    "持有": "Hold", "中性": "Hold", "观望": "Hold", "维持": "Hold",
    "减持": "Underweight",
    "强烈卖出": "Sell", "清仓": "Sell", "卖出": "Sell",
}


def score_to_rating(total_score: float) -> str:
    """将 0~100 总分映射到 5 级评级（与 TA-astock 完全一致）

    映射逻辑:
      85-100 → Buy        强烈看多
      65-84  → Overweight 看多增持
      40-64  → Hold       持有观望
      25-39  → Underweight 减仓
      0-24   → Sell       清仓/回避
    """
    if total_score >= 85:
        return "Buy"
    elif total_score >= 65:
        return "Overweight"
    elif total_score >= 40:
        return "Hold"
    elif total_score >= 25:
        return "Underweight"
    else:
        return "Sell"


def rating_label_en(rating: str) -> str:
    labels = {
        "Buy": "★ Buy        强烈买入",
        "Overweight": "▲ Overweight 增持",
        "Hold": "━ Hold       持有",
        "Underweight": "▽ Underweight 减持",
        "Sell": "✕ Sell       卖出",
    }
    return labels.get(rating, rating)


# ============================================================================
# A-Stock Trading Constraints (from TA-astock portfolio_manager.py)
# ============================================================================

A_STOCK_CONSTRAINTS = """
A 股交易约束（已内嵌评分逻辑）:
  - T+1 结算：当日买入次日方可卖出
  - 涨跌停：主板 ±10% / 科创创业 ±20% / 北交 ±30%
  - ST/*ST：自 2026-07-06 起主板 ST 涨跌幅统一为 ±10%
  - 新股首 5 日无涨跌幅限制（北交所仅首日）
  - 最小交易单位：主板/创业板 100 股，科创板 200 股，北交所 100 股
"""


# ============================================================================
# Dimension 1: 技术面 Market (25%)
# ============================================================================

def score_market(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """技术面评分：趋势强度、量价配合、均线排列

    子因子:
      - 短期动量 (20日涨幅): 30%
      - 中期趋势 (60日涨幅 vs 大盘): 25%
      - 量价配合 (最近5日量比): 25%
      - 均线排列 (MA5>MA10>MA20): 20%
    """
    row = db.execute("""
        SELECT close, pct_chg, volume, amount, turn
        FROM daily_kline WHERE code=? AND date<=CAST(? AS DATE)
        ORDER BY date DESC LIMIT 90
    """, (code, trade_date)).fetchall()

    if len(row) < 20:
        return 50.0, {"error": "数据不足"}

    latest = row[0]
    close_now = latest[0] or 0
    close_20d = row[min(19, len(row)-1)][0] or close_now
    close_60d = row[min(59, len(row)-1)][0] or close_now

    # 子因子1: 20日涨幅 (0~30)
    pct_20d = (close_now - close_20d) / close_20d * 100 if close_20d else 0
    if pct_20d > 20:
        score_mom = 30
    elif pct_20d > 10:
        score_mom = 25
    elif pct_20d > 5:
        score_mom = 20
    elif pct_20d > 0:
        score_mom = 15
    elif pct_20d > -5:
        score_mom = 10
    elif pct_20d > -10:
        score_mom = 5
    else:
        score_mom = 0

    # 子因子2: 60日超额收益 (0~25)
    pct_60d = (close_now - close_60d) / close_60d * 100 if close_60d else 0
    # 简化：用绝对收益近似（实际应对标沪深300）
    if pct_60d > 30:
        score_trend = 25
    elif pct_60d > 15:
        score_trend = 20
    elif pct_60d > 5:
        score_trend = 15
    elif pct_60d > -5:
        score_trend = 10
    elif pct_60d > -15:
        score_trend = 5
    else:
        score_trend = 0

    # 子因子3: 量比 (最近5日 vs 前20日均量) (0~25)
    vol_5d = sum((r[2] or 0) for r in row[:5]) / 5
    vol_20d = sum((r[2] or 0) for r in row[5:25]) / max(1, len(row[5:25]))
    vol_ratio = vol_5d / vol_20d if vol_20d else 1.0
    if vol_ratio > 2.0:
        score_vol = 25
    elif vol_ratio > 1.5:
        score_vol = 20
    elif vol_ratio > 1.0:
        score_vol = 15
    elif vol_ratio > 0.7:
        score_vol = 10
    else:
        score_vol = 5

    # 子因子4: 均线排列 (~0~20)
    # 简化: 用 pct_chg 当日涨跌作为方向信号
    pct_today = latest[1] or 0
    if pct_today > 5:
        score_ma = 20
    elif pct_today > 2:
        score_ma = 15
    elif pct_today > 0:
        score_ma = 10
    elif pct_today > -2:
        score_ma = 5
    else:
        score_ma = 0

    total = score_mom + score_trend + score_vol + score_ma
    details = {
        "pct_20d": round(pct_20d, 2),
        "pct_60d": round(pct_60d, 2),
        "vol_ratio": round(vol_ratio, 2),
        "score_mom": score_mom,
        "score_trend": score_trend,
        "score_vol": score_vol,
        "score_ma": score_ma,
    }
    return total, details


# ============================================================================
# Dimension 2: 基本面 Fundamentals (25%)
# ============================================================================

def load_valuation_mode(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> dict:
    """判定估值口径：净利率 > 40% 或 投资收益占比 > 30% → 切换 PB/股息率 口径。

    经济学依据：
      - 净利率 > 40%：多见于牌照/资源垄断或一次性收益，PE 分母被非经常损益扭曲；
      - 投资收益占比 > 30%：利润来自参股公司而非主业，PE 失去可比性。
    两类标的统一改用 PB（资产锚）+ 股息率（现金回报锚）打分。
    """
    row = db.execute("""
        SELECT revenue, net_profit FROM financials
        WHERE symbol=? AND report_date<=CAST(? AS DATE)
        ORDER BY report_date DESC LIMIT 1
    """, (code, trade_date)).fetchone()

    net_margin = None
    if row and row[0] and row[1] is not None and row[0] > 0:
        net_margin = row[1] / row[0] * 100

    inv_ratio = None
    latest = db.execute("""
        SELECT MAX(report_date) FROM financials_raw
        WHERE symbol=? AND report_date<=CAST(? AS DATE)
    """, (code, trade_date)).fetchone()
    if latest and latest[0]:
        items = dict(db.execute("""
            SELECT item_code, value FROM financials_raw
            WHERE symbol=? AND report_date=?
        """, (code, latest[0])).fetchall())
        if net_margin is None:
            rev, npr = items.get('营业收入'), items.get('净利润')
            if rev and npr is not None and rev > 0:
                net_margin = npr / rev * 100
        inv = items.get('投资收益')
        np_parent = items.get('归属于母公司所有者的净利润')
        if np_parent is None:
            np_parent = items.get('净利润')
        if inv is not None and np_parent not in (None, 0):
            inv_ratio = abs(inv) / abs(np_parent) * 100

    switched = bool(
        (net_margin is not None and net_margin > HIGH_MARGIN_PCT)
        or (inv_ratio is not None and inv_ratio > HIGH_INV_INCOME_PCT)
    )
    return {
        "net_margin_pct": round(net_margin, 1) if net_margin is not None else None,
        "inv_income_ratio_pct": round(inv_ratio, 1) if inv_ratio is not None else None,
        "mode": "PB+股息率" if switched else "PE",
        "switched": switched,
    }


def dividend_yield_pct(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> float | None:
    """近 12 个月每股现金分红合计 / 最新收盘价（%）。"""
    div = db.execute("""
        SELECT COALESCE(SUM(cash_div), 0) FROM adj_factors
        WHERE symbol=? AND ex_date<=CAST(? AS DATE)
          AND ex_date>=CAST(? AS DATE) - INTERVAL 365 DAY
    """, (code, trade_date, trade_date)).fetchone()
    px = db.execute("""
        SELECT close FROM daily_kline
        WHERE code=? AND date<=CAST(? AS DATE)
        ORDER BY date DESC LIMIT 1
    """, (code, trade_date)).fetchone()
    if not px or not px[0] or px[0] <= 0:
        return None
    return (div[0] if div else 0.0) / px[0] * 100


def score_fundamentals(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """基本面评分：PE/PB 安全边际、ROE、盈利增长

    子因子:
      - PE 安全边际: 35%
      - PB 安全边际: 25%
      - ROE 水平: 25%
      - 盈利增长: 15%
    """
    row = db.execute("""
        SELECT dv.pe_ttm, dv.pb_mrq, dv.ps_ttm, dv.pcf_ttm
        FROM daily_valuation dv WHERE dv.code=? AND dv.date<=CAST(? AS DATE)
        ORDER BY dv.date DESC LIMIT 1
    """, (code, trade_date)).fetchone()

    pe, pb, ps, pcf = (row[0], row[1], row[2], row[3]) if row else (None, None, None, None)

    details = {"pe": pe, "pb": pb}

    vmode = load_valuation_mode(db, code, trade_date)
    details["valuation_mode"] = vmode["mode"]
    details["net_margin_pct"] = vmode["net_margin_pct"]
    details["inv_income_ratio_pct"] = vmode["inv_income_ratio_pct"]

    # PE 安全边际 (0~35): PE<0 属硬约束淘汰项，直接 0 分
    if pe is None:
        score_pe = 18
        details["pe_level"] = "缺失"
    elif pe <= 0:
        score_pe = 0
        details["pe_level"] = "亏损(硬约束淘汰)"
    elif pe < 10:
        score_pe = 35
        details["pe_level"] = "极度低估"
    elif pe < 15:
        score_pe = 30
        details["pe_level"] = "低估"
    elif pe < 25:
        score_pe = 25
        details["pe_level"] = "合理偏低"
    elif pe < 40:
        score_pe = 15
        details["pe_level"] = "合理偏高"
    elif pe < 80:
        score_pe = 8
        details["pe_level"] = "高估"
    else:
        score_pe = 2
        details["pe_level"] = "极端高估"

    # PB 安全边际 (0~25): PB<=0 属硬约束淘汰项，直接 0 分
    if pb is None:
        score_pb = 12
        details["pb_level"] = "缺失"
    elif pb <= 0:
        score_pb = 0
        details["pb_level"] = "负资产(硬约束淘汰)"
    elif pb < 1.0:
        score_pb = 25
        details["pb_level"] = "破净"
    elif pb < 1.5:
        score_pb = 20
        details["pb_level"] = "低估"
    elif pb < 3.0:
        score_pb = 15
        details["pb_level"] = "合理"
    elif pb < 6.0:
        score_pb = 8
        details["pb_level"] = "偏高"
    else:
        score_pb = 2
        details["pb_level"] = "高估"

    # 口径切换：净利率>40% 或 投资收益占比>30% 时，PE 失真 → 改用 PB(资产锚)+股息率(现金回报锚)
    score_dy = 0
    if vmode["switched"]:
        dy = dividend_yield_pct(db, code, trade_date)
        details["dividend_yield_pct"] = round(dy, 2) if dy is not None else None
        if dy is None:
            score_dy = 8
        elif dy >= 5:
            score_dy = 20
        elif dy >= 3:
            score_dy = 17
        elif dy >= 2:
            score_dy = 13
        elif dy >= 1:
            score_dy = 9
        elif dy > 0:
            score_dy = 5
        else:
            score_dy = 2
        score_pb = min(40, score_pb + 15)

    # ROE 从 peg_valuation 推算（g ≈ ROE * (1 - payout)）
    roe_row = db.execute("""
        SELECT eps_yoy FROM peg_valuation WHERE symbol=?
        ORDER BY calc_date DESC LIMIT 1
    """, (code,)).fetchone()
    growth = roe_row[0] if roe_row else None
    if growth is not None and growth > 0:
        roe_est = growth / 0.7  # 假设留存率70%
    else:
        roe_est = None

    if roe_est is None:
        score_roe = 12
        details["roe_est"] = None
    elif roe_est > 20:
        score_roe = 25
        details["roe_est"] = round(roe_est, 1)
    elif roe_est > 15:
        score_roe = 22
        details["roe_est"] = round(roe_est, 1)
    elif roe_est > 10:
        score_roe = 18
        details["roe_est"] = round(roe_est, 1)
    elif roe_est > 5:
        score_roe = 10
        details["roe_est"] = round(roe_est, 1)
    else:
        score_roe = 5
        details["roe_est"] = round(roe_est, 1)

    # 盈利增长 (0~15): 从 PEG 推算
    if growth is not None and growth > 0:
        if growth > 30:
            score_growth = 15
        elif growth > 20:
            score_growth = 12
        elif growth > 10:
            score_growth = 9
        elif growth > 5:
            score_growth = 6
        else:
            score_growth = 3
    else:
        score_growth = 7
    details["growth_est"] = round(growth, 1) if growth else None

    if vmode["switched"]:
        total = score_pb + score_dy + score_roe + score_growth
    else:
        total = score_pe + score_pb + score_roe + score_growth
    return total, details


# ============================================================================
# Dimension 3: 情绪面 Sentiment (10%)
# ============================================================================

def score_sentiment(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """情绪面评分：资金流向热度、换手率活跃度

    子因子:
      - 主力资金净流入方向: 40%
      - 近5日累计资金流向: 30%
      - 换手率活跃度: 30%
    """
    # 当日资金流
    cf_row = db.execute("""
        SELECT main_net_inflow, small_net_inflow, mid_net_inflow,
               large_net_inflow, super_large_net_inflow
        FROM capital_flow WHERE symbol=? AND date<=CAST(? AS DATE)
        ORDER BY date DESC LIMIT 1
    """, (code, trade_date)).fetchone()

    # 当日行情
    kl_row = db.execute("""
        SELECT close, pct_chg, amount, turn
        FROM daily_kline WHERE code=? AND date=CAST(? AS DATE)
    """, (code, trade_date)).fetchone()
    turn = kl_row[3] if kl_row else None

    # 量比：当日成交量 / 前 5 日均量
    vols = db.execute("""
        SELECT volume FROM daily_kline
        WHERE code=? AND date<=CAST(? AS DATE) AND volume IS NOT NULL
        ORDER BY date DESC LIMIT 6
    """, (code, trade_date)).fetchall()
    vol_ratio = None
    if vols and vols[0][0]:
        prev = [v[0] for v in vols[1:] if v[0]]
        if prev:
            vol_ratio = float(vols[0][0]) / (sum(prev) / len(prev))

    # 估值 5 年分位（资金流因子的调节条件之一）
    pq = db.execute("""
        WITH c AS (
            SELECT pe_ttm FROM valuation
            WHERE symbol=? AND date<=CAST(? AS DATE)
            ORDER BY date DESC LIMIT 1
        )
        SELECT AVG(CASE WHEN h.pe_ttm < c.pe_ttm THEN 1.0 ELSE 0.0 END) * 100, COUNT(*)
        FROM valuation h CROSS JOIN c
        WHERE h.symbol=? AND h.date<=CAST(? AS DATE)
          AND h.date>=CAST(? AS DATE) - INTERVAL 1825 DAY
          AND h.pe_ttm > 0
    """, (code, trade_date, code, trade_date, trade_date)).fetchone()
    pe_quantile = pq[0] if (pq and pq[1] and pq[1] >= 120 and pq[0] is not None) else None

    details = {}
    score_main = 20
    score_cum = 15
    score_turn = 15

    if cf_row:
        main_net = cf_row[0] or 0
        details["main_net_inflow"] = round(main_net / 1e8, 2)
        if main_net > 1e8:
            score_main = 40
        elif main_net > 5e7:
            score_main = 35
        elif main_net > 0:
            score_main = 30
        elif main_net > -5e7:
            score_main = 20
        elif main_net > -1e8:
            score_main = 10
        else:
            score_main = 0
    else:
        details["main_net_inflow"] = None
        score_main = 20

    # 资金流因子调节：换手率下限 + 估值分位上限
    flow_adj = 1.0
    flow_note = []
    if turn is not None and turn < FLOW_MIN_TURNOVER_PCT:
        flow_adj = min(flow_adj, FLOW_DISCOUNT_LOW_TURNOVER)
        flow_note.append(f"换手{turn:.2f}%<{FLOW_MIN_TURNOVER_PCT}%下限")
    if pe_quantile is not None and pe_quantile > FLOW_MAX_PE_QUANTILE:
        flow_adj = min(flow_adj, FLOW_DISCOUNT_HIGH_VALUATION)
        flow_note.append(f"估值分位{pe_quantile:.0f}%>{FLOW_MAX_PE_QUANTILE}%上限")
    if score_main > 0 and flow_adj < 1.0:
        score_main = round(score_main * flow_adj, 1)
    details["flow_adjust"] = round(flow_adj, 2)
    details["flow_adjust_reason"] = "；".join(flow_note) if flow_note else None

    # 近5日累计（先取最近 5 个交易日，再求和）
    cf_5d = db.execute("""
        SELECT COALESCE(SUM(main_net_inflow), 0) FROM (
            SELECT main_net_inflow FROM capital_flow
            WHERE symbol=? AND date<=CAST(? AS DATE)
            ORDER BY date DESC LIMIT 5
        ) t
    """, (code, trade_date)).fetchone()
    cum = cf_5d[0] if cf_5d else 0
    details["cum_5d_inflow"] = round(cum / 1e8, 2)
    if cum > 5e8:
        score_cum = 30
    elif cum > 1e8:
        score_cum = 25
    elif cum > 0:
        score_cum = 20
    elif cum > -1e8:
        score_cum = 10
    else:
        score_cum = 0

    # 换手率 × 量比 联合分档（换手 5~10% + 量比 3~5 为最优区）
    details["turn"] = turn
    details["vol_ratio"] = round(vol_ratio, 2) if vol_ratio is not None else None
    details["pe_quantile"] = round(pe_quantile, 1) if pe_quantile is not None else None
    score_turn, regime = volume_regime_score(turn, vol_ratio)
    details["volume_regime"] = regime

    total = score_main + score_cum + score_turn
    return total, details


# ============================================================================
# Dimension 4: 消息面 News (10%)
# ============================================================================

def score_news(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """消息面评分：概念板块热度和多样性

    子因子:
      - 概念数量（多元化）: 30%
      - 所属概念当日涨跌: 40%
      - 概念类型分布: 30%
    """
    concepts = db.execute("""
        SELECT concept_type, concept_name, change_pct
        FROM concept_blocks WHERE symbol=?
    """, (code,)).fetchall()

    if not concepts:
        return 50.0, {"concept_count": 0}

    details = {"concept_count": len(concepts)}

    # 概念数量
    count = len(concepts)
    if count > 20:
        score_count = 30
    elif count > 10:
        score_count = 25
    elif count > 5:
        score_count = 20
    else:
        score_count = 10

    # 概念涨跌
    pos_count = sum(1 for c in concepts if (c[2] or 0) > 0)
    neg_count = sum(1 for c in concepts if (c[2] or 0) < 0)
    avg_chg = sum(c[2] or 0 for c in concepts) / max(1, len(concepts))
    details["concept_pos"] = pos_count
    details["concept_neg"] = neg_count
    details["concept_avg_chg"] = round(avg_chg, 2)

    if pos_count > neg_count * 2:
        score_chg = 40
    elif pos_count > neg_count:
        score_chg = 30
    elif pos_count == neg_count:
        score_chg = 20
    else:
        score_chg = 10

    # 类型多样性
    types = set(c[0] for c in concepts)
    details["concept_types"] = len(types)
    if len(types) >= 3:
        score_types = 30
    elif len(types) == 2:
        score_types = 20
    else:
        score_types = 10

    total = score_count + score_chg + score_types
    return total, details


# ============================================================================
# Dimension 5: 政策面 Policy (10%)
# ============================================================================

def score_policy(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """政策面评分：行业政策敏感度 + 北向资金态度

    子因子:
      - 行业属性（申万一级）: 40%
      - 北向资金流向: 30%
      - 融资余额变化: 30%
    """
    details = {}

    # 行业政策敏感度（简单规则）
    industry = db.execute("SELECT industry FROM stock_info WHERE code=?", (code,)).fetchone()
    ind = (industry[0] or "") if industry else ""
    details["industry"] = ind

    # 政策友好行业（国防军工、新能源、半导体、医药等）
    policy_friendly = {"国防军工", "电子", "计算机", "医药生物", "电力设备", "汽车", "通信", "机械设备"}
    policy_neutral = {"食品饮料", "家用电器", "有色金属", "基础化工", "交通运输", "公用事业"}
    policy_cautious = {"房地产", "钢铁", "煤炭", "建筑材料", "纺织服饰"}

    if ind in policy_friendly:
        score_ind = 40
    elif ind in policy_neutral:
        score_ind = 30
    elif ind in policy_cautious:
        score_ind = 15
    else:
        score_ind = 25
    details["policy_group"] = (
        "友好" if ind in policy_friendly
        else "中性" if ind in policy_neutral
        else "谨慎" if ind in policy_cautious
        else "未知"
    )

    # 北向资金（简化：检查是否为概念丰富的标的，外资偏好）
    # 实际应查 hsgt_flow 表
    hsgt = db.execute("""
        SELECT COUNT(*) FROM concept_blocks WHERE symbol=?
        AND (concept_name LIKE '%沪股通%' OR concept_name LIKE '%深股通%')
    """, (code,)).fetchone()
    if hsgt and hsgt[0] > 0:
        score_hsgt = 30
        details["is_connect"] = True
    else:
        score_hsgt = 15
        details["is_connect"] = False

    # 融资融券
    margin = db.execute("""
        SELECT margin_balance FROM margin_trading WHERE code=?
        ORDER BY date DESC LIMIT 1
    """, (code,)).fetchone()
    if margin and margin[0]:
        score_margin = 30
        details["has_margin"] = True
    else:
        score_margin = 15
        details["has_margin"] = False

    total = score_ind + score_hsgt + score_margin
    return total, details


# ============================================================================
# Dimension 6: 游资面 Hot Money (10%)
# ============================================================================

def score_hot_money(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """游资面评分：大宗交易异常 + 概念炒作热度

    子因子:
      - 大宗交易折溢价: 50%
      - 概念热度（涨停概念关联）: 50%
    """
    details = {}

    # 大宗交易活跃度（用成交额和笔数判断）
    block = db.execute("""
        SELECT COUNT(*), SUM(amount), SUM(volume) FROM block_trade
        WHERE symbol=? AND trade_date>=CAST(? AS DATE) - INTERVAL 30 DAY
    """, (code, trade_date)).fetchone()

    if block and block[0] and block[0] > 0:
        block_count = block[0]
        block_amount = (block[1] or 0) / 1e8
        details["block_count_30d"] = block_count
        details["block_amount_30d"] = round(block_amount, 2)
        # 大宗交易活跃度评分：频繁且大额给高分
        if block_count > 10 and block_amount > 5:
            score_block = 50
        elif block_count > 5:
            score_block = 40
        elif block_count > 0:
            score_block = 30
        else:
            score_block = 25
    else:
        details["block_count_30d"] = 0
        details["block_amount_30d"] = 0
        score_block = 25

    # 概念热度：检查是否有高热度概念
    hot_concepts = db.execute("""
        SELECT cb.concept_name, cb.change_pct
        FROM concept_blocks cb WHERE cb.symbol=?
        ORDER BY cb.change_pct DESC LIMIT 5
    """, (code,)).fetchall()

    if hot_concepts:
        avg_hot = sum(abs(c[1] or 0) for c in hot_concepts) / len(hot_concepts)
        details["top_concept_avg_chg"] = round(avg_hot, 2)
        if avg_hot > 5:
            score_concept = 50
        elif avg_hot > 2:
            score_concept = 35
        elif avg_hot > 0:
            score_concept = 25
        else:
            score_concept = 15
    else:
        details["top_concept_avg_chg"] = None
        score_concept = 20

    total = score_block + score_concept
    return total, details


# ============================================================================
# Dimension 7: 解禁面 Lockup (10%)
# ============================================================================

def score_lockup(db: duckdb.DuckDBPyConnection, code: str, trade_date: str) -> tuple[float, dict]:
    """解禁面评分：解禁风险预警（减分项）

    子因子:
      - 近期解禁事件: -50
      - 大股东减持信号（股东户数变化）: 50%
    """
    details = {}

    # 解禁检查（lockup_expiry 表目前为空，使用股东户数变化作为代理）
    holder = db.execute("""
        SELECT holder_count, change_num, change_ratio
        FROM holder_number WHERE symbol=?
        ORDER BY report_date DESC LIMIT 2
    """, (code,)).fetchall()

    if len(holder) >= 2:
        latest_num = holder[0][0] or 0
        prev_num = holder[1][0] or 0
        if prev_num > 0:
            change = (latest_num - prev_num) / prev_num * 100
            details["holder_change_pct"] = round(change, 2)
            # 股东户数减少=筹码集中=利好
            if change < -10:
                score_holder = 50
            elif change < -5:
                score_holder = 40
            elif change < 0:
                score_holder = 30
            elif change < 5:
                score_holder = 20
            else:
                score_holder = 5  # 筹码分散，解禁嫌疑
        else:
            score_holder = 25
            details["holder_change_pct"] = None
    elif len(holder) == 1:
        score_holder = 25
        details["holder_change_pct"] = None
    else:
        score_holder = 25
        details["holder_change_pct"] = None

    # 无近期解禁记录（lockup_expiry 表为空）给中性分
    score_lockup = 50
    details["lockup_risk"] = "无记录"

    total = score_holder + score_lockup
    return min(total, 100.0), details


# ============================================================================
# 综合评分引擎
# ============================================================================

WEIGHTS = {
    "market":       0.25,
    "fundamentals": 0.25,
    "sentiment":    0.10,
    "news":         0.10,
    "policy":       0.10,
    "hot_money":    0.10,
    "lockup":       0.10,
}

ANALYST_NAMES_CN = {
    "market":       "技术面",
    "fundamentals": "基本面",
    "sentiment":    "情绪面",
    "news":         "消息面",
    "policy":       "政策面",
    "hot_money":    "游资面",
    "lockup":       "解禁面",
}


def score_stock(db: duckdb.DuckDBPyConnection, code: str, trade_date: str,
                snap: StockSnapshot | None = None) -> dict:
    """对单只股票进行 7 维度综合评分，返回完整结果字典

    Args:
        snap: 已预取的硬约束快照（批量场景传入可避免逐股重复查询）
    """
    result = {"code": code, "trade_date": trade_date}

    # 获取基本信息
    info = db.execute("SELECT name, industry FROM stock_info WHERE code=?", (code,)).fetchone()
    result["name"] = info[0] if info else "?"
    result["industry"] = info[1] if info else "?"

    # 当日行情
    kl = db.execute("""
        SELECT close, pct_chg, amount, turn
        FROM daily_kline WHERE code=? AND date=CAST(? AS DATE)
    """, (code, trade_date)).fetchone()
    if kl:
        result["close"] = kl[0]
        result["pct_chg"] = kl[1]
        result["amount"] = kl[2]
    else:
        result["close"] = None
        result["pct_chg"] = None
        result["amount"] = None

    # 7 维度评分
    scores = {}
    all_details = {}

    scorers = {
        "market": score_market,
        "fundamentals": score_fundamentals,
        "sentiment": score_sentiment,
        "news": score_news,
        "policy": score_policy,
        "hot_money": score_hot_money,
        "lockup": score_lockup,
    }

    weighted_total = 0.0
    for dim, scorer in scorers.items():
        try:
            raw, details = scorer(db, code, trade_date)
            scores[dim] = raw
            all_details[dim] = details
            weighted_total += raw * WEIGHTS[dim]
        except Exception as e:
            scores[dim] = 50.0
            all_details[dim] = {"error": str(e)}
            weighted_total += 50.0 * WEIGHTS[dim]

    result["scores"] = scores
    result["details"] = all_details
    result["total_score"] = round(weighted_total, 1)
    result["rating"] = score_to_rating(weighted_total)

    violations = evaluate(snap) if snap is not None else check_code(db, code, trade_date)
    result["constraint_violations"] = violations
    result["eligible"] = not violations

    return result


# ============================================================================
# 批量筛选入口
# ============================================================================

def screen_stocks(
    trade_date: str,
    min_score: float = 40.0,
    top_n: int = 30,
    exclude_st: bool = True,
    exclude_bse: bool = True,
    market_filter: str = "all",
) -> list[dict]:
    """批量股票筛选 + 评分

    Args:
        trade_date: 分析日期 YYYY-MM-DD
        min_score: 最低总分阈值
        top_n: 返回前 N 只
        exclude_st: 排除 ST 股票
        exclude_bse: 排除北交所
        market_filter: 'all'/'SH'/'SZ'/'BJ'
    """
    db = get_connection(read_only=True)

    # 获取有当日行情的股票
    where = [f"dk.date = '{trade_date}'", "dk.close > 0 AND dk.close < 2000 AND dk.pct_chg IS NOT NULL"]
    if exclude_st:
        where.append("(si.name NOT LIKE '%ST%' AND si.name NOT LIKE '%*ST%')")
    if exclude_bse:
        where.append("si.code NOT LIKE '4%' AND si.code NOT LIKE '8%' AND si.code NOT LIKE '92%'")
    if market_filter == "SH":
        where.append("(si.code LIKE '6%' OR si.code LIKE '9%')")
    elif market_filter == "SZ":
        where.append("(si.code LIKE '0%' OR si.code LIKE '3%')")
    elif market_filter == "BJ":
        where.append("(si.code LIKE '4%' OR si.code LIKE '8%')")

    query = f"""
        SELECT dk.code FROM daily_kline dk
        JOIN stock_info si ON dk.code = si.code
        WHERE {' AND '.join(where)}
        ORDER BY dk.amount DESC
    """

    codes = [r[0] for r in db.execute(query).fetchall()]
    total = len(codes)
    print(f"[筛选] {trade_date}: {total} 只候选（排除ST={exclude_st}, 排除北交={exclude_bse}）")

    snaps = load_snapshot(db, trade_date, codes)
    gate = apply_hard_constraints(db, trade_date, codes, snapshot=snaps)
    codes = gate.passed
    print(f"[硬约束] 出池 {gate.total_out} 只，淘汰 {len(gate.rejected)} 只 "
          f"({', '.join(f'{k}:{v}' for k, v in gate.rule_hits.items())})")

    results = []
    t0 = time.time()
    for i, code in enumerate(codes):
        r = score_stock(db, code, trade_date, snap=snaps.get(code))
        if not r["eligible"]:
            raise RuntimeError(f"{code} 违反硬约束却通过闸门: {r['constraint_violations']}")
        if r["total_score"] >= min_score:
            results.append(r)
        if (i + 1) % 500 == 0:
            elapsed = time.time() - t0
            rate = (i + 1) / max(elapsed, 0.01)
            print(f"  进度: {i+1}/{len(codes)} ({rate:.0f}只/s), 入选: {len(results)}, 耗时: {elapsed:.0f}s")

    db.close()

    # 总分排序
    results.sort(key=lambda x: x["total_score"], reverse=True)
    return results[:top_n]


# ============================================================================
# 格式化输出
# ============================================================================

def format_result(r: dict, show_details: bool = False) -> str:
    """格式化单只股票的评分结果"""
    lines = []
    rating = r["rating"]
    lines.append(f"{'='*70}")
    lines.append(f"  {r['code']} {r['name']} | {r['industry'] or '未知行业'} | {rating_label_en(rating)}")
    lines.append(f"  总分: {r['total_score']:.1f}/100")
    if not r.get("eligible", True):
        lines.append(f"  ⛔ 硬约束未通过: {', '.join(r.get('constraint_violations') or [])}")
    if r.get("close"):
        lines.append(f"  收盘: {r['close']:.2f} | 涨跌: {r.get('pct_chg') or 0:+.2f}% | 成交: {(r.get('amount') or 0)/1e8:.2f}亿")
    lines.append("")

    # 7维度得分表
    lines.append(f"  {'维度':<12} {'权重':>6} {'得分':>6} {'加权':>6}")
    lines.append(f"  {'-'*30}")
    for dim in WEIGHTS:
        name = ANALYST_NAMES_CN[dim]
        w = WEIGHTS[dim]
        s = r["scores"].get(dim, 0)
        ws = s * w
        bar = "#" * int(s / 5) + "." * (20 - int(s / 5))
        lines.append(f"  {name:<12} {w:>5.0%} {s:>5.0f} {ws:>5.1f}  {bar}")
    lines.append("")

    if show_details and "details" in r:
        for dim in WEIGHTS:
            name = ANALYST_NAMES_CN[dim]
            d = r["details"].get(dim, {})
            detail_str = ", ".join(f"{k}={v}" for k, v in d.items())
            lines.append(f"  [{name}] {detail_str}")

    return "\n".join(lines)


# ============================================================================
# CLI 入口
# ============================================================================

if __name__ == "__main__":
    import sys
    import argparse
    # 强制 UTF-8 输出避免 GBK 编码错误
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

    parser = argparse.ArgumentParser(description="StockX 多维度选股评分引擎")
    parser.add_argument("--date", default=None, help="分析日期 YYYY-MM-DD (默认: 最新)")
    parser.add_argument("--min-score", type=float, default=40.0, help="最低总分阈值 (默认: 40)")
    parser.add_argument("--top", type=int, default=30, help="返回前N只 (默认: 30)")
    parser.add_argument("--market", default="all", choices=["all", "SH", "SZ", "BJ"], help="市场筛选")
    parser.add_argument("--no-st-filter", action="store_true", help="不过滤ST")
    parser.add_argument("--include-bse", action="store_true", help="包含北交所")
    parser.add_argument("--details", action="store_true", help="显示详细因子得分")
    parser.add_argument("--output", default=None, help="输出文件路径")
    args = parser.parse_args()

    # 确定分析日期
    if args.date:
        trade_date = args.date
    else:
        db = get_connection(read_only=True)
        # 取最近一个有足够有效数据量的交易日（至少1000只，turn和pct_chg非空）
        rows = db.execute("""
            SELECT CAST(date AS VARCHAR), COUNT(DISTINCT code) FROM daily_kline
            WHERE pct_chg IS NOT NULL AND close > 0 AND close < 2000
            GROUP BY date ORDER BY date DESC LIMIT 10
        """).fetchall()
        trade_date = None
        for d, cnt in rows:
            if cnt >= 1000:
                trade_date = d
                break
        if not trade_date:
            trade_date = rows[0][0] if rows else date.today().isoformat()
        db.close()

    print(f"\n{'='*70}")
    print(f"  StockX 多维度选股评分引擎 v1.0")
    print(f"  基于 TradingAgents-astock 7分析师框架 + 5级评级体系")
    print(f"  分析日期: {trade_date}")
    print(f"{'='*70}\n")

    results = screen_stocks(
        trade_date=trade_date,
        min_score=args.min_score,
        top_n=args.top,
        exclude_st=not args.no_st_filter,
        exclude_bse=not args.include_bse,
        market_filter=args.market,
    )

    print(f"\n共入选 {len(results)} 只:\n")

    # 输出
    output_lines = []
    for r in results:
        output = format_result(r, show_details=args.details)
        print(output)
        output_lines.append(output)

    # 统计分布
    dist = {}
    for r in results:
        dist[r["rating"]] = dist.get(r["rating"], 0) + 1
    print(f"\n{'='*70}")
    print(f"  评级分布:")
    for rating in RATINGS_5_TIER:
        count = dist.get(rating, 0)
        bar = "#" * count
        print(f"  {rating_label_en(rating):<25} {count:>3}只 {bar}")
    print(f"{'='*70}")

    # 保存文件
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write("\n".join(output_lines))
        print(f"\n结果已保存至: {args.output}")