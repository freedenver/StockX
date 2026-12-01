"""sync_fund_flow_v3.py — 全市场资金流快照同步（东财 clist 单次批拉，写 fund_flow_v3 CSV）

【01 模块定位】
  层归属：M1 数据层的**资金流快照管道**（写 `data/fund_flow_v3/{code}.csv`）。
  上游依赖：东财 `push2.eastmoney.com/api/qt/clist/get`（**全市场分页批拉**）。
  下游引用：`sync_fundflow_to_db.py`（CSV → `fund_flow_daily`）
           → 资金流因子（SSM 20-10 资金流调节）。
  同层替代关系：**替代 `sync_fund_flow_v2.py` 的逐股 AKShare/EM 直连方案**
           —— 逐股方案在东财 IP 封禁下会大面积失败，批拉方案单次调用即可覆盖全市场。

【02 作用与目的】
  用 `requests.Session` **keep-alive** 保持连接，一次分页调用拉取全市场约 5500 只
  个股当日资金流，解决「逐股请求 → 触发东财 IP 封禁」的问题。

  设计要点：
    1. **批拉而非逐只**：全市场约 56 页（`pz=100`），相比逐只 5500 次请求，
       请求量降两个数量级；
    2. **`fid=f62&po=1`**：按主力净流入降序，**首几页即热点股**（便于快速查看）；
    3. **`_ts_to_date(f124)`**：用接口返回的**数据时间戳**推导交易日，
       而非系统当前日 —— 避免盘前/盘后跑错日期（比 v2 更稳）；
    4. **分页重试 3 次，退避 3/6 秒**；某页彻底失败则 **break 终止全量**
       （避免拿到残缺快照）。

【03 输入 / 输出】
  CLI：无参数（作为脚本执行即全量同步）。
  输出：`data/fund_flow_v3/{code}.csv`（11 列，见 `_CSV_HEADER`）
       + 日志 `data/_sync_fundflow_v3.log`（logging，同时输出 stdout）。
  退出码：恒 0。

【04 关键口径】
  - **`_CLIST_FIELDS` 字段映射**（东财 f 码 → 本表列）：
    `f12=代码`、`f14=名称`、`f62=主力净额`、`f66=超大单净额`、`f69=超大单占比`、
    `f72=大单净额`、`f75=大单占比`、`f78=中单净额`、`f81=中单占比`、
    `f84=小单净额`、`f87=小单占比`、`f184=主力净占比`、`f124=时间戳`；
  - **`_CLIST_MARKETS`**：`m:0+t:6`（深主板）+ `m:0+t:80`（创业板）
    + `m:1+t:2`（沪主板）+ `m:1+t:23`（科创板）
    —— **不含北交所**（东财 clist 的京市板块码未纳入，京市资金流缺口需另路补）；
  - **`fltt=2`**：返回浮点原值（非缩放整数）；`invt=2` 为接口固定参数；
  - **`_CSV_HEADER` 11 列无 `code` 列**：代码由**文件名**（`{code}.csv`）承载
    —— 与 `sync_fund_flow_sina.py` 的 `fund_flow_v3` 同格式（可互相覆盖写）；
  - **`_safe_float` 失败返回 `None`**（不填 0，fail-closed）；
  - **`pz=100`**：单页 100 条，全市场约 56 页；
  - **`_ts_to_date` 空时间戳返回 `''`**：空日期行后续会被 `sync_fundflow_to_db` 跳过。

【05 限制与已知缺陷】
  - **`logging.basicConfig` 在导入期执行**：作为库 import 会**改写全局 logging 配置**
    （且 `FileHandler` 指向固定文件，多次 import 会重复挂 handler）；
  - **`os.path.join(DATA_DIR, "_sync_fundflow_v3.log")` 的目录可能不存在**：
    `data/` 缺失时 `FileHandler` 构造即抛异常（导入期崩溃）；
  - **`except Exception` 只记 `warning` 不分类**：限流/超时/JSON 结构变化无法区分；
  - **某页失败即 `break`**：**静默产出残缺快照**（只拉前 N 页就写盘），
    下游无法从数据本身察觉「今天只同步了 30% 的股票」；
  - **不含北交所**：京市资金流永久缺失（`_CLIST_MARKETS` 未含 `m:0+t:81` 等京市码）；
  - **无交易日校验**：非交易日运行时 `f124` 仍是上一交易日 → 会重复写同一日数据
    （CSV 侧按 `date` 去重可挡，但无显式提示）；
  - **`requests` 无 `Retry` 适配器**：手写循环未处理 `429` 的 `Retry-After`；
  - **无 `data/` 目录创建**：首次运行在干净环境会失败。

【06 维护指引】
  - **必修**：`logging.basicConfig` 移入 `main()`，避免导入期副作用。
  - **必修**：分页失败改为「记录已拿页数 + 低于阈值则整体放弃」，
    禁止静默写残缺快照。
  - **必修**：`_CLIST_MARKETS` 补北交所板块码（或明确在文档标注「京市资金流不覆盖」）。
  - **建议**：`FileHandler` 前先 `os.makedirs(DATA_DIR, exist_ok=True)`。
  - 本脚本与 `sync_fund_flow_v2.py` / `sync_fund_flow_sina.py` 同层并列，
    但**输出目录 `fund_flow_v3/` 与 sina 版重叠** —— 两者混跑会互相覆盖，
    运维时**必须二选一**（见 `docs/data_pipeline.md`）。
"""
import os, sys, time, csv, logging
from datetime import datetime
from collections import defaultdict

