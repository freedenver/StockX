"""_sync_profit_forecast.py — 盈利预测（EPS 一致预期）同步（同花顺 HTML 解析）

【01 模块定位】
  层归属：M1 数据层的**盈利预测同步脚本**（运维目录 `scripts/`，`_` 前缀为历史遗留命名）。
  上游依赖：`stockx.db.get_connection`、同花顺
  `basic.10jqka.com.cn/new/{code}/worth.html`（**HTML 页面，`pandas.read_html` 解析**，
  零第三方解析依赖）。
  落点：DuckDB `profit_forecast` 表（`symbol / retrieved_date / fiscal_year /
  eps_avg / eps_low / eps_high / analysts / source`）。

【02 作用与目的】
  逐票抓取同花顺「投资价值分析」页面的**分析师一致预期表**
  （预测年度、机构家数、EPS 最低/均值/最高），为估值与成长因子提供前瞻数据。
  标的池取自 `bars_1d` 的 `DISTINCT symbol`（即有日线的股票）。

  表格识别策略（两段式）：
    1. 遍历 `read_html` 得到的全部 `DataFrame`，**优先选列名含
       「每股收益」或「均值」的那张表**；
    2. 识别不到则 **fallback 取 `dfs[0]`**（第一张表）。

【03 输入 / 输出】
  CLI：
    `python scripts/_sync_profit_forecast.py`           # 全市场
    `--limit N`                                         # 只跑前 N 只（冒烟）
    `--codes 600000 000001`                             # 指定标的
  输入：`bars_1d` 的 `DISTINCT symbol` + 同花顺 HTML。
  输出：日志 `data/_sync_profit_forecast.log`（**追加写**）+ `profit_forecast` 写入。
  退出码：恒 0。

【04 关键口径】
  - **`r.encoding = "gbk"` 强制**：同花顺返回 GBK 编码，不显式指定会中文乱码
    → 列名匹配「每股收益/均值」必然失败 → **全部落到 `dfs[0]` fallback**；
  - **`BATCH_COMMIT = 50` / `REQUEST_INTERVAL = 0.3` 秒**：
    批量阈值与请求间隔集中定义（PRM 20-40 合规）；
  - **`retrieved_date = 抓取当天`**（`datetime.date.today()`）：
    **这是「抓取日」而非「预测发布日」** —— 表语义是快照而非事件；
  - **`INSERT OR REPLACE`**：以 `(symbol, retrieved_date, fiscal_year)` 为键，
    **同一天重跑覆盖**；不同天则**累积多份快照**（表会随日增长）；
  - **`eps_avg > 0` 才入库**：负值/零值预测被**主动丢弃**（见 05 节口径说明）；
  - **`_parse_df` 的列位映射**：`iloc[0]` 预测年度 / `iloc[1]` 机构家数 /
    `iloc[2]` EPS 最低 / `iloc[3]` EPS 均值 / `iloc[4]` EPS 最高 ——
    **按位置取值，页面列序变更即全错位**；
  - **年度合法性校验**：`year_col.replace(".","").strip().isdigit()`，
    非纯数字列（如「平均」行）被跳过；
  - **`source` 恒 `"10jqka"`**。

【05 限制与已知缺陷】
  - **`log = Logger(LOG_FILE)` 在模块顶层构造**：**import 即打开日志文件**
    （导入期副作用）；`main()` 内**没有** `log.close()`，句柄泄漏到进程结束；
  - **`_parse_df` 按列位置取值（`iloc[1..4]`）**：同花顺页面改版（增删列、
    调序）会导致**静默错位**（把机构家数当 EPS、把 EPS 最高当均值），
    **且没有任何校验能发现**（这是本脚本最高风险的缺陷）；
  - **`_parse_df` 的 `except Exception: continue`**：单行解析失败**静默跳过**，
    不计数、不告警；
  - **`eps_avg <= 0` 主动丢弃**：亏损预测（`eps_avg < 0`）**完全不入库**，
    下游「盈利预测」因子对亏损股**恒为缺失** —— 与 SSM 10-10 fail-closed
    一致（缺失即不通过），但**需在文档中明确这是「故意丢弃」而非「无数据」**；
  - **`fetch_forecast` 的 `except Exception as e`**：最后一次尝试失败后
    记日志返回 `[]`，上层只计 `total_empty`，**不区分「无覆盖」与「抓取失败」**；
  - **fallback 取 `dfs[0]` 极不可靠**：页面第一张表可能是财务摘要而非预测表，
    **会解析出错误数据并入库**（无字段校验兜底）；
  - **`REQUEST_INTERVAL` 只在 `i % 10 == 0` 时 sleep**：即**每 10 只睡 0.3s**，
    平均每只 0.03s —— **实际限流远弱于字面语义**（见 04 节的 `0.3` 描述易误读）；
  - **`get_stock_codes` 依赖 `bars_1d`**：无日线标的永不覆盖；
  - **`log.close()` 从未调用**。

【06 维护指引】
  - **必修**：`_parse_df` 改为**按列名匹配**（而非 `iloc` 位置），
    并对列名做白名单校验，**校验失败即丢弃整表**（宁可缺失不可错位）。
  - **必修**：fallback `dfs[0]` **必须加结构校验**（至少验证首列是年度数字），
    否则应返回 `[]` 而非硬解析。
  - **必修**：`Logger` 移到 `main()` 内构造，`finally` 中 `close()`。
  - **必修**：`REQUEST_INTERVAL` 改为**每只都 sleep**（当前每 10 只睡一次，
    实际速率是设计值的 10 倍）。
  - **建议**：`total_empty` 拆分为「无覆盖 / 抓取失败 / 解析失败」三类计数。
  - **建议**：在 `docs/data_pipeline.md` 明确「亏损预测不入库」的口径。
"""
import requests
import sys
import os
import datetime
import time
import io
import pandas as pd

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

