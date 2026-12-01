"""tests/test_observability.py — M8 可观测性层（拥挤度 / 行数守恒 / 权重偏差）回归测试

【01 模块定位】
  层归属：验证域 · M8 可观测性层（`stockx/m8_observability/{crowding,audit,drift}.py`）。
  上游依赖：`numpy`、`pandas`、`pytest`、`datetime`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**每个模块必须原样透传它收到的行数** —— 静默丢行不是优化，
  而是可观测性缺口；本文件把「丢行必须被记录」固化为断言。

【02 作用与目的】
  锁定 M8 的三组能力：
    1. **拥挤度**：`compute_overlap_ratio(我的持仓, 同行持仓字典)` 落在 [0,1]；
       空输入返回 0；`is_crowded(ratio, threshold)` 在超阈值时告警；
    2. **行数守恒**：`AuditTrail.record(module, rows_in, rows_out)` 逐模块记账，
       `row_conservation_violations()` 只返回 `delta != 0` 的模块并给出 `delta`；
       每条记录必须带 `datetime` 类型时间戳；`summary()` 汇总
       `total_rows_in` / `total_rows_out` / `modules`；
    3. **权重偏差**：`compute_weight_drift(目标权重, 实际权重)` 落在 [0,1]，
       权重相同返回 0；`is_drift_alert(drift, threshold)` 按 20bp（0.002）阈值告警。

【03 输入 / 输出】
  输入：内存构造的持仓列表 / 同行持仓字典 / 目标与实际权重字典；无外部数据。
  输出：断言结果；无文件与数据库读写。

【04 关键口径】
  - **行数守恒判定**：`rows_out != rows_in` 即违规（含正向增加），
    违规记录必须带 `delta = rows_out - rows_in`，负数代表丢行。
  - **时间戳类型**：必须是 `datetime` 实例而非字符串，保证排序与差值可直接计算。
  - **权重偏差阈值 20bp**：需求文档口径；用例显式传 `0.002`，
    不依赖实现默认值（避免默认值变更后测试静默通过）。
  - **空输入语义**：无持仓 / 无同行 → 拥挤度 0（不是缺失，也不抛异常）。

【05 限制与已知缺陷】
  - **拥挤度是「持仓重合」近似**：只用代码集合交集，未计入权重差异与同行 AUM，
    无法区分「同持 1 只大市值」与「同持 5 只小市值」。
  - **`is_crowded` 用例传的是模拟常量**：`ratio=0.75` 直接写死，
    未与 `compute_overlap_ratio` 的真实输出串联，两函数间口径一致性未被验证。
  - **未覆盖 `factor_health` / `alerts` / `freshness`**：只测 crowding / audit / drift，
    M8 其余能力（因子健康度、告警、数据新鲜度）无回归保护。
  - **权重偏差只测标量**：未覆盖逐标的偏差明细与时间序列漂移。

【06 维护指引】
  - 新增 M8 子模块 → 在本文件追加对应测试类（一模块一类），保持「边界 + 缺失 + 空输入」三态。
  - 修改审计记录字段 → 同步 `test_audit_trail_must_have_timestamp` 与 `summary()` 断言。
  - 运行：`python -m pytest tests/test_observability.py -q`。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from datetime import datetime


# ============================================================================
# Crowding / Congestion
# ============================================================================

class TestCrowdingDetector:
    """Detect strategy crowding from position overlap."""

    @pytest.fixture
    def my_holdings(self) -> list[str]:
        return ["000001", "000002", "000858", "600036", "601398"]

    @pytest.fixture
    def peer_holdings(self) -> dict[str, list[str]]:
        return {
            "peer_a": ["000001", "000002", "000858", "000333", "002415"],
            "peer_b": ["000001", "000002", "600036", "601398", "600519"],
            "peer_c": ["000858", "600036", "600519", "601318", "601398"],
        }

    def test_overlap_ratio_between_0_and_1(self, my_holdings, peer_holdings):
        """Overlap ratio must be in [0, 1]."""
        from stockx.m8_observability.crowding import compute_overlap_ratio

        ratio = compute_overlap_ratio(my_holdings, peer_holdings)
        assert 0.0 <= ratio <= 1.0

    def test_empty_inputs(self):
        """Empty holdings should produce ratio=0."""
        from stockx.m8_observability.crowding import compute_overlap_ratio

        assert compute_overlap_ratio([], {}) == 0.0
        assert compute_overlap_ratio(["A"], {}) == 0.0

    def test_crowding_alert_on_high_overlap(self, my_holdings, peer_holdings):
        """Crowding alert must fire when overlap > threshold."""
        from stockx.m8_observability.crowding import is_crowded

        ratio = 0.75  # Simulated high overlap
        assert is_crowded(ratio, threshold=0.50) is True

    def test_crowding_no_alert_on_low_overlap(self):
        """No alert when overlap is low."""
        from stockx.m8_observability.crowding import is_crowded

        ratio = 0.25
        assert is_crowded(ratio, threshold=0.50) is False


# ============================================================================
# Row Conservation (行数守恒)
# ============================================================================

class TestRowConservation:
    """Every module must pass through exactly the rows it received."""

    def test_rows_in_equals_rows_out(self):
        """After processing, row count must not silently change."""
        from stockx.m8_observability.audit import AuditTrail

        trail = AuditTrail()
        trail.record("m2_universe", rows_in=5000, rows_out=5000)
        trail.record("m3_factors", rows_in=5000, rows_out=4999)  # 1 stock dropped by NaN

        violations = trail.row_conservation_violations()
        assert len(violations) == 1
        assert violations[0]["module"] == "m3_factors"
        assert violations[0]["delta"] == -1

    def test_audit_trail_must_have_timestamp(self):
        """Every audit record must include a timestamp."""
        from stockx.m8_observability.audit import AuditTrail

        trail = AuditTrail()
        trail.record("m1_data", rows_in=6000, rows_out=6000)

        assert len(trail.records) == 1
        assert "timestamp" in trail.records[0]
        assert isinstance(trail.records[0]["timestamp"], datetime)

    def test_row_count_invariant(self):
        """No module should silently drop rows without explanation."""
        from stockx.m8_observability.audit import AuditTrail

        trail = AuditTrail()
        trail.record("m1_data", rows_in=100, rows_out=100)
        trail.record("m2_universe", rows_in=100, rows_out=85)

        report = trail.summary()
        assert report["total_rows_in"] >= report["total_rows_out"]
        assert report["modules"] == 2


# ============================================================================
# Weight Drift (权重偏差)
# ============================================================================

class TestWeightDrift:
    """Track actual vs. target portfolio weight deviation over time."""

    @pytest.fixture
    def target_weights(self) -> dict[str, float]:
        return {"A": 0.30, "B": 0.40, "C": 0.30}

    @pytest.fixture
    def actual_weights(self) -> dict[str, float]:
        return {"A": 0.31, "B": 0.41, "C": 0.28}

    def test_drift_between_0_and_1(self, target_weights, actual_weights):
        """Drift must be between 0 and 1."""
        from stockx.m8_observability.drift import compute_weight_drift

        drift = compute_weight_drift(target_weights, actual_weights)
        assert 0.0 <= drift <= 1.0

    def test_zero_drift_when_equal(self):
        """Equal weights produce zero drift."""
        from stockx.m8_observability.drift import compute_weight_drift

        w = {"A": 0.3, "B": 0.7}
        assert compute_weight_drift(w, w) == 0.0

    def test_drift_alert(self, target_weights, actual_weights):
        """Drift alert when > 20bp (0.002) per requirements doc."""
        from stockx.m8_observability.drift import is_drift_alert

        drift = 0.015  # 150bp
        assert is_drift_alert(drift, threshold=0.002) is True

    def test_no_alert_below_threshold(self):
        """No alert when drift is under threshold."""
        from stockx.m8_observability.drift import is_drift_alert

        assert is_drift_alert(0.001, threshold=0.002) is False