# 资金流向数据同步 — 方法、踩坑与解决方案

> 最后更新：2026-11-03

## 一、管道与日常命令

| 管道 | 内容 | 脚本链 | 落库表 |
|------|------|--------|--------|
| 个股资金流 | 五档净流入（超大/大/中/小/主力） | `sync_fund_flow_sina.py` | `fund_flow_daily` + `capital_flow` |
| ETF 份额流 | 日份额变化（申赎方向） | `sync_etf_flow.py` → `sync_fundflow_to_db.py` | `etf_share_flow` |

```bash
# 收盘后依次执行
python sync_fund_flow_sina.py --workers 10   # 全市场 5715 只：抓 72s + 落库 60s
python sync_etf_flow.py                      # 只写 CSV，~3s
python sync_fundflow_to_db.py                # CSV → DuckDB + SQLite 镜像（ETF 必须补这步，见 4.7）
```

```python
# 验证：三个 max(date) 都应等于最近已收盘交易日
from stockx.db import get_connection
con = get_connection()
for t in ("fund_flow_daily", "capital_flow", "etf_share_flow"):
    print(t, con.sql(f"SELECT max(date), count(*) FROM {t}").fetchall())
```

> 盘中运行得到的是**上一交易日**（新浪历史端点收盘前不含当日），不是异常。

## 二、个股资金流（fund_flow）

### 2.1 数据源降级链

```
新浪 MoneyFlow 双端点（当前主力，唯一稳定可用）
  ↓ 东财恢复后
push2.eastmoney.com/api/qt/clist/get                    全市场当日快照（需 Session + 页间 2s）
  ↓
push2his.eastmoney.com/api/qt/stock/fflow/daykline/get  单股历史日线
  ↓
akshare.stock_individual_fund_flow                      底层仍是东财，同域同风控
```

东财 clist 优势：全市场一次分页（~56 页 × 100 条 ≈ 122s），另两条是每股 1 次请求。

### 2.2 新浪端点（主力）

主机 `vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/`，必须带 `Referer: finance.sina.com.cn`。

| 端点 | 参数 | 返回 |
|------|------|------|
| `MoneyFlow.ssi_ssfx_flzjtj` | `daima={pre}{code}` | 四档买入额/卖出额/净额/净占比（当日快照） |
| `MoneyFlow.ssl_qsfx_zjlrqs` | `page=1&num={days}&sort=opendate&asc=0&daima=` | 按日净额、四档净额、净占比、成交额、收盘价 |

- 代码前缀：`92xxx/8xxxxx`→`bj`，`6xxxxx/9xxxxx`→`sh`，其余→`sz`。**北交所误判成 sh/sz 返回空数组**。
- 无频控：10 线程 × 5715 只，0 失败。

| 库列 | 来源 |
|------|------|
| `main_amount` / `main_net_inflow` | `(r0_in-r0_out)+(r1_in-r1_out)`，主力=超大+大 |
| `super_amount` / `super_large_net_inflow` | `r0_in-r0_out` |
| `big_amount` / `large_net_inflow` | `r1_in-r1_out` |
| `mid_amount` / `mid_net_inflow` | `r2_in-r2_out` |
| `sml_amount` / `small_net_inflow` | `r3_in-r3_out` |
| `main_inflow` / `main_outflow` | `r0_in+r1_in` / `r0_out+r1_out`（仅 capital_flow） |
| `*_pct` | 端点自带 `*_ratio`，**已是百分数，勿再 ×100** |
| `date` | `opendate` → `YYYY-MM-DD` |

口径校验：`r0+r1+r2+r3=0`，`super+big=main`。

### 2.3 落盘与转存

