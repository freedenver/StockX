"""_sync_hot_stocks.py — 涨停/热门股榜单同步（同花顺编辑接口，落 hot_stocks）

【01 模块定位】
  层归属：M1 数据层的**热门股同步脚本**（运维目录 `scripts/`，`_` 前缀为历史遗留命名，
  PRM 10-40 已登记，不新增同类命名）。
  上游依赖：`stockx.db.get_connection`、`stockx.sqlite_mirror.mirror_dataframe`、
  同花顺 `zx.10jqka.com.cn/event/api/getharden/`（**纯 HTTP JSON，零第三方依赖**）。
  落点：DuckDB `hot_stocks` 表 + SQLite 镜像。

【02 作用与目的】
  按日期拉取同花顺「涨停原因」榜单（`code / name / reason`），
  并把 `reason` 同时写入 `topic_tags` 字段（**一个字段两用**，见 04 节）。
  用途：为「热点题材」「涨停原因」类因子提供原始数据，
  也是 `scripts/_repair_aux_tables.py` 之外唯一的热门股数据来源。

  附带统计：把 `reason` 按 `+` 拆成题材标签，**输出 Top 15 题材频次**
  （仅日志用途，不落库）。

【03 输入 / 输出】
  CLI：
    `python scripts/_sync_hot_stocks.py`                       # 默认今天
    `--date YYYY-MM-DD`                                        # 指定单日
    `--days N`                                                 # 回看 N 天（默认 1）
    `--dry-run`                                                # 只拉不写
  输入：同花顺接口（GBK 字符集参数）。
  输出：日志 `data/_sync_hot_stocks.log`（**追加写**）+ `hot_stocks` 写入 + 镜像。
  退出码：恒 0（无数据时 `return`，**非交易日不报错**）。

【04 关键口径】
  - **`topic_tags` = `reason`**：schema 注释说 `topic_tags` 应为
    `"concept1+concept2"` 格式，但代码**直接把 `reason` 原样写入**
    （`sync_to_db` 构造元组的第 6 位），**字段语义与注释不符**；
  - **`rank` / `popularity` 恒写 `None`**：两列在本链路**不填**；
  - **`INSERT OR REPLACE`**：以 `(symbol, date)` 为键，**重跑覆盖**；
  - **`errocode != 0` 视为接口错误**：记录 `errormsg` 后返回 `[]`；
  - **`--days N` 用自然日倒推**（`today - timedelta(days=i)`），
    **不做交易日历过滤** —— 周末/节假日的请求必然返回空（属预期噪声）；
  - **`sys.stdout.reconfigure(errors='replace')`**：GBK 乱码不致命，用 `replace` 兜底；
  - **`Counter` 题材统计**：`reason` 以 `+` 分割后计数，取 `most_common(15)`。

【05 限制与已知缺陷】
  - **`log = Logger(LOG_FILE)` 在模块顶层构造**：**import 即打开日志文件**
    （导入期副作用；`main()` 中**没有** `log.close()`，句柄泄漏到进程结束）；
  - **`fetch_date` 的 `except Exception as e`**：异常**只记日志并返回 `[]`**，
    上层无法区分「非交易日无数据」与「接口故障」（最终都表现为「无数据」）；
  - **`sync_to_db` 的 `inserted` 计数错误**：`inserted += 1` 在
    `try` 块内**追加成功即 +1**，与实际入库行数（`len(df)`）**不一致**，
    且**未统计 `INSERT OR REPLACE` 覆盖的旧行**；
  - **`sync_to_db` 中 `except Exception` 的 `skipped += 1` 几乎不可能触发**
    （`rec` 是纯字典取键，键缺失才会抛 `KeyError`，但 `fetch_date` 已保证键存在）
    —— **死分支**；
  - **`topic_tags` 语义错位**：下游若按 `"a+b"` 格式解析，会得到 `reason` 原文；
  - **`rank` / `popularity` 恒 `None`**：表设计有列但**永不填充**；
  - **`--days` 不跳过非交易日**：浪费请求，且日志会被「空数据」刷屏；
  - **`log.close()` 从未被调用**：文件句柄在进程结束前一直打开；
  - **无 `--limit` 参数**：无法做小样本冒烟（只能靠 `--date` 限定单日）。

【06 维护指引】
  - **必修**：`Logger` 移到 `main()` 内构造，并在 `finally` 中 `close()`。
  - **必修**：`inserted` 改为统计**实际入库行数**（`sync_to_db` 返回 `len(df)`）。
  - **必修**：`topic_tags` 与 `reason` **解耦** —— 要么 `topic_tags` 拆成
    `"a+b"` 归一格式，要么 schema 注释改为「与 reason 同源」。
  - **建议**：`--days` 接入交易日历（`trade_calendar` 或 `bars_1d` 的 `DISTINCT date`），
    跳过非交易日。
  - **建议**：删除 `sync_to_db` 中的 `except Exception` 死分支。
"""
import requests
import sys
import os
import datetime
from collections import Counter

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe

