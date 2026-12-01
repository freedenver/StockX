"""_sync_lockup_expiry.py — 限售解禁数据同步（东财 RPT_LIFT_STAGE，落 lockup_expiry）

【01 模块定位】
  层归属：M1 数据层的**解禁数据同步脚本**（运维目录 `scripts/`，`_` 前缀为历史遗留命名）。
  上游依赖：`stockx.db.get_connection`、东财
  `datacenter-web.eastmoney.com/api/data/v1/get`（`reportName=RPT_LIFT_STAGE`）。
  落点：DuckDB `lockup_expiry` 表（`symbol / unlock_date / unlock_type /
  unlock_ratio / source`）。

【02 作用与目的】
  逐票拉取「限售股解禁」明细（解禁日、股份类型、解禁比例），
  为风控层的「解禁压力」因子提供数据基础。
  标的池取自 `bars_1d` 的 `DISTINCT symbol`（**即有日线的股票**，
  比 `securities` 更窄 —— 退市/停牌无日线的股票不会同步）。

  防封禁设计（与 `sync_all_eastmoney.py` 同源）：
  `em_get()` 强制 `EM_MIN_INTERVAL`（默认 1.0s，可由环境变量覆盖）+ 随机抖动。

【03 输入 / 输出】
  CLI：
    `python scripts/_sync_lockup_expiry.py`            # 全市场
    `--limit N`                                        # 只跑前 N 只（冒烟）
    `--codes 600000 000001`                            # 指定标的
  输入：`bars_1d` 的 `DISTINCT symbol` + 东财接口。
  输出：日志 `data/_sync_lockup_expiry.log`（**追加写**）+ `lockup_expiry` 写入。
  退出码：恒 0。

【04 关键口径】
  - **`EM_MIN_INTERVAL` 取环境变量**（`float(os.environ.get("EM_MIN_INTERVAL", "1.0"))`）：
    可运行时调高降低，**比 `sync_all_eastmoney.py` 的硬编码 1.5 更灵活**；
  - **`page_size=50` 且 `pageNumber="1"` 硬编码**：**只取第一页**，
    解禁记录超过 50 条的历史标的会被截断；
  - **`sort_columns="FREE_DATE"` / `sort_types="1"`**：按解禁日**升序**；
  - **`unlock_type` 截断 `[:40]`**：防超长文本，但**截断无告警**；
  - **`unlock_date` 取 `str(...)[:10]`**：东财返回带时间的 ISO 串，取前 10 位即 `YYYY-MM-DD`；
  - **`INSERT OR REPLACE`**：以 `(symbol, unlock_date)` 为键，**重跑覆盖**；
  - **批量阈值 `len(batch) >= 100`**：按行数切批，**非按股票切批**
    （某只解禁记录多时可能一只就触发一批）；
  - **进度打印双分支**：满批时打印、否则每 20 只打印（避免刷屏）。

【05 限制与已知缺陷】
  - **`log = Logger(LOG_FILE)` 在模块顶层构造**：**import 即打开日志文件**
    （导入期副作用）；`main()` 内**没有** `log.close()`，句柄泄漏到进程结束；
  - **`eastmoney_datacenter` 的 `except Exception as e: log.log(...)` 后返回 `[]`**：
    上层无法区分「该股确实无解禁」与「请求失败」（**静默丢数据**）；
  - **`page_size=50` 只取第一页**：解禁记录多的股票**系统性少数据**
    （与 `sync_all_eastmoney.py` 同一缺陷）；
  - **`sync_batch` 中 `except Exception as e: log.log(...)` 后不计数**：
    失败行**静默丢弃**，返回的 `len(df)` 只含成功行；
  - **`unlock_type` 截断 `[:40]` 无告警**：超长类型名被截断后
    下游匹配（如 `"首发原股东限售股份"`）可能失配；
  - **`source` 字段恒 `"eastmoney"`**：单源无冗余，接口失效即全表断供；
  - **`get_stock_codes` 依赖 `bars_1d`**：**无日线的标的永不进入解禁同步**
    （新上市未开盘、长期停牌的股票会被漏掉）；
  - **`EM_MIN_INTERVAL=1.0` 下全市场约 5000 只 ≈ 84 分钟**：无断点续跑，
    中断需从头再来（`INSERT OR REPLACE` 幂等，但**请求量翻倍**）；
  - **`log.close()` 从未调用**。

【06 维护指引】
  - **必修**：`Logger` 移到 `main()` 内构造，`finally` 中 `close()`。
  - **必修**：`eastmoney_datacenter` 加**分页翻页**（按 `result.pages` 递增），
    避免 `page_size=50` 只取一页。
  - **必修**：请求失败与数据缺失**分开计数**（当前都是「返回空」），
    并在结尾输出「失败清单」。
  - **建议**：标的池改用 `securities`（含无日线标的），或在文档中明确
    「本表只覆盖有日线的股票」这一口径限制。
  - **建议**：加断点续跑（记录已完成 `code`），避免中断后全量重拉。
  - **建议**：`unlock_type` 截断长度提为常量并记录截断次数。
"""
import requests
import sys
import os
import datetime
import time
import random

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

