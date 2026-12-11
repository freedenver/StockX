# StockX 数据管道

> 最后更新：2026-11-17 | 只讲"数据怎么进来、怎么落盘、怎么查"，不含架构分层与版本历史。

## 1. 数据流

```
API 源 ──► CSV 层 (source of truth) ──► sync_to_v3.py ──► DuckDB ──► SQLite 镜像
                                                          └─► calc_peg_v3.py ─► PEG 表
```

- **原始数据先原样落盘**：CSV/JSON 保留在 `data/csv/`、`data/tmp/`，解析规则变更后可离线重算，无需重抓。
- **CSV 是唯一事实来源**，DuckDB 可由 CSV 全量重建。
- 统一入口 `stockx/db.py` 的 `get_connection()`；任何模块不直接 `import duckdb`。表结构细节见 [duckdb_guide.md](duckdb_guide.md)。

## 2. 一键流水线

```bash
python sync_all.py                 # 完整流水线
python sync_all.py --date 2026-11-16   # 指定目标交易日（缺省=昨天且跳过周末）
python sync_all.py --no-peg        # 跳过 PEG 计算
python sync_all.py --with-recommend # 含选股分析
python sync_all.py --kline-only    # 仅同步K线（含缺口补齐两步）
python sync_all.py --csv-only      # 仅 CSV 层，不转 DB
```

执行顺序（`sync_all.py` 的 `STEPS`，v5.5.11 起共 12 步）：

1. **K线增量**（`sync_kline_tx.py YYYY-MM-DD`，腾讯逐只、**前复权**）
2. **K线缺口补齐**（`sync_kline_qt.py YYYY-MM-DD`，报价快照域 `qt.gtimg.cn`）
3. **估值增量**（`sync_valuation_dc.py YYYY-MM-DD`，东财 datacenter 按日分页）
4. **资金流增量**（`sync_fund_flow_sina.py`，新浪 10 线程）
5. ETF 份额流（`sync_etf_flow.py`）
6. **可转债快照**（`sync_cb_bond.py --apply`，直写 `cb_bond_daily`）
7. **K线成交额/换手补齐**（`repair_bars_gap.py --start D --end D`，通达信成交额 + 东财流通市值）
8. CSV→DB（`sync_to_v3.py`）
9. **估值补列**（`sync_valuation_tx.py YYYY-MM-DD`，补 `total_mv/circ_mv/turnover_rate/pct_chg/amplitude`）
10. SQLite 双写校验（`sync_sqlite_mirror.py`）
11. PEG 计算（`calc_peg_v3.py`，可 `--no-peg` 跳过）
12. 选股分析（`stock_recommend_v2.py --skip-fetch`，需 `--with-recommend`）

> **第 7 步必须排在第 8 步之前**：`sync_kline_tx.py` 的 `append_csv` 对新行写
> `"amount": "", "turn": ""`（腾讯日 K 不返回成交额与换手率）。若不先补，
> `sync_to_v3` 会把 NULL 写进 `bars_1d`，而 C2/C6（换手率）与 C7（20 日均成交额）
> 都取自 `bars_1d` —— 实测后果是 4,750 只判「换手率缺失」，候选池从 694 掉到 82。
>
> **第 9 步必须排在第 8 步之后**：`sync_to_v3._flush` 用
> `INSERT OR REPLACE INTO valuation (显式列清单)`，REPLACE 是「删行再插」，
> 未列在清单里的市值五列会被置 NULL。`sync_valuation_dc.py` 只写
> `pe_ttm/pb_mrq/ps_ttm/pcf_ttm` 四列，故必须在其后用腾讯快照补列。
>
> 两条顺序均由 `tests/test_sync_pipeline_guards.py::TestSteps` 锁定。

