# Dashboard 复刻手册（DBG-1.0）

> 体例：金字塔原理（结论先行、逐层支撑）+ 飞机维修手册 AMM（章节编号、条目可引用）。
> 读者：任何需要**从零复刻本功能**的接手者，人或 AI。只读本文件即可开工，无需回溯对话历史。
> 覆盖范围：`dashboard.py`（后端只读服务）、`dashboard_web/index.html`（前端单页）、
> `tests/test_dashboard_ths_link.py`（回归门禁）、三份配套文档的留痕与登记。
> 强制等级：`必须` / `禁止` = 硬约束；`应` / `宜` = 推荐，偏离需在交付说明标注理由。

---

## 00 结论先行（只读这一段也能开工）

### 00-10 这个东西是什么

一个**本地只读的选股结果看板**：后端用标准库 `http.server` 起一个零依赖 HTTP 服务，只经
`read_only=True` 的连接读 DuckDB，把「当日推荐池」与「个股明细」组装成 JSON；前端是一个静态单页，
负责渲染表格、K 线、资金流、价格预判。

**一句话原则：后端只做「读库 → 组装 JSON」，前端只做「取 JSON → 渲染 → 交互」，选股判定与价位方案
一律不在本链路内重算。**

### 00-20 本次新增的功能（复刻目标）

| 编号 | 功能 | 落点 | 一句话验收标准 |
|---|---|---|---|
| F-1 | 外部链接映射上移到后端纯函数 | `dashboard.py` 的 `ths_url()` | 23 项 pytest 全过，前端源码不含 `marketId=` |
| F-2 | 接口顶层透出 `ths_url` 字段 | `stock_detail()` 返回体 | `/api/stock/600600` 返回可用的同花顺链接 |
| F-3 | 前端只消费后端字段 + 弹窗拦截兜底 | `index.html` | `window.open` 返回 `null` 时出现可手动复制的提示 |
| F-4 | API 默认值集中到常量区 | `dashboard.py` 顶部 | `do_GET` 内无 `"500"` / `"250"` / `"60"` 字面量 |
| F-5 | 模块头六段注释 + CLI `--help` 自解释 | `dashboard.py` / `index.html` | `python dashboard.py --help` 能看出默认值与约束 |
| F-6 | 回归门禁 | `tests/test_dashboard_ths_link.py` | 五组共 23 项，真实库用例零 skip |

### 00-30 五件套（任何同类需求都按这个形状做，缺一不可）

| 件 | 落点 | 职责 |
|---|---|---|
| 1 常量区 | 模块顶部 `_THS_*` | 模板与映射表唯一存放处 |
| 2 纯函数 | `ths_url(symbol, market)` | 三段判定，无 IO、无副作用 |
| 3 接口字段 | `/api/stock/<symbol>` 顶层 `ths_url` | 把结果透出给前端 |
| 4 前端兜底 | `index.html` 的 `window.open` 分支 | 空值 / 成功 / 被拦截三态 |
| 5 回归门禁 | `tests/test_dashboard_ths_link.py` | 23 项断言，改坏即红 |

### 00-40 三条铁律（违反即实现错误）

| 编号 | 铁律 | 理由 |
|---|---|---|
| DBG-00-40-1 | **映射只能有一份实现，且必须在后端** | 前后端各写一份必然漂移，且前端那份测不到 |
| DBG-00-40-2 | **无公开可靠取值的参数，一律不猜** | 猜出来的数字只是把死链换个形状 |
| DBG-00-40-3 | **前端只消费后端字段，不得自算任何映射** | 由源码断言强制，不靠人工纪律 |

---

## 10 需求与验收口径

**DBG-10-10 为什么映射必须放后端（而不是前端）**

本项目测试栈只有 `pytest`，没有 Node、没有浏览器自动化。映射逻辑若留在 HTML，只能靠「正则读源码」
或「跳过式」断言，拿不到真实门禁。

**判定口径：一段逻辑若无法被 pytest 直接调用断言，就应上移到 Python。**

**DBG-10-20 为什么必须是纯函数**

`ths_url(symbol, market)` 不读库、不读配置、不访问网络：输入两个字符串，输出一个字符串。
收益：23 条用例 1 秒内跑完，且不依赖数据库状态（唯一例外是 1 条真实库同源校验，见 DBG-50-20）。

**DBG-10-30 为什么兜底只认 `window.open` 的返回值**

`window.open` 是 JS 里**唯一**能判断「弹窗是否被拦截」的信号：成功返回 window 对象，被拦截返回 `null`。
`禁止` 用定时器探测、`focus` 事件等不可靠手段替代。