LOG_FILE = os.path.join(os.path.dirname(__file__), '..', 'data', '_sync_lockup_expiry.log')
LOG_FILE = os.path.abspath(LOG_FILE)
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# Anti-ban: same mechanism as TradingAgents-astock _em_get()
EM_SESSION = requests.Session()
EM_SESSION.headers.update({"User-Agent": UA})
EM_MIN_INTERVAL = float(os.environ.get("EM_MIN_INTERVAL", "1.0"))
_em_last_call = [0.0]


def em_get(url, params=None, headers=None, timeout=15, **kwargs):
    wait = EM_MIN_INTERVAL - (time.time() - _em_last_call[0])
    if wait > 0:
        time.sleep(wait + random.uniform(0.1, 0.5))
    try:
        return EM_SESSION.get(url, params=params, headers=headers, timeout=timeout, **kwargs)
    finally:
        _em_last_call[0] = time.time()


def eastmoney_datacenter(report_name, filter_str="", page_size=50, sort_columns="", sort_types="-1"):
    params = {
        "reportName": report_name,
        "columns": "ALL",
        "filter": filter_str,
        "pageNumber": "1",
        "pageSize": str(page_size),
        "sortColumns": sort_columns,
        "sortTypes": sort_types,
        "source": "WEB",
        "client": "WEB",
    }
    try:
        r = em_get(DATACENTER_URL, params=params, timeout=15)
        d = r.json()
        if d.get("result") and d["result"].get("data"):
            return d["result"]["data"]
    except Exception as e:
        log.log(f"Datacenter error: {e}")
    return []


class Logger:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8")
        self.f.write(f"\n=== Lockup Expiry Sync Start: {datetime.datetime.now()} ===\n")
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


def fetch_lockup(code):
    records = eastmoney_datacenter(
        "RPT_LIFT_STAGE",
        filter_str=f'(SECURITY_CODE="{code}")',
        page_size=50,
        sort_columns="FREE_DATE",
        sort_types="1",
    )
    results = []
    for row in records:
        unlock_date = str(row.get("FREE_DATE", ""))[:10]
        if not unlock_date:
            continue
        results.append({
            "code": code,
            "unlock_date": unlock_date,
            "unlock_type": str(row.get("LIMITED_STOCK_TYPE", ""))[:40],
            "unlock_ratio": row.get("FREE_RATIO"),
        })
    return results


def sync_batch(conn, batch):
    rows = []
    for rec in batch:
        try:
            rows.append((
                rec["code"], rec["unlock_date"], rec["unlock_type"],
                rec["unlock_ratio"], "eastmoney",
            ))
        except Exception as e:
            log.log(f"DB error {rec.get('code')}: {e}")

    if not rows:
        return 0

    import pandas as pd
    df = pd.DataFrame(rows, columns=[
        'symbol', 'unlock_date', 'unlock_type', 'unlock_ratio', 'source'])
    df['unlock_date'] = pd.to_datetime(df['unlock_date'], errors='coerce').dt.date
    df = df.dropna(subset=['unlock_date'])
    if df.empty:
        return 0
    conn.register('_lockup_batch', df)
    conn.execute(
        "INSERT OR REPLACE INTO lockup_expiry "
        "(symbol, unlock_date, unlock_type, unlock_ratio, source) "
        "SELECT symbol, CAST(unlock_date AS DATE), unlock_type, unlock_ratio, source "
        "FROM _lockup_batch"
    )
    conn.unregister('_lockup_batch')
    return len(df)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--codes", nargs="*")
    args = parser.parse_args()

    conn = get_connection()

    if args.codes:
        codes = args.codes
    else:
        codes = get_stock_codes(conn)
        if args.limit:
            codes = codes[:args.limit]

    total = len(codes)
    log.log(f"Target: {total} stocks (interval={EM_MIN_INTERVAL}s)")
    total_inserted = 0
    batch = []

    for i, code in enumerate(codes):
        records = fetch_lockup(code)
        if records:
            batch.extend(records)

        if len(batch) >= 100:
            total_inserted += sync_batch(conn, batch)
            batch = []
            log.log(f"Progress: {i+1}/{total} ({100*(i+1)/total:.1f}%) | inserted={total_inserted}")
        elif i % 20 == 0:
            log.log(f"Progress: {i+1}/{total} ({100*(i+1)/total:.1f}%) | inserted={total_inserted} batch={len(batch)}")

    if batch:
        total_inserted += sync_batch(conn, batch)

    conn.close()
    log.log(f"Done. Total: {total_inserted} rows.")


if __name__ == "__main__":
    main()