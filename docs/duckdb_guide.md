# StockX DuckDB 数据库说明

> 版本：v5.0.0 | 更新：2026-10-30 | 引擎：DuckDB 2.0.0 (Python 3.12)
> 主库：`data/db/stockx.duckdb`（约 1.34 GB）

本文档描述 StockX 的存储层结构、使用方式与已知限制。数据层已从 SQLite 全量迁移到 DuckDB，
旧库 `data/db/stockx_v3.db` 仅作迁移参照，**不再写入**。

---

## 1. 为什么用 DuckDB

| 维度 | SQLite（旧） | DuckDB（现） |
|------|-------------|-------------|
| 存储模型 | 行式 | 列式（向量化执行） |
| 全表聚合（如全市场 PE 分位） | 秒级~十秒级 | 亚秒级~秒级 |
| 压缩 | 无 | 有（本库 2.3 GB 源数据 → 1.34 GB） |
| 多进程 | 写锁粗、易损坏 | 单写多读，只读连接可并发 |
| 二级索引 | 需手工建 | 无索引概念，靠 PK + zone map |
| 类型系统 | 弱（全部 TEXT） | 强（DATE / DOUBLE / INTEGER） |

DuckDB 是"分析型"引擎：适合全市场截面扫描、因子计算、回测取数；不适合高频单行写入。

---

## 2. 统一入口：`stockx/db.py`

**铁律：任何模块都不直接 `import duckdb`，只通过 `stockx/db.py` 拿连接。**
这样库路径、只读模式、后续迁移（如换 Parquet 冷存）只改一处。

```python
from stockx.db import get_connection, connect, DB_PATH

# 方式一：显式关闭
conn = get_connection()                       # 读写
rows = conn.execute("SELECT count(*) FROM bars_1d").fetchall()
conn.close()

# 方式二：上下文管理器（推荐）
with connect() as conn:
    df = conn.execute("""
        SELECT symbol, pe_ttm, pb_mrq
        FROM valuation
        WHERE date = (SELECT max(date) FROM valuation)
          AND pe_ttm BETWEEN 0 AND 30
    """).df()

# 方式三：只读（分析脚本推荐，可与其他只读进程并发）
with connect(read_only=True) as conn:
    ...
```

`stockx/db.py` 同时导出了常用表名常量（`TABLE_BARS_1D`、`TABLE_VALUATION` …）和
`COLUMN_MAP = {'code': 'symbol'}`（旧列名 → 新列名）。

---

## 3. 数据流：源 → 本地文件 → 转换 → DuckDB

口径：**网上源是什么，就下载什么落本地；再转换格式入 DuckDB。**
CSV 层是"原始落地层"（可重放、可审计），DuckDB 是"查询层"。

```
外部数据源                本地落地层                     入库脚本                    DuckDB 表
─────────────────────────────────────────────────────────────────────────────────────────────
腾讯 fqkline (qfq)   →  data/csv/a_daily_kline/*.csv  →  sync_kline_tx.py   →  bars_1d
腾讯/周K CSV         →  data/csv/a_weekly_kline/*.csv →  sync_to_v3.py      →  bars_1w
东财/腾讯估值        →  data/csv/a_valuation/*.csv    →  sync_to_v3.py      →  valuation
腾讯 qt.gtimg.cn     →  （直连，无 CSV）               →  sync_valuation_tx.py → valuation（当日快照）
东财资金流           →  data/fund_flow_v3/*.csv       →  sync_fundflow_to_db.py → fund_flow_daily
东财 CSV 资金流      →  data/csv/a_capital_flow/*.csv →  sync_to_v3.py      →  capital_flow
交易所 ETF 份额      →  （直连）                       →  sync_etf_flow.py →  etf_share_flow
东财 margin/大宗/股东户数/分红/板块 → （直连）          →  scripts/sync_all_eastmoney.py → margin / block_trade / holder_number / adj_factors / concept_blocks
新浪+东财 三大报表   →  （直连）                       →  scripts/sync_all_financial.py / sync_financial_robust.py → financials_raw
东财快照             →  （直连）                       →  scripts/sync_all_snapshot.py → securities / stock_snapshot
东财热门榜/解禁/预期 →  （直连）                       →  scripts/_sync_hot_stocks.py / _sync_lockup_expiry.py / _sync_profit_forecast.py → hot_stocks / lockup_expiry / profit_forecast
本地计算             →  —                              →  calc_peg_v3.py →  peg_valuation
腾讯报价+东财转债元数据 → （直连，无 CSV）              →  sync_cb_bond.py →  cb_bond_daily
通达信盘后包（历史日回补） → （直连，无 CSV）             →  sync_cb_bond.py --date / --backfill →  cb_bond_daily
```

