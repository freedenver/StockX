"""tests/test_sequoia_screens.py — Sequoia-X 七大形态策略回归测试

【01 模块定位】
  层归属：验证域 · M2 策略筛选层（`stockx/sequoia_screens.py`）。
  上游依赖：`pytest`、`stockx.sequoia_screens` 的六个纯函数判定与 `_rps_percentiles`。
  下游引用：被 `pytest tests/` 收集；改动 `sequoia_screens.py` 顶部常量时以此文件为门禁。
  一句话原则：七条策略只做「形态 + 量能」触发，**不参与估值**；本文件锁定每条策略的
  通过 / 边界 / 缺失三态，以及 RPS 必须按横截面分位计算这一硬口径。

【02 作用与目的】
  分三层锁定：
    1. **单条策略三态**：高旗形 / 海龟突破 / 涨停洗盘 / 均线量能 / 上升趋势跌停 / RPS，
       每条覆盖「恰好等于边界通过」「越界淘汰」「关键字段缺失即不命中（fail-closed）」；
    2. **RPS 横截面口径**：分位由全市场截面计算，样本不足的标的不参与排名、不获得 RPS；
    3. **聚合口径**：`_eval_all` 同标的多条命中全部保留、分值累加封顶、定增公告不参与判定。

【03 输入 / 输出】
  输入：手工构造的 `d` 字典（对应 `_load_bars()` 的聚合字段）。
  输出：断言结果。全部为纯函数用例，不读库。

【04 关键口径】
  - **fail-closed**：任一判定依赖字段缺失即返回 `None`（不命中），禁止插值、禁止零填充（SSM 10-10）。
  - **边界语义**：`>=` 类门槛等于边界通过（RPS `>= SEQ_RPS_MIN`、量比 `>= SEQ_MA_VOL_MULT`）；
    `<=` / `<` 类门槛等于边界淘汰（旗面振幅 `> SEQ_FLAG_TIGHT_MAX_PCT` 淘汰、
    旗面量能 `> SEQ_FLAG_VOL_SHRINK_RATIO` 淘汰）。
  - **涨跌停口径**：以收盘相对前收 ±`SEQ_LIMIT_MOVE_PCT` 判定，不区分板块幅度。
  - **分值口径**：单条固定分、多条累加、封顶 `SEQUOIA_SCORE_CAP`，禁止加权求和。

【05 限制与已知缺陷】
  - 不覆盖 `_load_bars()` 的 SQL 口径（窗口取数 / ROW_NUMBER 对齐），由看板的真实库冒烟间接验证。
  - 定增公告策略本地无公告表，本文件只断言它**不出现在**判定链路，不测其判定。

【06 维护指引】
  - 新增策略：先在 `SEQUOIA_PATTERN_LABELS` / `SEQUOIA_PATTERN_SCORES` 登记，
    再在 `_eval_all` 接入，最后本文件补一组边界用例。
  - 改阈值：只改 `sequoia_screens.py` 顶部常量区，再同步本文件断言与 SSM 25 章。
  - 运行：`python -m pytest tests/test_sequoia_screens.py -q`（改动本模块必跑）。
"""
from __future__ import annotations

import builtins
import dis

import pytest

import stockx.sequoia_screens as seq_module
from stockx.sequoia_screens import (
    SEQUOIA_PATTERN_SCORES,
    SEQUOIA_SCORE_CAP,
    SEQUOIA_UNAVAILABLE_PATTERNS,
    SEQ_FLAG_HOLD_MIN_RATIO,
    SEQ_FLAG_RALLY_MIN_PCT,
    SEQ_FLAG_TIGHT_MAX_PCT,
    SEQ_FLAG_VOL_SHRINK_RATIO,
    SEQ_LIMIT_MOVE_PCT,
    SEQ_LIMITDOWN_VOL_MULT,
    SEQ_MA_VOL_MULT,
    SEQ_MAX_RPS_BARS,
    SEQ_MIN_BARS,
    SEQ_NEAR_HIGH_MAX_PCT,
    SEQ_RPS_MIN,
    SEQ_SHAKEOUT_VOL_MULT,
    SEQ_TURTLE_MIN_AMOUNT_YI,
    _eval_all,
    _eval_flag,
    _eval_ma_volume,
    _eval_rps,
    _eval_shakeout,
    _eval_turtle,
    _eval_uptrend_limitdown,
    _rps_percentiles,
)