LOG_FILE = os.path.join(os.path.dirname(__file__), '..', 'data', '_sync_hot_stocks.log')
LOG_FILE = os.path.abspath(LOG_FILE)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/117.0.0.0 Safari/537.36"


class Logger:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8")
        self.f.write(f"\n=== Hot Stocks Sync Start: {datetime.datetime.now()} ===\n")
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


def fetch_date(date_str):
    url = (
        f"http://zx.10jqka.com.cn/event/api/getharden/"
        f"date/{date_str}/orderby/date/orderway/desc/charset/GBK/"
    )
    headers = {"User-Agent": UA}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json()
        if data.get("errocode", 0) != 0:
            log.log(f"API error for {date_str}: {data.get('errormsg', 'unknown')}")
            return []

        rows = data.get("data") or []
        results = []
        for row in rows:
            code = row.get("code", "")
            name = row.get("name", "")
            reason = row.get("reason", "")
            results.append({
                "date": date_str,
                "code": code,
                "name": name,
                "reason": reason,
            })
        log.log(f"{date_str}: fetched {len(results)} hot stocks")
        return results
    except Exception as e:
        log.log(f"Error fetching {date_str}: {e}")
        return []


def sync_to_db(conn, records):
    inserted = 0
    skipped = 0
    # topic_tags stored as "concept1+concept2" format consistent with schema
    rows = []
    for rec in records:
        try:
            rows.append((
                rec["code"],
                rec["date"],
                rec["reason"],
                None,
                None,
                rec["reason"],
                "10jqka",
            ))
            inserted += 1
        except Exception as e:
            log.log(f"DB insert error {rec.get('code')}: {e}")
            skipped += 1

    if rows:
        import pandas as pd
        batch = pd.DataFrame(rows, columns=[
            'symbol', 'date', 'reason', 'rank', 'popularity', 'topic_tags', 'source'])
        batch['date'] = pd.to_datetime(batch['date'], errors='coerce').dt.date
        batch = batch.dropna(subset=['date'])
        conn.register('_hot_batch', batch)
        conn.execute(
            "INSERT OR REPLACE INTO hot_stocks "
            "(symbol, date, reason, rank, popularity, topic_tags, source) "
            "SELECT symbol, CAST(date AS DATE), reason, rank, popularity, topic_tags, source "
            "FROM _hot_batch"
        )
        conn.unregister('_hot_batch')
        mirror_dataframe('hot_stocks', batch)
    log.log(f"DB commit: {inserted} inserted, {skipped} skipped")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Sync hot stocks from 10jqka")
    parser.add_argument("--date", help="Specific date YYYY-MM-DD (default: today)")
    parser.add_argument("--days", type=int, default=1, help="Number of days back (default: 1)")
    parser.add_argument("--dry-run", action="store_true", help="Fetch only, no DB write")
    args = parser.parse_args()

    if args.date:
        dates = [args.date]
    else:
        today = datetime.date.today()
        dates = [(today - datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(args.days)]

    log.log(f"Target dates: {dates}")

    all_records = []
    for d in dates:
        records = fetch_date(d)
        all_records.extend(records)

    if not all_records:
        log.log("No hot stock data found (non-trading days or API empty).")
        return

    # Show topic summary
    all_tags = []
    for r in all_records:
        if r["reason"]:
            tags = [t.strip() for t in r["reason"].split("+") if t.strip()]
            all_tags.extend(tags)
    if all_tags:
        cnt = Counter(all_tags)
        log.log("=== Topic Frequency (Top 15) ===")
        for tag, n in cnt.most_common(15):
            log.log(f"  {tag}: {n} stocks")

    if args.dry_run:
        log.log(f"Dry-run: would insert {len(all_records)} records. Top 5:")
        for r in all_records[:5]:
            log.log(f"  {r['code']} {r['name']}: {r['reason']}")
        return

    conn = get_connection()
    sync_to_db(conn, all_records)
    conn.close()

    log.log(f"Done. Total: {len(all_records)} records synced to hot_stocks.")


if __name__ == "__main__":
    main()