**DBG-10-40 为什么数值必须集中**

对应 PRM 20-40。函数体内 `禁止` 出现 URL 字面量或 marketId 数字，改取值只改常量区，不改逻辑。

---

## 20 环境与文件清单

**DBG-20-10 运行环境**

- Python 3.12（`.venv` 已存在，路径 `.venv\Scripts\python.exe`）
- 依赖仅 `pandas` + `duckdb`（`http.server` 为标库，零新增依赖）
- 库文件 `data/db/stockx.duckdb`，路径取自 `stockx/m1_data/config.py` 的 `DUCKDB_PATH`（禁止硬编码）
- Windows / PowerShell；执行 Python 前必须设 `$env:PYTHONIOENCODING='utf-8'`

**DBG-20-20 文件职责**

| 路径 | 职责 | 层 |
|---|---|---|
| `dashboard.py` | 后端：只读 HTTP 服务 + JSON 组装 | 应用层·展示出口 |
| `dashboard_web/index.html` | 前端：单页渲染与交互（每次请求读盘） | 应用层·展示出口 |
| `tests/test_dashboard_ths_link.py` | 外链映射与前端兜底的回归门禁 | 验证域 |
| `stockx/recommend_pool.py` | 推荐池生成 / 落库 / 查询（本链路的上游） | 应用层·推荐池 |
| `stockx/db.py` | `connect(read_only=True)` 唯一取连接入口 | M1 数据层 |

**DBG-20-30 依赖关系（复刻时按此顺序建）**

```
stockx/recommend_pool.py  ──写──>  recommend_pool 表
        │
        └──读──> dashboard.py（ths_url + stock_detail + 4 个 API）──HTTP──> index.html
                              │
                              └──被断言──> tests/test_dashboard_ths_link.py
```

---

## 30 后端实现（可逐行照抄）

### 30-10 常量区（文件顶部，紧邻其他模块常量）

```python
_THS_ANALYSIS_URL = "https://search.10jqka.com.cn/stock-analysis?stockCode={code}&marketId={market_id}"
_THS_STOCKPAGE_URL = "http://stockpage.10jqka.com.cn/{code}/"
_THS_MARKET_ID = {"SH": 17, "SZ": 33}
_THS_BJ_CODE_PREFIXES = ("4", "8", "92")

API_LIMIT_DEFAULT = 500
API_KLINE_DAYS_DEFAULT = 250
API_FLOW_DAYS_DEFAULT = 60
```

命名规则：`_` = 模块私有；`THS_` = 业务域；`_URL` = 模板；`_ID` = 映射表；`_PREFIXES` = 特殊前缀集；
`API_*_DEFAULT` = 接口默认值。

**DBG-30-10** 取值核验（`禁止` 在文档抄数值当真值用，一律跑此命令）：

```bash
python -c "import dashboard as d; print(d._THS_MARKET_ID, d._THS_BJ_CODE_PREFIXES)"
```

实测输出：

```
{'SH': 17, 'SZ': 33} ('4', '8', '92')
```

### 30-20 纯函数（三段判定，顺序不可交换）

```python
def ths_url(symbol: str, market: str | None = None) -> str:
    """同花顺外链：北交所走个股页（无公开 marketId），沪深走 stock-analysis。

    判定顺序：market == 'BJ' 或代码前缀 4/8/92 → 个股页；
    其次 market 为 SH / SZ 直接取映射表；market 缺失或未知时以代码 '6' 开头兜底为沪市。
    """
    code = str(symbol or "").strip()
    mk = str(market or "").strip().upper()
    if mk == "BJ" or code.startswith(_THS_BJ_CODE_PREFIXES):
        return _THS_STOCKPAGE_URL.format(code=code)
    if mk not in _THS_MARKET_ID:
        mk = "SH" if code.startswith("6") else "SZ"
    return _THS_ANALYSIS_URL.format(code=code, market_id=_THS_MARKET_ID[mk])
```

**判定矩阵（本手册核心，实现必须与此表逐行对应）**

| 优先级 | 输入条件 | 输出形态 | 说明 |
|---|---|---|---|
| 1 | `market == 'BJ'` **或** 代码以 `4` / `8` / `92` 开头 | `_THS_STOCKPAGE_URL`（按代码直达） | **不含 `marketId`** |
| 2 | `market ∈ _THS_MARKET_ID`（即 SH / SZ） | `_THS_ANALYSIS_URL` + 映射表取值 | 查表，不写分支 |
| 3 | `market` 为 `None` / `''` / 未知值（如 `'XX'`） | 代码 `6` 开头 → SH，否则 SZ | 兜底，`禁止` 抛异常 |