> **第 1 步与第 2 步必须成对执行**：腾讯 K 线域名的 CDN 可能落后一个交易日，
> 此时 `sync_kline_tx.py` 对相关标的返回「请求成功但无新数据」。第 2 步走**不同域名**
> （报价快照域），可补齐这批缺口。第 1 步会把缺口清单落盘
> `data/kline_gap_{YYYY-MM-DD}.txt` 并打印告警。
>
> **第 1 步的写入是三层结构（v5.5.13，中断可续跑）**：
>
> ```
> 起点 = MAX(DuckDB bars_1d 末行, data/pending_kline/*.pending.csv 末行, 永久CSV末行兜底)
>      → fetch 只补起点之后 → 写 <code>_<YYYYmmdd_HHMMSS>.pending.csv
>      → 合并该 code 全部 pending → 一次落 永久CSV + DuckDB → 删 pending
> ```
>
> - **起点以 DuckDB 为准**：留痕 `skip_already` 的判定不再依赖 CSV 末行 ——
>   实测改造前按 CSV 末行会让 147 只长期停牌股被反复重试，改造后 5,214 只
>   一次 `skip_already`，全市场耗时从数十秒降到 **4 秒**；
> - **中断只留 pending**：下次运行从 pending 末行继续，已拉到的数据不重复请求；
> - **`data/pending_kline/` 不是垃圾目录**：它是断点续传的唯一凭据，
>   **不得**在任务间隙清理（PRM 10-30 的临时文件清理规则不适用该目录）；
> - **DuckDB 写入用 `ON CONFLICT DO UPDATE` + `COALESCE`**，不得用
>   `INSERT OR REPLACE`（会把第 7 步补的 `amount` / `turnover_rate` 刷成 NULL，
>   踩与第 9 步相同的坑）；
> - 三条不变量由 `tests/test_sync_pipeline_guards.py::TestKlineTxPendingInvariants`
>   与 `::TestKlineTxCommitIntegration` 锁定。
>
> **不要换回以下三个脚本**（v5.5.11 已从 STEPS 撤下，原因见各脚本 05 节）：
> `sync_kline_v2.py`（baostock **不复权**，与前复权 CSV 混写不可逆）、
> `sync_valuation_em.py`（逐只 5,700 请求，风控下卡死进程）、
> `sync_fund_flow_v2.py`（0.7 只/秒，且触发 501 连累 v3）。

> `--csv-only` 时跳过 CSV→DB、SQLite 双写与可转债快照三步（后两者直接写 DuckDB，与「不转 DB」语义冲突）。

## 3. 分步命令

### 3.X 程序化更新脚本

已创建 `stockx/update_data.py` 供程序化/定时任务使用。关键特性：

- **编码防崩**：运行时自动设置 `PYTHONIOENCODING=utf-8` 与 `PYTHONUTF8=1`，防止 CHANGELOG v5.6.2 记录的 GBK 崩溃问题
- **增量同步**：每步基于 `(symbol, date)` 预加载 `MAX(date)`，仅写入新数据，避免全表重扫
- **步骤顺序约束**（见 data_pipeline.md 第 2 节）：
  - 第 1 步（K线）与 第 2 步（缺口补齐）必须成对执行（腾讯+qt.gtimg.cn 双域名覆盖 CDN 延迟）
  - 第 7 步（缺口补齐）必须在第 8 步（CSV→DB）之前
  - 第 9 步（估值补列）必须在第 8 步之后
- **并发模型**：所有模块通过 `stockx/db.py` `get_connection()` 访问 DuckDB，单写多读模式
- **速率限制 awareness**：`sync_fund_flow_sina.py` v3 使用 10 线程，出现 501 错误时请减少线程或间隔请求
- **验证**：脚本结束后会验证 DuckDB 数据落盘情况（`bars_1d`, `valuation`, `fund_flow_daily` 计数）

示例用法：

```bash
# 目标日期指定
python update_data.py --date 2026-11-19

# 默认使用昨天（跳过周末）
python update_data.py
```

```python
from update_data import main
main()
```

> **注意**：本脚本遵循 data_pipeline.md 中的步骤顺序约束，勿随意打乱步骤执行顺序。

## 3. 分步命令

```bash
python sync_kline_tx.py 2026-11-16  # 腾讯日K增量（主通道，前复权，[--strict] 缺口即退出码2）
python sync_kline_qt.py 2026-11-16  # 报价快照补当日缺口（换域名，不受同一 CDN 影响）
python sync_valuation_dc.py 2026-11-16  # 东财 datacenter 估值（按日分页，12 请求/日）
python sync_fund_flow_sina.py --workers 10  # 新浪全市场资金流
python sync_lhb_detail.py 2026-11-16 --apply  # 龙虎榜明细（缺省 dry-run，--days N 可回补）
python sync_to_v3.py                # CSV → DuckDB 增量
python calc_peg_v3.py               # PEG 计算
python sync_sqlite_mirror.py        # DuckDB → SQLite 校验/补齐
python sync_cb_bond.py --apply      # 可转债快照 → cb_bond_daily（默认 dry-run）
python check_sync_full.py           # 数据完整性体检（行数/最新日期/checkpoint）
```