一键流水线：`python sync_all.py`（K线 → 估值 → 资金流 → ETF → 可转债快照 → CSV转库 → PEG → 可选选股）。

### 3.1 增量策略

- **行情/估值/资金流**：按 `(symbol, date)` 增量。脚本先预加载目标表每个 symbol 的
  `MAX(date)`，只灌入比它新的行（`sync_to_v3._load_max_dates`），避免逐 symbol 全表扫描。
- **财务/事件类**：`INSERT OR IGNORE`，按主键去重，可重复执行（幂等）。
- **断点续跑**：东财长任务把进度写到 `data/checkpoints/*.json`，中断后重跑自动跳过已完成标的。
- **脏数据拦截**：`valuation` 中 `abs(pe_ttm) > 1e5 且 abs(pb_mrq) > 1e4` 的行判定为脏行
  （历史故障：CSV 尾部把总市值写进了 PE/PB 列），写入前由 `_is_valid_valuation()` 直接丢弃。

---

## 4. 表结构总览

22 张实表，全部声明了主键（无外键约束）。行数为 2026-11-03 实测值（`cb_bond_daily` 为 2026-11-05，覆盖 11-02～11-05 四个交易日）。

> **实时核验（2026-11-09）**：`information_schema.tables` 实查为 23 张 `BASE TABLE` + 6 个 `VIEW`。上表 22 张之外另有 1 张 **0 行遗留宽表 `financials`**（列 `symbol/report_date/roe/net_margin/gross_margin/revenue/net_profit/revenue_growth/eps/bps/debt_ratio/current_ratio`，主键 `(symbol, report_date)`，无任何写入方，已被 `financials_raw` 的 EAV 口径取代），不计入 22 张实表统计。
> **更新（2026-11-13）**：该宽表已不再是 0 行 —— 由 `scripts/build_financials_wide.py` 从 `financials_raw`(EAV) 派生，按 TTM 口径写入 **49,704 行**（核心字段覆盖率 96%–99%），成为宽表的唯一写入方；`financials_raw` 仍是原始事实层，两者不是替代关系而是「事实层 → 派生层」。
> **更新（2026-11-15 · 口径修复）**：TTM 公式原写法 `COALESCE(annual + ytd − same, ytd)` 在「上年同期缺失」时把**累计值**静默留在 TTM 列，`revenue_growth` 再当分母用 → 全市场营收同比中位数被推到 **354% / 117%**（真实约 5%）。已修为：缺项一律 `NULL`，并新增两列 `revenue_growth_ttm`（TTM 同比）与 `flow_basis`（`TTM`/`YTD` 口径标注）；`revenue_growth` 本身改为**恒为累计同比 YTD YoY**（全期可比）。重跑后行数 **49,700**（`--prune` 清掉 4 行孤儿），营收同比中位数回到 **5.30% / 5.43%**。

### 4.1 行情 / 主数据

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `bars_1d` | (symbol, date) | 5,773,186 | A股日K线（前复权）。`volume` 为股数，`amount` 为成交额，`turnover_rate` 为换手率%，`pct_chg` 为涨跌幅% |
| `bars_1w` | (symbol, date) | 1,142,873 | 周K线，`date` 为周结束日 |
| `securities` | (symbol) | 5,715 | 证券主数据：`name/industry/list_date/delist_date/status/market`。`list_date` 由 `scripts/backfill_list_date.py` 从 `data/ipo_list.json` 回填（2026-11-13 已补 5,226 只沪深标的；北交所仍为 NULL，故 `read_securities(as_of=...)` 对 BJ 标的不返回） |
| `stock_snapshot` | (symbol) | 5,579 | 最新交易日快照：收盘、涨跌幅、换手、PE/PB、总市值/流通市值 |
| `adj_factors` | (symbol, ex_date) | 50,424 | 复权因子：`cash_div/share_div_ratio/sg_ratio/adj_factor_pre/adj_factor_post`。**单位**：`cash_div` 是「每 10 股派现（元，税前）」，转股息率须 **÷10÷股价**，统一走 `stockx.units.dividend_yield_pct()` |