三条实现要点：

- **DBG-30-20-1 先归一化入参**：`str(x or "").strip()`，`market` 再 `.upper()`。
  `禁止` 假设上游一定传干净字符串——实测上游 `securities.market` 存在 `NULL`。
- **DBG-30-20-2 北交所判定必须排在映射表之前**。
  上游把 `BJ` 错标成 `SZ` 时，若顺序颠倒会静默生成深市死链。**这是本功能唯一真正踩过的坑**，
  优先级不可「优化」。
- **DBG-30-20-3 科创板（`688` 开头）属沪市**，取沪市映射值，`禁止` 因板块细分另开分支。

### 30-30 接口字段透出（顶层平铺）

在 `stock_detail()` 的返回体里加一行，键名即 `ths_url`：

```python
    return {
        "ok": True,
        "symbol": symbol,
        "basic": base,
        "ths_url": ths_url(symbol, base.get("market")),   # ← 本次新增
        "metrics": metrics,
        "kline": _records(kline),
        "fund_flow": _records(flow),
        "forecast": _forecast(kline, flow),
        ...
    }
```

**DBG-30-30** 字段放**顶层**，不嵌进 `basic` / `metrics` 等子字典——前端取值路径越短越不容易改错。

### 30-40 路由分发（`Handler.do_GET`）

代码中**不存在 `API_ROUTES` 这类注册表**，路由就是 `do_GET` 里的顺序 `if` 分支。复刻时照此写：

```python
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                if not _INDEX.exists():
                    self._send(b"dashboard_web/index.html not found",
                               "text/plain; charset=utf-8", 404)
                    return
                self._send(_INDEX.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._json({"ok": True})
                return

            if path == "/api/dates":
                self._json({"ok": True, "dates": dates()})
                return

            if path == "/api/recommendations":
                self._json({"ok": True, "rows": recommendations(
                    date=query.get("date", [None])[0],
                    symbol=query.get("symbol", [None])[0],
                    q=query.get("q", [None])[0],
                    limit=int(query.get("limit", [str(API_LIMIT_DEFAULT)])[0]),
                )})
                return

            if path.startswith("/api/stock/"):
                symbol = path.split("/")[-1]
                if not _SYMBOL_RE.match(symbol):
                    self._json({"ok": False, "error": "非法股票代码"}, 400)
                    return
                self._json(stock_detail(
                    symbol,
                    days=int(query.get("days", [str(API_KLINE_DAYS_DEFAULT)])[0]),
                    flow_days=int(query.get("flow_days", [str(API_FLOW_DAYS_DEFAULT)])[0]),
                ))
                return

            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
```

**DBG-30-40-1** 取值时写 `str(API_LIMIT_DEFAULT)` 而非裸数字——这样默认值只在一处定义。
**DBG-30-40-2** 代码校验用 `_SYMBOL_RE = re.compile(r"^[0-9]{6}$")`，非法直接 400，不进入查库。
**DBG-30-40-3** 异常统一兜到 500 并回 JSON，`禁止` 让服务端抛裸栈导致连接中断。

### 30-50 CLI 入口（`main` + `argparse`）

```python
def main() -> None:
    """CLI 入口：`python dashboard.py [--host 127.0.0.1] [--port 8765]`。"""
    parser = argparse.ArgumentParser(
        description="推荐股票池 Web Dashboard（本地只读服务）",
        epilog="示例：python dashboard.py --port 9000",
    )
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="监听地址，默认 127.0.0.1（仅本机）。禁止改 0.0.0.0：本服务无鉴权",
    )
    parser.add_argument(
        "--port", type=int, default=8765,
        help="监听端口，默认 8765；被占用时换一个即可，前端同源访问无需改动",
    )
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[dashboard] serving on http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] stopped")
    finally:
        server.server_close()
```

**运行方式（三条命令）**

```bash
python dashboard.py                                # 默认 127.0.0.1:8765
python dashboard.py --port 9000                    # 端口被占用时换一个
python dashboard.py --host 127.0.0.1 --port 8765   # 显式写法，等价于默认
```

**CLI 参数表**

| 参数 | 默认值 | 说明 | 约束 |
|---|---|---|---|
| `--host` | `127.0.0.1` | 监听地址 | **禁止**改 `0.0.0.0`：无鉴权、无并发限流，暴露即公开全库 |
| `--port` | `8765` | 监听端口 | 占用会报 `Address already in use`，先停旧进程或换端口 |

