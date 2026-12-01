#!/usr/bin/env python
"""
Fix and run StockX recommend_pool generation.
This script bypasses shell encoding issues by setting UTF-8 environment
before importing and running the recommend_pool module.
"""
import os
import sys

# CRITICAL: Set UTF-8 encoding BEFORE any other imports
# This prevents GBK codec crashes documented in CHANGELOG v5.6.2
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"

# Add stockx package to path
sys.path.insert(0, r"d:\python\stockx")

# Verify the environment is set correctly
print(f"Encoding set: PYTHONIOENCODING={os.environ.get('PYTHONIOENCODING')}, PYTHONUTF8={os.environ.get('PYTHONUTF8')}")
print(f"Python executable: {sys.executable}")
print(f"StockX path: {sys.path[0]}")
print("=" * 50)

# Now import and run the recommend_pool module
try:
    from stockx.recommend_pool import main as recommend_main
    print("\nRunning recommend_pool generation...")
    print("=" * 50)
    recommend_main()
    print("=" * 50)
    print("SUCCESS: recommend_pool generation completed")
except Exception as e:
    print(f"\nERROR: {type(e).__name__}: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)