"""sync_all.py — StockX 全自动数据流水线 v3（一键编排 9 个步骤）

【01 模块定位】
  层归属：运维编排入口（子进程串行调度，自身不读写数据）。
  上游依赖：`STEPS` 列表里的 9 个子脚本 + 项目虚拟环境
           `.venv/Scripts/python.exe`。
  下游引用：`run_after_backfill.py`（第 4 步调用本脚本）、人工日常执行。

【02 作用与目的】
  一键执行：**API 同步 → CSV 输出 → CSV 转 DB → SQLite 双写校验 → PEG 计算
  → 可选选股分析**。

  数据管道（严格顺序，后者依赖前者产物）：
    BaoStock / 东财 API → CSV 层（sync_kline / sync_valuation / sync_cap）
      → `sync_to_v3.py`（CSV → `stockx.duckdb` 增量转换）
      → `sync_sqlite_mirror.py`（DuckDB → SQLite `stockx_v3.db` 双写校验/补齐）
      → `calc_peg_v3.py`（PEG 计算，双写 CSV + DB）
      → `stock_recommend_v2.py`（可选，多因子选股）
    旁路：`sync_cb_bond.py --apply`（可转债快照 → `cb_bond_daily`，直写 DuckDB）

  12 个步骤（`STEPS` 常量）：
    1 K线增量(tx) / 2 K线缺口补齐(qt) / 3 估值增量(dc) / 4 资金流增量(sina) /
    5 ETF份额流增量 / 6 可转债快照(`--apply`) / 7 **K线成交额换手补齐** /
    8 CSV→DB转换 / 9 **估值补列(tx)** / 10 SQLite双写校验 / 11 PEG计算(可选) /
    12 选股分析(可选, `--skip-fetch`)

  **v5.5.11 取数源替换（重要）**：原 STEPS 前 3 项为 `sync_kline_v2.py` /
  `sync_valuation_em.py` / `sync_fund_flow_v2.py`，全部替换 —— 三者均已实测不可用，
  详见 05 节「取数源错配」条目。替换后与 `docs/data_pipeline.md` 第 2 节一致。

【03 输入 / 输出】
  CLI：
    `--date YYYY-MM-DD`：**目标交易日**（缺省取「昨天且跳过周末」，与
       `sync_kline_tx.py` 的 `_resolve_target` 同语义）；传给 `DATE_STEPS` 里的步骤；
    `--no-peg`：跳过 PEG；
    `--with-recommend`：含选股分析；
    `--kline-only`：**仅**同步 K 线（含缺口补齐）；
    `--csv-only`：仅 CSV 层同步，跳过「CSV→DB」「SQLite 校验」「可转债快照」。
  输出：控制台分段日志（每步 `=` 分隔 + OK/FAILED/TIMEOUT/ERROR + 耗时）+ 汇总。
  退出码：**0 全部成功 / 1 存在失败步骤**（见 04 节）。

【04 关键口径】
  - **失败即停**：`run_step` 返回 False 时 `break`，后续步骤不执行 ——
    与 `run_after_backfill.py` 的「失败仍继续」相反（两脚本语义不一致）；
  - **脚本缺失视为失败**（v5.5.11 修正）：`run_step` 在脚本文件不存在时打印
    `FAILED (script not found)` 并 `return False`。原实现返回 True，会把
    「依赖没部署」误报成「本步无需执行」，属 fail-open 缺陷；
  - **`DATE_STEPS` 白名单传日期**：只有「K线增量」「K线缺口补齐」「估值增量」
    「估值补列」四步接受**位置参数**日期（CLI 均为 `script.py YYYY-MM-DD`）；
    其余步骤自行取最新日，多传会触发 argparse 报错；
  - **`DB_DIRECT_STEPS` 白名单**：`可转债快照` / `估值补列` 直接写 DuckDB、不落 CSV，
    `--csv-only` 时与 `CSV→DB转换` / `SQLite双写校验` 一并排除
    （v5.5.11 由硬编码名字匹配改为集合声明）；
  - **⚠「K线成交额换手补齐」必须排在 `CSV→DB转换` 之前（顺序不可调）**：
    `sync_kline_tx.py` 的 `append_csv` 对新行写 `"amount": "", "turn": ""`
    （腾讯日 K 接口不返回成交额与换手率），若直接进 `sync_to_v3`，
    `bars_1d.amount / turnover_rate` 全为 NULL —— 而 C2/C6（换手率）、
    C7（20 日均成交额）都取自 `bars_1d`，实测后果是 4,750 只判「换手率缺失」，
    候选池从 500+ 掉到 82。本步用通达信盘后包补精确成交额、东财流通市值自算换手率，
    仅填空值不覆盖；位置由 `TestValuationOrder` 与实测池规模锁定；
  - **⚠「估值补列」必须排在 `CSV→DB转换` 之后（顺序不可调）**：
    `sync_to_v3._flush` 用 `INSERT OR REPLACE INTO t (显式列清单) ... SELECT`，
    DuckDB 的 REPLACE 会**删除整行再插入**，未列在清单里的列被置 NULL。
    `sync_valuation_dc.py` 只写 `pe_ttm/pb_mrq/ps_ttm/pcf_ttm` 四列，
    若把 `估值补列` 排在其前，`total_mv / circ_mv / turnover_rate / pct_chg /
    amplitude` 会被下一步刷空 —— 实测后果是 C3/C6/C7 全市场判「市值缺失」，
    候选池归零。故该步骤位置由 05 节的实测回归用例锁定；
  - **`--kline-only` 含两步**：`K线增量` + `K线缺口补齐`（v5.5.11 修正，原只跑第 1 步）；
  - **`--csv-only` 排除四步**：`CSV→DB转换` / `SQLite双写校验` + `DB_DIRECT_STEPS`；
  - **子进程超时 7200 秒（2 小时）**，`cwd` 固定为脚本所在目录；
  - **固定用 `.venv/Scripts/python.exe`**：不受调用者解释器影响。

【05 限制与已知缺陷】
  - **取数源错配（v5.5.11 已修，此处留档说明为何不能换回）**：
    - `sync_kline_v2.py` 走 baostock `adjustflag="3"`（**不复权**），而 CSV 存量是
      **前复权** —— 混写会造成价格断裂且**不可逆**。该脚本本轮已加口径前置拦截；
    - `sync_valuation_em.py` 逐只请求（5,700 次），风控下整批失败并**卡死进程**
      （守护线程 `join` 无上限）；`sync_valuation_dc.py` 按交易日分页只需 12 个请求；
    - `sync_fund_flow_v2.py` 实测 0.7 只/秒（ETA 2 小时），且 500+ 请求后东财返回 501
      会连带让紧随的 v3 首屏 abort；`sync_fund_flow_sina.py` 10 线程可用。
  - **CDN 缓存缺口无法在本脚本内发现**：腾讯 K 线域名的 CDN 可能落后一个交易日，
    `sync_kline_tx.py` 会把「源端没给」与「已最新」都报 skip。`K线缺口补齐` 步骤
    用报价快照域（`qt.gtimg.cn`，与 K 线域不同源）补齐，属**必要**的第 2 步。
  - **无断点续跑**：中途失败后重跑会从第 1 步开始（增量脚本自身幂等，
    但耗时无法省）。
  - **`--kline-only` 与 `--csv-only` 可同时传但语义未定义**：
    `kline_only` 分支优先，`csv_only` 被忽略（无提示）。
  - **无并发**：12 步全串行，其中估值 / 资金流 / ETF 三步相互独立，
    理论可并行（当前不并行，总耗时偏长）。
  - **子进程 stdout 直连终端**：长任务日志不落盘，终端滚动丢失历史。

【06 维护指引】
  - 替换 `STEPS` 里的取数源前，**必须**先读该脚本的 01/04 节确认复权口径与
    单位口径是否与 CSV 存量一致；口径不一致的脚本不得进入本流水线。
  - 新增步骤 → 加进 `STEPS`；若该步骤 CLI 接受位置参数日期，同时加进 `DATE_STEPS`；
    若它直接写 DuckDB 不落 CSV，同时加进 `DB_DIRECT_STEPS`。
  - **移动「估值补列」位置前必读 04 节的 REPLACE 刷 NULL 说明**，
    并用 `tests/test_sync_pipeline_guards.py::TestValuationOrder` 验证。
  - 新增步骤后同步更新 `docs/data_pipeline.md` 第 2 节执行顺序（PRM 10-10）。
"""
import subprocess, sys, time, os
from pathlib import Path
from datetime import datetime, timedelta