```sql
-- 取某只票最近 60 个交易日
SELECT date, close, pct_chg, turnover_rate
FROM bars_1d
WHERE symbol = '600519' AND date >= DATE '2026-08-01'
ORDER BY date DESC LIMIT 60;
```

### 4.2 估值

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `valuation` | (symbol, date) | 6,928,146 | 日频估值：`pe_ttm/pb_mrq/ps_ttm/pcf_ttm/total_mv/circ_mv/turnover_rate/pct_chg/amplitude`。**单位**：`total_mv`/`circ_mv` 是**亿元**，与 `financials_raw.value`（元）混算须走 `stockx.units` |
| `peg_valuation` | (symbol, calc_date) | 5,870 | PEG 快照：`peg/eps_yoy/latest_eps`，由 `calc_peg_v3.py` 计算 |

> `valuation` 的 `total_mv/circ_mv/turnover_rate/pct_chg/amplitude` 由腾讯实时行情
> 每日补写（`sync_valuation_tx.py`），CSV 历史段只有 PE/PB/PS/PCF 四列，其余列为 NULL。

### 4.3 资金面

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `margin` | (symbol, date) | 143,466 | 融资融券：`margin_balance/short_balance/rzmre/rzche/rzrqjyzl` |
| `fund_flow_daily` | (symbol, date) | 16,580 | 主力/超大/大/中/小单净流入金额（元）与占比（%） |
| `capital_flow` | (symbol, date) | 14,414 | 旧版资金流（CSV 导入），列名 `*_net_inflow` |
| `etf_share_flow` | (fund_code, date) | 3,586 | ETF 份额变化：`share_total/share_change/est_net_flow/share_unit_verified` |
| `hsgt_flow` | (date) | 2,780 | 北向资金日线（含沪深300同步指标） |
| `block_trade` | (symbol, trade_date, seq) | 115,341 | 大宗交易 |
| `concept_blocks` | (symbol, concept_type, concept_name) | 109,597 | 个股所属概念/行业板块 |

### 4.4 基本面 / 事件

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `financials_raw` | (symbol, report_date, item_code) | 5,296,469 | 财务报表 EAV：`item_code` 为中文科目名，`value/yoy_change` 为数值与同比 |
| `financials` | (symbol, report_date) | 49,700 | 财务报表宽表（派生层，写入方 `scripts/build_financials_wide.py`）：`roe/net_margin/gross_margin/revenue/net_profit/revenue_growth/eps/bps/debt_ratio/current_ratio/revenue_growth_ttm/flow_basis`；流量科目按 TTM 滚动 12 个月换算（缺项即 NULL，**禁止**静默回退累计值），资产负债类取时点值；`revenue_growth` 为**累计同比 YTD YoY**，`revenue_growth_ttm` 为 TTM 同比，`flow_basis` 标注本行口径 |
| `holder_number` | (symbol, report_date) | 9,898 | 股东户数：`holder_count/change_num/change_ratio/avg_shares` |
| `profit_forecast` | (symbol, retrieved_date, fiscal_year) | 2,048 | 机构一致预期 EPS |
| `lockup_expiry` | (symbol, unlock_date, unlock_type, source) | 31,693 | 限售解禁日历 |
| `hot_stocks` | (symbol, date) | 1,402 | 人气/热门榜：`rank/popularity/topic_tags` |
| `stock_recommendation` | (symbol, rank_date) | 48 | 历史推荐结果（含 `total_score/reasons`） |

### 4.5 元数据

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `sync_watermark` | (data_type, symbol) | 20 | 同步水位线：`last_date/source/rows_written/updated_at`，供 M8 新鲜度监控 |

