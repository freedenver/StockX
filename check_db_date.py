#!/usr/bin/env python
"""
Check the latest update dates in DuckDB database.
This script connects to the local DuckDB database and reports
the latest dates for key tables.
"""
import os
import sys

# Set UTF-8 encoding FIRST to prevent GBK crash
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, r"d:\python\stockx")

from stockx.db import connect, TABLE_BARS_1D, TABLE_VALUATION, TABLE_FUND_FLOW_DAILY

def check_db_dates():
    """Check latest dates in key DuckDB tables."""
    print("=" * 60)
    print("DuckDB 数据库更新日期检查")
    print("=" * 60)
    
    # Verify database file exists first
    db_path = r"d:\python\stockx\data\db\stockx.duckdb"
    if not os.path.exists(db_path):
        print(f"\n❌ 数据库文件不存在: {db_path}")
        print("请先运行同步脚本初始化数据库（见 init_recommend.bat）")
        return
    
    print(f"✓ 数据库文件存在: {db_path}")
    print()
    
    with connect(read_only=True) as conn:
        # Check bars_1d
        try:
            result = conn.execute(
                f"SELECT max(date), count(distinct symbol), count(*) FROM {TABLE_BARS_1D}"
            ).fetchone()
            print(f"📊 bars_1d (日K线):")
            print(f"  最新日期: {result[0]}")
            print(f"  股票数: {result[1]}")
            print(f"  总行数: {result[2]}")
        except Exception as e:
            print(f"❌ bars_1d 检查失败: {e}")
        
        print()
        
        # Check valuation
        try:
            result = conn.execute(
                f"SELECT max(date), count(distinct symbol), count(*) FROM {TABLE_VALUATION}"
            ).fetchone()
            print(f"📈 valuation (估值):")
            print(f"  最新日期: {result[0]}")
            print(f"  股票数: {result[1]}")
            print(f"  总行数: {result[2]}")
        except Exception as e:
            print(f"❌ valuation 检查失败: {e}")
        
        print()
        
        # Check fund_flow_daily
        try:
            result = conn.execute(
                f"SELECT max(date), count(distinct symbol), count(*) FROM fund_flow_daily"
            ).fetchone()
            print(f"💰 fund_flow_daily (资金流):")
            print(f"  最新日期: {result[0]}")
            print(f"  股票数: {result[1]}")
            print(f"  总行数: {result[2]}")
        except Exception as e:
            print(f"❌ fund_flow_daily 检查失败: {e}")
    
    print()
    print("=" * 60)
    print("检查完成")
    print("=" * 60)

if __name__ == '__main__':
    check_db_dates()