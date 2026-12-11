# StockX 架构说明

> 最后更新：2026-11-04 | 只讲"系统怎么分层、模块怎么插拔"，不含数据同步操作与版本历史。
> 本文件同时承担「永久文件登记簿」职责（见第 7 章）：不在第 7 章登记表内的文件，按临时文件处理。

## 1. 金字塔 M1–M8

```
M8  可观测性   crowding / audit / drift / alerts / factor_health / freshness
M7  验证层     PBO / DSR / CPCV / holdout / filter_attribution / metrics
M6  风控层     RiskConstraintEngine（reject / warn / clip）
M5  组合层     行业中性 / TopN Softmax / 调仓清单
M4  模型层     因子合成 / 截面打分
M3  因子层     winsorize→fill_na→standardize→industry_neutralize→mcap_neutralize
M2  股票池层   5 哲学家筛选器（注册表驱动）
M1  数据层     as_of 强制 / 多源降级 / DuckDB
```

上层只依赖下层，同层不互调。统一编排入口 `stockx/pipeline.py`（`Pipeline` / `PipelineResult`）。

## 2. 三层架构铁律

| # | 约束 | 落地方式 |
|---|------|---------|
| 1 | 每个模块第一句话原则 | 文件首行 docstring 声明单一职责 |
| 2 | 模块间只通过显式契约通信 | `stockx/contracts.py` 的 Protocol（`DataSource` / `UniverseFilter` / `Factor` / `Model` / `AlertChannel`） |
| 3 | 主程序不感知具体实现 | 新增模块 = 新增文件 + 一次注册，不改已有代码 |

## 3. 三张注册表（`stockx/registries.py`）

| 注册表 | 注册方式 | 契约 |
|--------|---------|------|
| `DATA_SOURCE_REGISTRY` | `@register_data_source("name")` | `fetch_bars()` / `fetch_securities()` / `fetch_financials()` |
| `FILTER_REGISTRY` | `register_filter(instance)` | `filter(df) -> mask` |
| `FACTOR_REGISTRY` | 见 `m3_factors/base.py` | `compute(df) -> Series` |

**新增一个筛选器/因子/数据源的完整动作**：写一个实现类 → 注册一次 → 在 `config.yaml` 里打开开关。无需改 `pipeline.py`。

## 4. 各层职责

### M1 数据层

- 取数只经 `stockx/db.py` 的 `get_connection()`，**任何模块不直接 `import duckdb`**（见 [duckdb_guide.md](duckdb_guide.md)）
- `as_of_guard.py`：`enforce_as_of()` + `@as_of_read_only` 装饰器，杜绝 look-ahead bias
- `sources/`：`pytdx.py`（TCP 直连主通道）、`tencent.py`（备通道）、`fund_flow.py`（clist/EM直连/AKShare 三级降级）、`etf_flow.py`
- `storage/duckdb.py`：列式存储后端；`migrate.py`：SQLite→DuckDB 迁移；`views.py`：旧表名兼容视图

### M2 股票池层

| 筛选器 | 哲学 | 核心条件 |
|--------|------|---------|
| `graham` | 格雷厄姆防御型 | PE≤15、PB≤1.5 或 PE×PB≤22.5、流动比率≥2、10年盈利稳定、持续分红、排除金融地产壳；烟蒂标准市值<NCAV×2/3 |
| `buffett_munger` | 巴菲特/芒格质量 | ROE>15%、营业利润率>15%、D/E<50%、护城河、反杠杆 |
| `lynch_garp` | 林奇 GARP | PEG<1、合理增长 |
| `fisher_growth` | 费雪成长 | 营收/利润 CAGR>15% |
| `dalio_risk_tag` | 达利欧风险标签 | 杠杆/周期/地缘风险打标 |
| `trend_follower` | 趋势跟随（Stage-2 突破） | 收盘>MA200 且 MA50>MA200、MA200 上行、60日动量、120日相对强度、不追高、量能健康、20日均成交额达标 |
| `dividend_low_vol` | 红利低估值（红利+低估值） | 股息率≥4%、连续3年分红、PE 5年分位<30%、经营现金流/净利润≥1、近5年 ROE 标准差<5pct、资产负债率<60%（金融豁免） |

> 后两条的判定逻辑集中在 `stockx/strategy_screens.py`（`screen_trend_following()` / `screen_dividend()`），筛选器文件只做 `UniverseFilter` 契约适配；策略命中在 `top10_recommend.py` 按 `STRATEGY_PRIORITY_BASE`（红利低估值 12.0 > 趋势跟随 8.0）折算加分。

**价值投资轨道**（`stockx/value_screens.py`）与上述策略并列，不替代任何一条：在 C1–C7 闸门通过集合内再走六层判定（估值闸门 → 盈利质量 → 现金流 → 内在价值 DCF / 金融 PB-ROE 锚 → 筹码结构），按 `quality_value` / `deep_value` / `balanced` 三档并列输出。判定与打分只在该文件实现一份（SSM 25-73～25-78），主入口 `screen_value_result()` / `screen_value()`，自检入口 `python -m stockx.value_screens`。

**Sequoia-X 形态轨道**（`stockx/sequoia_screens.py`）同样是并列轨道：七条「形态 + 量能」触发器（高旗形整理 / 海龟突破 / 涨停洗盘 / 均线量能金叉 / 上升趋势跌停 / RPS 极强动量 / 定增公告），六条可实现、定增公告因本地无 `announcements` 表 fail-closed 并在口径说明中明示。主入口 `screen_sequoia()`，判定纯函数 `_eval_all()` 供单测直接调用，自检入口 `python -m stockx.sequoia_screens`（SSM 25-86～25-89）。

**汇总层**：以上各轨道与可转债双低榜由 `stockx/multi_dim_recommend.py` 并列输出（七条股票维度 + 一条独立资产维度），只编排不判定、`禁止` 加权合并成单一总分（SSM 25-80）。

### M3 因子层

管道顺序**不可颠倒**（`m3_factors/pipeline.py` 的 `PipelineStep`），每步返回全新 DataFrame，原表不被污染：

```
winsorize → fill_na → standardize → industry_neutralize → market_cap_neutralize
```

因子分三类：`value_factors.py`（PE/PB/PS/FCF Yield）、`quality_factors.py`（ROE/ROA/毛利率/应计）、`momentum_factors.py`（12-1M 动量/短期反转/波动率）。

### M4 模型层

`composite.py`：等权 / IC 加权 / 自定义权重合成 + 截面标准化打分。

### M5 组合层

`optimizer.py`（`allocate_with_constraints()`：行业中性 + 基准偏离）、`allocators.py`（`TopNSoftmaxAllocator`）、`rebalance.py`（调仓清单）。

### M6 风控层

`RiskConstraintEngine` 三种行为：`reject` 拒绝组合 / `warn` 警告放行 / `clip` 裁到边界。

### M7 验证层

PBO（过拟合概率）、DSR（折价夏普）、ICIR gap（样本内外 Rank IC 衰减）、CPCV（组合交叉验证）、Plateau（参数高原）、`holdout.py`（锁后不可改）、`filter_attribution.py`（筛选器生存归因）。

### M8 可观测性层

拥挤度（持仓重叠率，30% 警报）、审计（全链路行数守恒）、权重漂移（20bp 警报）、因子健康（IC 衰减/自相关/覆盖率）、数据新鲜度（各表最新日期）。

## 5. 模块目录（仅核心金字塔）

```
stockx/
├── contracts.py          # M1–M8 中央 Protocol
├── registries.py         # 三张注册表
├── config.py             # YAML 配置加载
├── pipeline.py           # M1–M8 统一编排
├── db.py                 # 全项目唯一数据库入口
├── units.py              # 跨表单位口径唯一真相源（cash_div 每10股 / total_mv 亿元）
├── sqlite_mirror.py      # DuckDB → SQLite 镜像写入
├── m1_data/              # as_of_guard / sources / storage / schemas / views / migrate
├── m2_universe/          # core.py + filters/{graham,buffett_munger,lynch_garp,fisher_growth,dalio_risk_tag,trend_follower,dividend_low_vol}
│                         # strategy_screens.py：策略筛选层（趋势跟随 / 红利低估值 / 可转债双低 + 优先级加分）
│                         # value_screens.py：价值投资轨道（六层判定 + 质量/深度/均衡三档，DCF 与金融 PB-ROE 锚）
│                         # sequoia_screens.py：Sequoia-X 七条形态/量价策略（六条可实现 + 定增公告 fail-closed）
│                         # multi_dim_recommend.py：多维度并列推荐看板（七条股票维度 + 可转债独立榜 + 共振提示，
│                         #   只编排不判定，禁止加权合并成单一总分）
├── m3_factors/           # pipeline.py / base.py / value / quality / momentum
├── m4_models/            # composite.py
├── m5_portfolio/         # optimizer / allocators / rebalance
├── m6_risk/              # constraints.py
├── m7_validation/        # overfit / holdout / crossval / filter_attribution / metrics
└── m8_observability/     # crowding / audit / drift / alerts / factor_health / freshness
```

