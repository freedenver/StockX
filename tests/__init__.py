"""tests/__init__.py — StockX 测试包入口（pytest 套件聚合点）

【01 模块定位】
  层归属：验证域（横跨 M1–M8 分层架构与 v3 架构）。
  上游依赖：无（仅被 pytest 收集时导入）。
  下游引用：`pytest tests/` 先导入本包，再逐个加载 `test_*.py`。
  一句话原则：本文件**只做包声明** —— 禁止在此写测试夹具或业务代码；
  共享夹具放这里会被所有测试隐式继承，造成作用域污染。

【02 作用与目的】
  使 `tests` 成为可导入包（`from tests.xxx import ...` 可用），
  并给整个测试套件一个统一的入口说明，登记套件组织口径与已知缺口。

【03 输入 / 输出】
  输入：无。
  输出：无（导入即完成，无副作用）。

【04 关键口径】
  - **命名**：测试文件 `test_*.py`，匹配 pytest 默认 `python_files`。
  - **夹具作用域**：模块级夹具写在各自 `test_*.py` 内；跨模块共享应放 `conftest.py`。
  - **真实库依赖**：部分用例读 `data/db/stockx.duckdb`，库缺失时 `pytest.skip` 而非失败。
  - **回归门禁**：任何改动交付前必须 `python -m pytest tests/ -q` 全绿（PRM 30-10）。

【05 限制与已知缺陷】
  - **无 `conftest.py`**：重复夹具（DuckDB 连接、样本因子序列、行业映射）在各测试模块
    内各写一份，口径变更需多处同步。
  - **测试与真实库耦合**：`test_hard_constraints.py` / `test_migration_parity.py` 直接读主库，
    库内数据推进（新增交易日、回补行数）会改变断言语义，需按 PRM 20-30 口径复核。
  - **覆盖不均衡**：M7 的 CPCV 与 `metrics.py`、M8 的 `factor_health` / `alerts` /
    `freshness` 无回归用例（详见各文件 05 节）。
  - **v3 架构无测试**：`stock_screener_v3.py` / `top10_recommend.py` / `data_manager` /
    `analyzer` 等 v3 链路不在 pytest 覆盖范围内。

【06 维护指引】
  - 新增测试模块：命名 `test_<层>_<主题>.py`，模块头部按 6 段式登记定位与已知缺陷。
  - 新增共享夹具：优先建 `tests/conftest.py`，不要放本文件。
  - 运行：`python -m pytest tests/ -q`；单模块：`python -m pytest tests/test_xxx.py -q`。
"""