# StockX — A股量化分析引擎

M1–M8 金字塔架构 · as_of 全链路强制 · 注册表 + 契约驱动 · DuckDB 列式存储 · TDD 159/159 通过

## 快速开始

```bash
pip install pandas numpy pytest pyyaml duckdb

python -m pytest tests/ -q            # 全量测试 159 项

python sync_all.py                    # 一键数据流水线（K线/估值/资金流/ETF → DuckDB → PEG）
python top10_recommend.py             # TOP10 推荐（走 M1–M8 Pipeline）
python stock_screener_v3.py --top 30  # 7 维评分筛选（无 LLM）
```

## 文档索引

| 文档 | 专向内容 |
|------|---------|
| [docs/architecture.md](docs/architecture.md) | 金字塔 M1–M8 分层、三层架构铁律、三张注册表、各层职责与模块目录、测试覆盖 |
| [docs/data_pipeline.md](docs/data_pipeline.md) | 数据流、一键/分步命令、同步脚本清单、脚本→目标表映射、数据目录、增量与断点口径 |
| [docs/duckdb_guide.md](docs/duckdb_guide.md) | DuckDB 存储层：统一入口、21 张实表结构与行数、兼容视图、并发/类型/`fetchone` 陷阱 |
| [docs/fund_flow_sync_guide.md](docs/fund_flow_sync_guide.md) | 资金流同步：多源选择、字段映射、封禁排查与降级路径 |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | 版本变更记录（v5.1.1 起倒序） |

## 一分钟定位

- **数据**：CSV 层为 source of truth，`sync_to_v3.py` 增量转 `data/db/stockx.duckdb`；所有读写经 `stockx/db.py`
- **代码**：`stockx/` 为金字塔核心（M1 数据 → M8 可观测性），根目录 `sync_*.py` 为数据管道，`stock_screener_v3.py` / `top10_recommend.py` 为应用层
- **新增组件**：写实现类 + 注册一次，不改 `pipeline.py`（见 architecture.md 第 3 节）