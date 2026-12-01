"""StockX 股票/基金分析引擎主入口（v3 架构：data_manager + analyzer + portfolio + reporter）

【01 模块定位】
  层归属：应用层总入口（进程级），是 v3 架构的唯一顶层编排点。
  上游依赖：data_manager（取数/落库）、analyzer（因子→策略→信号）、
            portfolio（推荐组合维护）、reporter（CSV 落盘 + 企业微信推送）。
            以上全部为延迟导入（函数体内 import），以便 --skip-update 等分支
            不必加载未用到的重依赖。
  下游引用：无（顶层脚本，由人/计划任务调用）。
  与另一架构的关系：本入口属于 v3 架构；stockx/ 包（M1–M8）是并行的分层重构，
           两者共用同一个 DuckDB 库，但流程互不调用。改数据口径时须注意两边一致。

【02 作用与目的】
  把「数据更新 → 分析 → 组合维护 → 报告推送」四步串成一次可重复的日常运行，
  并把每一步的进度、耗时、成功/失败都落到 data/main.log，便于次日排障。
  设计目标：单条命令完成当日全流程，失败不静默（异常记录后以非零退出码结束）。

【03 输入 / 输出】
  输入（命令行参数）：
    --skip-update     跳过数据更新，仅跑分析（用于离线复算/调参）
    --no-push         不推送企业微信
    --codes           仅分析指定代码（空格分隔），用于单票排查
    --log-level       日志级别 DEBUG/INFO/WARNING/ERROR
    --llm             启用 LLM 增强分析（会显著增加耗时与外部依赖）
  输出：① data/main.log（追加写，含进度与异常栈）；
        ② reporter 生成的活跃推荐表与历史推荐 CSV；
        ③ 企业微信消息（推送推荐明细 + 汇总）；
        ④ 进程退出码（成功 0，失败 1）。

【04 关键口径】
  目录自愈 —— ensure_data_dir() 在建 DataManager 之前先确保 data/、csv/、db/、
              data/portfolio/ 存在，避免首跑因目录缺失失败。
  数据更新分两批 —— 先同步股票列表（A/H/U 三市场），再同步核心行情与资金类表。
              顺序不可颠倒：列表是后续按代码取数的主键来源。
  单表失败不阻断 —— 每张表独立 try/except，失败只记 error 并继续下一张，
              保证"部分表失败"仍能产出结果；代价是必须看日志才知道哪张表残缺。
  进度回调节流 —— progress_cb 只在每 100 只或最后一只时打日志，避免逐只打印刷屏。
  推送与落盘解耦 —— --no-push 只跳过推送，CSV 仍会写；落盘失败不影响推送分支。

【05 限制与已知缺陷】
  - 「单表失败不阻断」意味着本入口在数据残缺时仍会继续分析并推送，
    与 SSM 10-10 的 fail-closed 精神相冲突；数据完整性需靠 check_sync_full.py 事后核查。
  - 本入口不执行硬约束闸门（硬约束在 stockx/hard_constraints.py，属另一架构），
    因此本入口产出的推荐未经 C1–C7 过滤。
  - data/main.log 为追加写且无轮转，长期运行会持续增长，需人工清理。
  - --llm 分支依赖外部模型服务，失败会降级但不保证降级结果与无 LLM 时一致。
  - 异常统一以 sys.exit(1) 结束，不区分「数据缺失」与「代码缺陷」两类失败。

【06 维护指引】
  - 改数据更新范围 → 同步 run_data_update 的类型清单与 docs/data_pipeline.md。
  - 改推荐输出格式 → 同步 reporter/ 与 portfolio/models.py 的 to_history_row()。
  - 改日志路径或格式 → 同步 docs/architecture.md 的日志登记。
  - 本文件只做编排与参数解析，禁止在此实现因子计算或筛选逻辑。

  每日运行流程（四步，顺序不可颠倒）：
    1. 数据更新（本地历史 + 线上实时）；
    2. 分析引擎运行（因子 → 策略 → 信号 → 筛选）；
    3. 推荐组合维护（活跃表增删改 + 历史记录追加）；
    4. 报告输出（CSV 文件 + 企业微信推送）。
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            Path(__file__).parent / "data" / "main.log", encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("stockx")


def ensure_data_dir():
    from data_manager.config import DATA_DIR, CSV_DIR, DB_DIR
    for d in (DATA_DIR, CSV_DIR, DB_DIR, DATA_DIR / "portfolio"):
        d.mkdir(parents=True, exist_ok=True)


def run_data_update(dm, callback=None):
    from data_manager.schemas import DataType, MARKET_DATA_TYPES
    logger.info("=== 数据更新开始 ===")
    t0 = time.time()
    results = []

    list_types = [DataType.A_STOCK_LIST, DataType.H_STOCK_LIST, DataType.U_STOCK_LIST]
    for dt in list_types:
        try:
            r = dm.update(dt, callback=callback)
            results.append(r)
            logger.info(r.summary)
        except Exception as e:
            logger.error(f"更新 {dt.value} 失败: {e}")

    core_types = [
        DataType.A_DAILY_KLINE, DataType.A_VALUATION, DataType.A_CAPITAL_FLOW,
        DataType.A_INDUSTRY_BOARD, DataType.A_CONCEPT_BOARD,
        DataType.A_NORTH_FLOW, DataType.A_LHB, DataType.A_MARGIN,
    ]
    for dt in core_types:
        try:
            r = dm.update(dt, callback=callback)
            results.append(r)
            logger.info(r.summary)
        except Exception as e:
            logger.error(f"更新 {dt.value} 失败: {e}")

    elapsed = time.time() - t0
    logger.info(f"=== 数据更新完成, 耗时 {elapsed:.1f}s ===")
    return results


def run_analysis_and_portfolio(codes=None, skip_update=False, no_push=False, enable_llm=False):
    from data_manager.core import DataManager
    from analyzer.engine import AnalysisEngine
    from portfolio.manager import PortfolioManager
    from reporter.csv_writer import CsvWriter
    from reporter.wechat_push import WechatPusher

    ensure_data_dir()
    today = datetime.now().strftime("%Y-%m-%d")
    logger.info(f"=== StockX 每日分析 {today} ===")

    dm = DataManager()

    if not skip_update:
        run_data_update(dm)

    logger.info("=== 分析引擎运行 ===")
    engine = AnalysisEngine(data_manager=dm if not skip_update else None, enable_llm=enable_llm)
    pm = PortfolioManager(engine=engine)

    def progress_cb(code, cur, total, msg):
        if cur % 100 == 0 or cur == total - 1:
            logger.info(f"分析进度: {cur+1}/{total} ({msg}: {code})")

    result = pm.run_daily(codes=codes, callback=progress_cb)

    logger.info(f"今日新增: {len(result.get('today_new', []))} 只")
    logger.info(f"今日更新: {len(result.get('today_updated', []))} 只")

    writer = CsvWriter()
    active_df = result.get("active_df")
    if active_df is not None and not active_df.empty:
        paths = writer.write_active(active_df)
        logger.info(f"活跃推荐表已写入: {paths}")

    recs = result.get("recommendations", [])
    if recs:
        from portfolio.models import Recommendation
        history_rows = [r.to_history_row() for r in recs]
        import pandas as pd
        history_df = pd.DataFrame(history_rows)
        hist_path = writer.write_history(history_df)
        logger.info(f"历史推荐记录已写入: {hist_path}")

    if not no_push and recs:
        logger.info("=== 推送企业微信 ===")
        pusher = WechatPusher()
        push_result = pusher.push_recommendations(recs, date=today)
        if push_result.ok:
            logger.info("企微推送成功")
        else:
            logger.warning(f"企微推送失败: {push_result.error}")

        active_count = len(active_df) if active_df is not None else 0
        pusher.push_summary(
            active_count=active_count,
            new_count=len(result.get("today_new", [])),
            updated_count=len(result.get("today_updated", [])),
            date=today,
        )

    logger.info(f"=== StockX 每日分析完成 ===")
    return result


def main():
    parser = argparse.ArgumentParser(description="StockX 股票/基金分析引擎")
    parser.add_argument("--skip-update", action="store_true",
                        help="跳过数据更新，仅运行分析")
    parser.add_argument("--no-push", action="store_true",
                        help="不推送企业微信")
    parser.add_argument("--codes", nargs="+", default=None,
                        help="仅分析指定股票代码")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="日志级别")
    parser.add_argument("--llm", action="store_true",
                        help="启用LLM大模型增强分析")
    args = parser.parse_args()

    logging.getLogger("stockx").setLevel(getattr(logging, args.log_level))

    try:
        result = run_analysis_and_portfolio(
            codes=args.codes,
            skip_update=args.skip_update,
            no_push=args.no_push,
            enable_llm=args.llm,
        )
        print(f"\n✅ 分析完成!")
        print(f"   日期: {result.get('date', '')}")
        print(f"   今日新增推荐: {len(result.get('today_new', []))} 只")
        print(f"   今日更新推荐: {len(result.get('today_updated', []))} 只")
        active_df = result.get("active_df")
        if active_df is not None:
            print(f"   活跃推荐总数: {len(active_df)} 只")
    except Exception as e:
        logger.exception(f"运行失败: {e}")
        print(f"\n❌ 运行失败: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()