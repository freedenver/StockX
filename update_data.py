#!/usr/bin/env python
"""StockX 数据更新脚本 - 增量同步并落盘DuckDB"""
import sys, os, subprocess, logging, datetime

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)
"""StockX 数据更新脚本 - 增量同步并落盘DuckDB"""
"""
Update all data for StockX system.
Reads markdown documentation, runs the data sync pipeline,
and ensures all data falls back to DuckDB.

Key considerations:
- Use incremental sync to avoid re-fetching data
- Use DuckDB single write connection via stockx.db
- Respect checkpoints to avoid re-processing
- Be mindful of rate limiting (especially for Sina fund flow)
"""

import sys, os, subprocess, logging, datetime

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

def set_utf8():
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    logger.info("编码防崩: PYTHONIOENCODING=utf-8, PYTHONUTF8=1")

def run_step(name, cmd):
    logger.info(f"=== {name} ===")
    env = os.environ.copy()
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=r"d:\python\stockx", env=env, timeout=3600)
        if result.stdout:
            for line in result.stdout.split('\n'):
                if line.strip()[:100]:
                    logger.info(line[:100])
        if result.stderr:
            for line in result.stderr.split('\n'):
                if line.strip()[:100]:
                    logger.warning(line[:100])
        logger.info(f"{name} 完成 (码:{result.returncode})")
        return result.returncode == 0
    except Exception as e:
        logger.error(f"{name} 异常: {e}")
        return False

def main():
    set_utf8()
    target = None
    if '--date' in sys.argv:
        idx = sys.argv.index('--date')
        target = sys.argv[idx+1] if idx+1 < len(sys.argv) else None
    if not target:
        d = datetime.date.today() - datetime.timedelta(days=1)
        target = d.strftime('%Y-%m-%d')
    logger.info(f"目标日期: {target}")
    
    steps = [
        ("K线同步", [sys.executable, "sync_kline_tx.py"]),
        ("缺口补齐", [sys.executable, "sync_kline_qt.py"]),
        ("估值同步", [sys.executable, "sync_valuation_dc.py"]),
        ("资金流同步", [sys.executable, "sync_fund_flow_sina.py"]),
        ("ETF份额流", [sys.executable, "sync_etf_flow.py"]),
        ("可转债快照", [sys.executable, "sync_cb_bond.py", "--apply"]),
        ("CSV→DB转换", [sys.executable, "sync_to_v3.py", "--csv-only"]),
        ("PEG计算", [sys.executable, "calc_peg_v3.py"]),
        ("选股分析", [sys.executable, "stock_recommend_v2.py", "--skip-fetch"]),
    ]
    
    for name, cmd in steps:
        run_step(name, cmd)
    
    # 验证DuckDB落盘
    from stockx.db import connect
    with connect(read_only=True) as c:
        for t in ['bars_1d','valuation','fund_flow_daily']:
            r = c.execute(f"SELECT count(*) FROM {t}").fetchone()
            logger.info(f"{t}: {r[0]}行")

if __name__ == '__main__':
    main()
    """Check current DuckDB state."""
    from stockx.db import get_connection, connect, TABLE_BARS_1D, TABLE_VALUATION
    
    print("=== Current DuckDB State ===")
    with connect(read_only=True) as conn:
        # Check bars_1d
        result = conn.execute(
            f"SELECT max(date), count(distinct symbol) FROM {TABLE_BARS_1D}"
        ).fetchall()
        def set_utf8():
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    logger.info("编码防崩: PYTHONIOENCODING=utf-8, PYTHONUTF8=1")
        
        # Check valuation
        result = conn.execute(
            f"SELECT max(date), count(distinct symbol) FROM {TABLE_VALUATION}"
        ).fetchall()
        # step2 placeholder

def run_sync_pipeline():
    """Run the full sync pipeline."""
    print("\n=== Running sync_all.py ===")
    result = subprocess.run(
        [sys.executable, r'd:\python\stockx\sync_all.py'],
        capture_output=True,
        text=True,
        cwd=r'd:\python\stockx'
    )
    # verification
    # step2 placeholder
    if result.stderr:
        print("STDERR:")
        print(result.stderr)
    print(f"Exit code: {result.returncode}")
    return result.returncode

def run_incremental_sync():
    """Run incremental sync steps."""
    print("\n=== Running incremental sync steps ===")
    
    # Step 1: K-line incremental
    print("\n--- Step 1: K-line incremental ---")
    result = subprocess.run(
        [sys.executable, r'd:\python\stockx\sync_kline_tx.py'],
        capture_output=True,
        text=True,
        cwd=r'd:\python\stockx'
    )
    print(f"Exit code: {result.returncode}")
    print(result.stdout[-500:] if len(result.stdout) > 500 else result.stdout)
    if result.stderr:
        print("STDERR (last 500):", result.stderr[-500:] if len(result.stderr) > 500 else result.stderr)
    
    # Step 8: CSV -> DB conversion
    print("\n--- Step 8: CSV -> DB conversion ---")
    result = subprocess.run(
        [sys.executable, r'd:\python\stockx\sync_to_v3.py', '--csv-only'],
        capture_output=True,
        text=True,
        cwd=r'd:\python\stockx'
    )
    print(f"Exit code: {result.returncode}")
    print(result.stdout[-500:] if len(result.stdout) > 500 else result.stdout)
    
    # Step 11: PEG calculation
    print("\n--- Step 11: PEG calculation ---")
    result = subprocess.run(
        [sys.executable, r'd:\python\stockx\calc_peg_v3.py'],
        capture_output=True,
        text=True,
        cwd=r'd:\python\stockx'
    )
    print(f"Exit code: {result.returncode}")
    print(result.stdout[-500:] if len(result.stdout) > 500 else result.stdout)
    
    # Step 12: Stock recommendation
    print("\n--- Step 12: Stock recommendation ---")
    result = subprocess.run(
        [sys.executable, r'd:\python\stockx\stock_recommend_v2.py', '--skip-fetch'],
        capture_output=True,
        text=True,
        cwd=r'd:\python\stockx'
    )
    print(f"Exit code: {result.returncode}")
    print(result.stdout[-500:] if len(result.stdout) > 500 else result.stdout)

def verify_duckdb_fallback():
    """Verify all data is properly in DuckDB."""
    print("\n=== Verifying DuckDB Fallback ===")
    from stockx.db import get_connection, connect
    
    tables = ['bars_1d', 'valuation', 'fund_flow_daily', 'capital_flow', 
              'cb_bond_daily', 'peg_valuation']
    
    with connect(read_only=True) as conn:
        for table in tables:
            try:
                result = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
                print(f"{table}: {result[0]} rows")
            except Exception as e:
                print(f"{table}: ERROR - {e}")

if __name__ == '__main__':
    check_current_state()
    
    # Run the full pipeline or incremental steps
    # Choose based on needs - full pipeline or specific steps
    run_sync_pipeline()
    
    # Verify data falls back to DuckDB
    verify_duckdb_fallback()