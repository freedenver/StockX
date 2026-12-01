"""tests/test_multi_dim_recommend.py — 多维度并列推荐看板（MDR-1.0）回归测试

【01 模块定位】
  层归属：验证域 · M2 多维度并列推荐（`stockx/multi_dim_recommend.py`）。
  上游依赖：`pytest`、`stockx.hard_constraints.StockSnapshot`（构造判定输入）、
            `stockx.value_screens._Fundamentals`（构造财报输入）、`stockx.db.connect`（真实库冒烟）。
  下游引用：被 `pytest tests/` 收集；改动本文件顶部常量或维度判定顺序时以此文件为门禁。
  一句话原则：看板只做「适配 + 并列展示」，**不复制任何轨道的判定规则**，
  因此本文件只锁定三类东西：维度自身的边界三态、共振统计口径、以及「未过闸标的不进任何维度」。

【02 作用与目的】
  分四层锁定：
    1. **工具函数**：`_clip` / `_growth_pct`（上期非正返回 None）/ `_match_any`；
    2. **新增维度边界三态**：质量成长（PEG / 增速 / ROE / 现金流 / 行业排除）、
       筹码集中（户数降幅下限 / 户数过少 / 缺失 fail-closed）、
       资金动能（净流入下限 / 连续性 / 换手区间 / 追高 / 量纲异常 / SSM 20-10 打折）；
    3. **共振与渲染**：共振只在股票维度间统计（转债禁止参与）、条数门槛、排序键、看板文本结构；
    4. **真实库冒烟**：六维度 + 转债榜跑通，且所有命中标的都确实过了 C1–C7 闸门。

【03 输入 / 输出】
  输入：`StockSnapshot` + `_Fundamentals` 构造的合成标的（基线只让被测项生效）；
        真实库用例读取 `data/db/stockx.duckdb`。
  输出：断言结果；库不存在时 `pytest.skip`。

【04 关键口径】
  - **边界语义**：户数环比 `> -HOLDER_MIN_SHRINK_PCT` 淘汰（等于下限通过）；
    换手 `>= TURNOVER_HOT_PCT` 淘汰、`< TURNOVER_DEAD` 淘汰；PEG `> GARP_MAX_PEG` 淘汰。
  - **打折口径**：资金动能打分按 SSM 20-10 打折，系数唯一来源为 `hard_constraints.py`
    的 `FLOW_DISCOUNT_*`，本模块只导入不重定义（PRM 20-40）。
  - **fail-closed**：PE / 财务 / 户数 / 资金流任一关键字段缺失即淘汰，禁止插值。
    例外：PE 分位、量比、Weinstein 阶段只用于风险提示与打折，缺失不淘汰。
  - **共振口径**：只统计股票维度（转债 `cb` 维度必须被排除），门槛 `RESONANCE_MIN_DIMS`。

【05 限制与已知缺陷】
  - 合成用例不覆盖 `_load_flow()` 的 SQL 口径（窗口取数 / ROW_NUMBER 对齐），后者由真实库冒烟间接验证。
  - 真实库冒烟依赖当日截面，命中数量随数据推进变化；阈值调整需按 SSM 40-20 重跑。
  - 未覆盖 `_dim_dividend` / `_dim_trend` / `_dim_cb` 的判定分支 —— 它们的判定逻辑归
    `strategy_screens.py`，边界用例在 `tests/test_strategy_screens.py`（若有）中锁定。

【06 维护指引】
  - 新增维度：在 `DIMENSION_SPECS` 登记后，本文件补一组 `TestXxx` 边界用例。
  - 改阈值：只改 `multi_dim_recommend.py` 顶部常量区，再同步本文件断言与 SSM 25 章。
  - 运行：`python -m pytest tests/test_multi_dim_recommend.py -q`（改动看板必跑）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from stockx.hard_constraints import (
    FLOW_DISCOUNT_HIGH_VALUATION,
    FLOW_DISCOUNT_LOW_TURNOVER,
    FLOW_MAX_PE_QUANTILE,
    FLOW_MIN_TURNOVER_PCT,
    StockSnapshot,
    TURNOVER_DEAD,
    TURNOVER_HOT_PCT,
    apply_hard_constraints,
)
from stockx.multi_dim_recommend import (
    BOARD_DEFAULT_TOP_N,
    CB_DIMENSION_KEY,
    CB_SPEC,
    DIMENSION_ORDER,
    DIMENSION_SPECS,
    FLOW_AMOUNT_WINDOW,
    FLOW_MAX_20D_PCT,
    FLOW_MAX_ABS_NET_YI,
    FLOW_MIN_DAYS,
    FLOW_MIN_INFLOW_DAYS,
    FLOW_MIN_NET_YI,
    FLOW_WINDOW_DAYS,
    GARP_CYCLICAL_KEYWORDS,
    GARP_FINANCE_KEYWORDS,
    GARP_MAX_PE,
    GARP_MAX_PEG,
    GARP_MIN_MV_YI,
    GARP_MIN_NP_GROWTH_PCT,
    GARP_MIN_REV_GROWTH_PCT,
    GARP_MIN_ROE_PCT,
    HOLDER_MIN_COUNT,
    HOLDER_MIN_SHRINK_PCT,
    RESONANCE_MIN_DIMS,
    DimensionHit,
    MultiDimBoard,
    ResonanceEntry,
    _BoardContext,
    _clip,
    _dim_flow,
    _dim_garp,
    _dim_holder,
    _growth_pct,
    _match_any,
    _new_result,
    build_resonance,
    format_board,
)
from stockx.value_screens import _Fundamentals


def snap(
    pe=20.0,
    pb=2.0,
    mv=500.0,
    close=20.0,
    pe_quantile=30.0,
    turnover=3.0,
    vol_ratio=1.2,
    stage="Stage2-上升期",
) -> StockSnapshot:
    """默认构造一只「三档新增维度基线全过」的标的。"""
    return StockSnapshot(
        symbol="000000", pe_ttm=pe, pb_mrq=pb, total_mv=mv, turnover_rate=turnover,
        pe_quantile=pe_quantile, avg_amount_yi=5.0, vol_ratio=vol_ratio,
        stage=stage, close=close, ma200=close * 0.95,
    )


def fund(**kw) -> _Fundamentals:
    """默认构造一份「营收 +14.3% / 归母净利 +20% / ROE 15% / 经营现金流 45 亿」的年报。"""
    base = dict(
        np_cur=30e8, np_all_cur=30e8, eq_cur=200e8, eq_all_cur=200e8,
        ocf_cur=45e8, capex_cur=10e8, rev_cur=320e8, rev_prev=280e8,
        ta_cur=500e8, tl_cur=250e8, cash_cur=50e8,
        np_prev=25e8, eq_prev=190e8, eq_all_prev=190e8,
        ocf_n=2, ocf_pos_n=2, holder_count=50000, holder_change_pct=-10.0,
        avg_shares=10000.0,
    )
    base.update(kw)
    return _Fundamentals(**base)


def flow_row(
    close=20.0,
    close_base=19.0,
    turnover=3.0,
    amt=5e8,
    n_amt=FLOW_AMOUNT_WINDOW,
    net5=1.5e8,
    n5=FLOW_WINDOW_DAYS,
    pos5=FLOW_WINDOW_DAYS,
) -> dict:
    """默认构造一条「资金动能基线全过」的行情 + 资金流行（净流入 1.5 亿 / 5 日全流入）。"""
    return {
        "close": close, "close_base": close_base, "turnover": turnover,
        "amt": amt, "n_amt": n_amt, "net5": net5, "n5": n5, "pos5": pos5,
    }


def ctx(symbol="000000", s=None, f=None, industry="电子", name="某公司") -> _BoardContext:
    """构造单标的共享上下文（conn 传 None：被测维度不碰库）。"""
    sym_snap = s if s is not None else snap()
    sym_fund = f if f is not None else fund()
    return _BoardContext(
        conn=None,
        trade_date="2026-11-09",
        universe={symbol: (name, industry)},
        snaps={symbol: sym_snap},
        funds={symbol: sym_fund},
        gated={symbol},
    )


# ============================================================================
# 1. 工具函数
# ============================================================================

class TestHelpers:
    def test_clip_bounds(self):
        assert _clip(-1.0) == 0.0
        assert _clip(2.0) == 1.0
        assert _clip(0.5) == 0.5

    def test_growth_pct_basic(self):
        assert _growth_pct(320.0, 280.0) == pytest.approx(14.2857, abs=1e-4)

    def test_growth_pct_missing_returns_none(self):
        assert _growth_pct(None, 280.0) is None
        assert _growth_pct(320.0, None) is None

    def test_growth_pct_non_positive_base_returns_none(self):
        assert _growth_pct(320.0, 0.0) is None
        assert _growth_pct(320.0, -1.0) is None

    def test_match_any(self):
        assert _match_any("银行", GARP_FINANCE_KEYWORDS) is True
        assert _match_any("电子", GARP_FINANCE_KEYWORDS) is False
        assert _match_any("", GARP_FINANCE_KEYWORDS) is False


# ============================================================================
# 2. 质量成长 GARP
# ============================================================================

class TestGarp:
    def test_baseline_hits(self):
        res = _dim_garp(ctx(), None)
        assert res.passed == 1
        hit = res.hits[0]
        assert hit.dimension == "garp" and hit.tag == "质量成长"
        assert 0.0 <= hit.score <= 100.0
        assert hit.reasons and hit.metrics["peg"] <= GARP_MAX_PEG

    def test_peg_at_limit_passes(self):
        # np_growth = 25/20 − 1 = 25.0%（二进制可精确表示），PE 37.5 → PEG 恰好 1.5（不淘汰）
        res = _dim_garp(
            ctx(s=snap(pe=37.5), f=fund(np_cur=25e8, np_all_cur=25e8, np_prev=20e8)), None
        )
        assert res.passed == 1
        assert res.hits[0].metrics["peg"] == pytest.approx(GARP_MAX_PEG)

    def test_peg_above_limit_rejected(self):
        res = _dim_garp(
            ctx(s=snap(pe=37.6), f=fund(np_cur=25e8, np_all_cur=25e8, np_prev=20e8)), None
        )
        assert res.passed == 0
        assert res.rejected["PEG 超上限"] == 1

    def test_pe_above_growth_cap_rejected(self):
        res = _dim_garp(ctx(s=snap(pe=GARP_MAX_PE + 1.0)), None)
        assert res.passed == 0
        assert res.rejected["PE 超成长上限"] == 1

    def test_pe_just_below_cap_passes(self):
        # PE 39.99 接近成长上限，配 50% 利润增速 → PEG 0.80 仍在上限内
        res = _dim_garp(ctx(s=snap(pe=GARP_MAX_PE - 0.01), f=fund(np_prev=20e8)), None)
        assert res.passed == 1

    def test_revenue_growth_below_floor_rejected(self):
        res = _dim_garp(ctx(f=fund(rev_cur=300e8, rev_prev=280e8)), None)
        assert res.passed == 0
        assert res.rejected["营收增速不足"] == 1

    def test_net_profit_growth_below_floor_rejected(self):
        res = _dim_garp(ctx(f=fund(np_cur=28e8, np_prev=25e8)), None)
        assert res.passed == 0
        assert res.rejected["利润增速不足"] == 1

    def test_roe_below_floor_rejected(self):
        res = _dim_garp(ctx(f=fund(eq_cur=300e8, eq_all_cur=300e8)), None)
        assert res.passed == 0
        assert res.rejected["ROE 不足"] == 1

    def test_negative_operating_cash_flow_rejected(self):
        res = _dim_garp(ctx(f=fund(ocf_cur=-5e8)), None)
        assert res.passed == 0
        assert res.rejected["经营现金流为负"] == 1

    def test_market_value_below_floor_rejected(self):
        res = _dim_garp(ctx(s=snap(mv=GARP_MIN_MV_YI - 1.0)), None)
        assert res.passed == 0
        assert res.rejected["市值不足"] == 1

    def test_finance_industry_excluded(self):
        res = _dim_garp(ctx(industry=GARP_FINANCE_KEYWORDS[0]), None)
        assert res.passed == 0
        assert res.rejected["金融业（增速由规模驱动，PEG 失真）"] == 1

    def test_cyclical_industry_excluded(self):
        res = _dim_garp(ctx(industry=GARP_CYCLICAL_KEYWORDS[0]), None)
        assert res.passed == 0
        assert res.rejected["强周期行业（PEG 不适用）"] == 1

    def test_missing_fundamentals_fails_closed(self):
        c = _BoardContext(
            conn=None, trade_date="2026-11-09",
            universe={"000000": ("某公司", "电子")}, snaps={"000000": snap()},
            funds={}, gated={"000000"},
        )
        res = _dim_garp(c, None)
        assert res.passed == 0
        assert res.rejected["估值/财务缺失"] == 1

    def test_missing_revenue_history_fails_closed(self):
        res = _dim_garp(ctx(f=fund(rev_prev=None)), None)
        assert res.passed == 0
        assert res.rejected["营收/利润增速缺失"] == 1

    def test_hits_sorted_by_score(self):
        c = _BoardContext(
            conn=None, trade_date="2026-11-09",
            universe={"000001": ("甲", "电子"), "000002": ("乙", "电子")},
            snaps={"000001": snap(pe=20.0), "000002": snap(pe=10.0)},
            funds={"000001": fund(), "000002": fund()},
            gated={"000001", "000002"},
        )
        res = _dim_garp(c, None)
        assert res.passed == 2
        assert res.hits[0].score >= res.hits[1].score
        assert res.hits[0].symbol == "000002"

    def test_top_n_truncates_hits(self):
        res = _dim_garp(ctx(), 1)
        assert res.passed == 1 and len(res.hits) == 1


# ============================================================================
# 3. 筹码集中
# ============================================================================

class TestHolder:
    def test_baseline_hits(self):
        res = _dim_holder(ctx(), None)
        assert res.passed == 1
        hit = res.hits[0]
        assert hit.dimension == "holder" and hit.tag == "筹码集中"
        assert hit.metrics["holder_change_pct"] == pytest.approx(-10.0)

    def test_shrink_at_limit_passes(self):
        res = _dim_holder(ctx(f=fund(holder_change_pct=-HOLDER_MIN_SHRINK_PCT)), None)
        assert res.passed == 1

    def test_shrink_just_above_limit_rejected(self):
        res = _dim_holder(ctx(f=fund(holder_change_pct=-HOLDER_MIN_SHRINK_PCT + 0.01)), None)
        assert res.passed == 0
        assert res.rejected["户数未明显下降"] == 1

    def test_holder_growth_rejected(self):
        res = _dim_holder(ctx(f=fund(holder_change_pct=8.0)), None)
        assert res.passed == 0
        assert res.rejected["户数未明显下降"] == 1

    def test_too_few_holders_rejected(self):
        res = _dim_holder(ctx(f=fund(holder_count=HOLDER_MIN_COUNT - 1)), None)
        assert res.passed == 0
        assert res.rejected["股东户数过少（微盘壳资源）"] == 1

    def test_missing_holder_count_fails_closed(self):
        res = _dim_holder(ctx(f=fund(holder_change_pct=None)), None)
        assert res.passed == 0
        assert res.rejected["股东户数缺失"] == 1

    def test_missing_market_value_rejected(self):
        res = _dim_holder(ctx(s=snap(mv=None)), None)
        assert res.passed == 0
        assert res.rejected["市值缺失"] == 1

    def test_missing_snapshot_rejected(self):
        c = _BoardContext(
            conn=None, trade_date="2026-11-09",
            universe={"000000": ("某公司", "电子")}, snaps={}, funds={}, gated={"000000"},
        )
        res = _dim_holder(c, None)
        assert res.passed == 0
        assert res.rejected["估值/户数缺失"] == 1

    def test_score_capped_at_100(self):
        res = _dim_holder(
            ctx(s=snap(mv=5000.0), f=fund(holder_count=5000, holder_change_pct=-60.0)), None
        )
        assert res.hits[0].score == pytest.approx(100.0)


# ============================================================================
# 4. 资金动能
# ============================================================================

class TestFlow:
    def test_baseline_hits(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row()})
        assert res.passed == 1
        hit = res.hits[0]
        assert hit.dimension == "flow" and hit.tag == "资金动能"
        assert hit.metrics["inflow_days"] == FLOW_WINDOW_DAYS
        assert not any("打折" in r for r in hit.reasons)

    def test_missing_row_rejected(self):
        res = _dim_flow(ctx(), None, {})
        assert res.passed == 0
        assert res.rejected["行情/资金流缺失"] == 1

    def test_insufficient_flow_days_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(n5=FLOW_MIN_DAYS - 1)})
        assert res.passed == 0
        assert res.rejected["主力资金数据不足"] == 1

    def test_net_inflow_below_floor_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(net5=(FLOW_MIN_NET_YI - 0.02) * 1e8)})
        assert res.passed == 0
        assert res.rejected["累计净流入不足"] == 1

    def test_net_inflow_above_floor_passes(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(net5=(FLOW_MIN_NET_YI + 0.02) * 1e8)})
        assert res.passed == 1

    def test_inflow_not_persistent_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(pos5=FLOW_MIN_INFLOW_DAYS - 1)})
        assert res.passed == 0
        assert res.rejected["净流入不连续"] == 1

    def test_absurd_net_inflow_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(net5=(FLOW_MAX_ABS_NET_YI + 1.0) * 1e8)})
        assert res.passed == 0
        assert res.rejected["资金流数据量纲异常"] == 1

    def test_dead_turnover_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(turnover=TURNOVER_DEAD - 0.01)})
        assert res.passed == 0
        assert res.rejected["换手过低（死水）"] == 1

    def test_hot_turnover_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(turnover=TURNOVER_HOT_PCT)})
        assert res.passed == 0
        assert res.rejected["换手过热"] == 1

    def test_chasing_high_rejected(self):
        # 20 日涨幅 = 26/19 − 1 = +36.8% > 上限
        res = _dim_flow(ctx(), None, {"000000": flow_row(close=26.0)})
        assert res.passed == 0
        assert res.rejected["20 日涨幅过大（追高）"] == 1

    def test_chasing_limit_passes(self):
        close = 19.0 * (1.0 + FLOW_MAX_20D_PCT / 100.0) - 0.01
        res = _dim_flow(ctx(), None, {"000000": flow_row(close=close)})
        assert res.passed == 1

    def test_amount_below_floor_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(amt=0.5e8)})
        assert res.passed == 0
        assert res.rejected["日均成交额不足"] == 1

    def test_amount_samples_insufficient_rejected(self):
        res = _dim_flow(
            ctx(), None, {"000000": flow_row(n_amt=FLOW_AMOUNT_WINDOW - 6)}
        )
        assert res.passed == 0
        assert res.rejected["成交额样本不足"] == 1

    def test_missing_turnover_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(turnover=None)})
        assert res.passed == 0
        assert res.rejected["换手率缺失"] == 1

    def test_missing_base_close_rejected(self):
        res = _dim_flow(ctx(), None, {"000000": flow_row(close_base=None)})
        assert res.passed == 0
        assert res.rejected["行情样本不足"] == 1

    def test_low_turnover_discounted(self):
        # 换手 0.8%：不低于死水线、但低于 FLOW_MIN_TURNOVER_PCT → 按 SSM 20-10 打折
        base = _dim_flow(ctx(), None, {"000000": flow_row()}).hits[0].score
        res = _dim_flow(ctx(), None, {"000000": flow_row(turnover=FLOW_MIN_TURNOVER_PCT - 0.2)})
        assert res.passed == 1
        assert res.hits[0].score == pytest.approx(base * FLOW_DISCOUNT_LOW_TURNOVER, rel=1e-3)
        assert any("低换手打折" in r for r in res.hits[0].reasons)

    def test_high_valuation_discounted(self):
        base = _dim_flow(ctx(), None, {"000000": flow_row()}).hits[0].score
        res = _dim_flow(
            ctx(s=snap(pe_quantile=FLOW_MAX_PE_QUANTILE + 5.0)), None, {"000000": flow_row()}
        )
        assert res.passed == 1
        assert res.hits[0].score == pytest.approx(base * FLOW_DISCOUNT_HIGH_VALUATION, rel=1e-3)
        assert any("高分位打折" in r for r in res.hits[0].reasons)

    def test_both_discounts_multiply(self):
        base = _dim_flow(ctx(), None, {"000000": flow_row()}).hits[0].score
        res = _dim_flow(
            ctx(s=snap(pe_quantile=FLOW_MAX_PE_QUANTILE + 5.0)), None,
            {"000000": flow_row(turnover=FLOW_MIN_TURNOVER_PCT - 0.2)},
        )
        expect = base * FLOW_DISCOUNT_LOW_TURNOVER * FLOW_DISCOUNT_HIGH_VALUATION
        assert res.hits[0].score == pytest.approx(expect, rel=1e-3)


# ============================================================================
# 5. 共振统计与看板渲染
# ============================================================================

def hit(symbol: str, dim: str, score: float, name="某公司", industry="电子") -> DimensionHit:
    spec = DIMENSION_SPECS.get(dim, CB_SPEC)
    return DimensionHit(
        symbol=symbol, dimension=dim, score=score, name=name, industry=industry,
        tag=spec.label,
    )


class TestResonance:
    def test_two_dims_meet_threshold(self):
        dims = {"value": _new_result("value"), "garp": _new_result("garp")}
        dims["value"].hits = [hit("000000", "value", 70.0)]
        dims["garp"].hits = [hit("000000", "garp", 90.0)]
        entries = build_resonance(dims)
        assert len(entries) == 1
        assert entries[0].count == RESONANCE_MIN_DIMS
        # 命中按分数倒序，最高分维度排在前面
        assert entries[0].hits[0].dimension == "garp"

    def test_single_dim_not_resonant(self):
        dims = {"value": _new_result("value")}
        dims["value"].hits = [hit("000000", "value", 70.0)]
        assert build_resonance(dims) == []

    def test_cb_dimension_excluded(self):
        dims = {CB_DIMENSION_KEY: _new_result(CB_DIMENSION_KEY), "value": _new_result("value")}
        dims[CB_DIMENSION_KEY].hits = [hit("123456", CB_DIMENSION_KEY, 80.0)]
        dims["value"].hits = [hit("123456", "value", 80.0)]
        assert build_resonance(dims) == []

    def test_sort_by_count_then_score(self):
        dims = {
            "value": _new_result("value"), "garp": _new_result("garp"),
            "holder": _new_result("holder"),
        }
        dims["value"].hits = [hit("A", "value", 60.0), hit("B", "value", 50.0)]
        dims["garp"].hits = [hit("A", "garp", 60.0), hit("B", "garp", 50.0)]
        dims["holder"].hits = [hit("A", "holder", 60.0)]
        entries = build_resonance(dims)
        assert [e.symbol for e in entries] == ["A", "B"]
        assert entries[0].count == 3 and entries[1].count == 2

    def test_min_dims_override(self):
        dims = {"value": _new_result("value"), "garp": _new_result("garp")}
        dims["value"].hits = [hit("000000", "value", 70.0)]
        dims["garp"].hits = [hit("000000", "garp", 90.0)]
        assert build_resonance(dims, min_dims=3) == []


class TestFormatBoard:
    def _board(self) -> MultiDimBoard:
        dims = {"value": _new_result("value")}
        dims["value"].hits = [hit("000000", "value", 80.0)]
        dims["value"].passed = 1
        dims["value"].screened = 10
        cb = _new_result(CB_DIMENSION_KEY)
        cb.hits = [DimensionHit(
            symbol="123456", dimension=CB_DIMENSION_KEY, score=60.0,
            name="某转债", industry="可转债", tag="可转债",
            reasons=["债价 100.0 / 溢价率 5.0%"],
        )]
        return MultiDimBoard(
            trade_date="2026-11-09", universe=10, gated=5,
            dimensions=dims, cb_board=cb,
            resonance=[ResonanceEntry(
                symbol="000000", name="某公司", industry="电子",
                hits=[hit("000000", "value", 80.0)],
            )],
        )

    def test_sections_present(self):
        lines = format_board(self._board())
        text = "\n".join(lines)
        assert "多维度推荐看板" in text
        assert "【维度 1｜价值投资】" in text
        assert "【独立资产｜可转债双低】" in text
        assert "【跨维度共振】" in text
        assert "为什么分维度而不是合成一个总分" in text

    def test_reason_and_risk_lines(self):
        board = self._board()
        board.dimensions["value"].hits[0].reasons = ["PE 低", "ROE 高"]
        board.dimensions["value"].hits[0].risk_notes = ["PE 分位 88%（估值偏高）"]
        text = "\n".join(format_board(board))
        assert "推荐原因：PE 低 / ROE 高" in text
        assert "风险提示：PE 分位 88%（估值偏高）" in text

    def test_empty_dimension_renders_placeholder(self):
        board = self._board()
        board.dimensions["value"].hits = []
        text = "\n".join(format_board(board))
        assert "（本维度无命中）" in text

    def test_top_n_truncates(self):
        board = self._board()
        board.dimensions["value"].hits = [
            hit("000001", "value", 90.0), hit("000002", "value", 80.0),
        ]
        text = "\n".join(format_board(board, top_n=1))
        assert "000001" in text and "另有 1 只命中未展示" in text

    def test_dimension_order_constant(self):
        assert DIMENSION_ORDER == (
            "value", "dividend", "garp", "holder", "trend", "sequoia", "flow",
        )
        assert set(DIMENSION_ORDER) <= set(DIMENSION_SPECS)


# ============================================================================
# 6. 真实库冒烟
# ============================================================================

@pytest.fixture(scope="module")
def conn():
    from stockx.db import connect

    db = Path(__file__).resolve().parents[1] / "data" / "db" / "stockx.duckdb"
    if not db.exists():
        pytest.skip("本地 DuckDB 不存在，跳过真实库用例")
    with connect(read_only=True) as c:
        yield c


class TestRealDatabase:
    def test_board_runs_and_dimensions_complete(self, conn):
        from stockx.multi_dim_recommend import build_board

        board = build_board(conn, None, None)
        assert board.universe > 0
        assert board.gated > 0
        assert board.gated <= board.universe
        assert set(board.dimensions) == set(DIMENSION_ORDER)
        assert board.cb_board is not None

    def test_every_hit_passed_gate(self, conn):
        from stockx.multi_dim_recommend import build_board

        board = build_board(conn, None, None)
        symbols = sorted({h.symbol for res in board.dimensions.values() for h in res.hits})
        if not symbols:
            pytest.skip("当日无命中")
        gate = apply_hard_constraints(conn, board.trade_date, symbols)
        assert set(gate.passed) == set(symbols)

    def test_scores_within_bounds(self, conn):
        from stockx.multi_dim_recommend import build_board

        board = build_board(conn, None, None)
        for res in board.dimension_list():
            for h in res.hits:
                assert 0.0 <= h.score <= 100.0
                assert h.reasons
        for h in board.cb_board.hits:
            assert 0.0 <= h.score <= 100.0

    def test_cb_not_in_resonance(self, conn):
        from stockx.multi_dim_recommend import build_board

        board = build_board(conn, None, None)
        for e in board.resonance:
            assert e.count >= RESONANCE_MIN_DIMS
            assert all(h.dimension != CB_DIMENSION_KEY for h in e.hits)

    def test_top_n_default_is_positive(self):
        assert BOARD_DEFAULT_TOP_N > 0