#!/usr/bin/env python
"""Execute StockX recommend_pool generation with proper encoding"""
import sys
import os

# Set UTF-8 encoding FIRST to prevent GBK crash (CHANGELOG v5.6.2)
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"

sys.path.insert(0, r"d:\python\stockx")

from stockx.recommend_pool import main

if __name__ == '__main__':
    print("=" * 60)
    print("StockX 推荐池生成")
    print("=" * 60)
    print(f"编码环境: PYTHONIOENCODING={os.environ.get('PYTHONIOENCODING')}, PYTHONUTF8={os.environ.get('PYTHONUTF8')}")
    print("=" * 60)
    
    main()
    
    print("=" * 60)
    print("推荐池生成完成")
    print("=" * 60)