应用层（选股与输出）：`stock_screener_v3.py`（7 维评分，无 LLM）、`top10_recommend.py`（接 Pipeline）、`stock_recommend_v2.py`、`deep_analyze_top10_v2.py`、`export_recommend_csv.py`、`screen_peg_export.py`（PEG 优先截面选股导出）、`push_wecom.py`、`push_board_wecom.py`（多维度看板企微推送出口）。

遗留 V2 架构（保留备用，与金字塔并存）：`main.py` + `analyzer/` + `data_manager/` + `llm/` + `notifier/` + `portfolio/` + `reporter/`。

数据管道脚本与数据目录布局见 [data_pipeline.md](data_pipeline.md)。

## 6. 测试覆盖

```bash
python -m pytest tests/ -q        # 545 项
```

| 文件 | 项数 | 覆盖 |
|------|------|------|
| `test_config.py` | 8 | YAML 配置加载、模块开关、参数校验 |
| `test_as_of_guard.py` | 7 | as_of 强制守卫、look-ahead 防护 |
| `test_factor_pipeline.py` | 17 | 因子管道 5 步、三类因子 |
| `test_portfolio.py` | 8 | 行业中性、TopN Softmax、M5/M6 边界 |
| `test_validation.py` | 14 | PBO/DSR/ICIR/CPCV/Holdout/归因 |
| `test_observability.py` | 11 | 拥挤度/行数守恒/权重偏差 |
| `test_pipeline.py` | 7 | M1–M8 端到端集成 |
| `test_migration_parity.py` | 87 | SQLite 旧库 ↔ DuckDB 逐表对账（行数/主键/日期跨度/脏数据） |
| `test_hard_constraints.py` | 56 | 选股硬约束闸门（HC-2.0）：C1–C7 规则定义完整性与 `key` 顺序、九个阈值等于常量区取值、逐条三态（通过点 / 边界点「等于即淘汰」/ 缺失点 fail-closed）、2026-11-03 七只问题标的历史回归、组合终检必须抛 `HardConstraintViolation`（禁止静默降级）、真实库亏损与负净资产样本必须被拦 |
| `test_value_screens.py` | 50 | 价值轨道：DCF / 金融 PB-ROE 纯函数边界、六层判定三态（通过 / 等于边界 / 缺失 fail-closed）、金融豁免、三档归类、加分上限、真实库冒烟 |
| `test_multi_dim_recommend.py` | 63 | 多维度看板：工具函数边界（`_clip` / `_growth_pct` / `_match_any`）、三条新维度三态（质量成长 PEG/增速/ROE/行业排除、筹码集中户数降幅/户数过少/缺失、资金动能净流入连续性/换手过热/追高/SSM 20-10 打折）、共振口径（转债维度禁止参与、条数门槛、排序键）、`DIMENSION_ORDER` 七条股票维度顺序断言、看板文本结构、真实库冒烟（命中标的必须过 C1–C7） |
| `test_sequoia_screens.py` | 46 | Sequoia-X 六条可实现策略的三态（高旗形旗杆/旗面振幅/缩量/守住比例、海龟突破新高/阳线/放量/流动性、涨停洗盘昨日涨停/收阴/不破昨收/放量、均线量能金叉首日/放量、上升趋势跌停多头结构/跌幅/放量、RPS 分位/贴近高点/样本量/流动性）、RPS 必须横截面分位（样本不足与基准价缺失均不参与排名）、聚合口径（多条全保留、封顶、定增公告不参与判定）、CLI 全局引用可解析（常量改名漏改时直接失败） |
| `test_push_board_wecom.py` | 11 | 看板企微推送出口：裁剪口径（`推荐原因`/`风险提示` 必丢弃、`价位评估` 必保留并与头行同块、孤立价位行自成块）、分段口径（任一段 ≤ `WECOM_MAX_BYTES`、单块超限抛 `ValueError` 而非静默拆块、头行与价位行必同段）、多段抬头编号（段数 1 不加、>1 加「第 i/N 段」）、基准日解析（命令行优先 / 取目录最新报告）、真实报告集成（价位行条数与源报告一致、无丢失） |
| `test_three_logic_screen.py` | 14 | 三逻辑选股器：入场区间三态（贴近技术锚给现价区间 / 远离锚改等回踩）、止损与目标不变式（`stop < entry_low < entry_high < target`、rr 与价差一致、止损距入场不小于最小间隙）、筛选边界（合成标的满足全部条件即命中、任一硬条件越界即淘汰）、**大盘闸门关闭时 C 逻辑必须返回空**（空仓也是仓位）、真实库冒烟 |
| `test_units.py` | 16 | 单位口径常量与换算：`CASH_DIV_PER_SHARES == 10`、`YI == 1e8`、10 派 45 元 → 每股 4.5 元、**反 10 倍高估保护**（漏除 10 时结果必被断言拦下）、`None` 透传不填 0、零 / 负股价返回 `None` 防除零、亿元↔元往返一致与 8 个数量级校验 |
| `test_recommend_pool.py` | 12 | 推荐股票池（v5.5.14）：表结构登记（必在 `AUX_SCHEMAS`、主键 `(symbol, rec_date, logic_code)`、用户要求的 18 个业务字段齐全、`POOL_COLUMNS` 与 schema 列序一致）、写入行为（建表幂等、空输入返回 0、同键重跑只留 1 行且价格被覆盖、同标的同日两逻辑并存）、查询口径（`query_by_date` 缺省取最新日、`query_by_symbol` 日期倒序）、真实库冒烟（价格不变式 `stop_loss < entry_low <= entry_high < target1/target2`、`pe_pct` 落在 0~100、总股本为正、代码 6 位、按股票可查到历史推荐） |
| `test_result_store.py` | 18 | 结果落库（v5.8.1）：两张表登记（必在 `AUX_SCHEMAS`、主键 `(symbol, rec_date)` / `(symbol, rank_date)`、列定义与 `schemas` 一致）、翻译层（UZI JSON → 行跳过 `error` 项、空值/NaN 转 0、嵌套明细序列化为 JSON 文本、CSV 代码补齐 6 位）、写入幂等（建表幂等、空输入返回 0、同主键重跑只留 1 行且字段被覆盖）、查询口径（缺省取表内最新日期、按日期查）、真实库冒烟（2026-12-10 两表行数与代码 6 位、`uzi_mark` 空值存空串） |
| `test_dashboard_ths_link.py` | 23 | 同花顺外链映射（v5.5.14 修订）：沪市 → `marketId=17`（含科创板 688981）、深市 → `33`、北交所（`market='BJ'` 或代码前缀 `4/8/92`）→ `stockpage.10jqka.com.cn/{code}/` 且**输出中不得出现 `marketId`**、`market` 缺失/未知（`NULL` / `''` / `'XX'`）时以代码 `6` 开头判沪市兜底、**BJ 前缀优先于错标的 `market` 字段**、`stock_detail()` 返回体的 `ths_url` 必须与 `ths_url()` 同源、前端源码断言（必须消费 `d.ths_url`、必须有 `window.open` 被拦截时的提示、**不得再出现 `marketId=`**） |
| `test_build_financials_wide.py` | 15 | `financials` 宽表 TTM / 同比口径：`WIDE_COLUMNS` 与 `schemas.TABLE_FINANCIALS` 三处列定义对齐、新列必须尾置、**源码层断言「TTM 块内不许出现 `COALESCE(..., ytd)` 回退」**、TTM 公式手算对照（年报=累计 / Q3=年报+累计−同期 / 缺项=NULL）、累计同比与 TTM 同比必须数值分离、真实库 `flow_basis` 取值域与 NULL 清零、2025Q1/H1 缺口期必须绝大多数为 YTD、**全市场营收同比中位数必须落在 −10%~+15%** |
| `test_sync_pipeline_guards.py` | 62 | 同步链路守卫（v5.5.11 六项修复 + v5.5.12 原子写 + **v5.5.13 断点续传**的回归门禁）：`STEPS` 必含五个新取数源（含 `repair_bars_gap.py`）且**必不含三个已淘汰脚本**、步骤名不重复、`DATE_STEPS`/`KLINE_STEPS`/`RANGE_STEPS`/`DB_DIRECT_STEPS` 必须是 `STEPS` 子集、`--kline-only` 含缺口补齐、**「K线成交额换手补齐」必须排在 CSV→DB 之前**、**「估值补列」必须排在 CSV→DB 之后**、`repair_bars_gap` 必须进 `DB_DIRECT_STEPS`、`resolve_target_date` 三态（显式透传 / 不晚于今天 / 避开周末）、`run_step` 脚本缺失必须 `False` 且输出 FAILED 而非 SKIP、`sync_kline_v2.py` 源码断言（探针 + 闸门函数存在、`exit(2)`、闸门在主循环之前、`ADJUSTFLAG` 常量化）、`sync_kline_tx.py` 源码断言（两类 skip 状态、**不得再出现裸 `("skip", 0,` **、缺口清单与 `--strict`）、`sync_all_eastmoney.py` 源码断言（`margin_trading→margin` 别名、`normalize_done` 被加载路径调用、`save_checkpoint` 原子写、不得直接 `json.dump` 覆写）、`sync_lhb_detail.build_rows` 纯函数（`seq` 按上榜原因分组、**两次调用字节级一致**、`trade_date` 截断、`reason`/`explain` 不得互换、落库列与 `TABLE_LHB_DETAIL` 完全一致）、**`sync_kline_tx` 原子写**（源码不得对 `csv_path` 用 `"a"` 直写、必须含 `.tmp`/`os.replace`/`fsync`；`ast` 提取函数后 `exec` 做真实行为测试：建文件单 BOM+表头、追加无二次 BOM/表头、**半行自愈**、原文非规范浮点（`8.50`）零漂移、无 `.tmp` 残留、**写失败时原文件逐字节不变**）、**v5.5.13 pending 层**（`TestKlineTxPendingInvariants` 7 项：不得对 `bars_1d` 用 `INSERT OR REPLACE`、必须 `ON CONFLICT DO UPDATE` + `COALESCE`、**提交顺序 CSV<DB<删pending**、pending 只在两侧都成功后删、文件名必带 `YYYYmmdd_HHMMSS`、起点优先 DB 且 CSV 仅兜底、起点必须 `GROUP BY` 批量查；`TestKlineTxPendingBehavior` 8 项：按时间戳排序而非 mtime、忽略他股与坏名、**同日较新文件覆盖较旧**、空目录返回空、坏行/半行丢弃、写读往返+命名规范、清理计数、缺失文件不抛错；`TestKlineTxCommitIntegration` 3 项：**UPSERT 保 `amount`/`turnover_rate` 不被刷 NULL**、一次提交写 CSV+DB 并清空全部 pending、重复提交不产生重复行） |

