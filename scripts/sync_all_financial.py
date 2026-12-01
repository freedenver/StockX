"""sync_all_financial.py — 全市场财报三表同步（新浪财经 EAV 落地）

【01 模块定位】
  层归属：M1 数据层的**财报同步脚本**（运维目录 `scripts/`）。
  上游依赖：`stockx.db.get_connection`、新浪财经
  `CompanyFinanceService.getFinanceReport2022`（**低风控风险接口**）。
  落点：DuckDB `financials_raw` 表（**EAV 竖表**：`symbol / report_date /
  item_code / value / yoy_change`，每个科目一行）。

【02 作用与目的】
  为全市场每只股票拉取**三张报表**并落库：
    `lrb` 利润表 / `fzb` 资产负债表 / `llb` 现金流量表，
  每张表取 **最近 8 个报告期**（`num=8`，约 2 年）。
  科目以**中文科目名**（`item_title`）作为 `item_code` 存入 ——
  **这正是 `_uzi_local_eval.py` 用中文常量（`REV` / `NP_PARENT` 等）
  逐字匹配的来源**（链路强耦合，科目改名即双端同时断）。

  增量策略：查 `financials_raw` 已有 `symbol`，**只补缺失的股票**。

【03 输入 / 输出】
  CLI：`python scripts/sync_all_financial.py`（无参数）。
  输入：`securities` 表全部 `symbol`。
  输出：控制台进度（每 50 只打印）+ `financials_raw` 表写入。
  退出码：恒 0。

【04 关键口径】
  - **`REPORT_CONFIG`**：`("lrb", 利润表, "profit")` / `("fzb", 资产负债表, "balance")`
    / `("llb", 现金流量表, "cashflow")` —— **第三个元素 `category` 取了但未使用**
    （残留字段，见 05 节）；
  - **`report_list` 排序 `sorted(keys, reverse=True)[:num]`**：
    报告期键形如 `20260930`，**按字符串降序即按时间降序**，取最近 8 期；
  - **`report_date` 由 `period` 切片**：`f"{period[:4]}-{period[4:6]}-{period[6:8]}"`
    —— 依赖新浪固定 `YYYYMMDD` 格式，格式变更即日期错乱；
  - **数值清洗**：`float(str(value).replace(",", ""))` 去千分位；
    **解析失败 `except: pass` 静默丢弃该科目**（不计数、不告警）；
  - **`yoy_change`**：取 `item_tongbi`（同比），**空值保持 `None`**（不填 0）；
  - **`INSERT OR IGNORE`**：以 `(symbol, report_date, item_code)` 为键，
    **已存在的科目不覆盖** —— 重跑幂等，但**财报修订后的值也不会更新**
    （见 05 节）；
  - **批量 `conn.register` + `INSERT ... SELECT`**：单票一次批量写。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 即发起全市场请求（导入期副作用）；
  - **`except: pass`（数值解析）**：科目值解析失败**静默丢弃**，
    落库后表现为「该科目不存在」，**无法区分「无此科目」与「解析失败」**；
  - **`except Exception as e: return []`（`sina_financial_report`）**：
    单票整表请求失败静默返回空，最终表现为「该股无财报」；
  - **`INSERT OR IGNORE` 导致财报修订不生效**：
    上市公司重述报表（追溯调整）后，旧值永久留存 ——
    **财报数据存在「首次入库即锁定」的口径风险**；
  - **`REPORT_CONFIG` 的 `category` 字段未被使用**：死字段；
  - **`get_prefix()` 与 `sync_all_boards.py` / `sync_all_snapshot.py`
    三处重复实现**（代码复制）；
  - **`sf()` 函数在 `flush` 路径上冗余**（`item_value` 已先转 float，
    再 `sf()` 二次转换，属重复保护）；
  - **`errors` 变量累加但结尾未汇总打印**（算了不用）；
  - **无断点续跑记录**：靠「`symbol` 是否出现在 `financials_raw`」判定，
    **部分成功的股票（只拿到利润表）不会被补全**（判定粒度是「有无任何行」）；
  - **`sys.stdout.reconfigure` 在导入期执行**；`sys.path.insert` 依赖脚本位置。

【06 维护指引】
  - **必修**：全流程包进 `main()` + `if __name__ == '__main__':`。
  - **必修**：数值解析失败与请求失败**都要计数并输出汇总**（当前全静默）。
  - **必修**：`INSERT OR IGNORE` 改为「同键值不同则 UPDATE」，
    或定期按 `report_date` 重刷最近 2 期，避免财报修订被锁死。
  - **必修**：`get_prefix()` 抽到共享工具模块（三处复用）。
  - **建议**：删除 `REPORT_CONFIG` 的 `category` 死字段。
  - **建议**：完整性判定改为「三表都齐」才算已同步。
"""
import requests, time, os, sys, re, json
sys.stdout.reconfigure(encoding='utf-8')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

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

