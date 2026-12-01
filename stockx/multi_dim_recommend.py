"""stockx/multi_dim_recommend.py — 多维度推荐看板（MDR-1.0）

【01 模块定位】
  层归属：M2 股票池层的「多维度并列推荐」汇总层，位置在硬约束闸门（C1–C7）之后、
        M5 组合权重之前。它不产生新的判定规则，只做三件事：
        ① 复用已有轨道（价值 / 红利 / 趋势 / 可转债）的判定实现；
        ② 新增三条与现有维度不可合并的独立维度（质量成长 / 资金动能 / 筹码集中）；
        ③ 把各维度结果并列展示、逐条给出推荐原因与风险提示，并单列跨维度共振标的。
  上游依赖：stockx/db.py（connect）、stockx/hard_constraints.py（C1–C7 闸门 / 常量）、
        stockx/value_screens.py（价值判定 _evaluate / ROE 口径 / 基本面取数）、
        stockx/strategy_screens.py（趋势跟随 / 红利低估值 / 可转债双低）。
  下游引用：_cli() 自检入口；如需接入推荐链路，只允许调用 build_board()。
  唯一性：本文件不实现任何一条轨道的「判定规则」，只做适配与编排 ——
        价值判定只调 value_screens._evaluate()，趋势/红利/转债只调 strategy_screens，
        C1–C7 只调 hard_constraints.apply_hard_constraints()（SSM 25-60 / 25-78）。

【02 作用与目的】
  参考 GitHub 上 daily_stock_analysis（每日多维度看板 + 可读理由 + 风险提示）与
  vibe-trading（策略即代码、参数化、可独立运行与回测）两条思路，回答一个问题：
  「同一天里，不同逻辑各自认为哪些标的突出，以及为什么」。

  为什么分维度而不是合成一个总分（本模块的核心设计约束）：
    1. 资产类别不同 —— 可转债有债底与强赎条款，与股票不可同池打分（SSM 25-70）。
    2. 持有期不同 —— 价值/红利以年计，筹码以季度计，趋势以周计，资金以日计；
       把 3 年维度的信号与 3 天维度的信号加权平均，等于把两种钱混成一笔。
    3. 锚不同 —— 价值锚是 DCF 内在价值，红利锚是股息率，成长锚是 PEG，
       趋势锚是均线结构，资金锚是主力净流入，筹码锚是股东户数；量纲互不可通约。
    4. 信号会互相抵消 —— 合成后「便宜但在下跌」与「昂贵但很强势」会在总分上打平，
       恰好丢掉各自最有信息量的部分。
  因此本模块只做「并列 + 共振提示」，禁止把多维度分数加权求和成单一排名。

  六条股票维度（并列，互不替代）：
    价值投资 / 红利低估值 / 质量成长(GARP) / 筹码集中 / 趋势跟随 / 资金动能
  第七条股票维度（MDR-1.1 新增）：Sequoia-X 形态（六条可实现的形态/量价策略聚合）
  另一条独立资产维度：可转债双低（单列，不参与股票共振）

【03 输入 / 输出】
  输入：conn（DuckDB 只读连接）、trade_date（None 取最新交易日）、top_n（每维度展示条数）。
  输出：MultiDimBoard（dimensions: {key: DimensionResult}、cb_board、resonance）。
  副作用：只读库；_cli() 只打印。

【04 关键口径】
  闸门 —— 全部股票维度共用同一次 C1–C7 闸门结果，未过闸标的不进入任何维度（SSM 00-30）。
        实现上「先全市场算、再与闸门通过名单取交集」，避免把 2,000+ 代码拼进 SQL IN 列表。
  fail-closed —— 各维度自身的关键字段缺失即淘汰，禁止插值 / 零填充（SSM 10-10）。
        例外：PE 5 年分位、量比、Weinstein 阶段只用于「风险提示」与「打分打折」，缺失不淘汰。
  资金流口径 —— 主力净流入取 fund_flow_daily.main_amount（元）。该表 main_pct 列存在
        量纲污染（个别行落库为百分比），故本模块不使用 main_pct，只用金额列并做量纲校验。
        打分必须按 SSM 20-10 打折：低换手（无承接）× 系数、高分位（接盘）× 系数。
  筹码口径 —— 股东户数取 trade_date 之前最近一期及其自带 change_ratio。
        该数据仅两期全覆盖，一期缺失即淘汰 —— 本维度是专门的筹码维度，
        与价值轨道「户数缺失只记 0 分」的例外口径不同，两者不得混用。
  金额单位 —— valuation.total_mv 为「亿元」，fund_flow_daily.main_amount 为「元」，
        bars_1d.amount 为「元」；派生字段统一带 _yi / _pct 后缀，禁止混用。

【05 限制与已知缺陷】
  - 共振榜只是「同日多维度命中」的提示，不代表胜率更高：共振也可能是同一驱动因素
    （如行业景气）被不同维度重复计到，禁止把共振次数当概率用。
  - 资金动能维度依赖 fund_flow_daily 最近十余个交易日，历史回看能力弱于价格维度，
    无法做长周期回测（vibe-trading 式的策略回测在本维度不可行）。
  - 筹码集中维度只有最近一次环比，看不到中长期趋势（库内仅两期）。
  - 质量成长维度增速取最近两个年报，单年异常（低基数）会放大增速，已用
    「营收与利润双增长 + 经营现金流为正」两道闸门缓解，但未做三年平滑。
  - 各维度打分是启发式，未做样本外验证，不应视为期望收益预测。
  - 维度之间不设权重、不做组合优化（M5 才做），本模块输出的是候选与理由。

【06 维护指引】
  - 新增维度 → 在 DIMENSION_SPECS 登记（label / horizon / anchor / why_separate），
    写一个 _dim_xxx() 构造函数，并补 tests/test_multi_dim_recommend.py 边界用例。
  - 改阈值 → 只改本文件顶部常量区（PRM 20-40），并同步 SSM 25 章与 docs/CHANGELOG.md。
  - 改已有轨道判定 → 只改 strategy_screens.py / value_screens.py，本文件禁止复制判定逻辑。
  - 运行：`python -m stockx.multi_dim_recommend`（打印六维度看板 + 共振榜）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from .db import connect
from .hard_constraints import (
    FLOW_DISCOUNT_HIGH_VALUATION,
    FLOW_DISCOUNT_LOW_TURNOVER,
    FLOW_MAX_PE_QUANTILE,
    FLOW_MIN_TURNOVER_PCT,
    TURNOVER_DEAD,
    TURNOVER_HOT_PCT,
    VOL_RATIO_HOT,
    apply_hard_constraints,
    load_snapshot,
)
from .strategy_screens import (
    screen_cb_double_low,
    screen_dividend,
    screen_trend_following,
)
from .sequoia_screens import (
    SEQUOIA_UNAVAILABLE_PATTERNS,
    SEQUOIA_PATTERN_LABELS,
    screen_sequoia,
)
from .value_screens import (
    PriceBand,
    _Fundamentals,
    _evaluate as evaluate_value,
    _roe_pct,
    estimate_price_band,
    load_fundamentals,
    load_pe_median,
    load_universe,
)

CONSTRAINT_VERSION = "MDR-1.1 / 2026-11-12（多维度并列推荐看板 · 新增 Sequoia-X 形态维度）"

# ============================================================================
# 限值常量（唯一来源；文档只登记常量名，不复制数值 —— PRM 20-40）
# ============================================================================

BOARD_DEFAULT_TOP_N = 8          # 每个维度默认展示条数
RESONANCE_MIN_DIMS = 2           # 共振榜要求同时命中的维度数下限

# ---- 风险提示（只提示，不淘汰）----
RISK_PE_QUANTILE_PCT = 80.0      # PE 5 年分位达到此值提示估值偏高
RISK_MAX_NOTES = 3               # 单只标的最多展示几条风险提示

# ---- 质量成长 GARP（Growth at Reasonable Price）----
GARP_MAX_PE = 40.0               # PE 上限（成长股允许高于价值轨道的 25 倍）
GARP_MIN_REV_GROWTH_PCT = 8.0    # 营收增速下限（排除「只降本不增收」的伪成长）
GARP_MIN_NP_GROWTH_PCT = 15.0    # 归母净利润增速下限
GARP_GROWTH_FULL_PCT = 40.0      # 增速打分满分对应值
GARP_MAX_PEG = 1.5               # PEG 上限（超过即成长已被透支）
GARP_PEG_FULL = 0.5              # PEG 打分满分对应值（林奇「极其吸引人」档）
GARP_MIN_ROE_PCT = 12.0          # ROE 下限（成长必须有盈利质量支撑）
GARP_ROE_FULL_PCT = 25.0         # ROE 打分满分对应值
GARP_MIN_MV_YI = 50.0            # 总市值下限（亿元）
GARP_FINANCE_KEYWORDS = ("银行", "保险", "证券", "非银", "多元金融")
GARP_CYCLICAL_KEYWORDS = ("钢铁", "有色", "煤炭", "化工", "石油", "航运", "水泥")

# ---- 资金动能 FLOW ----
FLOW_WINDOW_DAYS = 5             # 主力净流入统计窗口（交易日）
FLOW_MIN_DAYS = 4                # 窗口内最少有效天数（fail-closed）
FLOW_MIN_INFLOW_DAYS = 3         # 净流入天数下限（要求连续性，不看单日暴量）
FLOW_MIN_NET_YI = 0.3            # 累计净流入下限（亿元）
FLOW_NET_FULL_YI = 3.0           # 净流入打分满分对应值（亿元）
FLOW_RETURN_WINDOW = 20          # 不追高的涨幅观察窗口（交易日）
FLOW_MAX_20D_PCT = 30.0          # 窗口涨幅上限（超过即视为追高）
FLOW_AMOUNT_WINDOW = 20          # 成交额均值窗口
FLOW_MIN_AMOUNT_YI = 1.0         # 日均成交额下限（亿元）
FLOW_AMOUNT_FULL_YI = 10.0       # 成交额打分满分对应值（亿元）
# 资金流打折四项（FLOW_MIN_TURNOVER_PCT / FLOW_DISCOUNT_LOW_TURNOVER /
# FLOW_MAX_PE_QUANTILE / FLOW_DISCOUNT_HIGH_VALUATION）唯一来源为 hard_constraints.py，
# 本文件只导入不重定义（SSM 20-10 / PRM 20-40）。
FLOW_PRICE_WINDOW_DAYS = 40      # 价格侧取数窗口（自然日）
FLOW_FLOW_WINDOW_DAYS = 30       # 资金侧取数窗口（自然日）
FLOW_MAX_ABS_NET_YI = 100.0      # 单标的 5 日净流入绝对值上限（亿元），超过视为量纲异常

# ---- 筹码集中 HOLDER ----
HOLDER_MIN_SHRINK_PCT = 5.0      # 股东户数环比下降下限（%）
HOLDER_SHRINK_FULL_PCT = 25.0    # 户数降幅打分满分对应值
HOLDER_MIN_COUNT = 1000          # 股东户数下限（过少属微盘壳资源）
HOLDER_AVG_MV_FULL_WAN = 100.0   # 户均持股市值满分对应值（万元）

# ---- 可转债价位（债性资产的下行保护与上行天花板）----
CB_PAR_VALUE = 100.0             # 债底：面值（未计应计利息，保守口径）
CB_FORCE_REDEEM_CONV_VALUE = 130.0  # 强赎触发对应的转股价值（正股达转股价 130%）

# ============================================================================
# 维度登记表（label / 持有期 / 锚 / 信号来源 / 为何不可合并）
# ============================================================================

@dataclass(frozen=True)
class DimensionSpec:
    """一个选股维度的静态描述（决定它在看板上的标题与「不可合并」理由）。"""

    key: str
    label: str
    horizon: str
    anchor: str
    signal: str
    why_separate: str


DIMENSION_SPECS: dict[str, DimensionSpec] = {
    "value": DimensionSpec(
        key="value",
        label="价值投资",
        horizon="1–3 年",
        anchor="内在价值（DCF / 金融 PB-ROE 戈登锚）与安全边际",
        signal="财务与估值（PE/PB/ROE/现金流/折现）",
        why_separate="回报来自「价格回归价值」，持有期以年计；与趋势/资金的时间尺度不可通约。",
    ),
    "dividend": DimensionSpec(
        key="dividend",
        label="红利低估值",
        horizon="1–3 年",
        anchor="股息率与分红可持续性（现金流验证）",
        signal="现金分红 + 估值分位 + 利润含金量",
        why_separate="收益来自现金分派而非价格变化；分红连续性、负债率等口径与 DCF 轨道不共享。",
    ),
    "garp": DimensionSpec(
        key="garp",
        label="质量成长（GARP）",
        horizon="1–2 年",
        anchor="PEG（估值 ÷ 盈利增速）",
        signal="年报营收/利润增速 + ROE + 经营现金流",
        why_separate="价值轨道把 PE>VALUE_MAX_PE_TTM 一律否决，成长轨道允许高 PE 但要求高增速补偿；"
                     "两条轨道的估值上限互斥，合并会让成长股被价值闸门系统性误杀。",
    ),
    "holder": DimensionSpec(
        key="holder",
        label="筹码集中",
        horizon="1–2 季度",
        anchor="股东户数环比（户数下降 = 筹码向大户集中）",
        signal="股东户数 / 户均持股市值",
        why_separate="信号来源是股东结构而非价格或财务，更新频率为季度；"
                     "与估值、趋势的时点与量纲都不同，无法折算到同一把尺子。",
    ),
    "trend": DimensionSpec(
        key="trend",
        label="趋势跟随",
        horizon="2–8 周",
        anchor="均线结构（Stage-2 突破）与动量",
        signal="价格、均线、量比",
        why_separate="收益来自趋势延续而非价值回归，持有期以周计；"
                     "与年计的价值信号合成会让「便宜但下跌」被「昂贵但强势」抵消。",
    ),
    "flow": DimensionSpec(
        key="flow",
        label="资金动能",
        horizon="1–4 周",
        anchor="主力净流入的持续性与承接强度",
        signal="fund_flow_daily 主力净额 + 换手 + 20 日涨幅",
        why_separate="资金流是「果」不是「因」（SSM 20-10），只能作为独立的行为面维度；"
                     "并入价值总分等于把派发对手盘当成利好。",
    ),
    "sequoia": DimensionSpec(
        key="sequoia",
        label="Sequoia-X 形态",
        horizon="1–6 周",
        anchor="形态与量价结构（高旗形/海龟/涨停洗盘/均线量能/趋势跌停/RPS）",
        signal="日 K 线形态 + 量能 + 横截面 RPS 分位",
        why_separate="趋势维度要求「不追高、量比 ≤ 上限、回撤 ≤ 上限」，"
                     "而 Sequoia-X 的涨停洗盘、上升趋势跌停、高旗形整理恰好发生在放量/回撤/"
                     "涨停附近，两条轨道的入场条件互相否决；并入趋势维度会把逆势形态全部筛掉。",
    ),
}

DIMENSION_ORDER: tuple[str, ...] = (
    "value", "dividend", "garp", "holder", "trend", "sequoia", "flow",
)

CB_DIMENSION_KEY = "cb"
CB_SPEC = DimensionSpec(
    key=CB_DIMENSION_KEY,
    label="可转债双低",
    horizon="1–3 季度",
    anchor="双低值（价格 + 转股溢价率）",
    signal="cb_bond_daily 转债价格 / 转股价值 / 评级 / 规模",
    why_separate="转债有债底、强赎条款与转股价值锚，属独立资产类别，"
                 "禁止与股票混池打分、禁止参与股票共振（SSM 25-70）。",
)

# ============================================================================
# 结果结构
# ============================================================================

@dataclass
class DimensionHit:
    """某只标的在某一个维度上的推荐结果（含推荐原因与风险提示）。"""

    symbol: str
    dimension: str
    score: float
    name: str = ""
    industry: str = ""
    tag: str = ""
    reasons: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    risk_notes: list[str] = field(default_factory=list)
    price_band: PriceBand | None = None
    price_note: str = ""

    def reason_text(self) -> str:
        return " / ".join(self.reasons)

    def risk_text(self) -> str:
        return " / ".join(self.risk_notes)

    def price_text(self) -> str:
        """价值价位评估文本（股票走内在价值锚，转债走债底/强赎线）。"""
        if self.price_note:
            return self.price_note
        if self.price_band is not None:
            return self.price_band.text()
        return ""


@dataclass
class DimensionResult:
    """一个维度的完整结果：命中列表 + 闸门计数 + 淘汰归因 + 口径说明。"""

    key: str
    label: str
    horizon: str
    anchor: str
    signal: str
    why_separate: str
    hits: list[DimensionHit] = field(default_factory=list)
    screened: int = 0
    passed: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def audit_line(self) -> str:
        if not self.rejected:
            return f"候选 {self.screened:,} 只 → 命中 {self.passed:,} 只"
        top = sorted(self.rejected.items(), key=lambda kv: kv[1], reverse=True)[:4]
        detail = "；".join(f"{k} {v:,} 只" for k, v in top)
        return f"候选 {self.screened:,} 只 → 命中 {self.passed:,} 只｜主要淘汰归因：{detail}"


@dataclass
class ResonanceEntry:
    """跨维度共振标的（同一标的在多个维度同日命中）。"""

    symbol: str
    name: str
    industry: str
    hits: list[DimensionHit]

    @property
    def count(self) -> int:
        return len(self.hits)

    def dims_text(self) -> str:
        return " / ".join(
            f"{h.tag or DIMENSION_SPECS[h.dimension].label}({h.score:.1f})" for h in self.hits
        )


@dataclass
class MultiDimBoard:
    """多维度推荐看板的总结果。"""

    trade_date: str
    universe: int
    gated: int
    dimensions: dict[str, DimensionResult] = field(default_factory=dict)
    cb_board: DimensionResult | None = None
    resonance: list[ResonanceEntry] = field(default_factory=list)

    def dimension_list(self) -> list[DimensionResult]:
        return [self.dimensions[k] for k in DIMENSION_ORDER if k in self.dimensions]


# ============================================================================
# 工具函数
# ============================================================================

def _clip(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _bump(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1


def _growth_pct(cur: float | None, prev: float | None) -> float | None:
    """同比增长率（%）；任一缺失或上期为负/零时返回 None（不做插值）。"""
    if cur is None or prev is None:
        return None
    if prev <= 0:
        return None
    return (cur / prev - 1.0) * 100.0


def _match_any(industry: str, keywords: Sequence[str]) -> bool:
    ind = industry or ""
    return any(k in ind for k in keywords)


def _new_result(key: str) -> DimensionResult:
    spec = DIMENSION_SPECS.get(key, CB_SPEC)
    return DimensionResult(
        key=spec.key, label=spec.label, horizon=spec.horizon,
        anchor=spec.anchor, signal=spec.signal, why_separate=spec.why_separate,
    )


def _risk_notes(snap, extra: Sequence[str] | None = None) -> list[str]:
    """生成风险提示（daily_stock_analysis 式「先说不利面」）。缺失字段不提示。"""
    notes: list[str] = []
    if snap is not None:
        if snap.pe_quantile is not None and snap.pe_quantile >= RISK_PE_QUANTILE_PCT:
            notes.append(f"PE 处 5 年分位 {snap.pe_quantile:.0f}%（估值偏高）")
        if snap.turnover_rate is not None and snap.turnover_rate >= TURNOVER_HOT_PCT:
            notes.append(f"换手 {snap.turnover_rate:.2f}%（交易过热）")
        if snap.vol_ratio is not None and snap.vol_ratio >= VOL_RATIO_HOT:
            notes.append(f"量比 {snap.vol_ratio:.2f}（放量异动）")
        if snap.stage == "Stage4-下跌期":
            notes.append("跌破 MA200 且均线下行（Stage4 下跌期）")
    for text in extra or ():
        if text:
            notes.append(text)
    return notes[:RISK_MAX_NOTES]


@dataclass
class _BoardContext:
    """各维度共享的取数结果（一次查询多处复用，避免重复扫全市场）。"""

    conn: object
    trade_date: date | str
    universe: dict[str, tuple[str, str]]
    snaps: dict
    funds: dict[str, _Fundamentals]
    gated: set[str]

    def name_of(self, symbol: str) -> str:
        return self.universe.get(symbol, ("", ""))[0]

    def industry_of(self, symbol: str) -> str:
        return self.universe.get(symbol, ("", ""))[1]


# ============================================================================
# 维度一：价值投资（适配 value_screens._evaluate，不复制判定）
# ============================================================================

def _dim_value(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    res = _new_result("value")
    hits: list[DimensionHit] = []
    res.screened = len(ctx.gated)

    for sym in sorted(ctx.gated):
        snap = ctx.snaps.get(sym)
        if snap is None:
            _bump(res.rejected, "估值快照缺失")
            continue
        hit, why = evaluate_value(
            sym, snap, ctx.funds.get(sym, _Fundamentals()),
            ctx.name_of(sym), ctx.industry_of(sym),
        )
        if hit is None:
            _bump(res.rejected, why)
            continue
        hits.append(DimensionHit(
            symbol=sym,
            dimension="value",
            score=hit.score,
            name=hit.name or ctx.name_of(sym),
            industry=hit.industry or ctx.industry_of(sym),
            tag=hit.label,
            reasons=list(hit.reasons),
            metrics=dict(hit.metrics),
            risk_notes=_risk_notes(snap),
        ))

    res.passed = len(hits)
    hits.sort(key=lambda h: h.score, reverse=True)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("六层判定（估值→质量→现金流→内在价值→筹码）全部由 value_screens._evaluate 给出")
    return res


# ============================================================================
# 维度二：红利低估值（适配 strategy_screens.screen_dividend）
# ============================================================================

def _dim_dividend(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    res = _new_result("dividend")
    raw = screen_dividend(ctx.conn, ctx.trade_date, None)
    gated = ctx.gated
    res.screened = len(gated)
    hits: list[DimensionHit] = []
    for h in raw:
        if h.symbol not in gated:
            continue
        hits.append(DimensionHit(
            symbol=h.symbol,
            dimension="dividend",
            score=h.score,
            name=h.name or ctx.name_of(h.symbol),
            industry=ctx.industry_of(h.symbol),
            reasons=list(h.reasons),
            metrics=dict(h.metrics),
            risk_notes=_risk_notes(ctx.snaps.get(h.symbol)),
        ))
    res.passed = len(hits)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("股息率 / 分红连续性 / PE 分位 / 利润含金量 / ROE 稳定性 / 杠杆由 strategy_screens 判定")
    return res


# ============================================================================
# 维度三：质量成长 GARP（新增维度，与价值轨道的估值上限互斥）
# ============================================================================

def _dim_garp(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    """以合理价格买成长：营收与利润双增长 + PEG 可控 + ROE 达标 + 经营现金流为正。

    与价值轨道的区别：价值轨道 PE > VALUE_MAX_PE_TTM 一律否决；
    本维度允许更高 PE，但必须由盈利增速补偿（PEG ≤ 上限）。
    金融业（增速由资产负债规模驱动）与强周期行业（林奇明示 PEG 不适用）排除。
    """
    res = _new_result("garp")
    hits: list[DimensionHit] = []
    res.screened = len(ctx.gated)

    for sym in sorted(ctx.gated):
        snap = ctx.snaps.get(sym)
        f = ctx.funds.get(sym)
        industry = ctx.industry_of(sym)
        name = ctx.name_of(sym)

        if snap is None or f is None:
            _bump(res.rejected, "估值/财务缺失")
            continue
        if _match_any(industry, GARP_FINANCE_KEYWORDS):
            _bump(res.rejected, "金融业（增速由规模驱动，PEG 失真）")
            continue
        if _match_any(industry, GARP_CYCLICAL_KEYWORDS):
            _bump(res.rejected, "强周期行业（PEG 不适用）")
            continue

        pe, mv = snap.pe_ttm, snap.total_mv
        if pe is None or pe <= 0:
            _bump(res.rejected, "PE 无效")
            continue
        if pe > GARP_MAX_PE:
            _bump(res.rejected, "PE 超成长上限")
            continue
        if mv is None or mv < GARP_MIN_MV_YI:
            _bump(res.rejected, "市值不足")
            continue

        rev_g = _growth_pct(f.rev_cur, f.rev_prev)
        np_g = _growth_pct(f.np_cur, f.np_prev)
        if rev_g is None or np_g is None:
            _bump(res.rejected, "营收/利润增速缺失")
            continue
        if rev_g < GARP_MIN_REV_GROWTH_PCT:
            _bump(res.rejected, "营收增速不足")
            continue
        if np_g < GARP_MIN_NP_GROWTH_PCT:
            _bump(res.rejected, "利润增速不足")
            continue

        roe = _roe_pct(f.np_cur, f.eq_cur)
        if roe is None:
            _bump(res.rejected, "ROE 缺失")
            continue
        if roe < GARP_MIN_ROE_PCT:
            _bump(res.rejected, "ROE 不足")
            continue
        if f.ocf_cur is None or f.ocf_cur <= 0:
            _bump(res.rejected, "经营现金流为负")
            continue

        peg = pe / np_g
        if peg > GARP_MAX_PEG:
            _bump(res.rejected, "PEG 超上限")
            continue

        s_peg = _clip((GARP_MAX_PEG - peg) / (GARP_MAX_PEG - GARP_PEG_FULL)) * 45.0
        s_growth = _clip(np_g / GARP_GROWTH_FULL_PCT) * 30.0
        s_roe = _clip(roe / GARP_ROE_FULL_PCT) * 25.0
        score = round(min(100.0, s_peg + s_growth + s_roe), 1)

        extra = []
        if np_g > GARP_GROWTH_FULL_PCT:
            extra.append("增速取最近两个年报，低基数年份会放大增速")

        hits.append(DimensionHit(
            symbol=sym,
            dimension="garp",
            score=score,
            name=name,
            industry=industry,
            tag="质量成长",
            reasons=[
                f"PEG {peg:.2f}（PE {pe:.1f} ÷ 利润增速 {np_g:.1f}%）",
                f"营收增速 {rev_g:+.1f}% / 归母净利增速 {np_g:+.1f}%",
                f"ROE {roe:.1f}%",
                f"经营现金流 {f.ocf_cur / 1e8:.1f} 亿（为正）",
                f"市值 {mv:.0f} 亿",
            ],
            metrics={
                "pe": pe, "peg": round(peg, 2), "rev_growth_pct": round(rev_g, 1),
                "np_growth_pct": round(np_g, 1), "roe_pct": round(roe, 1),
                "ocf_yi": round(f.ocf_cur / 1e8, 2), "total_mv_yi": mv,
            },
            risk_notes=_risk_notes(snap, extra),
        ))

    res.passed = len(hits)
    hits.sort(key=lambda h: h.score, reverse=True)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("增速只取年报（12-31），禁止混用季报；金融业与强周期行业排除")
    return res


# ============================================================================
# 维度四：筹码集中（新增维度，信号来源为股东结构）
# ============================================================================

def _dim_holder(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    """股东户数环比下降 = 散户离场、筹码向大户集中。

    与价值轨道「户数暴增否决」的区别：本维度把户数变化当**主信号**而非辅助项，
    并要求户数绝对值与户均持股市值同时达标，避免微盘壳资源的高噪声集中。
    """
    res = _new_result("holder")
    hits: list[DimensionHit] = []
    res.screened = len(ctx.gated)

    for sym in sorted(ctx.gated):
        snap = ctx.snaps.get(sym)
        f = ctx.funds.get(sym)
        if snap is None or f is None:
            _bump(res.rejected, "估值/户数缺失")
            continue

        chg = f.holder_change_pct
        cnt = f.holder_count
        mv = snap.total_mv
        if chg is None or cnt is None:
            _bump(res.rejected, "股东户数缺失")
            continue
        if cnt < HOLDER_MIN_COUNT:
            _bump(res.rejected, "股东户数过少（微盘壳资源）")
            continue
        if mv is None or mv <= 0:
            _bump(res.rejected, "市值缺失")
            continue
        if chg > -HOLDER_MIN_SHRINK_PCT:
            _bump(res.rejected, "户数未明显下降")
            continue

        avg_mv_wan = mv * 1e4 / cnt
        s_shrink = _clip(-chg / HOLDER_SHRINK_FULL_PCT) * 60.0
        s_depth = _clip(avg_mv_wan / HOLDER_AVG_MV_FULL_WAN) * 40.0
        score = round(min(100.0, s_shrink + s_depth), 1)

        hits.append(DimensionHit(
            symbol=sym,
            dimension="holder",
            score=score,
            name=ctx.name_of(sym),
            industry=ctx.industry_of(sym),
            tag="筹码集中",
            reasons=[
                f"股东户数 {cnt:,.0f} 户，环比 {chg:+.1f}%（散户离场、筹码集中）",
                f"户均持股市值 {avg_mv_wan:.1f} 万元",
                f"总市值 {mv:.0f} 亿",
            ],
            metrics={
                "holder_count": cnt, "holder_change_pct": round(chg, 2),
                "avg_holder_mv_wan": round(avg_mv_wan, 1), "total_mv_yi": mv,
            },
            risk_notes=_risk_notes(snap),
        ))

    res.passed = len(hits)
    hits.sort(key=lambda h: h.score, reverse=True)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("股东户数仅两期覆盖，一期缺失即淘汰（本维度为专门筹码维度，与价值轨道例外口径不同）")
    return res


# ============================================================================
# 维度五：趋势跟随（适配 strategy_screens.screen_trend_following）
# ============================================================================

def _dim_trend(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    res = _new_result("trend")
    raw = screen_trend_following(ctx.conn, ctx.trade_date, None)
    gated = ctx.gated
    res.screened = len(gated)
    hits: list[DimensionHit] = []
    for h in raw:
        if h.symbol not in gated:
            continue
        hits.append(DimensionHit(
            symbol=h.symbol,
            dimension="trend",
            score=h.score,
            name=h.name or ctx.name_of(h.symbol),
            industry=ctx.industry_of(h.symbol),
            reasons=list(h.reasons),
            metrics=dict(h.metrics),
            risk_notes=_risk_notes(ctx.snaps.get(h.symbol)),
        ))
    res.passed = len(hits)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("多头排列 / 均线上行 / 动量 / 相对强度 / 不追高 / 量能健康 / 流动性由 strategy_screens 判定")
    return res


# ============================================================================
# 维度六：Sequoia-X 形态（适配 sequoia_screens.screen_sequoia）
# ============================================================================

def _dim_sequoia(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    res = _new_result("sequoia")
    raw = screen_sequoia(ctx.conn, ctx.trade_date, None)
    gated = ctx.gated
    res.screened = len(gated)
    hits: list[DimensionHit] = []
    for h in raw:
        if h.symbol not in gated:
            continue
        snap = ctx.snaps.get(h.symbol)
        hits.append(DimensionHit(
            symbol=h.symbol,
            dimension="sequoia",
            score=h.score,
            name=ctx.name_of(h.symbol),
            industry=ctx.industry_of(h.symbol),
            tag=h.tag,
            reasons=list(h.reasons),
            metrics=dict(h.metrics),
            risk_notes=_risk_notes(snap),
        ))
    res.passed = len(hits)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("形态与量价判定由 sequoia_screens 给出；同一标的多条形态命中合并为一条，"
                     "分值按命中策略固定分累加封顶，不做加权")
    if SEQUOIA_UNAVAILABLE_PATTERNS:
        labels = "、".join(SEQUOIA_PATTERN_LABELS[p] for p in SEQUOIA_UNAVAILABLE_PATTERNS)
        res.notes.append(f"{labels} 策略依赖公告表，本地无 announcements 表，本轮未实现（fail-closed）")
    return res


# ============================================================================
# 维度七：资金动能（新增维度，信号来源为主力资金行为）
# ============================================================================

def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", (table,)
    ).fetchone()
    return bool(row and row[0])


def _load_flow(conn, trade_date: date | str) -> dict[str, dict]:
    """一次取回资金动能维度所需字段：主力净流入 + 换手 + 20 日涨幅 + 成交额。"""
    rows = conn.execute(
        f"""
        WITH k AS (
            SELECT symbol, "close" AS c, turnover_rate AS t, amount AS a,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {FLOW_PRICE_WINDOW_DAYS} DAY
        ), ff AS (
            SELECT symbol, main_amount,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM fund_flow_daily
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {FLOW_FLOW_WINDOW_DAYS} DAY
        ), fa AS (
            SELECT symbol,
                   SUM(CASE WHEN rn <= {FLOW_WINDOW_DAYS} THEN main_amount END) AS net5,
                   COUNT(CASE WHEN rn <= {FLOW_WINDOW_DAYS} THEN main_amount END) AS n5,
                   SUM(CASE WHEN rn <= {FLOW_WINDOW_DAYS} AND main_amount > 0
                            THEN 1 ELSE 0 END) AS pos5
            FROM ff GROUP BY symbol
        ), pa AS (
            SELECT symbol,
                   MAX(CASE WHEN rn = 1 THEN c END) AS close_now,
                   MAX(CASE WHEN rn = 1 THEN t END) AS turnover,
                   MAX(CASE WHEN rn = {FLOW_RETURN_WINDOW + 1} THEN c END) AS close_base,
                   AVG(CASE WHEN rn <= {FLOW_AMOUNT_WINDOW} THEN a END) AS amt,
                   COUNT(CASE WHEN rn <= {FLOW_AMOUNT_WINDOW} THEN a END) AS n_amt
            FROM k GROUP BY symbol
        )
        SELECT pa.symbol, pa.close_now, pa.turnover, pa.close_base,
               pa.amt, pa.n_amt, fa.net5, fa.n5, fa.pos5
        FROM pa LEFT JOIN fa ON fa.symbol = pa.symbol
        """,
        (trade_date,) * 4,
    ).fetchall()

    out: dict[str, dict] = {}
    for (sym, close_now, turnover, close_base, amt, n_amt, net5, n5, pos5) in rows:
        out[sym] = {
            "close": close_now,
            "turnover": turnover,
            "close_base": close_base,
            "amt": amt,
            "n_amt": int(n_amt or 0),
            "net5": net5,
            "n5": int(n5 or 0),
            "pos5": int(pos5 or 0),
        }
    return out


def _dim_flow(ctx: _BoardContext, top_n: int | None, flow: dict[str, dict]) -> DimensionResult:
    """主力资金持续净流入 + 量能健康 + 不追高。

    SSM 20-10 强制打折：换手过低（无承接）× 系数、PE 分位过高（接盘）× 系数。
    因此本维度分数禁止直接按净流入绝对值给出。
    """
    res = _new_result("flow")
    hits: list[DimensionHit] = []
    res.screened = len(ctx.gated)

    for sym in sorted(ctx.gated):
        row = flow.get(sym)
        snap = ctx.snaps.get(sym)
        if row is None or snap is None:
            _bump(res.rejected, "行情/资金流缺失")
            continue

        net5 = row["net5"]
        if net5 is None or row["n5"] < FLOW_MIN_DAYS:
            _bump(res.rejected, "主力资金数据不足")
            continue

        net_yi = float(net5) / 1e8
        if abs(net_yi) > FLOW_MAX_ABS_NET_YI:
            _bump(res.rejected, "资金流数据量纲异常")
            continue
        if net_yi < FLOW_MIN_NET_YI:
            _bump(res.rejected, "累计净流入不足")
            continue
        if row["pos5"] < FLOW_MIN_INFLOW_DAYS:
            _bump(res.rejected, "净流入不连续")
            continue

        turnover = row["turnover"]
        if turnover is None:
            _bump(res.rejected, "换手率缺失")
            continue
        if turnover < TURNOVER_DEAD:
            _bump(res.rejected, "换手过低（死水）")
            continue
        if turnover >= TURNOVER_HOT_PCT:
            _bump(res.rejected, "换手过热")
            continue

        close_now, close_base = row["close"], row["close_base"]
        if not close_now or not close_base or close_base <= 0:
            _bump(res.rejected, "行情样本不足")
            continue
        ret20 = (close_now / close_base - 1.0) * 100.0
        if ret20 > FLOW_MAX_20D_PCT:
            _bump(res.rejected, "20 日涨幅过大（追高）")
            continue

        amt, n_amt = row["amt"], row["n_amt"]
        if amt is None or n_amt < FLOW_AMOUNT_WINDOW - 5:
            _bump(res.rejected, "成交额样本不足")
            continue
        avg_amount_yi = float(amt) / 1e8
        if avg_amount_yi < FLOW_MIN_AMOUNT_YI:
            _bump(res.rejected, "日均成交额不足")
            continue

        s_net = _clip(net_yi / FLOW_NET_FULL_YI) * 45.0
        s_persist = _clip(row["pos5"] / FLOW_WINDOW_DAYS) * 30.0
        s_amount = _clip(avg_amount_yi / FLOW_AMOUNT_FULL_YI) * 25.0
        score = s_net + s_persist + s_amount

        discounts: list[str] = []
        if turnover < FLOW_MIN_TURNOVER_PCT:
            score *= FLOW_DISCOUNT_LOW_TURNOVER
            discounts.append(f"低换手打折×{FLOW_DISCOUNT_LOW_TURNOVER:.1f}（无承接）")
        pe_q = snap.pe_quantile
        if pe_q is not None and pe_q > FLOW_MAX_PE_QUANTILE:
            score *= FLOW_DISCOUNT_HIGH_VALUATION
            discounts.append(f"高分位打折×{FLOW_DISCOUNT_HIGH_VALUATION:.1f}（高位流入）")

        hits.append(DimensionHit(
            symbol=sym,
            dimension="flow",
            score=round(min(100.0, score), 1),
            name=ctx.name_of(sym),
            industry=ctx.industry_of(sym),
            tag="资金动能",
            reasons=[
                f"{FLOW_WINDOW_DAYS} 日主力净流入 {net_yi:+.2f} 亿（{row['pos5']}/{row['n5']} 日净流入）",
                f"换手 {turnover:.2f}% / 20 日均额 {avg_amount_yi:.1f} 亿",
                f"20 日涨幅 {ret20:+.1f}%（未追高）",
                *discounts,
            ],
            metrics={
                "main_net_yi": round(net_yi, 2),
                "inflow_days": row["pos5"],
                "turnover": round(float(turnover), 2),
                "avg_amount_yi": round(avg_amount_yi, 2),
                "ret20_pct": round(ret20, 1),
                "pe_quantile": round(pe_q, 1) if pe_q is not None else None,
            },
            risk_notes=_risk_notes(snap),
        ))

    res.passed = len(hits)
    hits.sort(key=lambda h: h.score, reverse=True)
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("主力净流入取 fund_flow_daily.main_amount（元），不使用存在量纲污染的 main_pct 列")
    return res


# ============================================================================
# 独立资产维度：可转债双低（单列，不参与股票共振）
# ============================================================================

def _cb_price_text(metrics: dict) -> str:
    """转债的价位评估：债底（面值）与强赎线（转股价值 130）之间定位。

    转债不能用 DCF —— 它的现金流是票息与本金的合同义务，与正股经营无关；
    下行保护来自债底，上行天花板来自强赎条款，因此价位必须按这两个硬锚判断。
    """
    price = metrics.get("price")
    conv = metrics.get("conv_value")
    if price is None or conv is None or price <= 0 or conv <= 0:
        return "价位缺失（转债价格或转股价值为空，不得作为买入依据）"
    down = (price / CB_PAR_VALUE - 1.0) * 100.0
    up = (CB_FORCE_REDEEM_CONV_VALUE / conv - 1.0) * 100.0
    if price <= CB_PAR_VALUE:
        pos = "已跌破面值，债底保护充分"
    elif down <= 10.0:
        pos = "贴近债底，下行空间有限"
    elif up >= 30.0:
        pos = "距强赎线尚有空间"
    else:
        pos = "已接近强赎线，上行空间被压缩"
    return (f"债价 {price:.2f}（相对面值 {down:+.1f}%）｜转股价值 {conv:.2f}"
            f"｜正股再涨 {up:+.1f}% 触及强赎（转股价值 {CB_FORCE_REDEEM_CONV_VALUE:.0f}）"
            f"｜{pos}")


def _dim_cb(ctx: _BoardContext, top_n: int | None) -> DimensionResult:
    res = _new_result(CB_DIMENSION_KEY)
    raw = screen_cb_double_low(ctx.conn, ctx.trade_date)
    row = ctx.conn.execute(
        """
        SELECT COUNT(*) FROM cb_bond_daily
        WHERE date = (SELECT MAX(date) FROM cb_bond_daily WHERE date <= CAST(? AS DATE))
        """,
        (ctx.trade_date,),
    ).fetchone()
    res.screened = int(row[0]) if row and row[0] else len(raw)
    res.passed = len(raw)
    hits = [
        DimensionHit(
            symbol=h.symbol,
            dimension=CB_DIMENSION_KEY,
            score=h.score,
            name=h.name,
            industry="可转债",
            tag="可转债",
            reasons=list(h.reasons),
            metrics=dict(h.metrics),
            risk_notes=["转股价取当前快照，历史调整日（分红送股）的转股价值与溢价率带偏差"],
            price_note=_cb_price_text(h.metrics),
        )
        for h in raw
    ]
    res.hits = hits[:top_n] if top_n else hits
    res.notes.append("基准日单独取 cb_bond_daily 最新日（与股票基准日不必同日），溢价率由本地自算")
    return res


# ============================================================================
# 共振榜：同日多维度命中（提示，不是合并打分）
# ============================================================================

def build_resonance(
    board_dims: dict[str, DimensionResult],
    min_dims: int = RESONANCE_MIN_DIMS,
) -> list[ResonanceEntry]:
    """统计同一标的在多少个股票维度上同日命中；转债不参与（SSM 25-70）。"""
    by_symbol: dict[str, list[DimensionHit]] = {}
    for key, res in board_dims.items():
        if key == CB_DIMENSION_KEY:
            continue
        for h in res.hits:
            by_symbol.setdefault(h.symbol, []).append(h)

    entries: list[ResonanceEntry] = []
    for sym, hits in by_symbol.items():
        if len(hits) < min_dims:
            continue
        hits.sort(key=lambda h: h.score, reverse=True)
        entries.append(ResonanceEntry(
            symbol=sym,
            name=hits[0].name,
            industry=hits[0].industry,
            hits=hits,
        ))
    entries.sort(key=lambda e: (e.count, sum(h.score for h in e.hits)), reverse=True)
    return entries


# ============================================================================
# 主入口
# ============================================================================

def _attach_price_bands(ctx: _BoardContext, dims: dict[str, DimensionResult]) -> None:
    """给各维度已展示的命中标的补上价值价位评估。

    同一只票可能同时出现在多个维度，价位锚必须完全一致（统一走 value_screens
    的 estimate_price_band 三级回退），否则同一标的会出现两个目标价。
    """
    hits = [h for res in dims.values() for h in res.hits]
    if not hits:
        return
    symbols = sorted({h.symbol for h in hits})
    pe_medians = load_pe_median(ctx.conn, ctx.trade_date, symbols)
    for h in hits:
        snap = ctx.snaps.get(h.symbol)
        if snap is None:
            continue
        h.price_band = estimate_price_band(
            snap,
            ctx.funds.get(h.symbol),
            ctx.industry_of(h.symbol),
            pe_medians.get(h.symbol),
        )


def _resolve_trade_date(conn, trade_date: date | str | None) -> date | str:
    if trade_date is not None:
        return trade_date
    row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
    if not row or row[0] is None:
        raise RuntimeError("bars_1d 为空，无法构建多维度看板")
    return row[0]


def build_board(
    conn,
    trade_date: date | str | None = None,
    top_n: int | None = BOARD_DEFAULT_TOP_N,
    dimensions: Sequence[str] | None = None,
) -> MultiDimBoard:
    """构建多维度推荐看板（主入口）。

    流程：股票池 → C1–C7 闸门（只跑一次）→ 各维度独立筛选打分 → 共振统计。
    未过闸标的不会出现在任何股票维度中（SSM 00-30）。
    """
    td = _resolve_trade_date(conn, trade_date)
    keys = tuple(dimensions) if dimensions else DIMENSION_ORDER + (CB_DIMENSION_KEY,)

    universe = load_universe(conn, td, None)
    codes = list(universe.keys())
    snaps = load_snapshot(conn, td, codes)
    gate = apply_hard_constraints(conn, td, codes, snapshot=snaps)
    funds = load_fundamentals(conn, td, None)

    ctx = _BoardContext(
        conn=conn,
        trade_date=td,
        universe=universe,
        snaps=snaps,
        funds=funds,
        gated=set(gate.passed),
    )

    dims: dict[str, DimensionResult] = {}
    if "value" in keys:
        dims["value"] = _dim_value(ctx, top_n)
    if "dividend" in keys:
        dims["dividend"] = _dim_dividend(ctx, top_n)
    if "garp" in keys:
        dims["garp"] = _dim_garp(ctx, top_n)
    if "holder" in keys:
        dims["holder"] = _dim_holder(ctx, top_n)
    if "trend" in keys:
        dims["trend"] = _dim_trend(ctx, top_n)
    if "sequoia" in keys:
        dims["sequoia"] = _dim_sequoia(ctx, top_n)
    if "flow" in keys:
        flow = _load_flow(conn, td) if _table_exists(conn, "fund_flow_daily") else {}
        dims["flow"] = _dim_flow(ctx, top_n, flow)

    cb = _dim_cb(ctx, top_n) if CB_DIMENSION_KEY in keys else None

    _attach_price_bands(ctx, dims)

    return MultiDimBoard(
        trade_date=str(td),
        universe=len(codes),
        gated=len(gate.passed),
        dimensions=dims,
        cb_board=cb,
        resonance=build_resonance(dims),
    )


def screen_multi_dim(conn, trade_date=None, top_n=BOARD_DEFAULT_TOP_N) -> MultiDimBoard:
    """兼容式入口：与 build_board 同义，返回 MultiDimBoard。"""
    return build_board(conn, trade_date, top_n)


# ============================================================================
# 看板渲染
# ============================================================================

def format_board(board: MultiDimBoard, top_n: int | None = None) -> list[str]:
    """把看板渲染成可读文本（供 _cli 与报告层复用）。"""
    lines: list[str] = [
        f"多维度推荐看板 {CONSTRAINT_VERSION}",
        f"基准日 {board.trade_date}｜股票池 {board.universe:,} 只 → 过 C1–C7 闸门 {board.gated:,} 只",
        "说明：各维度独立判定、独立排序，禁止加权合并成单一总分（理由见文末）。",
    ]

    for idx, res in enumerate(board.dimension_list(), start=1):
        lines.append("")
        lines.append(f"【维度 {idx}｜{res.label}】持有期 {res.horizon} · 锚：{res.anchor}")
        lines.append(f"  信号：{res.signal}")
        lines.append(f"  {res.audit_line()}")
        if not res.hits:
            lines.append("  （本维度无命中）")
            continue
        shown = res.hits[:top_n] if top_n else res.hits
        for rank, h in enumerate(shown, start=1):
            tag = f"［{h.tag}］" if h.tag else ""
            lines.append(
                f"  {rank:>2}. {h.symbol} {h.name}({h.industry or '—'}) 得分 {h.score:.1f} {tag}"
            )
            lines.append(f"      推荐原因：{h.reason_text()}")
            if h.price_text():
                lines.append(f"      价位评估：{h.price_text()}")
            if h.risk_notes:
                lines.append(f"      风险提示：{h.risk_text()}")
        if len(res.hits) > len(shown):
            lines.append(f"      …… 另有 {len(res.hits) - len(shown)} 只命中未展示")
        for note in res.notes:
            lines.append(f"  口径：{note}")

    if board.cb_board is not None:
        res = board.cb_board
        lines.append("")
        lines.append(f"【独立资产｜{res.label}】持有期 {res.horizon} · 锚：{res.anchor}")
        lines.append(f"  {res.audit_line()}（转债榜单独取基准日，不与股票混池）")
        if not res.hits:
            lines.append("  （本维度无命中）")
        for rank, h in enumerate(res.hits, start=1):
            lines.append(f"  {rank:>2}. {h.symbol} {h.name} 得分 {h.score:.1f}")
            lines.append(f"      推荐原因：{h.reason_text()}")
            if h.price_text():
                lines.append(f"      价位评估：{h.price_text()}")
            if h.risk_notes:
                lines.append(f"      风险提示：{h.risk_text()}")
        for note in res.notes:
            lines.append(f"  口径：{note}")

    lines.append("")
    lines.append("【跨维度共振】同一标的在多个维度同日命中（提示，不是合并打分）")
    if not board.resonance:
        lines.append("  （无共振标的）")
    for e in board.resonance:
        lines.append(
            f"  {e.symbol} {e.name}({e.industry or '—'}) 命中 {e.count} 个维度：{e.dims_text()}"
        )

    lines.append("")
    lines.append("【为什么分维度而不是合成一个总分】")
    for key in DIMENSION_ORDER:
        spec = DIMENSION_SPECS[key]
        lines.append(f"  · {spec.label}（{spec.horizon}）：{spec.why_separate}")
    lines.append(f"  · {CB_SPEC.label}（{CB_SPEC.horizon}）：{CB_SPEC.why_separate}")
    lines.append("  结论：持有期、锚、量纲三者互不可通约，合并会互相抵消，故并列输出。")
    return lines


def _cli() -> None:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with connect(read_only=True) as conn:
        board = build_board(conn)
        for line in format_board(board):
            print(line)


if __name__ == "__main__":
    _cli()