**HTTP 接口参数表（全部 GET，返回 UTF-8 JSON；失败为 `{"ok": false, "error": "..."}`）**

| 接口 | 查询参数 | 默认 | 说明 |
|---|---|---|---|
| `/api/health` | — | — | 健康检查，返回 `{"ok": true}` |
| `/api/dates` | — | — | 推荐日期列表，含 `rows_n`（条数）/ `stocks_n`（只数） |
| `/api/recommendations` | `date` / `symbol` / `q` / `limit` | `limit=500` | 三条件可任意组合；`q` 匹配代码 / 名称 / 逻辑关键词 |
| `/api/stock/<symbol>` | `days` / `flow_days` | `250` / `60` | `days`=K 线交易日数（供 MA60 与近端高低点）、`flow_days`=资金流交易日数；`<symbol>` 必须 6 位数字，否则 400 |

**`--help` 实测输出**（PowerShell 管道重定向会因控制台代码页把中文显示成乱码，结构本身正确）：

```
usage: dashboard.py [-h] [--host HOST] [--port PORT]

推荐股票池 Web Dashboard（本地只读服务）

options:
  -h, --help   show this help message and exit
  --host HOST  监听地址，默认 127.0.0.1（仅本机）。禁止改 0.0.0.0：本服务无鉴权
  --port PORT  监听端口，默认 8765；被占用时换一个即可，前端同源访问无需改动

示例：python dashboard.py --port 9000
```

### 30-60 模块头六段注释（必须写，否则后人无从下手）

`dashboard.py` 顶部 docstring 按固定六段组织，`index.html` 顶部注释块同构：

| 段 | 内容 | 必须回答的问题 |
|---|---|---|
| 01 模块定位 | 层归属、上游依赖、下游引用、一句话原则 | 这个文件在系统里站哪、靠谁、给谁 |
| 02 作用与目的 | 能力清单 | 它能干什么 |
| 03 输入 / 输出 | CLI 参数（含默认值与约束）、HTTP 接口（含查询参数） | 怎么调、传什么 |
| 04 关键口径 | 单位、换算、边界约定 | 数字怎么读 |
| 05 限制与已知缺陷 | 不做什么、什么条件下会坏 | 什么情况下别指望它 |
| 06 维护指引 | 改什么 → 改哪里 → 同步哪份文档 | 下次怎么改不踩坑 |

**DBG-30-60 两处「注释撒谎」的真实案例（复刻时务必避免）**

| 位置 | 原注释 | 实际行为 | 教训 |
|---|---|---|---|
| `dashboard.py` 04 段 | 「`main_amount` 接口输出统一换算为亿元」 | `/api/stock` 的 `fund_flow` 数组**原样透出元**，前端 `renderFlow` 才除 `1e8`；仅 `forecast.fund.main_5d_yi` / `main_20d_yi` 在后端已是亿元 | 口径注释写错会让人去「修」正确的代码 |
| `dashboard.py` 06 段 | 「新增接口 → 在 `API_ROUTES` 注册」 | 代码中**不存在 `API_ROUTES`**，实际是 `Handler.do_GET` 的 `path` 分支 | 注释里的符号名必须能在代码里搜到 |

**交接要求：以代码为准，`禁止` 把未经验证的注释当事实。**

---

## 40 前端实现（可逐段照抄）

### 40-10 文件头注释块（六段，与后端同构）