`sync_sqlite_mirror.py` 的一致性判据按表分两类（v5.5.15）：

| 类别 | 表 | 判据 | 补齐方式 |
|---|---|---|---|
| 有日期列 | `bars_1d` / `valuation` / `capital_flow` / `fund_flow_daily` / `etf_share_flow` / `peg_valuation` / `stock_recommendation` / `hot_stocks` / `margin` / `hsgt_flow` / `block_trade` / `financials_raw` | 两库 `MAX(日期列)` 相等 | 以 SQLite `MAX` 为起点重放该日及之后 |
| 日期列名非 `date` | `lockup_expiry`（`unlock_date`）/ `profit_forecast`（`retrieved_date`）/ `holder_number`（`report_date`） | 同上 | 同上 |
| 无日期列 | `stock_snapshot`（最新快照语义） | 两库**行数**相等 | 每轮整表重放（`--since` 无效） |

> `DATE_COLUMN_MAP` 里登记的日期列名**必须与 DuckDB 真实列名一致**，否则 `catch_up` 会拼出
> `WHERE "date" >= ...` 触发 Binder Error。v5.5.15 起改为先 `DESCRIBE` 验列再拼 SQL，列不存在时
> 打印告警并降级整表重放（不再静默跳过）。

可转债历史日回补（`sync_cb_bond.py` 三种模式）：

```bash
python sync_cb_bond.py --apply                            # 当日快照（腾讯报价 + 东财元数据）
python sync_cb_bond.py --date 2026-11-03 --apply           # 单日历史回补（通达信盘后包）
python sync_cb_bond.py --backfill --apply                  # 扫描缺失交易日，从最早缺失补到最新
python sync_cb_bond.py --backfill --apply --start 2026-01-01 --max-days 10   # 限批次，断点续跑
```

> `--backfill` 不传 `--start` 时起点取 `cb_bond_daily` 的 `MIN(date)`；要补更早的历史日必须显式给 `--start`。
> 落库走 `INSERT OR REPLACE`（主键 `(symbol, date)`），重跑幂等，可随时中断再续。

备用通道（主源风控期切换）：

```bash
python sync_kline_tdx.py            # 通达信官网盘后包替代腾讯日K
python sync_margin_official.py      # 交易所官方两融（原始文件落 data/tmp/raw_margin/）
python sync_margin_szse.py          # 深交所两融直取
python sync_margin_retry.py         # 两融补数（SZSE via AKShare）
python sync_fund_flow_v3.py         # 东财 clist 全市场单次批拉
python sync_fund_flow_v2.py         # 逐股资金流（AKShare + EM 直连）
python sync_fundflow_to_db.py       # 资金流 CSV/JSON → DuckDB（含 SQLite 镜像）
python sync_etf_flow.py             # ETF 份额流（SSE + SZSE 官方）
```

## 4. 脚本清单

### 根目录（日常）