```sql
SELECT data_type, max(last_date) AS fresh_until, max(updated_at) AS synced_at
FROM sync_watermark GROUP BY 1 ORDER BY 1;
```

### 4.6 可转债

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `cb_bond_daily` | (symbol, date) | 1,241 | 转债日度快照：`price/conv_price/conv_value/premium_pct/double_low/rating/remain_scale_yi`；由 `sync_cb_bond.py` 写入，服务双低榜单。当日走腾讯报价 + 东财元数据，历史日走通达信盘后包不复权收盘（`--date` / `--backfill`） |

```sql
-- 双低值最低的 10 只（已过五条件闸门的由 strategy_screens 单独产出）
SELECT symbol, name, price, premium_pct, double_low, rating, remain_scale_yi
FROM cb_bond_daily WHERE date = (SELECT MAX(date) FROM cb_bond_daily)
ORDER BY double_low LIMIT 10;
```

### 4.7 应用派生表

| 表 | 主键 | 行数 | 说明 |
|----|------|------|------|
| `recommend_pool` | (symbol, rec_date, logic_code) | 70（4 个推荐日 / 39 只标的） | 推荐股票池：推荐日 / 选股逻辑（`logic_code` A/B/C + `logic_text` 口径全文）/ 名称 / 现价 / 买入区间（`entry_low`~`entry_high`）/ 止损 / 目标1 / 目标2 / 盈亏比 / `pe_ttm` / `pe_pct`（0~100 百分数）/ `div_yield` / `roe` / `total_shares`（亿股）/ `eps` / `bps` / `score` / `created_at`。写入方唯一：`python -m stockx.recommend_pool --apply`（判定复用 `three_logic_screen.py`，同主键 UPSERT 覆盖）；读取方：`dashboard.py` 与 `stockx.recommend_pool.query_by_date/query_by_symbol` |
| `uzi_review` | (symbol, rec_date) | 18（2026-12-10 一期） | UZI 66 人评委复核：基本面分 / 共识分 / U 标记（动作口径）/ D 标记（方向口径）/ 方向票与动作票分布 / DCF 与目标价；`checks` / `school_scores` / `top_*` / `model_invalid_flags` 以 JSON 文本列存放。写入方：`python _uzi_local_eval.py --apply` 或 `python -m stockx.result_store --uzi-json <产物> --apply`；读取方：`dashboard.py` 的 `/api/uzi`（库优先、缺表回退 JSON） |
| `stock_recommend_v2` | (symbol, rank_date) | 3,267（2026-12-10 一期） | 多因子全量选股截面：估值 / 盈利 / 动量 / 资金四维分 + `trap_risk` + `composite` + `signal` + `reasons` + `pe_ttm` / `pb_mrq` / `ps_ttm` / `pcf_ttm` + 行情 + 截面 `rank`。写入方：`python -m stockx.result_store --v2-csv data/stock_recommend_v2.csv --apply` |

```sql
-- 某日推荐了哪些股票、各自逻辑
SELECT logic_code, symbol, name, price, entry_low, entry_high, stop_loss, target1, risk_reward
FROM recommend_pool WHERE rec_date = DATE '2026-11-16'
ORDER BY logic_code, score DESC;

-- 某只股票历史被推荐过几次、当时逻辑
SELECT rec_date, logic_code, price, pe_pct, roe FROM recommend_pool
WHERE symbol = '600600' ORDER BY rec_date DESC;

-- 推荐池 × UZI 复核 × 多因子截面联查（三套分数并列，不合并）
SELECT p.symbol, p.name, p.score AS pool_score, u.uzi_consensus, u.uzi_mark, v.composite, v.signal
FROM recommend_pool p
LEFT JOIN uzi_review u ON u.symbol = p.symbol AND u.rec_date = p.rec_date
LEFT JOIN stock_recommend_v2 v ON v.symbol = p.symbol AND v.rank_date = p.rec_date
WHERE p.rec_date = DATE '2026-12-10' ORDER BY p.score DESC;
```