`test_migration_parity.py` 的 `superset=True` 标记用于持续增长的表（目标行数只需**不少于**源快照）；迁移完成后旧库冻结，任何后续增量都会落在 superset 口径内。

## 7. 永久文件登记簿

> 规则来源：PRM 10-20。每个长期保留的文件在此有且仅有一条说明。新增永久文件必须同步补表，删除必须同步删行。
> **不在本表内的根目录文件一律视为临时文件**（PRM 10-30），任务收尾前必须删除。

### 7.1 工程治理文件

| 路径 | 职责 | 归属 |
|---|---|---|
| `.trae/rules/project_rules.md` | 工程规则手册（PRM）：终端管理、文件治理、文档输出围栏、数据访问、验证交付 | 会话自动加载 |
| `.trae/rules/stock_screening.md` | 选股规则手册（SSM）：C1–C7 限值表、fail-closed、评分侧调节、建模失效检测、阈值变更程序 | 会话自动加载 |
| `docs/architecture.md` | 本文件：分层原理 + 永久文件登记簿 | 文档 |
| `docs/CHANGELOG.md` | 版本变更记录，按版本倒序 | 文档 |
| `docs/data_pipeline.md` | 数据同步链路与命令 | 文档 |
| `docs/duckdb_guide.md` | DuckDB 查询与存储约定 | 文档 |
| `docs/fund_flow_sync_guide.md` | 资金流同步字段映射与故障排查 | 文档 |
| `docs/dashboard_rebuild_guide.md` | Dashboard 复刻手册（DBG-1.0）：把「外链映射上移后端 + 接口透出 + 前端弹窗兜底 + API 默认值集中 + 六段注释 + 23 项回归门禁 + 文档登记」全链路写成可照抄的规格（含判定矩阵、五组验收门禁、全部实测输出、故障隔离表、迁移模板），供任何接手者只读此文件复刻同样功能 | 文档·实现规格 |
| `docs/参数总表.md` | 分析参数总表：把 skills 文档与程序常量中出现的估值 / 质量 / 动量 / 风险指标合并为一张表（含义、经验区间、项目阈值、方向），供调参与口径对齐时查阅 | 文档 |
| `SCHEMA.md` | 表结构定义 | 文档 |
| `README.md` | 项目入口说明 | 文档 |
| `config.yaml` | 运行配置：`stockx.data` 路径与 M1–M8 模块开关、哲学家筛选器启用项（由 `stockx/config.py` 加载，`is_module_enabled` / `is_filter_enabled` 对未声明键 fail-closed） | 配置 |
| `requirements.txt` | Python 依赖清单（pandas / duckdb / requests / akshare / pytdx 等），`pip install -r` 的唯一来源 | 配置 |
| `.env` | 本地密钥与运行期环境变量（webhook、数据源 token 等），**不入版本库**；消费方经环境变量读取，代码内禁止硬编码密钥 | 配置·本地 |
| `.gitignore` | 版本库忽略规则：排除 `.env` / `data/`（含 duckdb 与 `llm_config.json`）/ `.venv` / `external` / `TradingAgents-astock` / `.trae/skills` / 缓存与日志，只入库源码、测试、文档与 `config.yaml` | 工程治理 |

### 7.2 自检与评估工具（根目录 `_` 前缀，历史命名保留）

| 路径 | 职责 | 归属 |
|---|---|---|
| `_check_constraints.py` | 硬约束专项自检：规则边界用例 + 全市场闸门统计 + 淘汰归因去重 + 终检正反向断言 | 应用层自检 |
| `_uzi_local_eval.py` | UZI 适配层：用本地 DuckDB 组装 raw_data，直接调用原生 66 人评委打分；含建模失效检测与剔除；含**两套并列判定**——**U 标记（动作口径）** `judge_uzi_pass`（共识有效 + 共识分 ≥ `UZI_MARK_MIN_CONSENSUS` + 买入票多于回避票）与**方向复核 D（方向口径）** `judge_uzi_direction`（共识有效 + 共识分 ≥ `UZI_DIR_MIN_CONSENSUS` + `bullish > bearish`），两者只在第③条不同、互不调用，结果分别写入 `uzi_mark`/`uzi_pass`/`uzi_pass_checks` 与 `uzi_dir_mark`/`uzi_dir_pass`/`uzi_dir_checks` | 应用层评估 |
| `_uzi_report.py` | 把 `data/_uzi_review/uzi_eval.json` 汇总为横向对比 Markdown（主表并列输出 U 标记与方向复核 D 两列，文末各附一段口径说明） | 应用层评估 |

### 7.3 运维工具与数据同步脚本（根目录，无 `_` 前缀）

数据同步链路、数据缺口修复、口径修正与链路核对工具。文件名不带前缀；运行时产物统一落 `data/tmp/`，不写仓库根目录。