| 脚本 | 作用 | 落点 |
|------|------|------|
| `sync_all.py` | 一键流水线编排（`--date` 指定目标交易日，`STEPS` 共 12 步） | — |
| `sync_kline_tx.py` | 腾讯日K增量（主通道，**前复权**；写入走 `data/pending_kline/` 暂存层，起点以 `bars_1d` 为准、中断可续跑；缺口落 `data/kline_gap_<date>.txt`，`--strict` 缺口即退出码 2） | `data/csv/a_daily_kline/`、`data/pending_kline/`、`bars_1d` |
| `sync_kline_qt.py` | 报价快照补当日缺口（`qt.gtimg.cn`，与 K 线域不同源，不受同一 CDN 影响） | 同上 |
| `sync_kline_tdx.py` | 通达信盘后包日K（备用） | 同上 |
| `sync_kline_v2.py` | baostock 日K（**不复权，已从 STEPS 撤下**；含复权口径前置拦截，口径冲突 `exit(2)`） | 同上 |
| `sync_valuation_tx.py` | 腾讯估值快照 | `data/csv/a_valuation/` |
| `sync_valuation_dc.py` | 东财 datacenter 估值（按交易日分页，约 12 请求/日；**STEPS 第 3 步**） | 同上 |
| `sync_valuation_em.py` | 东财估值逐只增量（**5,700 请求/日，风控下卡死，已从 STEPS 撤下**） | 同上 |
| `sync_cap_latest.py` | 东财资金流全量 | `data/csv/a_capital_flow/` |
| `sync_fund_flow_sina.py` | 新浪全市场资金流（10 线程） | `data/tmp/fund_flow_sina/<日期>/<code>.json` + CSV + DB |
| `sync_fund_flow_v3.py` | 东财 clist 单次批拉 | `data/fund_flow_v3/` |
| `sync_fund_flow_v2.py` | 逐股资金流（**0.7 只/秒，已从 STEPS 撤下**） | DB |
| `sync_lhb_detail.py` | 龙虎榜明细（东财 `RPT_DAILYBILLBOARD_DETAILSNEW`，按日分页；`seq` 确定性编号保证 REPLACE 幂等；默认 dry-run，`--apply` 落库，`--days N` 回补） | `lhb_detail` |
| `sync_etf_flow.py` | ETF 份额流 | `data/csv/a_etf_share_flow/` |
| `sync_fundflow_to_db.py` | 资金流落库 | `fund_flow_daily` / `etf_share_flow` |
| `sync_margin_official.py` | 交易所官方两融 | `data/tmp/raw_margin/` |
| `sync_margin_szse.py` | 深交所两融直取 | `margin` |
| `sync_margin_retry.py` | 两融补数 | `margin` |
| `sync_to_v3.py` | CSV → DuckDB 增量（含 `_is_valid_valuation()` 脏数据拦截） | `stockx.duckdb` |
| `sync_sqlite_mirror.py` | DuckDB → SQLite 双写 | `stockx_v3.db` |
| `sync_cb_bond.py` | 可转债全量快照：腾讯批量报价（价格 + 报价时间戳）+ 东财 `RPT_BOND_CB_LIST` 元数据（**请求必须带 `quoteColumns` + `quoteType`**，否则转股价/转股价值/溢价率三列为空）；默认 dry-run，`--apply` 落库；历史日走 `--date`（单日回补）或 `--backfill`（扫描缺失交易日补到最新），数据源为通达信盘后包不复权收盘，盘后包失败降级腾讯日线 + `bars_1d` | `cb_bond_daily` |
| `calc_peg_v3.py` | PEG 计算（K线+估值双表 JOIN） | `peg_valuation` + CSV |
| `check_sync_full.py` | 完整性体检 | — |

### `scripts/`（全量/运维，均支持 checkpoint 续传）

| 脚本 | 作用 |
|------|------|
| `sync_all_eastmoney.py` | 东财全量：两融/大宗/股东户数/复权因子/资金流日/概念板块 |
| `sync_all_boards.py` | 概念/行业板块全量 |
| `sync_all_financial.py` | 财务三表全量 |
| `sync_financial_robust.py` | 财务三表生产版（限流 + 断点续传） |
| `sync_all_snapshot.py` | 全市场快照 |
| `_sync_hot_stocks.py` | 同花顺涨停池（含人工涨停原因标签） |
| `_sync_lockup_expiry.py` | 东财解禁（`EM_MIN_INTERVAL` 节流） |
| `_sync_profit_forecast.py` | 同花顺业绩预告 / EPS 一致预期 |
| `_repair_aux_tables.py` | 辅助表修复（block_trade/holder_number/lockup_expiry/hsgt_flow 全量重拉） |
| `import_capital_flow.py` | 资金流历史回填 |
| `import_dividends.py` | 分红历史回填 |
| `sync_financial_history.py` | 红利候选池年报历史补齐（24 个报告期三表，默认 dry-run，`--apply` 落库）；用于支撑近 5 年 ROE 标准差 |
| `backfill_list_date.py` | `securities.list_date` 回填（源：`data/ipo_list.json`，仅补 NULL、只沪深、不改 `updated_at`；默认 dry-run，`--apply` 落库）。用于修复 `read_securities(as_of=...)` 因全表 NULL 恒返回空集 |
| `build_financials_wide.py` | `financials_raw`(EAV) → `financials`(宽表) 派生（利润表 / 现金流量表按 TTM 滚动 12 个月，资产负债类取时点值；经 `write_financials` upsert；默认 dry-run，`--apply` 落库）。用于给依赖宽表的 M2 筛选器供数 |

