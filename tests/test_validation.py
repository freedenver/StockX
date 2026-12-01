"""tests/test_validation.py — M7 验证层（过拟合检测 / 留出锁定 / 筛选器归因）回归测试

【01 模块定位】
  层归属：验证域 · M7 验证层（`stockx/m7_validation/` 下 overfit / holdout /
            filter_attribution / crossval / metrics 五个子模块）。
  上游依赖：`numpy`、`pandas`、`pytest`、`datetime.date`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**回测好看不算数，扣掉多重检验与留出样本后仍然好看才算数** ——
  本文件把 PBO / DSR / ICIR gap / 留出锁定四条防线固化为可执行断言。

【02 作用与目的】
  逐子模块锁定契约：
    1. **PBO**（回测过拟合概率）：`compute_pbo(trials, test_ratio)` 落在 [0,1]；
       纯随机收益不得给出 PBO=0（否则说明度量失效）；
    2. **DSR**（通缩夏普）：`deflated_sharpe_ratio(..., n_trials, skewness, kurtosis)`
       必须 <= 普通夏普（多重检验只做扣减不做加成）；试验次数越多扣减越重；
    3. **ICIR gap**：`icir_gap(in, out) = |ICIR_in − ICIR_out| / max(|ICIR_in|, 0.01)`，
       阈值 0.3 以上判过拟合（`is_overfit`）；
    4. **留出锁定**：`HoldoutManager(holdout_start)` 按日期切分；`lock()` 之后
       再改起始日必须抛 `ValueError("locked")`；未设置起始日直接 `split()` 必须抛；
    5. **筛选器归因**：`FilterAttribution.analyze(filter_results, benchmark_returns)`
       逐筛选器输出指标，并给出 `survives` 布尔（样本外衰减即淘汰）；
    6. **参数平台**：`plateau_score(curve)` 对平坦曲线打分 > 0.5、对尖峰曲线 < 0.5。

【03 输入 / 输出】
  输入：内存构造的 252 个交易日收益序列（种子 42 / 99）、10 条试验序列（种子 0–9）、
        参数性能曲线；无外部数据。
  输出：断言结果；无文件与数据库读写。

【04 关键口径】
  - **252 交易日**：按年化交易日数构造，夏普年化用 `sqrt(252)`；
  - **`n_trials` 是「实际试过的参数组数」**：DSR 扣减依赖它，少报即高估；
    用例用 10 vs 1000 对比证明单调性；
  - **gap 分母下限 0.01**：避免 `ICIR_in≈0` 时分母趋零放大比值；
  - **留出日必须先 lock 再评估**：未 lock 即可改，等于允许「看过样本外再调参」，
    用例 `test_holdout_cannot_be_changed_after_locked` 专门封堵；
  - **survives 判据**：样本外夏普为负 / 显著衰减即 False（`dead_filter` 用例以
    均值 -0.002 的负收益序列构造）。

【05 限制与已知缺陷】
  - **未覆盖 CPCV**：模块头部声明清单含「组合净化交叉验证」，但本文件无任何 CPCV 用例，
    `crossval.py` 无回归保护。
  - **未覆盖 `metrics.py`**：`stockx/m7_validation/metrics.py` 的指标口径（年化、最大回撤、
    卡玛等）完全未测。
  - **随机序列断言偏弱**：`test_pbo_random_returns_high` 只断言 `pbo > 0.0`，
    等于「不等于 0」，无法区分 PBO=0.05 与 PBO=0.9 的度量质量。
  - **DSR 用例容差带 `+0.01`**：允许 DSR 略高于夏普，属实现数值误差的宽松处理，
    但也可能掩盖扣减方向写反的小幅偏差。
  - **归因测试依赖内存构造的「好/坏」收益**：与真实筛选器（格雷厄姆 / 巴菲特等）的
    实际持仓收益无关，无法暴露筛选器实现与归因口径不匹配的问题。
  - **`plateau_score` 只有单曲线点**：未覆盖参数网格二维情形与边界（曲线长度为 1 / 全相同）。

【06 维护指引】
  - 补 CPCV 与 metrics 用例：在 `stockx/m7_validation/crossval.py` 落地净化切分后，
    追加 `TestCPCV` / `TestMetrics` 类，保持「边界 + 缺失 + 单调性」三态。
  - 改 DSR / PBO 公式 → 必须同步本文件阈值断言与 `docs/CHANGELOG.md`（PRM 10-10）。
  - 运行：`python -m pytest tests/test_validation.py -q`。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from datetime import date


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def sample_returns() -> pd.Series:
    """Simulated daily strategy returns (252 days)."""
    rng = np.random.default_rng(42)
    returns = rng.normal(0.001, 0.015, 252)
    dates = pd.date_range("2023-01-01", periods=252, freq="B")
    return pd.Series(returns, index=dates, name="strategy")


@pytest.fixture
def benchmark_returns() -> pd.Series:
    """Simulated benchmark returns."""
    rng = np.random.default_rng(99)
    returns = rng.normal(0.0005, 0.012, 252)
    dates = pd.date_range("2023-01-01", periods=252, freq="B")
    return pd.Series(returns, index=dates, name="benchmark")


@pytest.fixture
def multi_trial_returns() -> list[pd.Series]:
    """Multiple trial returns for PBO computation."""
    trials = []
    for seed in range(10):
        rng = np.random.default_rng(seed)
        rets = rng.normal(0.001, 0.015, 252)
        dates = pd.date_range("2023-01-01", periods=252, freq="B")
        trials.append(pd.Series(rets, index=dates))
    return trials


# ============================================================================
# PBO (Probability of Backtest Overfitting)
# ============================================================================

class TestPBO:
    """PBO estimates probability that the best in-sample model is overfit."""

    def test_pbo_between_0_and_1(self, multi_trial_returns):
        """PBO must be between 0 and 1."""
        from stockx.m7_validation.overfit import compute_pbo

        pbo = compute_pbo(multi_trial_returns, test_ratio=0.3)
        assert 0.0 <= pbo <= 1.0, f"PBO={pbo:.4f} out of [0,1]"

    def test_pbo_random_returns_high(self, multi_trial_returns):
        """Fully random returns (no signal) should produce high PBO."""
        from stockx.m7_validation.overfit import compute_pbo

        pbo = compute_pbo(multi_trial_returns, test_ratio=0.3)
        # With random data, the best in-sample should NOT generalize
        assert pbo > 0.0, "Random returns should not have PBO=0"


# ============================================================================
# DSR (Deflated Sharpe Ratio)
# ============================================================================

class TestDSR:
    """DSR adjusts Sharpe Ratio for multiple testing (haircut)."""

    def test_dsr_lower_than_sharpe(self, sample_returns):
        """DSR must be <= plain Sharpe Ratio."""
        from stockx.m7_validation.overfit import deflated_sharpe_ratio

        sharpe = float(
            sample_returns.mean() / sample_returns.std() * np.sqrt(252)
        )
        dsr = deflated_sharpe_ratio(
            sample_returns,
            n_trials=100,
            skewness=float(sample_returns.skew()),
            kurtosis=float(sample_returns.kurtosis()),
        )
        assert dsr <= sharpe + 0.01, f"DSR={dsr:.4f} > Sharpe={sharpe:.4f}"

    def test_dsr_with_many_trials_lower(self, sample_returns):
        """More trials → more haircut → lower DSR."""
        from stockx.m7_validation.overfit import deflated_sharpe_ratio

        dsr_10 = deflated_sharpe_ratio(
            sample_returns, n_trials=10,
            skewness=0, kurtosis=3,
        )
        dsr_1000 = deflated_sharpe_ratio(
            sample_returns, n_trials=1000,
            skewness=0, kurtosis=3,
        )
        assert dsr_1000 <= dsr_10 + 0.001, (
            f"More trials should produce lower DSR: {dsr_10:.4f} vs {dsr_1000:.4f}"
        )


# ============================================================================
# ICIR Gap (In-sample vs Out-of-sample)
# ============================================================================

class TestICIRGap:
    """Sample-in vs sample-out ICIR gap detection."""

    def test_gap_computation(self):
        """ICIR gap = |ICIR_in - ICIR_out| / max(|ICIR_in|, 0.01)."""
        from stockx.m7_validation.overfit import icir_gap

        gap = icir_gap(icir_in_sample=0.5, icir_out_sample=0.2)
        assert gap == pytest.approx(0.6, abs=0.01)  # (0.5-0.2)/0.5 = 0.6

    def test_gap_zero_when_equal(self):
        """Equal ICIR must produce gap=0."""
        from stockx.m7_validation.overfit import icir_gap

        gap = icir_gap(icir_in_sample=0.3, icir_out_sample=0.3)
        assert gap == 0.0

    def test_gap_warning_threshold(self):
        """Gap > 0.3 must trigger overfit warning (per requirements)."""
        from stockx.m7_validation.overfit import icir_gap, is_overfit

        gap = icir_gap(icir_in_sample=0.8, icir_out_sample=0.3)
        assert is_overfit(gap, threshold=0.30) is True

    def test_gap_passes_below_threshold(self):
        """Gap < 0.3 must NOT trigger warning."""
        from stockx.m7_validation.overfit import icir_gap, is_overfit

        gap = icir_gap(icir_in_sample=0.8, icir_out_sample=0.65)
        assert is_overfit(gap, threshold=0.30) is False


# ============================================================================
# Holdout Locking
# ============================================================================

class TestHoldoutLocking:
    """Holdout date must be locked before any sample-out evaluation."""

    def test_holdout_split(self, sample_returns):
        """Holdout split must divide returns by date."""
        from stockx.m7_validation.holdout import HoldoutManager

        hm = HoldoutManager(holdout_start=date(2023, 7, 1))
        train, test = hm.split(sample_returns)

        assert len(train) > 0
        assert len(test) > 0
        assert train.index.max() < pd.Timestamp("2023-07-01")
        assert test.index.min() >= pd.Timestamp("2023-07-01")

    def test_holdout_cannot_be_changed_after_locked(self):
        """Once locked, holdout date must not change."""
        from stockx.m7_validation.holdout import HoldoutManager

        hm = HoldoutManager(holdout_start=date(2023, 7, 1))
        hm.lock()
        assert hm.is_locked

        with pytest.raises(ValueError, match="locked"):
            hm.set_holdout_start(date(2023, 8, 1))

    def test_holdout_must_be_set_before_use(self):
        """Holdout date must be explicitly set (no implicit default)."""
        from stockx.m7_validation.holdout import HoldoutManager

        hm = HoldoutManager()
        with pytest.raises(ValueError, match="holdout_start not set"):
            hm.split(sample_returns)


# ============================================================================
# Filter Survival Attribution
# ============================================================================

class TestFilterAttribution:
    """Per-filter survival: which philosopher filters hold up out-of-sample?"""

    def test_filter_attribution_report(self, sample_returns, benchmark_returns):
        """Filter attribution must return per-filter metrics."""
        from stockx.m7_validation.filter_attribution import FilterAttribution

        # Lower-mean returns for buffett (genuinely worse, not just scaled)
        rng = np.random.default_rng(7)
        worse_returns = sample_returns.copy()
        worse_returns.iloc[:] = rng.normal(0.0003, 0.015, len(worse_returns))

        attrib = FilterAttribution()
        report = attrib.analyze(
            filter_results={
                "graham": {"sharpe": 1.2, "returns": sample_returns},
                "buffett": {"sharpe": 0.8, "returns": worse_returns},
            },
            benchmark_returns=benchmark_returns,
        )

        assert "graham" in report
        assert "buffett" in report

    def test_filter_survival_status(self, sample_returns):
        """Filters with low out-of-sample performance should be flagged."""
        from stockx.m7_validation.filter_attribution import FilterAttribution

        rng = np.random.default_rng(3)
        dead = sample_returns.copy()
        dead.iloc[:] = rng.normal(-0.002, 0.02, len(dead))

        attrib = FilterAttribution()
        report = attrib.analyze(
            filter_results={
                "good_filter": {"sharpe": 1.5, "returns": sample_returns},
                "dead_filter": {"sharpe": -0.2, "returns": dead},
            },
        )

        assert report["good_filter"]["survives"] is True
        assert report["dead_filter"]["survives"] is False


# ============================================================================
# Parameter Plateau Analysis
# ============================================================================

class TestParameterPlateau:
    """Parameter plateau: sharp peaks indicate overfitting."""

    def test_plateau_detection(self):
        """Detect plateau vs peak in parameter performance curve."""
        from stockx.m7_validation.overfit import plateau_score

        # Plateau: flat-ish curve
        plateau_curve = [0.5, 0.52, 0.51, 0.50, 0.49, 0.51, 0.50]
        ps_plateau = plateau_score(plateau_curve)
        assert ps_plateau > 0.5, f"Plateau curve should score high: {ps_plateau:.3f}"

        # Peak: single sharp peak
        peak_curve = [0.1, 0.2, 0.3, 0.8, 0.3, 0.2, 0.1]
        ps_peak = plateau_score(peak_curve)
        assert ps_peak < 0.5, f"Peak curve should score low: {ps_peak:.3f}"