| 路径 | 职责 | 归属 |
|---|---|---|
| `fetch_ipo_list.py` | baostock `query_stock_basic` 刷新上市日期缓存 `data/ipo_list.json`（六列静态事实，按需刷新） | 运维·数据源 |
| `find_hist_gap.py` | 比对 CSV 起点与上市日，定位「上市早于 FLOOR 但 CSV 起点晚于 FLOOR」的历史缺口，输出 `data/tmp/hist_gap_codes.json` | 运维·诊断 |
| `backfill_kline_history.py` | 用 baostock 按缺口代码回补 CSV 早期历史 K 线（含 amount/turn），state 文件记录进度，幂等续跑 | 运维·回补 |
| `fill_kline_gaps.py` | 以腾讯日 K 补齐 CSV 层指定日期区间的缺日；腾讯返回日期即该股真实交易日，上市前区间不误补 | 运维·回补 |
| `backfill_bars_range.py` | 按日期区间把 CSV K 线 `INSERT OR REPLACE` 覆盖写入 `bars_1d`，修复「CSV 有、DB 无」的历史缺口 | 运维·回补 |
| `repair_bars_gap.py` | 通达信盘后包回补 amount；东财 datacenter 流通市值回算 turnover_rate；只填空值，CSV 与 DB 同步写。**v5.5.11 起进入 `sync_all.py` STEPS 第 7 步（必须排在 `sync_to_v3` 之前）**：腾讯日 K 写 CSV 时 `amount`/`turn` 恒为空，不先补则 `bars_1d` 该两列为 NULL，导致 C2/C6/C7 全市场判「换手率/成交额缺失」 | 运维·回补 |
| `sync_valuation_dc.py` | 东财 datacenter 分页接口按交易日补齐全市场估值 CSV，只补缺失日，可反复执行 | 运维·同步 |
| `fix_bse_scope.py` | 北交所口径修正：失效老代码置 delist_date，920xxx 纠正 market=BJ；默认 dry-run，`--apply` 才落库 | 运维·口径 |
| `run_after_backfill.py` | 回补收尾流水线：等日志终态 → 区间回填 → 当日 K 线 → 标准流水线 → 各表最新日期核对；日期参数为 2026-11 回补任务口径，新任务需改 `main()` 顶部调用 | 运维·编排 |
| `monitor_sync.py` | 轮询同步进度并核对 `bars_1d` 逐日行数、目标股票历史跨度、amount/turn 覆盖率；支持 `--once` / `--verify-only` | 运维·监控 |
| `verify_val_backfill.py` | 估值补建后覆盖复核（DB 交易日集合 vs CSV 日期集合） | 运维·核对 |
| `net_check.py` | 网络连通性体检（DNS/TCP/TLS/HTTP 分项，带硬超时），结果写 `data/tmp/net_check.log` | 运维·诊断 |
| `scripts/sync_financial_history.py` | 红利候选池年报历史补齐：对「股息率≥4% 且近3年连续分红」的标的拉取 24 个报告期三表，`INSERT OR IGNORE` 写入 `financials_raw`，支撑近 5 年 ROE 标准差计算；默认 dry-run，`--apply` 落库 | 运维·同步 |
| `sync_cb_bond.py` | 可转债全量快照：腾讯批量报价（价格 + 报价时间戳）+ 东财 `RPT_BOND_CB_LIST` 元数据（必须带 `quoteColumns` + `quoteType`）→ `cb_bond_daily`；快照日取腾讯报价时间戳的交易日，转股溢价率本地自算；历史日由 `--date`（单日）或 `--backfill`（扫描缺失交易日补到最新，`--max-days` 限批次断点续跑）走通达信盘后包不复权收盘，失败降级腾讯日线 + `bars_1d`；默认 dry-run，`--apply` 落库 | 运维·同步 |
| `sync_hist_backfill.py` | 历史估值 / 资金流按日期区间回补：`valuation` 走东财 `RPT_VALUEANALYSIS_DET` 按交易日分页取全市场 11 列（含市值 / 换手 / 振幅），`capital-flow` 走 `fflow/daykline` 逐股取近 30 条；只补库内缺失键、不覆盖已有行，直写 DuckDB + SQLite 镜像、**不写 CSV**（CSV 层旁路，属已知口径例外） | 运维·回补 |
| `sync_val_csv_backfill.py` | 逐只补建估值 CSV（`a_valuation/{symbol}.csv`，东财 datacenter 单只全历史、2020-01-01 起），用于「有 K 线但无估值 CSV」标的的首次建档；已存在文件默认跳过，`--overwrite` 才重拉；缺口清单 `_target_val_backfill.txt` 需手工生成（当前缺失，仅 `--symbols` 模式可直接运行） | 运维·回补 |
| `screen_peg_export.py` | PEG 优先口径选股导出：在 C1–C7 闸门通过集合内叠加六条附加闸门（机构覆盖 / 近 5 日主力净流入 / 近 60 日龙虎榜 / 未来 90 天解禁比例 / 两融余额 / 股东户数环比），按「PEG<1 → 消化年数<2 年 → 题材标签条数 → 沪深股通」四段排序导出 13 列 CSV；`--date` 定基准日、`--out` 定落盘路径 | 应用层·选股导出 |
| `scripts/backfill_list_date.py` | `securities.list_date` 回填：读 `data/ipo_list.json`（baostock 缓存）只补 `list_date IS NULL` 的沪深标的，不覆盖已有值、不碰 `updated_at`、跳过北交所与无效行；默认 dry-run，`--apply` 落库。修复 `read_securities(as_of=...)` 因全表 NULL 恒返回空集的结构性缺口 | 运维·回补 |
| `scripts/build_financials_wide.py` | `financials_raw`（EAV）→ `financials`（宽表）派生：流量科目按滚动 12 个月（TTM）换算、存量科目取时点，推导 `roe/net_margin/gross_margin/revenue/net_profit/revenue_growth/eps/bps/debt_ratio/current_ratio/revenue_growth_ttm/flow_basis`；TTM 缺项一律 NULL（不回退累计值），`flow_basis` 标注本行口径。默认 dry-run，`--apply` 落库，`--prune` 清孤儿行。为依赖宽表的 M2 筛选器提供数据面 | 运维·派生 |
| `scripts/_repair_aux_tables.py` | 四张辅助表修复：`block-trade`（东财 `RPT_DATA_BLOCKTRADE` 全量重拉，`--fetch` 分页落 `data/tmp/repair_block_trade/` 断点续跑、`--build` 校验行数后事务整表替换）、`holder-number`（`RPT_HOLDERNUMLATEST` 全量重拉）、`lockup-expiry`（`RPT_LIFT_STAGE` 全量重拉）、`hsgt-flow`（新浪 `sh000001` 增量补到最新交易日）；直写 DuckDB + SQLite 镜像 + `sync_watermark` 水位。**运行结束后须把累积日志归档为 `data/llm_reports/sync_repair_{YYYY-MM-DD}.txt` 并删除 `data/tmp/_repair_aux_tables.log`**（脚本内 `LOG_PATH` 为 append 累积日志且落在 `data/tmp/`，属其 05 节自述的已知缺陷） | 运维·修复 |
| `scripts/_sync_hot_stocks.py` | 涨停/热门股榜单同步：同花顺 `getharden` 按日期拉 `code/name/reason` 写 `hot_stocks`（`reason` 同时写 `topic_tags`），`INSERT OR REPLACE` 幂等；`--date` / `--days N` / `--dry-run`，日志 `data/_sync_hot_stocks.log` | 运维·同步 |

**7.3.1 数据同步链路脚本**

主链路按 `sync_all.py` 的 `STEPS` 顺序执行，逐脚本职责与落盘位置详见 [data_pipeline.md](data_pipeline.md)。

| 路径 | 职责 | 归属 |
|---|---|---|
| `sync_all.py` | 一键流水线编排：按 `STEPS`（v5.5.11 起取数源替换，当前共 12 步）串起 K线增量 → **K线缺口补齐** → 估值增量 → 资金流 → ETF 份额流 → 可转债快照 → **K线成交额换手补齐** → CSV→DB → **估值补列** → SQLite 镜像 → PEG → 选股；`--date` 指定目标交易日（缺省=昨天且跳过周末），`DATE_STEPS` 白名单向接受位置参数的脚本传日期；支持 `--no-peg` / `--with-recommend` / `--kline-only` / `--csv-only` | 运维·编排 |
| `sync_kline_tx.py` | 腾讯日 K 增量（主通道，逐只、**前复权**）；v5.5.11 起区分 `skip_already` / `skip_no_data`，后者汇总为缺口清单 `data/kline_gap_<date>.txt` 并告警，`--strict` 时以退出码 2 终止；**v5.5.13 改三层写入**：起点取 `MAX(bars_1d末行, pending末行, CSV末行兜底)`，新行先落 `data/pending_kline/`，确认后一次提交永久 CSV + `bars_1d`（`ON CONFLICT DO UPDATE` + `COALESCE` 只补不清）并删 pending | 运维·同步 |
| `sync_kline_v2.py` | baostock **不复权**日 K（**v5.5.11 已从 `STEPS` 撤下**）；含 `check_basis_or_exit()` 复权口径前置拦截：样本股 CSV 末行与 baostock 前复权/不复权价三方比对，口径冲突或无法判定时 `exit(2)`，`--allow-unadjusted` 可显式放行 | 运维·同步 |
| `sync_kline_tdx.py` | 通达信官网盘后包替代腾讯日 K（备用通道），CSV 同路径 | 运维·同步 |
| `sync_kline_qt.py` | 腾讯报价快照补当日日 K（`qt.gtimg.cn`，与 K 线域不同源）；快照自带成交额 / 换手率，顺带补齐 `amount` / `turn`；**v5.5.11 起作为 `STEPS` 第 2 步，专职补 CDN 缺口** | 运维·同步 |
| `sync_valuation_tx.py` | 腾讯估值快照（PE / PB / 市值），写 `data/csv/a_valuation/` | 运维·同步 |
| `sync_valuation_dc.py` | 东财 datacenter 估值（按交易日分页，约 12 请求/日；**v5.5.11 起为 `STEPS` 第 3 步**，替代逐只请求的 em 版） | 运维·同步 |
| `sync_valuation_em.py` | 东财估值逐只增量（5,700 请求/日，风控下卡死进程，**v5.5.11 已从 `STEPS` 撤下**） | 运维·同步 |
| `sync_cap_latest.py` | 资金流 CSV 两阶段补齐（已有文件追加近 5 日 / 缺文件补近 10 日），只写 `data/csv/a_capital_flow/` | 运维·同步 |
| `sync_fund_flow_sina.py` | 新浪全市场资金流（10 线程，东财封禁期主力通道），落 `data/tmp/fund_flow_sina/<日期>/` + CSV + DB；**v5.5.11 起为 `STEPS` 第 4 步** | 运维·同步 |
| `sync_fund_flow_v2.py` | 逐股资金流（AKShare + 东财直连），直写 DB；实测 0.7 只/秒，**v5.5.11 已从 `STEPS` 撤下**（500+ 请求触发 501 会连累 v3） | 运维·同步 |
| `sync_fund_flow_v3.py` | 东财 `clist` 全市场单次批拉，落 `data/fund_flow_v3/` | 运维·同步 |
| `sync_lhb_detail.py` | 龙虎榜明细（东财 `RPT_DAILYBILLBOARD_DETAILSNEW`，按 `TRADE_DATE` 服务端分页）：`seq` 按 `(reason, explain, net_buy_amt)` 确定性编号保证 `INSERT OR REPLACE` 幂等；分页不足即抛错（fail-closed）；默认 dry-run，`--apply` 落库，`--days N` 回补。**补齐全库唯一「有表无写入方」的表** | 运维·同步 |
| `sync_etf_flow.py` | ETF 份额流（SSE + SZSE 官方），落 `data/csv/a_etf_share_flow/` | 运维·同步 |
| `sync_margin_official.py` | 交易所官方两融明细，原始文件落 `data/tmp/raw_margin/`，写 `margin` | 运维·同步 |
| `sync_margin_szse.py` | 深交所两融直取（深市按 T+1 晚间发布，用于补当日缺口） | 运维·同步 |
| `sync_margin_retry.py` | 两融补数（SZSE via AKShare），补 `margin` 缺失日期 | 运维·同步 |
| `sync_fundflow_to_db.py` | 资金流 / ETF 份额窄范围入库（只同步 `fund_flow_daily` + `etf_share_flow`），避免为补两张表跑全量 `sync_to_v3` | 运维·同步 |
| `sync_to_v3.py` | CSV → DuckDB 增量转换（九张表），含 `_is_valid_valuation()` 脏数据拦截 | 运维·同步 |
| `sync_sqlite_mirror.py` | DuckDB → SQLite 双写镜像与逐表比对，补齐 DuckDB 侧增量 | 运维·镜像 |
| `calc_peg_v3.py` | PEG 计算（K 线 + 估值双表 JOIN，PE 反推 EPS 同比），写 `peg_valuation` + CSV | 运维·计算 |
| `check_sync_full.py` | 数据完整性体检（各表行数 / 最新日期 / checkpoint 状态），不写库 | 运维·核对 |

