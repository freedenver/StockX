#!/usr/bin/env python
"""rebuild_db_from_csv.py — 从 CSV 层全量重建 DuckDB 并输出各表最新日期报告

背景：本地 stockx.duckdb 仅剩 cb_bond_daily 一张表（其余表丢失/未建），
导致 recommend_pool / fund_flow_daily 等报 "table does not exist"。

修复路径（遵循 docs/data_pipeline.md「CSV 是唯一事实来源，DuckDB 可由 CSV 全量重建」）：
  1) 按 schemas.py 的 ALL_SCHEMAS / AUX_SCHEMAS 幂等建全部表（结构就位）
  2) 复用 sync_to_v3.run_sync() 把 CSV 层落盘数据回灌（bars_1d / valuation /
     capital_flow / fund_flow_daily / etf_share_flow / bars_1w / peg / recommend）
  3) 输出每张表的最新日期 / 行数 / 股票数 报告，写 data/tmp/rebuild_report.txt
全程只读本地 CSV，不发起任何网络请求，因此不存在限速与并发风险。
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
REPORT = TMP / "rebuild_report.txt"
DONE = TMP / "rebuild_done.txt"
if DONE.exists():
    DONE.unlink()


def log(msg):
    print(msg, flush=True)


# 表 -> 日期列（无日期列给 None）
DATE_COL = {
    "bars_1d": "date", "bars_1w": "date", "valuation": "date",
    "capital_flow": "date", "fund_flow_daily": "date", "etf_share_flow": "date",
    "peg_valuation": "calc_date", "margin": "date", "cb_bond_daily": "date",
    "stock_recommendation": "rank_date", "lockup_expiry": "unlock_date",
    "profit_forecast": "retrieved_date", "holder_number": "report_date",
    "financials": "report_date", "financials_raw": "report_date",
    "adj_factors": "ex_date", "hot_stocks": "date", "hsgt_flow": "date",
    "block_trade": "trade_date", "stock_snapshot": None, "securities": None,
    "recommend_pool": "rec_date",
}
SYM_COL = {
    "etf_share_flow": "fund_code", "hsgt_flow": None,
}


def build_schema():
    from stockx.db import get_connection
    from stockx.m1_data.schemas import ALL_SCHEMAS, AUX_SCHEMAS
    from stockx.m1_data.migrate import ensure_tables
    from stockx.m1_data.views import ensure_views

    conn = get_connection()
    try:
        log("步骤1: 建核心表 ALL_SCHEMAS ...")
        ensure_tables(conn, ALL_SCHEMAS)
        log("步骤1: 建辅助表 AUX_SCHEMAS ...")
        try:
            ensure_tables(conn, AUX_SCHEMAS)
        except Exception as e:
            log(f"  AUX_SCHEMAS 建表告警: {e}")
        log("步骤1: 重建兼容视图 ...")
        try:
            ensure_views(conn)
        except Exception as e:
            log(f"  ensure_views 告警: {e}")
    finally:
        conn.close()
    log("步骤1: 表结构就位")


def run_csv_sync():
    log("步骤2: CSV -> DuckDB 全量回灌 (sync_to_v3.run_sync) ...")
    import sync_to_v3
    sync_to_v3.run_sync(log)
    log("步骤2: CSV 回灌完成")


def write_report():
    from stockx.db import get_connection
    lines = []
    lines.append("=" * 78)
    lines.append("DuckDB 数据更新日期报告")
    lines.append("=" * 78)
    lines.append(f"{'表名':<22}{'最新日期':<14}{'行数':>14}{'股票数':>10}")
    lines.append("-" * 78)
    with get_connection(read_only=True) as conn:
        for tbl, dcol in DATE_COL.items():
            try:
                total = conn.execute(f'SELECT count(*) FROM "{tbl}"').fetchone()[0]
            except Exception as e:
                lines.append(f"{tbl:<22}{'[表缺失]':<14}{0:>14,}{0:>10,}")
                continue
            maxd = "-"
            if dcol:
                try:
                    r = conn.execute(f'SELECT max("{dcol}") FROM "{tbl}"').fetchone()
                    maxd = str(r[0]) if r and r[0] is not None else "-"
                except Exception:
                    maxd = "?"
            sym = SYM_COL.get(tbl, "symbol")
            nsym = 0
            if sym:
                try:
                    nsym = conn.execute(f'SELECT count(distinct "{sym}") FROM "{tbl}"').fetchone()[0]
                except Exception:
                    nsym = 0
            lines.append(f"{tbl:<22}{maxd:<14}{total:>14,}{nsym:>10,}")
    lines.append("-" * 78)
    txt = "\n".join(lines)
    log("\n" + txt)
    REPORT.write_text(txt, encoding="utf-8")


def main():
    t0 = time.time()
    try:
        build_schema()
        run_csv_sync()
        write_report()
        status = f"OK, 耗时 {time.time()-t0:.1f}s"
    except Exception as e:
        status = f"FAIL: {type(e).__name__}: {e}"
        log(status)
        log(traceback.format_exc())
        try:
            write_report()
        except Exception:
            pass
    DONE.write_text(status, encoding="utf-8")
    log("DONE -> " + status)


if __name__ == "__main__":
    main()