# StockX v3 Database Schema Documentation

> Generated: 2026-10-26 | Updated: v5.8.1 (2026-12-11) | Database: `data/db/stockx.duckdb` | 26 tables（含应用派生表 `recommend_pool` / `uzi_review` / `stock_recommend_v2`）

## Architecture

### M1-M8 金字塔模块 (v4.0.0)

StockX v4 将策略引擎重构为 8 层金字塔架构，42 个模块文件，65 个测试用例：

| Layer | Module | Key Files | Tests | Status |
|-------|--------|-----------|-------|--------|
| M1 | 数据层 | `as_of_guard.py`, `migrate.py` | 7 | ✅ |
| M2 | 股票池层 | `filters/graham,buffett,lynch,greenblatt,fisher` | — | ✅ |
| M3 | 因子层 | `pipeline.py` (winsorize→fill→std→ind_neut→mcap_neut) | 17 | ✅ |
| M4 | 模型层 | 因子合成/截面打分 (planned) | — | 🔲 |
| M5 | 组合层 | `optimizer.py`, `allocators.py` | 8 | ✅ |
| M6 | 风控层 | `constraints.py` (RiskConstraintEngine) | (内嵌于W3) | ✅ |
| M7 | 验证层 | `overfit.py`, `holdout.py`, `filter_attribution.py` | 14 | ✅ |
| M8 | 可观测性 | `crowding.py`, `audit.py`, `drift.py` | 11 | ✅ |

**核心契约：**

| 契约 | 实现 |
|------|------|
| 第一句话原则 | 每个 .py 文件第一行声明单一职责 |
| 显式契约 | `stockx/contracts.py` Protocol 定义 |
| 注册表驱动 | `registries.py` (DATA_SOURCE/FILTER/FACTOR) |
| as_of 强制 | `as_of_guard.py` 全链路拦截 look-ahead bias |
| M5/M6 边界分离 | M5 生成权重，M6 验证约束，不可行时拒绝 |

### v3 Database Architecture

StockX v3 uses a **star-schema-like 3NF design** with one central dimension table (`stock_info`) and twenty-two fact tables. All fact tables reference `stock_info.code` via foreign key.

The `data_manager/` framework (v3.3.0) adds a multi-source data layer with **easy_tdx(TCP) as primary K-line channel**, local reweighting (adj_factor), source-level rate limiting, and automatic health-based failover.

---

## Dimension Table

### stock_info
Base stock metadata dimension (5,715 stocks).

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | 6-digit stock code (e.g. '000001') |
| name | TEXT | Stock name |
| market | TEXT | Market: 'SH'/'SZ'/'BJ' |
| industry | TEXT | Industry classification (Shenwan Tier-1, 4880/5715 populated via Baidu API) |
| list_date | TEXT | IPO listing date |
| list_status | TEXT | **v3.3.0 NEW**: Trading status: '1'=正常交易, '0'=已退市 (survivorship bias handling) |

```sql
CREATE TABLE stock_info (
    code TEXT PRIMARY KEY, name TEXT, market TEXT,
    industry TEXT, list_date TEXT, list_status TEXT DEFAULT '1'
);
```

---

## Fact Tables