> 运行时产物（`data/tmp/*.log`、`*.state.json`、`hist_gap_codes.json`）均为可重建中间件，按 PRM 10-30 视为临时文件，不进登记簿。
> 口径例外：`sync_hist_backfill.py` 直写 `valuation` / `capital_flow` 而不落 CSV，是「CSV 为唯一事实来源」的唯一例外，仅用于历史缺口回补；常规增量仍须走 `sync_*_v2.py` → CSV → `sync_to_v3.py`。

### 7.4 正式产出（`data/` 下，可复现重建，不入登记簿但为保留产物）

| 路径 | 内容 |
|---|---|
| `data/_top10_report.txt` | TOP10 综合推荐报告（每次运行覆盖） |
| `data/_top10_report.log` | TOP10 运行日志（每次运行覆盖） |
| `data/_uzi_review/uzi_eval.json` | UZI 本地适配层**最新一次**评估的原始结果（`_uzi_local_eval.py` 每次运行覆盖，按 `{代码: 结果}` 组织） |
| `data/_uzi_review/uzi_eval_{rec_date}.json` | 同一结果的按日归档副本（如 `uzi_eval_2026-12-08.json`），供 `--date` 回看历史期 |
| `data/_uzi_review/uzi_eval_meta.json` | 元数据：`rec_date` / `codes` / `n` / `evaluated` / `failed` / `marked` / `marked_codes` / `mark_rule` / `generated_at`；Dashboard `/api/uzi` 以此判定日期是否匹配 |
| `data/_uzi_review/uzi_eval_report.md` | UZI 横向对比报告（按 `meta.rec_date` 命名标题，含建模失效检测表与位次变化） |
| `data/_uzi_review/uzi_eval_4stocks.json` | 4 只专项标的（600150/002432/000528/300015）UZI 全维度评估原始结果 |
| `data/_uzi_review/uzi_eval_4stocks_report.md` | 4 只专项标的横向对比报告（含名词解释、闸门判定、数据可信度声明） |
| `data/_uzi_review/uzi_eval_7stocks_20261114.json` | 7 只标的（605599/603236/601600/000001/600236/600377/603338）UZI lite 档评估的结构化原始结果：综合分 / 十派共识 / 行情财务 / K 线结构 / 建模摘要 / 风险 / 买点 / 数据缺口 / HTML 报告路径 |
| `data/_uzi_review/uzi_eval_7stocks_20261114_report.md` | 同批 7 只的横向对比报告（总览表 / 十派共识矩阵 / 建模失效检测：LBO 恒为 21.7%、买点为现价×0.85·0.92·0.95 固定折扣、银行 DCF 不适用 / 数据缺口与置信度定级 / 分层结论） |
| `data/_constraint_selfcheck.log` | `_check_constraints.py` 的完整自检输出（规则边界 + 闸门统计 + 淘汰归因 + 终检），PRM 30-20 要求的落盘证据 |

| `data/favorites.json` | Dashboard 收藏夹用户数据（v5.8.0）：`{"version":1,"folders":[{"name","created_at","stocks":[{"code","name","note","added_at"}]}]}`；**唯一写入方为 `dashboard.py` 的 `POST /api/favorites`**（临时文件 + `os.replace` 原子替换，进程内 `_FAV_LOCK` 串行化）；`默认收藏` 恒存在、不可改名/删除；属**用户数据**（非可重建产物），删除即丢失全部收藏与注释 |

| `data/logs/favorites_selfcheck.txt` | 收藏夹接口专项自检输出（GET 全量状态 + 全部动作正反例 + 落盘文件内容），PRM 30-20 要求的落盘证据 |
| `data/logs/result_store_selfcheck.txt` | 结果落库专项自检输出（v5.8.1：`uzi_review` / `stock_recommend_v2` / `recommend_pool` 行数与标的数、代码长度违规数、主键重复数、U / D 标记条数、日期跨度、JSON 明细空值数），PRM 30-20 要求的落盘证据 |
| `data/ipo_list.json` | baostock 上市日期缓存（约 580KB，六列），`find_hist_gap.py` 的输入；由 `fetch_ipo_list.py` 刷新 |
| `data/dividend_history_sync.log` | `scripts/sync_financial_history.py` 的追加式运行日志（候选池规模、补齐进度、写入行数），PRM 30-20 要求的落盘证据 |
| `data/_sync_hot_stocks.log` | `scripts/_sync_hot_stocks.py` 的追加式运行日志（每日期抓取条数、题材频次 Top 15、写入 / 跳过计数） |
| `data/a_stock_peg_screen_{YYYYMMDD}.csv` | `screen_peg_export.py` 的选股结果（按基准日分文件，13 列：代码 / 名称 / 最新价 / PE_TTM / PEG / 消化年数 / 机构覆盖 / 题材标签 / 主力净流入(亿) / 龙虎榜次数 / 解禁预警 / 两融余额(亿) / 股东户数环比%），同基准日重跑覆盖 |
| `data/multi_dim_board_{YYYYMMDD}.txt` | `python -m stockx.multi_dim_recommend` 的多维度并列看板（七条股票维度 + 可转债独立榜 + 跨维度共振 + 「为何不合并」口径说明），按基准日分文件，同基准日重跑覆盖 |
| `data/llm_reports/mdr_board_{YYYY-MM-DD}.txt` | 同上看板的交付副本（带价位评估段落与 Sequoia-X 口径说明），按基准日分文件，同基准日重跑覆盖 |
| `data/llm_reports/mdr_wecom_{YYYY-MM-DD}.md` | `push_board_wecom.py` 实际推送内容的留痕副本（裁剪后的企微 Markdown，段间以 `<!-- 分条 -->` 分隔），PRM 30-20 要求的落盘证据；按基准日分文件，同基准日重跑覆盖 |
| `data/three_logic_screen_{YYYYMMDD}.csv` | `three_logic_screen.py --csv` 的全字段导出（三条逻辑合计，`logic` 列区分 A/B/C；含价格方案 `entry_low/entry_high/stop/target/target2/rr/gap_pct` 与全部筛选指标），按基准日分文件，同基准日重跑覆盖 |
| `data/kline_gap_{YYYY-MM-DD}.txt` | `sync_kline_tx.py` 的 K 线缺口清单（`# target=… count=…` 头 + 每行 `code<TAB>CSV末行日期`）：即「请求成功但腾讯源端未返回目标日」的标的，供 `sync_kline_qt.py` 用报价快照域补齐。按目标日分文件，**仅在有缺口时生成**；补齐后该文件即为当轮排障证据，不必删除 |
| `data/pending_kline/{code}_{YYYYmmdd_HHMMSS}.pending.csv` | **v5.5.13 断点续传暂存层**：`sync_kline_tx.py` 已下载但尚未提交的 K 线（列序同 `a_daily_kline` CSV，带 BOM 表头）。每轮成功提交后**自动删除**；中断时保留，下次运行按文件名时间戳排序、合并去重后一次性提交。**该目录不是垃圾目录** —— 它是断点续传的唯一凭据，不得在任务间隙清理；残留只应出现在「该 code 本轮失败/中断」的情况，看日志 `PENDING LEFT` 行核对 |
| `data/llm_reports/three_logic_board_{YYYY-MM-DD}.md` | `three_logic_screen.py` 的交付副本（市场环境 + 三条逻辑的选股标准 / 命中清单 / 入选理由 / 退出条件 / 风控总则 / 当日结论），按基准日分文件，同基准日重跑覆盖。**含「严格命中数不足时如何处置」的显式说明**（不凑数，降级候选单独标注） |
| `data/llm_reports/sync_repair_{YYYY-MM-DD}.txt` | `scripts/_repair_aux_tables.py` 的运行留痕（四表补齐明细：`hsgt_flow` 增量行数与新浪指数区间、`holder_number` / `lockup_expiry` / `block_trade` 的 API count 与去重后行数、落库与 SQLite 镜像行数）。该脚本原生日志 `data/tmp/_repair_aux_tables.log` 是 **append 累积日志且位于临时区**，按 PRM 30-20 须在每轮结束后归档到本路径、再删除原文件；按日期分文件，同日多次运行覆盖 |
| `data/course_reports/skill_install_{YYYY-MM-DD}.md` | `course-factory/scripts/install_skills.py --apply` 的安装报告（逐个仓库的下载字节数 / 文件数 / 发现 skill 数 / 挂接结果 / 失败原因），按日期分文件，同日重跑覆盖。**为「`.trae/skills` 里这 100 个 skill 分别来自哪个上游仓库」的唯一可追溯凭据**，不得按临时文件清理 |
| `data/course_reports/skill_link_{YYYY-MM-DD}.md` | 同上的 `--link-only` 版报告：记录改 `skill_paths` / `pick` 后重新挂接的结果（`LINK repo dir=… skills=[…] fail=[…]`），用于核对「改清单是否真的生效」 |
| `data/course_reports/review_{topic}_{YYYY-MM-DD}.md` | `course-factory/scripts/review_video.py` 的审核报告（漂移 FAIL/WARN 计数、逐场景时长、无配音场景清单、容器流信息）。缺省路径由脚本 `REPORT_DIR` 决定，可用 `--report` 覆盖；按 `<主题>_<日期>` 分文件，同日同主题重跑覆盖 |
| `data/exports/stockx-dashboard-{YYYY-MM-DD}.zip` | **Dashboard 独立迁移包**（约 0.2 MB）：`dashboard.py` + `dashboard_web/index.html` + 被依赖的 7 个 `stockx` 模块 + `tools/{make_demo_db,selfcheck}.py` + 四份文档 + 演示库。用于在另一台机器上二次开发 —— 解压即有可运行服务，`python tools/selfcheck.py` 9 项自检确认环境就绪。**压缩率约 18:1**（演示库 3.85 MB → 0.22 MB），因 DuckDB 存储本身已是列式压缩。用户取走后即可删除；重新生成方式见 `MIGRATION.md` |

