#!/usr/bin/env python
"""
一键初始化 DuckDB 数据库并生成推荐池
按 data_pipeline.md 12步流程初始化数据，然后生成推荐池

关键：
1. 必须设置 PYTHONIOENCODING=utf-8 和 PYTHONUTF8=1，防止 GBK 崩溃
2. 步骤顺序不可打乱（第7步必须在第8步之前，第9步必须在第8步之后）
3. 最后运行 recommend_pool --apply 生成推荐池
"""
import os
import sys
import subprocess
import logging

# 首先设置编码环境变量（CRITICAL - 防止 CHANGELOG v5.6.2 记录的 GBK 崩溞）
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

sys.path.insert(0, r"d:\python\stockx")

def run_step(name, cmd):
    """运行单个同步步骤"""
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
    logger.info("=" * 60)
    logger.info("StockX 数据库初始化 + 推荐池生成")
    logger.info("=" * 60)
    
    # 定义 8 个关键步骤（按 data_pipeline.md 顺序）
    # 步骤 1-2：K线同步 + 缺口补齐（必须成对执行）
    # 步骤 3-4：估值 + 资金流
    # 步骤 5-6：ETF + 可转债
    # 步骤 7-8：CSV→DB + PEG计算
    
    steps = [
        ("K线同步", [sys.executable, "sync_kline_tx.py"]),
        ("K线缺口补齐", [sys.executable, "sync_kline_qt.py"]),
        ("估值同步", [sys.executable, "sync_valuation_dc.py"]),
        ("资金流同步", [sys.executable, "sync_fund_flow_sina.py"]),
        ("ETF份额流", [sys.executable, "sync_etf_flow.py"]),
        ("可转债快照", [sys.executable, "sync_cb_bond.py", "--apply"]),
        ("CSV→DB转换", [sys.executable, "sync_to_v3.py", "--csv-only"]),
        ("PEG计算", [sys.executable, "calc_peg_v3.py"]),
    ]
    
    # 执行所有同步步骤
    for name, cmd in steps:
        success = run_step(name, cmd)
        if not success:
            logger.warning(f"步骤 {name} 失败，但继续后续步骤")
    
    logger.info("\n=== 步骤完成，开始生成推荐池 ===\n")
    
    # 运行推荐池生成
    logger.info("=" * 60)
    logger.info("运行推荐池生成 (python -m stockx.recommend_pool --apply)")
    logger.info("=" * 60)
    
    # 再次确保编码设置
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    
    # 导入并运行 main
    from stockx.recommend_pool import main as recommend_main
    recommend_main()
    
    logger.info("\n" + "=" * 60)
    logger.info("所有任务完成!")
    logger.info("=" * 60)

if __name__ == '__main__':
    main()