```
1) 原始 JSON 原样落盘  data/tmp/fund_flow_sina/<运行日期>/<code>.json（两端点原文，不加工）
2) CSV 追加            data/fund_flow_v3/<code>.csv       date,main_amount,main_pct,super_amount,...
                       data/csv/a_capital_flow/<code>.csv code,date,main_net_inflow,...
3) DuckDB UPSERT       fund_flow_daily + capital_flow（symbol+date 去重）
4) SQLite 镜像         stockx.sqlite_mirror.mirror_rows()
5) 水位                sync_watermark ← source='sina_backup'
```

保留原始 JSON 的意义：解析规则变更后可离线重算，不必重新抓取。

### 2.4 东财 clist 路径（备用）

```python
_CLIST_MARKETS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"  # 沪A+科创+深A+创业板
page_size = 100; page_delay = 2.0s; cooldown_every = 20（额外 5s）
```

CSV 列 `date,main_amount,main_pct,super_amount,super_pct,big_amount,big_pct,mid_amount,mid_pct,sml_amount,sml_pct`
← clist 字段 `f124,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87`。

### 2.5 实测基线

| 交易日 | 目标 | 有数据 | 无数据 | 失败 | 抓取 | 落库 |
|--------|------|--------|--------|------|------|------|
| 2026-10-30 | 5715 | 5574 | 136 | 0 | 126s | — |
| 2026-11-02 | 5715 | 5574 | 136 | 0 | 72s | 60s |

无数据 136 只 = 停牌/退市/无该股；另有 5 只返回更早日期（长期停牌），均属正常。

## 三、ETF 份额流（etf_flow）

- 数据源：`fund_etf_scale_sse`（上交所）、`fund_scale_daily_szse`（深交所），经 AKShare 直连交易所官网，**不受东财封禁影响**。
- **上交所频发 503，实际只有深交所数据回得来**（631 只），深交所稳定。

```bash
python sync_etf_flow.py                    # 最近交易日
python sync_etf_flow.py --date 2026-10-29  # 指定日期
python sync_etf_flow.py --lookback 15      # 深交所回看天数
python sync_etf_flow.py --force            # 忽略水位线
```

- CSV：`data/csv/a_etf_share_flow/etf_share_flow_{yyyymmdd}.csv`。**文件名是运行日期，不是数据日期**；文件内 `date` 列才是交易日，且含回看窗口内全部日期的行。
- 字段：`fund_code,date,share_total,share_change(正=申购),est_net_flow(待接净值),share_unit_verified(份额<1000万份=False),market,fund_name`
- **本脚本只写 CSV，不入库**——必须跑 `sync_fundflow_to_db.py`（见 4.7）。

## 四、踩坑与解决方法

### 4.1 东财 IP 级封禁（最关键）

现象：`RemoteDisconnected('Remote end closed connection without response')`。两个阶段的探测结论：

| 阶段 | 结果 |
|------|------|
| 2026-10 中 | fflow/daykline 全 RST；**clist 仍可通**；pz=2~100 正常；连续请求约 25s 后开始 RST |
| 2026-10-31 | `push2`/`push2his`/`push2delay` **全分片** RemoteDisconnected；`datacenter-web` 正常但无资金流报表 |

- 根因：CDN 对**同 IP 高并发新建连接 + 持续访问 >~25s** 限流，封禁 15-30 分钟；与客户端（Python/curl）无关。
- 解决：
  1. `requests.Session()` 复用 TCP 连接（每次 `requests.get` 新建连接必被封）
  2. 页间延迟 ≥ 2s（0.4s 会触发）
  3. 每 20 页额外冷却 5s
  4. 3 次重试 + 指数退避（3s→6s→放弃）
  5. 已封则等 15-30 分钟，或换 WiFi/热点换 IP
  6. 换风控面：改用新浪双端点（2.2），与东财完全独立，通常立刻可用
- 教训：封禁粒度是**子域级**，不能只测一个端点就判定"部分可用"，须把 `push2`/`push2his`/`push2delay` 全探一遍。

### 4.2 AKShare 资金流返回空

`_fetch_akshare()` 返回空列表，v2 日志"成功: 0 | 无数据: 1"。根因：`stock_individual_fund_flow()` 底层是东财，同域同风控。解决：降级 clist（`sync_fund_flow_v3.py`）或新浪源。

