"""sync_financial_robust.py — 全市场财报三表同步（生产加固版：重试 + 断点 + 限速）

【01 模块定位】
  层归属：M1 数据层的**财报同步脚本（加固版）**（运维目录 `scripts/`）。
  与 `sync_all_financial.py` 的关系：**同一数据源（新浪财报接口）、同一落点
  （`financials_raw` EAV 表）、同一口径（三表 × 最近 8 期）**，
  区别在于本脚本增加了三层生产级保护（见 02 节）——
  **两者功能重复，属「同一任务的两次实现」**（见 05 节）。

  上游依赖：`stockx.db.get_connection`、新浪财经
  `CompanyFinanceService.getFinanceReport2022`。

【02 作用与目的】
  生产加固的四个特性（模块头原文）：
    1. **resume-safe（断点安全）**：`has_data(conn, code)` 判定该股是否已有财报，
       已有则 `skipped` 跳过 —— **股票级断点**（优于 `sync_all_eastmoney.py` 的任务级）；
    2. **auto-flush logging（日志即时刷盘）**：`Logger` 每次 `log()` 后
       `self.f.flush()`，进程崩溃前的日志不丢；
    3. **per-stock skip**：单票处理粒度，不因一只失败拖垮整批；
    4. **comprehensive error handling**：`fetch_financial` 内置 `retries=2`
       重试（HTTP 非 200 与异常均退避 `1 + attempt*2` 秒）。

  进度反馈：每 200 只打印 `skip / ins / err / 速度(stk/s) / ETA(min)`，
  速度与 ETA 由 `已处理数 / 已耗时` 推算。

【03 输入 / 输出】
  CLI：`python scripts/sync_financial_robust.py`（无参数，末尾直接调 `sync_all()`）。
  输入：`securities` 表全部 `symbol`。
  输出：日志 `data/financial_sync_v3.log`（**`open(path, "w")` 覆盖写**，非追加）
        + `financials_raw` 表写入。
  退出码：恒 0。

【04 关键口径】
  - **`BATCH_COMMIT = 20` 定义但从未使用**（死常量，见 05 节）；
  - **`REPORT_CONFIG` 三表**（`lrb` 利润 / `fzb` 资产负债 / `llb` 现金流），
    **第三元素 `category` 依然未被使用**（与 `sync_all_financial.py` 相同的死字段）；
  - **`has_data` 用 `SELECT 1 ... LIMIT 1`**：只要该股有**任意一行**财报即判为已同步，
    **部分成功（只有利润表）的股票会被永久跳过**（判定粒度不足）；
  - **`INSERT OR IGNORE`**：与 `sync_all_financial.py` 相同，
    **财报修订（重述）后旧值不更新**；
  - **`time.sleep(0.15)` 每票固定间隔**：约 5000 只 × 0.15s ≈ 12.5 分钟纯等待，
    另加三次请求的 RTT；
  - **`get_prefix()` 的简化版**：**去掉了 `sh/sz/bj` 前缀与 `lo.startswith` 判断**
    （相比 `sync_all_boards.py` 的完整版**少了一整段逻辑**），
    只保留「后缀 → 代码段」判定 —— **四处实现中出现第五种变体**；
  - **`retries=2` 的退避**：`time.sleep(1 + attempt * 2)`（1s / 3s）；
  - **数值解析失败 `continue`**（丢弃该科目）；`yoy` 解析失败保持 `None`。

【05 限制与已知缺陷】
  - **无 `if __name__ == '__main__'` 保护**：末尾直接 `sync_all()` + `log.close()`，
    **import 本模块即触发全市场同步**（导入期副作用）；
  - **`Logger(LOG_FILE)` 在模块顶层构造**：`open(path, "w")` 在**导入期就截断日志**，
    且句柄在模块级持有（无 `try/finally` 保护，异常退出可能不 `close()`）；
  - **`open(path, "w")` 覆盖写**：**每次运行清空历史日志**（与
    `sync_all_eastmoney.py` 的追加写不一致，排障时看不到上一次的记录）；
  - **`has_data` 粒度过粗**：只要有一行就跳过，
    **三表不全的股票永远不会被补齐**；
  - **`INSERT OR IGNORE`**：财报重述不生效（与 `sync_all_financial.py` 同问题）；
  - **`BATCH_COMMIT = 20` 死常量**；`REPORT_CONFIG` 的 `category` 死字段；
  - **`import re` 在函数内导入但未使用**（死导入）；
  - **`get_prefix()` 第五种变体**（缺 `sh/sz/bj` 前缀判定）：
    若传入 `sh600000` 这类已带前缀的代码，会走 `else` 分支误判为 `sz`；
  - **`except Exception: pass`（`has_data` 调用处）**：
    查询异常时**静默继续处理该股**（可能重复拉取，但不丢数据）；
  - **`except Exception as e` 只记前 10 条错误**（`if errors <= 10`）：
    后续错误只计数不记详情；
  - **`sync_all_financial.py` 与本脚本**：**同一任务的两份实现**，
    口径（重试/断点/日志）不同，**长期双跑会导致两套补数行为不一致**；
  - **`LOG_FILE` 路径硬编码 `d:/Python/StockX/data/...`**（违反 PRM 20-10）。

【06 维护指引】
  - **必修**：与 `sync_all_financial.py` **合并为一份实现**
    （保留本脚本的重试/断点/日志特性），删除重复脚本。
  - **必修**：`Logger` 与 `sync_all()` 调用移入 `main()` + `if __name__ == '__main__':`。
  - **必修**：日志改**追加写**（`"a"`），保留历史；或按日期分文件。
  - **必修**：`has_data` 改为**三表齐全**判定（`COUNT(DISTINCT 报表类型) = 3`）。
  - **必修**：`INSERT OR IGNORE` 改「同键值不同则 UPDATE」，或定期重刷最近 2 期。
  - **必修**：`LOG_FILE` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **建议**：删除 `BATCH_COMMIT` / `category` / `import re` 三处死代码；
    `get_prefix()` 统一为共享模块的完整版。
"""
import requests, time, os, sys, datetime, traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