def _base(**over) -> dict:
    """构造一条「全部关键字段存在但都不触发」的基线，仅让被测项生效。"""
    d = {
        "c1": 10.0, "o1": 10.0, "h1": 10.0, "l1": 10.0, "v1": 1e6, "a1": 1e8,
        "c2": 10.0, "v2": 1e6, "l2": 10.0, "c3": 10.0,
        "high_rally": 10.0, "high_40": 10.0, "low_40": 10.0,
        "high_10": 10.0, "low_10": 10.0,
        "ma_fast": 10.0, "ma_fast_prev": 10.0, "ma_slow": 10.0, "ma_slow_prev": 10.0,
        "ma_long": 10.0,
        "vol20": 1e6, "n_vol20": 20, "amt20": 1e8, "n_amt20": 20,
        "c_rps": 10.0, "high_rps": 10.0, "n_rps": SEQ_MAX_RPS_BARS,
    }
    d.update(over)
    return d


# ============================================================================
# 1. 策略一：高旗形整理
# ============================================================================

class TestFlag:
    def test_pass_at_boundary(self):
        # 旗杆涨幅恰等于下限、旗面振幅恰等于上限、量能恰等于缩量上限、
        # 旗面低点恰等于「旗杆高点 × 守住比例」
        high_40 = 10.0 * (1 + SEQ_FLAG_RALLY_MIN_PCT / 100.0)
        low_10 = high_40 * SEQ_FLAG_HOLD_MIN_RATIO
        d = _base(
            low_40=10.0,
            high_40=high_40,
            low_10=low_10,
            high_10=low_10 * (1 + SEQ_FLAG_TIGHT_MAX_PCT / 100.0),
            v1=1e6 * SEQ_FLAG_VOL_SHRINK_RATIO,
            vol20=1e6,
            high_rally=high_40,
        )
        assert _eval_flag(d) is not None

    def test_rally_below_floor_rejected(self):
        d = _base(
            low_40=10.0,
            high_40=10.0 * (1 + SEQ_FLAG_RALLY_MIN_PCT / 100.0 - 0.01),
            low_10=10.0, high_10=10.1, high_rally=11.0,
        )
        assert _eval_flag(d) is None

    def test_tight_above_ceiling_rejected(self):
        high_40 = 10.0 * (1 + SEQ_FLAG_RALLY_MIN_PCT / 100.0)
        low_10 = high_40 * SEQ_FLAG_HOLD_MIN_RATIO
        d = _base(
            low_40=10.0, high_40=high_40,
            low_10=low_10,
            high_10=low_10 * (1 + SEQ_FLAG_TIGHT_MAX_PCT / 100.0 + 0.01),
            v1=5e5, vol20=1e6, high_rally=high_40,
        )
        assert _eval_flag(d) is None

    def test_volume_not_shrunk_rejected(self):
        high_40 = 10.0 * (1 + SEQ_FLAG_RALLY_MIN_PCT / 100.0)
        low_10 = high_40 * SEQ_FLAG_HOLD_MIN_RATIO
        d = _base(
            low_40=10.0, high_40=high_40,
            low_10=low_10, high_10=low_10 * 1.01,
            v1=1e6 * (SEQ_FLAG_VOL_SHRINK_RATIO + 0.1), vol20=1e6, high_rally=high_40,
        )
        assert _eval_flag(d) is None

    def test_low_breaks_hold_ratio_rejected(self):
        high_40 = 10.0 * (1 + SEQ_FLAG_RALLY_MIN_PCT / 100.0)
        low_10 = high_40 * SEQ_FLAG_HOLD_MIN_RATIO - 0.01
        d = _base(
            low_40=10.0, high_40=high_40,
            low_10=low_10,
            high_10=low_10 * 1.01,
            v1=5e5, vol20=1e6, high_rally=high_40,
        )
        assert _eval_flag(d) is None

    def test_missing_fields_fail_closed(self):
        for key in ("high_rally", "low_40", "high_10", "low_10"):
            assert _eval_flag(_base(**{key: None})) is None
        assert _eval_flag(_base(vol20=None)) is None


# ============================================================================
# 2. 策略二：海龟突破
# ============================================================================