资金流的源选择、字段映射、封禁排查见 [fund_flow_sync_guide.md](fund_flow_sync_guide.md)。

## 5. 同步步骤 → 目标表

| 同步脚本 | 目标表 |
|---------|--------|
| `sync_kline_tx.py` / `sync_kline_qt.py` / `sync_kline_tdx.py` → `sync_to_v3.py` | `bars_1d` / `bars_1w` |
| `sync_valuation_tx.py` / `sync_valuation_dc.py` / `sync_valuation_em.py` → `sync_to_v3.py` | `valuation` |
| `sync_fund_flow_sina.py` / `sync_fund_flow_v2.py` / `sync_fund_flow_v3.py` | `fund_flow_daily` / `capital_flow` |
| `sync_lhb_detail.py` | `lhb_detail`（唯一写入方；SQLite 镜像侧无对应表，`mirror_dataframe` 会跳过） |
| `sync_etf_flow.py` → `sync_to_v3.py` | `etf_share_flow` |
| `sync_margin_official.py` / `sync_margin_szse.py` / `sync_margin_retry.py` | `margin` |
| `scripts/sync_all_eastmoney.py` | `block_trade` / `holder_number` / `adj_factors` / `fund_flow_daily` / `concept_blocks` |
| `scripts/sync_all_boards.py` | `concept_blocks` |
| `scripts/sync_all_financial.py` / `sync_financial_robust.py` | `financials_raw` |
| `scripts/sync_financial_history.py` | `financials_raw`（仅红利候选池，补 6 年年度报告期） |
| `scripts/build_financials_wide.py` | `financials`（由 `financials_raw` 按 TTM 口径派生，宽表唯一写入方） |
| `scripts/backfill_list_date.py` | `securities.list_date`（只补 NULL，源为 `data/ipo_list.json`） |
| `scripts/sync_all_snapshot.py` | `stock_snapshot` / `securities` |
| `scripts/_sync_hot_stocks.py` | `hot_stocks` |
| `scripts/_sync_lockup_expiry.py` | `lockup_expiry` |
| `scripts/_sync_profit_forecast.py` | `profit_forecast` |
| `scripts/import_dividends.py` | `adj_factors` |
| `calc_peg_v3.py` | `peg_valuation` |
| `sync_cb_bond.py` | `cb_bond_daily`（可转债双低策略输入，快照日默认取腾讯报价时间戳的交易日） |
| 各脚本写入水位 | `sync_watermark`（M8 新鲜度监控用） |

**22 张实表 + 6 个兼容视图的主键、列名、行数、最新日期**见 [duckdb_guide.md](duckdb_guide.md) 第 4 节；旧表名映射见其第 5 节。

## 6. 数据目录

```
data/
├── db/
│   ├── stockx.duckdb            # 主库（实表 + 兼容视图）
│   └── stockx_v3.db             # SQLite 镜像（sync_sqlite_mirror.py 维护）
├── csv/                         # CSV 主存储层（source of truth）
│   ├── a_daily_kline/           #   个股日K线（5,087 文件）
│   ├── a_capital_flow/          #   资金流向（5,648 文件）
│   ├── a_valuation/             #   估值历史
│   ├── a_etf_share_flow/        #   ETF 份额流（按日单文件）
│   ├── a_concept_board/          #   概念板块
│   └── a_peg_valuation.csv      #   PEG 计算结果
├── tmp/
│   ├── fund_flow_sina/          #   新浪资金流原始 JSON（可重下）
│   └── raw_margin/              #   交易所两融原始文件（可重下）
├── fund_flow_v3/                # 东财资金流 CSV 落盘
├── checkpoints/                 # 同步断点（sync_all_eastmoney / _sync_hot_stocks 等）
├── 600595/                      # 单股深挖样例（financials/kline/fund_flow/margin）
├── llm_reports/                 # 遗留 V2 analyzer 的 LLM 报告
├── portfolio/                   # 遗留 V2 portfolio 存储
├── stock_recommend_v2.csv       # 推荐结果
├── roe_cache.json               # ROE 缓存
├── llm_config.json              # 遗留 V2 LLM 配置
└── sync_em_checkpoint.json      # sync_all_eastmoney.py 断点
```

