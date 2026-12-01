"""sync_all_eastmoney.py — 东财六类辅助数据全市场同步（严格限流 + 断点续跑）

【01 模块定位】
  层归属：M1 数据层的**东财数据批量同步脚本**（运维目录 `scripts/`）。
  上游依赖：`stockx.db.get_connection`、`stockx.sqlite_mirror.mirror_dataframe`
  （SQLite 过渡期镜像双写）、东财 `datacenter-web.eastmoney.com` 与 `push2`。
  落点：DuckDB 六张表（见 02 节），并**同步镜像到 SQLite**。

【02 作用与目的】
  按 `TASKS` 列表顺序，逐任务补齐以下 **5 张表 + 1 个板块任务**：
    1. `margin`（两融：`margin_balance / rzmre / rzche / short_balance`）；
    2. `block_trade`（大宗交易：`trade_date / seq / volume / amount`）；
    3. `holder_number`（股东户数：`report_date / holder_count / change_num /
       change_ratio / avg_shares`）；
    4. `adj_factors`（复权因子/分红：`ex_date / cash_div / share_div_ratio / sg_ratio`
       —— **用 `map` 重排字段**，`sg_ratio` 固定写 `None`）；
    5. `fund_flow_daily`（资金流：主力/超大/大/中/小单的金额与占比）；
    6. `concept_blocks`（概念/行业板块，见脚本末尾独立段落）。

  三层保护（这是本脚本相对其它同步脚本最成熟的设计）：
    - **严格限流**：`em_get()` 强制 `EM_MIN_INTERVAL = 1.5` 秒 + 抖动；
    - **HTTP 重试**：`HTTPAdapter(max_retries=Retry(total=3, connect=3,
      backoff_factor=0.6, status_forcelist=[429,500,502,503,504]))` ——
      自动重试连接错误与 5xx/429；
    - **断点续跑**：`CP`（`data/sync_em_checkpoint.json`）记录已完成任务名，
      重跑时 `SKIP`（**任务级粒度**，非股票级）。

【03 输入 / 输出】
  CLI：`python scripts/sync_all_eastmoney.py`（无参数）。
  输入：`securities` 表全部 `symbol`。
  输出：日志 `data/sync_em.log`（追加写）+ 检查点 `data/sync_em_checkpoint.json` +
        DuckDB 六表 + SQLite 镜像。
  退出码：恒 0。

【04 关键口径】
  - **`TASKS` 是数据驱动的任务表**：每项含 `name / table / cols / fetch /
    map(可选) / drop`；**`drop` 字段全部为 `None` 且从未被读取**（死字段）；
  - **`INSERT OR IGNORE` + `mirror_dataframe` 双写**：
    DuckDB 主库 + SQLite 镜像，**主库写入失败则镜像也不会写**（顺序执行）；
  - **日期列统一转换**：`date / trade_date / report_date / ex_date` 四列
    用 `pd.to_datetime(..., errors='coerce').dt.date` 后 `dropna`，
    **无效日期行被静默丢弃**（不计数）；
  - **`CAST(... AS DATE)` 逐列生成 `SELECT`**：避免 DuckDB 类型推断问题；
  - **断点粒度是「任务」不是「股票」**：任务一旦标记完成，
    **该任务下所有股票都不会再补**（中途失败需手工删检查点）；
  - **ETA 估算**：`elapsed/(idx+1)*len(missing)-elapsed`，每 100 只打印一次；
  - **`eastmoney_datacenter(report_name, ...)` 统一封装**：
    所有 datacenter 报表走同一入口，`pageSize=50` 固定（**无分页翻页**，
    只取第 1 页 —— 见 05 节）；
  - **`get_prefix()` 与 `sync_all_boards.py` / `sync_all_snapshot.py` /
    `sync_all_financial.py` 四处重复实现**。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 即发起全市场同步（导入期副作用，且**无法 import 复用任何 fetch 函数**）；
  - **`eastmoney_datacenter` 的 `pageSize=50` 且 `pageNumber="1"` 硬编码**：
    **只取第一页 50 条**，超过 50 条的数据被丢弃（对 `block_trade` /
    `holder_number` 等历史较长的表**必然少补**）；
  - **`except Exception as e: pass`（`eastmoney_datacenter`）**：请求失败静默返回 `[]`，
    上层表现为「该股无数据」；
  - **`except Exception as e: error_count += 1`（主循环）**：
    **只计数不记录是哪个股票、什么原因**，排障需重跑；
  - **断点检查点粒度太粗（任务级）**：任一任务中途失败，重跑会 `SKIP` 整任务，
    **必须手工删 `sync_em_checkpoint.json` 才能重补**（易误操作）；
  - **检查点任务名与 `TASKS` 键不一致（v5.5.11 已修）**：历史 checkpoint 里存过
    `margin_trading`，而 `TASKS` 用的键是 `margin`。名字不匹配时
    `if name in done_tasks` 既不跳过也不续跑，任务从零重跑并长时间阻塞
    （实测卡在 margin 任务 8 分钟无进展，最终被迫终止进程）。
    现在 `normalize_done()` 在加载时按 `CP_ALIASES` 归一化，
    并对无法映射的脏键告警丢弃；
  - **`done_tasks` 的读写无原子性（v5.5.11 已修）**：原 `json.dump(... open(CP,"w"))`
    直接覆写，进程崩溃会留下半截 JSON。现统一走 `save_checkpoint()`：
    写 `.tmp` → `os.replace()` 原子替换；
  - **检查点损坏静默重置（v5.5.11 已修）**：原 `except: pass` 会让损坏文件被当作
    空集合、全任务重跑。现先备份为 `sync_em_checkpoint.json.broken` 并 `elog` 告警，
    保留证据供人工核查；
  - **`drop` 字段从未使用**：死字段（可能原计划「先删后插」被废弃）；
  - **`LOG` / `CP` 路径硬编码 `d:/Python/StockX/data/...`**（违反 PRM 20-10）；
  - **`get_prefix()` 四处复制**：市场判定口径分散在四个脚本；
  - **`elog()` 每次 `open(LOG, 'a')` 开关文件**：高频写日志有 IO 开销，
    且**多进程同时运行会交错**（无锁）；
  - **`socket.setdefaulttimeout(15)` 全局副作用**：影响同进程所有 socket。

【06 维护指引】
  - **必修**：全流程包进 `main()` + `if __name__ == '__main__':`。
  - **必修**：`eastmoney_datacenter` 加**分页翻页**（`pageNumber` 递增至
    `result.pages` 上限），当前 `pageSize=50` 只取一页会系统性少数据。
  - **必修**：断点检查点改**股票级**（记录 `task:code` 已完成对），
    并改为**原子写**（写临时文件 + `os.replace`）。
  - **必修**：`error_count` 改为记录 `(task, code, reason)` 到失败清单文件。
  - **必修**：`LOG` / `CP` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **建议**：删除 `drop` 死字段；`get_prefix()` 抽到共享模块。
  - **建议**：`elog()` 改为持久的文件句柄（进程内只开一次）。
"""
import time, random, requests, os, sys, json, socket
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
socket.setdefaulttimeout(15)

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe

LOG = r'd:\Python\StockX\data\sync_em.log'
CP = r'd:\Python\StockX\data\sync_em_checkpoint.json'

# ---- 检查点任务名归一化（v5.5.11）----
# 历史 checkpoint 里存过旧任务名（如 margin_trading），而 TASKS 用的键是
# margin。名字不匹配时 `if name in done_tasks` 既不跳过也不续跑，
# 该任务会从零重跑并长时间阻塞（实测卡在 margin 任务 8 分钟无进展）。
CP_ALIASES = {
    "margin_trading": "margin",
    "margin_official": "margin",
    "holder_num": "holder_number",
    "dividends": "adj_factors",
    "dividend_history": "adj_factors",
    "fundflow": "fund_flow_daily",
    "fund_flow": "fund_flow_daily",
    "block": "block_trade",
}
# 当前 TASKS 的合法任务名（含 boards 板块任务），用于丢弃无法映射的脏键
VALID_TASKS = {"margin", "block_trade", "holder_number",
               "adj_factors", "fund_flow_daily", "boards"}


def normalize_done(raw) -> set:
    """把检查点里的历史任务名映射为当前 TASKS 的 name。

    无法映射且不在 VALID_TASKS 里的键直接丢弃并告警 —— 保留它们会让
    「已完成」集合与 TASKS 永远对不上，属 fail-open 隐患。
    """
    out = set()
    dropped = []
    for name in raw or []:
        mapped = CP_ALIASES.get(name, name)
        if mapped in VALID_TASKS:
            out.add(mapped)
            if mapped != name:
                elog(f"  [checkpoint] 旧任务名 {name} -> {mapped}")
        else:
            dropped.append(name)
    if dropped:
        elog(f"  [checkpoint] 丢弃无法映射的任务名: {sorted(set(dropped))}")
    return out