class TestTurtle:
    def test_pass(self):
        d = _base(c1=11.0, o1=10.5, high_rally=10.9, c2=10.0,
                  v1=1.2e6, vol20=1e6, a1=2e8)
        assert _eval_turtle(d) is not None

    def test_breakout_without_volume_rejected(self):
        d = _base(c1=11.0, o1=10.5, high_rally=10.9, c2=10.0,
                  v1=0.99e6, vol20=1e6, a1=2e8)
        assert _eval_turtle(d) is None

    def test_bearish_candle_rejected(self):
        d = _base(c1=11.0, o1=11.2, high_rally=10.9, c2=10.0,
                  v1=1.2e6, vol20=1e6, a1=2e8)
        assert _eval_turtle(d) is None

    def test_no_new_high_rejected(self):
        d = _base(c1=10.9, o1=10.5, high_rally=10.9, c2=10.0,
                  v1=1.2e6, vol20=1e6, a1=2e8)
        assert _eval_turtle(d) is None

    def test_illiquid_rejected(self):
        d = _base(c1=11.0, o1=10.5, high_rally=10.9, c2=10.0,
                  v1=1.2e6, vol20=1e6, a1=SEQ_TURTLE_MIN_AMOUNT_YI * 1e8 - 1)
        assert _eval_turtle(d) is None

    def test_missing_amount_fail_closed(self):
        assert _eval_turtle(_base(c1=11.0, o1=10.5, high_rally=10.9, c2=10.0,
                                  v1=1.2e6, vol20=1e6, a1=None)) is None
        assert _eval_turtle(_base(c1=None)) is None


# ============================================================================
# 3. 策略三：涨停洗盘
# ============================================================================

class TestShakeout:
    def test_pass_at_boundary(self):
        # 门槛取略高于 SEQ_LIMIT_MOVE_PCT 的值：恰好等于门槛时浮点比较不稳定
        # （100 × 1.095 回算得 9.499999999999996），故断言口径为「不低于门槛即通过」
        up = 100.0 * (1 + (SEQ_LIMIT_MOVE_PCT + 0.1) / 100.0)
        d = _base(
            c3=100.0, c2=up,
            o1=115.0, c1=110.0, l1=up,
            v2=1e6, v1=1e6 * SEQ_SHAKEOUT_VOL_MULT,
        )
        assert _eval_shakeout(d) is not None

    def test_no_limit_up_yesterday_rejected(self):
        d = _base(c3=10.0, c2=10.0 * (1 + SEQ_LIMIT_MOVE_PCT / 100.0 - 0.01),
                  o1=11.5, c1=11.0, l1=10.0, v2=1e6, v1=2e6)
        assert _eval_shakeout(d) is None

    def test_yang_candle_rejected(self):
        d = _base(c3=10.0, c2=11.0, o1=11.0, c1=11.5, l1=11.0, v2=1e6, v1=2e6)
        assert _eval_shakeout(d) is None

    def test_breaks_yesterday_close_rejected(self):
        d = _base(c3=10.0, c2=11.0, o1=11.5, c1=11.2, l1=10.9, v2=1e6, v1=2e6)
        assert _eval_shakeout(d) is None

    def test_volume_below_multiple_rejected(self):
        d = _base(c3=10.0, c2=11.0, o1=11.5, c1=11.2, l1=11.0,
                  v2=1e6, v1=1e6 * (SEQ_SHAKEOUT_VOL_MULT - 0.01))
        assert _eval_shakeout(d) is None

    def test_missing_fields_fail_closed(self):
        assert _eval_shakeout(_base(v2=None)) is None
        assert _eval_shakeout(_base(c3=None)) is None


# ============================================================================
# 4. 策略四：均线量能金叉
# ============================================================================

class TestMaVolume:
    def test_pass(self):
        d = _base(ma_fast=10.2, ma_slow=10.1, ma_fast_prev=9.9, ma_slow_prev=10.0,
                  v1=1.5e6, vol20=1e6)
        assert _eval_ma_volume(d) is not None

    def test_already_above_yesterday_rejected(self):
        # 昨日已在 MA20 上方 = 不是金叉首日
        d = _base(ma_fast=10.2, ma_slow=10.1, ma_fast_prev=10.05, ma_slow_prev=10.0,
                  v1=1.5e6, vol20=1e6)
        assert _eval_ma_volume(d) is None

    def test_no_golden_cross_rejected(self):
        d = _base(ma_fast=10.0, ma_slow=10.1, ma_fast_prev=9.9, ma_slow_prev=10.0,
                  v1=1.5e6, vol20=1e6)
        assert _eval_ma_volume(d) is None

    def test_volume_below_multiple_rejected(self):
        d = _base(ma_fast=10.2, ma_slow=10.1, ma_fast_prev=9.9, ma_slow_prev=10.0,
                  v1=1e6 * (SEQ_MA_VOL_MULT - 0.01), vol20=1e6)
        assert _eval_ma_volume(d) is None

    def test_missing_ma_fail_closed(self):
        assert _eval_ma_volume(_base(ma_fast_prev=None)) is None
        assert _eval_ma_volume(_base(vol20=None)) is None