```html
<!--
  dashboard_web/index.html — StockX 推荐股票池前端单页

  【01 模块定位】
    层归属：应用层·展示出口，纯静态单页，不写库、不判定选股。
    上游依赖：后端 dashboard.py（同源提供页面与 JSON 接口）；图表用 ECharts 5.5.1 CDN。
    下游引用：由 dashboard.py 的 `/` 路由直接返回本文件字节（每次请求读盘，改完刷新即生效）。
    一句话原则：**页面只负责「取 JSON → 渲染 → 交互」，任何口径计算都不在这里做。**

  【02 数据来源】全部同源 GET，失败统一 {ok:false,error}
    /api/dates                     日期下拉框（含当日条数与股票数）
    /api/recommendations?date=&q=  主表格（另支持 symbol 与 limit）
    /api/stock/<symbol>            个股弹层（basic / metrics / kline / fund_flow / forecast / pool_history / ths_url）

  【03 交互结构】
    主表格：按日期下拉 + 关键词输入（防抖 350ms）+ 逻辑标签页（A/B/C 三套选股逻辑）筛选；
    点行打开弹层，弹层四个页签：K 线（MA5/20/60 + 支撑压力虚线 + 成交量）/ 大资金流向（主力/超大单/大单 + 累计曲线）/ 价格预判 / 推荐历史。

  【04 关键口径】
    - 外链按钮只消费后端 `d.ths_url`，前端不再自算 marketId（映射唯一真相源在 dashboard.py 的 `_THS_*` 常量区）；
    - `window.open` 返回 null 表示被浏览器拦截，此时弹提示并给出可手动打开的 URL；
    - K 线红涨绿跌：itemStyle color=#ef4444（涨）/ color0=#22c55e（跌），与 A 股习惯一致；
    - 资金流：`fund_flow` 数组的 `*_amount` 是**元**（后端原样透出），`renderFlow` 里除 1e8 转亿元；
      而 `forecast.fund.main_5d_yi` / `main_20d_yi` 后端已是亿元，前端直接显示，不可再除。

  【05 限制与已知缺陷】
    - ECharts 走 CDN，离线时图表空白（表格与数值仍可用）；
    - 无鉴权、无分页，`limit` 由后端控制（默认 500 行），推荐池过大时表格会很长。

  【06 维护指引】
    - 改字段展示 → 同步 renderTable / renderDetail 的列与 metrics 卡片，并核对后端是否已输出该字段；
    - 改接口 → 先改 dashboard.py，再改本文件的 api() 调用路径；
    - 改动后无需重启后端（HTML 每请求读盘），浏览器刷新即可。
-->
```

### 40-20 状态与工具函数

```javascript
/* 全局状态：rows=当前表格数据，dates=日期下拉，logic=当前逻辑页签（空=全部），detail=当前个股详情 */
const state = { rows: [], dates: [], date: '', q: '', logic: '', detail: null };
/* ECharts 实例句柄：切换页签只 resize，关闭弹层时 dispose，避免重复 init 泄漏 */
const charts = { k: null, flow: null };

/* 渲染工具：nf=定小数、pct=百分数、yi=亿元、cls=涨跌配色（红涨绿跌） */
const $ = (id) => document.getElementById(id);
```

### 40-30 外链按钮（F-3 核心，三条分支缺一不可）

```javascript
function renderDetail(d) {
  const b = d.basic || {};
  const m = d.metrics || {};
  $('dName').textContent = (b.name || d.symbol) + ' · ' + d.symbol;
  /* 同花顺外链：URL 由后端 ths_url 字段给出（沪 17 / 深 33 / 北交所个股页），前端不再自算 marketId。
     window.open 返回 null = 被浏览器拦截，此时把 URL 打进提示，用户可手动复制打开。 */
  const ths = d.ths_url || '';
  $('btnExternal').onclick = () => {
    if (!ths) { alert('该标的暂无同花顺外链'); return; }
    const win = window.open(ths, '_blank');
    if (!win) alert('浏览器拦截了新窗口，请允许本页弹窗后重试，或手动打开：\n' + ths);
  };
  ...
}
```

**DBG-40-30** 拦截提示**必须把 URL 打进文案**，让用户能手动复制——只说「被拦截了」等于没解决。

### 40-40 其余渲染函数（各一句注释，复刻时保留）

| 函数 | 职责 | 必须写进注释的坑 |
|---|---|---|
| `maArray(closes, n)` | 简单移动平均 | 前 `n-1` 个点不足样本，返回 `'-'` 让 ECharts 断线，**不插值、不补 0** |
| `renderKline(d)` | 蜡烛 + MA5/20/60 + 支撑压力虚线 + 成交量副图 | 支撑压力来自后端 `forecast.support/resistance` |
| `renderFlow(d)` | 主力/超大单/大单柱状 + 累计主力曲线 | `*_amount` 是元，此处除 `1e8`；5/20 日累计后端已是亿元 |
| `renderForecast(d)` | 价格预判卡片 + 技术位表 | 只展示不重算；**末尾必须保留后端给的免责声明** |
| `renderHistory(d)` | 该股票在 `recommend_pool` 的全部记录 | 同一天可有多条不同逻辑 |
| `switchPane(id)` | 四个页签切换 | 隐藏 pane 的 ECharts 尺寸为 0，切回必须 `resize`，否则图表塌陷 |

---

## 50 测试实现（五组 23 项）

### 50-10 测试文件骨架（可直接照抄）

