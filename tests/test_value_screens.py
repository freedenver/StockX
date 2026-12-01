"""tests/test_value_screens.py — 价值投资独立轨道（VS-1.0）回归测试

【01 模块定位】
  层归属：验证域 · M2 价值选股（`stockx/value_screens.py`）。
  上游依赖：`pytest`、`stockx.hard_constraints.StockSnapshot`（构造判定输入）、
            `stockx.db.connect`（真实库冒烟用例）。
  下游引用：被 `pytest tests/` 收集；改动价值轨道阈值或判定顺序时以此文件为门禁。
  一句话原则：价值轨道与趋势跟随 / 红利低估值并列，**只在已过 C1–C7 闸门的集合内做二次判定**
  （SSM 25-80），本文件保证六层判定不会被悄悄放宽、也不会被写成永远不可达的空规则。

【02 作用与目的】
  分三层锁定：
    1. **纯函数边界**：两段式 DCF（负 FCF / 折现率不大于永续增速 / 增速与折现率的单调性）、
       每股内在价值（股本缺失 / 权益价值为负）、金融 PB-ROE 戈登锚（ROE 为负 / PB 为负 / 公式口径）、
       ROE 口径（权益为负 / 缺失返回 None）；
    2. **六层判定三态**：估值闸门、盈利质量、现金流、内在价值、筹码结构各自的
       通过点 / 边界点（等号即淘汰）/ 缺失点（fail-closed），以及金融豁免分支；
    3. **分档与加分**：三档 track 的归类规则、`value_priority_bonus()` 的上限约束。
  另含真实库冒烟：全市场跑通且命中标的全部满足价值层估值上限。

【03 输入 / 输出】
  输入：`StockSnapshot` + `_Fundamentals` 构造的合成标的（`BASE` 基线只让被测项生效）；
        真实库用例读取 `data/db/stockx.duckdb`。
  输出：断言结果；库不存在时 `pytest.skip`。

【04 关键口径】
  - **单位口径**：PE / PB 为倍数，市值与财务 `value` 字段均为**元**（市值转亿元由
    `snap.total_mv` 自带），自由现金流下限 `VALUE_MIN_FCF_YI` 为**亿元**。
  - **边界语义**：PE `> VALUE_MAX_PE_TTM` 淘汰（等于通过）；PB `> 上限` 淘汰；
    市值 `< VALUE_MIN_MV_YI` 淘汰；PE 分位 `>= VALUE_MAX_PE_QUANTILE_PCT` 淘汰；
    ROE `< VALUE_MIN_ROE_PCT` 淘汰；含金量 `< VALUE_MIN_OCF_TO_NP` 淘汰；
    安全边际 `< DCF_MIN_MARGIN_OF_SAFETY_PCT` 淘汰；户数增幅 `>= HOLDER_MAX_SURGE_PCT` 淘汰。
  - **金融豁免**：`VALUE_FINANCE_INDUSTRIES` 内的行业改用 `pb_roe` 锚，
    现金流层与负债率层整体跳过（存贷款变动使两者失真），对应打分为 0。
  - **股东户数缺失不淘汰**：只记 0 分（数据仅覆盖两期，属有意偏离 fail-closed，
    已在 `value_screens.py` 04/05 节登记）。
  - **track 是启发式分组**：不影响总分排序，只用于并列展示。

【05 限制与已知缺陷】
  - 合成用例只覆盖判定分支，不覆盖 `load_fundamentals()` 的 SQL 口径
    （年报取数、近 3 期现金流计数、股东户数取最近一期），后者由真实库冒烟间接验证。
  - 真实库冒烟依赖当日截面，命中数量会随数据推进变化；阈值调整需按 SSM 40-20 重跑。
  - 未覆盖 `top_n` 截断与 `hits_by_track()` 的边界（空列表 / 单档全命中）。
  - DCF 单测用解析式手算对照，不覆盖「增速被截断到上下限」的分支（该分支在 `_evaluate` 内）。

【06 维护指引】
  - 改阈值：只改 `stockx/value_screens.py` 顶部常量区，再同步本文件断言与 SSM 25-80 条目。
  - 新增价值维度：补常量、补本文件用例、并在 `docs/CHANGELOG.md` 记录。
  - 运行：`python -m pytest tests/test_value_screens.py -q`（改动价值轨道必跑）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from stockx.hard_constraints import StockSnapshot
from stockx.value_screens import (
    CONSTRAINT_VERSION,
    DCF_DISCOUNT_RATE_PCT,
    DCF_MIN_MARGIN_OF_SAFETY_PCT,
    DCF_TERMINAL_GROWTH_PCT,
    HOLDER_MAX_SURGE_PCT,
    VALUE_FINANCE_INDUSTRIES,
    VALUE_MAX_PE_QUANTILE_PCT,
    VALUE_MAX_PE_TTM,
    VALUE_MAX_PB,
    VALUE_MIN_FCF_YI,
    VALUE_MIN_MV_YI,
    VALUE_MIN_OCF_TO_NP,
    VALUE_MIN_ROE_PCT,
    VALUE_MAX_ROE_DROP_PCT,
    VALUE_PRIORITY_BASE,
    VALUE_PRIORITY_MAX,
    VALUE_PRIORITY_SCORE_WEIGHT,
    VALUE_TRACK_LABELS,
    _Fundamentals,
    _evaluate,
    _roe_pct,
    dcf_enterprise_value,
    dcf_intrinsic_per_share,
    hits_by_track,
    pb_roe_intrinsic_per_share,
    value_priority_bonus,
)


def snap(
    pe=VALUE_MAX_PE_TTM - 14.0,
    pb=1.5,
    mv=VALUE_MIN_MV_YI + 200.0,
    close=20.0,
    pe_quantile=20.0,
    turnover=1.0,
    avg_amount=3.0,
) -> StockSnapshot:
    """默认构造一只「六层全过」的标的，便于单项断言不被打扰。"""
    return StockSnapshot(
        symbol="000000", pe_ttm=pe, pb_mrq=pb, total_mv=mv, turnover_rate=turnover,
        pe_quantile=pe_quantile, avg_amount_yi=avg_amount, vol_ratio=1.2,
        stage="Stage1-筑底期", close=close, ma200=close * 1.1,
    )


def fund(**kw) -> _Fundamentals:
    """默认构造一份「ROE 15% / 含金量 1.5 / 自由现金流 35 亿 / 负债率 50%」的财报。"""
    base = dict(
        np_cur=30e8, np_all_cur=30e8, eq_cur=200e8, eq_all_cur=200e8,
        ocf_cur=45e8, capex_cur=10e8, rev_cur=300e8, rev_prev=280e8,
        ta_cur=500e8, tl_cur=250e8, cash_cur=50e8,
        np_prev=26e8, eq_prev=190e8, eq_all_prev=190e8,
        ocf_n=2, ocf_pos_n=2, holder_count=50000, holder_change_pct=-5.0,
        avg_shares=10000.0,
    )
    base.update(kw)
    return _Fundamentals(**base)


# ============================================================================
# 1. 纯函数边界
# ============================================================================

class TestDcf:
    def test_non_positive_fcf_returns_none(self):
        assert dcf_enterprise_value(0.0, 5.0, 10.0) is None
        assert dcf_enterprise_value(-1e8, 5.0, 10.0) is None

    def test_discount_not_above_terminal_growth_returns_none(self):
        assert dcf_enterprise_value(1e8, 5.0, DCF_TERMINAL_GROWTH_PCT) is None
        assert dcf_enterprise_value(1e8, 5.0, 1.0) is None

    def test_higher_growth_gives_higher_value(self):
        lo = dcf_enterprise_value(1e8, 2.0, DCF_DISCOUNT_RATE_PCT)
        hi = dcf_enterprise_value(1e8, 8.0, DCF_DISCOUNT_RATE_PCT)
        assert lo is not None and hi is not None
        assert hi > lo > 0

    def test_higher_discount_gives_lower_value(self):
        lo = dcf_enterprise_value(1e8, 5.0, DCF_DISCOUNT_RATE_PCT + 3.0)
        hi = dcf_enterprise_value(1e8, 5.0, DCF_DISCOUNT_RATE_PCT - 3.0)
        assert lo is not None and hi is not None
        assert hi > lo

    def test_negative_equity_returns_none(self):
        assert dcf_intrinsic_per_share(1e8, 5.0, net_debt=1e12, shares=1e8) is None

    def test_invalid_shares_returns_none(self):
        assert dcf_intrinsic_per_share(1e8, 5.0, 0.0, shares=0.0) is None
        assert dcf_intrinsic_per_share(1e8, 5.0, 0.0, shares=-1.0) is None

    def test_per_share_matches_enterprise_value(self):
        ev = dcf_enterprise_value(1e8, 5.0, DCF_DISCOUNT_RATE_PCT)
        per = dcf_intrinsic_per_share(1e8, 5.0, net_debt=1e9, shares=1e8)
        assert ev is not None and per is not None
        assert per == pytest.approx((ev - 1e9) / 1e8)


class TestPbRoeAnchor:
    def test_fair_pb_formula(self):
        # 合理 PB = ROE / (折现率 − 永续增速) = 15 / 7.5 = 2.0
        intrinsic = pb_roe_intrinsic_per_share(close=10.0, pb=1.0, roe_pct=15.0)
        assert intrinsic == pytest.approx(20.0)

    def test_current_pb_at_fair_value(self):
        intrinsic = pb_roe_intrinsic_per_share(close=10.0, pb=2.0, roe_pct=15.0)
        assert intrinsic == pytest.approx(10.0)

    def test_negative_roe_returns_none(self):
        assert pb_roe_intrinsic_per_share(10.0, 1.0, -3.0) is None

    def test_invalid_price_or_pb_returns_none(self):
        assert pb_roe_intrinsic_per_share(0.0, 1.0, 15.0) is None
        assert pb_roe_intrinsic_per_share(10.0, 0.0, 15.0) is None


class TestRoePct:
    def test_basic(self):
        assert _roe_pct(30e8, 200e8) == pytest.approx(15.0)

    def test_non_positive_equity_returns_none(self):
        assert _roe_pct(30e8, 0.0) is None
        assert _roe_pct(30e8, -1e8) is None

    def test_missing_returns_none(self):
        assert _roe_pct(None, 200e8) is None
        assert _roe_pct(30e8, None) is None


# ============================================================================
# 2. 六层判定三态
# ============================================================================

class TestValueGateBoundaries:
    def test_baseline_passes(self):
        hit, why = _evaluate("000000", snap(), fund())
        assert hit is not None and why == ""
        assert hit.score > 0

    def test_pe_at_upper_bound_passes(self):
        hit, _ = _evaluate("000000", snap(pe=VALUE_MAX_PE_TTM), fund())
        assert hit is not None

    def test_pe_above_upper_bound_rejected(self):
        hit, why = _evaluate("000000", snap(pe=VALUE_MAX_PE_TTM + 0.1), fund())
        assert hit is None and why == "PE 超上限"

    def test_pb_above_upper_bound_rejected(self):
        hit, why = _evaluate("000000", snap(pb=VALUE_MAX_PB + 0.01), fund())
        assert hit is None and why == "PB 超上限"

    def test_market_value_below_floor_rejected(self):
        hit, why = _evaluate("000000", snap(mv=VALUE_MIN_MV_YI - 0.1), fund())
        assert hit is None and why == "市值不足"

    def test_pe_quantile_at_upper_bound_rejected(self):
        hit, why = _evaluate(
            "000000", snap(pe_quantile=VALUE_MAX_PE_QUANTILE_PCT), fund()
        )
        assert hit is None and why == "PE 分位过高"

    def test_missing_pe_quantile_fails_closed(self):
        hit, why = _evaluate("000000", snap(pe_quantile=None), fund())
        assert hit is None and why == "PE 分位缺失"


class TestProfitQuality:
    def test_roe_below_floor_rejected(self):
        hit, why = _evaluate(
            "000000", snap(), fund(np_cur=19e8, np_all_cur=19e8)
        )
        assert hit is None and why == "ROE 不足"

    def test_roe_drop_beyond_limit_rejected(self):
        # 上期权益 190 亿 / 净利润 40 亿 → 上期 ROE 21.05%，本期 15% → 变动 −6.05pct
        hit, why = _evaluate(
            "000000", snap(), fund(np_prev=40e8)
        )
        assert hit is None and why == "ROE 大幅下滑"

    def test_roe_drop_at_limit_passes(self):
        # 上期 ROE = 15 + 5 = 20% → 上期净利润 = 190 亿 × 20% = 38 亿，变动恰为 −5pct
        hit, _ = _evaluate("000000", snap(), fund(np_prev=38e8))
        assert hit is not None

    def test_missing_previous_roe_fails_closed(self):
        hit, why = _evaluate("000000", snap(), fund(np_prev=None))
        assert hit is None and why == "ROE 历史缺失"


class TestCashFlow:
    def test_ocf_to_np_below_floor_rejected(self):
        hit, why = _evaluate("000000", snap(), fund(ocf_cur=20e8))
        assert hit is None and why == "利润含金量不足"

    def test_ocf_not_positive_two_years_rejected(self):
        hit, why = _evaluate("000000", snap(), fund(ocf_pos_n=1))
        assert hit is None and why == "经营现金流未连续为正"

    def test_free_cash_flow_below_floor_rejected(self):
        # ocf 30.1 亿 / capex 30 亿 → 含金量 1.00 达标、自由现金流 0.1 亿 < 下限
        hit, why = _evaluate("000000", snap(), fund(ocf_cur=30.1e8, capex_cur=30e8))
        assert hit is None and why == "自由现金流为负或不足"

    def test_free_cash_flow_negative_rejected(self):
        hit, why = _evaluate(
            "000000", snap(), fund(ocf_cur=60e8, capex_cur=80e8)
        )
        assert hit is None and why == "自由现金流为负或不足"

    def test_free_cash_flow_just_below_floor_rejected(self):
        # 含金量 1.5 已达标，自由现金流 = 下限 − 0.01 亿 → 只被 FCF 闸门拦下
        fcf = VALUE_MIN_FCF_YI * 1e8 - 1e6
        hit, why = _evaluate(
            "000000", snap(), fund(ocf_cur=45e8, capex_cur=45e8 - fcf)
        )
        assert hit is None and why == "自由现金流为负或不足"

    def test_debt_ratio_too_high_rejected(self):
        hit, why = _evaluate("000000", snap(), fund(ta_cur=100e8, tl_cur=70e8))
        assert hit is None and why == "资产负债率过高"


class TestIntrinsicValue:
    def test_margin_of_safety_below_floor_rejected(self):
        # 安全边际只取决于「权益价值 / 市值」，与收盘价无关：
        # 压低 FCF（capex 20 亿 → FCF 25 亿）使权益价值低于市值 × 1.15
        hit, why = _evaluate("000000", snap(), fund(capex_cur=20e8))
        assert hit is None and why == "安全边际不足"

    def test_invalid_intrinsic_rejected(self):
        # 负债率 50%（不触发负债率闸门）但净债务 1,000 亿 > 企业价值 → 权益价值为负 → invalid
        hit, why = _evaluate("000000", snap(), fund(ta_cur=2000e8, tl_cur=1000e8, cash_cur=0.0))
        assert hit is None and why == "内在价值无效(invalid)"

    def test_missing_revenue_history_fails_closed(self):
        hit, why = _evaluate("000000", snap(), fund(rev_prev=None))
        assert hit is None and why == "营收历史缺失"

    def test_growth_is_clipped(self):
        hit, _ = _evaluate("000000", snap(), fund(rev_cur=3000e8, rev_prev=280e8))
        assert hit is not None
        assert hit.metrics["growth_pct"] <= 20.0


class TestFinanceExemption:
    def test_finance_uses_pb_roe_and_skips_cash_flow(self):
        f = fund(ocf_cur=None, capex_cur=None, ta_cur=None, tl_cur=None)
        hit, why = _evaluate(
            "000000", snap(pb=1.5, pe_quantile=20.0), f,
            name="某银行", industry=VALUE_FINANCE_INDUSTRIES[0],
        )
        assert hit is not None and why == ""
        assert hit.metrics["valuation_mode"] == "pb_roe"
        assert hit.metrics["finance_exempt"] is True
        assert hit.scores["ocf"] == 0.0 and hit.scores["fcf"] == 0.0

    def test_non_finance_without_cash_flow_fails_closed(self):
        f = fund(ocf_cur=None)
        hit, why = _evaluate("000000", snap(), f, name="某制造", industry="有色金属")
        assert hit is None and why == "经营现金流缺失"

    def test_finance_pb_uses_looser_cap(self):
        # PB=4.0 超工商企业上限 3.0、但在金融上限 8.0 内；配 ROE 35%（合理 PB 4.67）才有安全边际
        hit, _ = _evaluate(
            "000000", snap(pb=VALUE_MAX_PB + 1.0), fund(np_cur=70e8, np_all_cur=70e8, np_prev=70e8),
            industry=VALUE_FINANCE_INDUSTRIES[0],
        )
        assert hit is not None


class TestChips:
    def test_holder_surge_at_limit_rejected(self):
        hit, why = _evaluate(
            "000000", snap(), fund(holder_change_pct=HOLDER_MAX_SURGE_PCT)
        )
        assert hit is None and why == "股东户数暴增"

    def test_holder_surge_just_below_limit_passes(self):
        hit, _ = _evaluate(
            "000000", snap(), fund(holder_change_pct=HOLDER_MAX_SURGE_PCT - 0.01)
        )
        assert hit is not None

    def test_missing_holder_not_rejected_but_zero_score(self):
        hit, _ = _evaluate("000000", snap(), fund(holder_change_pct=None))
        assert hit is not None
        assert hit.scores["chips"] == 0.0

    def test_holder_shrink_scores_full(self):
        hit, _ = _evaluate("000000", snap(), fund(holder_change_pct=-30.0))
        assert hit is not None
        assert hit.scores["chips"] == pytest.approx(10.0)


# ============================================================================
# 3. 分档与加分
# ============================================================================

class TestTrackAndBonus:
    def test_deep_value_track(self):
        hit, _ = _evaluate("000000", snap(pe=12.0, pb=1.2, pe_quantile=20.0), fund())
        assert hit is not None and hit.track == "deep_value"

    def test_quality_value_track(self):
        hit, _ = _evaluate(
            "000000", snap(pe=20.0, pb=2.5), fund(np_cur=40e8, np_all_cur=40e8, np_prev=30e8)
        )
        assert hit is not None and hit.track == "quality_value"

    def test_balanced_track(self):
        # ROE 14%（低于质量价值 15% 门槛）且未落入深度价值 PB/PE 区间 → 均衡价值
        hit, _ = _evaluate(
            "000000", snap(pe=20.0, pb=2.5), fund(np_cur=28e8, np_all_cur=28e8)
        )
        assert hit is not None and hit.track == "balanced"

    def test_track_labels_cover_all_tracks(self):
        for t in VALUE_PRIORITY_BASE:
            assert t in VALUE_TRACK_LABELS

    def test_hits_by_track_partitions(self):
        a, _ = _evaluate("000001", snap(pe=12.0, pb=1.2, pe_quantile=20.0), fund())
        b, _ = _evaluate(
            "000002", snap(pe=20.0, pb=2.5), fund(np_cur=40e8, np_all_cur=40e8, np_prev=30e8)
        )
        groups = hits_by_track([a, b])
        assert set(groups) == set(VALUE_TRACK_LABELS)
        assert [h.symbol for h in groups["deep_value"]] == ["000001"]
        assert [h.symbol for h in groups["quality_value"]] == ["000002"]

    def test_priority_bonus_capped(self):
        hit, _ = _evaluate("000000", snap(), fund())
        assert hit is not None
        bonus = value_priority_bonus(hit)
        assert bonus <= VALUE_PRIORITY_MAX
        assert bonus == pytest.approx(
            min(VALUE_PRIORITY_MAX, VALUE_PRIORITY_BASE[hit.track] + hit.score * VALUE_PRIORITY_SCORE_WEIGHT)
        )


# ============================================================================
# 4. 真实库冒烟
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
    def test_screen_runs_and_gate_passed_positive(self, conn):
        from stockx.value_screens import screen_value_result

        td = conn.execute("SELECT MAX(date) FROM bars_1d WHERE close > 0").fetchone()[0]
        if not td:
            pytest.skip("bars_1d 为空")
        res = screen_value_result(conn, td)
        assert res.universe > 0
        assert res.gate_passed > 0
        assert res.value_passed == len(res.hits)

    def test_hits_respect_value_caps(self, conn):
        from stockx.value_screens import screen_value_result

        td = conn.execute("SELECT MAX(date) FROM bars_1d WHERE close > 0").fetchone()[0]
        if not td:
            pytest.skip("bars_1d 为空")
        res = screen_value_result(conn, td)
        for h in res.hits:
            assert h.metrics["pe"] <= VALUE_MAX_PE_TTM
            assert h.metrics["total_mv_yi"] >= VALUE_MIN_MV_YI
            assert h.metrics["margin_of_safety_pct"] >= DCF_MIN_MARGIN_OF_SAFETY_PCT
            assert h.track in VALUE_TRACK_LABELS
            assert CONSTRAINT_VERSION.startswith("VS-1.0")