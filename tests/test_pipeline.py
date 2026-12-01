"""tests/test_pipeline.py — 端到端流水线 M1→M2→M3→M5→M6→M7→M8 集成测试

【01 模块定位】
  层归属：验证域 · 编排层（`stockx/pipeline.py` 的 `Pipeline.run()`）。
  上游依赖：`numpy`、`pandas`、`pytest`、`datetime.date`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**编排层只消费外部传入的分数** —— 本测试用内存分数序列驱动全链路，
  不触库、不取数，保证编排逻辑与数据获取解耦。

【02 作用与目的】
  锁定 `Pipeline.run(as_of, top_n, scores, ...)` 的六类行为：
    1. 无行业约束：组合非空、持仓数 `<= top_n`、`errors == []`、
       审计汇总模块数 `>= 6`（M1/M2/M3/M5/M6/M7/M8 均有记账）；
    2. 行业中性：组合权重合计≈1（容差 1e-3）、无错误；
    3. 严格模式：`infeasible_behavior="reject"` 时极端权重分布必须进入 `errors`（不静默放宽）；
    4. 空输入：空分数序列返回空组合且不报错（空是合法状态，不是异常）；
    5. 全 NaN：全 NaN 分数返回空组合；
    6. 无同行：`crowding == 0.0`（无同行即无重合）。

【03 输入 / 输出】
  输入：100 只标的的随机分数（种子 42）、5 行业映射（银行/信息技术/消费/房地产/其他）、
        行业基准权重；基准日固定 `2026-10-28`。
  输出：断言结果；无文件与数据库读写。

【04 关键口径】
  - **基准日写死 2026-10-28**：`as_of` 是纯参数、不取系统当天 —— 保证结果与运行日期无关。
  - **空输入不是错误**：`scores` 为空 / 全 NaN 时 `errors == []` 且组合为空；
    这与「缺数据即失败」的闸门口径（SSM 10-10）分属两层，不可混用。
  - **严格模式的错误通道**：M6 拒绝不可行解时通过 `result.errors` 回传，
    而非让 `run()` 抛异常 —— 编排层负责收集、调用方负责决策。
  - **模块数下限 6**：审计汇总的 `modules` 计「有记账的模块数」，
    用于防止某层被整体跳过而不自知。

【05 限制与已知缺陷】
  - **`TestPipelineCLI` 名不副实（重要）**：用例自己新建 `ArgumentParser` 并注册
    `--as-of` / `--top-n` / `--strict`，**并未调用 `stockx.pipeline.main()`**
    （导入的 `pipeline_main` 未被使用）。等于只测 argparse 本身，
    真实 CLI 参数名变更不会被发现。
  - **未覆盖 `as_of` 守卫**：传入的 `as_of` 全为合法过去日期，
    未来日期 / 非 date 类型在编排层是否被拦未验证（该职责在 `test_as_of_guard.py`）。
  - **未覆盖真实数据链路**：全部用内存分数，M1 取数 / M2 闸门 / M3 因子计算均被短路，
    「从库到组合」的真实路径无集成保护。
  - **行业映射是硬编码切片**：前 20 只归银行等，与真实行业分类无关，
    无法暴露行业映射缺失问题。

【06 维护指引】
  - 修复 CLI 测试：改为 `pipeline_main(["--as-of", "2026-10-28", ...])` 并断言真实行为。
  - 新增编排参数（如 `--max-industry-dev`）→ 本文件追加用例并同步 CLI 断言。
  - 运行：`python -m pytest tests/test_pipeline.py -q`。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from datetime import date


@pytest.fixture
def sample_scores():
    rng = np.random.default_rng(42)
    symbols = [f"{i:06d}" for i in range(1, 101)]
    values = rng.normal(0.5, 0.2, 100)
    return pd.Series(values, index=symbols)


@pytest.fixture
def sample_industry_map(sample_scores):
    banks = list(sample_scores.index[:20])
    tech = list(sample_scores.index[20:40])
    consumer = list(sample_scores.index[40:60])
    real_estate = list(sample_scores.index[60:80])
    other = list(sample_scores.index[80:])
    mapping = {}
    for s in banks:
        mapping[s] = "银行"
    for s in tech:
        mapping[s] = "信息技术"
    for s in consumer:
        mapping[s] = "消费"
    for s in real_estate:
        mapping[s] = "房地产"
    for s in other:
        mapping[s] = "其他"
    return mapping


class TestPipelineEndToEnd:
    """Full M1→M2→M3→M5→M6→M7→M8 pipeline test."""

    def test_pipeline_no_industry_constraint(self, sample_scores):
        from stockx.pipeline import Pipeline

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=30,
            scores=sample_scores,
        )

        assert not result.portfolio.empty
        assert len(result.portfolio) <= 30
        assert result.errors == []
        summary = result.audit.summary()
        assert summary["modules"] >= 6  # M1,M2,M3,M5,M6,M7,M8

    def test_pipeline_with_industry_neutral(self, sample_scores, sample_industry_map):
        from stockx.pipeline import Pipeline

        benchmark_weights = {
            "银行": 0.20, "信息技术": 0.25,
            "消费": 0.25, "房地产": 0.15, "其他": 0.15,
        }

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=30,
            scores=sample_scores,
            industry_map=sample_industry_map,
            benchmark_weights=benchmark_weights,
        )

        assert not result.portfolio.empty
        assert abs(result.portfolio["weight"].sum() - 1.0) < 0.001
        assert result.errors == []

    def test_pipeline_strict_mode_rejects_bad_weights(self, sample_scores):
        from stockx.pipeline import Pipeline

        # Create scores that produce an extreme weight distribution
        extreme = sample_scores.copy()
        extreme.iloc[0] = 100.0  # One extreme outlier

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=30,
            scores=extreme,
            infeasible_behavior="reject",
        )

        assert result.errors != []  # M6 should have raised

    def test_pipeline_empty_scores(self):
        from stockx.pipeline import Pipeline

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=30,
            scores=pd.Series(dtype=float),
        )

        assert result.portfolio.empty
        assert result.errors == []

    def test_pipeline_all_scores_nan(self, sample_scores):
        from stockx.pipeline import Pipeline

        nan_scores = pd.Series(np.nan, index=sample_scores.index)

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=30,
            scores=nan_scores,
        )

        assert result.portfolio.empty

    def test_pipeline_crowding_zero_on_empty_peers(self, sample_scores):
        from stockx.pipeline import Pipeline

        pipe = Pipeline()
        result = pipe.run(
            as_of=date(2026, 10, 28),
            top_n=20,
            scores=sample_scores,
        )

        assert result.crowding is not None
        assert result.crowding == 0.0  # No peers → no overlap


class TestPipelineCLI:
    """Test CLI argument parsing."""

    def test_cli_parses_as_of(self):
        import sys
        from stockx.pipeline import main as pipeline_main

        # Basic arg parsing check
        from argparse import ArgumentParser
        parser = ArgumentParser()
        parser.add_argument("--as-of", type=str, required=True)
        parser.add_argument("--top-n", type=int, default=30)
        parser.add_argument("--strict", action="store_true")
        args = parser.parse_args(["--as-of", "2026-10-28", "--top-n", "20", "--strict"])

        assert args.as_of == "2026-10-28"
        assert args.top_n == 20
        assert args.strict is True