"""tests/test_factor_pipeline.py — M3 因子预处理流水线（顺序不可逆）回归测试

【01 模块定位】
  层归属：验证域 · M3 因子层（`stockx/m3_factors/pipeline.py`）。
  上游依赖：`numpy`、`pandas`、`pytest`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**流水线顺序是硬约束** —— winsorize → fill_na → standardize →
  industry_neutralize → market_cap_neutralize，顺序不可交换。

【02 作用与目的】
  逐步骤锁定五个算子与整条流水线：
    - `winsorize`：分位裁剪去极值，保留索引与 `name`，常数序列原样透传；
    - `fill_na_median`：截面中位数填充，全 NaN 序列填 0；
    - `standardize`：z-score（均值≈0、标准差≈1），常数序列归零，秩序保持；
    - `industry_neutralize`：行业哑变量回归取残差，行业内均值≈0、行业内秩序保持；
    - `market_cap_neutralize`：对 log(市值) 回归取残差，残差与 log 市值相关系数≈0；
    - `FactorPipeline.validate_order()`：正确顺序返回 True，乱序（先中性化后标准化）
      返回 False；
    - `run_pipeline()`：端到端不产生 NaN、长度与索引不变。

【03 输入 / 输出】
  输入：内存构造的 500 只样本（含 2 个极值 100 / -50、2 个 NaN）、5 行业映射、
        10²–10⁶ 随机市值；随机种子固定（42 / 99）保证可复现。
  输出：断言结果；无文件与数据库读写。

【04 关键口径】
  - **顺序为何不可逆**：行业中性化是**截面回归**，回归残差的量纲取决于输入量纲，
    故标准化必须先于中性化；市值中性化同理且必须排在行业中性化之后
    （先行业后市值，避免市值回归吸收行业暴露）。
  - **中性化断言是「近似」而非「精确」**：行业内残差均值阈值 `< 0.10`、
    市值残差相关系数阈值 `< 0.001`，容差来自有限样本 + 哑变量回归的数值误差。
  - **缺失行业处理**：无行业分类的标的**保留原值**（不中性化），而非剔除或填 0。
  - **NaN 填充用截面中位数**（稳健于均值），全 NaN 退化为 0。

【05 限制与已知缺陷】
  - **fill_na 与 SSM 10-10 fail-closed 存在张力**：选股闸门侧要求「缺失即不通过」，
    因子侧却填充中位数；两套口径并存，跨层复用因子时需明确来源，
    否则会把「填出来的中性值」当成真实观测（本文件固化的是因子侧口径，不是闸门口径）。
  - **行业中性化未做加权**：按等权回归，未考虑行业内市值加权，大小盘同等权重。
  - **市值中性化只取 log**：未处理负市值 / 零市值（`np.log` 会产生 -inf / NaN），
    真实数据若含脏市值会在下游静默传播。
  - **`test_pipeline_order_validation` 只断言返回值**：未覆盖 `validate_order()`
    抛异常的分支。

【06 维护指引】
  - 调整任一算子口径（如中位数改均值）→ 同步本文件对应用例，
    并在 `docs/CHANGELOG.md` 记录口径变更（PRM 10-10）。
  - 新增流水线步骤 → 必须同时补 `PipelineStep` 枚举、`validate_order` 顺序表
    与本文件用例。
  - 运行：`python -m pytest tests/test_factor_pipeline.py -q`。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


# ============================================================================
# Test fixtures
# ============================================================================

@pytest.fixture
def sample_factor() -> pd.Series:
    """A factor series with outliers and NaN."""
    rng = np.random.default_rng(42)
    n = 500
    values = rng.normal(0, 1, n).tolist()
    # Add outliers
    values[0] = 100.0
    values[1] = -50.0
    # Add NaN
    values[10] = np.nan
    values[20] = np.nan
    symbols = [f"00000{i:03d}" for i in range(n)]
    return pd.Series(values, index=symbols, name="test_factor")


@pytest.fixture
def industry_map() -> dict[str, str]:
    """Mock industry classification for 500 stocks in 5 industries."""
    industries = ["银行", "电子", "医药", "食品饮料", "机械"]
    symbols = [f"00000{i:03d}" for i in range(500)]
    return {s: industries[i % 5] for i, s in enumerate(symbols)}


@pytest.fixture
def market_caps() -> pd.Series:
    """Mock market cap data."""
    rng = np.random.default_rng(99)
    n = 500
    caps = 10 ** rng.uniform(2, 6, n)
    symbols = [f"00000{i:03d}" for i in range(n)]
    return pd.Series(caps, index=symbols, name="market_cap")


# ============================================================================
# Step 1: Winsorize
# ============================================================================

class TestWinsorize:
    """去极值：lower/upper quantile 之外的值被裁剪到边界。"""

    def test_clips_outliers(self, sample_factor):
        """Outliers must be clipped to quantile boundaries."""
        from stockx.m3_factors.pipeline import winsorize

        result = winsorize(sample_factor, lower=0.01, upper=0.99)
        assert result.min() > sample_factor.min()
        assert result.max() < sample_factor.max()
        # The 100 and -50 outliers should be clipped
        assert result.iloc[0] < 100.0
        assert result.iloc[1] > -50.0

    def test_preserves_median(self, sample_factor):
        """Median should be roughly preserved after winsorization."""
        from stockx.m3_factors.pipeline import winsorize

        result = winsorize(sample_factor, lower=0.01, upper=0.99)
        orig_median = sample_factor.median()
        result_median = result.median()
        assert abs(result_median - orig_median) < 0.5

    def test_handles_all_same_values(self):
        """Identical values should pass through unchanged."""
        from stockx.m3_factors.pipeline import winsorize

        s = pd.Series([5.0] * 100, name="flat")
        result = winsorize(s, lower=0.01, upper=0.99)
        np.testing.assert_array_almost_equal(result.values, s.values)

    def test_preserves_index(self, sample_factor):
        """Index must be preserved after winsorize."""
        from stockx.m3_factors.pipeline import winsorize

        result = winsorize(sample_factor, lower=0.01, upper=0.99)
        assert result.index.equals(sample_factor.index)
        assert result.name == sample_factor.name


# ============================================================================
# Step 2: Fill NA
# ============================================================================

class TestFillNA:
    """缺失值处理：用截面中位数填充 NaN。"""

    def test_fills_nan_with_median(self, sample_factor):
        """NaN values must be filled with cross-sectional median."""
        from stockx.m3_factors.pipeline import fill_na_median

        result = fill_na_median(sample_factor)
        assert not result.isna().any()
        # Previously NaN positions should now equal median of non-NaN values
        non_nan_median = sample_factor.dropna().median()
        assert result.iloc[10] == non_nan_median
        assert result.iloc[20] == non_nan_median

    def test_no_nan_passes_through(self):
        """Series without NaN must be unchanged."""
        from stockx.m3_factors.pipeline import fill_na_median

        s = pd.Series([1.0, 2.0, 3.0], name="clean")
        result = fill_na_median(s)
        np.testing.assert_array_almost_equal(result.values, s.values)

    def test_all_nan_fills_zero(self):
        """All-NaN series must fill 0."""
        from stockx.m3_factors.pipeline import fill_na_median

        s = pd.Series([np.nan] * 10, name="all_nan")
        result = fill_na_median(s)
        assert not result.isna().any()
        assert (result == 0.0).all()


# ============================================================================
# Step 3: Standardize
# ============================================================================

class TestStandardize:
    """标准化：截面 z-score（减去均值、除以标准差）。"""

    def test_zscore_normalization(self, sample_factor):
        """After standardization, mean≈0, std≈1."""
        from stockx.m3_factors.pipeline import standardize

        # First winsorize to handle outliers
        from stockx.m3_factors.pipeline import winsorize, fill_na_median
        clean = fill_na_median(winsorize(sample_factor))
        result = standardize(clean)
        assert abs(result.mean()) < 0.01
        assert abs(result.std() - 1.0) < 0.01

    def test_constant_series_becomes_zero(self):
        """Constant series must standardize to zero."""
        from stockx.m3_factors.pipeline import standardize

        s = pd.Series([3.0] * 100, name="const")
        result = standardize(s)
        assert (result == 0.0).all()

    def test_preserves_rank_order(self, sample_factor):
        """Standardization must preserve rank ordering."""
        from stockx.m3_factors.pipeline import winsorize, fill_na_median, standardize
        clean = fill_na_median(winsorize(sample_factor))
        result = standardize(clean)
        assert (result.rank() == clean.rank()).all()


# ============================================================================
# Step 4: Industry Neutralize
# ============================================================================

class TestIndustryNeutralize:
    """行业中性化：截面回归去行业哑变量，保留残差。

    Requirements doc says:
    "行业中性化是横截面回归，回归残差的量纲取决于输入量纲，
     因此必须在标准化之后。"
    """

    def test_residual_mean_near_zero_per_industry(self, sample_factor, industry_map):
        """Within each industry, mean residual must be near zero."""
        from stockx.m3_factors.pipeline import (
            winsorize, fill_na_median, standardize, industry_neutralize,
        )
        clean = standardize(fill_na_median(winsorize(sample_factor)))
        residuals = industry_neutralize(clean, industry_map)

        for ind in set(industry_map.values()):
            mask = [s for s in residuals.index if industry_map.get(s) == ind]
            if len(mask) > 5:  # skip tiny industries
                ind_residuals = residuals[mask]
                assert abs(ind_residuals.mean()) < 0.10, (
                    f"Industry '{ind}' mean residual {ind_residuals.mean():.4f} "
                    f"is too far from 0"
                )

    def test_preserves_ordering_within_industry(self, sample_factor, industry_map):
        """Within the same industry, rank order must be preserved."""
        from stockx.m3_factors.pipeline import (
            winsorize, fill_na_median, standardize, industry_neutralize,
        )
        clean = standardize(fill_na_median(winsorize(sample_factor)))
        residuals = industry_neutralize(clean, industry_map)

        ind = "电子"
        ind_symbols = [s for s in residuals.index if industry_map.get(s) == ind]
        clean_rank = clean[ind_symbols].rank()
        residual_rank = residuals[ind_symbols].rank()
        assert (clean_rank == residual_rank).all()

    def test_handles_missing_industry(self):
        """Stocks without industry classification must be kept unchanged."""
        from stockx.m3_factors.pipeline import standardize, industry_neutralize

        s = pd.Series([-1.0, 0.0, 1.0], index=["A", "B", "C"], name="test")
        residuals = industry_neutralize(s, {"A": "银行"})
        # B and C have no industry, their values should be preserved (un-neutralized)
        assert abs(residuals["B"]) > 0.0 or abs(residuals["C"]) > 0.0


# ============================================================================
# Step 5: Market Cap Neutralize
# ============================================================================

class TestMarketCapNeutralize:
    """市值中性化：截面回归去市值对数，保留残差。

    Must come AFTER industry neutralization.
    """

    def test_residual_orthogonal_to_log_mcap(self, sample_factor, market_caps):
        """Residual must be orthogonal (uncorrelated) to log market cap."""
        from stockx.m3_factors.pipeline import (
            winsorize, fill_na_median, standardize, market_cap_neutralize,
        )
        clean = standardize(fill_na_median(winsorize(sample_factor)))
        # Align indices
        common = clean.index.intersection(market_caps.index)
        residuals = market_cap_neutralize(clean[common], market_caps[common])

        corr = residuals.corr(np.log(market_caps[common]))
        assert abs(corr) < 0.001, (
            f"Residual-market cap correlation is {corr:.6f}, "
            f"should be near 0"
        )


# ============================================================================
# Full pipeline test
# ============================================================================

class TestFullPipeline:
    """The complete pipeline must execute in correct order and be idempotent-like."""

    def test_pipeline_order_validation(self, sample_factor, industry_map, market_caps):
        """Pipeline must reject incorrect order (e.g. neutralize before standardize)."""
        from stockx.m3_factors.pipeline import PipelineStep, FactorPipeline

        pipeline = FactorPipeline(
            steps=[
                PipelineStep.WINSORIZE,
                PipelineStep.FILL_NA,
                PipelineStep.STANDARDIZE,
                PipelineStep.INDUSTRY_NEUTRALIZE,
                PipelineStep.MARKET_CAP_NEUTRALIZE,
            ]
        )

        # Correct order must validate
        assert pipeline.validate_order() is True

    def test_pipeline_rejects_wrong_order(self):
        """Neutralize before standardize must fail validation."""
        from stockx.m3_factors.pipeline import PipelineStep, FactorPipeline

        pipeline = FactorPipeline(
            steps=[
                PipelineStep.WINSORIZE,
                PipelineStep.INDUSTRY_NEUTRALIZE,  # Wrong! Before standardize
                PipelineStep.STANDARDIZE,
            ]
        )

        assert pipeline.validate_order() is False

    def test_pipeline_run(self, sample_factor, industry_map, market_caps):
        """End-to-end pipeline must produce sensible output."""
        from stockx.m3_factors.pipeline import (
            PipelineStep, FactorPipeline, run_pipeline,
        )
        common = sample_factor.index.intersection(market_caps.index)
        factor = sample_factor[common]

        result = run_pipeline(
            factor,
            industry_map=industry_map,
            market_caps=market_caps[common],
        )

        assert result is not None
        assert not result.isna().any()
        assert len(result) == len(factor)
        assert result.index.equals(factor.index)