"""tests/test_portfolio.py — M5 组合层（行业中性约束 / Softmax 配权 / M5-M6 分权）回归测试

【01 模块定位】
  层归属：验证域 · M5 组合层（`stockx/m5_portfolio/{optimizer,allocators}.py`）
            与 M6 风控层（`stockx/m6_risk/constraints.py`）的职责边界。
  上游依赖：`numpy`、`pandas`、`pytest`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**M5 只产权重，M6 只做校验** —— 两权分立，M6 不得静默放宽约束。

【02 作用与目的】
  锁定三组契约：
    1. **行业中性约束**：`allocate_with_constraints(..., max_industry_deviation=0.03)`
       使各行业权重偏离基准不超过 3%（用例留 1% 数值松弛）；
       且行业内「分数高者权重高」的秩序必须保持；
    2. **TopN Softmax 配权**：权重合计≈1（容差 1e-3）；温度越高分布越平
       （高温前 3 名合计 <= 低温前 3 名合计）；持仓数 `<= top_n`；
    3. **M5/M6 分权**：M5 输出只含权重、不含 `constraint_violation` 列；
       M6 `infeasible_behavior="reject"` 遇单票超限必须抛 `ValueError("infeasible")`；
       `"warn"` 模式只记录不抛。

【03 输入 / 输出】
  输入：200 只标的随机分数（种子 42，裁剪到 [0,1]）、5 行业映射、
        5 行业基准权重（合计 1.0）；无外部数据。
  输出：断言结果；无文件与数据库读写。

【04 关键口径】
  - **行业偏离容差**：实现目标 3%，用例断言 `<= 0.03 + 0.01`，额外 1% 留给
    Softmax 配权与行业约束联立求解的数值松弛（约束是近似满足，不是精确规划解）。
  - **温度语义**：`temperature` 越大分布越平（熵越高）；用例以「前 3 名权重合计」
    作为集中度代理，断言 `cold_top3 >= hot_top3`。
  - **拒绝而非放宽**：`"reject"` 抛异常、`"warn"` 返回结果并记录，两条分支都显式覆盖 ——
    对应 SSM 00-20「禁止存疑放行」。
  - **单票上限用例**：构造 `A=0.60` 超 `max_single_position=0.10` 的组合，
    用最小可复现样本触发拒绝分支。

【05 限制与已知缺陷】
  - **行业约束是「事后检查」而非「求解时约束」**：若 `allocate_with_constraints` 先
    Softmax 配权再做行业调整，3% 边界只在样本上近似成立，真实极端分数分布可能越界。
  - **未覆盖约束冲突**：行业中性 + 单票上限 + `top_n` 同时不可行的组合未构造用例。
  - **`test_m5_output_has_weights_only` 断言偏弱**：只检查列名不含 `constraint_violation`，
    无法发现 M5 内部其实调用了 M6 校验函数（分权被破坏但输出干净）。
  - **未覆盖其他 M6 约束**：只测了单票上限一条，换手率上限 / 行业暴露上限等无保护。
  - **`test_weights_within_industry_bounds` 的列回退逻辑**：结果无 `weight` 列时取
    `result.columns[0]`，可能取到非权重列，导致断言失去意义。

【06 维护指引】
  - 改配权算法（如 Softmax 改 risk-parity）→ 同步本文件 `TestTopNSoftmax` 全部用例，
    温度语义断言需重写。
  - 新增 M6 约束 → 在 `TestM5M6Separation` 追加 reject / warn 双分支用例。
  - 运行：`python -m pytest tests/test_portfolio.py -q`。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def sample_scores() -> pd.Series:
    """Composite scores for 200 stocks in 5 industries."""
    rng = np.random.default_rng(42)
    n = 200
    symbols = [f"STK{i:04d}" for i in range(n)]
    industries = ["银行", "电子", "医药", "食品饮料", "机械"]
    scores = rng.normal(0.5, 0.3, n)
    scores = np.clip(scores, 0, 1)
    return pd.Series(scores, index=symbols, name="composite_score")


@pytest.fixture
def industry_map() -> dict[str, str]:
    """Map 200 stocks to 5 industries."""
    symbols = [f"STK{i:04d}" for i in range(200)]
    industries = ["银行", "电子", "医药", "食品饮料", "机械"]
    return {s: industries[i % 5] for i, s in enumerate(symbols)}


@pytest.fixture
def benchmark_weights() -> dict[str, float]:
    """Benchmark industry weights (e.g., CSI300 industry weights)."""
    return {
        "银行": 0.15,
        "电子": 0.25,
        "医药": 0.20,
        "食品饮料": 0.25,
        "机械": 0.15,
    }


# ============================================================================
# Industry Neutral Constraint
# ============================================================================

class TestIndustryNeutralConstraint:
    """M5 must accept industry neutralization constraint (±3% from benchmark)."""

    def test_weights_within_industry_bounds(self, sample_scores, industry_map, benchmark_weights):
        """Portfolio weights must respect industry neutral constraint."""
        from stockx.m5_portfolio.optimizer import allocate_with_constraints

        result = allocate_with_constraints(
            scores=sample_scores,
            top_n=30,
            industry_map=industry_map,
            benchmark_weights=benchmark_weights,
            max_industry_deviation=0.03,
        )

        assert result is not None
        assert "weight" in result.columns
        assert "symbol" in result.columns or result.index.name == "symbol"

        if "weight" in result.columns:
            weight_col = "weight"
        else:
            weight_col = result.columns[0]

        # Check industry weights are within bounds
        for ind in benchmark_weights:
            ind_stocks = [s for s in result.index if industry_map.get(s) == ind]
            if not ind_stocks:
                continue
            ind_weight = result.loc[ind_stocks, weight_col].sum()
            target = benchmark_weights[ind]
            assert abs(ind_weight - target) <= 0.03 + 0.01, (
                f"Industry '{ind}' weight {ind_weight:.4f} deviates from "
                f"target {target:.2f} by more than 3%"
            )

    def test_scores_preserved_order_within_industry(self, sample_scores, industry_map, benchmark_weights):
        """Within same industry, higher-score stocks should get higher weight."""
        from stockx.m5_portfolio.optimizer import allocate_with_constraints

        result = allocate_with_constraints(
            scores=sample_scores,
            top_n=30,
            industry_map=industry_map,
            benchmark_weights=benchmark_weights,
            max_industry_deviation=0.03,
        )

        ind = "电子"
        ind_stocks = [s for s in result.index if industry_map.get(s) == ind]
        if len(ind_stocks) >= 2:
            ind_weights = result.loc[ind_stocks, "weight"]
            ind_scores = sample_scores[ind_stocks]
            # Ranking should be the same: higher score → higher weight
            weight_rank = ind_weights.rank(ascending=False)
            score_rank = ind_scores.rank(ascending=False)
            assert (weight_rank == score_rank).all()


# ============================================================================
# TopN Softmax Allocation
# ============================================================================

class TestTopNSoftmax:
    """Softmax allocation must respect temperature parameter."""

    def test_weights_sum_to_one(self, sample_scores):
        """Total weights must sum to 1."""
        from stockx.m5_portfolio.allocators import TopNSoftmaxAllocator

        allocator = TopNSoftmaxAllocator(top_n=20, temperature=1.0)
        result = allocator.allocate(sample_scores)
        assert abs(result["weight"].sum() - 1.0) < 0.001

    def test_higher_temperature_means_flatter(self, sample_scores):
        """Higher temperature → more uniform weights (higher entropy)."""
        from stockx.m5_portfolio.allocators import TopNSoftmaxAllocator

        hot = TopNSoftmaxAllocator(top_n=20, temperature=10.0)
        cold = TopNSoftmaxAllocator(top_n=20, temperature=0.1)

        hot_result = hot.allocate(sample_scores)
        cold_result = cold.allocate(sample_scores)

        # Cold (low temp) should concentrate more weight on top stocks
        hot_top3 = hot_result["weight"].nlargest(3).sum()
        cold_top3 = cold_result["weight"].nlargest(3).sum()
        assert cold_top3 >= hot_top3, (
            f"Cold top3={cold_top3:.4f} should concentrate more than hot top3={hot_top3:.4f}"
        )

    def test_exactly_n_stocks(self, sample_scores):
        """Result must have exactly N stocks (or fewer if scores < N positive)."""
        from stockx.m5_portfolio.allocators import TopNSoftmaxAllocator

        allocator = TopNSoftmaxAllocator(top_n=15, temperature=1.0)
        result = allocator.allocate(sample_scores)
        assert len(result) <= 15


# ============================================================================
# M5/M6 Separation
# ============================================================================

class TestM5M6Separation:
    """M5 generates weights, M6 validates. No silent relaxation of constraints."""

    def test_m5_output_has_weights_only(self, sample_scores):
        """M5 allocate must not include M6 constraint checks in output."""
        from stockx.m5_portfolio.allocators import TopNSoftmaxAllocator

        allocator = TopNSoftmaxAllocator(top_n=20, temperature=1.0)
        result = allocator.allocate(sample_scores)

        # M5 output should be weights, not constraint reports
        assert "weight" in result.columns or "weight" in result
        assert "constraint_violation" not in result.columns

    def test_m6_rejects_infeasible_not_silently_relax(self):
        """M6 with strict infeasible_behavior='reject' must raise, not silently adjust."""
        from stockx.m6_risk.constraints import RiskConstraintEngine

        # Create a portfolio that violates single-position limit
        portfolio = pd.DataFrame({
            "symbol": ["A", "B", "C"],
            "weight": [0.60, 0.30, 0.10],
        }).set_index("symbol")

        engine = RiskConstraintEngine(
            max_single_position=0.10,
            infeasible_behavior="reject",
        )

        with pytest.raises(ValueError, match="infeasible"):
            engine.apply(portfolio)

    def test_m6_warn_mode_not_raise(self):
        """M6 with 'warn' mode must log violation but not raise."""
        from stockx.m6_risk.constraints import RiskConstraintEngine

        portfolio = pd.DataFrame({
            "symbol": ["A", "B", "C"],
            "weight": [0.60, 0.30, 0.10],
        }).set_index("symbol")

        engine = RiskConstraintEngine(
            max_single_position=0.10,
            infeasible_behavior="warn",
        )

        # Should not raise even with violation
        result = engine.apply(portfolio)
        assert result is not None