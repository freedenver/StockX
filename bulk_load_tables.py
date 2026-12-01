#!/usr/bin/env python
"""bulk_load_tables.py — DuckDB 原生 read_csv_auto 批量回灌剩余表（全 varchar 推断，避免类型不一致）。
全程只读本地 CSV，无网络，无限速、无并发冲突。每张表独立 try/except。
"""
import os, sys, time, traceback
from pathlib import Path
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"
ROOT = Path(r"d:\python\stockx")
sys.path.insert(0, str(ROOT))
TMP = ROOT / "data" / "tmp"; TMP.mkdir(parents=True, exist_ok=True)
PROGRESS = TMP / "bulk_progress.txt"; REPORT = TMP / "bulk_report.txt"; DONE = TMP / "bulk_done.txt"
for p in (PROGRESS, REPORT, DONE):
    if p.exists(): p.unlink()
CSV = ROOT / "data" / "csv"
def log(msg):
    print(msg, flush=True)
    with open(PROGRESS, "a", encoding="utf-8") as f: f.write(msg + "\n")
from stockx.db import get_connection
# all_varchar=true 让 read_csv_auto 把所有列当 VARCHAR，避免跨文件类型不一致导致 Schema mismatch
RCA = lambda g: f"read_csv_auto('{g}', header=true, all_varchar=true)"
JOBS = []
def job(tbl, dcols, sel, glob, where, dedupe=None):
    JOBS.append((tbl, dcols, sel, glob, where, dedupe))
# valuation: date 为 ISO 字符串
job("valuation","symbol, date, pe_ttm, pb_mrq, ps_ttm, pcf_ttm",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CAST(date AS DATE) AS date, CAST(pe_ttm AS DOUBLE) AS pe_ttm, CAST(pb_mrq AS DOUBLE) AS pb_mrq, CAST(ps_ttm AS DOUBLE) AS ps_ttm, CAST(pcf_ttm AS DOUBLE) AS pcf_ttm",
 RCA(str(CSV / "a_valuation" / "*.csv")),
 "WHERE length(code)=6 AND code ~ '^[0-9]+$'", None)
# capital_flow: date 为 YYYYMMDD 整数/字符串
job("capital_flow","symbol, date, main_net_inflow, main_inflow, main_outflow, small_net_inflow, mid_net_inflow, large_net_inflow, super_large_net_inflow",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CAST(CASE WHEN length(date)=8 THEN STRPTIME(date, '%Y%m%d') ELSE CAST(date AS DATE) END AS DATE) AS date, CAST(main_net_inflow AS DOUBLE) AS main_net_inflow, CAST(main_inflow AS DOUBLE) AS main_inflow, CAST(main_outflow AS DOUBLE) AS main_outflow, CAST(small_net_inflow AS DOUBLE) AS small_net_inflow, CAST(mid_net_inflow AS DOUBLE) AS mid_net_inflow, CAST(large_net_inflow AS DOUBLE) AS large_net_inflow, CAST(super_large_net_inflow AS DOUBLE) AS super_large_net_inflow",
 RCA(str(CSV / "a_capital_flow" / "*.csv")),
 "WHERE length(code)=6 AND code ~ '^[0-9]+$'", None)
# fund_flow_daily: 部分文件缺 fund_flow 列，all_varchar+union_by_name 自动补 NULL
job("fund_flow_daily","symbol, date, main_amount, main_pct, super_amount, super_pct, big_amount, big_pct, mid_amount, mid_pct, sml_amount, sml_pct",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CAST(date AS DATE) AS date, CAST(main_amount AS DOUBLE) AS main_amount, CAST(main_pct AS DOUBLE) AS main_pct, CAST(super_amount AS DOUBLE) AS super_amount, CAST(super_pct AS DOUBLE) AS super_pct, CAST(big_amount AS DOUBLE) AS big_amount, CAST(NULL AS DOUBLE) AS big_pct, CAST(NULL AS DOUBLE) AS mid_amount, CAST(NULL AS DOUBLE) AS mid_pct, CAST(NULL AS DOUBLE) AS sml_amount, CAST(NULL AS DOUBLE) AS sml_pct",
 RCA(str(CSV / "a_fund_flow" / "*.csv")) + ", union_by_name=true",
 "WHERE length(code)=6 AND code ~ '^[0-9]+$' AND main_amount IS NOT NULL", None)
# etf_share_flow: PK (fund_code, date)，需去重
job("etf_share_flow","fund_code, date, share_total, share_change, est_net_flow, share_unit_verified, market, fund_name",
 "fund_code AS fund_code, CAST(date AS DATE) AS date, CAST(share_total AS DOUBLE) AS share_total, CAST(share_change AS DOUBLE) AS share_change, CAST(est_net_flow AS DOUBLE) AS est_net_flow, CAST(share_unit_verified AS INTEGER) AS share_unit_verified, market AS market, fund_name AS fund_name",
 RCA(str(CSV / "a_etf_share_flow" / "*.csv")),
 "WHERE fund_code IS NOT NULL", "fund_code, date")
