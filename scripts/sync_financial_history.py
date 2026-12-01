"""sync_financial_history.py — 红利候选池年报历史补齐（加长 financials_raw 至 5 个年度）

【01 模块定位】
  层归属：M1 数据层的**定向补数脚本**（运维目录 `scripts/`），
  服务于 M2/策略层「红利低估值」策略的历史深度需求。
  上游依赖：`stockx.db.get_connection`、`stockx.strategy_screens`
  （复用 `DIV_CONTINUITY_YEARS` / `DIV_MIN_YIELD_PCT` 常量，**不复制数值**）、
  新浪财经 `CompanyFinanceService.getFinanceReport2022`。
  落点：DuckDB `financials_raw`（**表结构不变**，仅补插更早报告期）。

【02 作用与目的】
  **一句话原则**：`financials_raw` 默认只保留最近 8 个报告期（约 2 年），
  而 SSM 25-30「近 `DIV_ROE_YEARS` 年 ROE 标准差」需要 5 个完整年度报告期；
  本脚本**只对红利候选池做「加长历史」补齐，不做全市场重拉**（省请求量）。

  候选池口径（与 `stockx/strategy_screens.py` 红利策略同源）：
  股息率 ≥ `DIV_MIN_YIELD_PCT` 且最近 `DIV_CONTINUITY_YEARS` 个完整年度
  每年都有现金分红。理由：不满足股息率/连续分红的标的在策略第一步即被淘汰，
  无需为其补齐 ROE 历史。

  流程：解析基准日 → 算候选池 → 查各标的已有年度报告期数 →
  不足 `HISTORY_MIN_ANNUAL` 期的进入 `todo` → 逐票拉三表 → 幂等落库 →
  回读校验「年报足量」数量。

【03 输入 / 输出】
  CLI：
    `python scripts/sync_financial_history.py`                     # dry-run，只打印待补清单
    `python scripts/sync_financial_history.py --apply`             # 实际落库
    `python scripts/sync_financial_history.py --apply --limit 20`  # 只处理前 20 只（冒烟）
    `--date YYYY-MM-DD` 可显式指定基准日（默认取 `bars_1d` 的 `MAX(date)`）。
  输入：`bars_1d`（基准日与收盘价）、`adj_factors`（分红与连续年度）、
        `financials_raw`（已有报告期数）、新浪接口（三表历史）。
  输出：日志 `data/dividend_history_sync.log`（**追加写**）+ `financials_raw` 写入。
  退出码：正常返回；`bars_1d` 为空且未指定 `--date` 时抛 `RuntimeError`（非 0）。

【04 关键口径】
  - **参数集中在模块顶部**（PRM 20-40 合规，本脚本是 `scripts/` 下的正面样本）：
    `HISTORY_NUM_PERIODS = 24`（单次请求 24 期 ≈ 6 个年报）/
    `HISTORY_MIN_ANNUAL = 5`（目标年度报告期数，支撑 ROE 标准差）/
    `HISTORY_LOOKBACK_YEARS = 6`（年报回看年数）/
    `REQUEST_INTERVAL_SEC = 0.15` / `REQUEST_RETRIES = 2` / `REQUEST_TIMEOUT_SEC = 20`；
  - **年度报告期判定**：`MONTH(report_date)=12 AND DAY=31`，即只认年报（`12-31`），
    **季报不计入 `HISTORY_MIN_ANNUAL`**；
  - **候选池 SQL 三段 CTE**：`px`（30 日内最近收盘价）/
    `d12`（近 365 日现金分红合计）/ `cont`（连续年度分红）；
    **股息率口径 `(d12.div12 / 10.0) / px.c * 100`** ——
    `cash_div` 单位是「每 10 股派 X 元」，故先除 10（**若上游改为每股分红，
    此处会系统性放大 10 倍**）；
  - **`INSERT OR IGNORE`**：幂等，**已存在的报告期不覆盖**；
  - **基准日 `resolve_trade_date`**：`--date` 优先，否则 `MAX(bars_1d.date)`；
  - **`REPORT_CONFIG`** 为二元组 `(source, 中文名)`，**无死字段**（优于其它同步脚本）；
  - **dry-run 是默认行为**：`--apply` 才落库，**默认零副作用**（安全设计）；
  - **`--limit` 只在 `todo` 切片**：便于冒烟验证而不影响其余标的。

【05 限制与已知缺陷】
  - **`fetch_report` 的重试无「最后一次成功判定」**：`for attempt in range(REQUEST_RETRIES)`
    中 `continue` 后若最终仍未成功，`payload` 保持 `None` → 返回 `[]`，
    **静默表现为「该股无财报」**（不计数、不告警）；
  - **`except Exception: time.sleep(...)`**：异常一律重试，**不区分网络错误与解析错误**
    （解析错误重试无意义，白等 1s + 3s）；
  - **`INSERT OR IGNORE`**：财报重述后旧值不更新（与其它财报脚本同问题）；
  - **`annual_period_counts` 的 `YEAR(f.report_date) >= trade_date.year - HISTORY_LOOKBACK_YEARS`**：
    用**自然年**而非「滚动 6 年」，1 月初运行时会少覆盖一个年度窗口；
  - **`get_prefix()` 第六处复制实现**（缺 `sh/sz/bj` 前缀判定，
    与 `sync_financial_robust.py` 同为简化版）；
  - **`LOG_PATH` 硬编码 `d:/Python/StockX`**（`BASE = Path(r"d:/Python/StockX")`，
    违反 PRM 20-10）；
  - **`_LOG_F` 全局变量 + `global` 声明**：日志句柄以模块级单例存在，
    虽有 `finally: _LOG_F.close()` 保护，但**并发/重入调用会互相覆盖句柄**；
  - **单票失败（`empty`）只计数不记录股票代码**：无法定位哪些标的需重跑；
  - **无请求级限流的动态调整**：固定 0.15s，新浪若降速不会自适应。

【06 维护指引】
  - **必修**：`fetch_report` 失败要**记录 `(code, source, reason)`**，
    并在结尾输出「待重跑清单」，避免「静默无财报」。
  - **必修**：`get_prefix()` 改为共享模块（当前已出现六个副本）。
  - **必修**：`BASE` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **建议**：`annual_period_counts` 的年度窗口改滚动口径
    （`report_date >= trade_date - INTERVAL 6 YEAR`）。
  - **建议**：`INSERT OR IGNORE` 对最近 1–2 个年度改为「值不同则更新」，
    兼顾重述修正与幂等。
  - **参考**：本脚本是 `scripts/` 下**结构最规范**的样本（`main()` + `argparse` +
    dry-run + 参数集中 + 复用策略常量），其余同步脚本宜向此对齐。
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stockx.db import get_connection
from stockx.strategy_screens import DIV_CONTINUITY_YEARS, DIV_MIN_YIELD_PCT

BASE = Path(r"d:\Python\StockX")
LOG_PATH = BASE / "data" / "dividend_history_sync.log"

# ---- 拉取与落库参数（PRM 20-40：集中在此，不散落函数体）----
HISTORY_NUM_PERIODS = 24          # 单次请求报告期数（24 期 ≈ 6 个年报）
HISTORY_MIN_ANNUAL = 5            # 目标：至少 5 个年度报告期（支撑 ROE 标准差）
HISTORY_LOOKBACK_YEARS = 6        # 年报回看年数
REQUEST_INTERVAL_SEC = 0.15       # 请求间隔（限流）
REQUEST_RETRIES = 2               # 单接口重试次数
REQUEST_TIMEOUT_SEC = 20

REPORT_CONFIG = (
    ("lrb", "利润表"),
    ("fzb", "资产负债表"),
    ("llb", "现金流量表"),
)

SINA_URL = "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

_LOG_F = None


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    if _LOG_F:
        _LOG_F.write(line + "\n")
        _LOG_F.flush()


def get_prefix(code: str) -> str:
    c = str(code).strip().upper()
    if "." in c:
        c, sfx = c.split(".")
        if sfx in ("SH", "XSHG"):
            return "sh"
        if sfx in ("SZ", "XSHE"):
            return "sz"
        if sfx in ("BJ",):
            return "bj"
    if c.startswith("92"):
        return "bj"
    if c in ("000300", "000905", "000016", "000688", "000852", "000010"):
        return "sh"
    if c.startswith(("5", "6", "9")):
        return "sh"
    if c.startswith(("4", "8")):
        return "bj"
    return "sz"


def fetch_report(code: str, source: str) -> list[dict]:
    """拉取单只股票单张报表的 HISTORY_NUM_PERIODS 个报告期。"""
    params = {
        "paperCode": f"{get_prefix(code)}{code}",
        "source": source,
        "type": "0",
        "page": "1",
        "num": str(HISTORY_NUM_PERIODS),
    }
    payload = None
    for attempt in range(REQUEST_RETRIES):
        try:
            r = SESSION.get(SINA_URL, params=params, timeout=REQUEST_TIMEOUT_SEC)
            if r.status_code != 200:
                time.sleep(1 + attempt * 2)
                continue
            payload = r.json() or {}
            break
        except Exception:
            time.sleep(1 + attempt * 2)
    if not payload:
        return []

    report_list = ((payload.get("result") or {}).get("data") or {}).get("report_list") or {}
    rows: list[dict] = []
    for period in sorted(report_list.keys(), reverse=True):
        obj = report_list[period] or {}
        report_date = f"{period[:4]}-{period[4:6]}-{period[6:8]}"
        for it in (obj.get("data") or []):
            if not it:
                continue
            title = it.get("item_title")
            value = it.get("item_value")
            if not title or value is None:
                continue
            try:
                val = float(str(value).replace(",", ""))
            except Exception:
                continue
            yoy = None
            raw_yoy = it.get("item_tongbi")
            if raw_yoy not in (None, "", "None"):
                try:
                    yoy = float(str(raw_yoy).replace(",", ""))
                except Exception:
                    yoy = None
            rows.append(
                {
                    "report_date": report_date,
                    "item_name": title,
                    "item_value": val,
                    "yoy_change": yoy,
                }
            )
    return rows


def resolve_trade_date(conn, override: str | None) -> date:
    if override:
        return date.fromisoformat(override)
    row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
    if not row or row[0] is None:
        raise RuntimeError("bars_1d 为空，无法确定基准日；请用 --date 指定")
    return row[0]


def candidate_pool(conn, trade_date: date) -> list[str]:
    """红利候选池：股息率达标 + 最近 DIV_CONTINUITY_YEARS 个完整年度连续分红。"""
    end_year = trade_date.year - 1
    start_year = end_year - DIV_CONTINUITY_YEARS + 1
    rows = conn.execute(
        f"""
        WITH px AS (
            SELECT symbol, "close" AS c,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM bars_1d
            WHERE date <= CAST(? AS DATE)
              AND date >= CAST(? AS DATE) - INTERVAL 30 DAY
        ), d12 AS (
            SELECT symbol, SUM(cash_div) AS div12
            FROM adj_factors
            WHERE ex_date <= CAST(? AS DATE)
              AND ex_date >= CAST(? AS DATE) - INTERVAL 365 DAY
            GROUP BY symbol
        ), cont AS (
            SELECT symbol
            FROM adj_factors
            WHERE cash_div > 0
              AND YEAR(ex_date) BETWEEN {start_year} AND {end_year}
            GROUP BY symbol
            HAVING COUNT(DISTINCT YEAR(ex_date)) = {DIV_CONTINUITY_YEARS}
        )
        SELECT px.symbol
        FROM px
        JOIN d12  ON d12.symbol  = px.symbol
        JOIN cont ON cont.symbol = px.symbol
        WHERE px.rn = 1
          AND px.c > 0
          AND (d12.div12 / 10.0) / px.c * 100 >= {DIV_MIN_YIELD_PCT}
        ORDER BY px.symbol
        """,
        (trade_date,) * 4,
    ).fetchall()
    return [r[0] for r in rows]


def annual_period_counts(conn, symbols: list[str], trade_date: date) -> dict[str, int]:
    """各标的在 financials_raw 中已存在的年度报告期数（12-31，近 HISTORY_LOOKBACK_YEARS 年）。"""
    if not symbols:
        return {}
    conn.register("_sym_pool", pd.DataFrame({"symbol": symbols}))
    rows = conn.execute(
        f"""
        SELECT f.symbol, COUNT(DISTINCT f.report_date) AS n
        FROM financials_raw f
        JOIN _sym_pool p ON p.symbol = f.symbol
        WHERE MONTH(f.report_date) = 12 AND DAY(f.report_date) = 31
          AND YEAR(f.report_date) >= {trade_date.year} - {HISTORY_LOOKBACK_YEARS}
        GROUP BY f.symbol
        """,
    ).fetchall()
    conn.unregister("_sym_pool")
    return {r[0]: int(r[1]) for r in rows}


def flush_rows(conn, rows: list[tuple]) -> int:
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=["symbol", "report_date", "item_code", "value", "yoy_change"])
    df["report_date"] = pd.to_datetime(df["report_date"], errors="coerce").dt.date
    df = df.dropna(subset=["report_date"])
    if df.empty:
        return 0
    conn.register("_fin_hist_batch", df)
    conn.execute(
        "INSERT OR IGNORE INTO financials_raw "
        "(symbol, report_date, item_code, value, yoy_change) "
        "SELECT symbol, CAST(report_date AS DATE), item_code, value, yoy_change "
        "FROM _fin_hist_batch"
    )
    conn.unregister("_fin_hist_batch")
    return len(df)


def main() -> None:
    global _LOG_F
    parser = argparse.ArgumentParser(description="红利候选池年报历史补齐 → financials_raw")
    parser.add_argument("--apply", action="store_true", help="实际落库（默认 dry-run）")
    parser.add_argument("--date", type=str, default=None, help="基准日 YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 只（冒烟用）")
    args = parser.parse_args()

    _LOG_F = open(LOG_PATH, "a", encoding="utf-8")
    _LOG_F.write(f"\n=== Dividend History Sync @ {datetime.now()} ===\n")

    conn = get_connection()
    try:
        trade_date = resolve_trade_date(conn, args.date)
        log(f"基准日: {trade_date}")

        pool = candidate_pool(conn, trade_date)
        log(f"红利候选池: {len(pool)} 只（股息率≥{DIV_MIN_YIELD_PCT}% + 近{DIV_CONTINUITY_YEARS}年连续分红）")

        have = annual_period_counts(conn, pool, trade_date)
        todo = [s for s in pool if have.get(s, 0) < HISTORY_MIN_ANNUAL]
        log(f"已足量年报(≥{HISTORY_MIN_ANNUAL}期): {len(pool) - len(todo)} 只，待补齐: {len(todo)} 只")
        if args.limit:
            todo = todo[: args.limit]
            log(f"--limit 生效，本次只处理 {len(todo)} 只")

        if not args.apply:
            log("dry-run：未落库。示例待补清单: " + ", ".join(todo[:15]))
            return

        total_rows = 0
        ok, empty = 0, 0
        t0 = time.time()
        for i, code in enumerate(todo, 1):
            batch: list[tuple] = []
            for source, _cn in REPORT_CONFIG:
                rows = fetch_report(code, source)
                if not rows:
                    continue
                for r in rows:
                    batch.append((code, r["report_date"], r["item_name"], r["item_value"], r["yoy_change"]))
                time.sleep(REQUEST_INTERVAL_SEC)
            if not batch:
                empty += 1
            else:
                total_rows += flush_rows(conn, batch)
                ok += 1
            if i % 50 == 0 or i == len(todo):
                elapsed = time.time() - t0
                rate = i / elapsed if elapsed > 0 else 0
                eta = (len(todo) - i) / rate if rate > 0 else 0
                log(f"  [{i}/{len(todo)}] ok={ok} empty={empty} rows={total_rows} "
                    f"| {rate:.2f} stk/s | ETA={eta/60:.1f}min")

        after = annual_period_counts(conn, todo, trade_date)
        good = sum(1 for s in todo if after.get(s, 0) >= HISTORY_MIN_ANNUAL)
        log(f"完成：写入 {total_rows} 行；年报足量 {good}/{len(todo)} 只")
        log(f"耗时 {(time.time() - t0) / 60:.1f} 分钟")
    finally:
        conn.close()
        _LOG_F.close()


if __name__ == "__main__":
    main()