## 7. 选股与输出

```bash
python stock_screener_v3.py --date 2026-10-29 --top 30   # 7维评分筛选（无 LLM）
python top10_recommend.py                                 # TOP10 推荐（接 M1–M8 Pipeline）
python stock_recommend_v2.py                              # 经典7维评分 → data/stock_recommend_v2*.csv
python deep_analyze_top10_v2.py                           # TOP10 逐只深度分析
python export_recommend_csv.py                            # 导出 CSV（价值+动量双风格）
python push_wecom.py                                      # 企业微信推送
python -m stockx.pipeline --as-of 2026-10-29 --top-n 30   # Pipeline CLI
```

### 7.1 推荐股票池与 Web Dashboard（v5.5.14）

```bash
python -m stockx.recommend_pool                      # dry-run：只打印当日推荐池
python -m stockx.recommend_pool --top 10 --apply     # 写入 recommend_pool（同键 UPSERT 覆盖）
python -m stockx.recommend_pool --days 5 --apply     # 回补最近 5 个交易日的推荐池
python -m stockx.recommend_pool --date 2026-11-13 --apply   # 指定推荐日

python dashboard.py                                  # Web Dashboard：http://127.0.0.1:8765/
python dashboard.py --port 9000                      # 换端口（被占用时）
python dashboard.py --host 127.0.0.1 --port 8765     # 显式写法，等价于默认
```

- Dashboard 参数：`--host` 默认 `127.0.0.1`（**禁止**改 `0.0.0.0`，无鉴权）、`--port` 默认 `8765`；
  改 `dashboard.py` 必须重启进程，改 `dashboard_web/index.html` 刷新浏览器即可；
- 接口查询参数：`/api/recommendations` 支持 `date` / `symbol` / `q` / `limit`（默认 500）；
  `/api/uzi` 支持 `date`（与 `uzi_eval_meta.json` 的 `rec_date` 不符时返回 `available:false`）；
  `/api/stock/<symbol>` 支持 `days`（K 线，默认 250）/ `flow_days`（资金流，默认 60）；
- 完整参数表与运行约束见 [architecture.md](architecture.md) 7.6.2；
- 推荐池字段口径与表结构见 [duckdb_guide.md](duckdb_guide.md) 4.7、`SCHEMA.md` 第 26 节；
- 判定与价位方案复用 `three_logic_screen.py`，本模块只记录不判定（阈值改一处即可）；
- Dashboard 除收藏夹 `POST /api/favorites` 外只读：GET 接口共六个（`/api/dates`、`/api/recommendations`、`/api/uzi`、`/api/stock/<symbol>`、`/api/health`、`/api/favorites`）；
- UZI 复核数据更新顺序：先 `python _uzi_local_eval.py --date <推荐日>`（产物落 `data/_uzi_review/`，加 `--apply` 同轮落库），
  再 `python _uzi_report.py` 出横向报告；Dashboard 只读产物、不负责生成；
- 个股页含 K 线（MA + 支撑压力）、大资金流向、价格预判（均线 / 高低点 / ATR / 主力资金的技术位推演）与推荐历史。



### 7.2 Dashboard 收藏夹（v5.8.0）



收藏夹是**用户数据**，落 `data/favorites.json`（`{"version":1,"folders":[{"name","created_at","stocks":[{"code","name","note","added_at"}]}]}`），不写 DuckDB、不影响选股结果。写入只经 `POST /api/favorites`：临时文件 + `os.replace` 原子替换，进程内 `_FAV_LOCK` 串行化，并发写不丢数据；`默认收藏` 恒存在且不可改名/删除（主表格 ★ 一键收藏依赖它）。



