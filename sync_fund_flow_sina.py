"""sync_fund_flow_sina.py — 全市场个股资金流同步（新浪备用源，含原始 JSON 归档）

【01 模块定位】
  层归属：M1 数据层的**资金流备用取数管道**（东财被封时的降级路径）。
  上游依赖：新浪 `vip.stock.finance.sina.com.cn/quotes_service` 两个端点
           （`MoneyFlow.ssi_ssfx_flzjtj` 当日四档 / `MoneyFlow.ssl_qsfx_zjlrqs` 日度历史）。
  下游引用：`fund_flow_daily` / `capital_flow` 两表 → 资金流因子
           （`analyzer/factors/capital.py`）→ SSM 20-10 资金流调节。
  关键依赖：`stockx.db.get_connection`、`stockx.sqlite_mirror.mirror_rows`。

【02 作用与目的】
  东财 push2/push2his 子域出现 **IP 级封禁（RemoteDisconnected）** 时，
  按「备用源速查 & 降级策略」切到新浪，**三层落地**：

    1. **原始 JSON 归档**：`data/tmp/fund_flow_sina/<yyyymmdd>/<code>.json`
       —— 先落原样文本，**再解析**（可复核、可重放，避免"解析后才存"的不可回溯）；
    2. **CSV 层双写**（保持既有列格式，两套目录各写一份）：
       - `data/fund_flow_v3/{code}.csv` → `date,main_amount,...`（11 列）；
       - `data/csv/a_capital_flow/{code}.csv` → `code,date,main_net_inflow,...`（9 列）；
    3. **DuckDB UPSERT + SQLite 镜像**：`fund_flow_daily` + `capital_flow`。

  原则：**原格式下载 → 转存 DuckDB**（不在下载环节做口径换算）。

【03 输入 / 输出】
  CLI：`python sync_fund_flow_sina.py [--limit N] [--workers 10]`
  输出：原始 JSON 归档 + 两套 CSV + DuckDB 两表 + 日志 `_sync.log`（在归档目录内）。
  退出码：恒 0。

【04 关键口径】
  - **`sina_prefix`**：`92/8/4 → bj`、`6/9 → sh`、**其余 `sz`**
    —— 新浪**支持**北交所（与腾讯不同），故本源可覆盖京市；
    注意 `9xxxxx` 归 `sh`（沪 B 股口径，与 A 股混同）；
  - **两个端点各取 5 条历史**（`num=5`）：只够补最近 5 个交易日，
    **更早历史需另路补**；
  - **`fetch_raw` 双请求同时成功才算成功**（`r1` 与 `r2` 都 200）：
    单端点失败整只重试，重试间隔 `0.2*(attempt+1)`（0.2/0.4/0.6 秒，共 3 次）；
  - **`_f(v)`**：`None` / `''` / `'-'` → `None`（新浪空值三种表示）；
  - **`CAP_COLS` / `FF_COLS` 用 `symbol`，CSV 头用 `code`**：
    **DuckDB 主键叫 `symbol`、CSV 列叫 `code`** —— 这一列名双轨是历史遗留，
    转换点在解析函数内（**下游读 CSV 与读 DuckDB 的列名不同**，容易踩坑）；
  - **`_session()` 用 `threading.local`**：每线程一个 `requests.Session`
    —— `Session` 非线程安全，共享会串扰 header/cookie；
  - **`_lock` 保护日志写入**：多线程下 `_log_fh.write` 需要串行化。

【05 限制与已知缺陷】
  - **`BASE = Path(r"d:/Python/StockX")` 硬编码 + `sys.path.insert`**
    （违反 PRM 20-10；且模块内改写 `sys.path` 属隐式副作用）；
  - **`RAW_DIR` 含 `datetime.now()` 在导入期求值**：跨零点运行会分到不同目录；
  - **`except Exception: pass`（`fetch_raw` 内）**：网络错误类型全丢失，
    无法区分「限流」「超时」「JSON 结构变化」；
  - **`num=5` 只回看 5 日**：若停机超过 5 个交易日，**中间缺口永久补不回**
    （且脚本不校验缺口，静默通过）；
  - **`requests` 无 `Retry`/`HTTPAdapter`**：全靠手写循环，未处理 `429/403` 差异化退避；
  - **列名双轨（`code` vs `symbol`）**：CSV 与 DuckDB 不一致，
    新接入方极易把 `code` 写进 `symbol` 列（静默错列）；
  - **原始 JSON 归档无清理策略**：`data/tmp/` 按日累积，长期占用磁盘；
  - **`--workers` 默认 10**：新浪对并发敏感，10 线程可能触发限流
    （未做自适应降速）；
  - **CSV 追加无原子性、无去重校验**：同日重复运行会写重复行
    （依赖 DuckDB 侧 `UPSERT` 兜底，CSV 层脏行留存）。

【06 维护指引】
  - **必修**：`BASE` 与 `sys.path` 处理改走包内相对导入（PRM 20-10）。
  - **必修**：补「缺口检测」——落盘后对比交易日历，缺日即告警（SSM 10-10 精神）。
  - **建议**：`fetch_raw` 的 except 至少区分 `Timeout` / `ConnectionError` 计数。
  - **建议**：`data/tmp/` 归档加保留天数（如 30 天）并自动清理。
  - 本脚本与 `sync_fund_flow_v2.py` / `sync_fund_flow_v3.py` 是**同层三套资金流源**，
    口径与列名改动必须三处同步（见 `docs/data_pipeline.md`）。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

BASE = Path(r"d:\Python\StockX")
sys.path.insert(0, str(BASE))

from stockx.db import get_connection  # noqa: E402
from stockx.sqlite_mirror import mirror_rows  # noqa: E402

RAW_DIR = BASE / "data" / "tmp" / "fund_flow_sina" / datetime.now().strftime("%Y%m%d")
CAP_DIR = BASE / "data" / "csv" / "a_capital_flow"
FFV3_DIR = BASE / "data" / "fund_flow_v3"
LOG_PATH = RAW_DIR / "_sync.log"

SINA_API = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/")
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Referer": "https://finance.sina.com.cn/",
}

CAP_COLS = ["symbol", "date", "main_net_inflow", "main_inflow", "main_outflow",
            "small_net_inflow", "mid_net_inflow", "large_net_inflow", "super_large_net_inflow"]
FF_COLS = ["symbol", "date", "main_amount", "main_pct", "super_amount", "super_pct",
           "big_amount", "big_pct", "mid_amount", "mid_pct", "sml_amount", "sml_pct"]

CAP_CSV_HEADER = ["code", "date", "main_net_inflow", "main_inflow", "main_outflow",
                  "small_net_inflow", "mid_net_inflow", "large_net_inflow", "super_large_net_inflow"]
FFV3_CSV_HEADER = ["date", "main_amount", "main_pct", "super_amount", "super_pct",
                   "big_amount", "big_pct", "mid_amount", "mid_pct", "sml_amount", "sml_pct"]

_lock = threading.Lock()
_log_fh = None


def log(msg: str, echo: bool = False) -> None:
    global _log_fh
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    with _lock:
        if _log_fh:
            _log_fh.write(line + "\n")
            _log_fh.flush()
        if echo:
            print(line, flush=True)


_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        _local.s = s
    return s


def sina_prefix(code: str) -> str:
    if code.startswith(("92", "8", "4")):
        return "bj"
    if code.startswith(("6", "9")):
        return "sh"
    return "sz"


def fetch_raw(code: str, retries: int = 3) -> tuple[str, str] | None:
    """下载原始 JSON 文本（不做任何解析），失败重试。"""
    p = sina_prefix(code) + code
    u_full = SINA_API + f"MoneyFlow.ssi_ssfx_flzjtj?daima={p}"
    u_hist = (SINA_API + f"MoneyFlow.ssl_qsfx_zjlrqs?page=1&num=5"
              f"&sort=opendate&asc=0&daima={p}")
    s = _session()
    for attempt in range(retries):
        try:
            r1 = s.get(u_full, timeout=10)
            r2 = s.get(u_hist, timeout=10)
            if r1.status_code == 200 and r2.status_code == 200:
                return r1.text, r2.text
        except Exception:
            pass
        time.sleep(0.2 * (attempt + 1))
    return None


def _f(v) -> float | None:
    if v is None or v == "" or v == "-":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse(code: str, full_t: str, hist_t: str, fallback_date: str):
    """把两个端点的原始文本解析为标准行。返回 (cap_row, ff_row) 或 (None, None)。"""
    try:
        f = json.loads(full_t)
    except Exception:
        return None, None
    if not isinstance(f, dict) or "r0_in" not in f:
        return None, None

    r0_in, r0_out = _f(f.get("r0_in")), _f(f.get("r0_out"))
    r1_in, r1_out = _f(f.get("r1_in")), _f(f.get("r1_out"))
    r2_in, r2_out = _f(f.get("r2_in")), _f(f.get("r2_out"))
    r3_in, r3_out = _f(f.get("r3_in")), _f(f.get("r3_out"))
    if None in (r0_in, r0_out, r1_in, r1_out, r2_in, r2_out, r3_in, r3_out):
        return None, None

    hist = []
    try:
        t = hist_t
        hist = json.loads(t[t.index("["):t.rindex("]") + 1])
    except Exception:
        hist = []

    latest = hist[0] if hist else {}
    date = str(latest.get("opendate") or fallback_date)
    if len(date) != 10:
        return None, None

    super_net = r0_in - r0_out
    big_net = r1_in - r1_out
    mid_net = r2_in - r2_out
    sml_net = r3_in - r3_out
    main_net = super_net + big_net

    ratio = _f(latest.get("ratioamount")) if latest else None
    total_net = _f(f.get("netamount"))
    if total_net is None and latest:
        total_net = _f(latest.get("netamount"))
    amount = None
    if ratio and total_net is not None and abs(ratio) > 1e-9:
        amount = total_net / ratio
    if not amount:
        amount = (abs(r0_in) + abs(r0_out) + abs(r1_in) + abs(r1_out)
                  + abs(r2_in) + abs(r2_out) + abs(r3_in) + abs(r3_out))
    if not amount:
        amount = 0.0

    def pct(x):
        return round(x / amount * 100, 2) if amount else None

    cap_row = (code, date, round(main_net, 2), round(r0_in + r1_in, 2),
               round(r0_out + r1_out, 2), round(sml_net, 2), round(mid_net, 2),
               round(big_net, 2), round(super_net, 2))
    ff_row = (code, date, round(main_net, 2), pct(main_net),
              round(super_net, 2), pct(super_net),
              round(big_net, 2), pct(big_net),
              round(mid_net, 2), pct(mid_net),
              round(sml_net, 2), pct(sml_net))
    return cap_row, ff_row


def _append_csv(path: Path, header: list[str], date: str, values: list) -> bool:
    """把一行追加到既有列格式的 CSV（按 date 去重、日期升序）。返回是否新增。"""
    rows = []
    exists = False
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8-sig", newline="") as fh:
                for r in csv.DictReader(fh):
                    if str(r.get("date", "")) == date:
                        exists = True
                    rows.append(r)
        except Exception:
            rows = []
    if exists:
        return False
    rows.append(dict(zip(header, values)))
    rows.sort(key=lambda r: str(r.get("date", "")))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in header})
    return True


def write_csv_layers(cap_row, ff_row, fallback_date: str) -> bool:
    code = cap_row[0]
    d8 = str(cap_row[1]).replace("-", "")
    added = _append_csv(CAP_DIR / f"{code}.csv", CAP_CSV_HEADER, d8,
                        [code, d8, cap_row[2], cap_row[3], cap_row[4], cap_row[5],
                         cap_row[6], cap_row[7], cap_row[8]])
    added = _append_csv(FFV3_DIR / f"{code}.csv", FFV3_CSV_HEADER, d8,
                        [d8, ff_row[2], ff_row[3], ff_row[4], ff_row[5], ff_row[6],
                         ff_row[7], ff_row[8], ff_row[9], ff_row[10], ff_row[11]]) or added
    return added


def db_upsert(conn, cap_rows: list[tuple], ff_rows: list[tuple], batch: int = 500) -> None:
    for i in range(0, len(cap_rows), batch):
        chunk = cap_rows[i:i + batch]
        conn.executemany(
            "INSERT OR REPLACE INTO capital_flow "
            "(symbol,date,main_net_inflow,main_inflow,main_outflow,"
            "small_net_inflow,mid_net_inflow,large_net_inflow,super_large_net_inflow) "
            "VALUES(?,?,?,?,?,?,?,?,?)", chunk)
        mirror_rows("capital_flow", CAP_COLS, chunk)
    for i in range(0, len(ff_rows), batch):
        chunk = ff_rows[i:i + batch]
        conn.executemany(
            "INSERT OR REPLACE INTO fund_flow_daily "
            "(symbol,date,main_amount,main_pct,super_amount,super_pct,"
            "big_amount,big_pct,mid_amount,mid_pct,sml_amount,sml_pct) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", chunk)
        mirror_rows("fund_flow_daily", FF_COLS, chunk)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    global _log_fh
    _log_fh = open(LOG_PATH, "w", encoding="utf-8")

    conn = get_connection()
    fallback_date = str(conn.execute("SELECT max(date) FROM bars_1d").fetchone()[0])
    symbols = [r[0] for r in conn.execute(
        "SELECT symbol FROM securities WHERE status=1 ORDER BY symbol").fetchall()]
    if args.limit:
        symbols = symbols[:args.limit]

    log(f"start: symbols={len(symbols)} workers={args.workers} "
        f"fallback_date={fallback_date} raw_dir={RAW_DIR}", echo=True)

    ok = no_data = fail = csv_new = 0
    cap_rows: list[tuple] = []
    ff_rows: list[tuple] = []
    date_counts: dict[str, int] = {}
    t0 = time.time()

    def work(code: str):
        raw = fetch_raw(code)
        if raw is None:
            return code, None, None, "fetch_fail"
        full_t, hist_t = raw
        try:
            (RAW_DIR / f"{code}.json").write_text(
                json.dumps({"full": full_t, "hist": hist_t}, ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            pass
        cap_row, ff_row = parse(code, full_t, hist_t, fallback_date)
        if cap_row is None:
            return code, None, None, "no_data"
        return code, cap_row, ff_row, "ok"

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, (code, cap_row, ff_row, status) in enumerate(ex.map(work, symbols), 1):
            if status == "ok":
                ok += 1
                cap_rows.append(cap_row)
                ff_rows.append(ff_row)
                date_counts[cap_row[1]] = date_counts.get(cap_row[1], 0) + 1
                try:
                    if write_csv_layers(cap_row, ff_row, fallback_date):
                        csv_new += 1
                except Exception as e:
                    log(f"csv ERR {code}: {e}")
            elif status == "no_data":
                no_data += 1
            else:
                fail += 1
            if i % 200 == 0 or i == len(symbols):
                el = time.time() - t0
                log(f"  {i}/{len(symbols)} ok={ok} no_data={no_data} fail={fail} "
                    f"csv_new={csv_new} {i/el:.1f}/s eta{(len(symbols)-i)/max(i/el,1e-6):.0f}s")

    log(f"fetch done: ok={ok} no_data={no_data} fail={fail} elapsed={time.time()-t0:.0f}s")
    log(f"date distribution: {sorted(date_counts.items(), key=lambda x: -x[1])}")

    if cap_rows:
        db_upsert(conn, cap_rows, ff_rows)
        conn.commit()
        log(f"db upsert: capital_flow={len(cap_rows)} fund_flow_daily={len(ff_rows)}")

        max_d = max(date_counts)
        now = datetime.now()
        for tbl, n in (("capital_flow", len(cap_rows)), ("fund_flow_daily", len(ff_rows))):
            conn.execute(
                "UPDATE sync_watermark SET last_date=?, source=?, rows_written=?, updated_at=? "
                "WHERE data_type=? AND symbol='*'",
                (max_d, "sina_backup", n, now, tbl))
            conn.execute(
                "INSERT INTO sync_watermark (data_type,symbol,last_date,source,rows_written,updated_at) "
                "SELECT ?, '*', ?, ?, ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM sync_watermark WHERE data_type=? AND symbol='*')",
                (tbl, max_d, "sina_backup", n, now, tbl))
        conn.commit()

    log(f"ALL DONE ok={ok} no_data={no_data} fail={fail} csv_new={csv_new} "
        f"elapsed={time.time()-t0:.0f}s", echo=True)
    _log_fh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())