```python
"""tests/test_dashboard_ths_link.py — 同花顺外链生成与前端兜底的回归测试"""
from __future__ import annotations

from pathlib import Path

import pytest

from dashboard import stock_detail, ths_url
from stockx.db import DB_PATH, connect

_ROOT = Path(__file__).resolve().parent.parent
_INDEX = _ROOT / "dashboard_web" / "index.html"

ANALYSIS = "https://search.10jqka.com.cn/stock-analysis?stockCode={code}&marketId={mid}"
STOCKPAGE = "http://stockpage.10jqka.com.cn/{code}/"

CASES = [
    ("600600", "SH", ANALYSIS.format(code="600600", mid=17)),
    ("688981", "SH", ANALYSIS.format(code="688981", mid=17)),
    ("000001", "SZ", ANALYSIS.format(code="000001", mid=33)),
    ("300750", "SZ", ANALYSIS.format(code="300750", mid=33)),
    ("920001", "BJ", STOCKPAGE.format(code="920001")),
    ("833819", None, STOCKPAGE.format(code="833819")),
    ("430047", None, STOCKPAGE.format(code="430047")),
    ("600600", None, ANALYSIS.format(code="600600", mid=17)),
    ("000001", None, ANALYSIS.format(code="000001", mid=33)),
    ("600600", "XX", ANALYSIS.format(code="600600", mid=17)),
    ("000001", "XX", ANALYSIS.format(code="000001", mid=33)),
    ("600600", "", ANALYSIS.format(code="600600", mid=17)),
]


@pytest.mark.parametrize("code,market,expected", CASES)
def test_ths_url_branches(code, market, expected):
    assert ths_url(code, market) == expected


@pytest.mark.parametrize("code,market", [("833819", "SZ"), ("430047", "SH"), ("920001", "SZ")])
def test_bj_prefix_beats_market_field(code, market):
    assert ths_url(code, market) == STOCKPAGE.format(code=code)
    assert "marketId" not in ths_url(code, market)


@pytest.mark.parametrize("code", ["600600", "688981", "000001", "300750", "920001", "833819"])
def test_url_is_non_empty_and_code_embedded(code):
    url = ths_url(code, None)
    assert url.startswith("http")
    assert code in url


def test_frontend_uses_backend_url_and_has_popup_fallback():
    html = _INDEX.read_text(encoding="utf-8")
    assert "d.ths_url" in html, "前端必须消费后端返回的 ths_url"
    assert "window.open(ths" in html, "前端必须用 ths_url 打开外链"
    assert "拦截" in html, "window.open 被拦截时必须有提示"
    assert "marketId=" not in html, "前端不得再自算 marketId（映射唯一真相源在后端）"


@pytest.mark.skipif(not DB_PATH.exists(), reason="DuckDB 库不存在")
def test_stock_detail_payload_carries_ths_url():
    with connect(read_only=True) as conn:
        row = conn.execute(
            "SELECT symbol, market FROM securities WHERE market IN ('SH', 'BJ') "
            "ORDER BY CASE market WHEN 'SH' THEN 0 ELSE 1 END, symbol LIMIT 1"
        ).fetchone()
    if not row:
        pytest.skip("securities 表无沪深/北交所标的")
    symbol, market = str(row[0]), row[1]
    payload = stock_detail(symbol)
    assert payload["ths_url"] == ths_url(symbol, market)
    assert payload["basic"]["market"] == market
```

### 50-20 五组断言对照表

| 组别 | 项数 | 断言内容 |
|---|---|---|
| 分支参数化 | 12 | 沪（主板 + 科创）、深（主板 + 创业）、北交所、`market=None` 前缀兜底、`market=None` 代码兜底、未知值 `'XX'`、空串 `''` |
| 前缀优先 | 3 | 「北交所代码 + 错标 market」组合必须仍走个股页，且结果**不含 `marketId`** |
| URL 形态 | 6 | `startswith("http")` 且代码被嵌入 URL |
| 前端源码 | 1 | 四条子断言：含 `d.ths_url`、含 `window.open(ths`、含「拦截」、**不含 `marketId=`** |
| 真实库同源 | 1 | 取一只 SH / BJ 标的，`stock_detail(symbol)["ths_url"] == ths_url(symbol, market)` |

**DBG-50-20-1 真实库用例禁止改成 mock 或无条件 skip**。只允许「库文件不存在」时 `skipif`；
库存在则必须实跑，否则门禁形同虚设。专项测试**零 skip** 是验收标准之一。

**DBG-50-20-2 「前端不含 `marketId=`」这条字符串断言是防止实现回退的关键**，`禁止` 因「太土」而删除。

