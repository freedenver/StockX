"""stockx/hard_constraints.py — 选股硬约束闸门 C1–C7（不可绕过）

【01 模块定位】
  层归属：M2 股票池层的入场闸门，位于原始快照与任何排名/评分之间。
  上游依赖：无项目内依赖（纯计算 + 常量）。
  下游引用：stock_screener_v3.py（阈值与量能分档复用）、_check_constraints.py（自检）、
            tests/test_hard_constraints.py（边界用例）。
  唯一性：C1–C7 的判定逻辑只允许在本文件实现一份，其他模块禁止各自重写（SSM 25-60 精神）。

【02 作用与目的】
  一句话原则：硬约束是「入场券」而不是「加分项」——候选标的必须先过闸，不合格者
  直接出池，不参与任何维度排名、不获得任何跨维/涨停奖金、不可能进入最终组合。
  本文件同时承担三件事：
    ① 判定 —— 七个 _check_cN 函数各自返回「违反原因字符串」或 None（通过）；
    ② 阈值 —— 全部数值常量集中在本文件顶部常量区，改一处即全局生效（PRM 20-40）；
    ③ 评分侧调节 —— volume_regime_score() 与资金流/估值口径常量，
       供 stock_screener_v3 复用，保证评分与闸门口径不漂移。

【03 输入 / 输出】
  输入：StockSnapshot（单只标的在 trade_date 的判定输入，缺失字段一律为 None）。
  输出：GateResult（通过的标的集合 + 逐标的违反原因 + 逐规则命中计数）。
        被淘汰者只有两种结局：记录违反项 / 记录缺失项，禁止「存疑放行」（SSM 00-20）。
  异常：assert_no_violation() 在最终组合仍含违规标的时抛 HardConstraintViolation，
        必须中断流程而非降级为警告（SSM 10-30）。

【04 七条硬约束（数值见本文件常量区，此处只登记口径）】
  C1 估值有效性      PE_TTM > 0 且 PB_MRQ > 0        —— 排除亏损股与资不抵债（负净资产）
  C2 交易不过热      换手率 < MAX_TURNOVER_PCT        —— 排除情绪过热段，避免高位接盘
  C3 规模流动性      总市值 > MIN_TOTAL_MV_YI         —— 排除微盘壳资源
  C4 估值不处历史高位 PE 5年分位 < MAX_PE_QUANTILE_PCT（PB 第二道防线 < MAX_PB_MRQ，
                     深度价值豁免：分位 < DEEP_VALUE_PE_QUANTILE 且 PB < DEEP_VALUE_PB）
  C5 趋势非下跌期    Weinstein 四阶段不在 Stage 4     —— 下跌中继里"便宜"是伪便宜
  C6 量能结构不过热  禁止「换手 >= TURNOVER_HOT_PCT 且 量比 >= VOL_RATIO_HOT」
                                                     —— 高位派发/游资对倒特征
  C7 中小盘流动性    MIN_TOTAL_MV_YI~SMALL_CAP_BAND_YI 区间要求 AMOUNT_WINDOW_DAYS
                     日均成交额 > MIN_AVG_AMOUNT_YI     —— 排除流动性断层区

【05 阈值经济学依据】
  C4 PE 5年分位 —— Shiller CAPE 分位均值回归：分位越高，远期回报被透支越多；
                   A 股实证中高分位以上未来一年负超额概率显著抬升。
     深度价值豁免 —— 分位极低且 PB 破净（左侧机会），一刀切会系统性错杀
                   银行/地产/资源股。
  C5 Stage 4   —— Weinstein 四阶段理论：价格跌破长期均线且均线下行，
                  属机构派发完成后的下跌段，估值便宜也是下跌中继。
  C6 换手/量比 —— 单日换手超流通盘 1/10 叠加量比数倍放大，是典型高位派发或游资对倒，
                  次日冲高回落概率高。
  C7 日均成交额 —— 刚过规模门槛但成交清淡的「流动性断层区」，冲击成本高，
                  机构建仓/退出困难。

【06 固化背景与变更约束】
  固化：C1–C3 于 2026-11-03 固化，禁止放宽（SSM 05-10）。放宽必须走 SSM 40 章程序。
  历史缺陷（2026-11-03 TOP10 曾实际出现的漏网）：
    - 000701 厦门信达  PB = -25.90（负净资产）却拿到基本面 80 分并排第 3
    - 002343 慈文传媒  PE = -103.2（亏损）+ 换手 44.2% 仍入选综合 TOP10
    - 601188 龙江交通  换手 18.9%、市值 48 亿（均为边界外）
  改阈值前必须先看「唯一主因归因」去重统计：多约束叠加会重复计数，
  表面命中数严重高估真实边际影响（SSM 40-10）。

【07 关键口径】
  时间口径 —— 估值/换手/市值优先取 trade_date 当日；当日缺失则回退最近可得交易日
             （LOOKBACK_DAYS 窗口内，PRM 20-30）。回退后仍缺失按缺失处理。
  fail-closed —— 任何字段缺失（含历史样本不足、均线样本不足）一律判定不通过；
                禁止默认通过、禁止插值、禁止零填充（SSM 10-10）。
  金额单位 —— amount_to_yi() 兼容「元 / 万元」两种落库口径，统一换算成亿元；
              无法判定量级时返回 None（按缺失处理，而非猜一个单位）。
  阶段判定 —— classify_stage() 用 MA50/MA200 及前段均值替代 30 周线，
              无样本时返回 None，由 C5 判为缺失淘汰。

【08 限制与已知缺陷】
  - classify_stage() 的「前段均值」取自 MA_SLOPE_LOOKBACK 日前的 MA_LONG，
    这是一阶差分的粗糙替代，无法识别 Stage 2→3 的量价背离细节。
  - amount_to_yi() 以 1e7 / 1e4 作量级分界：若上游误把「亿元」直接落库，
    该函数会判为无法识别而返回 None，导致 C7 大面积判缺失。属口径依赖，非缺陷但易踩。
  - volume_regime_score() 的乘数（0.85 / 1.0 / 1.15 / 0.9 / 0.7 / 0.5）为经验值，
    未经样本外验证，属启发式而非实证结论。
  - C4 豁免为「或」的简化实现（分位与 PB 同时满足即豁免），
    不区分银行/地产等行业的系统性低估特性，属有意取舍。
  - 本文件不取数、不查库：StockSnapshot 的组装由调用方负责，
    因此「组装时口径错了」本文件无法察觉。

【09 维护指引】
  - 只改顶部常量区，禁止改判定函数（SSM 40-20）。
  - 每次改阈值：跑 _check_constraints.py 记录前后淘汰率与各约束边际贡献
    → 跑 tests/test_hard_constraints.py 确认边界用例全绿 → 结论写入 docs/CHANGELOG.md
    → SSM 05 表若条目变化同步更新。
  - 新增约束必须满足 SSM 05-20 的最小充分性四条件（经济学依据 / 可计算 / 淘汰率 / 边界单测）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable, Sequence

import duckdb

CONSTRAINT_VERSION = "HC-2.0 / 2026-11-03（C1-C3 固化 + C4-C7 新增）"

# ---- 原有三条（2026-11-03 固化，禁止放宽）----
MAX_TURNOVER_PCT = 15.0
MIN_TOTAL_MV_YI = 50.0
LOOKBACK_DAYS = 90

# ---- C4 估值分位 ----
MAX_PE_QUANTILE_PCT = 90.0
MAX_PB_MRQ = 5.0
PE_QUANTILE_YEARS = 5
MIN_PE_SAMPLES = 120
DEEP_VALUE_PE_QUANTILE = 10.0
DEEP_VALUE_PB = 1.5

# ---- C5 趋势阶段 ----
TREND_WINDOW_DAYS = 500
MA_SHORT = 50
MA_LONG = 200
MA_SLOPE_LOOKBACK = 100
MA200_SLOPE_EPS = 0.005

# ---- C6 量能结构 ----
TURNOVER_HOT_PCT = 10.0
VOL_RATIO_HOT = 5.0
VOL_RATIO_EXTREME = 8.0
VOL_BASE_DAYS = 5

# ---- C7 中小盘流动性 ----
SMALL_CAP_BAND_YI = 80.0
MIN_AVG_AMOUNT_YI = 1.0
AMOUNT_WINDOW_DAYS = 20

# ---- 情绪面量能分档（供 stock_screener_v3 复用）----
TURNOVER_DEAD = 0.5
TURNOVER_THIN = 1.5
TURNOVER_MILD = 3.0
TURNOVER_HEALTHY_LOW = 5.0
TURNOVER_HEALTHY_HIGH = 10.0
VOL_RATIO_CALM = 1.5
VOL_RATIO_BAND_LOW = 3.0
VOL_RATIO_BAND_HIGH = 5.0

# ---- 资金流因子调节（供 stock_screener_v3 复用）----
FLOW_MIN_TURNOVER_PCT = 1.0
FLOW_MAX_PE_QUANTILE = 80.0
FLOW_DISCOUNT_LOW_TURNOVER = 0.4
FLOW_DISCOUNT_HIGH_VALUATION = 0.5

# ---- 估值口径切换（供 stock_screener_v3 复用）----
HIGH_MARGIN_PCT = 40.0
HIGH_INV_INCOME_PCT = 30.0


class HardConstraintViolation(RuntimeError):
    """最终组合中仍存在违反硬约束的标的——流程必须中断而非降级。"""


@dataclass(frozen=True)
class StockSnapshot:
    """单只标的在 trade_date 的约束判定输入（缺失为 None）。

    前 5 个字段为 HC-1.0 原有字段，保持位置参数兼容；
    HC-2.0 新增字段一律带默认值，可只按需传入。
    """

    symbol: str
    pe_ttm: float | None
    pb_mrq: float | None
    total_mv: float | None
    turnover_rate: float | None
    pe_quantile: float | None = None
    avg_amount_yi: float | None = None
    vol_ratio: float | None = None
    stage: str | None = None
    close: float | None = None
    ma200: float | None = None


def amount_to_yi(amount: float | None) -> float | None:
    """成交额统一换算为「亿元」。兼容 元 / 万元 两种落库口径。"""
    if amount is None or amount <= 0:
        return None
    v = float(amount)
    if v >= 1e7:
        return v / 1e8
    if v >= 1e4:
        return v / 1e4
    return None


def classify_stage(
    close: float | None,
    ma_short: float | None,
    ma_long: float | None,
    ma_long_prev: float | None,
) -> str | None:
    """Weinstein 四阶段判定（用 MA50/MA200 及其前段均值替代 30 周线）。

    Stage 1 筑底: 价在 MA200 下方，MA200 走平
    Stage 2 上升: 价站上 MA200，且 MA200 上行
    Stage 3 见顶: 价站上 MA200，但 MA200 走平/转弱（量价背离）
    Stage 4 下跌: 价跌破 MA200，且 MA200 下行
    """
    if not close or not ma_long or not ma_long_prev:
        return None
    slope = (ma_long - ma_long_prev) / ma_long_prev
    if close >= ma_long:
        if slope > MA200_SLOPE_EPS:
            return "Stage2-上升期"
        return "Stage3-见顶期"
    if slope < -MA200_SLOPE_EPS:
        return "Stage4-下跌期"
    return "Stage1-筑底期"


def _deep_value_exempt(s: StockSnapshot) -> bool:
    """深度价值豁免：极端低估 + 破净，允许分位法误判的左侧机会留在池内。"""
    if s.pe_quantile is None or s.pb_mrq is None:
        return False
    return s.pe_quantile < DEEP_VALUE_PE_QUANTILE and 0 < s.pb_mrq < DEEP_VALUE_PB


def _check_c1(s: StockSnapshot) -> str | None:
    """C1 估值有效性：PE_TTM > 0 且 PB_MRQ > 0。

    先判 PE 后判 PB：亏损（PE<=0）比负净资产更常见，优先给出更具体的淘汰原因。
    返回 None 表示通过；返回字符串即违反原因（字符串会拼进 "C1 ..." 供审计）。
    """
    if s.pe_ttm is None:
        return "PE缺失"
    if s.pe_ttm <= 0:
        return "亏损(PE<=0)"
    if s.pb_mrq is None:
        return "PB缺失"
    if s.pb_mrq <= 0:
        return "负净资产(PB<=0)"
    return None


def _check_c2(s: StockSnapshot) -> str | None:
    """C2 交易不过热：换手率严格小于 MAX_TURNOVER_PCT（等于阈值即淘汰）。"""
    if s.turnover_rate is None:
        return "换手率缺失"
    if s.turnover_rate >= MAX_TURNOVER_PCT:
        return f"换手过热({s.turnover_rate:.1f}%>={MAX_TURNOVER_PCT:.0f}%)"
    return None


def _check_c3(s: StockSnapshot) -> str | None:
    """C3 规模流动性：总市值严格大于 MIN_TOTAL_MV_YI（等于阈值即淘汰）。"""
    if s.total_mv is None:
        return "市值缺失"
    if s.total_mv <= MIN_TOTAL_MV_YI:
        return f"规模不足({s.total_mv:.1f}亿<={MIN_TOTAL_MV_YI:.0f}亿)"
    return None


def _check_c4(s: StockSnapshot) -> str | None:
    """C4 估值不处历史高位：PE 分位与 PB 双防线，深度价值豁免优先判定。

    判定顺序刻意如此：
      ① 分位缺失先淘汰（fail-closed，历史样本不足不得默认通过）；
      ② PB 缺失同样淘汰（PB 是第二道防线，不能因分位低就免检）；
      ③ 深度价值豁免先于阈值判定 —— 若先比阈值，豁免标的会因高分位被误杀；
      ④ 最后分别校验分位上限与 PB 上限。
    """
    if s.pe_quantile is None:
        return "PE分位缺失(历史样本不足)"
    if s.pb_mrq is None:
        return "PB缺失"
    if _deep_value_exempt(s):
        return None
    if s.pe_quantile >= MAX_PE_QUANTILE_PCT:
        return f"PE处历史高位(分位{s.pe_quantile:.1f}%>={MAX_PE_QUANTILE_PCT:.0f}%)"
    if s.pb_mrq >= MAX_PB_MRQ:
        return f"PB过高({s.pb_mrq:.2f}>={MAX_PB_MRQ:.1f})"
    return None


def _check_c5(s: StockSnapshot) -> str | None:
    """C5 趋势非下跌期：只拦 Stage4，其余阶段（含筑底/见顶）一律放行。

    见顶期（Stage3）不拦是刻意取舍：本约束目标是排除下跌段，
    而非预测见顶；见顶风险交由估值与量能约束承担。
    """
    if s.stage is None:
        return "趋势阶段缺失(K线样本不足)"
    if s.stage.startswith("Stage4"):
        return f"趋势下跌期({s.stage})"
    return None


def _check_c6(s: StockSnapshot) -> str | None:
    """C6 量能结构不过热：换手与量比「同时」越线才淘汰（与运算，非或运算）。

    单指标越线不构成派发特征：大换手但无放量多为存量博弈，
    大放量但换手温和多为资金试探；两者同现才是高位派发/对倒签名。
    """
    if s.turnover_rate is None:
        return "换手率缺失"
    if s.vol_ratio is None:
        return "量比缺失(前5日均量不足)"
    if s.turnover_rate >= TURNOVER_HOT_PCT and s.vol_ratio >= VOL_RATIO_HOT:
        return (f"高位派发(换手{s.turnover_rate:.1f}%>={TURNOVER_HOT_PCT:.0f}%"
                f"且量比{s.vol_ratio:.2f}>={VOL_RATIO_HOT:.0f})")
    return None


def _check_c7(s: StockSnapshot) -> str | None:
    """C7 中小盘流动性：仅约束「刚过规模门槛」的断层区，大市值标的直接放行。

    区间为闭区间 [MIN_TOTAL_MV_YI, SMALL_CAP_BAND_YI]；落在区间外立即返回 None，
    因此大盘股不会因为缺少 avg_amount_yi 而被判缺失淘汰。
    """
    if s.total_mv is None:
        return "市值缺失"
    if not (MIN_TOTAL_MV_YI <= s.total_mv <= SMALL_CAP_BAND_YI):
        return None
    if s.avg_amount_yi is None:
        return f"中小盘({s.total_mv:.0f}亿)日均成交额缺失"
    if s.avg_amount_yi <= MIN_AVG_AMOUNT_YI:
        return (f"中小盘流动性不足({s.total_mv:.0f}亿/{s.avg_amount_yi:.2f}亿"
                f"<={MIN_AVG_AMOUNT_YI:.0f}亿)")
    return None


@dataclass(frozen=True)
class HardConstraint:
    key: str
    name: str
    detail: str
    check: Callable[[StockSnapshot], str | None]

    def violation(self, snap: StockSnapshot) -> str | None:
        """返回带规则编号的违反原因（如 "C4 PE处历史高位(...)"），通过则返回 None。

        带编号是为了让 GateResult.rejected 可按 C1..C7 分组统计，
        从而支撑「唯一主因归因」（SSM 40-10）。
        """
        reason = self.check(snap)
        return f"{self.key} {reason}" if reason else None


HARD_CONSTRAINTS: tuple[HardConstraint, ...] = (
    HardConstraint("C1", "估值有效性", "PE_TTM>0 且 PB_MRQ>0（排除亏损与负净资产）", _check_c1),
    HardConstraint("C2", "交易不过热", f"换手率 < {MAX_TURNOVER_PCT:.0f}%（排除情绪过热）", _check_c2),
    HardConstraint("C3", "规模流动性", f"总市值 > {MIN_TOTAL_MV_YI:.0f}亿（排除微盘壳资源）", _check_c3),
    HardConstraint("C4", "估值不处历史高位",
                   f"PE 5年分位 < {MAX_PE_QUANTILE_PCT:.0f}% 且 PB_MRQ < {MAX_PB_MRQ:.1f}"
                   f"（深度价值豁免: 分位<{DEEP_VALUE_PE_QUANTILE:.0f}% 且 PB<{DEEP_VALUE_PB:.1f}）",
                   _check_c4),
    HardConstraint("C5", "趋势非下跌期",
                   f"不在 Weinstein Stage 4（MA{MA_LONG} 下方且 MA{MA_LONG} 下行）", _check_c5),
    HardConstraint("C6", "量能结构不过热",
                   f"禁止「换手 >= {TURNOVER_HOT_PCT:.0f}% 且 量比 >= {VOL_RATIO_HOT:.0f}」高位派发组合",
                   _check_c6),
    HardConstraint("C7", "中小盘流动性",
                   f"{MIN_TOTAL_MV_YI:.0f}~{SMALL_CAP_BAND_YI:.0f}亿区间要求 "
                   f"{AMOUNT_WINDOW_DAYS}日均成交额 > {MIN_AVG_AMOUNT_YI:.0f}亿", _check_c7),
)


def volume_regime_score(
    turnover: float | None,
    vol_ratio: float | None,
) -> tuple[float, str]:
    """换手率 × 量比 联合分档（满分 30）。

    最优区：换手 5~10% 且量比 3~5（有资金进场、未过度拥挤）。
    禁止区：换手 >=10% 且量比 >=5（已在 C6 出池，这里兜底给 0）。
    """
    if turnover is None:
        return 15.0, "换手缺失"

    if turnover < TURNOVER_DEAD:
        base, label = 5.0, "死水"
    elif turnover < TURNOVER_THIN:
        base, label = 10.0, "清淡"
    elif turnover < TURNOVER_MILD:
        base, label = 18.0, "温和"
    elif turnover < TURNOVER_HEALTHY_LOW:
        base, label = 25.0, "活跃"
    elif turnover < TURNOVER_HEALTHY_HIGH:
        base, label = 30.0, "健康活跃"
    elif turnover < MAX_TURNOVER_PCT:
        base, label = 15.0, "偏热"
    else:
        base, label = 0.0, "过热(硬约束淘汰)"

    if vol_ratio is None:
        return base, label

    if vol_ratio < VOL_RATIO_CALM:
        mult, tag = 0.85, "缩量"
    elif vol_ratio < VOL_RATIO_BAND_LOW:
        mult, tag = 1.0, "平量"
    elif vol_ratio < VOL_RATIO_BAND_HIGH:
        in_band = TURNOVER_MILD <= turnover < TURNOVER_HEALTHY_HIGH
        mult = 1.15 if in_band else 0.9
        tag = "放量启动" if in_band else "放量待确认"
    elif vol_ratio < VOL_RATIO_EXTREME:
        mult, tag = 0.7, "巨量"
    else:
        mult, tag = 0.5, "极端量比"

    return min(30.0, round(base * mult, 1)), f"{label}/{tag}"


@dataclass
class GateResult:
    """闸门结果：通过的标的 + 被淘汰标的及原因 + 分规则统计。"""

    trade_date: str
    total_in: int
    passed: list[str]
    rejected: dict[str, list[str]] = field(default_factory=dict)
    rule_hits: dict[str, int] = field(default_factory=dict)
    missing: int = 0

    @property
    def total_out(self) -> int:
        """出池数量（= 通过数）。注意不是入池数，命名沿用出池语义。"""
        return len(self.passed)

    def is_clean(self, codes: Iterable[str]) -> bool:
        """校验给定代码集合中没有任何一个出现在淘汰名单里。

        这是最终组合的终检入口（SSM 10-30）：返回 False 即必须中断，
        禁止把 False 当作警告后继续输出。
        """
        return all(c not in self.rejected for c in codes)

    def audit_lines(self) -> list[str]:
        """生成人读的审计文本：总淘汰率 + 逐规则命中数 + 缺失淘汰数。

        逐规则命中数之和会大于淘汰总数（多约束叠加重复计数），
        因此另需唯一主因归因才能得到真实边际影响（SSM 40-10）。
        """
        lines = [
            f"  硬约束闸门 {CONSTRAINT_VERSION}",
            f"  入池 {self.total_in:,} 只 → 出池 {self.total_out:,} 只 "
            f"(淘汰 {len(self.rejected):,} 只，占比 "
            f"{len(self.rejected) / max(self.total_in, 1) * 100:.1f}%)",
        ]
        for c in HARD_CONSTRAINTS:
            lines.append(f"    {c.key} {c.name}: {c.detail} → 命中 {self.rule_hits.get(c.key, 0):,} 只")
        if self.missing:
            lines.append(f"    (其中 {self.missing:,} 只因关键数据缺失被判不通过)")
        return lines


def _symbol_pred(symbols: Sequence[str] | None) -> str:
    """构造 SQL 的 `AND symbol IN ('a','b',...)` 片段；无标的时返回空串。

    单引号会被剥离，避免代码串污染 SQL。这是字符串拼接而非参数化查询，
    因此只允许传入受控的代码字符串（来源限本地库或交易所名单）。
    """
    if not symbols:
        return ""
    clean = [str(s).replace("'", "").strip() for s in symbols if s]
    if not clean:
        return ""
    return " AND symbol IN (" + ", ".join(f"'{s}'" for s in clean) + ")"


def load_snapshot(
    db: duckdb.DuckDBPyConnection,
    trade_date: date | str,
    symbols: Sequence[str] | None = None,
) -> dict[str, StockSnapshot]:
    """批量取 trade_date（含 90 日回退）的全套约束字段，一次查询覆盖全市场。

    Args:
        symbols: 限定标的范围；None 表示全市场（大池场景建议传入以提速）。
    """
    pred = _symbol_pred(symbols)
    rows = db.execute(
        f"""
        WITH v AS (
            SELECT symbol, pe_ttm, pb_mrq, total_mv,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM valuation
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {LOOKBACK_DAYS} DAY{pred}
        ), k AS (
            SELECT symbol, date, "close", volume, amount, turnover_rate,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL {TREND_WINDOW_DAYS} DAY{pred}
        ), cur AS (
            SELECT symbol, "close", volume, turnover_rate
            FROM k
            WHERE rn = 1 AND date >= CAST(? AS DATE) - INTERVAL {LOOKBACK_DAYS} DAY
        ), prev AS (
            SELECT symbol, AVG(volume) AS v_base, COUNT(volume) AS n_base
            FROM k WHERE rn BETWEEN 2 AND {VOL_BASE_DAYS + 1} GROUP BY symbol
        ), w20 AS (
            SELECT symbol, AVG(amount) AS a20, COUNT(amount) AS n20
            FROM k WHERE rn <= {AMOUNT_WINDOW_DAYS} GROUP BY symbol
        ), ma AS (
            SELECT symbol,
                   AVG(CASE WHEN rn <= {MA_SHORT} THEN "close" END) AS ma_s,
                   AVG(CASE WHEN rn <= {MA_LONG} THEN "close" END) AS ma_l,
                   AVG(CASE WHEN rn BETWEEN {MA_LONG + 1} AND {MA_LONG + MA_SLOPE_LOOKBACK}
                            THEN "close" END) AS ma_l_prev
            FROM k GROUP BY symbol
        ), hist AS (
            SELECT h.symbol, COUNT(*) AS npe,
                   AVG(CASE WHEN h.pe_ttm < c.pe_ttm THEN 1.0 ELSE 0.0 END) * 100 AS pe_pct
            FROM valuation h
            CROSS JOIN (SELECT symbol, pe_ttm FROM v WHERE rn = 1) c
            WHERE h.symbol = c.symbol
              AND h.date <= CAST(? AS DATE)
              AND h.date >= CAST(? AS DATE) - INTERVAL {PE_QUANTILE_YEARS * 365} DAY
              AND h.pe_ttm > 0
            GROUP BY h.symbol
        )
        SELECT v.symbol, v.pe_ttm, v.pb_mrq, v.total_mv,
               cur.turnover_rate, cur."close", cur.volume,
               prev.v_base, prev.n_base, w20.a20, w20.n20,
               ma.ma_s, ma.ma_l, ma.ma_l_prev,
               hist.pe_pct, hist.npe
        FROM v
        LEFT JOIN cur  ON cur.symbol  = v.symbol
        LEFT JOIN prev ON prev.symbol = v.symbol
        LEFT JOIN w20  ON w20.symbol  = v.symbol
        LEFT JOIN ma   ON ma.symbol   = v.symbol
        LEFT JOIN hist ON hist.symbol = v.symbol
        WHERE v.rn = 1
        """,
        (trade_date,) * 7,
    ).fetchall()

    out: dict[str, StockSnapshot] = {}
    for r in rows:
        (sym, pe, pb, mv, turn, close, volume, v_base, n_base,
         a20, n20, ma_s, ma_l, ma_l_prev, pe_pct, npe) = r

        vol_ratio = None
        if volume and v_base and n_base and v_base > 0:
            vol_ratio = float(volume) / float(v_base)

        pe_quantile = None
        if pe and pe > 0 and npe and npe >= MIN_PE_SAMPLES and pe_pct is not None:
            pe_quantile = float(pe_pct)

        avg_amount_yi = None
        if a20 and n20 and n20 >= AMOUNT_WINDOW_DAYS:
            avg_amount_yi = amount_to_yi(a20)

        out[sym] = StockSnapshot(
            symbol=sym,
            pe_ttm=pe,
            pb_mrq=pb,
            total_mv=mv,
            turnover_rate=turn,
            pe_quantile=pe_quantile,
            avg_amount_yi=avg_amount_yi,
            vol_ratio=vol_ratio,
            stage=classify_stage(close, ma_s, ma_l, ma_l_prev),
            close=close,
            ma200=ma_l,
        )
    return out


def evaluate(snap: StockSnapshot) -> list[str]:
    """返回该标的违反的硬约束列表；空列表表示全部通过。"""
    reasons = []
    for c in HARD_CONSTRAINTS:
        v = c.violation(snap)
        if v:
            reasons.append(v)
    return reasons


def apply_hard_constraints(
    db: duckdb.DuckDBPyConnection,
    trade_date: date | str,
    codes: Sequence[str],
    snapshot: dict[str, StockSnapshot] | None = None,
) -> GateResult:
    """对候选池执行七条硬约束，返回通过者与被淘汰者。"""
    snaps = snapshot if snapshot is not None else load_snapshot(db, trade_date, codes)

    passed: list[str] = []
    rejected: dict[str, list[str]] = {}
    rule_hits = {c.key: 0 for c in HARD_CONSTRAINTS}
    missing = 0

    for code in codes:
        snap = snaps.get(code)
        if snap is None:
            snap = StockSnapshot(code, None, None, None, None)
            missing += 1
        reasons = evaluate(snap)
        if reasons:
            rejected[code] = reasons
            for r in reasons:
                rule_hits[r.split(" ", 1)[0]] = rule_hits.get(r.split(" ", 1)[0], 0) + 1
        else:
            passed.append(code)

    return GateResult(
        trade_date=str(trade_date),
        total_in=len(codes),
        passed=passed,
        rejected=rejected,
        rule_hits=rule_hits,
        missing=missing,
    )


def assert_no_violation(codes: Iterable[str], gate: GateResult, stage: str) -> None:
    """最终防线：组合里只要还有违约标的，直接抛异常中断，不允许静默降级。"""
    bad = {c: gate.rejected[c] for c in codes if c in gate.rejected}
    if bad:
        detail = "; ".join(f"{c}({','.join(v)})" for c, v in bad.items())
        raise HardConstraintViolation(f"[{stage}] 组合含违反硬约束标的: {detail}")


def snapshot_one(
    db: duckdb.DuckDBPyConnection,
    code: str,
    trade_date: date | str,
) -> StockSnapshot:
    """单只标的快照（90日回退口径；任何字段缺失即为 None，判定时按不通过处理）。"""
    snap = load_snapshot(db, trade_date, [code]).get(code)
    if snap is None:
        return StockSnapshot(code, None, None, None, None)
    return snap


def check_code(
    db: duckdb.DuckDBPyConnection,
    code: str,
    trade_date: date | str,
) -> list[str]:
    """单只标的约束判定（供逐股评分入口使用）。"""
    return evaluate(snapshot_one(db, code, trade_date))