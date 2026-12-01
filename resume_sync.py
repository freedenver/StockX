#!/usr/bin/env python
"""resume_sync.py — 接力完成剩余 CSV->DuckDB 表，按表独立 try/except，不因单表卡死而阻塞全局。
已完成 bars_1d(5,760,676行)。本脚本继续同步：valuation / capital_flow / fund_flow_daily /
etf_share_flow / bars_1w / peg_valuation / stock_recommendation。
全程只读本地 CSV，无网络请求，无限速、无并发冲突。
"""
import os
import sys
import time
import traceback
from pathlib import Path

os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"

ROOT = Path(r"d:\python\stockx")
sys.path.insert(0, str(ROOT))

TMP = ROOT / "data" / "tmp"
TMP.mkdir(parents=True, exist_ok=True)
PROGRESS = TMP / "resume_progress.txt"
REPORT = TMP / "resume_report.txt"

def log(msg):
    print(msg, flush=True)
    with open(PROGRESS, "a", encoding="utf-8") as f:
        f.write(msg + "\n")

# table -> (sync function name in sync_to_v3, date column, symbol column)
TABLES = [
    ("valuation", "sync_daily_valuation", "date", "symbol"),
    ("capital_flow", "sync_capital_flow", "date", "symbol"),
    ("fund_flow_daily", "sync_fund_flow_daily", "date", "symbol"),
    ("etf_share_flow", "sync_etf_share_flow", "date", "fund_code"),
    ("bars_1w", "sync_weekly_kline", "date", "symbol"),
    ("peg_valuation", "sync_peg", "calc_date", "symbol"),
    ("stock_recommendation", "sync_recommendations", "rank_date", "symbol"),
]

import sync_to_v3
from stockx.db import get_connection

def write_report():
    lines = []
    lines.append("=" * 78)
    lines.append("RESUME 同步结果报告")
    lines.append("=" * 78)
    lines.append(f"{'表名':<22}{'最新日期':<14}{'行数':>14}{'股票/基金数':>12}")
    lines.append("-" * 78)
    with get_connection(read_only=True) as conn:
        for tbl, dcol, symcol in [(t[0], t[2], t[3]) for t in TABLES]:
            try:
                total = conn.execute(f'SELECT count(*) FROM "{tbl}"').fetchone()[0]
            except Exception as e:
                lines.append(f"{tbl:<22}{'[缺失]':<14}{0:>14,}{0:>12,}")
                continue
            maxd = "-"
            if dcol:
                try:
                    r = conn.execute(f'SELECT max("{dcol}") FROM "{tbl}"').fetchone()
                    maxd = str(r[0]) if r and r[0] is not None else "-"
                except Exception:
                    maxd = "?"
            nsym = 0
            if symcol:
                try:
                    nsym = conn.execute(f'SELECT count(distinct "{symcol}") FROM "{tbl}"').fetchone()[0]
                except Exception:
                    nsym = 0
            lines.append(f"{tbl:<22}{maxd:<14}{total:>14,}{nsym:>12,}")
    lines.append("-" * 78)
    txt = "\n".join(lines)
    REPORT.write_text(txt, encoding="utf-8")
    return txt

def main():
    conn = get_connection()  # writable
    try:
        for tbl, fn_name, dcol, symcol in TABLES:
            fn = getattr(sync_to_v3, fn_name, None)
            if fn is None:
                log(f"  {tbl}: sync function {fn_name} not found, skip")
                continue
            log(f"=== 同步 {tbl} via {fn_name} ===")
            t0 = time.time()
            try:
                fn(conn, log)
                elapsed = time.time() - t0
                log(f"  {tbl}: 完成 ({elapsed:.1f}s)")
            except Exception as e:
                elapsed = time.time() - t0
                log(f"  {tbl}: 失败 ({elapsed:.1f}s) -> {type(e).__name__}: {e}")
                log(traceback.format_exc())
                # continue to next table instead of aborting
                continue
        log("=== 所有表同步尝试完毕 ===")
    finally:
        conn.close()

    txt = write_report()
    print("\n" + txt)
    log("REPORT written to " + str(REPORT))

if __name__ == "__main__":
    main()