### 50-30 验收命令与期望值

```bash
python -m py_compile dashboard.py tests/test_dashboard_ths_link.py   # 期望：无输出、退出码 0
python -m pytest tests/test_dashboard_ths_link.py -q                 # 期望：23 passed
python -m pytest tests/ -q                                           # 期望：全量通过（504 + 23）
```

---

## 60 全部实测输出（复刻后必须逐条对齐）

> 以下为本功能落地时的真实回显，作为「做对了长什么样」的基准。复刻时数值可不同，
> **但结构、字段名、布尔判定必须一致**。

### 60-10 语法与专项门禁

```
py_compile OK
.......................                                                  [100%]
23 passed in 0.76s
```

### 60-20 全量回归

```
........................................................................ [ 13%]
........................................................................ [ 27%]
........................................................................ [ 40%]
........................................................................ [ 54%]
........................................................................ [ 68%]
........................................................................ [ 81%]
........................................................................ [ 95%]
.......................                                                  [100%]
527 passed in 38.75s
```

### 60-30 页面与接口实测

```
health {"ok": true}
page_len 27568
has_file_header True
has_d_ths_url True
marketId_literal False
popup_warn True
api_ths_url https://search.10jqka.com.cn/stock-analysis?stockCode=600600&marketId=17
api_market SH
flow_rows 20
main_amount_first -9218153.0
```

逐条含义：

| 键 | 含义 | 通过判据 |
|---|---|---|
| `health` | `/api/health` 返回体 | `ok` 为 `true` |
| `page_len` | `GET /` 返回字节数 | 与上版对比**只增不减**（本次因加注释块由 25490 增至 27568） |
| `has_file_header` | 页面是否含前端文件头注释 | `True`（证明改动已落盘且被服务读到） |
| `has_d_ths_url` | 页面是否消费 `d.ths_url` | `True`（F-3 生效） |
| `marketId_literal` | 页面源码是否仍出现 `marketId=` | **必须 `False`**（F-1 生效，前端不再自算） |
| `popup_warn` | 页面是否含「拦截」文案 | `True`（F-3 兜底存在） |
| `api_ths_url` | 接口返回的外链 | 与 `ths_url()` 同源，沪市含 `marketId=17` |
| `api_market` | 该标的 `securities.market` | `SH` |
| `flow_rows` | 资金流行数（默认 `flow_days=60` 内实际可得） | 大于 0 |
| `main_amount_first` | 首行主力净额 | 为**元**量级（`-9218153.0` ≈ -921.8 万元），印证 DBG-30-60 的口径修正 |

### 60-40 常量与临时文件收尾

```
{'SH': 17, 'SZ': 33} ('4', '8', '92')
leftover_underscore=0
```

`leftover_underscore=0` 表示 `data/tmp` 下已无本轮 `_` 前缀临时物（PRM 10-30 收尾要求）。

---

## 70 文档留痕与登记（PRM 强制项，复刻时不可省）

**DBG-70-10 改动必须落到对应文档**（PRM 10-10）

| 改动类型 | 落盘文档 |
|---|---|
| 任何版本级改动（功能、阈值、修复） | `docs/CHANGELOG.md`（按版本倒序追加） |
| 架构 / 模块增删 / 分层变化 | `docs/architecture.md` |
| 数据同步链路 / 表结构变化 | `docs/data_pipeline.md`、`SCHEMA.md` |
| 数据库查询与存储约定 | `docs/duckdb_guide.md` |
| 选股口径 / 阈值哲学 | `.trae/rules/stock_screening.md` |

**DBG-70-20 永久文件必须登记**（PRM 10-20）
每个长期保留的文件在 `docs/architecture.md` 7.1「永久文件登记簿」中有且**仅有一条**说明（路径 / 一句话职责 / 归属层）。新增补行，删除删行。**不在表内的根目录文件一律视为临时文件。**

**DBG-70-30 临时文件即时清除**（PRM 10-30）
探针脚本 `_probe_*.py`、冒烟脚本 `_smoke_*.py`、调试输出 `_out_*.txt` / `*.log` 必须在同一轮收尾前删除。

**DBG-70-40 本次实际登记动作（复刻时照做）**