# bars_1w: CSV 表头 date, code, ...
job("bars_1w","symbol, date, open, high, low, close, volume, amount",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CAST(date AS DATE) AS date, CAST(open AS DOUBLE) AS open, CAST(high AS DOUBLE) AS high, CAST(low AS DOUBLE) AS low, CAST(close AS DOUBLE) AS close, CAST(volume AS DOUBLE) AS volume, CAST(amount AS DOUBLE) AS amount",
 RCA(str(CSV / "a_weekly_kline" / "*.csv")),
 "WHERE length(code)=6 AND code ~ '^[0-9]+$'", None)
# peg_valuation: 单文件，code, pe_ttm, close, growth_rate, peg（无日期，用 CURRENT_DATE）
job("peg_valuation","symbol, calc_date, peg, eps_yoy, latest_eps",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CURRENT_DATE AS calc_date, CAST(peg AS DOUBLE) AS peg, CAST(growth_rate AS DOUBLE) AS eps_yoy, CAST(close AS DOUBLE)/NULLIF(CAST(pe_ttm AS DOUBLE),0) AS latest_eps",
 RCA(str(CSV / "a_peg_valuation.csv")),
 "WHERE code IS NOT NULL AND length(code)=6", None)
# stock_recommendation: PK (symbol, rank_date)，需去重
job("stock_recommendation","symbol, rank_date, name, price, pe_ttm, pb_mrq, peg, growth_rate, main_net_inflow, pct_5d, pct_20d, total_score, reasons, analysis_date",
 "lpad(CAST(code AS VARCHAR),6,'0') AS symbol, CAST(analysis_date AS DATE) AS rank_date, name AS name, CAST(price AS DOUBLE) AS price, CAST(pe_ttm AS DOUBLE) AS pe_ttm, CAST(pb_mrq AS DOUBLE) AS pb_mrq, CAST(peg AS DOUBLE) AS peg, CAST(growth_rate AS DOUBLE) AS growth_rate, CAST(main_net_inflow AS DOUBLE) AS main_net_inflow, CAST(pct_5d AS DOUBLE) AS pct_5d, CAST(pct_20d AS DOUBLE) AS pct_20d, CAST(total_score AS DOUBLE) AS total_score, reasons AS reasons, CAST(analysis_date AS DATE) AS analysis_date",
 RCA(str(CSV / "a_stock_recommendations.csv")),
 "WHERE code IS NOT NULL AND length(code)=6", "symbol, rank_date")

def run():
    conn = get_connection()  # writable
    results = []
    try:
        for tbl, dcols, sel, glob, where, dedupe in JOBS:
            log(f"=== 批量加载 {tbl} ===")
            t0 = time.time()
            try:
                conn.execute(f'DELETE FROM "{tbl}"')
                if dedupe:
                    dcols_list = [c.strip() for c in dedupe.split(",")]
                    part = ", ".join(dcols_list)
                    order_col = dcols_list[0]
                    sql = (f'INSERT INTO "{tbl}" ({dcols}) '
                           f'SELECT {sel} FROM ('
                           f'SELECT {sel}, row_number() OVER (PARTITION BY {part} ORDER BY {order_col}) AS rn '
                           f'FROM {glob} q0'
                           f') q WHERE rn = 1')
                else:
                    sql = f'INSERT INTO "{tbl}" ({dcols}) SELECT {sel} FROM {glob}'
                cur = conn.execute(sql)
                n = cur.fetchone()[0] if cur else 0
                elapsed = time.time() - t0
                dmap = {'valuation':'date','capital_flow':'date','fund_flow_daily':'date','etf_share_flow':'date','bars_1w':'date','peg_valuation':'calc_date','stock_recommendation':'rank_date'}
                dcol = dmap.get(tbl)
                total = conn.execute(f'SELECT count(*) FROM "{tbl}"').fetchone()[0]
                maxd = "-"
                if dcol:
                    r = conn.execute(f'SELECT max("{dcol}") FROM "{tbl}"').fetchone()
                    maxd = str(r[0]) if r and r[0] is not None else "-"
                log(f"  {tbl}: +{n:,} rows (total {total:,}) max_date={maxd} ({elapsed:.1f}s)")
                results.append((tbl, n, total, maxd, "OK"))
            except Exception as e:
                elapsed = time.time() - t0
                log(f"  {tbl}: 失败 ({elapsed:.1f}s) -> {type(e).__name__}: {e}")
                log(traceback.format_exc())
                results.append((tbl, 0, 0, "-", f"FAIL: {e}"))
                continue
    finally:
        conn.close()
    lines = []
    lines.append("=" * 78); lines.append("Bulk CSV->DuckDB 回灌报告"); lines.append("=" * 78)
    lines.append(f"{'表名':<22}{'新增行':>10}{'总行数':>12}{'最新日期':<14}{'状态':<10}"); lines.append("-" * 78)
    for tbl, n, total, maxd, status in results:
        lines.append(f"{tbl:<22}{n:>10,}{total:>12,}{maxd:<14}{status:<10}")
    lines.append("-" * 78)
    txt = "\n".join(lines)
    print("\n" + txt)
    REPORT.write_text(txt, encoding="utf-8")
    DONE.write_text("DONE", encoding="utf-8")
    log("ALL JOBS ATTEMPTED")
if __name__ == "__main__":
    run()