### 1. daily_kline — Daily K-line
**Source:** Tencent API `sync_kline_tx.py` → CSV `a_daily_kline/*.csv` (3998 stocks, 5,757,186 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code (FK → stock_info) |
| date | TEXT | Trade date (YYYY-MM-DD) |
| open | REAL | Open price |
| high | REAL | High price |
| low | REAL | Low price |
| close | REAL | Close price |
| volume | REAL | Volume (shares) |
| amount | REAL | Turnover (CNY) |
| turn | REAL | Turnover rate (%) |
| pct_chg | REAL | Price change (%) |

```sql
CREATE TABLE daily_kline (
    code TEXT NOT NULL, date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL,
    volume REAL, amount REAL, turn REAL, pct_chg REAL,
    PRIMARY KEY (code, date),
    FOREIGN KEY (code) REFERENCES stock_info(code)
);
```

### 2. weekly_kline — Weekly K-line
**Source:** Computed from `daily_kline` SQL aggregation OR CSV `a_weekly_kline/*.csv` (3859 stocks, 1,139,015 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| date | TEXT | Week-end date |
| open | REAL | Weekly open |
| high | REAL | Weekly high |
| low | REAL | Weekly low |
| close | REAL | Weekly close |
| volume | REAL | Weekly volume |
| amount | REAL | Weekly turnover |

```sql
CREATE TABLE weekly_kline (
    code TEXT NOT NULL, date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL,
    volume REAL, amount REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 3. daily_valuation — Daily Valuation
**Source:** CSV `a_valuation/*.csv` (4681 stocks, 6,916,620 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| date | TEXT | Date |
| pe_ttm | REAL | P/E (TTM) |
| pb_mrq | REAL | P/B (MRQ) |
| ps_ttm | REAL | P/S (TTM) |
| pcf_ttm | REAL | P/CF (TTM) |

```sql
CREATE TABLE daily_valuation (
    code TEXT NOT NULL, date TEXT NOT NULL,
    pe_ttm REAL, pb_mrq REAL, ps_ttm REAL, pcf_ttm REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 4. capital_flow — Daily Capital Flow
**Source:** CSV `a_capital_flow/*.csv` (3260 stocks)
**Note:** Eastmoney push2his source blocked for new data. CSV import → DB covers available history.

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | Stock code |
| date | TEXT PK | Date |
| main_net_inflow | REAL | Main force net inflow (主力净流入) |
| main_inflow | REAL | Main force gross inflow (主力流入) |
| main_outflow | REAL | Main force gross outflow (主力流出) |
| small_net_inflow | REAL | Small order net inflow (小单净流入) |
| mid_net_inflow | REAL | Mid order net inflow (中单净流入) |
| large_net_inflow | REAL | Large order net inflow (大单净流入) |
| super_large_net_inflow | REAL | Super-large order net inflow (超大单净流入) |

```sql
CREATE TABLE capital_flow (
    code TEXT NOT NULL, date TEXT NOT NULL,
    main_net_inflow REAL, main_inflow REAL,
    main_outflow REAL, small_net_inflow REAL,
    mid_net_inflow REAL, large_net_inflow REAL,
    super_large_net_inflow REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 5. peg_valuation — PEG Analysis
**Source:** CSV `a_peg_valuation.csv` (2317 stocks, 2,317 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| peg | REAL | PEG ratio (PE/earnings growth) |
| pe_ttm | REAL | P/E (TTM) |
| pb_mrq | REAL | P/B (MRQ) |
| price | REAL | Current price |
| growth_rate | REAL | Estimated earnings growth (%) |
| analysis_date | TEXT | Analysis date |

```sql
CREATE TABLE peg_valuation (
    code TEXT NOT NULL, peg REAL, pe_ttm REAL, pb_mrq REAL,
    price REAL, growth_rate REAL, analysis_date TEXT,
    PRIMARY KEY (code),
    FOREIGN KEY (code) REFERENCES stock_info(code)
);
```

### 6. stock_recommendation — Stock Recommendations
**Source:** CSV `a_stock_recommendations.csv` (48 stocks)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| rank_date | TEXT | Recommendation date |
| name | TEXT | Stock name |
| price | REAL | Current price |
| pe_ttm | REAL | P/E (TTM) |
| pb_mrq | REAL | P/B (MRQ) |
| peg | REAL | PEG ratio |
| growth_rate | REAL | Growth rate (%) |
| main_net_inflow | REAL | Main force net inflow |
| pct_5d | REAL | 5-day change (%) |
| pct_20d | REAL | 20-day change (%) |
| total_score | REAL | Composite score |
| reasons | TEXT | Selection rationale |
| analysis_date | TEXT | Analysis date |

```sql
CREATE TABLE stock_recommendation (
    code TEXT NOT NULL, rank_date TEXT NOT NULL,
    name TEXT, price REAL, pe_ttm REAL, pb_mrq REAL,
    peg REAL, growth_rate REAL, main_net_inflow REAL,
    pct_5d REAL, pct_20d REAL, total_score REAL,
    reasons TEXT, analysis_date TEXT,
    PRIMARY KEY (code, rank_date)
) WITHOUT ROWID;
```

### 7. margin_trading — Margin Trading Data
**Source:** AKShare SSE/SZSE margin API (4118 stocks, 135,453 rows). Formerly Eastmoney datacenter (blocked). SSE stores `short_balance`=融券余量(shares), SZSE stores `short_balance`=融券余额(元).

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| date | TEXT | Trade date |
| rzye | REAL | Margin balance (financing) |
| rqye | REAL | Short selling balance |
| rzmre | REAL | Margin buying amount (当日买入额) |
| rzche | REAL | Margin repayment amount (当日偿还额) |
| rzjyts | REAL | Net financing buy: rzmre - rzche |

```sql
CREATE TABLE margin_trading (
    code TEXT NOT NULL, date TEXT NOT NULL,
    rzye REAL, rqye REAL, rzmre REAL, rzche REAL, rzjyts REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 8. hsgt_flow — Northbound/Southbound Capital Flow (沪深港通)
**Source:** AKShare `stock_hsgt_hist_em()` (2,776 rows, 2014-11-17 ~ 2026-10-27)

| Column | Type | Description |
|--------|------|-------------|
| date | TEXT PK | Trade date (YYYY-MM-DD) |
| net_buy_amount | REAL | 当日成交净买额 (亿元) |
| buy_turnover | REAL | 买入成交额 (亿元) |
| sell_turnover | REAL | 卖出成交额 (亿元) |
| cumulative_net_buy | REAL | 累计净买额 (亿元) |
| daily_inflow | REAL | 当日资金流入 (亿元) |
| balance | REAL | 余额 (亿元) |
| market_value | REAL | 持股市值 (亿元) |
| hs300 | REAL | 沪深300收盘点 |
| hs300_change | REAL | 沪深300涨跌幅 (%) |

```sql
CREATE TABLE hsgt_flow (
    date TEXT PRIMARY KEY,
    net_buy_amount REAL, buy_turnover REAL, sell_turnover REAL,
    cumulative_net_buy REAL, daily_inflow REAL, balance REAL,
    market_value REAL, hs300 REAL, hs300_change REAL
);
```

### 9. block_trade — Block Trade Records
**Source:** 东财datacenter 大宗交易报表 — `scripts/sync_all_eastmoney.py` (115,341 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| trade_date | TEXT | Trade date |
| block_type | TEXT | Type of block trade |
| securities_branch | TEXT | Securities branch |
| buyer_branch | TEXT | Buyer branch |
| seller_branch | TEXT | Seller branch |
| price | REAL | Transaction price |
| volume | REAL | Transaction volume |
| premium | REAL | Premium/discount (%) |

```sql
CREATE TABLE block_trade (
    code TEXT NOT NULL, trade_date TEXT NOT NULL,
    block_type TEXT, securities_branch TEXT,
    buyer_branch TEXT, seller_branch TEXT,
    price REAL, volume REAL, premium REAL,
    PRIMARY KEY (code, trade_date)
) WITHOUT ROWID;
```

### 10. holder_number — Shareholder Count History
**Source:** 东财datacenter 股东户数报表 — `scripts/sync_all_eastmoney.py` (5533 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| date | TEXT | As-of date |
| holder_total_num | REAL | Total shareholder count |
| change_num | REAL | Change in holder count |
| change_ratio | REAL | Change ratio (%) |
| avg_shares | REAL | Average shares per holder |

```sql
CREATE TABLE holder_number (
    code TEXT NOT NULL, date TEXT NOT NULL,
    holder_total_num REAL, change_num REAL, change_ratio REAL, avg_shares REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 11. dividend_history — Dividend History
**Source:** 东财datacenter 分红明细 — `scripts/import_dividends.py` (50,753 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| ex_dividend_date | TEXT | Ex-dividend date |
| dividend_plan | TEXT | Dividend plan description |
| cash_dividend | REAL | Cash dividend per 10 shares |
| stock_dividend | REAL | Stock dividend ratio |
| bonus_share_ratio | REAL | Bonus share ratio (v3.1新增) |
| pay_date | TEXT | Payment date (v3.1新增) |
| record_date | TEXT | Record date |

```sql
CREATE TABLE dividend_history (
    code TEXT NOT NULL, ex_dividend_date TEXT NOT NULL,
    dividend_plan TEXT, cash_dividend REAL,
    stock_dividend REAL, bonus_share_ratio REAL, pay_date TEXT, record_date TEXT,
    PRIMARY KEY (code, ex_dividend_date)
) WITHOUT ROWID;
```

### 12. financial_data — Financial Statement Data
**Source:** sync_financial_robust.py (5577 stocks, 5,296,469 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| report_date | TEXT | Report period date |
| item_code | TEXT | Financial item code (e.g., 'NET_PROFIT') |
| value | REAL | Numeric value |
| yoy_change | REAL | Year-over-year change |

```sql
CREATE TABLE financial_data (
    code TEXT NOT NULL, report_date TEXT NOT NULL,
    item_code TEXT NOT NULL, value REAL, yoy_change REAL,
    PRIMARY KEY (code, report_date, item_code)
) WITHOUT ROWID;
```

### 13. fund_flow_daily — Fund Flow (by order size)
**Source:** Old stockx.db (600 rows)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| date | TEXT | Date |
| main_amount | REAL | Main force net amount |
| main_pct | REAL | Main force net ratio (%) |
| super_amount | REAL | Super-large net amount |
| super_pct | REAL | Super-large net ratio (%) |
| big_amount | REAL | Large net amount |
| big_pct | REAL | Large net ratio (%) |
| mid_amount | REAL | Medium net amount |
| mid_pct | REAL | Mid net ratio (%) |
| sml_amount | REAL | Small net amount |
| sml_pct | REAL | Small net ratio (%) |

```sql
CREATE TABLE fund_flow_daily (
    code TEXT NOT NULL, date TEXT NOT NULL,
    main_amount REAL, main_pct REAL,
    super_amount REAL, super_pct REAL,
    big_amount REAL, big_pct REAL,
    mid_amount REAL, mid_pct REAL,
    sml_amount REAL, sml_pct REAL,
    PRIMARY KEY (code, date)
) WITHOUT ROWID;
```

### 14. fund_flow_minute — Minute-level Fund Flow
**Source:** 东财push2his API — `stockx/m1_data/sources/fund_flow.py`

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| time | TEXT | Minute timestamp (HH:MM) |
| main_amount | REAL | Main force net amount |
| main_pct | REAL | Main force net ratio (%) |
| super_amount | REAL | Super-large net amount |
| super_pct | REAL | Super-large net ratio (%) |
| big_amount | REAL | Large net amount |
| big_pct | REAL | Large net ratio (%) |
| mid_amount | REAL | Medium net amount |
| mid_pct | REAL | Mid net ratio (%) |
| sml_amount | REAL | Small net amount |
| sml_pct | REAL | Small net ratio (%) |

```sql
CREATE TABLE fund_flow_minute (
    code TEXT NOT NULL, time TEXT NOT NULL,
    main_amount REAL, main_pct REAL,
    super_amount REAL, super_pct REAL,
    big_amount REAL, big_pct REAL,
    mid_amount REAL, mid_pct REAL,
    sml_amount REAL, sml_pct REAL,
    PRIMARY KEY (code, time)
) WITHOUT ROWID;
```

### 15. concept_board — Concept Board Dimension
**Source:** 东财datacenter API (via `_sync_em_single.py`)

| Column | Type | Description |
|--------|------|-------------|
| name | TEXT PK | Concept board name |
| type | TEXT | Board type ('concept') |

```sql
CREATE TABLE concept_board (
    name TEXT PRIMARY KEY, type TEXT
);
```

### 16. stock_concept — Stock-Concept Mapping
**Source:** 东财datacenter API (via `_sync_em_single.py`)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| concept_name | TEXT | Concept board name |

```sql
CREATE TABLE stock_concept (
    code TEXT NOT NULL, concept_name TEXT NOT NULL,
    PRIMARY KEY (code, concept_name)
) WITHOUT ROWID;
```

### 17. industry_board — Industry Board Dimension
**Source:** 东财datacenter API (via `_sync_em_single.py`)

| Column | Type | Description |
|--------|------|-------------|
| name | TEXT PK | Industry board name |

```sql
CREATE TABLE industry_board (
    name TEXT PRIMARY KEY
);
```

### 18. stock_industry — Stock-Industry Mapping
**Source:** 东财datacenter API (via `_sync_em_single.py`)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT | Stock code |
| industry_name | TEXT | Industry board name |

```sql
CREATE TABLE stock_industry (
    code TEXT NOT NULL, industry_name TEXT NOT NULL,
    PRIMARY KEY (code, industry_name)
) WITHOUT ROWID;
```

### 19. _sync_checkpoint — Internal Sync Checkpoints
**Source:** auto-created by `sync_to_v3.py`

| Column | Type | Description |
|--------|------|-------------|
| name | TEXT PK | Checkpoint name |
| value | TEXT | JSON-encoded checkpoint data |

```sql
CREATE TABLE _sync_checkpoint (
    name TEXT PRIMARY KEY, value TEXT
);
```

### 20. concept_blocks — Unified Concept/Industry/Region Tags
**Source:** Baidu Stock API `scripts/sync_all_boards.py` (5,424 stocks, 109,597 entries)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | Stock code (FK → stock_info) |
| concept_type | TEXT PK | Type: 'industry'/'concept'/'region' |
| concept_name | TEXT PK | Tag name (e.g. '机械设备','人工智能','广东板块') |
| change_pct | REAL | Concept change ratio (%) from Baidu |
| source | TEXT | Data source: 'baidu_pae' |
| updated_at | TEXT | Last update timestamp |

```sql
CREATE TABLE concept_blocks (
    code TEXT NOT NULL, concept_type TEXT NOT NULL,
    concept_name TEXT NOT NULL, change_pct REAL,
    source TEXT DEFAULT 'baidu_pae',
    updated_at TEXT DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (code, concept_type, concept_name)
) WITHOUT ROWID;
```

### 21. hot_stocks — Hot Stock Signals (热搜/人气榜)
**Source:** 同花顺 (10jqka) — `scripts/_sync_hot_stocks.py`, 每日涨停池含人工编辑涨停原因标签

| Column | Type | Description |
|--------|------|-------------|
| date | TEXT PK | Signal date |
| code | TEXT PK | Stock code |
| topic_tags | TEXT | Topic/Tag keywords |
| source | TEXT | Data source: '10jqka' |

```sql
CREATE TABLE hot_stocks (
    date TEXT NOT NULL, code TEXT NOT NULL,
    topic_tags TEXT, source TEXT DEFAULT '10jqka',
    PRIMARY KEY (date, code)
) WITHOUT ROWID;
```

### 22. lockup_expiry — Lockup/Lockdown Expiry (解禁)
**Source:** 东财datacenter (RPT_LIFT_STAGE) — `scripts/_sync_lockup_expiry.py`, 含防封节流(EM_MIN_INTERVAL)

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | Stock code |
| unlock_date | TEXT PK | Unlock/expiry date |
| unlock_type | TEXT | Type: IPO lockup/private placement/etc. |
| unlock_ratio | REAL | Unlock ratio (%) |
| source | TEXT | Data source: '10jqka' |

```sql
CREATE TABLE lockup_expiry (
    code TEXT NOT NULL, unlock_date TEXT NOT NULL,
    unlock_type TEXT, unlock_ratio REAL,
    source TEXT DEFAULT '10jqka',
    PRIMARY KEY (code, unlock_date)
) WITHOUT ROWID;
```

### 23. profit_forecast — Analyst Consensus Forecast
**Source:** 同花顺 (10jqka) — `scripts/_sync_profit_forecast.py`, EPS一致预期+预测机构数

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | Stock code |
| retrieved_date | TEXT PK | Snapshot date |
| fiscal_year | REAL PK | Fiscal year |
| eps_avg | REAL | Consensus EPS estimate |
| eps_low | REAL | Low-end EPS estimate |
| eps_high | REAL | High-end EPS estimate |
| analysts | INTEGER | Number of analysts covering |
| source | TEXT | Data source: '10jqka' |

```sql
CREATE TABLE profit_forecast (
    code TEXT NOT NULL, retrieved_date TEXT NOT NULL,
    fiscal_year REAL NOT NULL, eps_avg REAL,
    eps_low REAL, eps_high REAL, analysts INTEGER,
    source TEXT DEFAULT '10jqka',
    PRIMARY KEY (code, retrieved_date, fiscal_year)
) WITHOUT ROWID;
```

### 24. a_adj_factor — Adjustment Factor (复权因子) [v3.3.0 NEW]
**Source:** data_manager `easy_tdx` source via pytdx `get_xdxr_info()` (TCP直达，不受反爬)
**Purpose:** 本地复权因子维护，可随时切换前复权/后复权/不复权

| Column | Type | Description |
|--------|------|-------------|
| code | TEXT PK | Stock code |
| ex_date | TEXT PK | Ex-right date (除权除息日, YYYY-MM-DD) |
| cash_div | TEXT | Cash dividend per share (每股现金红利) |
| share_div_ratio | TEXT | Share dividend ratio (送股比例) |
| sg_ratio | TEXT | Rights issue ratio (配股比例) |
| adj_factor_pre | TEXT | Pre-adjustment factor (前复权因子) |
| adj_factor_post | TEXT | Post-adjustment factor (后复权因子) |

```sql
CREATE TABLE a_adj_factor (
    code TEXT NOT NULL, ex_date TEXT NOT NULL,
    cash_div TEXT, share_div_ratio TEXT,
    sg_ratio TEXT, adj_factor_pre TEXT DEFAULT '1.0',
    adj_factor_post TEXT DEFAULT '1.0',
    PRIMARY KEY (code, ex_date)
) WITHOUT ROWID;
```

**复权公式（本地计算）：**
```
前复权: adj_price = raw_price × Π(1 + share_div_ratio/10 + sg_ratio/10) - Σ(cash_div/10 × Π_later)
后复权: adj_price = raw_price × Π(1 + share_div_ratio/10 + sg_ratio/10)
```
复权因子一旦本地化，前复权、后复权、不复权可随时切换做敏感性测试，不需重新请求任何远程数据。

**数据源降级链路：** `easy_tdx(TCP) [唯一主源]` — pytdx 直连通达信，提供原始价格 + 除权除息信息
**更新策略：** 全量历史一次性落盘 + 每日增量（水位线 `last_synced_date`）

---

### 25. cb_bond_daily — Convertible Bond Daily Snapshot [v5.2.7 NEW]
**Source:** 当日快照 — 腾讯 `qt.gtimg.cn` 批量报价（价格 + 报价时间戳）+ 东财 datacenter `RPT_BOND_CB_LIST`（元数据，请求必须带 `quoteColumns` 与 `quoteType`，否则转股价/转股价值/溢价率三列为空）；历史日 — 通达信官网盘后包 `g4day/{yyyymmdd}.zip`（沪深全市场当日**不复权**收盘，转债与正股同源同刻）；同步脚本 `sync_cb_bond.py`（`--date` 单日回补 / `--backfill` 缺失日扫描续跑）
**Purpose:** 可转债双低策略（价格 + 转股溢价率 = 双低值）的唯一输入表

| Column | Type | Description |
|--------|------|-------------|
| symbol | VARCHAR PK | 转债代码（6 位，如 113043） |
| date | DATE PK | 快照日（当日取腾讯报价时间戳的交易日；历史日由 `--date` / `--backfill` 指定） |
| name | VARCHAR | 转债简称 |
| stock_code | VARCHAR | 正股代码 |
| price | DOUBLE | 转债价格（元；当日腾讯优先，缺失回退东财 `CURRENT_BOND_PRICE`；历史日取盘后包不复权收盘） |
| conv_price | DOUBLE | 转股价（元，取东财元数据当前快照） |
| conv_value | DOUBLE | 转股价值 = 100 / 转股价 × 正股价（当日取东财 `TRANSFER_VALUE`，缺失则本地按公式回算；历史日一律本地按公式回算） |
| premium_pct | DOUBLE | 转股溢价率（%）= 转债价格 / 转股价值 − 1，本地自算保证同一时刻自洽 |
| double_low | DOUBLE | 双低值 = price + premium_pct |
| rating | VARCHAR | 债项评级（AAA/AA+/AA/AA-/A+/A/A-…） |
| remain_scale_yi | DOUBLE | 剩余规模（亿元），当前取发行规模 `ACTUAL_ISSUE_SCALE` 作近似值 |

```sql
CREATE TABLE cb_bond_daily (
    symbol VARCHAR NOT NULL, date DATE NOT NULL,
    name VARCHAR, stock_code VARCHAR,
    price DOUBLE, conv_price DOUBLE, conv_value DOUBLE,
    premium_pct DOUBLE, double_low DOUBLE,
    rating VARCHAR, remain_scale_yi DOUBLE,
    PRIMARY KEY (symbol, date)
);
```

**口径约束：** 未上市（无 `LISTING_DATE`）或已退市（有 `DELIST_DATE`）的转债不入表；价格或转股价值缺失即跳过该只（fail-closed，SSM 10-10），不插值、不零填充。

**历史日口径：** 转债价与正股价必须同取**不复权**收盘（前复权价会把分红送股折算到历史价上，与未复权的转股价错配，导致转股价值与溢价率系统性偏差）；盘后包不可用时降级为「正股取 `bars_1d`（前复权）+ 转债取腾讯日线」，输出中标注降级来源。转股价 / 评级 / 剩余规模取东财元数据的**当前**快照，历史上若发生转股价调整（分红送股触发），该日转股价值与溢价率会带偏差 —— 属本口径固有局限，不做伪造修正。

---

### 26. recommend_pool — 推荐股票池 [v5.5.14 NEW]
**Source:** `python -m stockx.recommend_pool --apply`（`stockx/recommend_pool.py`）；判定与价位方案复用 `three_logic_screen.py` 的 `build_features` + `screen_a/b/c` + `price_plan_a/b/c`，本模块只记录不判定。数据源表：`bars_1d`（现价 / 技术位）、`valuation`（PE / PB / 总市值）、`financials`（ROE / EPS / BPS / 负债率）、`adj_factors`（股息率）、`fund_flow_daily`（资金流，供 Dashboard 下钻）
**Purpose:** 沉淀「某日按某条逻辑推荐了哪些股票、价位方案与估值质量如何」，支撑按日期查 / 按股票查 / Web Dashboard 展示与下钻

| Column | Type | Description |
|--------|------|-------------|
| symbol | VARCHAR PK | 股票代码（6 位） |
| rec_date | DATE PK | 推荐日（取 `bars_1d` 最后一个交易日，可用 `--date` 覆盖） |
| logic_code | VARCHAR PK | 选股逻辑代码：A 深度价值 / B 质量成长 / C 短线突破 |
| logic_text | VARCHAR | 该逻辑的完整口径（阈值条件 + 买入与退出思路） |
| name | VARCHAR | 股票名称 |
| price | DOUBLE | 推荐日收盘价（元） |
| entry_low / entry_high | DOUBLE | 买入区间下沿 / 上沿（元） |
| stop_loss | DOUBLE | 止损价（元），恒低于 `entry_low` |
| target1 / target2 | DOUBLE | 目标1 / 目标2（元），恒高于 `entry_high` |
| risk_reward | DOUBLE | 盈亏比 = (target1 − 基准价) / (基准价 − stop_loss)，A/B 以 `entry_high` 为基准、C 以收盘价为基准 |
| pe_ttm | DOUBLE | 滚动市盈率 |
| pe_pct | DOUBLE | 近 3 年 PE 分位，**0~100 百分数**（源字段 `pe_pct3y` 为 0~1 小数，落库前 ×100） |
| div_yield | DOUBLE | 股息率（%），近 365 天 `adj_factors.cash_div` 求和 ÷10 ÷ 收盘价 ×100 |
| roe | DOUBLE | 净资产收益率（%），取最新一期财报（报告期不晚于推荐日） |
| total_shares | DOUBLE | 总股本（**亿股**）= `valuation.total_mv`（亿元）÷ 收盘价 |
| eps | DOUBLE | 每股收益（元），优先取 `financials.eps`，缺失时用 `收盘价 / pe_ttm` 反推 |
| bps | DOUBLE | 每股净资产（元） |
| score | DOUBLE | 该逻辑内的综合评分（排序依据，跨逻辑不可比） |
| created_at | TIMESTAMP | 写入时间 |

```sql
CREATE TABLE recommend_pool (
    symbol VARCHAR NOT NULL, rec_date DATE NOT NULL, logic_code VARCHAR NOT NULL,
    logic_text VARCHAR, name VARCHAR, price DOUBLE,
    entry_low DOUBLE, entry_high DOUBLE, stop_loss DOUBLE,
    target1 DOUBLE, target2 DOUBLE, risk_reward DOUBLE,
    pe_ttm DOUBLE, pe_pct DOUBLE, div_yield DOUBLE, roe DOUBLE,
    total_shares DOUBLE, eps DOUBLE, bps DOUBLE, score DOUBLE,
    created_at TIMESTAMP,
    PRIMARY KEY (symbol, rec_date, logic_code)
);
```

**口径约束：** 主键三元组允许「同一标的同一天因多条逻辑各占一行」；同主键重跑走 `ON CONFLICT DO UPDATE` 覆盖当日结论，不产生重复行。`pe_pct` / `div_yield` / `roe` 统一为百分数，`total_shares` 统一为亿股；价格不变式 `stop_loss < entry_low <= entry_high < target1` 与 `entry_high < target2` 由 `tests/test_recommend_pool.py` 真实库冒烟守护。该表登记在 `schemas.AUX_SCHEMAS`，不参与 M1 核心建表流程。

---

### 27. uzi_review — UZI 66 人评委复核结果 [v5.8.1 NEW]
**Source:** `python _uzi_local_eval.py --date <推荐日> --apply`（`_uzi_local_eval.py` 评估 → `stockx/result_store.py` 落库）；也可单独 `python -m stockx.result_store --uzi-json data/_uzi_review/uzi_eval_<日期>.json --apply`。数据源表：`recommend_pool`（标的清单）、`bars_1d`、`valuation`、`financials`、`fund_flow_daily`
**Purpose:** 把「某推荐日的 UZI 复核产物」从 JSON 文件搬进库，使共识分、两套标记与推荐池可按 `(symbol, rec_date)` 联查，Dashboard `/api/uzi` 优先读本表

| Column | Type | Description |
|--------|------|-------------|
| symbol | VARCHAR PK | 股票代码（6 位） |
| rec_date | DATE PK | 推荐日，与 `recommend_pool.rec_date` 对齐 |
| name / industry | VARCHAR | 名称 / 行业 |
| price / pe_ttm / pb | DOUBLE | 推荐日收盘价 / PE(TTM) / PB |
| market_cap_yi / turnover | DOUBLE | 总市值（亿元）/ 换手率 |
| pe_quantile | VARCHAR | PE 分位展示串（如 `21.1%`），源产物原样保留 |
| pe_5y_median | DOUBLE | 近 5 年 PE 中位数 |
| revenue_ttm_yi / net_profit_ttm_yi | DOUBLE | TTM 营收 / 归母净利（亿元） |
| roe / net_margin / revenue_growth | VARCHAR | ROE / 净利率 / 营收增速展示串 |
| debt_ratio | DOUBLE | 资产负债率（%） |
| stage / rsi / trap_level | VARCHAR | 技术阶段 / RSI 档位 / 杀猪盘风险档位 |
| uzi_fundamental_score | DOUBLE | UZI 基本面维度分 |
| uzi_consensus | DOUBLE | 66 人评委共识分（0~100），**原样搬运，不与 `recommend_pool.score` 合并** |
| uzi_verdict | VARCHAR | 共识结论文案 |
| consensus_valid / consensus_warning | BOOLEAN / VARCHAR | 共识是否有效 / 无效原因 |
| hollow_pct | DOUBLE | 空心化比例 |
| signal_bullish/neutral/bearish/skip | INTEGER | 方向票分布（多 / 中 / 空 / 弃权） |
| vote_strongly_buy/buy/watch/wait/avoid/na/skip | INTEGER | 动作票分布（强买 / 买入 / 关注 / 观望 / 回避 / 不适用 / 弃权） |
| uzi_mark | VARCHAR | **U 标记**（动作口径：共识有效 + 共识≥40 + 买入票>回避票），空串表示未通过 |
| uzi_pass | BOOLEAN | U 标记布尔镜像 |
| uzi_dir_mark | VARCHAR | **D 标记**（方向口径：共识有效 + 共识≥40 + 多头票>空头票），空串表示未通过 |
| uzi_dir_pass | BOOLEAN | D 标记布尔镜像 |
| model_invalid | BOOLEAN | 建模失效（截面 IRR 方差趋近 0 时为真） |
| excluded_investors | INTEGER | 被剔除评委数量（源为列表，落库只存长度） |
| consensus_before_prune | DOUBLE | 剔除评委前的共识分 |
| dcf_intrinsic / dcf_safety_margin_pct / lbo_irr_pct | DOUBLE | DCF 内在价值 / 安全边际 / LBO IRR |
| research_rating / target_price / upside_pct | VARCHAR / DOUBLE / DOUBLE | 研究评级 / 目标价 / 上行空间 |
| uzi_pass_checks / uzi_dir_checks | VARCHAR | U / D 判定逐条检查（JSON 数组文本） |
| school_scores | VARCHAR | 分学派共识（JSON 对象文本） |
| top_bullish / top_bearish | VARCHAR | 最看多 / 最看空投资人（JSON 数组文本，各取前 3） |
| model_invalid_flags | VARCHAR | 失效原因标记（JSON 数组文本） |
| generated_at | TIMESTAMP | 评估生成时间 |

```sql
CREATE TABLE uzi_review (
    symbol VARCHAR NOT NULL, rec_date DATE NOT NULL, name VARCHAR, industry VARCHAR,
    price DOUBLE, pe_ttm DOUBLE, pb DOUBLE, market_cap_yi DOUBLE, turnover DOUBLE,
    pe_quantile VARCHAR, pe_5y_median DOUBLE, revenue_ttm_yi DOUBLE, net_profit_ttm_yi DOUBLE,
    roe VARCHAR, net_margin VARCHAR, debt_ratio DOUBLE, revenue_growth VARCHAR,
    stage VARCHAR, rsi VARCHAR, trap_level VARCHAR,
    uzi_fundamental_score DOUBLE, uzi_consensus DOUBLE, uzi_verdict VARCHAR,
    consensus_valid BOOLEAN, consensus_warning VARCHAR, hollow_pct DOUBLE,
    signal_bullish INTEGER, signal_neutral INTEGER, signal_bearish INTEGER, signal_skip INTEGER,
    vote_strongly_buy INTEGER, vote_buy INTEGER, vote_watch INTEGER, vote_wait INTEGER,
    vote_avoid INTEGER, vote_na INTEGER, vote_skip INTEGER,
    uzi_mark VARCHAR, uzi_pass BOOLEAN, uzi_dir_mark VARCHAR, uzi_dir_pass BOOLEAN,
    model_invalid BOOLEAN, excluded_investors INTEGER, consensus_before_prune DOUBLE,
    dcf_intrinsic DOUBLE, dcf_safety_margin_pct DOUBLE, lbo_irr_pct DOUBLE,
    research_rating VARCHAR, target_price DOUBLE, upside_pct DOUBLE,
    uzi_pass_checks VARCHAR, uzi_dir_checks VARCHAR, school_scores VARCHAR,
    top_bullish VARCHAR, top_bearish VARCHAR, model_invalid_flags VARCHAR,
    generated_at TIMESTAMP,
    PRIMARY KEY (symbol, rec_date)
);
```

**口径约束：** 同一标的同一推荐日仅一行；重跑走 `ON CONFLICT DO UPDATE` 覆盖。嵌套明细（`checks` / `school_scores` / `top_*` / `model_invalid_flags`）以 JSON 文本入库，不降维不丢字段。`uzi_mark` / `uzi_dir_mark` 空值存空串而非 NULL。本表登记在 `schemas.AUX_SCHEMAS`，不参与 M1 核心建表。

---

### 28. stock_recommend_v2 — 多因子全量选股截面 [v5.8.1 NEW]
**Source:** `python stock_recommend_v2.py`（产出 `data/stock_recommend_v2.csv`）→ `python -m stockx.result_store --v2-csv data/stock_recommend_v2.csv --apply`。数据源表：`bars_1d`、`valuation`、`financials`、`fund_flow_daily`
**Purpose:** 把全市场多因子评分截面（数千行）落库，支持按基准日查、按综合分排序、与推荐池 / UZI 复核按股票联查

| Column | Type | Description |
|--------|------|-------------|
| symbol | VARCHAR PK | 股票代码（6 位，CSV 内代码统一补齐） |
| rank_date | DATE PK | 基准日（CSV 无日期列，取 `bars_1d` 最新交易日，可用 `--date` 覆盖） |
| code_full | VARCHAR | 带市场后缀代码（如 `600989.SH`） |
| value_score / profit_score / momentum_score / capital_score | DOUBLE | 估值 / 盈利 / 动量 / 资金四维分 |
| trap_risk | DOUBLE | 杀猪盘安全分（<50 触发高风险警示） |
| composite | DOUBLE | 综合分（截面排序依据） |
| signal | VARCHAR | 信号档位（如 `strong_bullish`） |
| reasons | VARCHAR | 评分理由串 |
| pe_ttm / pb_mrq / ps_ttm / pcf_ttm | DOUBLE | 四类估值指标 |
| close / pct_chg / amount | DOUBLE | 收盘价 / 涨跌幅 / 成交额 |
| rank | INTEGER | 截面排名（综合分降序） |
| generated_at | TIMESTAMP | 落库时间 |

```sql
CREATE TABLE stock_recommend_v2 (
    symbol VARCHAR NOT NULL, rank_date DATE NOT NULL, code_full VARCHAR,
    value_score DOUBLE, profit_score DOUBLE, momentum_score DOUBLE, capital_score DOUBLE,
    trap_risk DOUBLE, composite DOUBLE, signal VARCHAR, reasons VARCHAR,
    pe_ttm DOUBLE, pb_mrq DOUBLE, ps_ttm DOUBLE, pcf_ttm DOUBLE,
    close DOUBLE, pct_chg DOUBLE, amount DOUBLE, rank INTEGER,
    generated_at TIMESTAMP,
    PRIMARY KEY (symbol, rank_date)
);
```

**口径约束：** 同一标的同一基准日仅一行；全量重跑走 `ON CONFLICT DO UPDATE` 覆盖，行数不膨胀。本表是「多因子截面」，与 `recommend_pool`（三逻辑推荐池）、`uzi_review`（评委共识）是三套独立体系，**禁止把三者的分数加权成一个总分**。本表登记在 `schemas.AUX_SCHEMAS`。

---

## Current Statistics

| Table | Rows | Distinct Stocks | Description |
|-------|------|-----------------|-------------|
| stock_info | 5,715 | 5,715 | Stock dimension (4880 with industry) |
| daily_kline | 5,807,993 | 5,714 | Daily OHLCV (Tencent API, 2015-2026) |
| weekly_kline | 1,139,015 | 3,859 | Weekly OHLCV (DB-computed) |
| daily_valuation | 6,916,620 | 4,681 | Daily P/E, P/B, P/S, P/CF |
| capital_flow | 3,261 | 3,260 | Daily capital flows (东财push2his被封,仅存量) |
| peg_valuation | 2,317 | 2,317 | PEG analysis |
| stock_recommendation | 48 | 48 | Recommended stocks |
| margin_trading | 135,453 | 4,118 | Margin/Short balances (AKShare SSE/SZSE) |
| hsgt_flow | 2,776 | — | Northbound capital flow (沪深港通) |
| block_trade | 115,341 | — | Block trade records |
| holder_number | 5,533 | 5,533 | Shareholder count |
| dividend_history | 50,753 | 50,753 | Dividend records |
| financial_data | 5,296,469 | 5,577 | Financial statements |
| fund_flow_daily | 600 | 6 | Fund flow by order size |
| fund_flow_minute | 0 | 0 | Minute-level fund flow |
| concept_board | 0 | — | Concept board dimension |
| stock_concept | 0 | — | Stock-concept mapping |
| industry_board | 0 | — | Industry board dimension |
| stock_industry | 0 | — | Stock-industry mapping |
| concept_blocks | 109,597 | 5,424 | Unified tags: industry/concept/region (Baidu API) |
| hot_stocks | 59 | 59 | Hot stock signals (10jqka, synced 2026-10-26) |
| lockup_expiry | 17 | 4 | Lockup expiry calendar (eastmoney datacenter) |
| profit_forecast | 15 | 5 | Analyst EPS consensus (10jqka, synced 2026-10-28) |
| a_adj_factor | — | — | Adjustment factors (easy_tdx get_xdxr_info, v3.3.0 planned) |
| cb_bond_daily | 1,241 | 1,241 | 可转债日度快照（2026-11-02～11-05 四个交易日，当日腾讯报价 + 东财元数据，历史日通达信盘后包不复权） |
| recommend_pool | 70 | 39 | 推荐股票池（v5.5.14，4 个推荐日，同主键 UPSERT） |
| uzi_review | 18 | 18 | UZI 66 人评委复核（v5.8.1，2026-12-10 一期，U 标记 2 只） |
| stock_recommend_v2 | 3,267 | 3,267 | 多因子全量选股截面（v5.8.1，2026-12-10 一期） |
| **TOTAL** | **19,589,342** | | |

---

## Query Examples

```sql
-- Get latest stock recommendations with valuation context
SELECT r.code, r.name, r.total_score, r.pe_ttm, v.pb_mrq
FROM stock_recommendation r
JOIN daily_valuation v ON r.code = v.code AND r.rank_date = v.date
ORDER BY r.total_score DESC;

-- Find undervalued stocks (PE < 15, PB < 1.5)
SELECT pi.code, pi.name, v.pe_ttm, v.pb_mrq, peg.peg
FROM stock_info pi
JOIN (SELECT code, pe_ttm, pb_mrq FROM daily_valuation GROUP BY code HAVING MAX(date)) v ON pi.code = v.code
LEFT JOIN peg_valuation peg ON pi.code = peg.code
WHERE v.pe_ttm > 0 AND v.pe_ttm < 15 AND v.pb_mrq < 1.5
ORDER BY v.pe_ttm;

-- Latest margin trading balance
SELECT code, date, rzye/100000000 AS balance_yi FROM margin_trading
WHERE date = (SELECT MAX(date) FROM margin_trading)
ORDER BY rzye DESC LIMIT 20;

-- Financial data for specific items across companies
SELECT code, report_date, value FROM financial_data
WHERE item_code = 'NET_PROFIT' AND report_date LIKE '2024%'
ORDER BY value DESC LIMIT 20;

-- [v3.3.0] Find adjustment factors for a stock (local reweighting)
SELECT code, ex_date, cash_div, share_div_ratio, sg_ratio
FROM a_adj_factor
WHERE code = '000001'
ORDER BY ex_date DESC;

-- [v3.3.0] Survivorship-bias-free stock list (exclude delisted)
SELECT code, name, market, industry FROM stock_info
WHERE list_status = '1'  -- 仅正常交易
ORDER BY code;

-- [v3.3.0] Historical delisted stocks for backtest completeness
SELECT code, name, list_date, delist_date FROM stock_info
WHERE list_status = '0'
ORDER BY delist_date DESC;
```

## Indexes

All tables use `WITHOUT ROWID` clause with composite primary keys. The PK structure serves as the primary index:
- `(code, date)` for time-series tables
- `(code, report_date, item_code)` for financial data
- `(code)` for stock_info and peg_valuation

## Data Pipeline

```
sync_all.py (一键全自动流水线)
    │
    ├── sync_kline_tx.py ──────→ CSV a_daily_kline/ (Tencent API, 无IP限流)
    ├── sync_valuation_em.py ──→ CSV a_valuation/
    ├── sync_cap_latest.py ───→ CSV a_capital_flow/ (东财push2his被封, 备Tushare)
    │         │
    │   sync_to_v3.py (v3.1: 按日期增量 d > MAX(date))
    │         │
    │         ▼
    │   stockx_v3.db ← AKShare (融资融券SSE/SZSE / 沪深港通hsgt_flow)
    │               ← scripts/sync_all_eastmoney.py (大宗/股东户数/复权因子/资金流日/概念板块)
    │         │
    │   weekly_kline ← daily_kline SQL聚合 (MON-FRI → 周五date)
    │         │
    │   calc_peg_v3.py → peg_valuation表 + CSV
    │         │
    └── v3_reader.py (统一读取层) → 所有分析程序
```