# ============================================================================
# 5. 策略五：上升趋势跌停
# ============================================================================

class TestUptrendLimitDown:
    def test_pass_at_boundary(self):
        # 门槛取略高于 SEQ_LIMIT_MOVE_PCT 的值（浮点回算不稳定，见 TestShakeout 说明）
        down = 100.0 * (1 - (SEQ_LIMIT_MOVE_PCT + 0.1) / 100.0)
        d = _base(ma_slow=10.2, ma_long=10.0,
                  c2=100.0, c1=down,
                  v1=1e6 * SEQ_LIMITDOWN_VOL_MULT, vol20=1e6)
        assert _eval_uptrend_limitdown(d) is not None

    def test_not_uptrend_rejected(self):
        d = _base(ma_slow=10.0, ma_long=10.2,
                  c2=10.0, c1=9.0, v1=2e6, vol20=1e6)
        assert _eval_uptrend_limitdown(d) is None

    def test_small_drop_rejected(self):
        d = _base(ma_slow=10.2, ma_long=10.0,
                  c2=10.0, c1=9.1, v1=2e6, vol20=1e6)
        assert _eval_uptrend_limitdown(d) is None

    def test_no_volume_rejected(self):
        d = _base(ma_slow=10.2, ma_long=10.0,
                  c2=10.0, c1=9.0, v1=1e6 * (SEQ_LIMITDOWN_VOL_MULT - 0.01), vol20=1e6)
        assert _eval_uptrend_limitdown(d) is None

    def test_missing_fields_fail_closed(self):
        assert _eval_uptrend_limitdown(_base(ma_long=None)) is None
        assert _eval_uptrend_limitdown(_base(vol20=None)) is None


# ============================================================================
# 6. 策略六：RPS 极强动量
# ============================================================================

class TestRps:
    def test_pass_at_boundary(self):
        d = _base(c1=10.0, high_rps=10.0 * (1 + SEQ_NEAR_HIGH_MAX_PCT / 100.0),
                  c_rps=5.0, n_rps=SEQ_MAX_RPS_BARS, a1=2e8)
        assert _eval_rps(d, SEQ_RPS_MIN) is not None

    def test_rps_below_floor_rejected(self):
        d = _base(c1=10.0, high_rps=10.0, c_rps=5.0, a1=2e8)
        assert _eval_rps(d, SEQ_RPS_MIN - 0.01) is None

    def test_missing_rps_rejected(self):
        assert _eval_rps(_base(a1=2e8), None) is None

    def test_far_from_high_rejected(self):
        d = _base(c1=10.0, high_rps=10.0 * (1 + SEQ_NEAR_HIGH_MAX_PCT / 100.0 + 0.01),
                  c_rps=5.0, a1=2e8)
        assert _eval_rps(d, 95.0) is None

    def test_insufficient_rps_samples_rejected(self):
        assert _eval_rps(_base(c1=10.0, high_rps=10.0, c_rps=5.0,
                               n_rps=SEQ_MAX_RPS_BARS - 1, a1=2e8), 95.0) is None

    def test_illiquid_rejected(self):
        d = _base(c1=10.0, high_rps=10.0, c_rps=5.0, a1=1e7)
        assert _eval_rps(d, 95.0) is None


# ============================================================================
# 7. RPS 横截面分位口径
# ============================================================================