### 7.5 应用层共享模块（根目录，无 `_` 前缀）

| 路径 | 职责 | 归属 |
|---|---|---|
| `v3_reader.py` | v3 应用脚本的唯一只读读取门面：`load_kline` / `load_valuation` / `load_capital_flow` / `load_peg` / `get_distinct_codes` 等语义化函数，全部经 `stockx.db.connect(read_only=True)`，禁止调用方自拼 SQL；被 `stock_recommend_v2.py` / `deep_analyze_top10_v2.py` / `sync_fund_flow_v2.py` 直接 import | 应用层·读取门面 |
| `push_board_wecom.py` | 多维度看板（MDR-1.1）的企微推送出口：读 `data/llm_reports/mdr_board_{date}.txt`，裁掉逐只「推荐原因 / 风险提示」、保留「标的头行 + 完整价位评估行」，按 UTF-8 字节数分段（`WECOM_MAX_BYTES`）且禁止把同一标的拆到两条消息；推送副本落 `data/llm_reports/mdr_wecom_{date}.md`；`--dry-run` 只渲染不发送 | 应用层·输出出口 |
| `three_logic_screen.py` | 三套选股逻辑并列筛选器（A 深度价值 / B 质量成长 / C 短线突破），每条逻辑输出**入场区间 / 止损 / 目标1 / 目标2 / 盈亏比**五件事，而非只给名单：A 用「PE 分位 + 股息率 + ROE」三道兜底、B 用「ROE + 毛利率 + 现金含量」三道兜底、C 以「沪深 300 站上 20 日线」为大盘闸门（闸门关闭即空仓）。阈值全部集中在顶部 `A_*` / `B_*` / `C_*` 常量区；`--logic` 选单条、`--top` 限条数、`--csv` 导出 | 应用层·选股筛选 |

### 7.6 M2 判定模块（`stockx/` 包内，判定只此一份）

| 路径 | 职责 | 归属 |
|---|---|---|
| `stockx/strategy_screens.py` | 趋势跟随 / 红利低估值 / 可转债双低三条策略的判定与优先级加分（SSM 25-20 / 25-30 / 25-70） | M2 策略筛选层 |
| `stockx/value_screens.py` | 价值投资轨道六层判定 + 三档归类 + 三锚价位评估（DCF / PB-ROE 戈登锚 / 5 年 PE 中位数回归并行、交叉校验），SSM 25-73～25-78 | M2 策略筛选层 |
| `stockx/sequoia_screens.py` | Sequoia-X 七条形态/量价策略判定（六条可实现 + 定增公告 fail-closed）、全市场横截面 RPS120 分位、固定分累加封顶，SSM 25-86～25-89 | M2 策略筛选层 |
| `stockx/multi_dim_recommend.py` | 多维度并列推荐看板（MDR-1.1）：七条股票维度 + 可转债独立榜 + 跨维度共振提示 + 价位评估行；只编排不判定、禁止加权合并（SSM 25-80～25-85） | M2 策略筛选层·汇总编排 |

### 7.6.1 推荐池与展示出口（v5.5.14 / v5.8.1）

| 路径 | 职责 | 归属 |
|---|---|---|
| `stockx/recommend_pool.py` | 推荐股票池的生成 / 落库 / 查询：复用 `three_logic_screen` 的 `build_features` + `screen_a/b/c` + `price_plan_a/b/c`（**不复制任何选股阈值**），按 `(symbol, rec_date, logic_code)` 主键 UPSERT 写 `recommend_pool`；`list_dates` / `query_by_date` / `query_by_symbol` 三个只读查询供下游消费；CLI `--date` / `--days` / `--top` / `--apply`（缺省 dry-run） | 应用层·推荐池 |
| `stockx/result_store.py` | 结果落库归档闸门（v5.8.1）：把文件形态产物翻译成表并 UPSERT —— `uzi_rows_from_payload`（UZI JSON → `uzi_review`，主键 `symbol + rec_date`，嵌套明细以 JSON 文本入库）、`v2_rows_from_df`（选股 CSV → `stock_recommend_v2`，主键 `symbol + rank_date`，代码补齐 6 位）；`ensure_table` 幂等建表、`write_*` 主键覆盖、`query_uzi` / `query_v2` 缺省取最新日；CLI `--uzi-json` / `--v2-csv` / `--date` / `--apply`（缺省 dry-run）。**只做形状翻译，不重算任何分数或判定** | 应用层·结果归档 |
| `dashboard.py` | 推荐池 Web Dashboard 后端：标准库 `http.server` 本地只读服务（零新增依赖），仅经 `stockx.db.connect(read_only=True)` 读库，输出 `/api/dates`、`/api/recommendations`、`/api/uzi`、`/api/stock/<symbol>`、`/api/health`、`/api/favorites`（GET 全量状态 / POST 动作）；个股接口组装基础信息 / 估值财务 / K 线 / 资金流 / 技术位预判 / 推荐历史。**不重算选股判定与价位方案**，只做读库与组装；`/api/uzi` **DuckDB 优先**（`_uzi_rows_from_db()` 读 `uzi_review` 并解码 JSON 列重建前端结构），表缺失或该日无数据时**回退** `data/_uzi_review/uzi_eval.json` 与 `uzi_eval_meta.json`；两条路径都不在服务端重算评委分数或共识，**U 标记 `uzi_mark` 由评估层判定后原样透传**；同花顺外链由 `ths_url()` 统一生成并随 `/api/stock/<symbol>` 返回（沪 17 / 深 33 / 北交所走个股页，映射唯一真相源在后端）；收藏夹落 `data/favorites.json`（临时文件 + `os.replace` 原子写、`_FAV_LOCK` 串行化、默认收藏夹恒存在不可改名/删除） | 应用层·展示出口 |
| `dashboard_web/index.html` | Dashboard 前端单页：推荐池表格（按日期 / 关键词 / 逻辑筛选，含 `UZI共识` 与 `U标记` 列）+ 「UZI 66 人评委复核」表（基本面分 / 共识分 / `U标记` / 裁决 / 多中空分布 / 四派共识 / 建模失效 / 最强多头空头）+ 个股弹层（ECharts K 线含 MA 与支撑压力线、大资金流向柱线、价格预判卡片、推荐历史、UZI 三项指标 + U 标记）。UZI 共识与推荐池 `score` **并列展示、禁止加权合并**；`U标记` **只渲染后端 `uzi_mark`，前端不复算阈值，且按行 `rec_date` 与 `meta.rec_date` 对齐（禁止仅按代码匹配）**；外链按钮直接消费后端 `ths_url`（**前端不再自算 marketId**），`window.open` 被拦截时弹提示。K 线图依赖 ECharts CDN，离线时降级为数值表格。v5.8.0 新增收藏夹面板（`#favModal`）：自定义文件夹（新建 / 重命名 / 删除，默认收藏夹锁定）、按文件夹维护股票与注释（保存 / 移动 / 移除）、主表格 ★ 列与个股弹层「★ 收藏」一键加入或移除；读走 `GET /api/favorites`，写统一走 `POST /api/favorites` | 应用层·展示出口 |

### 7.6.2 Dashboard 运行方式与参数

```bash
python dashboard.py                 # 默认 127.0.0.1:8765，启动后浏览器打开 http://127.0.0.1:8765/
python dashboard.py --port 9000     # 端口被占用时换一个；前端同源访问，无需改 HTML
python dashboard.py --host 127.0.0.1 --port 8765   # 显式写法，等价于默认
```

**CLI 参数**