```bash

curl -s http://127.0.0.1:8765/api/favorites            # 读全量状态（folders / codes / total / default_folder）

curl -s -X POST http://127.0.0.1:8765/api/favorites -H "Content-Type: application/json" -d '{"action":"add_folder","name":"核心持仓"}'

curl -s -X POST http://127.0.0.1:8765/api/favorites -H "Content-Type: application/json" -d '{"action":"add_stock","folder":"核心持仓","code":"600519","name":"贵州茅台","note":"看 3 年"}'

curl -s -X POST http://127.0.0.1:8765/api/favorites -H "Content-Type: application/json" -d '{"action":"update_note","folder":"核心持仓","code":"600519","note":"改后注释"}'

curl -s -X POST http://127.0.0.1:8765/api/favorites -H "Content-Type: application/json" -d '{"action":"move_stock","folder":"核心持仓","code":"600519","to":"默认收藏"}'

curl -s -X POST http://127.0.0.1:8765/api/favorites -H "Content-Type: application/json" -d '{"action":"unfavorite","code":"600519"}'

```



动作全集：`add_folder` / `rename_folder` / `delete_folder` / `add_stock` / `update_note` / `move_stock` / `remove_stock` / `unfavorite`；失败返回 HTTP 400 + `{"ok":false,"error":"..."}`，成功回传与 GET 同构的全量状态（前端据此整体重绘，不做增量猜测）。



运维口径：同一只股票可在多个文件夹各存一条注释；`remove_stock` 只从指定文件夹移除，`unfavorite` 从全部文件夹移除；备份/迁移收藏夹＝整文件拷贝 `data/favorites.json`（属用户数据，不可由流水线重建）。

### 7.3 结果落库（`stockx.result_store`，v5.8.1）

把文件形态的结果产物翻译成表并 UPSERT；只做形状翻译，不重算分数与判定。缺省 dry-run 只打印行数与日期。

```bash
python -m stockx.result_store                                    # dry-run：自动发现最新产物，只统计
python -m stockx.result_store --uzi-json data/_uzi_review/uzi_eval_2026-12-10.json --apply   # UZI → uzi_review
python -m stockx.result_store --v2-csv data/stock_recommend_v2.csv --apply                  # 选股截面 → stock_recommend_v2
python -m stockx.result_store --v2-csv data/stock_recommend_v2.csv --date 2026-12-10 --apply # 覆盖基准日
python _uzi_local_eval.py --date 2026-12-10 --apply             # 评估 + 落库一步到位
```

| 产物 | 目标表 | 主键 | 日期来源 |
|---|---|---|---|
| `data/_uzi_review/uzi_eval_<日期>.json` | `uzi_review` | `symbol + rec_date` | 文件名日期 / 产物 `rec_date` |
| `data/stock_recommend_v2.csv` | `stock_recommend_v2` | `symbol + rank_date` | CSV 无日期列 → `bars_1d` 最新交易日，`--date` 可覆盖 |

- 嵌套明细（`checks` / `school_scores` / `top_bullish` / `top_bearish` / `model_invalid_flags`）以 JSON 文本入库，不降维；
- 同主键重跑走 `ON CONFLICT DO UPDATE`，行数不膨胀（幂等）；
- 三套体系分表存放：`recommend_pool`（三逻辑推荐池）、`uzi_review`（评委共识）、`stock_recommend_v2`（多因子截面），
  **禁止加权合并成一个总分**；表结构见 `SCHEMA.md` 第 27 / 28 节，Dashboard `/api/uzi` 读库优先；
- 回归门禁：`python -m pytest tests/test_result_store.py -q`。

## 8. 增量与断点口径

- **增量基准**：按 `(symbol, date)` 预加载目标表 `MAX(date)`，逐 CSV 文件过滤，避免逐 symbol 全表扫描（`sync_to_v3.py` 的 `_load_max_dates()`）。
- **批量写入**：pandas `register()` + `INSERT OR IGNORE/REPLACE`，替代逐行 `executemany`。
- **断点续传**：全量脚本把进度写 `data/checkpoints/` 或 `data/sync_em_checkpoint.json`，中断后重跑自动跳过已完成段。
- **脏数据拦截**：`sync_to_v3.py` 的 `_is_valid_valuation()` 拦截 CSV 错列（PE/PB 被写成总市值）。

DuckDB 侧的并发限制、类型严格性、`fetchone()` 陷阱见 [duckdb_guide.md](duckdb_guide.md)。