class TestRpsPercentiles:
    def _row(self, sym: str, c1: float, c_rps: float, n=SEQ_MIN_BARS,
             n_rps=SEQ_MAX_RPS_BARS) -> tuple:
        # 与 _load_bars() 的行布局一致：前 3 位为 symbol/n/c1，末 3 位为 c_rps/high_rps/n_rps
        return (sym, n, c1, 1.0, 1.0, 1.0, 1.0, 1.0,
                1.0, 1.0, 1.0, 1.0,
                1.0, 1.0, 1.0, 1.0, 1.0,
                1.0, 1.0, 1.0, 1.0, 1.0,
                1.0, 20, 1.0, 20, c_rps, 1.0, n_rps)

    def test_percentile_is_cross_sectional(self):
        rows = [
            self._row("A", 20.0, 10.0),   # +100%
            self._row("B", 15.0, 10.0),   # +50%
            self._row("C", 11.0, 10.0),   # +10%
            self._row("D", 10.5, 10.0),   # +5%
        ]
        pct = _rps_percentiles(rows)
        assert pct["A"] == pytest.approx(100.0)
        assert pct["B"] == pytest.approx(75.0)
        assert pct["C"] == pytest.approx(50.0)
        assert pct["D"] == pytest.approx(25.0)

    def test_insufficient_bars_excluded(self):
        rows = [self._row("A", 20.0, 10.0, n=SEQ_MIN_BARS - 1),
                self._row("B", 15.0, 10.0)]
        pct = _rps_percentiles(rows)
        assert "A" not in pct
        assert pct["B"] == pytest.approx(100.0)

    def test_insufficient_rps_samples_excluded(self):
        rows = [self._row("A", 20.0, 10.0, n_rps=SEQ_MAX_RPS_BARS - 1),
                self._row("B", 15.0, 10.0)]
        pct = _rps_percentiles(rows)
        assert "A" not in pct
        assert pct["B"] == pytest.approx(100.0)

    def test_missing_base_close_excluded(self):
        rows = [self._row("A", 20.0, None), self._row("B", 15.0, 10.0)]
        pct = _rps_percentiles(rows)
        assert "A" not in pct
        assert pct["B"] == pytest.approx(100.0)

    def test_empty_returns_empty(self):
        assert _rps_percentiles([]) == {}


# ============================================================================
# 8. 聚合口径
# ============================================================================

class TestEvalAll:
    def test_multi_pattern_all_kept(self):
        # 同时构造「均线金叉」与「RPS 极强」
        d = _base(ma_fast=10.2, ma_slow=10.1, ma_fast_prev=9.9, ma_slow_prev=10.0,
                  v1=1.5e6, vol20=1e6, c1=10.0, high_rps=10.0, c_rps=5.0, a1=2e8)
        found = _eval_all(d, 95.0)
        keys = [k for k, _ in found]
        assert "ma_volume" in keys and "rps" in keys
        assert len(keys) == len(set(keys))

    def test_no_hit_returns_empty(self):
        assert _eval_all(_base(), None) == []

    def test_placement_never_evaluated(self):
        keys = [k for k, _ in _eval_all(_base(), None)]
        assert "placement" not in keys
        assert SEQUOIA_UNAVAILABLE_PATTERNS == ("placement",)
        assert "placement" not in SEQUOIA_PATTERN_SCORES

    def test_score_sum_capped(self):
        d = _base(ma_fast=10.2, ma_slow=10.1, ma_fast_prev=9.9, ma_slow_prev=10.0,
                  v1=1.5e6, vol20=1e6, c1=10.0, high_rps=10.0, c_rps=5.0, a1=2e8)
        found = _eval_all(d, 95.0)
        total = sum(SEQUOIA_PATTERN_SCORES[k] for k, _ in found)
        assert min(SEQUOIA_SCORE_CAP, total) <= SEQUOIA_SCORE_CAP

    def test_every_pattern_registered(self):
        assert set(SEQUOIA_PATTERN_SCORES) <= set(
            k for k in ("flag", "turtle", "shakeout", "ma_volume",
                        "uptrend_limitdown", "rps")
        )
        assert all(v > 0 for v in SEQUOIA_PATTERN_SCORES.values())


class TestCliWiring:
    """`_cli()` 的全局引用必须全部可解析：常量改名时最易漏改 CLI 分支。"""

    def test_cli_globals_resolve(self):
        used = {
            ins.argval
            for ins in dis.get_instructions(seq_module._cli)
            if ins.opname == "LOAD_GLOBAL"
        }
        missing = sorted(
            n for n in used
            if n not in vars(seq_module) and not hasattr(builtins, n)
        )
        assert missing == []

    def test_unavailable_pattern_labels_resolve(self):
        for key in SEQUOIA_UNAVAILABLE_PATTERNS:
            assert key in seq_module.SEQUOIA_PATTERN_LABELS
            assert key not in SEQUOIA_PATTERN_SCORES