def save_checkpoint(done_tasks: set) -> None:
    """原子写检查点：先写 .tmp 再 os.replace，避免中断留下半截 JSON
    （原实现 `json.dump(... open(CP,'w'))` 直接覆写，损坏后会被
    `except: pass` 静默重置为空白，等同于全部重跑）。"""
    tmp = CP + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"done_tasks": sorted(done_tasks)}, f, ensure_ascii=False)
    os.replace(tmp, CP)

def elog(msg):
    s = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(s, flush=True)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(s + "\n")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# Eastmoney rate limit session
EM_SESSION = requests.Session()
EM_SESSION.headers.update({"User-Agent": UA})
try:
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    _em_adapter = HTTPAdapter(max_retries=Retry(
        total=3, connect=3, backoff_factor=0.6,
        status_forcelist=[429, 500, 502, 503, 504], allowed_methods=["GET"]))
    EM_SESSION.mount("https://", _em_adapter)
    EM_SESSION.mount("http://", _em_adapter)
except Exception:
    pass

EM_MIN_INTERVAL = 1.5
_em_last_call = [0.0]

def em_get(url, params=None, headers=None, timeout=15, **kwargs):
    wait = EM_MIN_INTERVAL - (time.time() - _em_last_call[0])
    if wait > 0:
        time.sleep(wait + random.uniform(0.1, 0.5))
    try:
        return EM_SESSION.get(url, params=params, headers=headers, timeout=timeout, **kwargs)
    finally:
        _em_last_call[0] = time.time()

def eastmoney_datacenter(report_name, columns="ALL", filter_str="", page_size=50,
                          sort_columns="", sort_types="-1"):
    params = {
        "reportName": report_name, "columns": columns,
        "filter": filter_str, "pageNumber": "1", "pageSize": str(page_size),
        "sortColumns": sort_columns, "sortTypes": sort_types,
        "source": "WEB", "client": "WEB",
    }
    try:
        r = em_get(DATACENTER_URL, params=params, timeout=15)
        d = r.json()
        if d.get("result") and d["result"].get("data"):
            return d["result"]["data"]
    except Exception as e:
        pass
    return []

def get_prefix(code):
    c = str(code).strip().upper()
    if '.' in c:
        c, sfx = c.split('.')
        if sfx in ('SH', 'XSHG'): return 'sh'
        if sfx in ('SZ', 'XSHE'): return 'sz'
        if sfx in ('BJ'): return 'bj'
    lo = c.lower()
    if lo.startswith('sh'): return 'sh'
    if lo.startswith('sz'): return 'sz'
    if lo.startswith('bj'): return 'bj'
    if c.startswith('92'): return 'bj'
    if c in ('000300','000905','000016','000688','000852','000010'): return 'sh'
    if c.startswith(('5','6','9')): return 'sh'
    if c.startswith(('4','8')): return 'bj'
    return 'sz'

def em_market_code(code):
    return 1 if get_prefix(code) == "sh" else 0

def sf(v):
    if v is None or v == '' or v == 'None': return None
    try: return float(v)
    except: return None