> **口径约束**：`recommend_pool` 只做「记录与查询」，选股阈值与价位算法一律以 `three_logic_screen.py` 为唯一真相源；同 `(symbol, rec_date, logic_code)` 重跑覆盖，不产生重复行。`uzi_review` / `stock_recommend_v2` 同样只搬运产物字段（共识分与标记由评估层判定，落库不重算），主键重跑 UPSERT 覆盖。三张表属应用派生表，不参与 M1 核心 schema 建表流程（均登记在 `schemas.AUX_SCHEMAS`）。**三套评分体系并列存放，禁止加权合并成单一总分。**

---

## 5. 兼容视图（旧表名的桥）

历史脚本按旧表名查询（`daily_kline`、`stock_info`、`code` 列）。为避免改上百个调用点，
DuckDB 内创建了 6 个视图，把新表名/新列名映射回旧契约。视图由
[stockx/m1_data/views.py](../stockx/m1_data/views.py) 的 `ensure_views()` 幂等重建。

| 视图 | 映射到 | 关键列映射 |
|------|--------|-----------|
| `daily_kline` | `bars_1d` | `symbol → code`，`turnover_rate → turn` |
| `weekly_kline` | `bars_1w` | `symbol → code` |
| `daily_valuation` | `valuation` | `symbol → code` |
| `margin_trading` | `margin` | `symbol → code`，`margin_balance → rzye`，`short_balance → rqye` |
| `stock_info` | `securities` | `symbol → code`，派生 `is_st`（名称含 ST 记为 1） |
| `ff_daily` | `fund_flow_daily` | `symbol → code` |

```python
from stockx.m1_data.views import ensure_views
ensure_views()          # 幂等，重建全部视图
```

**注意**：视图是只读的。写数据必须写实表（`bars_1d` 等），写视图会报错。

---

## 6. 常用查询示例

```sql
-- 1) 当日全市场估值分位（PE 升序百分位）
SELECT symbol, pe_ttm,
       percent_rank() OVER (ORDER BY pe_ttm) AS pe_pct
FROM valuation
WHERE date = (SELECT max(date) FROM valuation) AND pe_ttm > 0;

-- 2) 最近 20 日动量 + 当日主力净流入
SELECT b.symbol,
       sum(b.pct_chg) AS ret_20d,
       any_value(f.main_amount) AS main_amt
FROM bars_1d b
LEFT JOIN fund_flow_daily f
       ON f.symbol = b.symbol AND f.date = b.date
WHERE b.date >= (SELECT max(date) FROM bars_1d) - 30
GROUP BY 1
ORDER BY ret_20d DESC
LIMIT 50;

-- 3) 财务科目透视（EAV → 宽表）
SELECT symbol, report_date,
       max(CASE WHEN item_code = '净利润' THEN value END) AS net_profit,
       max(CASE WHEN item_code = '营业收入' THEN value END) AS revenue
FROM financials_raw
WHERE report_date >= DATE '2025-01-01'
GROUP BY 1, 2;

-- 4) 批量写入（pandas → DuckDB，推荐模式）
```

```python
import pandas as pd
from stockx.db import connect

df = pd.DataFrame(rows, columns=[...])
with connect() as conn:
    conn.register('_batch', df)
    conn.execute("INSERT OR REPLACE INTO bars_1d SELECT * FROM _batch")
    conn.unregister('_batch')
```

---

## 7. 限制与注意事项（重要）

### 7.1 并发：单写多读，读写互斥

- **同一时刻只允许一个写连接**。写事务未结束时，其它进程的连接（含 `read_only=True`）
  会被阻塞或抛 `IOException: Could not set lock on file`。
- 因此：**同步任务串行执行**，不要并行跑两个入库脚本；分析脚本用 `read_only=True` 可并发。
- DuckDB 没有 SQLite 的 WAL/journal 调优开关，不要写 `PRAGMA journal_mode` 之类的语句。

### 7.2 Windows 文件句柄