# ---- v5.6.3 控制台编码兜底（修复 v5.6.2 暴露的流水线中断）----
# 本文件第 240 行的 "✗" 在 stdout 被重定向时（后台 run / 日志落盘）同样会抛
# UnicodeEncodeError —— 而且崩在「打印哪一步失败」这一行，导致失败原因与
# 汇总统计一起丢失，只剩一行 rc=1。与 `sync_kline_tx.py` 同款处置。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).parent
PYTHON = BASE / '.venv' / 'Scripts' / 'python.exe'

STEPS = [
    ("K线增量",        "sync_kline_tx.py"),
    ("K线缺口补齐",    "sync_kline_qt.py"),
    ("估值增量",        "sync_valuation_dc.py"),
    ("资金流增量",      "sync_fund_flow_sina.py"),
    ("ETF份额流增量",  "sync_etf_flow.py"),
    ("可转债快照",      "sync_cb_bond.py"),
    # ⚠ 必须排在 CSV→DB 之前：腾讯日 K（`sync_kline_tx.py`）写 CSV 时
    # amount / turn 两列恒为空字符串（见该脚本 `append_csv` 的 `"amount": ""`），
    # 若不先补，`sync_to_v3` 会把 NULL 写进 `bars_1d` —— 而 C2/C6（换手率）与
    # C7（20 日均成交额）取自 `bars_1d`，后果是全市场判「换手率缺失」，候选池归零。
    # 本步用通达信盘后包补**精确成交额**、用东财流通市值自算换手率，只填不覆盖。
    ("K线成交额换手补齐", "repair_bars_gap.py"),
    ("CSV→DB转换",     "sync_to_v3.py"),
    # ⚠ 必须排在 CSV→DB 之后：`sync_to_v3._flush` 用
    # `INSERT OR REPLACE INTO t (显式列清单)`，未列出的 total_mv / circ_mv /
    # turnover_rate / pct_chg / amplitude 会被刷成 NULL（C3/C6/C7 硬约束依赖它们）。
    # 本步直写 DuckDB 补这 5 列，放在前面会被下一步清空。
    ("估值补列",        "sync_valuation_tx.py"),
    ("SQLite双写校验",  "sync_sqlite_mirror.py"),
    ("PEG计算(可选)",   "calc_peg_v3.py"),
    ("选股分析(可选)",  "stock_recommend_v2.py"),
]

