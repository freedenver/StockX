"""tests/test_config.py — 配置系统（YAML 加载 / 模块开关 / 点路径取值）回归测试

【01 模块定位】
  层归属：验证域 · 全局配置层（`stockx/config.py`）。
  上游依赖：`yaml`、`tempfile`、`pathlib`、`pytest`。
  下游引用：被 `pytest tests/` 收集。
  一句话原则：**配置是分层开关的唯一事实来源** —— 模块 / 筛选器是否启用必须由
  `config.yaml` 决定，禁止在代码里写死 `enabled=True`。

【02 作用与目的】
  锁定 `stockx/config.py` 的四组契约：
    1. `load_config(path)` 能解析合法 YAML；文件缺失抛 `FileNotFoundError`；
       项目根必须存在 `config.yaml`；
    2. `is_module_enabled(cfg, "m1_data")` 逐模块返回布尔；
       `is_filter_enabled(cfg, "graham")` 逐筛选器返回布尔；
    3. `get_config(cfg, "data.primary_source")` 支持点路径取值，缺失键返回 `default`；
    4. `data.fallback_sources` 必须可解析为列表（数据源降级链声明）。
  目的：保证「关掉一个模块 / 筛选器」是配置动作而不是改代码动作。

【03 输入 / 输出】
  输入：模块内 `VALID_CONFIG_YAML` 常量（含 `stockx.data` 与 `modules.m1`–`m8`、
        5 个哲学家筛选器），每次用例写入临时文件后加载。
  输出：断言结果；临时文件在 `finally` 中 `os.unlink` 删除。

【04 关键口径】
  - **点路径语法**：`"a.b.c"` 逐层下钻；任一层缺失即返回 `default`（不抛 KeyError）。
  - **开关默认值**：`is_module_enabled` / `is_filter_enabled` 对**未声明**的键返回 False
    （未登记即关闭，与 fail-closed 同向）。
  - **临时文件隔离**：所有用例用 `tempfile.NamedTemporaryFile(delete=False)`，
    不读写项目真实 `config.yaml`，避免测试污染生产配置。
  - **`config.yaml` 存在性**：以 `Path(__file__).parent.parent` 定位项目根，
    与工作目录无关。

【05 限制与已知缺陷】
  - **`VALID_CONFIG_YAML` 与真实 `config.yaml` 不同步**：测试用 `duckdb_path` 指向
    `stockx_warehouse.duckdb`，与 PRM 20-10 规定的 `data/db/stockx.duckdb` 不一致；
    真实配置增删字段后本常量不会自动跟随，可能漏测新键。
  - **只测结构不测语义**：不校验 `params`（如 `max_pe: 15`）是否被下游真正采用，
    也不校验阈值是否与 `hard_constraints.py` 常量区一致（PRM 20-40 数值唯一来源）。
  - **无类型校验用例**：YAML 里把 `enabled` 写成字符串 `"false"` 时的行为未覆盖。
  - **无并发 / 热加载用例**：配置在多进程同步脚本间共享时的行为未验证。

【06 维护指引】
  - 真实 `config.yaml` 新增必填键 → 同步 `VALID_CONFIG_YAML` 并补断言。
  - 新增配置访问函数（如 `get_filter_params`）→ 在本文件追加 `TestConfigAccessors` 用例。
  - 运行：`python -m pytest tests/test_config.py -q`。
"""
from __future__ import annotations

import tempfile
import os
from pathlib import Path

import pytest
import yaml


# ============================================================================
# Test data: minimal valid config.yaml
# ============================================================================

VALID_CONFIG_YAML = """
stockx:
  data:
    primary_source: pytdx
    fallback_sources:
      - tencent
    duckdb_path: data/db/stockx_warehouse.duckdb

  modules:
    m1_data:
      enabled: true
    m2_universe:
      enabled: true
      filters:
        graham:
          enabled: true
          params:
            max_pe: 15
            max_pb: 1.5
            max_pe_pb_product: 22.5
        buffett_munger:
          enabled: true
          params:
            min_roe: 0.15
        lynch_garp:
          enabled: false
        fisher_growth:
          enabled: true
        dalio_risk_tag:
          enabled: false
    m3_factors:
      enabled: true
    m4_models:
      enabled: true
    m5_portfolio:
      enabled: true
    m6_risk:
      enabled: true
    m7_validation:
      enabled: true
      holdout_start_date: "2025-01-01"
    m8_observability:
      enabled: true
"""


class TestConfigLoading:
    """Config must load from YAML, validate structure, and support enable/disable."""

    def test_load_valid_yaml(self):
        """RED: Config loader must parse YAML file."""
        from stockx.config import load_config

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            assert cfg is not None
            assert "modules" in cfg
            assert "data" in cfg
        finally:
            os.unlink(tmp_path)

    def test_missing_file_raises(self):
        """Nonexistent config file must raise."""
        from stockx.config import load_config

        with pytest.raises(FileNotFoundError):
            load_config("nonexistent_config.yaml")

    def test_default_config_exists(self):
        """Project root must have a config.yaml."""
        project_root = Path(__file__).parent.parent
        config_path = project_root / "config.yaml"
        assert config_path.exists(), (
            f"config.yaml not found at {config_path}. "
            "Create it from config.yaml.example."
        )


class TestModuleEnableDisable:
    """Config must expose per-module enabled flags + per-filter enabled."""

    def test_module_enabled(self):
        """is_module_enabled() must return correct boolean."""
        from stockx.config import load_config, is_module_enabled

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            assert is_module_enabled(cfg, "m1_data") is True
            assert is_module_enabled(cfg, "m2_universe") is True
            assert is_module_enabled(cfg, "m3_factors") is True
        finally:
            os.unlink(tmp_path)

    def test_filter_enabled(self):
        """is_filter_enabled() must return per-filter status."""
        from stockx.config import load_config, is_filter_enabled

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            assert is_filter_enabled(cfg, "graham") is True
            assert is_filter_enabled(cfg, "lynch_garp") is False
            assert is_filter_enabled(cfg, "dalio_risk_tag") is False
        finally:
            os.unlink(tmp_path)


class TestConfigAccessors:
    """Config accessors must support deep path access with defaults."""

    def test_get_config_value(self):
        """get_config() with dotted path must retrieve nested values."""
        from stockx.config import load_config, get_config

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            assert get_config(cfg, "data.primary_source") == "pytdx"
            assert get_config(cfg, "modules.m7_validation.holdout_start_date") == "2025-01-01"
        finally:
            os.unlink(tmp_path)

    def test_get_config_default(self):
        """get_config() with missing key must return default."""
        from stockx.config import load_config, get_config

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            assert get_config(cfg, "nonexistent.key", default=42) == 42
            assert get_config(cfg, "modules.m8_observability.enabled", default=False) is True
        finally:
            os.unlink(tmp_path)


class TestFallbackDeclaration:
    """Config must support fallback declarations for data sources."""

    def test_fallback_sources(self):
        """fallback sources list must be parseable."""
        from stockx.config import load_config, get_config

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as f:
            f.write(VALID_CONFIG_YAML)
            tmp_path = f.name

        try:
            cfg = load_config(tmp_path)
            fallback = get_config(cfg, "data.fallback_sources", default=[])
            assert isinstance(fallback, list)
            assert "tencent" in fallback
        finally:
            os.unlink(tmp_path)