残留的 `python.exe` 进程会持有库文件句柄，表现为"连接卡住不动"或一直等待锁。处理方式：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Select ProcessId, CommandLine
Stop-Process -Id <PID> -Force
# 或一次性清理（确认没有别的 python 任务在跑）
Stop-Process python -Force
```

### 7.3 无二级索引

DuckDB 没有 `CREATE INDEX`，靠主键 + 列存 zone map（min/max 跳过）加速。
实践要求：

- 按 `(symbol, date)` 过滤是高效的；**不要**在循环里逐 symbol 查一次 `MAX(date)`
  （每次都是全表扫描）。正确做法是一次 `GROUP BY symbol` 预加载（见 `sync_to_v3._load_max_dates`）。
- 大表 JOIN 时先按日期裁剪，再 JOIN。

### 7.4 类型严格

- 日期列是 `DATE`，不是 TEXT。比较要用 `DATE '2026-10-30'` 或 `CAST(? AS DATE)`，
  不能拿 `'2026-10-30'` 字符串和 DATE 直接比较（会隐式转换失败或报 Binder Error）。
- 数值列是 `DOUBLE`，CSV 的空串 `""`、`"-"`、`"None"` **必须转成 `None`（NULL）** 再入库，
  否则会抛类型转换错误。入库脚本统一走 `safe_float()`。
- `INSERT OR REPLACE` / `INSERT OR IGNORE` 依赖主键；无主键的表会退化成普通 INSERT（会重复）。

### 7.5 `fetchone()` 的陷阱

```python
# ✗ 错误：fetchone 未消费完结果集，后续 register() 会抛
#   ResourceInUseException: connection has an unfinished result from execute()
n = conn.execute("SELECT count(*) FROM bars_1d").fetchone()[0]
conn.register('_batch', df)

# ✓ 正确：统一用 fetchall() 消费干净
n = conn.execute("SELECT count(*) FROM bars_1d").fetchall()[0][0]
```

### 7.6 无外键、无级联

23 张表都有主键（22 张实表 + 1 张派生宽表 `financials`），但**没有任何外键约束**。`symbol` 与 `securities.symbol` 的关联靠约定，
删除/改名证券不会级联清理行情表，需要手工维护。

### 7.7 DDL 能力有限

- `ALTER TABLE ... ADD COLUMN` 可用（如 `sync_valuation_tx.ensure_columns()` 动态补列）。
- 修改列类型、删除列、重命名列在多数情况下需要重建表（`CREATE TABLE new AS SELECT ...` + 换名）。
- 不支持 SQLite 的 `WITHOUT ROWID`、`VACUUM`、`ATTACH` 到 SQLite（需 `sqlite_scanner` 扩展）。

### 7.8 备份与回滚

- 正确备份：先确保没有写连接，再直接复制文件；或在库内执行
  `COPY FROM DATABASE stockx TO 'backup.duckdb'`（DuckDB 2.0 支持）。
- 旧库 `data/db/stockx_v3.db`（约 2.3 GB）作为**过渡期并行维护的第二存储**长期保留，
  每日同步时与 DuckDB 同时更新（见 7.11）；同时供对账测试 `tests/test_migration_parity.py` 使用。
- `data_manager/` 模块仍用 `data/db/stockx_legacy.db`。

### 7.9 资源占用

默认 `memory_limit = 12.5 GiB`、`threads = 16`（本机配置）。全表 JOIN 大表
（`bars_1d` × `valuation`，千万行级）会占用数 GB 内存；内存紧张时可临时调整：

```sql
SET memory_limit = '4GB';
SET threads = 4;
```

### 7.10 数据口径约定

- **CSV 层是主存储**：DuckDB 不会自愈。CSV 缺某天数据，库里也不会有，需要重跑源同步。
- **目标库允许是源的超集**：CSV 增量补录过历史缺口，因此 `bars_1d` / `fund_flow_daily`
  的行数可能多于旧 SQLite 快照，这属于预期，不是数据错误。
- **周K的 `date` 是周结束日**，可能包含当周尚未走完的聚合数据，做周频回测时需按日期裁剪。
- **`valuation` 脏行口径**：`abs(pe_ttm) > 1e5 且 abs(pb_mrq) > 1e4`。历史脏行已清理，
  同步脚本会拦截新的脏行。

### 7.11 过渡期双写：DuckDB → SQLite 镜像

DuckDB 是唯一主库，`stockx_v3.db` 是同步镜像（可读、可对外提供旧接口）。写入方向固定为
**DuckDB → SQLite**，不存在反向回写。

写入侧脚本统一调用 [sqlite_mirror.py](file:///d:/Python/StockX/stockx/sqlite_mirror.py)，
在 DuckDB 落盘后把同一批行镜像进 SQLite：

```python
from stockx.sqlite_mirror import mirror_rows, mirror_dataframe