LOG_FILE = r'd:\Python\StockX\data\financial_sync_v3.log'
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
BATCH_COMMIT = 20

class Logger:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")
        self.f.write(f"=== Financial Sync Start: {datetime.datetime.now()} ===\n")
        self.f.flush()
    def log(self, msg):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()
    def close(self):
        self.f.close()

log = Logger(LOG_FILE)

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

def get_prefix(code):
    c = str(code).strip().upper()
    if '.' in c:
        c, sfx = c.split('.')
        if sfx in ('SH', 'XSHG'): return 'sh'
        if sfx in ('SZ', 'XSHE'): return 'sz'
        if sfx in ('BJ'): return 'bj'
    if c.startswith('92'): return 'bj'
    if c in ('000300','000905','000016','000688','000852','000010'): return 'sh'
    if c.startswith(('5','6','9')): return 'sh'
    if c.startswith(('4','8')): return 'bj'
    return 'sz'

def fetch_financial(code, report_type, retries=2):
    prefix = get_prefix(code)
    paper_code = f"{prefix}{code}"
    url = "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022"
    params = {"paperCode": paper_code, "source": report_type, "type": "0", "page": "1", "num": "8"}
    for attempt in range(retries):
        try:
            r = SESSION.get(url, params=params, headers={"User-Agent": UA}, timeout=20)
            if r.status_code != 200:
                if attempt < retries - 1:
                    time.sleep(1 + attempt * 2)
                    continue
                return []
            j = r.json() or {}
            break
        except Exception:
            if attempt < retries - 1:
                time.sleep(1 + attempt * 2)
                continue
            return []
    report_list = ((j.get("result") or {}).get("data") or {}).get("report_list") or {}
    rows = []
    for period in sorted(report_list.keys(), reverse=True)[:8]:
        obj = report_list[period]
        report_date = f"{period[:4]}-{period[4:6]}-{period[6:8]}"
        for it in (obj.get("data") or []):
            if not it:
                continue
            title = it.get("item_title", "")
            value = it.get("item_value")
            if not title or value is None:
                continue
            try:
                val = float(str(value).replace(",", ""))
            except:
                continue
            yoy = None
            try:
                yoy_raw = it.get("item_tongbi")
                if yoy_raw not in (None, "", "None"):
                    yoy = float(str(yoy_raw).replace(",", ""))
            except:
                pass
            rows.append({"report_date": report_date, "item_name": title, "item_value": val, "yoy_change": yoy})
    return rows