### 4.3 `f124` 是 Unix 秒级时间戳

`f124=1793261494`，用 `str()[:10].replace('-','')` 会解析失败、整表被丢弃。解决：

```python
datetime.fromtimestamp(int(ts)).strftime("%Y%m%d")
```

### 4.4 百分比字段已乘 100

`f184=21.33` 即 21.33%，非 0.2133。解决：直接存原值，下游要小数时自行 ÷100。新浪 `*_ratio` 同理。

### 4.5 终端输出截断

PowerShell 下 stdout 大量日志后停止，但脚本仍在跑、日志文件正常写入。解决：日志同时写文件（`_sync.log`）+ 控制台；排查一律以日志文件为准。

### 4.6 落库阶段静默 ~60s（2026-11-03）

现象：`fetch done` / `date distribution` 后 60s 无新日志，进程 CPU 持续上升，易误判卡死。
原因：`db_upsert()` 的 DuckDB `INSERT OR REPLACE`（5579 行 × 2 表）+ SQLite 镜像（每 500 行一次连接/commit）+ commit checkpoint。
判定：`Get-Process python` 的 CPU 仍在涨就是在落库；完成标志是日志出现 `db upsert: ...` 与 `ALL DONE ...`。

### 4.7 ETF：CSV 已更新、库内仍是旧日期（2026-11-03）

现象：只跑 `sync_etf_flow.py`，CSV 已有 11-02，但 `etf_share_flow.max(date)` 停在 10-29。
根因：职责拆分——抓取脚本只落 CSV，CSV→DuckDB 由 `sync_fundflow_to_db.py` 负责。
解决：补跑 `python sync_fundflow_to_db.py`。该脚本对 `etf_share_flow` 逐行判存在再插入（幂等，可重复跑）；对 `fund_flow_daily` 按 `symbol` 的 `MAX(date)` 增量。

### 4.8 上交所 ETF 503

`fund_etf_scale_sse` 经常超时/返回空。现状：上交所不可靠，主依赖深交所 `fund_scale_daily_szse`。ETF 上交所数据为空属正常，不是故障。

## 五、故障速查

| 现象 | 处理 |
|------|------|
| `sync_fund_flow_v3.py` 0 行 / page=1 失败 | 等 15-30 分钟冷却 → 换 IP → 改跑 `sync_fund_flow_sina.py` |
| 新浪某只股票返回空数组 | 北交所前缀错（`92xxx/8xxxxx` 须用 `bj`），或停牌/无该股 |
| 某只股票 CSV 仍是昨日 | 该股当日未返回（停牌或 page 阻断），次日补 |
| `etf_share_flow` 库内不前进 | 补跑 `sync_fundflow_to_db.py`（4.7） |
| 抓取完没动静 | 正常落库中，看 CPU 是否上涨 + `_sync.log`（4.6） |
| 拉取中途中断 | 直接重跑，按 date 去重自动补缺 |
| 当日数据缺失 | 收盘后（15:00）再跑；盘中只有上一交易日 |

## 六、脚本清单

```
sync_fund_flow_sina.py               主力：新浪双端点全市场（JSON→CSV→DuckDB→SQLite）
sync_fund_flow_v3.py                 东财 clist 全市场单次批拉（解封后可用）
sync_fund_flow_v2.py                 备选：逐股（AKShare + EM 直连）
sync_etf_flow.py                     ETF 份额流 → CSV
sync_fundflow_to_db.py               CSV → DuckDB + SQLite 镜像（ETF/资金流入库，幂等）
sync_cap_latest.py                   东财资金流全量（→ data/csv/a_capital_flow/）
stockx/m1_data/sources/fund_flow.py  资金流源模块（clist/EM直连/AKShare 三级降级）
stockx/m1_data/sources/etf_flow.py   ETF 份额流源模块
```