# DuckDB 写完立刻镜像（列名用 DuckDB 侧的名字即可，映射表自动改名）
mirror_rows('bars_1d', cols, batch)
mirror_dataframe('valuation', df)
```

映射关系在 `TABLE_MAP` 中维护（DuckDB 表名 → SQLite 表名 + 列改名），核心是
`symbol → code`、`turnover_rate → turn`、`trade_date → date`。

日常校验与补齐（流水线里已作为独立步骤执行）：

```bash
python sync_sqlite_mirror.py                 # 报告 + 自动补齐缺口
python sync_sqlite_mirror.py --report-only   # 只报告不写
python sync_sqlite_mirror.py --tables bars_1d --since 2026-10-28   # 指定表/起点重放
```

`catch_up()` 以 SQLite 各表 `MAX(date)` 为起点，把 DuckDB 该日期及之后的行
`INSERT OR REPLACE` 重放过去，幂等可重复执行；`--since` 用于修正历史上被局部改写的日期。

已知差异与约定：

- `hot_stocks` 在 SQLite 侧只有 `date/code/topic_tags/source` 四列，`reason/rank/popularity`
  无对应列，镜像时自动丢弃，属预期。
- `margin` 在 SQLite 侧缺少 `rzrqjyzl`；`stock_info` 缺少 `status/updated_at`，同样自动丢弃。
- `block_trade` 的旧 SQLite 表曾整列右移（`date` 列实际存股票代码），已按 DuckDB 重建为
  `code/date/seq/volume/amount`。
- `valuation` 的 SQLite 侧历史行数可能略多于 DuckDB（旧库遗留脏行），以 `MAX(date)` 一致为准。

---

## 8. 日常维护流程

```powershell
# 1) 行情落地（腾讯，全市场约 6~10 分钟）
python sync_kline_tx.py              # 默认同步到 T-1 交易日
python sync_kline_tx.py 2026-10-30   # 显式指定目标日期（收盘后可用）

# 2) 当日估值快照（腾讯实时行情，直写 DuckDB）
python sync_valuation_tx.py 2026-10-30

# 3) CSV → DuckDB 增量转换（K线/估值/资金流/周K/PEG）
python sync_to_v3.py

# 3.5) DuckDB → SQLite 双写校验/补齐（过渡期必跑）
python sync_sqlite_mirror.py

# 4) 资金面（东财，长任务，可断点续跑）
python scripts/sync_all_eastmoney.py

# 5) 对账（结构/行数/主键唯一性/脏行，87 项用例）
python -m pytest tests/test_migration_parity.py -q
```

同步完成后建议顺手看一眼新鲜度：

```python
from stockx.db import connect
with connect(read_only=True) as c:
    print(c.execute("SELECT max(date), count(distinct symbol) FROM bars_1d").fetchall())
    print(c.execute("SELECT max(date), count(distinct symbol) FROM valuation").fetchall())
```

---

## 9. 故障速查

| 现象 | 原因 | 处理 |
|------|------|------|
| `Could not set lock on file` | 另一个进程正在写 | 等其结束，或清理残留 python 进程 |
| 连接一直挂起无输出 | 残留进程持锁 | `Get-CimInstance Win32_Process` 定位后 `Stop-Process -Id` |
| `ResourceInUseException` | `fetchone()` 未消费结果 | 改 `fetchall()[0][0]` |
| `Binder Error: Referenced column "symbol" not found` | 该表主键列不是 symbol（如 `hsgt_flow`、`etf_share_flow` 用 `date` / `fund_code`） | 查 `DESCRIBE 表名` 确认列名 |
| 写入报类型转换错误 | CSV 空串/`-` 进了 DOUBLE 列 | 用 `safe_float()` 转 NULL |
| 查询结果日期对不上 | DATE 与字符串比较 | 用 `DATE 'YYYY-MM-DD'` 或 `CAST` |
| 数据比预期少一天 | 脚本默认 T-1（防盘中半日数据） | 收盘后显式传日期参数 |