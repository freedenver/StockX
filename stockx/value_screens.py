"""stockx/value_screens.py — M2 价值投资筛选层：质量价值 / 深度价值（VS-1.0）

【01 模块定位】
  层归属：M2 股票池层的「价值选股」子层，位置在硬约束闸门（C1–C7）之后、评分合成之前。
  上游依赖：stockx/db.py（connect）、stockx/hard_constraints.py（C1–C7 闸门 / 常量 / amount_to_yi）。
  下游引用：_cli() 自检入口；如需接入推荐链路，只允许调用本文件函数，禁止复制判定逻辑。
  唯一性：价值选股的全部判定与打分只在本文件实现一份（SSM 25-60 / 25-80 口径一致性）。

【02 作用与目的】
  用「价值投资」这套独立逻辑选股，与趋势跟随（strategy_screens.py）、红利低估值、
  可转债双低并列，互不替代：现有策略全部保留，本模块只新增一条并列的选股轨道。
  筛选回答「这只标的的估值与盈利质量是否同时站得住」，输出候选集 + 价值分 + 分维度明细，
  不做组合权重（M5）、不做回测（M7）。

  六层判定（全部满足才入选）：
    ① SSM 闸门  —— C1–C7 硬约束先过闸（复用 hard_constraints，不重写）
    ② 估值闸门  —— PE_TTM / PB_MRQ / 市值 / PE 5 年分位
    ③ 盈利质量  —— ROE 水平 + ROE 两年变动（不允大幅下滑）
    ④ 现金流    —— 经营现金流/净利润、自由现金流为正、近两年经营现金流连续为正
    ⑤ 内在价值  —— 工商企业用 FCF 折现 DCF，金融企业用 PB-ROE 戈登锚（DCF 对银行失真）
    ⑥ 筹码结构  —— 股东户数环比（户数下降 = 筹码集中，暴增则否决）
  另按命中特征分三档（quality_value / deep_value / balanced），便于「各方面突出」的标的分别查看。

【03 输入 / 输出】
  输入：conn（DuckDB 只读连接）、trade_date、symbols（可限定范围，None 为全市场）、top_n。
  输出：list[ValueHit]（symbol / name / industry / track / score / metrics / scores / reasons）；
        value_gate_stats() 返回各层闸门的计数与淘汰归因（用于自检与报告）。
  副作用：_cli() 只打印；判定函数只读库、不写库、不改表结构。

【04 关键口径】
  时间口径 —— 估值/行情取 trade_date（含 90 日回退，与 hard_constraints 同口径）；
              财务项只取年度报告（12-31），避免季报季节性失真。
  fail-closed —— 估值、ROE、经营现金流、自由现金流、折现参数任一缺失即淘汰，
                 禁止插值、禁止零填充（SSM 10-10）。
  ROE 口径 —— 归母净利润 / 归母股东权益（期末摊薄）；缺失时退回 净利润 / 所有者权益合计。
              A 股库内年报仅 2024/2025 两期全覆盖，故「ROE 稳定性」用两年变动判定，
              而非 5 年标准差（红利策略用 5 年口径，属两条独立轨道的差异）。
  DCF 口径 —— 两段式：显式预测 DCF_FORECAST_YEARS 年（增速取近两年营收增速，上下限截断），
              之后按永续增速 DCF_TERMINAL_GROWTH_PCT 折现；折现率固定 DCF_DISCOUNT_RATE_PCT。
              权益价值 = 企业价值 − 净债务（负债合计 − 货币资金）；
              每股内在价值 = 权益价值 / 股本（股本 = 总市值 / 收盘价）。
              内在价值 ≤ 0 判 invalid 并淘汰（SSM 30-10），禁止把失效数字透出到报告。
  金融豁免 —— 银行/保险/证券的经营现金流含存贷款变动，DCF 结果失真，
              改用「合理 PB = ROE / (折现率 − 永续增速)」的戈登增长锚计算安全边际。
  股东户数 —— 数据仅覆盖两期、1,256 只仅一期，故**不作为入场约束**：
              缺失记 0 分但不淘汰；存在且环比暴增则否决（避免数据缺口大面积误杀）。
              这是与 fail-closed 的有意偏离，已在 05 节登记。
  金额单位 —— valuation.total_mv 为「亿元」，financials_raw.value 为「元」，收盘价为「元」；
              跨口径换算统一在 metrics 里标注 _yi 后缀，禁止混用。

【05 限制与已知缺陷】
  - DCF 是简化模型：增速取近两年营收增速、折现率固定 10%、永续增速固定 2.5%，
    未按行业/久期/资本结构差异化，也未用 WACC 逐股估算；对周期股（营收增速为负时
    被截断到 DCF_GROWTH_FLOOR_PCT）与高杠杆企业会系统性偏低，属有意保守。
  - 财务数据以 report_date 为可用时点，未按公告披露日做 point-in-time 对齐；
    与 strategy_screens.screen_dividend() 的既有口径一致，年报早披露/晚披露会有 1–2 月偏差。
  - ROE 用期末权益（未取期初期末均值），在权益大幅变动（增发/回购）年份会失真。
  - 股东户数只覆盖两期，「筹码集中度」只能看到最近一次环比，看不到中长期趋势。
  - 金融 PB-ROE 锚隐含「ROE 可持续」假设，对 ROE 快速下行的金融股会高估安全边际；
    ROE 变动闸门只能拦「已发生的下滑」，拦不住「预期中的下滑」。
  - 三档 track 是启发式归类，仅用于分组展示，不影响总分排序。
  - 价值分是启发式打分，未做样本外验证，不应视为期望收益预测。

【06 维护指引】
  - 改阈值 → 只改本文件顶部常量区（PRM 20-40），并同步 SSM 25-80 条目与 docs/CHANGELOG.md。
  - 改 C1–C7 闸门 → 只改 stockx/hard_constraints.py，本文件禁止重写闸门判定（SSM 25-60）。
  - 新增价值维度 → 必须同时补边界单测（tests/test_value_screens.py）并登记常量名。
  - 运行：`python -m stockx.value_screens`（打印闸门统计 + 分档 + TOP 候选）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from .db import connect
from .hard_constraints import (
    DEEP_VALUE_PB,
    MAX_TURNOVER_PCT,
    amount_to_yi,
    apply_hard_constraints,
    load_snapshot,
)

CONSTRAINT_VERSION = "VS-1.0 / 2026-11-11（价值投资独立轨道：质量价值 + 深度价值）"

# ============================================================================
# 限值常量（唯一来源；文档只登记常量名，不复制数值 —— PRM 20-40）
# ============================================================================

# ---- 估值闸门 ----
VALUE_MAX_PE_TTM = 25.0          # PE_TTM 上限（超过即失去价值锚）
VALUE_PE_FULL = 10.0             # PE 打分满分对应值
VALUE_MAX_PB = 3.0               # PB 上限（工商企业）
VALUE_MAX_PB_FINANCE = 8.0       # PB 上限（金融企业豁免口径）
VALUE_PB_FULL = 1.0              # PB 打分满分对应值
VALUE_MIN_MV_YI = 100.0          # 总市值下限（亿元，价值股需有机构承接）
VALUE_MAX_PE_QUANTILE_PCT = 70.0 # PE 5 年分位上限（不得处在自身历史高位）
VALUE_PE_QUANTILE_FULL_PCT = 30.0  # 分位打分满分对应值
VALUE_FINANCE_INDUSTRIES = ("银行", "非银金融", "保险", "证券", "多元金融")

# ---- 盈利质量 ----
VALUE_MIN_ROE_PCT = 10.0         # ROE 下限（%）
VALUE_ROE_FULL_PCT = 25.0        # ROE 打分满分对应值
VALUE_MAX_ROE_DROP_PCT = 5.0     # 两年 ROE 允许下滑幅度（百分点）

# ---- 现金流 ----
VALUE_MIN_OCF_TO_NP = 0.8        # 经营现金流 / 净利润 下限（利润含金量）
VALUE_OCF_FULL_RATIO = 2.0       # 含金量打分满分对应比值
VALUE_MIN_OCF_YEARS = 2          # 近 N 个年报经营现金流须为正
VALUE_MIN_FCF_YI = 0.5           # 自由现金流下限（亿元）
VALUE_FCF_FULL_YIELD_PCT = 8.0   # 自由现金流收益率满分对应值（%）
VALUE_MAX_DEBT_RATIO_PCT = 60.0  # 资产负债率上限（%，金融行业豁免）

# ---- DCF / 内在价值 ----
DCF_FORECAST_YEARS = 5           # 显式预测期（年）
DCF_DISCOUNT_RATE_PCT = 10.0     # 折现率（股权成本近似）
DCF_TERMINAL_GROWTH_PCT = 2.5    # 永续增速
DCF_GROWTH_CAP_PCT = 20.0        # 增速上限（避免外推失控）
DCF_GROWTH_FLOOR_PCT = -5.0      # 增速下限（负增长按保守值处理）
DCF_MIN_MARGIN_OF_SAFETY_PCT = 15.0  # 安全边际下限（内在价值须高于现价该幅度）
DCF_MOS_FULL_PCT = 60.0          # 安全边际打分满分对应值
DCF_SENS_GROWTH_PCT = 5.0        # 敏感性：增速上下浮动（百分点）
DCF_SENS_DISCOUNT_PCT = 2.0      # 敏感性：折现率上下浮动（百分点）
DCF_SENS_ROE_PCT = 3.0           # 敏感性：金融锚 ROE 上下浮动（百分点）

# ---- 价位评估（所有维度推荐标的共用同一套锚，避免同一只票在不同维度给出两个目标价）----
PRICE_BAND_BUY_MOS_PCT = DCF_MIN_MARGIN_OF_SAFETY_PCT  # 建议买入价 = 内在价值 × (1 − 该比例)
PRICE_BAND_PE_MEDIAN_YEARS = 5        # PE 中位数回退锚的回看年数
PRICE_BAND_PE_MEDIAN_MIN_SAMPLES = 120  # PE 中位数回退锚的最少有效样本（不足即不给价）
PRICE_BAND_PE_MEDIAN_SENS_PCT = 10.0  # PE 中位数锚的敏感性上下浮动（%）
PRICE_BAND_LOW_MOS_PCT = 10.0         # 安全边际 ≥ 该值判「低估」
PRICE_BAND_HIGH_MOS_PCT = -10.0       # 安全边际 ≤ 该值判「高估」
PRICE_BAND_ANCHOR_DIVERGENCE = 2.0    # 主锚与交叉校验锚的倍数差异达到该值即提示分歧
PRICE_BAND_ANCHOR_LABELS = {
    "dcf": "DCF",
    "pb_roe": "PB-ROE",
    "pe_median": "PE 中位数",
}

# ---- 筹码结构（股东户数）----
HOLDER_MAX_SURGE_PCT = 30.0      # 户数环比增幅上限（%），超过即否决
HOLDER_SHRINK_FULL_PCT = 20.0    # 户数下降打分满分对应幅度（%）

# ---- 打分权重（合计 100）----
VALUE_W_PE = 10.0
VALUE_W_PB = 8.0
VALUE_W_PE_QUANTILE = 7.0
VALUE_W_ROE = 15.0
VALUE_W_ROE_STABILITY = 10.0
VALUE_W_OCF = 12.0
VALUE_W_FCF = 8.0
VALUE_W_DCF = 20.0
VALUE_W_CHIPS = 10.0

# ---- 分档（启发式归类，仅用于分组展示）----
VALUE_DEEP_PB = DEEP_VALUE_PB    # 深度价值 PB 上限（与 C4 深度价值豁免同口径）
VALUE_DEEP_PE = 15.0             # 深度价值 PE 上限
VALUE_DEEP_PE_QUANTILE_PCT = 50.0  # 深度价值 PE 分位上限
VALUE_QUALITY_ROE_PCT = 15.0     # 质量价值 ROE 下限

VALUE_TRACK_LABELS = {
    "quality_value": "质量价值",
    "deep_value": "深度价值",
    "balanced": "均衡价值",
}

# ---- 优先级（若接入推荐引擎，按此折算加分；口径与 strategy_screens 并列，不混用）----
VALUE_PRIORITY_BASE = {
    "quality_value": 14.0,
    "deep_value": 12.0,
    "balanced": 10.0,
}
VALUE_PRIORITY_SCORE_WEIGHT = 0.04
VALUE_PRIORITY_MAX = 18.0

# 财务项 item_code（EAV 口径，名称与 financials_raw 完全一致）
_ITEM_NP_PARENT = ("归属于母公司所有者的净利润", "归属于母公司的净利润")
_ITEM_NP_ALL = "净利润"
_ITEM_EQ_PARENT = "归属于母公司股东权益合计"
_ITEM_EQ_ALL = "所有者权益(或股东权益)合计"
_ITEM_OCF = "经营活动产生的现金流量净额"
_ITEM_CAPEX = "购建固定资产、无形资产和其他长期资产所支付的现金"
_ITEM_REV = "营业总收入"
_ITEM_TA = "资产总计"
_ITEM_TL = "负债合计"
_ITEM_CASH = "货币资金"


# ============================================================================
# 结果结构
# ============================================================================

@dataclass
class ValueHit:
    """单只标的的价值筛选命中结果。"""

    symbol: str
    score: float
    name: str = ""
    industry: str = ""
    track: str = "balanced"
    metrics: dict = field(default_factory=dict)
    scores: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return VALUE_TRACK_LABELS.get(self.track, self.track)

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


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def _roe_pct(np_: float | None, eq: float | None) -> float | None:
    """ROE = 净利润 / 股东权益 × 100（期末摊薄口径）。"""
    if np_ is None or eq is None or eq <= 0:
        return None
    return np_ / eq * 100.0


# ============================================================================
# 内在价值：DCF（工商企业）/ PB-ROE 戈登锚（金融企业）
# ============================================================================

def dcf_enterprise_value(
    fcf0: float,
    growth_pct: float,
    discount_pct: float,
    years: int = DCF_FORECAST_YEARS,
    terminal_growth_pct: float = DCF_TERMINAL_GROWTH_PCT,
) -> float | None:
    """两段式 FCF 折现，返回企业价值（与 fcf0 同单位）。

    显式期按固定增速外推，期末价值用戈登永续公式；折现率必须大于永续增速，
    否则永续项发散，返回 None 由调用方判 invalid（SSM 30-10）。
    """
    if fcf0 <= 0:
        return None
    r = discount_pct / 100.0
    tg = terminal_growth_pct / 100.0
    g = growth_pct / 100.0
    if r <= tg:
        return None
    pv = 0.0
    fcf = fcf0
    for t in range(1, years + 1):
        fcf = fcf * (1.0 + g)
        pv += fcf / ((1.0 + r) ** t)
    terminal = fcf * (1.0 + tg) / (r - tg)
    pv += terminal / ((1.0 + r) ** years)
    return pv


def dcf_intrinsic_per_share(
    fcf0: float,
    growth_pct: float,
    net_debt: float,
    shares: float,
    discount_pct: float = DCF_DISCOUNT_RATE_PCT,
    years: int = DCF_FORECAST_YEARS,
    terminal_growth_pct: float = DCF_TERMINAL_GROWTH_PCT,
) -> float | None:
    """每股内在价值 = (企业价值 − 净债务) / 股本；权益价值 ≤ 0 返回 None。"""
    if shares is None or shares <= 0:
        return None
    ev = dcf_enterprise_value(fcf0, growth_pct, discount_pct, years, terminal_growth_pct)
    if ev is None:
        return None
    equity = ev - net_debt
    if equity <= 0:
        return None
    return equity / shares


def pb_roe_intrinsic_per_share(
    close: float,
    pb: float,
    roe_pct: float,
    discount_pct: float = DCF_DISCOUNT_RATE_PCT,
    terminal_growth_pct: float = DCF_TERMINAL_GROWTH_PCT,
) -> float | None:
    """金融企业内在价值锚：合理 PB = ROE / (折现率 − 永续增速)。

    返回「按合理 PB 折算的每股内在价值」= 现价 × 合理PB / 当前PB。
    ROE 为负、折现率不大于永续增速、PB 缺失时返回 None。
    """
    if close is None or close <= 0 or pb is None or pb <= 0:
        return None
    if roe_pct is None or roe_pct <= 0:
        return None
    spread = discount_pct - terminal_growth_pct
    if spread <= 0:
        return None
    fair_pb = roe_pct / spread
    return close * fair_pb / pb


# ============================================================================
# 价位评估（所有维度共用：价值 / 红利 / 成长 / 筹码 / 趋势 / 资金 / Sequoia-X）
# ============================================================================

@dataclass
class PriceBand:
    """一只标的的价值价位评估结果（现价 / 内在价值 / 敏感性区间 / 安全边际 / 买入上沿）。

    锚的三级回退（fail-closed：三级都不可用就明说「无锚」，禁止编造目标价）：
      ① dcf       —— 非金融企业，FCF>0 且有营收两期（两段式 FCF 折现，含增速/折现率敏感性）
      ② pb_roe    —— 有 ROE 与 PB（合理 PB = ROE/(r−g) 戈登锚，含 ROE 敏感性）
      ③ pe_median —— 有 PE 与 5 年 PE 中位数（回归自身历史中枢，含 ±10% 敏感性）
    """

    close: float
    intrinsic: float | None = None
    low: float | None = None
    high: float | None = None
    mos_pct: float | None = None
    buy_ceiling: float | None = None
    mode: str = "none"
    basis: str = ""
    anchors: dict[str, float] = field(default_factory=dict)
    cross_check: str = ""

    @property
    def has_anchor(self) -> bool:
        return self.intrinsic is not None and self.intrinsic > 0

    @property
    def label(self) -> str:
        if self.mos_pct is None:
            return "无锚"
        if self.mos_pct >= PRICE_BAND_LOW_MOS_PCT:
            return "低估"
        if self.mos_pct <= PRICE_BAND_HIGH_MOS_PCT:
            return "高估"
        return "合理"

    def text(self) -> str:
        if not self.has_anchor:
            return (f"现价 {self.close:.2f}｜无内在价值锚（{self.basis}），"
                    f"该标的只能按信号面看待，不得当作价值买入依据")
        lo = f"{self.low:.2f}" if self.low is not None else "—"
        hi = f"{self.high:.2f}" if self.high is not None else "—"
        head = (f"现价 {self.close:.2f}｜内在价值 {self.intrinsic:.2f}"
                f"（敏感性区间 {lo}–{hi}）｜安全边际 {self.mos_pct:+.1f}%（{self.label}）"
                f"｜建议买入 ≤ {self.buy_ceiling:.2f}｜主锚：{self.basis}")
        return f"{head}｜{self.cross_check}" if self.cross_check else head


def _band_from(
    close: float, intrinsic: float, low: float | None, high: float | None,
    mode: str, basis: str,
) -> PriceBand:
    mos = (intrinsic / close - 1.0) * 100.0
    return PriceBand(
        close=close,
        intrinsic=intrinsic,
        low=low,
        high=high,
        mos_pct=mos,
        buy_ceiling=intrinsic * (1.0 - PRICE_BAND_BUY_MOS_PCT / 100.0),
        mode=mode,
        basis=basis,
    )


def _cross_check_text(primary: str, anchors: dict[str, tuple[float, float | None, float | None, str]]) -> str:
    """交叉校验：列出其余可用锚的每股价值，主锚与其余锚分歧过大时明示。

    设计意图：单一模型的目标价必然带模型偏差（DCF 怕资本开支高峰，PB-ROE 怕
    ROE 周期高点，PE 中位数怕估值中枢漂移）。三个锚并列展示，让读者看见分歧，
    而不是把一个模型的结果伪装成「内在价值」。
    """
    others = [(k, v[0]) for k, v in anchors.items() if k != primary]
    if not others:
        return "交叉校验：无其他可用锚（单一模型结果，置信度低）"
    parts = [f"{PRICE_BAND_ANCHOR_LABELS.get(k, k)} {v:.2f}" for k, v in others]
    iv_primary = anchors[primary][0]
    ratios = [max(iv_primary, v) / min(iv_primary, v) for _, v in others if v > 0]
    text = "交叉校验：" + " / ".join(parts)
    if ratios and max(ratios) >= PRICE_BAND_ANCHOR_DIVERGENCE:
        text += f"（主锚与其余锚分歧达 {max(ratios):.1f} 倍，模型口径差异显著，需人工复核）"
    return text


def estimate_price_band(
    snap,
    f: "_Fundamentals | None",
    industry: str = "",
    pe_median: float | None = None,
) -> PriceBand:
    """给出单只标的的价值价位评估：三个锚同时计算，按 dcf → pb_roe → pe_median 取主锚。

    主锚只决定「内在价值 / 安全边际 / 建议买入价」的呈现口径，其余可用锚一律作为
    交叉校验并列展示（不参与加权，避免把不同量纲的模型混成一个数）。
    """
    close = getattr(snap, "close", None)
    if close is None or close <= 0:
        return PriceBand(close=float(close or 0.0), basis="收盘价缺失")

    f = f or _Fundamentals()
    pe, pb, mv = snap.pe_ttm, snap.pb_mrq, snap.total_mv
    is_finance = (industry or "") in VALUE_FINANCE_INDUSTRIES
    roe = _roe_pct(f.np_cur if f.np_cur is not None else f.np_all_cur,
                   f.eq_cur if f.eq_cur is not None else f.eq_all_cur)
    shares = mv * 1e8 / close if mv and mv > 0 else None

    anchors: dict[str, tuple[float, float | None, float | None, str]] = {}

    # ① 两段式 DCF（金融企业不适用：经营现金流被存贷款变动主导）
    if not is_finance and shares:
        fcf = None
        if f.ocf_cur is not None and f.capex_cur is not None:
            fcf = f.ocf_cur - f.capex_cur
        if fcf is not None and fcf > 0 and f.rev_cur and f.rev_prev and f.rev_prev > 0:
            g = _clip((f.rev_cur / f.rev_prev - 1.0) * 100.0,
                      DCF_GROWTH_FLOOR_PCT, DCF_GROWTH_CAP_PCT)
            net_debt = (f.tl_cur or 0.0) - (f.cash_cur or 0.0)
            iv = dcf_intrinsic_per_share(fcf, g, net_debt, shares)
            if iv and iv > 0:
                low = dcf_intrinsic_per_share(
                    fcf, g - DCF_SENS_GROWTH_PCT, net_debt, shares,
                    discount_pct=DCF_DISCOUNT_RATE_PCT + DCF_SENS_DISCOUNT_PCT,
                )
                high = dcf_intrinsic_per_share(
                    fcf, g + DCF_SENS_GROWTH_PCT, net_debt, shares,
                    discount_pct=DCF_DISCOUNT_RATE_PCT - DCF_SENS_DISCOUNT_PCT,
                )
                anchors["dcf"] = (
                    iv, low, high,
                    f"两段式 DCF（FCF {fcf / 1e8:.1f} 亿，增速 {g:.1f}%，"
                    f"折现 {DCF_DISCOUNT_RATE_PCT:.1f}%，永续 {DCF_TERMINAL_GROWTH_PCT:.1f}%）",
                )

    # ② PB-ROE 戈登锚（金融与工商企业通用，只看 ROE 与当前 PB）
    if roe and roe > 0 and pb and pb > 0:
        iv = pb_roe_intrinsic_per_share(close, pb, roe)
        if iv and iv > 0:
            anchors["pb_roe"] = (
                iv,
                pb_roe_intrinsic_per_share(close, pb, roe - DCF_SENS_ROE_PCT),
                pb_roe_intrinsic_per_share(close, pb, roe + DCF_SENS_ROE_PCT),
                f"PB-ROE 戈登锚（ROE {roe:.1f}%，PB {pb:.2f}，合理 PB = ROE/(r−g)）",
            )

    # ③ 5 年 PE 中位数回归锚（仅当自身历史样本足够）
    if pe and pe > 0 and pe_median and pe_median > 0:
        iv = close * pe_median / pe
        anchors["pe_median"] = (
            iv,
            iv * (1.0 - PRICE_BAND_PE_MEDIAN_SENS_PCT / 100.0),
            iv * (1.0 + PRICE_BAND_PE_MEDIAN_SENS_PCT / 100.0),
            f"5 年 PE 中位数 {pe_median:.1f}×（当前 {pe:.1f}×）回归",
        )

    for key in ("dcf", "pb_roe", "pe_median"):
        if key in anchors:
            iv, low, high, basis = anchors[key]
            band = _band_from(close, iv, low, high, key, basis)
            band.anchors = {k: v[0] for k, v in anchors.items()}
            band.cross_check = _cross_check_text(key, anchors)
            return band

    missing = []
    if not (f.ocf_cur is not None and f.capex_cur is not None):
        missing.append("FCF")
    if roe is None or roe <= 0:
        missing.append("ROE")
    if not pe_median:
        missing.append("PE 中位数")
    return PriceBand(
        close=close,
        basis="缺 " + " / ".join(missing) if missing else "锚条件不成立",
    )


def load_pe_median(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    years: int = PRICE_BAND_PE_MEDIAN_YEARS,
) -> dict[str, float]:
    """批量取 5 年 PE 中位数（只取正 PE 样本，样本不足的标的不返回，交调用方判无锚）。"""
    pred = _symbol_pred(symbols)
    rows = conn.execute(
        f"""
        SELECT symbol, MEDIAN(pe_ttm) AS pe_med, COUNT(*) AS n
        FROM valuation
        WHERE date <= CAST(? AS DATE)
          AND date >= CAST(? AS DATE) - INTERVAL {years * 365} DAY
          AND pe_ttm > 0{pred}
        GROUP BY symbol
        HAVING COUNT(*) >= {PRICE_BAND_PE_MEDIAN_MIN_SAMPLES}
        """,
        (trade_date, trade_date),
    ).fetchall()
    return {r[0]: float(r[1]) for r in rows if r[1] is not None and r[1] > 0}


# ============================================================================
# 基本面取数
# ============================================================================

@dataclass
class _Fundamentals:
    np_cur: float | None = None
    np_all_cur: float | None = None
    eq_cur: float | None = None
    eq_all_cur: float | None = None
    ocf_cur: float | None = None
    capex_cur: float | None = None
    rev_cur: float | None = None
    ta_cur: float | None = None
    tl_cur: float | None = None
    cash_cur: float | None = None
    np_prev: float | None = None
    eq_prev: float | None = None
    eq_all_prev: float | None = None
    rev_prev: float | None = None
    ocf_n: int = 0
    ocf_pos_n: int = 0
    holder_count: float | None = None
    holder_change_pct: float | None = None
    avg_shares: float | None = None


def load_fundamentals(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    lookback_days: int = 900,
) -> dict[str, _Fundamentals]:
    """一次查询取回价值筛选所需的全部财务 / 股东户数字段。

    年报按 report_date 倒序取最近两期（rn=1 本期、rn=2 上期），
    另统计近 3 期内经营现金流为正的期数（用于连续性判定）。
    股东户数取 trade_date 之前最近一期及其自带 change_ratio。
    """
    pred = _symbol_pred(symbols)
    ann_items = ", ".join(
        f"'{i}'" for i in (
            *_ITEM_NP_PARENT, _ITEM_NP_ALL, _ITEM_EQ_PARENT, _ITEM_EQ_ALL,
            _ITEM_OCF, _ITEM_CAPEX, _ITEM_REV, _ITEM_TA, _ITEM_TL, _ITEM_CASH,
        )
    )
    rows = conn.execute(
        f"""
        WITH ann AS (
            SELECT symbol, YEAR(report_date) AS y,
                   MAX(CASE WHEN item_code IN ({", ".join(f"'{i}'" for i in _ITEM_NP_PARENT)})
                            THEN value END) AS np_parent,
                   MAX(CASE WHEN item_code = '{_ITEM_NP_ALL}' THEN value END) AS np_all,
                   MAX(CASE WHEN item_code = '{_ITEM_EQ_PARENT}' THEN value END) AS eq_parent,
                   MAX(CASE WHEN item_code = '{_ITEM_EQ_ALL}' THEN value END) AS eq_all,
                   MAX(CASE WHEN item_code = '{_ITEM_OCF}' THEN value END) AS ocf,
                   MAX(CASE WHEN item_code = '{_ITEM_CAPEX}' THEN value END) AS capex,
                   MAX(CASE WHEN item_code = '{_ITEM_REV}' THEN value END) AS rev,
                   MAX(CASE WHEN item_code = '{_ITEM_TA}' THEN value END) AS ta,
                   MAX(CASE WHEN item_code = '{_ITEM_TL}' THEN value END) AS tl,
                   MAX(CASE WHEN item_code = '{_ITEM_CASH}' THEN value END) AS cash
            FROM financials_raw
            WHERE MONTH(report_date) = 12 AND DAY(report_date) = 31
              AND report_date <= CAST(? AS DATE)
              AND report_date >= CAST(? AS DATE) - INTERVAL {int(lookback_days)} DAY
              AND item_code IN ({ann_items}){pred}
            GROUP BY symbol, YEAR(report_date)
        ), rk AS (
            SELECT symbol, y, np_parent, np_all, eq_parent, eq_all,
                   ocf, capex, rev, ta, tl, cash,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY y DESC) AS rn
            FROM ann
        ), piv AS (
            SELECT symbol,
                   MAX(CASE WHEN rn = 1 THEN np_parent END) AS np_cur,
                   MAX(CASE WHEN rn = 1 THEN np_all END) AS np_all_cur,
                   MAX(CASE WHEN rn = 1 THEN eq_parent END) AS eq_cur,
                   MAX(CASE WHEN rn = 1 THEN eq_all END) AS eq_all_cur,
                   MAX(CASE WHEN rn = 1 THEN ocf END) AS ocf_cur,
                   MAX(CASE WHEN rn = 1 THEN capex END) AS capex_cur,
                   MAX(CASE WHEN rn = 1 THEN rev END) AS rev_cur,
                   MAX(CASE WHEN rn = 1 THEN ta END) AS ta_cur,
                   MAX(CASE WHEN rn = 1 THEN tl END) AS tl_cur,
                   MAX(CASE WHEN rn = 1 THEN cash END) AS cash_cur,
                   MAX(CASE WHEN rn = 2 THEN np_parent END) AS np_prev,
                   MAX(CASE WHEN rn = 2 THEN eq_parent END) AS eq_prev,
                   MAX(CASE WHEN rn = 2 THEN eq_all END) AS eq_all_prev,
                   MAX(CASE WHEN rn = 2 THEN rev END) AS rev_prev,
                   SUM(CASE WHEN rn <= 3 AND ocf IS NOT NULL THEN 1 ELSE 0 END) AS ocf_n,
                   SUM(CASE WHEN rn <= 3 AND ocf > 0 THEN 1 ELSE 0 END) AS ocf_pos_n
            FROM rk
            GROUP BY symbol
        ), h AS (
            SELECT symbol, holder_count, change_ratio, avg_shares,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY report_date DESC) AS rn
            FROM holder_number
            WHERE report_date <= CAST(? AS DATE){pred}
        ), hcur AS (
            SELECT symbol, holder_count, change_ratio, avg_shares FROM h WHERE rn = 1
        )
        SELECT p.symbol, p.np_cur, p.np_all_cur, p.eq_cur, p.eq_all_cur,
               p.ocf_cur, p.capex_cur, p.rev_cur, p.ta_cur, p.tl_cur, p.cash_cur,
               p.np_prev, p.eq_prev, p.eq_all_prev, p.rev_prev,
               p.ocf_n, p.ocf_pos_n,
               hc.holder_count, hc.change_ratio, hc.avg_shares
        FROM piv p
        LEFT JOIN hcur hc ON hc.symbol = p.symbol
        """,
        (trade_date,) * 3,
    ).fetchall()

    out: dict[str, _Fundamentals] = {}
    for r in rows:
        out[r[0]] = _Fundamentals(
            np_cur=r[1], np_all_cur=r[2], eq_cur=r[3], eq_all_cur=r[4],
            ocf_cur=r[5], capex_cur=r[6], rev_cur=r[7], ta_cur=r[8],
            tl_cur=r[9], cash_cur=r[10],
            np_prev=r[11], eq_prev=r[12], eq_all_prev=r[13], rev_prev=r[14],
            ocf_n=int(r[15] or 0), ocf_pos_n=int(r[16] or 0),
            holder_count=r[17], holder_change_pct=r[18], avg_shares=r[19],
        )
    return out


def load_universe(conn, trade_date: date | str, symbols: Sequence[str] | None = None) -> dict[str, tuple[str, str]]:
    """价值轨道股票池：正常交易、未退市、非 ST。返回 {symbol: (name, industry)}。"""
    rows = conn.execute(
        """
        SELECT symbol, COALESCE(name, ''), COALESCE(industry, '')
        FROM securities
        WHERE status = 1
          AND delist_date IS NULL
          AND COALESCE(name, '') NOT LIKE '%ST%'
        """
    ).fetchall()
    out = {r[0]: (r[1], r[2]) for r in rows}
    if symbols:
        keep = {str(s).strip() for s in symbols if s}
        out = {k: v for k, v in out.items() if k in keep}
    return out


# ============================================================================
# 单只标的判定与打分
# ============================================================================

def _evaluate(
    symbol: str,
    snap,
    f: _Fundamentals,
    name: str = "",
    industry: str = "",
) -> tuple[ValueHit | None, str]:
    """对一只已过 SSM 闸门的标的做价值判定；返回 (命中, 淘汰原因)。"""
    pe, pb, mv, close = snap.pe_ttm, snap.pb_mrq, snap.total_mv, snap.close
    if pe is None or pb is None or close is None or close <= 0:
        return None, "估值/收盘价缺失"
    if mv is None or mv <= 0:
        return None, "市值缺失"

    is_finance = (industry or "") in VALUE_FINANCE_INDUSTRIES
    max_pb = VALUE_MAX_PB_FINANCE if is_finance else VALUE_MAX_PB

    # ① 估值闸门
    if pe <= 0:
        return None, "PE 无效"
    if pe > VALUE_MAX_PE_TTM:
        return None, "PE 超上限"
    if pb <= 0:
        return None, "PB 无效"
    if pb > max_pb:
        return None, "PB 超上限"
    if mv < VALUE_MIN_MV_YI:
        return None, "市值不足"
    if snap.pe_quantile is None:
        return None, "PE 分位缺失"
    if snap.pe_quantile >= VALUE_MAX_PE_QUANTILE_PCT:
        return None, "PE 分位过高"

    # ② 盈利质量
    roe = _roe_pct(f.np_cur if f.np_cur is not None else f.np_all_cur,
                   f.eq_cur if f.eq_cur is not None else f.eq_all_cur)
    roe_prev = _roe_pct(f.np_prev, f.eq_prev if f.eq_prev is not None else f.eq_all_prev)
    if roe is None:
        return None, "ROE 缺失"
    if roe < VALUE_MIN_ROE_PCT:
        return None, "ROE 不足"
    if roe_prev is None:
        return None, "ROE 历史缺失"
    roe_delta = roe - roe_prev
    if roe_delta < -VALUE_MAX_ROE_DROP_PCT:
        return None, "ROE 大幅下滑"

    # ③ 现金流（金融企业豁免：存贷款变动主导经营现金流，该层对其完全失真）
    if is_finance:
        fcf = None
        ocf_np = None
        fcf_yield_pct = None
    else:
        np_for_cash = f.np_cur if f.np_cur is not None else f.np_all_cur
        if np_for_cash is None or np_for_cash <= 0:
            return None, "净利润缺失或亏损"
        if f.ocf_cur is None:
            return None, "经营现金流缺失"
        ocf_np = f.ocf_cur / np_for_cash
        if ocf_np < VALUE_MIN_OCF_TO_NP:
            return None, "利润含金量不足"
        if f.ocf_pos_n < VALUE_MIN_OCF_YEARS or f.ocf_n < VALUE_MIN_OCF_YEARS:
            return None, "经营现金流未连续为正"
        if f.capex_cur is None:
            return None, "资本开支缺失"
        fcf = f.ocf_cur - f.capex_cur
        if fcf <= 0 or fcf < VALUE_MIN_FCF_YI * 1e8:
            return None, "自由现金流为负或不足"
        fcf_yield_pct = fcf / (mv * 1e8) * 100.0

    debt_pct = None
    if f.ta_cur is not None and f.tl_cur is not None and f.ta_cur > 0:
        debt_pct = f.tl_cur / f.ta_cur * 100.0
    if not is_finance:
        if debt_pct is None:
            return None, "资产负债缺失"
        if debt_pct >= VALUE_MAX_DEBT_RATIO_PCT:
            return None, "资产负债率过高"

    # ④ 内在价值（DCF / PB-ROE 锚）
    shares = mv * 1e8 / close
    if is_finance:
        intrinsic = pb_roe_intrinsic_per_share(close, pb, roe)
        intrinsic_low = pb_roe_intrinsic_per_share(close, pb, roe - DCF_SENS_ROE_PCT)
        intrinsic_high = pb_roe_intrinsic_per_share(close, pb, roe + DCF_SENS_ROE_PCT)
        valuation_mode = "pb_roe"
        growth_pct = None
    else:
        if f.rev_cur is None or f.rev_prev is None or f.rev_prev <= 0:
            return None, "营收历史缺失"
        growth_pct = _clip(
            (f.rev_cur / f.rev_prev - 1.0) * 100.0,
            DCF_GROWTH_FLOOR_PCT, DCF_GROWTH_CAP_PCT,
        )
        net_debt = f.tl_cur - (f.cash_cur if f.cash_cur is not None else 0.0)
        intrinsic = dcf_intrinsic_per_share(fcf, growth_pct, net_debt, shares)
        intrinsic_low = dcf_intrinsic_per_share(
            fcf, growth_pct - DCF_SENS_GROWTH_PCT, net_debt, shares,
            discount_pct=DCF_DISCOUNT_RATE_PCT + DCF_SENS_DISCOUNT_PCT,
        )
        intrinsic_high = dcf_intrinsic_per_share(
            fcf, growth_pct + DCF_SENS_GROWTH_PCT, net_debt, shares,
            discount_pct=DCF_DISCOUNT_RATE_PCT - DCF_SENS_DISCOUNT_PCT,
        )
        valuation_mode = "dcf"

    if intrinsic is None or intrinsic <= 0:
        return None, "内在价值无效(invalid)"
    mos_pct = (intrinsic / close - 1.0) * 100.0
    if mos_pct < DCF_MIN_MARGIN_OF_SAFETY_PCT:
        return None, "安全边际不足"

    # ⑤ 筹码结构（户数暴增否决；缺失只记 0 分，不作入场约束）
    if f.holder_change_pct is not None and f.holder_change_pct >= HOLDER_MAX_SURGE_PCT:
        return None, "股东户数暴增"

    # ---- 打分 ----
    s_pe = _clip((VALUE_MAX_PE_TTM - pe) / (VALUE_MAX_PE_TTM - VALUE_PE_FULL)) * VALUE_W_PE
    s_pb = _clip((max_pb - pb) / (max_pb - VALUE_PB_FULL)) * VALUE_W_PB
    s_peq = _clip(
        (VALUE_MAX_PE_QUANTILE_PCT - snap.pe_quantile)
        / (VALUE_MAX_PE_QUANTILE_PCT - VALUE_PE_QUANTILE_FULL_PCT)
    ) * VALUE_W_PE_QUANTILE
    s_roe = _clip((roe - VALUE_MIN_ROE_PCT) / (VALUE_ROE_FULL_PCT - VALUE_MIN_ROE_PCT)) * VALUE_W_ROE
    s_stab = _clip(
        (VALUE_MAX_ROE_DROP_PCT - max(0.0, -roe_delta)) / VALUE_MAX_ROE_DROP_PCT
    ) * VALUE_W_ROE_STABILITY
    if ocf_np is None:
        s_ocf = 0.0
        s_fcf = 0.0
    else:
        s_ocf = _clip(
            (ocf_np - VALUE_MIN_OCF_TO_NP) / (VALUE_OCF_FULL_RATIO - VALUE_MIN_OCF_TO_NP)
        ) * VALUE_W_OCF
        s_fcf = _clip(fcf_yield_pct / VALUE_FCF_FULL_YIELD_PCT) * VALUE_W_FCF
    s_dcf = _clip(mos_pct / DCF_MOS_FULL_PCT) * VALUE_W_DCF
    if f.holder_change_pct is None:
        s_chips = 0.0
    else:
        s_chips = _clip(-f.holder_change_pct / HOLDER_SHRINK_FULL_PCT) * VALUE_W_CHIPS
    score = s_pe + s_pb + s_peq + s_roe + s_stab + s_ocf + s_fcf + s_dcf + s_chips

    # ---- 分档 ----
    if pb <= VALUE_DEEP_PB and pe <= VALUE_DEEP_PE and snap.pe_quantile <= VALUE_DEEP_PE_QUANTILE_PCT:
        track = "deep_value"
    elif roe >= VALUE_QUALITY_ROE_PCT and roe_delta >= 0:
        track = "quality_value"
    else:
        track = "balanced"

    holder_txt = (
        f"股东户数{f.holder_change_pct:+.1f}%"
        if f.holder_change_pct is not None
        else "股东户数缺失(不计分)"
    )
    reasons = [
        f"PE{pe:.1f}/PB{pb:.2f}/市值{mv:.0f}亿",
        f"PE分位{snap.pe_quantile:.0f}%",
        f"ROE{roe:.1f}%(上期{roe_prev:.1f}%, 变动{roe_delta:+.1f}pct)",
        "现金流(金融豁免: 存贷款口径失真)" if is_finance
        else f"经营现金流/净利润{ocf_np:.2f}",
        "自由现金流(金融豁免)" if is_finance
        else f"自由现金流{fcf / 1e8:.1f}亿/收益率{fcf_yield_pct:.1f}%",
        "负债率(金融豁免)" if is_finance else f"负债率{debt_pct:.0f}%",
        f"内在价值{intrinsic:.2f}({valuation_mode})/安全边际{mos_pct:.1f}%",
        holder_txt,
    ]

    hit = ValueHit(
        symbol=symbol,
        score=round(score, 1),
        name=name,
        industry=industry,
        track=track,
        metrics={
            "pe": pe, "pb": pb, "total_mv_yi": mv, "close": close,
            "pe_quantile": round(snap.pe_quantile, 1),
            "turnover_rate": snap.turnover_rate,
            "avg_amount_yi": round(snap.avg_amount_yi, 2) if snap.avg_amount_yi else None,
            "roe_pct": round(roe, 2), "roe_prev_pct": round(roe_prev, 2),
            "roe_delta_pct": round(roe_delta, 2),
            "ocf_to_np": round(ocf_np, 2) if ocf_np is not None else None,
            "fcf_yi": round(fcf / 1e8, 2) if fcf is not None else None,
            "fcf_yield_pct": round(fcf_yield_pct, 2) if fcf_yield_pct is not None else None,
            "debt_ratio_pct": round(debt_pct, 1) if debt_pct is not None else None,
            "finance_exempt": is_finance,
            "valuation_mode": valuation_mode,
            "growth_pct": round(growth_pct, 2) if growth_pct is not None else None,
            "intrinsic": round(intrinsic, 2),
            "intrinsic_low": round(intrinsic_low, 2) if intrinsic_low else None,
            "intrinsic_high": round(intrinsic_high, 2) if intrinsic_high else None,
            "margin_of_safety_pct": round(mos_pct, 1),
            "holder_count": f.holder_count,
            "holder_change_pct": round(f.holder_change_pct, 2) if f.holder_change_pct is not None else None,
            "avg_shares": f.avg_shares,
        },
        scores={
            "pe": round(s_pe, 1), "pb": round(s_pb, 1), "pe_quantile": round(s_peq, 1),
            "roe": round(s_roe, 1), "roe_stability": round(s_stab, 1),
            "ocf": round(s_ocf, 1), "fcf": round(s_fcf, 1),
            "dcf": round(s_dcf, 1), "chips": round(s_chips, 1),
        },
        reasons=reasons,
    )
    return hit, ""


# ============================================================================
# 主筛选入口
# ============================================================================

@dataclass
class ValueScreenResult:
    """价值轨道的完整结果：命中 + 各层闸门计数 + 淘汰归因。"""

    trade_date: str
    universe: int = 0
    gate_passed: int = 0
    value_passed: int = 0
    hits: list[ValueHit] = field(default_factory=list)
    rejected: dict[str, list[str]] = field(default_factory=dict)
    value_reasons: dict[str, int] = field(default_factory=dict)

    def track_counts(self) -> dict[str, int]:
        out: dict[str, int] = {k: 0 for k in VALUE_TRACK_LABELS}
        for h in self.hits:
            out[h.track] = out.get(h.track, 0) + 1
        return out


def screen_value_result(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> ValueScreenResult:
    """跑完整价值轨道，返回结果对象（含闸门统计，供自检 / 报告使用）。

    流程：股票池 → C1–C7 闸门 → 价值六层判定 → 打分排序。
    未过 C1–C7 的标的禁止参与价值打分（SSM 00-30）。
    """
    universe = load_universe(conn, trade_date, symbols)
    codes = list(universe.keys())

    snaps = load_snapshot(conn, trade_date, codes)
    gate = apply_hard_constraints(conn, trade_date, codes, snapshot=snaps)

    passed = gate.passed
    funds = load_fundamentals(conn, trade_date, None)

    hits: list[ValueHit] = []
    reasons: dict[str, int] = {}
    rejected: dict[str, list[str]] = {}
    for sym in passed:
        snap = snaps.get(sym)
        if snap is None:
            continue
        name, industry = universe.get(sym, ("", ""))
        hit, why = _evaluate(sym, snap, funds.get(sym, _Fundamentals()), name, industry)
        if hit is None:
            reasons[why] = reasons.get(why, 0) + 1
            rejected[sym] = [why]
        else:
            hits.append(hit)

    hits.sort(key=lambda h: h.score, reverse=True)
    total_passed = len(hits)
    if top_n:
        hits = hits[:top_n]

    return ValueScreenResult(
        trade_date=str(trade_date),
        universe=len(codes),
        gate_passed=len(passed),
        value_passed=total_passed,
        hits=hits,
        rejected=rejected,
        value_reasons=reasons,
    )


def screen_value(
    conn,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
    top_n: int | None = None,
) -> list[ValueHit]:
    """价值投资筛选（主入口）：返回按价值分降序的命中列表。"""
    return screen_value_result(conn, trade_date, symbols, top_n).hits


def hits_by_track(hits: Sequence[ValueHit]) -> dict[str, list[ValueHit]]:
    """按三档拆分命中列表（质量价值 / 深度价值 / 均衡价值）。"""
    out: dict[str, list[ValueHit]] = {k: [] for k in VALUE_TRACK_LABELS}
    for h in hits:
        out.setdefault(h.track, []).append(h)
    return out


def value_priority_bonus(hit: ValueHit) -> float:
    """价值命中折算到综合评分的优先加分（与 strategy_screens 的加分口径并列，不混用）。"""
    base = VALUE_PRIORITY_BASE.get(hit.track, 0.0)
    if base <= 0:
        return 0.0
    return min(VALUE_PRIORITY_MAX, base + hit.score * VALUE_PRIORITY_SCORE_WEIGHT)


# ============================================================================
# CLI 自检
# ============================================================================

def _cli() -> None:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with connect(read_only=True) as conn:
        td = conn.execute(
            "SELECT MAX(date) FROM bars_1d WHERE close > 0"
        ).fetchone()[0]
        if not td:
            print("bars_1d 为空，无法运行价值筛选")
            return
        print(f"价值轨道基准日: {td}  ({CONSTRAINT_VERSION})")
        res = screen_value_result(conn, td)
        print(f"  股票池（非 ST / 未退市）: {res.universe} 只")
        print(f"  C1–C7 闸门通过: {res.gate_passed} 只")
        print(f"  价值六层判定通过: {res.value_passed} 只")
        if res.value_reasons:
            print("  价值层淘汰归因（可重叠）:")
            for k, v in sorted(res.value_reasons.items(), key=lambda kv: -kv[1]):
                print(f"    {k:<22} {v:>5}")

        for track, hs in hits_by_track(res.hits).items():
            print(f"\n== {VALUE_TRACK_LABELS[track]} ({track}) 命中 {len(hs)} 只 ==")
            for i, h in enumerate(hs[:10], 1):
                print(f"  {i:>2}. {h.symbol} {h.name:<8} 价值分{h.score:>5.1f}  {h.reason_text()}")


if __name__ == "__main__":
    _cli()