def sf(v):
    if v is None or v == '' or v == 'None': return None
    try: return float(v)
    except: return None

# ==========================================
def has_data(conn, code):
    return conn.execute(
        "SELECT 1 FROM financials_raw WHERE symbol=? LIMIT 1", (code,)).fetchall() != []

def sync_all():
    conn = get_connection()

    codes = [r[0] for r in conn.execute(
        "SELECT symbol FROM securities ORDER BY symbol").fetchall()]
    log.log(f"Total stocks: {len(codes)}")

    REPORT_CONFIG = [
        ("lrb", "利润表", "profit"),
        ("fzb", "资产负债表", "balance"),
        ("llb", "现金流量表", "cashflow"),
    ]

    import pandas as pd
    import re

    total_inserted = 0
    errors = 0
    skipped = 0
    start_time = time.time()

    def flush(rows):
        if not rows:
            return 0
        df = pd.DataFrame(rows, columns=[
            "symbol", "report_date", "item_code", "value", "yoy_change"])
        df["report_date"] = pd.to_datetime(df["report_date"], errors="coerce").dt.date
        df = df.dropna(subset=["report_date"])
        if df.empty:
            return 0
        conn.register("_fin_batch", df)
        conn.execute(
            "INSERT OR IGNORE INTO financials_raw "
            "(symbol, report_date, item_code, value, yoy_change) "
            "SELECT symbol, CAST(report_date AS DATE), item_code, value, yoy_change "
            "FROM _fin_batch")
        conn.unregister("_fin_batch")
        return len(df)

    for idx, code in enumerate(codes):
        try:
            if has_data(conn, code):
                skipped += 1
                if idx % 500 == 0 or idx == len(codes) - 1:
                    elapsed = time.time() - start_time
                    rate = (idx + 1) / elapsed if elapsed > 0 else 0
                    eta = (len(codes) - idx - 1) / rate if rate > 0 else 0
                    log.log(f"  [{idx+1}/{len(codes)}] skip={skipped} ins={total_inserted} err={errors} | {rate:.1f} stk/s | ETA={eta/60:.0f}min")
                continue
        except Exception:
            pass

        stock_inserted = 0
        batch = []
        for api_type, type_name, category in REPORT_CONFIG:
            try:
                rows = fetch_financial(code, api_type)
                if not rows:
                    continue
                for row in rows:
                    val = sf(row["item_value"])
                    if val is None:
                        continue
                    batch.append((
                        code, row["report_date"], row["item_name"],
                        val, sf(row.get("yoy_change"))))
            except Exception as e:
                errors += 1
                if errors <= 10:
                    log.log(f"  [ERR] {code} {type_name}: {e}")

        if batch:
            try:
                stock_inserted = flush(batch)
            except Exception as e:
                errors += 1
                if errors <= 10:
                    log.log(f"  [ERR] flush {code}: {e}")
                stock_inserted = 0
        total_inserted += stock_inserted

        if (idx + 1) % 200 == 0 or idx == len(codes) - 1:
            elapsed = time.time() - start_time
            rate = (idx + 1) / elapsed if elapsed > 0 else 0
            eta = (len(codes) - idx - 1) / rate if rate > 0 else 0
            log.log(f"  [{idx+1}/{len(codes)}] skip={skipped} ins={total_inserted} err={errors} | {rate:.1f} stk/s | ETA={eta/60:.0f}min")

        time.sleep(0.15)

    conn.close()
    
    elapsed = time.time() - start_time
    log.log(f"\n=== DONE! Stocks: {len(codes)}, Skipped: {skipped}, Inserted: {total_inserted}, Errors: {errors}, Time: {elapsed/60:.1f}min ===")

sync_all()
log.close()