import requests

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")

_CLIST_FIELDS = "f12,f14,f62,f66,f69,f72,f75,f78,f81,f84,f87,f184,f124"
_CLIST_MARKETS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
_CLIST_BASE = (
    "https://push2.eastmoney.com/api/qt/clist/get"
    "?ut=bd1d9ddb04089700cf9c27f6f7426281"
    "&fltt=2&invt=2&fid=f62&po=1&np=1"
    f"&fs={_CLIST_MARKETS}"
    f"&fields={_CLIST_FIELDS}"
)

_CSV_HEADER = [
    "date", "main_amount", "main_pct",
    "super_amount", "super_pct",
    "big_amount", "big_pct",
    "mid_amount", "mid_pct",
    "sml_amount", "sml_pct",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.FileHandler(
            os.path.join(DATA_DIR, "_sync_fundflow_v3.log"), encoding="utf-8"
        ),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
def _safe_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ts_to_date(ts):
    """f124 Unix 秒级时间戳 → yyyymmdd"""
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts)).strftime("%Y%m%d")


# ---------------------------------------------------------------------------
def fetch_all() -> list[dict]:
    """分页拉取全市场当日资金流，返回 [{code, date, main_amount, ...}, ...]"""
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
        ),
        "Referer": "https://data.eastmoney.com/zjlx/",
        "Accept": "*/*",
    })

    page, pz = 1, 100
    rows = []
    max_retry = 3

    while True:
        url = f"{_CLIST_BASE}&pn={page}&pz={pz}"
        ok = False
        for attempt in range(max_retry):
            try:
                resp = session.get(url, timeout=30)
                data = resp.json()
                ok = True
                break
            except Exception:
                wait = 3 * (attempt + 1)
                if attempt < max_retry - 1:
                    log.warning("page=%d attempt=%d failed, retry in %ds", page, attempt + 1, wait)
                    time.sleep(wait)
        if not ok:
            log.error("page=%d failed after %d retries, aborting", page, max_retry)
            break

        diff = (data.get("data") or {}).get("diff") or []
        total = (data.get("data") or {}).get("total", 0)
        log.info("page=%3d/%d  got %d rows  (cumulative=%d)",
                 page, (total + pz - 1) // pz, len(diff), len(rows) + len(diff))

        for item in diff:
            code = str(item.get("f12", "")).strip()
            if len(code) != 6:
                continue
            date_ = _ts_to_date(item.get("f124", 0))
            if not date_:
                continue
            rows.append({
                "code":       code,
                "date":       date_,
                "main_amount": _safe_float(item.get("f62")),
                "main_pct":    _safe_float(item.get("f184")),
                "super_amount": _safe_float(item.get("f66")),
                "super_pct":    _safe_float(item.get("f69")),
                "big_amount":   _safe_float(item.get("f72")),
                "big_pct":      _safe_float(item.get("f75")),
                "mid_amount":   _safe_float(item.get("f78")),
                "mid_pct":      _safe_float(item.get("f81")),
                "sml_amount":   _safe_float(item.get("f84")),
                "sml_pct":      _safe_float(item.get("f87")),
            })

        if not diff or page * pz >= total:
            break
        page += 1
        time.sleep(2.0)   # 页间延迟，避免触发 CDN 限流

        if page % 20 == 0:
            log.info("cooldown 5s at page=%d", page)
            time.sleep(5.0)

    session.close()
    return rows


# ---------------------------------------------------------------------------
def save_to_csv(rows: list[dict]):
    """按 code 分文件写入 data/fund_flow_v3/{code}.csv"""
    out_dir = os.path.join(DATA_DIR, "fund_flow_v3")
    os.makedirs(out_dir, exist_ok=True)

    by_code = defaultdict(list)
    for r in rows:
        by_code[r["code"]].append(r)

    written_codes = 0
    new_rows_total = 0

    for code, recs in sorted(by_code.items()):
        csv_path = os.path.join(out_dir, f"{code}.csv")
        existing_dates = set()
        if os.path.exists(csv_path):
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                next(reader, None)  # skip header
                for row in reader:
                    if row:
                        existing_dates.add(row[0])

        new_recs = [r for r in recs if r["date"] not in existing_dates]
        if not new_recs and os.path.exists(csv_path):
            continue

        written_codes += 1
        new_rows_total += len(new_recs)
        with open(csv_path, "a" if os.path.exists(csv_path) else "w",
                  encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
                writer.writerow(_CSV_HEADER)
            for r in sorted(new_recs, key=lambda x: x["date"]):
                writer.writerow([
                    r["date"], r["main_amount"], r["main_pct"],
                    r["super_amount"], r["super_pct"],
                    r["big_amount"], r["big_pct"],
                    r["mid_amount"], r["mid_pct"],
                    r["sml_amount"], r["sml_pct"],
                ])

    log.info("saved: %d codes, %d new rows → %s", written_codes, new_rows_total, out_dir)


# ---------------------------------------------------------------------------
def main():
    t0 = time.time()
    log.info("=== sync_fund_flow_v3    %s ===", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    rows = fetch_all()
    log.info("fetched %d rows in %.0fs", len(rows), time.time() - t0)
    if rows:
        save_to_csv(rows)
    else:
        log.warning("no data fetched, nothing saved")
    log.info("done in %.1fs", time.time() - t0)


if __name__ == "__main__":
    main()