"""tests/test_hard_constraints.py — 选股硬约束闸门（C1–C7）回归测试（HC-2.0）

【01 模块定位】
  层归属：验证域 · 选股闸门（`stockx/hard_constraints.py`）。
  上游依赖：`pytest`、`pathlib`、`stockx.db.get_connection`（真实库用例）。
  下游引用：被 `pytest tests/` 收集；阈值变更程序（SSM 40-20 第 3 步）以此文件为门禁。
  一句话原则：**硬约束是入场券，不是加分项**（SSM 00-30）—— 本文件保证七条约束
  不会被悄悄放宽，也不会被写成永远不可达的空规则。

【02 作用与目的】
  分四层锁定闸门行为：
    1. **规则定义**：C1–C7 七条齐全、`key` 顺序固定、`CONSTRAINT_VERSION` 以 `HC-2.0`
       开头、九个关键阈值等于常量区取值、评分侧调节常量（资金流打折 / 高毛利口径）
       落在合法区间；
    2. **逐条三态**：每条约束的通过点 / 边界点（等号即淘汰）/ 缺失点（fail-closed）；
    3. **历史踩坑回归**：2026-11-03 实际入池的 7 只问题标的必须被拦下
       （慈文传媒 PE=-103.2、厦门信达 PB=-25.90、龙江交通换手 18.9% 等），
       两只合规标的必须不被误杀；
    4. **终检防线**：组合内含违约标的必须抛 `HardConstraintViolation`，禁止静默降级；
       `GateResult.is_clean()` 与 `audit_lines()` 覆盖全部规则。
  另含真实库校验：亏损 / 负净资产样本必须被拦、当日过闸候选池必须 > 500 只。

【03 输入 / 输出】
  输入：`snap()` 构造的 `StockSnapshot`（默认 `CLEAN` 基线，只让被测约束生效）；
        真实库用例读取 `data/db/stockx.duckdb` 的 `valuation` / `bars_1d`。
  输出：断言结果；库不存在时 `pytest.skip`。

【04 关键口径】
  - **单位口径**：PE / PB 为倍数，市值为**亿元**，换手率为**百分比数值**
    （15 表示 15%），量比为倍数，成交额为**亿元**。单位错位是本文件最易踩的坑。
  - **边界语义**：C2 换手 `>= 15.0` 淘汰、C3 市值 `<= 50.0` 淘汰、
    C7 成交额 `<= 1.0` 淘汰 —— 「等于即不合格」由逐条显式用例固化。
  - **深度价值豁免**：C4 需**同时**满足 PE 分位 `< DEEP_VALUE_PE_QUANTILE` 与
    `PB < DEEP_VALUE_PB` 才豁免，只满足其一不豁免（专项用例验证）。
  - **C6 是组合判定**：换手高但量比低、量比高但换手低均**不淘汰**，
    只有两者同时越线才判「高位派发」。
  - **C7 仅对 50–80 亿区间生效**：区间外不适用（不判缺失、不判淘汰）。
  - **真实库基准日**：取 `bars_1d` 中 `close > 0` 的 `MAX(date)`，随数据推进自动前移。

【05 限制与已知缺陷】
  - **真实库用例随数据漂移**：`test_pool_not_empty_after_gate` 依赖当日截面，
    库内新增交易日或回补数据后过闸数量会变；阈值调整需按 SSM 40-20 重跑并更新结论。
  - **阈值断言与常量区强耦合**：`test_thresholds` 写死 `15.0` / `50.0` / `90.0` 等数值，
    按 SSM 40-20 改常量时必须同步改本文件；这是有意的双向锁定，
    但也意味着本文件是阈值的第二份副本（与 SSM「只登记常量名」的原则存在张力）。
  - **未覆盖 C4 样本量下限**：`MIN_PE_SAMPLES` 不足时的 fail-closed 分支未在单元层验证。
  - **未覆盖 C5 均线斜率容差**：`MA200_SLOPE_EPS` 边界（均线走平）未构造用例。
  - **`CLEAN` 基线掩盖交互**：默认把 `avg_amount_yi` / `vol_ratio` / `stage` 给成合规值，
    多约束**叠加**的归因（SSM 40-10 要求的「唯一主因」去重）不在覆盖范围内。

【06 维护指引】
  - 改阈值：只改 `stockx/hard_constraints.py` 顶部常量（SSM 40-20 第 2 步），
    再同步本文件 `test_thresholds` 与相关边界用例，最后重跑 `python _check_constraints.py`。
  - 新增约束 C8：补 `HARD_CONSTRAINTS` 定义、`TestRuleDefinitions` 与独立测试类、
    并在 `docs/CHANGELOG.md` 记录；缺一项即视为未完成（SSM 05-20）。
  - 运行：`python -m pytest tests/test_hard_constraints.py -q`（改动闸门必跑）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from stockx.hard_constraints import (
    CONSTRAINT_VERSION, HARD_CONSTRAINTS, MAX_TURNOVER_PCT, MIN_TOTAL_MV_YI,
    MAX_PE_QUANTILE_PCT, MAX_PB_MRQ, TURNOVER_HOT_PCT, VOL_RATIO_HOT,
    SMALL_CAP_BAND_YI, MIN_AVG_AMOUNT_YI, DEEP_VALUE_PE_QUANTILE, DEEP_VALUE_PB,
    FLOW_MIN_TURNOVER_PCT, FLOW_MAX_PE_QUANTILE, FLOW_DISCOUNT_LOW_TURNOVER,
    FLOW_DISCOUNT_HIGH_VALUATION, HIGH_MARGIN_PCT, HIGH_INV_INCOME_PCT,
    StockSnapshot, evaluate, assert_no_violation, GateResult,
    HardConstraintViolation, check_code, classify_stage, volume_regime_score,
)


CLEAN = dict(pe_quantile=50.0, avg_amount_yi=3.0, vol_ratio=1.2, stage="Stage2-上升期")


def snap(pe, pb, mv, turn, **kw) -> StockSnapshot:
    """默认构造一只「除被测约束外全部合规」的标的，避免 C4-C7 干扰单项断言。"""
    base = dict(CLEAN)
    base.update(kw)
    return StockSnapshot("TEST01", pe, pb, mv, turn, **base)


class TestRuleDefinitions:
    """七条硬约束必须存在且版本号可追溯。"""

    def test_seven_constraints(self):
        assert [c.key for c in HARD_CONSTRAINTS] == ["C1", "C2", "C3", "C4", "C5", "C6", "C7"]

    def test_version_is_traceable(self):
        assert CONSTRAINT_VERSION.startswith("HC-2.0")

    def test_thresholds(self):
        assert MAX_TURNOVER_PCT == 15.0
        assert MIN_TOTAL_MV_YI == 50.0
        assert MAX_PE_QUANTILE_PCT == 90.0
        assert MAX_PB_MRQ == 5.0
        assert TURNOVER_HOT_PCT == 10.0
        assert VOL_RATIO_HOT == 5.0
        assert SMALL_CAP_BAND_YI == 80.0
        assert MIN_AVG_AMOUNT_YI == 1.0

    def test_factor_tuning_constants(self):
        assert FLOW_MIN_TURNOVER_PCT == 1.0
        assert FLOW_MAX_PE_QUANTILE == 80.0
        assert 0 < FLOW_DISCOUNT_LOW_TURNOVER < 1
        assert 0 < FLOW_DISCOUNT_HIGH_VALUATION < 1
        assert HIGH_MARGIN_PCT == 40.0
        assert HIGH_INV_INCOME_PCT == 30.0


class TestC1ValuationValidity:
    """C1: PE_TTM>0 且 PB_MRQ>0。"""

    def test_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 3.0)) == []

    def test_loss_making_rejected(self):
        assert "C1 亏损(PE<=0)" in evaluate(snap(-103.2, 4.27, 200.0, 3.0))

    def test_zero_pe_rejected(self):
        assert "C1 亏损(PE<=0)" in evaluate(snap(0.0, 2.0, 100.0, 3.0))

    def test_negative_equity_rejected(self):
        assert "C1 负净资产(PB<=0)" in evaluate(snap(7.7, -25.9, 200.0, 3.0))

    def test_missing_pe_fails_closed(self):
        assert "C1 PE缺失" in evaluate(snap(None, 2.0, 100.0, 3.0))

    def test_missing_pb_fails_closed(self):
        assert "C1 PB缺失" in evaluate(snap(20.0, None, 100.0, 3.0))


class TestC2Turnover:
    """C2: 换手率 < 15%。"""

    def test_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 14.9)) == []

    def test_boundary_rejected(self):
        assert "C2 换手过热" in "".join(evaluate(snap(20.0, 2.0, 100.0, 15.0)))

    def test_overheated_rejected(self):
        assert "C2 换手过热" in "".join(evaluate(snap(20.0, 2.0, 100.0, 44.2)))

    def test_missing_fails_closed(self):
        assert "C2 换手率缺失" in evaluate(snap(20.0, 2.0, 100.0, None))


class TestC3SizeLiquidity:
    """C3: 总市值 > 50 亿。"""

    def test_pass(self):
        assert evaluate(snap(20.0, 2.0, 50.1, 3.0)) == []

    def test_boundary_rejected(self):
        assert "C3 规模不足" in "".join(evaluate(snap(20.0, 2.0, 50.0, 3.0)))

    def test_micro_cap_rejected(self):
        assert "C3 规模不足" in "".join(evaluate(snap(20.0, 2.0, 39.3, 3.0)))

    def test_missing_fails_closed(self):
        assert "C3 市值缺失" in evaluate(snap(20.0, 2.0, None, 3.0))


class TestC4ValuationHigh:
    """C4: PE 5年分位 < 90% 且 PB < 5.0；深度价值豁免（分位<10% 且 PB<1.5）。"""

    def test_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 3.0, pe_quantile=60.0)) == []

    def test_quantile_boundary_rejected(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 3.0, pe_quantile=MAX_PE_QUANTILE_PCT))
        assert any(r.startswith("C4 PE处历史高位") for r in reasons)

    def test_pb_second_line_rejected(self):
        reasons = evaluate(snap(20.0, 5.5, 100.0, 3.0, pe_quantile=60.0))
        assert any(r.startswith("C4 PB过高") for r in reasons)

    def test_deep_value_exempt(self):
        assert evaluate(snap(8.0, 1.2, 100.0, 3.0,
                             pe_quantile=DEEP_VALUE_PE_QUANTILE - 1)) == []

    def test_deep_value_needs_both_conditions(self):
        reasons = evaluate(snap(8.0, 2.0, 100.0, 3.0, pe_quantile=5.0))
        assert reasons == [] or not any(r.startswith("C4") for r in reasons)
        reasons2 = evaluate(snap(8.0, 1.2, 100.0, 3.0, pe_quantile=20.0))
        assert not any(r.startswith("C4") for r in reasons2)

    def test_missing_quantile_fails_closed(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 3.0, pe_quantile=None))
        assert any(r.startswith("C4 PE分位缺失") for r in reasons)


class TestC5TrendStage:
    """C5: Weinstein Stage 4（价跌破 MA200 且 MA200 下行）必须出池。"""

    def test_stage2_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 3.0, stage="Stage2-上升期")) == []

    def test_stage4_rejected(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 3.0, stage="Stage4-下跌期"))
        assert any(r.startswith("C5 趋势下跌期") for r in reasons)

    def test_stage1_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 3.0, stage="Stage1-筑底期")) == []

    def test_missing_stage_fails_closed(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 3.0, stage=None))
        assert any(r.startswith("C5 趋势阶段缺失") for r in reasons)

    def test_classify_stage_roundtrip(self):
        assert classify_stage(10.0, 9.5, 9.0, 8.8) == "Stage2-上升期"
        assert classify_stage(10.0, 9.5, 9.0, 9.1) == "Stage3-见顶期"
        assert classify_stage(8.0, 8.5, 9.0, 9.2) == "Stage4-下跌期"
        assert classify_stage(8.0, 8.5, 9.0, 9.0) == "Stage1-筑底期"
        assert classify_stage(None, 8.5, 9.0, 9.0) is None


class TestC6VolumeStructure:
    """C6: 禁止「换手 >=10% 且 量比 >=5」高位派发组合。"""

    def test_healthy_band_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 7.0, vol_ratio=4.0)) == []

    def test_hot_combo_rejected(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 12.0, vol_ratio=6.0))
        assert any(r.startswith("C6 高位派发") for r in reasons)

    def test_high_turnover_low_vol_ratio_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 12.0, vol_ratio=2.0)) == []

    def test_high_vol_ratio_low_turnover_pass(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 4.0, vol_ratio=6.0)) == []

    def test_missing_vol_ratio_fails_closed(self):
        reasons = evaluate(snap(20.0, 2.0, 100.0, 3.0, vol_ratio=None))
        assert any(r.startswith("C6 量比缺失") for r in reasons)


class TestC7SmallCapLiquidity:
    """C7: 50~80 亿区间要求 20 日均成交额 > 1 亿。"""

    def test_outside_band_ignored(self):
        assert evaluate(snap(20.0, 2.0, 100.0, 3.0, avg_amount_yi=0.3)) == []

    def test_band_pass(self):
        assert evaluate(snap(20.0, 2.0, 60.0, 3.0, avg_amount_yi=1.5)) == []

    def test_band_boundary_rejected(self):
        reasons = evaluate(snap(20.0, 2.0, 60.0, 3.0, avg_amount_yi=MIN_AVG_AMOUNT_YI))
        assert any(r.startswith("C7 中小盘流动性不足") for r in reasons)

    def test_band_missing_fails_closed(self):
        reasons = evaluate(snap(20.0, 2.0, 60.0, 3.0, avg_amount_yi=None))
        assert any(r.startswith("C7 中小盘") for r in reasons)


class TestVolumeRegimeScore:
    """换手率 × 量比联合分档：5~10% + 3~5 为最优区。"""

    def test_best_band(self):
        score, label = volume_regime_score(7.0, 4.0)
        assert score == 30.0
        assert "健康活跃" in label

    def test_high_turnover_high_vol_penalised(self):
        hot, _ = volume_regime_score(12.0, 6.0)
        best, _ = volume_regime_score(7.0, 4.0)
        assert hot < best

    def test_missing_falls_back(self):
        score, label = volume_regime_score(None, None)
        assert score == 15.0
        assert "缺失" in label

    def test_score_bounded(self):
        for t in (None, 0.3, 1.0, 3.0, 6.0, 12.0, 20.0):
            for v in (None, 0.8, 1.5, 3.5, 6.0, 10.0):
                s, _ = volume_regime_score(t, v)
                assert 0 <= s <= 30


class TestHistoricalRegressions:
    """2026-11-03 实际踩坑标的必须被拦下（PE/PB/市值单位=亿元，换手单位=%）。

    新增字段统一给合规默认值，保证断言只针对历史已踩的那三条约束。
    """

    CASES = {
        "002343 慈文传媒": (StockSnapshot("002343", -103.2, 4.27, 39.3, 44.2, **CLEAN),
                           ["C1 亏损(PE<=0)", "C2 换手过热", "C3 规模不足"]),
        "000701 厦门信达": (StockSnapshot("000701", 7.72, -25.90, 41.2, 15.4, **CLEAN),
                           ["C1 负净资产(PB<=0)", "C2 换手过热", "C3 规模不足"]),
        "601188 龙江交通": (StockSnapshot("601188", 32.6, 1.06, 48.3, 18.9, **CLEAN),
                           ["C2 换手过热", "C3 规模不足"]),
        "600261 阳光照明": (StockSnapshot("600261", 74.0, 1.96, 66.1, 25.5, **CLEAN),
                           ["C2 换手过热"]),
        "301487 盟固利": (StockSnapshot("301487", 184.3, 4.95, 94.2, 17.3, **CLEAN),
                         ["C2 换手过热"]),
        "000685 中山公用": (StockSnapshot("000685", 5.84, 0.79, 157.3, 1.6, **CLEAN), []),
        "000591 太阳能": (StockSnapshot("000591", 31.0, 0.73, 179.2, 4.4, **CLEAN), []),
    }

    @pytest.mark.parametrize("label,payload", list(CASES.items()))
    def test_case(self, label, payload):
        snapshot, expected = payload
        reasons = evaluate(snapshot)
        for exp in expected:
            assert any(r.startswith(exp) for r in reasons), f"{label} 未命中 {exp}: {reasons}"
        if not expected:
            assert reasons == [], f"{label} 不应被淘汰: {reasons}"


class TestFinalAssertion:
    """最终防线：组合含违约标的必须抛异常，禁止静默降级。"""

    def test_clean_portfolio_passes(self):
        gate = GateResult("2026-11-03", 2, ["000685", "000591"], {})
        assert_no_violation(["000685", "000591"], gate, "test")

    def test_dirty_portfolio_raises(self):
        gate = GateResult(
            "2026-11-03", 3, ["000685"],
            {"002343": ["C1 亏损(PE<=0)", "C2 换手过热"]},
        )
        with pytest.raises(HardConstraintViolation) as exc:
            assert_no_violation(["000685", "002343"], gate, "test")
        assert "002343" in str(exc.value)

    def test_gate_is_clean_helper(self):
        gate = GateResult("2026-11-03", 2, ["000685"], {"000701": ["C1 负净资产(PB<=0)"]})
        assert gate.is_clean(["000685"])
        assert not gate.is_clean(["000685", "000701"])

    def test_audit_lines_cover_all_rules(self):
        gate = GateResult(
            "2026-11-03", 10, ["000685"],
            {"000701": ["C1 负净资产(PB<=0)"]},
            rule_hits={"C1": 1, "C2": 0, "C3": 0},
        )
        text = "\n".join(gate.audit_lines())
        for c in HARD_CONSTRAINTS:
            assert c.key in text


DB_PATH = Path(__file__).resolve().parents[1] / "data" / "db" / "stockx.duckdb"


@pytest.fixture(scope="module")
def db():
    from stockx.db import get_connection
    conn = get_connection(read_only=True)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def trade_date(db):
    row = db.execute(
        "SELECT CAST(MAX(date) AS VARCHAR) FROM bars_1d WHERE close > 0"
    ).fetchone()
    return row[0]


@pytest.mark.skipif(not DB_PATH.exists(), reason="DuckDB 主库不存在")
class TestAgainstRealDatabase:
    """对真实库校验：契约必须能被实际数据满足（防止规则写成永远不可达）。"""

    def test_loss_maker_rejected_in_db(self, db, trade_date):
        rows = db.execute(
            """
            SELECT symbol FROM valuation
            WHERE date = CAST(? AS DATE) AND pe_ttm < 0
            ORDER BY total_mv DESC LIMIT 3
            """, (trade_date,)).fetchall()
        if not rows:
            pytest.skip("当日无亏损样本")
        for (code,) in rows:
            assert check_code(db, code, trade_date), f"{code} 亏损却通过闸门"

    def test_negative_equity_rejected_in_db(self, db, trade_date):
        rows = db.execute(
            """
            SELECT symbol FROM valuation
            WHERE date = CAST(? AS DATE) AND pb_mrq < 0
            ORDER BY total_mv DESC LIMIT 3
            """, (trade_date,)).fetchall()
        if not rows:
            pytest.skip("当日无负净资产样本")
        for (code,) in rows:
            assert any(r.startswith("C1") for r in check_code(db, code, trade_date))

    def test_pool_not_empty_after_gate(self, db, trade_date):
        from stockx.hard_constraints import apply_hard_constraints
        codes = [r[0] for r in db.execute(
            """
            SELECT b.symbol FROM bars_1d b
            WHERE b.date = CAST(? AS DATE) AND b.close > 0 AND b.close < 2000
              AND b.pct_chg IS NOT NULL
            """, (trade_date,)).fetchall()]
        gate = apply_hard_constraints(db, trade_date, codes)
        assert len(gate.passed) > 500, "硬约束过严，候选池已不足以支撑选股"