| 参数 | 默认值 | 说明 | 约束 |
|---|---|---|---|
| `--host` | `127.0.0.1` | 监听地址 | **禁止**改 `0.0.0.0`：本服务无鉴权、无并发限流，暴露即公开全库 |
| `--port` | `8765` | 监听端口 | 被占用会报 `Address already in use`，先停旧进程或换端口 |

**HTTP 接口（返回 UTF-8 JSON；失败为 `{"ok": false, "error": "..."}`）。除收藏夹 `POST /api/favorites` 为唯一写入口外，其余接口均为 GET、只读**

| 接口 | 查询参数 | 默认 | 说明 |
|---|---|---|---|
| `/api/health` | — | — | 健康检查，返回 `{"ok": true}` |
| `/api/dates` | — | — | 推荐日期列表，含 `rows_n`（条数）/ `stocks_n`（只数） |
| `/api/recommendations` | `date` / `symbol` / `q` / `limit` | `limit=500` | 三条件可任意组合；`q` 匹配代码 / 名称 / 逻辑关键词 |
| `/api/uzi` | `date` | — | **DuckDB 优先**：读 `uzi_review` 表（`meta.source = "duckdb.uzi_review"`）；表缺失或该日无数据时回退 `data/_uzi_review/uzi_eval.json`（最新别名）与 `uzi_eval_meta.json`（`meta.source = "json"`）；产物缺失或 `date` ≠ meta `rec_date` 时返回 `available: false` 与 `reason`，**不返回错期数据**；每行透出 `uzi_mark` / `uzi_pass` / `uzi_pass_checks` 与 `uzi_dir_mark` / `uzi_dir_pass` / `uzi_dir_checks`，以及两套原始分布 `signal_distribution`（方向票）/ `vote_distribution`（动作票）（**原样透传产物，服务端不复算阈值、不合并口径**；两套标记并列、禁止合并） |
| `/api/stock/<symbol>` | `days` / `flow_days` | `250` / `60` | `days`=K 线交易日数（供 MA60 与近端高低点）、`flow_days`=资金流交易日数；`<symbol>` 必须 6 位数字，否则 400 |

| `/api/favorites` | — | — | 收藏夹全量状态：`folders`（每项含 `name` / `created_at` / `stocks[{code,name,note,added_at}]`）/ `codes`（去重收藏代码）/ `total` / `default_folder`；只读 `data/favorites.json`，文件缺失时返回空结构且默认收藏夹恒存在 |

| `POST /api/favorites` | body = `{"action": "...", ...}` | — | 收藏夹唯一写入口：`add_folder` / `rename_folder` / `delete_folder` / `add_stock` / `update_note` / `move_stock` / `remove_stock` / `unfavorite`；校验失败返回 400（重名文件夹、非 6 位代码、改名/删除默认收藏夹），成功回传与 GET 同构的全量状态 |

**运行约束**

- 改 `dashboard.py`（含 `_THS_*` 常量）**必须重启进程**才生效；改 `index.html` 只需刷新浏览器（每次请求读盘）；
- 同一端口只允许一个实例，重复启动需先停旧进程；
- 无预热，首个 `/api/stock/<symbol>` 请求约 1~3 秒（每请求新建只读连接 + 多表查询），属正常；

- 收藏夹数据 `data/favorites.json` 为**用户数据**（非可重建产物）：备份/迁移须整文件拷贝，删除即丢失全部收藏与注释；

- 收藏夹容量上限集中在 `dashboard.py` 顶部常量区（`_FAV_FOLDER_MAX=20` / `_FAV_NOTE_MAX=200` / `_FAV_NAME_MAX=40`），改阈值只改常量；
- 前端图表依赖 ECharts CDN，离线环境下图表空白但表格与数值仍可用。

**外链映射（`ths_url`）的完整实现范式**——含判定矩阵、五组 23 项验收门禁、全部实测输出、故障隔离表与迁移模板——见 [dashboard_rebuild_guide.md](dashboard_rebuild_guide.md)。改映射前先读该手册 30-20 与 80 两节。


### 7.7 M1 数据层口径约定（`stockx/` 包内）

| 路径 | 职责 | 归属 |
|---|---|---|
| `stockx/units.py` | 跨表单位口径的**唯一真相源**：`CASH_DIV_PER_SHARES = 10.0`（`adj_factors.cash_div` 是「每 10 股派现」，漏除 10 会把股息率放大 10 倍）、`YI = 1e8`（`valuation.total_mv`/`circ_mv` 为亿元，与 `financials_raw.value` 的元混算差 1e8）；提供 `cash_div_to_per_share` / `dividend_yield_pct` / `mv_yi_to_yuan` / `yuan_to_yi` 四个纯函数，入参 None 一律透传（不填 0，PRM 20-30 fail-closed）。**禁止**任何模块再自行硬编码 `/10` 或 `/1e8` | M1 数据层·口径约定 |
### 7.8 课程工厂（`course-factory/`，v5.6.0 新增子系统）

## 7.9 程序化数据更新

见 `data_pipeline.md` 第 3.X 节，使用 `stockx/update_data.py` 进行增量数据更新。关键约束：

- 通过 `stockx/db.py` 的 `get_connection()` 访问 DuckDB，禁止直接 `import duckdb`
- 需要时使用 `--date YYYY-MM-DD` 指定目标交易日，默认使用昨日
- 重要步骤顺序约见见 data_pipeline.md 2 节（第1/2步成对、第7/8/9步顺序）
- 自动设置 `PYTHONIOENCODING=utf-8` 与 `PYTHONUTF8=1` 防止 GBK 编码崩溃


把「一个主题」流水线化成「可发布的讲解视频」。与选股主链路**完全隔离**：不读写 DuckDB / CSV / `data/` 下的行情产物，只消费 `course-factory/` 与 `external/`。

**流水线五段**（每段一个 skill + 一个脚本，任一环节产物落盘可单独重跑）：

```
topic → outline.json → content/*.md → narration.json → timeline.json → scenes/*.html → *.mp4
        course-outline  course-content  course-narration  build_timeline   course-video
```

