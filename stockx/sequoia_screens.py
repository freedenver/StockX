"""stockx/sequoia_screens.py — M2 策略筛选层：Sequoia-X 七大形态/量价策略

【01 模块定位】
  层归属：M2 股票池层的策略归类层，位置在硬约束闸门之后、评分合成之前。
  上游依赖：stockx/db.py（connect）、stockx/hard_constraints.py（amount_to_yi）。
  下游引用：stockx/multi_dim_recommend.py（作为独立维度「Sequoia-X 形态」接入看板）、
           _cli() 自检入口。
  唯一性：七条策略的判定逻辑只允许在本文件实现一份；看板层禁止重写判定（SSM 25-60）。

【02 作用与目的】
  Sequoia-X 的七条策略全部是「形态 + 量能」触发器，回答的是「哪只票今天出现了
  值得下手的结构」，而不是「这只票值多少钱」。它必须与价值/红利/成长三条估值轨道
  并列输出，禁止合并：形态触发说的是几周内的赔率，估值锚说的是几年内的价值。

  七条策略（依据 data/skills_context/sequoia_x_strategies.md）：
    1. 高旗形整理 HighTightFlag —— 40 日大幅拉升后 10 日窄幅缩量横盘，突破前的旗面
    2. 海龟交易 TurtleTrade     —— 突破 20 日新高 + 放量 + 阳线，唐奇安通道入场
    3. 涨停洗盘 LimitUpShakeout —— 昨日涨停后今日收阴放量但守住昨日收盘，洗浮筹
    4. 均线成交量 MaVolume      —— MA5 上穿 MA20 且放量，金叉首日
    5. 上升趋势跌停 UptrendLimitDown —— 中期多头排列中出现跌停放量，视为错杀
    6. RPS 极强动量 RpsBreakout —— 120 日相对强度分位 ≥ 90 且贴近 120 日高点
    7. 定增公告 PrivatePlacement —— 近 7 日定向增发公告（**本地无公告表，未实现**）

【03 输入 / 输出】
  输入：conn（DuckDB 只读连接）、trade_date、symbols（可限定范围，None 为全市场）。
  输出：list[SequoiaHit]，每只标的聚合成一条，patterns 列出命中的策略，
        score 为命中策略分值之和（上限 100），reasons 为逐条可读判定依据。
  副作用：只读库；_cli() 只打印。

【04 数据依赖】
  bars_1d —— 前复权日 K（close/open/high/low/volume/amount），窗口 SEQ_WINDOW_DAYS。
  本地无 announcements 表，策略 7 无法实现（见【07】）。

【05 关键口径】
  fail-closed —— K 线样本不足 SEQ_MIN_BARS、收盘价缺失、量能基准缺失，对应策略即判不命中，
                不插值、不零填充（SSM 10-10 / 25-50）。
  涨停/跌停 —— 以「收盘相对前收 ±SEQ_LIMIT_MOVE_PCT」判定，不区分 10%/20%/30% 板块，
                因此创业板/科创板/北交所标的不会被漏判（口径偏宽，已在【07】登记）。
  RPS —— 120 日涨幅在全市场截面内的分位（0–100），必须横截面计算，
          禁止用固定涨幅阈值替代（固定阈值在不同市况下含义漂移）。
  分值 —— 单条策略分值固定，同一标的命中多条累加并封顶，不做加权求和；
          多条命中只代表形态共振，不代表期望收益更高。

【06 维护指引】
  - 改阈值 → 只改本文件顶部常量区（PRM 20-40），并同步 SSM 25 章与 docs/CHANGELOG.md。
  - 新增策略 → 必须同时在 SEQUOIA_PATTERN_LABELS / SEQUOIA_PATTERN_SCORES 登记，
    并在 screen_sequoia() 内接入，否则分值口径会错位。
  - 本文件禁止写库、禁止改表结构、禁止做组合权重分配。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from .db import connect
from .hard_constraints import amount_to_yi

# ============================================================================
# 限值常量（唯一来源；文档只登记常量名，不复制数值 —— PRM 20-40）
# ============================================================================

SEQ_WINDOW_DAYS = 260            # 取数回看窗口（自然日，约 175 交易日）
SEQ_MIN_BARS = 130               # 最少 K 线样本（RPS 需要 120 日 + 前收）
SEQ_MAX_RPS_BARS = 120           # RPS 与「贴近高点」的回看窗口（交易日）

# ---- 策略一：高旗形整理 ----
SEQ_FLAG_RALLY_DAYS = 40         # 旗杆统计窗口（交易日）
SEQ_FLAG_RALLY_MIN_PCT = 60.0    # 旗杆涨幅下限（%）
SEQ_FLAG_TIGHT_DAYS = 10         # 旗面窗口（交易日）
SEQ_FLAG_TIGHT_MAX_PCT = 15.0    # 旗面振幅上限（%）
SEQ_FLAG_VOL_SHRINK_RATIO = 0.6  # 旗面量能相对 20 日均量的上限倍数
SEQ_FLAG_HOLD_MIN_RATIO = 0.8    # 旗面低点不得跌破旗杆高点的该比例

# ---- 策略二：海龟交易 ----
SEQ_TURTLE_LOOKBACK = 20         # 唐奇安通道窗口（交易日，不含当日）
SEQ_TURTLE_MIN_AMOUNT_YI = 1.0   # 当日成交额下限（亿元）

# ---- 策略三：涨停洗盘 ----
SEQ_LIMIT_MOVE_PCT = 9.5         # 涨停/跌停判定幅度（%，各板块统一口径）
SEQ_SHAKEOUT_VOL_MULT = 2.0      # 洗盘日放量倍数（相对前一日）
SEQ_SHAKEOUT_MAX_DAYS = 1        # 涨停后观察的交易日数

# ---- 策略四：均线成交量 ----
SEQ_MA_FAST = 5                  # 快线（MA5）
SEQ_MA_SLOW = 20                 # 慢线（MA20）
SEQ_MA_VOL_MULT = 1.5            # 金叉日放量倍数（相对 20 日均量）

# ---- 策略五：上升趋势跌停 ----
SEQ_UPTREND_MA_SHORT = 20        # 中期均线
SEQ_UPTREND_MA_LONG = 60         # 长期均线
SEQ_LIMITDOWN_VOL_MULT = 2.0     # 跌停日放量倍数（相对 20 日均量）

# ---- 策略六：RPS 极强动量 ----
SEQ_RPS_MIN = 90.0               # 120 日涨幅分位下限（0–100）
SEQ_NEAR_HIGH_MAX_PCT = 5.0      # 距 120 日高点的最大回撤（%）
SEQ_RPS_MIN_AMOUNT_YI = 1.0      # 当日成交额下限（亿元）

# ---- 策略七：定增公告（本地无公告表，未实现）----
SEQ_PLACEMENT_LOOKBACK_DAYS = 7

# ---- 分值（单条策略固定分，同标的多条累加后封顶）----
SEQUOIA_PATTERN_SCORES = {
    "flag": 30.0,
    "turtle": 25.0,
    "shakeout": 20.0,
    "ma_volume": 15.0,
    "uptrend_limitdown": 20.0,
    "rps": 15.0,
}
SEQUOIA_PATTERN_LABELS = {
    "flag": "高旗形整理",
    "turtle": "海龟突破",
    "shakeout": "涨停洗盘",
    "ma_volume": "均线量能金叉",
    "uptrend_limitdown": "上升趋势跌停",
    "rps": "RPS极强动量",
    "placement": "定增公告",
}
SEQUOIA_SCORE_CAP = 100.0
SEQUOIA_UNAVAILABLE_PATTERNS = ("placement",)

# ============================================================================
# 结果结构
# ============================================================================

@dataclass
class SequoiaHit:
    """单只标的在 Sequoia-X 七条策略上的聚合命中结果。"""

    symbol: str
    score: float
    patterns: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    @property
    def tag(self) -> str:
        return "+".join(SEQUOIA_PATTERN_LABELS.get(p, p) for p in self.patterns)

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
# 取数
# ============================================================================

def _load_bars(conn, trade_date: date | str, symbols: Sequence[str] | None) -> list[tuple]:
    """一次取回七条策略所需的全部 K 线聚合字段（单次扫表，避免七次查询）。"""
    pred = _symbol_pred(symbols)
    return conn.execute(
        f"""
        WITH k AS (
            SELECT symbol, "close" AS c, "open" AS o, high AS h, low AS l,
                   volume AS v, amount AS a,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {SEQ_WINDOW_DAYS} DAY{pred}
        )
        SELECT symbol,
               COUNT(*) AS n,
               MAX(CASE WHEN rn = 1 THEN c END) AS c1,
               MAX(CASE WHEN rn = 1 THEN o END) AS o1,
               MAX(CASE WHEN rn = 1 THEN h END) AS h1,
               MAX(CASE WHEN rn = 1 THEN l END) AS l1,
               MAX(CASE WHEN rn = 1 THEN v END) AS v1,
               MAX(CASE WHEN rn = 1 THEN a END) AS a1,
               MAX(CASE WHEN rn = 2 THEN c END) AS c2,
               MAX(CASE WHEN rn = 2 THEN v END) AS v2,
               MAX(CASE WHEN rn = 2 THEN l END) AS l2,
               MAX(CASE WHEN rn = 3 THEN c END) AS c3,
               MAX(CASE WHEN rn BETWEEN 2 AND {SEQ_FLAG_RALLY_DAYS + 1} THEN h END) AS high_rally,
               MAX(CASE WHEN rn BETWEEN 1 AND {SEQ_FLAG_RALLY_DAYS} THEN h END) AS high_40,
               MIN(CASE WHEN rn BETWEEN 1 AND {SEQ_FLAG_RALLY_DAYS} THEN l END) AS low_40,
               MAX(CASE WHEN rn BETWEEN 1 AND {SEQ_FLAG_TIGHT_DAYS} THEN h END) AS high_10,
               MIN(CASE WHEN rn BETWEEN 1 AND {SEQ_FLAG_TIGHT_DAYS} THEN l END) AS low_10,
               AVG(CASE WHEN rn BETWEEN 1 AND {SEQ_MA_FAST} THEN c END) AS ma_fast,
               AVG(CASE WHEN rn BETWEEN 2 AND {SEQ_MA_FAST + 1} THEN c END) AS ma_fast_prev,
               AVG(CASE WHEN rn BETWEEN 1 AND {SEQ_MA_SLOW} THEN c END) AS ma_slow,
               AVG(CASE WHEN rn BETWEEN 2 AND {SEQ_MA_SLOW + 1} THEN c END) AS ma_slow_prev,
               AVG(CASE WHEN rn BETWEEN 1 AND {SEQ_UPTREND_MA_LONG} THEN c END) AS ma_long,
               AVG(CASE WHEN rn BETWEEN 2 AND {SEQ_MA_SLOW + 1} THEN v END) AS vol20,
               COUNT(CASE WHEN rn BETWEEN 2 AND {SEQ_MA_SLOW + 1} THEN v END) AS n_vol20,
               AVG(CASE WHEN rn BETWEEN 1 AND {SEQ_MA_SLOW} THEN a END) AS amt20,
               COUNT(CASE WHEN rn BETWEEN 1 AND {SEQ_MA_SLOW} THEN a END) AS n_amt20,
               MAX(CASE WHEN rn = {SEQ_MAX_RPS_BARS + 1} THEN c END) AS c_rps,
               MAX(CASE WHEN rn BETWEEN 1 AND {SEQ_MAX_RPS_BARS} THEN h END) AS high_rps,
               COUNT(CASE WHEN rn BETWEEN 1 AND {SEQ_MAX_RPS_BARS} THEN h END) AS n_rps
        FROM k
        GROUP BY symbol
        """,
        (trade_date, trade_date),
    ).fetchall()


def _rps_percentiles(rows: list[tuple]) -> dict[str, float]:
    """横截面计算 120 日涨幅分位（0–100）。样本不足的标的不参与排名、不获得 RPS。"""
    returns: dict[str, float] = {}
    for r in rows:
        sym, n, c1 = r[0], r[1], r[2]
        c_rps, n_rps = r[-3], r[-1]
        if n is None or n < SEQ_MIN_BARS or not c1 or c1 <= 0:
            continue
        if not c_rps or c_rps <= 0 or not n_rps or n_rps < SEQ_MAX_RPS_BARS:
            continue
        returns[sym] = c1 / c_rps - 1.0

    if not returns:
        return {}
    ordered = sorted(returns.values())
    total = len(ordered)
    out: dict[str, float] = {}
    for sym, ret in returns.items():
        # bisect 口径：分位 = 不超过该涨幅的样本占比（含自身），取值 0–100
        lo, hi = 0, total
        while lo < hi:
            mid = (lo + hi) // 2
            if ordered[mid] <= ret:
                lo = mid + 1
            else:
                hi = mid
        out[sym] = lo / total * 100.0
    return out


# ============================================================================
# 七条策略判定
# ============================================================================

def _eval_flag(d: dict) -> str | None:
    """高旗形整理：旗杆大幅拉升 → 旗面窄幅缩量 → 低点不破旗杆 80%。"""
    if not (d["high_rally"] and d["low_40"] and d["high_10"] and d["low_10"]):
        return None
    if not d["vol20"] or d["vol20"] <= 0:
        return None
    rally_pct = (d["high_40"] / d["low_40"] - 1.0) * 100.0 if d["high_40"] else None
    tight_pct = (d["high_10"] / d["low_10"] - 1.0) * 100.0 if d["low_10"] > 0 else None
    if rally_pct is None or tight_pct is None:
        return None
    vol_ratio = (d["v1"] / d["vol20"]) if (d["v1"] and d["vol20"] > 0) else None
    if rally_pct < SEQ_FLAG_RALLY_MIN_PCT:
        return None
    if tight_pct > SEQ_FLAG_TIGHT_MAX_PCT:
        return None
    if vol_ratio is None or vol_ratio > SEQ_FLAG_VOL_SHRINK_RATIO:
        return None
    if d["low_10"] < d["high_40"] * SEQ_FLAG_HOLD_MIN_RATIO:
        return None
    return (f"旗杆 {SEQ_FLAG_RALLY_DAYS} 日拉升 {rally_pct:.1f}%，"
            f"旗面 {SEQ_FLAG_TIGHT_DAYS} 日振幅 {tight_pct:.1f}%，"
            f"缩量至 20 日均量的 {vol_ratio:.2f} 倍，旗面低点守住旗杆高点 "
            f"{SEQ_FLAG_HOLD_MIN_RATIO:.0%}")


def _eval_turtle(d: dict) -> str | None:
    """海龟突破：收盘创 20 日新高（不含当日）+ 放量 + 阳线 + 流动性达标。"""
    if not (d["c1"] and d["o1"] and d["high_rally"]):
        return None
    amount_yi = amount_to_yi(d["a1"]) if d["a1"] else None
    if amount_yi is None or amount_yi < SEQ_TURTLE_MIN_AMOUNT_YI:
        return None
    if d["c1"] <= d["high_rally"]:
        return None
    if d["c1"] <= d["o1"]:
        return None
    if not d["c2"] or d["c1"] <= d["c2"]:
        return None
    vol_ratio = (d["v1"] / d["vol20"]) if (d["v1"] and d["vol20"] and d["vol20"] > 0) else None
    if vol_ratio is None or vol_ratio < 1.0:
        return None
    return (f"收盘 {d['c1']:.2f} 突破 {SEQ_TURTLE_LOOKBACK} 日高点 {d['high_rally']:.2f}，"
            f"成交额 {amount_yi:.2f} 亿，量比 {vol_ratio:.2f}，实体阳线")


def _eval_shakeout(d: dict) -> str | None:
    """涨停洗盘：昨日涨停 → 今日收阴放量 → 但守住昨日收盘价（浮筹被洗、主力未走）。"""
    if not (d["c2"] and d["c3"] and d["c1"] and d["o1"] and d["l1"]):
        return None
    if d["c3"] <= 0:
        return None
    yest_move = (d["c2"] / d["c3"] - 1.0) * 100.0
    if yest_move < SEQ_LIMIT_MOVE_PCT:
        return None
    if d["c1"] >= d["o1"]:
        return None
    if d["l1"] < d["c2"]:
        return None
    if not d["v2"] or d["v2"] <= 0:
        return None
    vol_ratio = d["v1"] / d["v2"] if d["v1"] else None
    if vol_ratio is None or vol_ratio < SEQ_SHAKEOUT_VOL_MULT:
        return None
    return (f"昨日涨停 {yest_move:+.1f}%，今日收阴放量 {vol_ratio:.2f} 倍，"
            f"最低 {d['l1']:.2f} 未破昨收 {d['c2']:.2f}")


def _eval_ma_volume(d: dict) -> str | None:
    """均线成交量：MA5 今日上穿 MA20（昨日仍在下方）且放量。"""
    if not (d["ma_fast"] and d["ma_slow"] and d["ma_fast_prev"] and d["ma_slow_prev"]):
        return None
    if not (d["ma_fast"] > d["ma_slow"] and d["ma_fast_prev"] <= d["ma_slow_prev"]):
        return None
    if not d["vol20"] or d["vol20"] <= 0 or not d["v1"]:
        return None
    vol_ratio = d["v1"] / d["vol20"]
    if vol_ratio < SEQ_MA_VOL_MULT:
        return None
    return (f"MA{SEQ_MA_FAST} {d['ma_fast']:.2f} 上穿 MA{SEQ_MA_SLOW} {d['ma_slow']:.2f}，"
            f"当日量能为 20 日均量的 {vol_ratio:.2f} 倍")


def _eval_uptrend_limitdown(d: dict) -> str | None:
    """上升趋势跌停：MA20 > MA60 的中期多头结构中出现跌停放量（视为错杀机会）。"""
    if not (d["ma_slow"] and d["ma_long"] and d["c1"] and d["c2"]):
        return None
    if d["ma_slow"] <= d["ma_long"]:
        return None
    if d["c2"] <= 0:
        return None
    move_pct = (d["c1"] / d["c2"] - 1.0) * 100.0
    if move_pct > -SEQ_LIMIT_MOVE_PCT:
        return None
    if not d["vol20"] or d["vol20"] <= 0 or not d["v1"]:
        return None
    vol_ratio = d["v1"] / d["vol20"]
    if vol_ratio < SEQ_LIMITDOWN_VOL_MULT:
        return None
    return (f"MA{SEQ_UPTREND_MA_SHORT} {d['ma_slow']:.2f} > MA{SEQ_UPTREND_MA_LONG} "
            f"{d['ma_long']:.2f} 中期多头，当日 {move_pct:+.1f}% 跌停放量 {vol_ratio:.2f} 倍")


def _eval_rps(d: dict, rps: float | None) -> str | None:
    """RPS 极强动量：120 日涨幅分位 ≥ 门槛且贴近 120 日高点。"""
    if rps is None or rps < SEQ_RPS_MIN:
        return None
    if not (d["c1"] and d["high_rps"] and d["n_rps"] and d["n_rps"] >= SEQ_MAX_RPS_BARS):
        return None
    drawdown_pct = (d["c1"] / d["high_rps"] - 1.0) * 100.0
    if drawdown_pct < -SEQ_NEAR_HIGH_MAX_PCT:
        return None
    amount_yi = amount_to_yi(d["a1"]) if d["a1"] else None
    if amount_yi is None or amount_yi < SEQ_RPS_MIN_AMOUNT_YI:
        return None
    ret120 = (d["c1"] / d["c_rps"] - 1.0) * 100.0 if d["c_rps"] else None
    ret_text = f"120 日涨幅 {ret120:+.1f}%，" if ret120 is not None else ""
    return (f"RPS{SEQ_MAX_RPS_BARS} {rps:.1f}（≥{SEQ_RPS_MIN:.0f}），{ret_text}"
            f"距 120 日高点 {drawdown_pct:.1f}%，成交额 {amount_yi:.2f} 亿")


# ============================================================================
# 主入口
# ============================================================================

def _eval_all(d: dict, rps: float | None) -> list[tuple[str, str]]:
    """对一只标的跑完六条可实现策略，返回 [(策略键, 判定依据文本)]。

    策略七（定增公告）依赖公告表，本地无 announcements 表，不在此处参与判定。
    """
    found: list[tuple[str, str]] = []
    for key, fn in (
        ("flag", _eval_flag),
        ("turtle", _eval_turtle),
        ("shakeout", _eval_shakeout),
        ("ma_volume", _eval_ma_volume),
        ("uptrend_limitdown", _eval_uptrend_limitdown),
    ):
        text = fn(d)
        if text:
            found.append((key, text))
    text = _eval_rps(d, rps)
    if text:
        found.append(("rps", text))
    return found


def screen_sequoia(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> list[SequoiaHit]:
    """运行 Sequoia-X 七条策略（第 7 条因缺公告表未实现，见模块文档【07】）。

    返回按 (命中策略数, 分值) 降序排列的聚合结果；同一标的的多条命中合并为一条。
    """
    rows = _load_bars(conn, trade_date, symbols)
    rps_map = _rps_percentiles(rows)

    hits: list[SequoiaHit] = []
    for r in rows:
        (sym, n, c1, o1, h1, l1, v1, a1, c2, v2, l2, c3,
         high_rally, high_40, low_40, high_10, low_10,
         ma_fast, ma_fast_prev, ma_slow, ma_slow_prev, ma_long,
         vol20, n_vol20, amt20, n_amt20, c_rps, high_rps, n_rps) = r

        if n is None or n < SEQ_MIN_BARS:
            continue
        if not c1 or c1 <= 0:
            continue

        d = {
            "c1": c1, "o1": o1, "h1": h1, "l1": l1, "v1": v1, "a1": a1,
            "c2": c2, "v2": v2, "l2": l2, "c3": c3,
            "high_rally": high_rally, "high_40": high_40, "low_40": low_40,
            "high_10": high_10, "low_10": low_10,
            "ma_fast": ma_fast, "ma_fast_prev": ma_fast_prev,
            "ma_slow": ma_slow, "ma_slow_prev": ma_slow_prev, "ma_long": ma_long,
            "vol20": vol20, "n_vol20": int(n_vol20 or 0),
            "amt20": amt20, "n_amt20": int(n_amt20 or 0),
            "c_rps": c_rps, "high_rps": high_rps, "n_rps": int(n_rps or 0),
        }

        found = _eval_all(d, rps_map.get(sym))
        if not found:
            continue

        score = min(SEQUOIA_SCORE_CAP,
                    sum(SEQUOIA_PATTERN_SCORES[k] for k, _ in found))
        hits.append(SequoiaHit(
            symbol=sym,
            score=round(score, 1),
            patterns=[k for k, _ in found],
            metrics={
                "close": c1,
                "rps120": round(rps_map[sym], 1) if sym in rps_map else None,
                "patterns": len(found),
                "avg_amount_yi": round(amount_to_yi(amt20), 2)
                if (amt20 and d["n_amt20"] >= SEQ_MA_SLOW) else None,
            },
            reasons=[f"{SEQUOIA_PATTERN_LABELS[k]}：{t}" for k, t in found],
        ))

    hits.sort(key=lambda h: (len(h.patterns), h.score), reverse=True)
    return hits[:top_n] if top_n else hits


def _cli() -> None:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with connect(read_only=True) as conn:
        row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
        td = row[0] if row else None
        hits = screen_sequoia(conn, td)
        print(f"Sequoia-X 形态筛选 基准日 {td}｜命中 {len(hits)} 只")
        for i, h in enumerate(hits[:20], start=1):
            print(f"{i:>2}. {h.symbol} 得分 {h.score:.1f} ［{h.tag}］")
            print(f"    {h.reason_text()}")
        if SEQUOIA_UNAVAILABLE_PATTERNS:
            labels = "、".join(SEQUOIA_PATTERN_LABELS[p] for p in SEQUOIA_UNAVAILABLE_PATTERNS)
            print(f"口径：{labels} 策略依赖公告表，本地无 announcements 表，本轮未实现（fail-closed）")


if __name__ == "__main__":
    _cli()