def si(v):
    if v is None or v == '' or v == 'None': return None
    try: return int(float(v))
    except: return None

# ==========================================
# Data fetch functions
# ==========================================

def fetch_margin_trading(code):
    data = eastmoney_datacenter(
        "RPTA_WEB_RZRQ_GGMX",
        filter_str=f'(SCODE="{code}")',
        page_size=30,
        sort_columns="DATE", sort_types="-1",
    )
    rows = []
    for row in data:
        rows.append((
            code,
            str(row.get("DATE", ""))[:10],
            sf(row.get("RZYE")),
            sf(row.get("RZMRE")),
            sf(row.get("RZCHE")),
            sf(row.get("RQYE")),
        ))
    return rows

def fetch_block_trade(code):
    data = eastmoney_datacenter(
        "RPT_DATA_BLOCKTRADE",
        filter_str=f'(SECURITY_CODE="{code}")',
        page_size=20,
        sort_columns="TRADE_DATE", sort_types="-1",
    )
    rows = []
    for idx, row in enumerate(data):
        rows.append((
            code,
            str(row.get("TRADE_DATE", ""))[:10],
            idx,
            sf(row.get("DEAL_VOLUME")),
            sf(row.get("DEAL_AMT")),
        ))
    return rows

def fetch_holder_number(code):
    data = eastmoney_datacenter(
        "RPT_HOLDERNUMLATEST",
        filter_str=f'(SECURITY_CODE="{code}")',
        page_size=10,
        sort_columns="END_DATE", sort_types="-1",
    )
    rows = []
    for row in data:
        rows.append((
            code,
            str(row.get("END_DATE", ""))[:10],
            si(row.get("HOLDER_NUM")),
            si(row.get("HOLDER_NUM_CHANGE")),
            sf(row.get("HOLDER_NUM_RATIO")),
            sf(row.get("AVG_FREE_SHARES")),
        ))
    return rows

def fetch_dividend_history(code):
    data = eastmoney_datacenter(
        "RPT_SHAREBONUS_DET",
        filter_str=f'(SECURITY_CODE="{code}")',
        page_size=20,
        sort_columns="EX_DIVIDEND_DATE", sort_types="-1",
    )
    rows = []
    for row in data:
        rows.append((
            code,
            str(row.get("EX_DIVIDEND_DATE", ""))[:10],
            row.get("ASSIGN_PROGRESS", ""),
            sf(row.get("PRETAX_BONUS_RMB")),
            sf(row.get("BONUS_RATIO")),
            row.get("RECORD_DATE", ""),
            row.get("PAYMENT_DATE", ""),
        ))
    return rows

def fetch_fund_flow_daily(code):
    m = em_market_code(code)
    url = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
    params = {
        "secid": f"{m}.{code}",
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
        "lmt": "120",
    }
    headers = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/", "Origin": "https://quote.eastmoney.com"}
    try:
        r = em_get(url, params=params, headers=headers, timeout=15)
        d = r.json()
    except Exception as e:
        return []
    klines = (d.get("data") or {}).get("klines") or []
    rows = []
    for line in klines:
        parts = line.split(",")
        if len(parts) >= 11:
            def g(i):
                v = parts[i]
                return None if v == "-" else sf(v)
            # f52 主力净额, f53 小单, f54 中单, f55 大单, f56 超大单
            # f57 主力占比, f58 小单占比, f59 中单占比, f60 大单占比, f61 超大单占比
            rows.append((
                code, parts[0],
                g(1), g(6),
                g(5), g(10),
                g(4), g(9),
                g(3), g(8),
                g(2), g(7),
            ))
    return rows