| 文件 | 动作 |
|---|---|
| `docs/architecture.md` 7.6.1 | `dashboard.py` / `index.html` 两行职责描述补「`ths_url()` 统一生成 / 前端不自算 marketId」 |
| `docs/architecture.md` 7.6.2 | 新增「Dashboard 运行方式与参数」：启动命令、CLI 参数表、HTTP 接口参数表、四条运行约束 |
| `docs/architecture.md` 7.1 | 新增本手册一行（归属「文档·实现规格」） |
| `docs/architecture.md` 6 章 | 测试项数同步（`pytest tests/ -q` 注释由 504 改 527） |
| `docs/data_pipeline.md` 7.1 | 补 `--host` 写法、参数说明、指向 7.6.2 的链接 |
| `docs/CHANGELOG.md` | 按版本倒序追加 5.1（前端分支修正）/ 5.2（映射上移 + 门禁）/ 5.3（注释与参数）/ 5.4（本手册） |

---

## 80 故障隔离表（出现症状先查这里）

| 症状 | 首要怀疑 | 排查动作 |
|---|---|---|
| 外链打开是空白 / 404 | 走错分支 | 直接调 `ths_url(code, market)` 看返回形态 |
| 北交所标的落到深市链接 | 判定顺序被改 | 检查 `BJ` 判定是否仍在映射表之前 |
| 按钮点了没反应 | `d.ths_url` 为空 | 看接口返回体顶层是否有 `ths_url` 字段 |
| 浏览器拦了新窗口 | 正常行为 | 兜底提示应出现；无提示则前端改动丢失 |
| 改完 `dashboard.py` 页面无变化 | **未重启进程** | HTML 每请求读盘，Python 代码不是——必须重启 |
| 前端又出现 `marketId=` | 有人把逻辑写回前端 | 跑 23 项门禁，第 4 组直接红 |
| `Address already in use` | 旧实例未退 | `Get-CimInstance Win32_Process` 查 `dashboard.py` 进程并 `Stop-Process` |
| 接口 500 且报 `NameError: API_ROUTES` | 照旧注释改错地方 | 代码中无 `API_ROUTES`，路由在 `Handler.do_GET` 的 `path` 分支 |
| 图表切页签后空白 | 未 `resize` | `switchPane` 里必须对目标图表 `setTimeout(..., 0)` 后 `resize()` |

---

## 90 迁移到其他场景的通用模板

把 `THS` 换成任意业务域，照此改写即可：

1. **常量区**：`_<DOMAIN>_URL_TEMPLATE`、`_<DOMAIN>_ID_MAP`、`_<DOMAIN>_PREFIXES`
2. **纯函数**：`<domain>_url(key, category=None) -> str`，三段判定「特殊前缀优先 → 映射表 → 兜底」
3. **接口字段**：`payload["<domain>_url"]`，顶层平铺
4. **前端**：`const x = d.<domain>_url || ''` + `window.open` + `null` 兜底
5. **门禁**：分支参数化 + 特殊前缀优先 + 形态断言 + 前端源码断言 + 真实库同源，五组齐全

适用场景举例：行情外链、公告跳转（巨潮）、研报链接（东财 / 新浪）、交易所产品页。

---

## 95 限制与已知边界

- **DBG-95-10 北交所 marketId 无公开可靠取值**。两轮公开检索只有沪深两市有实证，故北交所一律走个股页。
  **这是主动取舍，不是遗漏**；若日后拿到可靠取值，只改常量区 + 测试 `CASES` 表，函数结构不动。
- **DBG-95-20 测试只校验 URL 字符串形态，不发起网络请求**。外链可达性需人工点击确认——
  把网络请求写进单测会让回归变慢且不可靠。
- **DBG-95-30 真实库冒烟只取 1 只标的**，避免拖慢全量回归。
- **DBG-95-40 本手册 30-10 代码块保留常量取值**，性质是「可照抄的实现代码」，与测试 `CASES` 表同类；
  这是对 PRM 20-40「禁止在 markdown 复制数值副本」的**部分偏离**，理由是规格若不给可运行片段，
  「其他 AI 照此复刻」的交付目的无法达成。偏离范围已限定为「一个代码块 + 一条核验命令」，
  正文与判定矩阵不复写取值。
- **DBG-95-50 服务无鉴权、无并发限流、无分页**。仅绑定 `127.0.0.1` 用于本机查看。

---

## 99 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| DBG-1.0 | 2026-11-17 | 首版。汇总「映射上移后端 + 接口透出 + 前端弹窗兜底 + 默认值集中 + 六段注释 + 23 项门禁 + 文档登记」全链路，附全部实测输出、故障隔离表与迁移模板。取代原 `docs/ths_link_spec.md`（该文件已并入本手册 00/30/40/50/80/90 各章，不再单独维护） |