# 接受「位置参数日期」的步骤：CLI 均为 `script.py YYYY-MM-DD`（见 04 节）
DATE_STEPS = {"K线增量", "K线缺口补齐", "估值增量", "估值补列"}

# 接受 `--start/--end` 区间参数的步骤（不是位置参数，需单独拼装）
RANGE_STEPS = {"K线成交额换手补齐"}

# `--kline-only` 保留的步骤（K 线增量 + 缺口补齐）
KLINE_STEPS = {"K线增量", "K线缺口补齐"}

# 直接写 DuckDB、不落 CSV 的步骤：`--csv-only` 时必须排除（与「不转 DB」冲突）。
# 「K线成交额换手补齐」虽同时改 CSV，但它无条件写 `bars_1d`，故一并排除。
DB_DIRECT_STEPS = {"可转债快照", "估值补列", "K线成交额换手补齐"}


def resolve_target_date(explicit: str | None = None) -> str:
    """解析目标交易日：显式传入优先，缺省取「昨天且跳过周末」。

    与 `sync_kline_tx.py::_resolve_target` 同语义（**不查交易日历**，
    节假日会指向非交易日，下游脚本各自以「无数据」处理）。
    """
    if explicit:
        return explicit
    d = datetime.now().date() - timedelta(days=1)
    while d.weekday() >= 5:  # 5=周六 6=周日
        d -= timedelta(days=1)
    return d.isoformat()


