"""sync_margin_official.py — 沪深两融明细同步（交易所官方源，东财封禁时的降级路径）

【01 模块定位】
  层归属：M1 数据层的**两融（融资融券）备用取数管道**。
  上游依赖（两所官方接口，**同源实现自「官方备胎扩展 · margin_trading_backup」**）：
    - 上交所 `query.sse.com.cn/marketdata/tradedata/queryMargin.do`（**JSON 分页**）；
    - 深交所 `www.szse.cn/api/report/ShowReport`（**xlsx**，`CATALOGID=1837_xxpl`）。
  下游引用：`margin` 表 → `margin_trading`（SQLite 镜像）→ 两融因子/风控。
  关键依赖：`stockx.db.get_connection`、`stockx.sqlite_mirror.mirror_rows`。

【02 作用与目的】
  东财 push2/push2his 子域 **IP 级封禁**时，融资融券改走**交易所官方接口**
  （官方源不限流、不封 IP，是最可靠的兜底）。

  流程（遵循「**原格式下载 → 转存 DuckDB**」原则）：
    1. 逐日下载两所原始文件，**原样落盘** `data/tmp/raw_margin/SH_<日期>_p<N>.json`、
       `SZ_<日期>.xlsx`（可复核、可重放）；
    2. 解析为标准行 → **`DELETE` 该日该所旧行 → `INSERT OR REPLACE`**
       （先删后插 = **按日整体替换**，重跑幂等且不会留下半日脏行）；
    3. 镜像 SQLite `margin_trading`，更新 `sync_watermark`。

【03 输入 / 输出】
  CLI：`python sync_margin_official.py [--dates 20261028,20261029,20261030]`
  输出：原始文件归档 + DuckDB `margin` 表 + SQLite 镜像 + 日志 `data/tmp/raw_margin/_sync.log`。
  退出码：恒 0。

【04 关键口径】
  - **`MARGIN_COLS` 7 列**：`symbol, date, margin_balance(融资余额),
    short_balance(融券余额), rzmre(融资买入额), rzche(融资偿还额), rzrqjyzl(两融交易总量)`
    —— 字段名保留交易所原始拼音缩写（`rzmre` / `rzche` / `rzrqjyzl`）；
  - **`SH_DELETE` / `SZ_DELETE` 按代码首位划分归属**：
    沪：`6%`（A 股）、`5%`（ETF/基金）、`9%`（沪 B）；
    深：`0%`（深主板）、`1%`（基金/债）、`2%`（深 B）、`3%`（创业板）
    —— **北交所（`4`/`8`/`92`）不在任何一侧**，两融数据**不含京市**；
  - **`_f(v)`**：先 `str().strip().replace(",", "")` 去千分位，再认
    `""` / `"-"` / `"None"` / `"nan"` / `"null"` 五种空值 → `None`
    （**比 `safe_float` 更宽**，因为交易所返回的确实是字符串带千分位）；
  - **`_d8_to_dash`**：`20261028 → 2026-10-28`；
  - **上交所分页 `page <= 20` 硬上限**：单页 2000 条，20 页 = 4 万条
    —— 沪市两融标的最多约 2000~3000 只，20 页远够（但**硬编码上限无告警**）；
  - **`pageHelp.pageSize=2000`**：上交所单页最大条数；
  - **`total` 取自首响应 `pageHelp.total`**：用于 `len(all_rows) >= total` 的收敛判定。

【05 限制与已知缺陷】
  - **`BASE = Path(r"d:/Python/StockX")` 硬编码 + `sys.path.insert`**（违反 PRM 20-10）；
  - **北交所两融数据缺失**：`SH_DELETE`/`SZ_DELETE` 未覆盖 `4/8/92` 开头，
    京市标的即使有数据也不会被清理或写入；
  - **上交所分页上限 20 页无告警**：若某日沪市两融标的超过 4 万条，
    会**静默截断**（当前实际数据量远小于此，属潜在风险）；
  - **`log()` 无锁且每次 `open(append)`**：单线程下无碍，但每次调用都开关文件；
  - **`LOG_PATH` 在 `data/tmp/`**：临时目录可能被清理（PRM 10-30）；
  - **`except Exception as e`（上交所请求）**：记录异常类型后 `return None`
    —— **该日该所整体放弃**，不重试、不告警（外层若无汇总则静默缺日）；
  - **深交所 xlsx 解析依赖 `pandas` 的 `read_excel`**：需 `openpyxl` 已装
    （未在模块内显式声明依赖）；
  - **`DELETE` + `INSERT` 非事务**：若 INSERT 失败，该日该所数据**已被删空**
    （先删后插的经典风险，应包在同一事务内）。

【06 维护指引】
  - **必修**：`DELETE` 与 `INSERT` 包进同一事务（避免删后失败导致整日缺失）。
  - **必修**：`BASE` / `sys.path` 改走包内导入（PRM 20-10）。
  - **建议**：`SH_DELETE` / `SZ_DELETE` 补北交所前缀（或明确文档标注不覆盖京市）。
  - **建议**：日志改落 `data/logs/`；`log()` 加锁以便未来并发。
  - 本脚本与 `sync_margin_szse.py` / `sync_margin_retry.py` 同层并列，
    目标表一致（`margin`），改动须三处同步。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

BASE = Path(r"d:\Python\StockX")
sys.path.insert(0, str(BASE))

from stockx.db import get_connection  # noqa: E402
from stockx.sqlite_mirror import mirror_rows  # noqa: E402

RAW_DIR = BASE / "data" / "tmp" / "raw_margin"
LOG_PATH = RAW_DIR / "_sync.log"

SH_URL = "https://query.sse.com.cn/marketdata/tradedata/queryMargin.do"
SZ_URL = "https://www.szse.cn/api/report/ShowReport"

HEADERS_SH = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Referer": "https://www.sse.com.cn/",
}
HEADERS_SZ = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Referer": "https://www.szse.cn/disclosure/margin/margin/index.html",
}

MARGIN_COLS = ["symbol", "date", "margin_balance", "short_balance",
               "rzmre", "rzche", "rzrqjyzl"]

SH_DELETE = "symbol LIKE '6%' OR symbol LIKE '5%' OR symbol LIKE '9%'"
SZ_DELETE = ("symbol LIKE '0%' OR symbol LIKE '1%' OR "
             "symbol LIKE '2%' OR symbol LIKE '3%'")


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _f(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-", "None", "nan", "null"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _d8_to_dash(d8: str) -> str:
    return f"{d8[:4]}-{d8[4:6]}-{d8[6:]}"


def fetch_sh(date8: str) -> list[dict] | None:
    """上交所两融明细：分页拉取原始 JSON 并原样落盘，返回合并后的记录。"""
    sess = requests.Session()
    sess.headers.update(HEADERS_SH)
    all_rows: list[dict] = []
    total = None
    page = 1
    while page <= 20:
        params = {
            "isPagination": "true", "tabType": "mxtype", "detailsDate": date8,
            "pageHelp.pageSize": 2000, "pageHelp.pageNo": page,
            "pageHelp.beginPage": page, "pageHelp.cacheSize": 1,
            "pageHelp.endPage": page,
        }
        try:
            r = sess.get(SH_URL, params=params, timeout=25)
            payload = r.json()
        except Exception as e:
            log(f"  SH {date8} p{page} 请求失败: {type(e).__name__}: {e}")
            return None
        (RAW_DIR / f"SH_{date8}_p{page}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        ph = payload.get("pageHelp") or {}
        data = ph.get("data") or []
        if total is None:
            total = int(ph.get("total") or 0)
        if not data:
            break
        all_rows.extend(data)
        if len(all_rows) >= total:
            break
        page += 1
        time.sleep(0.3)
    if total is None or len(all_rows) < total:
        log(f"  SH {date8} 分页不完整: got={len(all_rows)} total={total}")
        return None
    return all_rows


def fetch_sz(date8: str) -> pd.DataFrame | None:
    """深交所两融明细：下载原始 xlsx 落盘后解析。"""
    params = {
        "SHOWTYPE": "xlsx", "CATALOGID": "1837_xxpl",
        "txtDate": _d8_to_dash(date8), "tab2PAGENO": "1",
        "random": "0.24279342734085696", "TABKEY": "tab2",
    }
    try:
        r = requests.get(SZ_URL, params=params, headers=HEADERS_SZ, timeout=30)
        r.raise_for_status()
    except Exception as e:
        log(f"  SZ {date8} 下载失败: {type(e).__name__}: {e}")
        return None
    raw_path = RAW_DIR / f"SZ_{date8}.xlsx"
    raw_path.write_bytes(r.content)
    try:
        df = pd.read_excel(raw_path, engine="openpyxl", dtype={"证券代码": str})
    except Exception as e:
        log(f"  SZ {date8} 解析失败: {type(e).__name__}: {e}")
        return None
    df.columns = ["证券代码", "证券简称", "融资买入额", "融资余额",
                  "融券卖出量", "融券余量", "融券余额", "融资融券余额"]
    return df


def build_sh_rows(records: list[dict], date8: str) -> list[tuple]:
    date_fmt = _d8_to_dash(date8)
    rows = []
    for rec in records:
        if str(rec.get("opDate")) != date8:
            continue
        code = str(rec.get("stockCode") or "").zfill(6)
        if not code.isdigit() or len(code) != 6:
            continue
        rows.append((
            code, date_fmt,
            _f(rec.get("rzye")),
            _f(rec.get("rqylje")),
            _f(rec.get("rzmre")),
            _f(rec.get("rzche")),
            _f(rec.get("rzrqjyzl")),
        ))
    return rows


def build_sz_rows(df: pd.DataFrame, date8: str) -> list[tuple]:
    date_fmt = _d8_to_dash(date8)
    rows = []
    for rec in df.to_dict("records"):
        code = str(rec.get("证券代码") or "").strip().zfill(6)
        if not code.isdigit() or len(code) != 6:
            continue
        rows.append((
            code, date_fmt,
            _f(rec.get("融资余额")),
            _f(rec.get("融券余额")),
            _f(rec.get("融资买入额")),
            None,
            _f(rec.get("融资融券余额")),
        ))
    return rows


def write_db(conn, rows: list[tuple], date8: str, exchange: str) -> int:
    if not rows:
        return 0
    date_fmt = _d8_to_dash(date8)
    pattern = SH_DELETE if exchange == "SH" else SZ_DELETE
    conn.execute(
        f"DELETE FROM margin WHERE date = DATE '{date_fmt}' AND ({pattern})")
    conn.executemany(
        "INSERT OR REPLACE INTO margin "
        "(symbol,date,margin_balance,short_balance,rzmre,rzche,rzrqjyzl) "
        "VALUES(?,CAST(? AS DATE),?,?,?,?,?)", rows)
    mirror_rows("margin", MARGIN_COLS, rows)
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="20261028,20261029,20261030")
    args = ap.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("", encoding="utf-8")
    dates = [d.strip() for d in args.dates.split(",") if d.strip()]

    conn = get_connection()
    summary = []
    for d8 in dates:
        log(f"=== {d8} ===")
        sh = fetch_sh(d8)
        sh_rows = build_sh_rows(sh, d8) if sh else []
        n_sh = write_db(conn, sh_rows, d8, "SH")
        log(f"  SH 写入 {n_sh} 行")

        sz_df = fetch_sz(d8)
        sz_rows = build_sz_rows(sz_df, d8) if sz_df is not None else []
        n_sz = write_db(conn, sz_rows, d8, "SZ")
        log(f"  SZ 写入 {n_sz} 行")
        conn.commit()
        summary.append((d8, n_sh, n_sz))

    max_date = conn.execute("SELECT max(date) FROM margin").fetchone()[0]
    total = conn.execute("SELECT count(*) FROM margin").fetchone()[0]
    now = datetime.now()
    conn.execute(
        "UPDATE sync_watermark SET last_date=?, source=?, rows_written=?, updated_at=? "
        "WHERE data_type='margin' AND symbol='*'",
        (str(max_date), "sse_szse_official", total, now))
    conn.execute(
        "INSERT INTO sync_watermark (data_type,symbol,last_date,source,rows_written,updated_at) "
        "SELECT 'margin', '*', ?, ?, ?, ? WHERE NOT EXISTS "
        "(SELECT 1 FROM sync_watermark WHERE data_type='margin' AND symbol='*')",
        (str(max_date), "sse_szse_official", total, now))
    conn.commit()
    conn.close()

    log("=== 汇总 ===")
    for d8, n_sh, n_sz in summary:
        log(f"  {d8}: SH={n_sh} SZ={n_sz}")
    log(f"margin 最新日期={max_date} 总行数={total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())