def fetch_concept_blocks(code):
    """Fetch concept/industry blocks for a stock via eastmoney slist"""
    url = "https://push2.eastmoney.com/api/qt/slist/get"
    params = {
        "spt": "3",
        "fltt": "2",
        "invt": "2",
        "fields": "f12,f14,f3,f128,f140",
        "secid": f"{em_market_code(code)}.{code}",
    }
    headers = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
    try:
        r = em_get(url, params=params, headers=headers, timeout=15)
        d = r.json()
        boards = (d.get("data") or {}).get("diff") or []
    except Exception:
        return {"concept": [], "industry": []}
    
    concept_boards = []
    industry_boards = []
    for b in boards:
        board_code = b.get("f12", "")
        board_name = b.get("f14", "")
        board_type = b.get("f128", "")  # 2=concept, 1=industry
        if board_type == "2":
            concept_boards.append((board_code, board_name))
        elif board_type == "1":
            industry_boards.append((board_code, board_name))
    
    return {"concept": concept_boards, "industry": industry_boards}

# ==========================================
# Main sync logic
# ==========================================

elog("=== Eastmoney Sync Start ===")

conn = get_connection()

codes = [r[0] for r in conn.execute(
    "SELECT symbol FROM securities ORDER BY symbol").fetchall()]
elog(f"Total stocks: {len(codes)}")

done_tasks = set()
try:
    with open(CP, encoding="utf-8") as _fh:
        done_tasks = normalize_done(json.load(_fh).get("done_tasks", []))
except FileNotFoundError:
    pass
except Exception as _e:
    # v5.5.11：损坏时不再静默重置，先备份再按空集合续跑
    elog(f"  [checkpoint] 读取失败（{_e}），按空集合续跑")
    try:
        os.replace(CP, CP + ".broken")
        elog(f"  [checkpoint] 损坏文件已备份至 {CP}.broken")
    except Exception:
        pass
if done_tasks: elog(f"Resume: {len(done_tasks)} tasks already done -> {sorted(done_tasks)}")

TASKS = [
    {
        "name": "margin",
        "table": "margin",
        "cols": ["symbol", "date", "margin_balance", "rzmre", "rzche", "short_balance"],
        "fetch": fetch_margin_trading,
        "drop": None,
    },
    {
        "name": "block_trade",
        "table": "block_trade",
        "cols": ["symbol", "trade_date", "seq", "volume", "amount"],
        "fetch": fetch_block_trade,
        "drop": None,
    },
    {
        "name": "holder_number",
        "table": "holder_number",
        "cols": ["symbol", "report_date", "holder_count", "change_num", "change_ratio", "avg_shares"],
        "fetch": fetch_holder_number,
        "drop": None,
    },
    {
        "name": "adj_factors",
        "table": "adj_factors",
        "cols": ["symbol", "ex_date", "cash_div", "share_div_ratio", "sg_ratio"],
        "fetch": fetch_dividend_history,
        "map": lambda r: (r[0], r[1], r[3], r[4], None),
    },
    {
        "name": "fund_flow_daily",
        "table": "fund_flow_daily",
        "cols": ["symbol", "date", "main_amount", "main_pct", "super_amount", "super_pct",
                 "big_amount", "big_pct", "mid_amount", "mid_pct", "sml_amount", "sml_pct"],
        "fetch": fetch_fund_flow_daily,
        "drop": None,
    },
]

