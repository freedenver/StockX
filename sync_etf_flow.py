"""sync_etf_flow.py — ETF 份额流日更同步（M1 ETF 管道）

【01 模块定位】
  层归属：M1 数据层的**ETF 份额流日更编排脚本**（薄壳，判定逻辑在 `m1_data`）。
  上游依赖：`stockx/m1_data/sources/etf_flow.py` 的
           `fetch_all_etf_shares`（沪深交易所 ETF 份额抓取）与
           `save_etf_to_csv`（CSV 落盘）。
  下游引用：ETF 资金流分析、份额差分估算的净申赎序列。

【02 作用与目的】
  每个交易日收盘后同步全市场 ETF 份额数据，用**份额差分**估算资金净申赎。
  两层数据源分工：
    - 上交所 `fund_etf_scale_sse`：**快照接口**，只给最新日；
    - 深交所 `fund_scale_daily_szse`：**历史窗口接口**，给最近 N 天
      （默认 `--lookback 10`），差分需要前一日基数，故必须回看。

  三条设计约束：
    1. **排除货币 ETF**（份额变动由申赎套利驱动，不反映权益资金偏好）；
    2. **量纲校验**：份额 `< 1000 万份` 标记 `share_unit_verified=False`
       （可能是「份」与「万份」单位混淆，不阻断入库但打标记）；
    3. **独立水位线**（`data/checkpoints/etf_flow.json`）：
       ETF 管道失败**不阻塞**个股资金流管道，反之亦然。

  `est_net_flow`（份额变化 × 净值）是**预留派生字段**，净值数据尚未接入，当前不计算。

【03 输入 / 输出】
  CLI：`[--date YYYY-MM-DD|YYYYMMDD] [--lookback 10] [--force]`
  输出：`data/csv/a_etf_share_flow/etf_share_flow_{YYYYMMDD}.csv`
       + 水位线 `data/checkpoints/etf_flow.json`
       + 日志 `data/_sync_etf_flow.log`（追加）。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **目标日默认取系统当前日**（`datetime.now()`），**不是**最近交易日 ——
    非交易日运行会抓到空结果并打印「可能是交易日未更新」（不报错）；
  - **水位线比较用 `YYYYMMDD` 字符串字典序**：`last_date >= target_str` 即跳过，
    字符串比较对同格式日期等价于日期比较；
  - **`--force` 忽略水位线**：用于重抓当日（接口延迟发布时补抓）；
  - **`target_str = str(target_date).replace("-", "")[:8]`**：
    兼容 `2026-10-29` 与 `20261029` 两种入参；
  - **`unverified` 统计**：`share_unit_verified` 为假值的条数，
    仅提示不阻断（量纲问题需人工核对，非数据错误）；
  - **净申赎用 `share_change > 0 / < 0` 分别求和**：正为申购、负为赎回，
    **不合并成单一净值**（两者经济含义不同，合并会互相抵消）；
  - **水位线只在成功抓到非空数据后才写**：空结果直接 return，不推进水位线
    （避免「抓到空 → 水位线前进 → 后续不再重试」的漏数）。

【05 限制与已知缺陷】
  - **`log()` 的 `except Exception: pass`**：日志文件写失败被静默吞掉，
    不影响主流程（可接受，但排障时可能缺日志）；
  - **`load_watermark()` 的 `except Exception: return ""`**：
    JSON 损坏时返回空串 → 水位线失效 → 每次全量重抓（**不会漏数，但会重复抓**）；
  - **`save_watermark` 无原子性**：`write_text` 直接覆盖，进程中断会留下半个 JSON；
  - **目标日默认系统当前日**：非交易日运行会得到空结果，
    需靠人工判断，**没有交易日历校验**（与 PRM 20-30「90 日回退」口径不一致）；
  - **只写 CSV 不写 DuckDB**：ETF 份额未入 `bars_1d` 体系，
    下游若要用需另走 CSV 读取路径（跨层口径不统一）；
  - **`--lookback` 只影响深交所**：上交所是快照接口，回看参数对其无效
    （参数语义不对称，易误解）；
  - **`est_net_flow` 预留但未实现**：字段名暗示「已可用」，
    实际为空，属**误导性接口**（应在列名或文档标注 `_pending`）；
  - **`df.get("share_unit_verified", [])`**：列缺失时静默按 0 条计，
    「未验证 0 条」与「无该列」不可区分。

【06 维护指引】
  - **必修**：目标日默认值改为「最近交易日」（取 `bars_1d` 或交易所日历），
    避免非交易日空跑（PRM 20-30）。
  - **建议**：`save_watermark` 改「写 `.tmp` + `os.replace`」原子替换。
  - **建议**：`est_net_flow` 接入净值数据后计算，或改名标注 pending。
  - 判定口径与字段变更须同步 `docs/data_pipeline.md` 与 `SCHEMA.md`（PRM 10-10）。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stockx.m1_data.sources.etf_flow import (
    fetch_all_etf_shares,
    save_etf_to_csv,
)

# 目录常量
BASE = Path(__file__).parent
CSV_DIR = BASE / "data" / "csv" / "a_etf_share_flow"
CKPT_DIR = BASE / "data" / "checkpoints"
CKPT_FILE = CKPT_DIR / "etf_flow.json"
LOG_FILE = BASE / "data" / "_sync_etf_flow.log"

CSV_DIR.mkdir(parents=True, exist_ok=True)
CKPT_DIR.mkdir(parents=True, exist_ok=True)


def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_watermark() -> str:
    if CKPT_FILE.exists():
        try:
            return json.loads(CKPT_FILE.read_text(encoding="utf-8")).get("last_date", "")
        except Exception:
            return ""
    return ""


def save_watermark(d: str):
    CKPT_FILE.write_text(
        json.dumps({"last_date": d, "updated": datetime.now().isoformat()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description="ETF 份额流日更同步")
    parser.add_argument("--date", type=str, help="目标日期 YYYY-MM-DD 或 YYYYMMDD")
    parser.add_argument("--lookback", type=int, default=10, help="深交所回看天数（默认 10）")
    parser.add_argument("--force", action="store_true", help="忽略水位线，强制重新获取")
    args = parser.parse_args()

    t_start = time.time()
    log("=" * 60)
    log(f"ETF 份额流同步 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    target_date = args.date or datetime.now().strftime("%Y-%m-%d")
    target_str = str(target_date).replace("-", "")[:8]

    last_date = load_watermark()
    if not args.force and last_date and last_date >= target_str:
        log(f"水位线 {last_date} >= 目标 {target_str}，已是最新，跳过")
        return

    log(f"目标日期: {target_str} | 回看: {args.lookback} 天")

    df = fetch_all_etf_shares(
        latest_date=target_date,
        lookback_days=args.lookback,
    )

    if df.empty:
        log("未获取到任何 ETF 份额数据（可能是交易日未更新或接口不可用）")
        return

    # 保存到 CSV
    csv_path = CSV_DIR / f"etf_share_flow_{target_str}.csv"
    n = save_etf_to_csv(df, csv_path)

    elapsed = time.time() - t_start

    unverified = sum(1 for v in df.get("share_unit_verified", []) if not v)
    sse_count = sum(1 for m in df.get("market", []) if m == "SSE")
    szse_count = sum(1 for m in df.get("market", []) if m == "SZSE")

    log(f"\n{'=' * 60}")
    log(f"ETF 同步完成 | 耗时: {elapsed:.1f}s")
    log(f"  总记录: {len(df)} 条 | 新写入: {n} 行")
    log(f"  上交所: {sse_count} 只 | 深交所: {szse_count} 只")
    log(f"  未验证量纲: {unverified} 条（share<1000万份）")
    log(f"  输出: {csv_path}")

    # 记录水位线
    save_watermark(target_str)

    # 汇总
    if not df.empty and "share_change" in df.columns:
        total_in = df[df["share_change"] > 0]["share_change"].sum()
        total_out = df[df["share_change"] < 0]["share_change"].sum()
        log(f"  净申购份额: {total_in:,.0f} | 净赎回份额: {total_out:,.0f}")

    log(f"{'=' * 60}")


if __name__ == "__main__":
    main()