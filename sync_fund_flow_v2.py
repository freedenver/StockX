"""sync_fund_flow_v2.py — 个股资金流日更同步（M1 资金流管道，AKShare 优先 + EM 兜底）

【01 模块定位】
  层归属：M1 数据层的**资金流日更管道**（写 `data/csv/a_fund_flow/*.csv`）。
  上游依赖：`stockx.m1_data.sources.fund_flow` 的 `fetch_stock_fund_flow`（内部双源降级：
           **AKShare `stock_individual_fund_flow` 为主 → 东财 push2his 直连兜底**）。
  下游引用：`sync_to_v3.py` → `capital_flow` / `fund_flow_daily` 表
           → 资金流因子（SSM 20-10 资金流调节）。
  股票清单来源：`v3_reader.get_all_kline_codes()`（**以 K 线 CSV 为分母**）。

【02 作用与目的】
  每日收盘后同步全部 A 股最新资金流到 CSV 层。

  六项运行特性：
    1. **双源降级**：AKShare 失败自动切 EM 直连（`--akshare-only` / `--em-only` 可锁定单源）；
    2. **串行 + 间隔 ≥ 1 秒**（`--delay`，默认 1.0）：防 IP 限流（**不做并发**）；
    3. **仅拉最近 N 天**（`--days` 默认 3）：增量去重保存，不重抓全历史；
    4. **断点续跑**：`data/checkpoints/fund_flow_v2.json` 记录 `done_codes`，
       `--checkpoint` 恢复、`--reset-checkpoint` 清空；
    5. **独立水位线**：ETF 同步失败不阻塞本管道（两条管道互不依赖）；
    6. **旧目录迁移**（`migrate_old_capital_flow`）：把 `a_capital_flow/*.csv`
       **复制**到新 `a_fund_flow/`（只复制目标不存在者，幂等）。

【03 输入 / 输出】
  CLI：`python sync_fund_flow_v2.py [--code 600519] [--checkpoint] [--reset-checkpoint]
       [--akshare-only] [--em-only] [--delay 1.0] [--days 3]`
  输出：`data/csv/a_fund_flow/{code}.csv` + 断点文件 + 日志 `data/_sync_fundflow_v2.log`。
  退出码：恒 0。

【04 关键口径】
  - **`CSV_DIR = data/csv/a_fund_flow`（新）**，旧目录 `data/csv/a_capital_flow`
    只作为**迁移来源**（`OLD_CAP_CSV_DIR`）；
  - **迁移是「复制」不是「移动」**：旧目录原样保留（避免误删历史，
    但也导致**两套目录长期并存**、下游读哪套必须明确）；
  - **`prefer_akshare` 的优先级逻辑**：`--akshare-only` 与 `--em-only` 同时给时，
    **后者胜**（`if args.em_only: prefer_akshare = False` 在 `akshare_only` 之后执行）；
  - **`--days` 默认 3**：与文档「最近 5 天」不符（文档旧值），以代码 3 为准；
  - **断点文件为纯 JSON 列表**：无版本号、无时间戳校验，
    跨版本变更字段会导致 `load_checkpoint` 返回 `[]`（静默从头开始）；
  - **`CSV_DIR.mkdir` / `CKPT_DIR.mkdir` 在导入期执行**：import 即建目录（副作用）；
  - **`log()` 的 `except Exception: pass`**：日志写失败静默；
  - **`_last_log_time` 全局列表**：用于进度节流（可变默认值的常见写法）。

【05 限制与已知缺陷】
  - **导入期副作用**（建目录 + 日志文件句柄）：作为库 import 会改文件系统；
  - **`--akshare-only` 与 `--em-only` 同时指定时不报错**，EM 静默胜出
    （应改为互斥参数报错）；
  - **迁移只复制不校验内容**：旧 CSV 若本身脏（口径错/列错），
    复制后**脏数据进入新目录**且无任何校验；
  - **断点无失效机制**：`done_codes` 只增不减，跨日后旧清单仍生效
    → `--checkpoint` 恢复会**跳过当日应有的股票**（需手动 `--reset-checkpoint`）；
  - **`--days` 与文档不一致**（代码 3 / 文档 5），属文档漂移；
  - **串行 1 秒间隔**：5700 只约 1.6 小时，**无并发**（是刻意设计，
    但无「已耗时/预计剩余」进度估算）；
  - **`load_checkpoint` 的 except 返回 `[]`**：断点文件损坏被当成「无断点」，
    静默重跑全量（耗时但不出错，属可接受降级）；
  - **无失败清单**：单只失败只计数不落盘，无法定向重跑。

【06 维护指引】
  - **必修**：`--akshare-only` / `--em-only` 改为 `argparse` 互斥组。
  - **必修**：断点加「日期」字段，跨日自动失效（当前需人工清）。
  - **建议**：失败股票写入 `data/checkpoints/fund_flow_v2_failed.json`，便于定向重试。
  - **建议**：`mkdir` 移到 `main()` 内，消除导入期副作用。
  - 本脚本与 `sync_fund_flow_v3.py` / `sync_fund_flow_sina.py` 同层并列，
    目标表一致（`capital_flow` / `fund_flow_daily`），改动须三处同步。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stockx.m1_data.sources.fund_flow import (
    fetch_stock_fund_flow,
    save_to_csv,
)
from v3_reader import get_all_kline_codes

# 目录常量
BASE = Path(__file__).parent
CSV_DIR = BASE / "data" / "csv" / "a_fund_flow"
CKPT_DIR = BASE / "data" / "checkpoints"
CKPT_FILE = CKPT_DIR / "fund_flow_v2.json"
LOG_FILE = BASE / "data" / "_sync_fundflow_v2.log"
OLD_CAP_CSV_DIR = BASE / "data" / "csv" / "a_capital_flow"  # 旧目录，可迁移

CSV_DIR.mkdir(parents=True, exist_ok=True)
CKPT_DIR.mkdir(parents=True, exist_ok=True)

_last_log_time = [time.time()]


def log(msg: str, to_file: bool = True):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    if to_file:
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def load_checkpoint() -> list[str]:
    if CKPT_FILE.exists():
        try:
            return json.loads(CKPT_FILE.read_text(encoding="utf-8")).get("done_codes", [])
        except Exception:
            return []
    return []


def save_checkpoint(done_codes: list[str]):
    CKPT_FILE.write_text(
        json.dumps({"done_codes": done_codes, "updated": datetime.now().isoformat()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def migrate_old_capital_flow():
    """将旧的 a_capital_flow CSV 迁移到新 a_fund_flow 目录。"""
    if not OLD_CAP_CSV_DIR.exists():
        return
    old_files = list(OLD_CAP_CSV_DIR.glob("*.csv"))
    if not old_files:
        return

    migrated = 0
    for fp in old_files:
        target = CSV_DIR / fp.name
        if not target.exists():
            import shutil
            shutil.copy2(fp, target)
            migrated += 1
    if migrated:
        log(f"[迁移] {migrated} 个旧资金流 CSV 已复制到 {CSV_DIR}")


def main():
    parser = argparse.ArgumentParser(description="个股资金流日更同步")
    parser.add_argument("--code", type=str, help="仅同步单只股票（调试用）")
    parser.add_argument("--checkpoint", action="store_true", help="从断点恢复")
    parser.add_argument("--reset-checkpoint", action="store_true", help="清除断点重新开始")
    parser.add_argument("--akshare-only", action="store_true", help="仅用 AKShare（不降级）")
    parser.add_argument("--em-only", action="store_true", help="仅用 EM 直连")
    parser.add_argument("--delay", type=float, default=1.0, help="请求间隔（秒），默认 1.0")
    parser.add_argument("--days", type=int, default=3, help="拉取最近N天数据")
    args = parser.parse_args()

    t_start = time.time()
    prefer_akshare = not args.em_only
    if args.akshare_only:
        prefer_akshare = True
    if args.em_only:
        prefer_akshare = False

    log("=" * 60)
    log(f"个股资金流同步 v2 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"模式: {'AKShare优先' if prefer_akshare else '仅EM直连'} | 间隔: {args.delay}s | 回看: {args.days}天")

    # 迁移旧 CSV
    migrate_old_capital_flow()

    # 断点处理
    done_codes = []
    if args.reset_checkpoint:
        if CKPT_FILE.exists():
            CKPT_FILE.unlink()
        log("[断点] 已清除")
    elif args.checkpoint:
        done_codes = load_checkpoint()
        log(f"[断点] 已恢复 {len(done_codes)} 条记录")

    # 获取股票列表
    if args.code:
        codes = [args.code]
        done_codes = []
    else:
        all_codes = get_all_kline_codes()
        done_set = set(done_codes)
        codes = [c for c in all_codes if c not in done_set]
        if not codes:
            log("所有股票已同步，无需操作")
            return
        log(f"股票池: {len(codes)} 只待同步 (共 {len(all_codes)} 只, 已完成 {len(done_codes)} 只)")

    ok_count = 0
    no_data_count = 0
    err_count = 0
    total_new = 0

    for i, code in enumerate(codes):
        if i > 0:
            jitter = (hash(code) % 100) / 300.0  # 0~0.33s
            time.sleep(args.delay + jitter)

        try:
            df = fetch_stock_fund_flow(
                code, days=args.days, prefer_akshare=prefer_akshare
            )
            if not df.empty:
                n = save_to_csv(code, df, CSV_DIR)
                total_new += n
                ok_count += 1
            else:
                no_data_count += 1
        except Exception as e:
            err_count += 1
            if err_count <= 5:
                log(f"  ERR {code}: {e}")

        # 每 100 只保存断点
        if (i + 1) % 100 == 0:
            done_codes.extend(codes[i - 99 : i + 1])
            save_checkpoint(done_codes)
            elapsed = time.time() - t_start
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            eta = (len(codes) - i - 1) / speed if speed > 0 else 0
            log(
                f"  [{i + 1}/{len(codes)}] ok={ok_count} no_data={no_data_count} "
                f"err={err_count} new_rows={total_new} "
                f"speed={speed:.1f}/s eta={eta:.0f}s"
            )

    # 最终保存断点
    done_codes.extend(codes)
    save_checkpoint(done_codes)

    elapsed = time.time() - t_start
    log(f"\n{'=' * 60}")
    log(f"同步完成 | 耗时: {elapsed:.0f}s ({elapsed/60:.1f}m)")
    log(f"  成功: {ok_count} | 无数据: {no_data_count} | 错误: {err_count}")
    log(f"  新写入: {total_new} 行")
    log(f"  CSV 覆盖: {len(list(CSV_DIR.glob('*.csv')))} 只")
    log(f"{'=' * 60}")


if __name__ == "__main__":
    main()