def run_step(name, script, extra_args=None):
    script_path = BASE / script
    if not script_path.exists():
        # v5.5.11：缺依赖必须报警（原实现 return True 会把「没部署」误报成「无需执行」）
        print(f"  [{name}] FAILED (script not found: {script})")
        return False
    args = [str(PYTHON), str(script_path)]
    if extra_args:
        args.extend(extra_args)
    print(f"\n{'='*60}")
    print(f"  [{name}] Running: {' '.join(args)}")
    print(f"{'='*60}")
    t0 = time.time()
    try:
        result = subprocess.run(args, cwd=str(BASE), timeout=7200)
        elapsed = time.time() - t0
        if result.returncode == 0:
            print(f"  [{name}] OK ({elapsed:.0f}s)")
            return True
        else:
            print(f"  [{name}] FAILED (rc={result.returncode}, {elapsed:.0f}s)")
            return False
    except subprocess.TimeoutExpired:
        print(f"  [{name}] TIMEOUT (2h)")
        return False
    except Exception as e:
        print(f"  [{name}] ERROR: {e}")
        return False


def main():
    import argparse
    parser = argparse.ArgumentParser(description="StockX全自动数据流水线")
    parser.add_argument("--date", default=None,
                        help="目标交易日 YYYY-MM-DD（缺省=昨天且跳过周末）")
    parser.add_argument("--no-peg", action="store_true", help="跳过PEG计算")
    parser.add_argument("--with-recommend", action="store_true", help="含选股分析")
    parser.add_argument("--kline-only", action="store_true", help="仅同步K线")
    parser.add_argument("--csv-only", action="store_true", help="仅CSV层同步，不转DB")
    args = parser.parse_args()

    target_date = resolve_target_date(args.date)

    t_start = time.time()
    print(f"=== StockX 全自动流水线 v3 ===")
    print(f"开始时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"目标交易日: {target_date}")
    print(f"DB目标: stockx.duckdb")

    results = {}
    steps_to_run = []

    if args.kline_only:
        steps_to_run = [s for s in STEPS if s[0] in KLINE_STEPS]
    else:
        for name, script in STEPS:
            if name == "PEG计算(可选)" and args.no_peg:
                continue
            if name == "选股分析(可选)" and not args.with_recommend:
                continue
            if args.csv_only:
                # 「不转 DB」语义：排除 CSV→DB、SQLite 校验、以及直接写 DuckDB 的步骤
                if name in DB_DIRECT_STEPS or name in {"CSV→DB转换", "SQLite双写校验"}:
                    continue
            steps_to_run.append((name, script))

    for name, script in steps_to_run:
        extra = None
        if name == "选股分析(可选)":
            extra = ["--skip-fetch"]
        elif name == "可转债快照":
            extra = ["--apply"]
        elif name in RANGE_STEPS:
            # `--start/--end` 区间参数（与 DATE_STEPS 的位置参数区分）
            extra = ["--start", target_date, "--end", target_date]
        elif name in DATE_STEPS:
            extra = [target_date]
        ok = run_step(name, script, extra)
        results[name] = ok
        if not ok:
            print(f"\n  ✗ [{name}] 失败，流水线停止")
            break

    # 汇总
    elapsed = time.time() - t_start
    print(f"\n{'='*60}")
    print(f"流水线完成 | 总耗时: {elapsed:.0f}s ({elapsed/60:.1f}m)")
    print(f"完成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    ok_count = sum(1 for v in results.values() if v)
    fail_count = sum(1 for v in results.values() if not v)
    print(f"步骤: {ok_count}成功 / {fail_count}失败 / {len(results)}总计")
    print(f"{'='*60}")

    sys.exit(1 if fail_count > 0 else 0)

if __name__ == '__main__':
    main()