LOG_FILE = os.path.join(os.path.dirname(__file__), '..', 'data', '_sync_profit_forecast.log')
LOG_FILE = os.path.abspath(LOG_FILE)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/117.0.0.0 Safari/537.36"
BATCH_COMMIT = 50
REQUEST_INTERVAL = 0.3  # seconds between requests to avoid rate limiting


class Logger:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8")
        self.f.write(f"\n=== Profit Forecast Sync Start: {datetime.datetime.now()} ===\n")
        self.f.flush()

    def log(self, msg):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def close(self):
        self.f.close()


log = Logger(LOG_FILE)


def get_stock_codes(conn):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT symbol FROM bars_1d ORDER BY symbol").fetchall()]


def fetch_forecast(code, retries=2):
    url = f"https://basic.10jqka.com.cn/new/{code}/worth.html"
    headers = {
        "User-Agent": UA,
        "Referer": "https://basic.10jqka.com.cn/",
    }
    for attempt in range(retries):
        try:
            r = requests.get(url, headers=headers, timeout=15)
            r.encoding = "gbk"
            dfs = pd.read_html(io.StringIO(r.text))
            for df in dfs:
                cols = [str(c) for c in df.columns]
                if any("每股收益" in c or "均值" in c for c in cols):
                    return _parse_df(code, df)
            # Fallback
            return _parse_df(code, dfs[0]) if dfs else []
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(1 + attempt * 2)
                continue
            log.log(f"Error fetching {code}: {e}")
            return []
    return []


def _parse_df(code, df):
    results = []
    retrieved_date = datetime.date.today().strftime("%Y-%m-%d")
    for _, row in df.iterrows():
        try:
            year_col = str(row.iloc[0]) if len(row) > 0 else ""
            if not year_col or not year_col.replace(".", "").strip().isdigit():
                continue
            try:
                fiscal_year = float(year_col)
            except ValueError:
                continue

            analysts = int(row.iloc[1]) if len(row) > 1 and pd.notna(row.iloc[1]) else 0
            eps_low = float(row.iloc[2]) if len(row) > 2 and pd.notna(row.iloc[2]) else None
            eps_avg = float(row.iloc[3]) if len(row) > 3 and pd.notna(row.iloc[3]) else None
            eps_high = float(row.iloc[4]) if len(row) > 4 and pd.notna(row.iloc[4]) else None

            if eps_avg is not None and eps_avg > 0:
                results.append({
                    "code": code,
                    "retrieved_date": retrieved_date,
                    "fiscal_year": int(fiscal_year),
                    "eps_avg": eps_avg,
                    "eps_low": eps_low,
                    "eps_high": eps_high,
                    "analysts": analysts,
                })
        except Exception:
            continue
    return results


def sync_batch(conn, batch):
    rows = []
    for rec in batch:
        try:
            rows.append((
                rec["code"], rec["retrieved_date"], rec["fiscal_year"],
                rec["eps_avg"], rec["eps_low"], rec["eps_high"],
                rec["analysts"], "10jqka",
            ))
        except Exception as e:
            log.log(f"DB error {rec.get('code')}: {e}")

    if not rows:
        return 0

    df = pd.DataFrame(rows, columns=[
        'symbol', 'retrieved_date', 'fiscal_year', 'eps_avg',
        'eps_low', 'eps_high', 'analysts', 'source'])
    df['retrieved_date'] = pd.to_datetime(df['retrieved_date'], errors='coerce').dt.date
    df = df.dropna(subset=['retrieved_date'])
    if df.empty:
        return 0
    conn.register('_pf_batch', df)
    conn.execute(
        "INSERT OR REPLACE INTO profit_forecast "
        "(symbol, retrieved_date, fiscal_year, eps_avg, eps_low, eps_high, analysts, source) "
        "SELECT symbol, CAST(retrieved_date AS DATE), fiscal_year, eps_avg, eps_low, "
        "eps_high, analysts, source FROM _pf_batch"
    )
    conn.unregister('_pf_batch')
    return len(df)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="Limit stocks (0=all)")
    parser.add_argument("--codes", nargs="*", help="Specific stock codes")
    args = parser.parse_args()

    conn = get_connection()

    if args.codes:
        codes = args.codes
    else:
        codes = get_stock_codes(conn)
        if args.limit:
            codes = codes[:args.limit]

    total = len(codes)
    log.log(f"Target: {total} stocks")
    total_inserted = 0
    total_empty = 0
    batch = []

    for i, code in enumerate(codes):
        forecasts = fetch_forecast(code)
        if forecasts:
            batch.extend(forecasts)
        else:
            total_empty += 1

        if len(batch) >= BATCH_COMMIT:
            total_inserted += sync_batch(conn, batch)
            batch = []
            pct = (i + 1) / total * 100
            log.log(f"Progress: {i+1}/{total} ({pct:.1f}%) | inserted={total_inserted} empty={total_empty}")

        if i > 0 and i % 10 == 0:
            time.sleep(REQUEST_INTERVAL)

    if batch:
        total_inserted += sync_batch(conn, batch)

    conn.close()
    log.log(f"Done. Total: {total_inserted} rows, {total_empty} stocks without coverage.")


if __name__ == "__main__":
    main()