# Process each task
for task in TASKS:
    name = task["name"]
    table = task["table"]
    cols = task["cols"]
    fetch_fn = task["fetch"]
    row_map = task.get("map")

    elog(f"=== Task: {name} ===")

    # Skip already completed tasks
    if name in done_tasks:
        existing_done = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchall()[0][0]
        elog(f"Task {name}: SKIP (already done, {existing_done} rows)")
        continue

    # Check existing codes
    existing = set(r[0] for r in conn.execute(
        f"SELECT DISTINCT symbol FROM [{table}]").fetchall())
    missing = [c for c in codes if c not in existing]
    elog(f"Task {name}: existing={len(existing)} missing={len(missing)}")

    if not missing:
        elog(f"Task {name}: all done, skip")
        done_tasks.add(name)
        save_checkpoint(done_tasks)
        continue

    import pandas as pd

    cn = ",".join(cols)
    total_inserted = 0
    error_count = 0
    t0 = time.time()

    def flush(rows):
        if not rows:
            return 0
        df = pd.DataFrame(rows, columns=cols)
        for dc in ("date", "trade_date", "report_date", "ex_date"):
            if dc in df.columns:
                df[dc] = pd.to_datetime(df[dc], errors='coerce').dt.date
                df = df.dropna(subset=[dc])
        if df.empty:
            return 0
        sel = ", ".join(
            f"CAST({c} AS DATE)" if c in ("date", "trade_date", "report_date", "ex_date") else c
            for c in cols)
        conn.register('_em_batch', df)
        conn.execute(
            f"INSERT OR IGNORE INTO [{table}] ({cn}) SELECT {sel} FROM _em_batch")
        conn.unregister('_em_batch')
        mirror_dataframe(table, df)
        return len(df)

    for idx, code in enumerate(missing):
        if idx % 100 == 0:
            elapsed = time.time() - t0; eta = (elapsed/(idx+1)*len(missing)-elapsed) if idx else 0
            elog(f"  [{idx}/{len(missing)}] {name}: {total_inserted} ins, {error_count} err, eta {eta/60:.0f}m")

        try:
            raw = fetch_fn(code)
            if raw:
                rows = [row_map(r) for r in raw] if row_map else raw
                total_inserted += flush(rows)
        except Exception as e:
            error_count += 1

    new_count = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchall()[0][0]
    elog(f"Task {name}: DONE {new_count} rows ({total_inserted} new), {error_count} err, {time.time()-t0:.0f}s")
    done_tasks.add(name)
    save_checkpoint(done_tasks)

# ==========================================
# boards sync (concept/industry)
# ==========================================
elog(f"Task boards: concept/industry")
if "boards" in done_tasks:
    elog(f"Task boards: SKIP (already done)")
else:
    existing_cb = conn.execute("SELECT COUNT(*) FROM concept_blocks").fetchall()[0][0]
    elog(f"  existing concept_blocks rows={existing_cb}")

    stocks_with_boards = set(r[0] for r in conn.execute(
        "SELECT DISTINCT symbol FROM concept_blocks").fetchall())
    missing_boards = [c for c in codes if c not in stocks_with_boards]
    elog(f"  missing boards: {len(missing_boards)} stocks")

    import pandas as pd
    total_maps = 0
    bt0 = time.time()
    NOW = time.strftime("%Y-%m-%d %H:%M:%S")

    def flush_boards(rows):
        if not rows:
            return 0
        df = pd.DataFrame(rows, columns=[
            'symbol', 'concept_type', 'concept_name', 'change_pct', 'source', 'updated_at'])
        conn.register('_em_boards', df)
        conn.execute(
            "INSERT OR REPLACE INTO concept_blocks "
            "(symbol, concept_type, concept_name, change_pct, source, updated_at) "
            "SELECT symbol, concept_type, concept_name, change_pct, source, updated_at "
            "FROM _em_boards")
        conn.unregister('_em_boards')
        mirror_dataframe('concept_blocks', df)
        return len(df)

    for idx, code in enumerate(missing_boards):
        if idx % 200 == 0:
            elapsed = time.time()-bt0; eta = (elapsed/(idx+1)*len(missing_boards)-elapsed) if idx else 0
            elog(f"  [{idx}/{len(missing_boards)}] boards: {total_maps} maps, eta {eta/60:.0f}m")

        try:
            result = fetch_concept_blocks(code)
            rows = [(code, "concept", n, None, "eastmoney", NOW) for _, n in result["concept"]]
            rows += [(code, "industry", n, None, "eastmoney", NOW) for _, n in result["industry"]]
            total_maps += flush_boards(rows)
        except Exception as e:
            pass

    elog(f"Task boards: DONE {total_maps} maps, {time.time()-bt0:.0f}s")
    done_tasks.add("boards")
    save_checkpoint(done_tasks)

    final_cb = conn.execute("SELECT COUNT(*) FROM concept_blocks").fetchall()[0][0]
    elog(f"Final: concept_blocks={final_cb}")

conn.close()
elog("=== Eastmoney Sync END ===")