def sina_financial_report(code, report_type="lrb", num=8):
    """Fetch financial report from Sina. report_type: lrb/fzb/llb (利润/负债/现金流).
    Uses correct API: CompanyFinanceService.getFinanceReport2022"""
    prefix = get_prefix(code)
    paper_code = f"{prefix}{code}"
    url = "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022"
    params = {
        "paperCode": paper_code,
        "source": report_type,
        "type": "0",
        "page": "1",
        "num": str(num),
    }
    headers = {"User-Agent": UA}
    try:
        r = SESSION.get(url, params=params, headers=headers, timeout=15)
        j = (r.json() or {})
    except Exception as e:
        return []

    report_list = ((j.get("result") or {}).get("data") or {}).get("report_list") or {}
    rows = []
    for period in sorted(report_list.keys(), reverse=True)[:num]:
        obj = report_list[period]
        report_date = f"{period[:4]}-{period[4:6]}-{period[6:8]}"
        for it in (obj.get("data") or []):
            if not it:
                continue
            title = it.get("item_title", "")
            value = it.get("item_value")
            if title and value is not None:
                try:
                    rows.append({
                        "report_date": report_date,
                        "item_name": title,
                        "item_value": float(str(value).replace(",", "")),
                        "yoy_change": float(str(it.get("item_tongbi", "")).replace(",", "")) if it.get("item_tongbi") not in (None, "") else None,
                    })
                except:
                    pass
    return rows

def sf(v):
    if v is None or v == '' or v == 'None': return None
    try: return float(v)
    except: return None

conn = get_connection()

# Get all stock codes
codes = [r[0] for r in conn.execute(
    "SELECT symbol FROM securities ORDER BY symbol").fetchall()]
print(f"Total stocks: {len(codes)}")

# Check which stocks already have financial data
existing = set(r[0] for r in conn.execute(
    "SELECT DISTINCT symbol FROM financials_raw").fetchall())
missing = [c for c in codes if c not in existing]
print(f"Already have financials: {len(existing)}")
print(f"Need to fetch: {len(missing)}")

REPORT_CONFIG = [
    ("lrb", "利润表", "profit"),
    ("fzb", "资产负债表", "balance"),
    ("llb", "现金流量表", "cashflow"),
]

import pandas as pd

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

total_inserted = 0
errors = 0

for idx, code in enumerate(missing):
    if idx % 50 == 0:
        print(f"  [{idx}/{len(missing)}] Processing... ({total_inserted} items so far)")

    batch = []
    for api_type, type_name, category in REPORT_CONFIG:
        try:
            rows = sina_financial_report(code, api_type)
            if not rows:
                continue
            for row in rows:
                item_value = sf(row["item_value"])
                if item_value is None:
                    continue
                batch.append((
                    code, row["report_date"], row["item_name"],
                    item_value, sf(row.get("yoy_change"))))
        except Exception as e:
            errors += 1

    try:
        total_inserted += flush(batch)
    except Exception as e:
        errors += 1

    time.sleep(0.15)  # light delay between stocks

conn.close()
print(f"\nDone! Inserted: {total_inserted} financial data rows, Errors: {errors}")