| 路径 | 职责 | 归属 |
|---|---|---|
| `course-factory/scripts/validate_timeline.py` | 时间轴结构校验器：`CHECKS` 元组驱动 5 类校验（`scenes` 非空 / `scene_id` 唯一 / 时长在 `MIN_SCENE_SEC..MAX_SCENE_SEC` / 相邻场景 `GAP_EPS` 不重叠 / `cum` 单调且与累计和一致）。阈值全部为模块常量（PRM 20-40 集中口径），退出码 0=PASS 1=FAIL | 课程工厂·校验 |
| `course-factory/scripts/build_timeline.py` | 时间轴生成器：逐句 TTS → 逐片 `ffprobe` 取真实时长 → 累加得 `start/end/cum`，再叠加 `SCENE_PAD`。**时长是量出来的，不是估出来的**（`--require-audio` 强制要求音频存在，缺 `ffprobe` 直接失败而非静默降级；无音频时才退化为 `SPEECH_RATE_CJK=4.5` / `LATIN=2.8` 字/秒估算，并在 `manifest.json` 标注 `estimated=true`） | 课程工厂·生成 |
| `course-factory/scripts/review_video.py` | 成片审核器：`_audit_drift`（单场景漂移 >`DRIFT_WARN/FAIL`、累计漂移 >`CUM_DRIFT_FAIL`）、`_audit_scenes`（无配音场景计 WARN）、`_audit_video`（容器/流信息），渲染 Markdown 报告 | 课程工厂·审核 |
| `course-factory/scripts/install_skills.py` | 外部 skill 安装器：`MANIFEST` 21 条（`repo` / `skill_paths` / `pick` / `dir` / `no_link` / `subtree` / `group` / `note`），经 `codeload.github.com` tarball 下载 → `tarfile` 解包到 `external/<dir>` → 在 `.trae/skills/<skill>` 建 **junction**（非 symlink，免管理员权限）。搜索根含 `skills` / `plugins`（后者支持 `plugins/<plugin>/skills/<skill>` 布局）。`subtree` 为「整仓过大时只取某子目录」的备用通道（trees API 列文件 + jsDelivr CDN 逐文件下载、未命中回落 raw）；**本机实测逐文件约 60 s/个，故默认仍走 tarball**。`--list` 干跑、`--apply` 安装、`--keep` 跳过已存在、`--link-only` 只重挂、`--report` 落盘。**`--global` 把实体层与挂接层整体切到 `~/.trae/external` + `~/.trae/skills`（所有项目可见）**，全局目标缺失而项目 `external/<dir>` 已存在时默认「种子复制」（`copytree`，不走网络），要强制重新下载用 `--no-seed` | 课程工厂·安装 |
| `course-factory/templates/scene.{slide,code,terminal,diagram}.html` | 四类场景模板：均带 `data-scene-id`、纯本地字体栈、**零网络资源**（离线可渲染），供 `course-video` skill 填充 | 课程工厂·模板 |
| `course-factory/examples/python-list-comprehension/` | 端到端样例（10 场景 / 32.09 s）：`narration.json` → `timeline.json` → `manifest.json`，另含 `fixtures/bad-timeline.json`（6 类错误各一处，用于验证校验器不漏报） | 课程工厂·样例 |
| `.trae/skills/course-{outline,content,narration,video}/SKILL.md` | 四段流水线的 agent 技能卡（front-matter + Trigger / Instructions / Rules），与上面四个脚本一一对应 | 课程工厂·技能 |
| `external/<owner>__<repo>/` | 第三方视频/教学 skill 仓库落地区（保持上游原样，不改动）。同名仓库用 `owner__repo` 区分，防止 `agent-skills` 类同名仓库互相覆盖 | 课程工厂·外部 |
| `.trae/skills/<skill>/` | 指向 `external/` 的 junction 视图，当前 **161 个 skill**（其中 57 个来自 v5.6.6 新装的 6 个仓库）。删除 junction（`rmdir`）不会影响 `external/` 内的实体 | 课程工厂·外部 |
| `C:\Users\Administrator\.trae\skills\` + `C:\Users\Administrator\.trae\external\` | **全局 skill 目录（v5.6.7 起，项目外资产）**：挂接层 138 个（136 个 junction → 全局 `external/` 下 21 个上游仓库 + 2 个既有实体 `a-stock-data` / `uzi`），实体层 23,696 文件 / 679.2 MB。由 `install_skills.py --apply --keep --global` 生成，供**本机任意项目**调用；与项目内 `.trae/skills` 各自独立（同名 138 个，全局是项目集合的子集）。`crawl4ai` / `firecrawl` / `course-*` 因硬绑定本项目 venv 与产物路径**有意不复制到全局** | 全局工具·外部 |
| `.trae/skills/archify/` | archify 技能本地安装（上游 `tt-a1i/archify` v3.3.3 的 `archify/` 包，Apache-2.0）：自带 JSON-IR 渲染器（`bin/`）、10 类图表 `schemas/`+`examples/`、渐进式 `references/`，`finalize` 串起 validate / deliver / check / browser-check 四道门禁。`SKILL.md` 已按本工程改写：front-matter 补中文触发词（架构图/流程图/时序图/ER图等）、CLI 绝对路径、explainer 仅按需、候选与证据落 `.archify/`、成品落 `docs/diagrams/`。**非 junction**，为独立副本；升级时整目录替换 | 工具·图表 |
| `.trae/skills/apple-diagram/` | Apple 风格极简图表技能卡（本地自建，**非 junction**）：在 archify 之上固化「浅色极简五条原则 / `classic` 预设配方 / 语义→节点类型配色表（含实际 hex）/ 三级文字填法 / Markdown 八种嵌入写法（SVG 响应式·SVG 固定宽·点开看全图·iframe 纯图·iframe 全功能·object·PNG·Obsidian）+ 兼容性矩阵 / iframe 精确高度公式（实测 9/9 零偏差）/ 多图统一字号缩放公式 / 5 条已知坑 / 交付自检清单」，已验证案例指向 `docs/diagrams/src/` | 工具·图表 |
| `.trae/skills/apple-diagram/bin/embed-snippet.mjs` | 读 SVG `viewBox` 后一次性打印 5 种可直接粘贴的 Markdown 嵌入片段（iframe 高度按 `(w-16)*h/w+16` 算好），供上图技能卡调用 | 工具·图表 |
| `.trae/skills/crawl4ai/` | 本地无头浏览器抓取技能卡（本地自建，**非 junction**）：固化 crawl4ai 0.9.6 的环境事实（`.venv` 解释器 / `crwl` CLI / Patchright 浏览器 / `~/.crawl4ai` 缓存）、单页·批量·缓存·反爬·JS 渲染·`fit_markdown` 清洗·CSS 结构化抽取的可复制代码，以及 8 条已知坑（`result.fit_markdown` 已移除、升级后须重跑 `crawl4ai-setup`、缓存致内容陈旧等） | 工具·抓取 |
| `.trae/skills/firecrawl/` | 云端爬虫 API 技能卡（本地自建，**非 junction**）：固化 firecrawl-py 4.60.0 的构造参数与 `scrape/crawl/map/search/batch_scrape/extract` 签名、`Document` 字段、免费层实测边界（无 key 仅 `scrape`/`search` 可用，`crawl`/`map`/`batch_scrape` 抛 `UnauthorizedError`）、异常分流表与降级到 crawl4ai 的分工表 | 工具·抓取 |
| `_smoke_crawl4ai.py` | crawl4ai 冒烟探针：单页 `arun` + `CacheMode.BYPASS`，打印 `success/status_code`、`markdown` 类型与长度、`links`、`metadata`，用于验证浏览器与结果对象可用（用户要求保留，未按 PRM 10-30 清理） | 工具·抓取 |
| `_smoke_firecrawl.py` | firecrawl 冒烟探针：匿名免费层下逐接口试打，区分 `scrape`/`search` 可用与 `crawl`/`map`/`batch_scrape` 的 `UnauthorizedError`（用户要求保留，未按 PRM 10-30 清理） | 工具·抓取 |
| `external/diagram-design/skills/diagram-design/` | 编辑级图表 skill（MIT）：54 类图表（架构 / 流程 / 时序 / ER / 状态机 / 甘特 / 桑基 / Wardley / 鱼骨 / 用户旅程等），输出自包含 HTML + 内联 SVG/PNG，附 `.drawio` / Mermaid / Excalidraw / PlantUML 导入。与本地 `archify` / `apple-diagram` 的分工：本 skill 偏「一次成图、样式重」，archify 偏「JSON-IR 可复现 + 四道门禁」 | 工具·图表 |
| `external/humanizer-zh/` | 中文去 AI 味润色 skill（MIT，SKILL.md 在仓库根）：针对空话 / 重复 / 模板化表达做改写，保留事实、确定程度与作者声音；**只润色不改事实**，不用于 AI 检测器判定 | 工具·文案 |
| `external/impeccable/plugin/skills/impeccable/` | 设计品味与质量门禁 skill（Apache-2.0）：14 条命令（`shape` 先规划 UX/UI、`critique` 启发式评分、`audit` a11y/性能/响应式、`polish`/`bolder`/`quieter`/`distill`/`harden`/`onboard`/`animate` 等），按 Persuade / Operate / Read / Experience 四种表面模式给判断口径；`DESIGN.md` / `PRODUCT.md` 为跨会话的设计上下文载体 | 工具·设计 |
| `external/ui-ux-pro-max-skill/.claude/skills/` | UI/UX 设计库（MIT，7 个 skill：`ui-ux-pro-max` 主技能 + `banner-design` / `brand` / `design` / `design-system` / `slides` / `ui-styling`）：`data/*.csv` 为可离线检索的结构化知识（80 风格 / 194 产品配色 / 74 字体配对 / 141 UX 规范 / 105 图标 / 20 GSAP 预设 / 25 图表类型 / 23 技术栈），入口 `scripts/search.py`（`--domain` 选域、`--design-system` 聚合出配色+字体+反模式） | 工具·设计 |
| `external/finance-skills/plugins/*/skills/` | 金融分析 skill 组（MIT，25 个，按 plugin 分区）：`market-analysis`（估值 DCF/相对/SOTP、财报 preview/recap、一致预期修正、ETF 溢价、期权盈亏、SEPA、相关性、流动性、SaaS 估值压缩、`yfinance-data`）、`data-providers`（`fintel-data` 空头/借券/13F、`finance-sentiment`、`hormuz-strait`、`hyperliquid-reader`、`tradingview-{mcp,reader}`）、`social-readers`（Discord / LinkedIn / Telegram / Twitter / YC / `opencli-reader`）、`startup-tools`（`startup-analysis`）、`ui-tools`（`generative-ui`）。与本地 `a-stock-data`（A 股取数）、`uzi`（A/H/美研报）互补：本组偏美股与跨市场口径 | 工具·金融 |
| `external/baoyu-skills/skills/` | 内容生产 skill 组（MIT，22 个 `baoyu-*`）：长文配图 / 知识漫画 / 封面 / 信息图 / 小红书图卡 / 幻灯片 / 翻译（三档）/ Markdown→HTML（含微信主题与 Mermaid 转 PNG）/ 公众号·微博·X 发布（Chrome CDP）/ 播客与 YouTube 转录总结 / `baoyu-diagram`（`scripts/*.ts` 需 `bun` 或 `npx -y bun`，本机 node v22 + npm 10.9 可用） | 工具·内容 |
| `docs/diagrams/` | archify 成品图表产出目录（按需生成）：`<slug>.html` 交互版（可离线打开）、`<slug>.svg` 文档嵌入版、`src/<slug>.json` 可复现的 workflow 源（`finalize` 的输入）、`<slug>.finalize*.json` / `<slug>.browser-check.json` / `<slug>.delivery.json` 为四道门禁的证据文件。当前成品：`send-dispatch`、`socket-init`、`xdp-receive` | 文档·图表产出 |

> **已知限制**：本机**未安装 `ffprobe`**，因此 `timeline.json` 当前全部为字/秒估算值（`estimated=true`）。
> 安装 ffmpeg 后重跑 `build_timeline.py --require-audio` 与 `review_video.py` 才能获得真实时长的 PASS 结论。
> `ai-presenter-video` 这个 skill 经逐项核对**不在 `anthropics/skills`**（该仓 `skills/` 下 19 项全无 presenter/video 类目），
> 数字人能力由 `101-skills/superpowers` 的 `ai-avatar-video` / `openmontageinc/openmontage` 的 `avatar-video` 覆盖。