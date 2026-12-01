"""sync_margin_szse.py — 用 AKShare 补齐深交所融资融券明细（按指定日期）

【01 模块定位】
  层归属：M1 数据层 · 运维补数脚本（单日、单市场、手工触发）。
  上游依赖：`akshare`（`stock_margin_detail_szse`）、
           `stockx/db.py`（`get_connection`）、`stockx/sqlite_mirror.py`（`mirror_dataframe`）。
  下游引用：人工排障 / `sync_margin_official.py` 的兜底补充。

【02 作用与目的】
  东财 / 官方接口在部分日期缺失深交所融资融券明细时，用 AKShare 补该日数据：
    1. 先删该日**深市代码段**（`0%` / `15%` / `3%`）的旧行（幂等重放）；
    2. 重新插入 `margin_balance` / `short_balance` / `rzmre` 三列；
    3. 同步镜像到 SQLite（`mirror_dataframe`）。

  已知数据缺口：**AKShare 的深交所接口不提供 `rzche`（融资偿还额）**，
  只有上交所接口有 —— 故本脚本写入的行 `rzche` 恒为空，属**已知且不可补**的字段缺失。

【03 输入 / 输出】
  `sync_szse(date_str)`：`date_str` 形如 `'20261028'`（无连字符），
  内部转 `'2026-10-28'` 写库。返回写入行数（int）。
  副作用：写 DuckDB `margin` 表 + 镜像 SQLite。

【04 关键口径】
  - **日期格式转换**：`date_str[:4]-[4:6]-[6:]`，输入必须 8 位纯数字；
  - **深市代码段过滤**：`symbol LIKE '0%' OR '15%' OR '3%'`
    （`15%` 是深市 ETF，`3%` 是创业板）——**沪市（6 开头）不受本脚本影响**；
  - **先删后插**：同日重复运行不会累积重复行（INSERT OR REPLACE + 预删双保险）；
  - **`clean_float` 缺失值语义**：`NaN` / `""` / `"-"` / `"None"` / `"nan"` → `None`，
    非数值也 → `None`（**不做零填充**，SSM 10-10 精神）；
  - **`row.get("融券余额")`**：该列可能整体缺失，缺失时取 `None` 而非抛异常。

【05 限制与已知缺陷】
  - **`rzche` 恒缺失**（见 02 节）：下游若对 `rzche` 做非空校验会整日判失败。
  - **顶层无 `main()` / 无 CLI**：函数需被其他脚本 import 调用，
    直接 `python sync_margin_szse.py` **什么也不做**（无入口）。
  - **`existing` 只用于打印，不参与决策**：删除动作无条件执行，
    实际是「先删后插」而非「有则更新」。
  - **无事务包裹**：DELETE 与 INSERT 之间崩溃会留下「该日深市全空」的中间态。
  - **`conn.close()` 无 try/finally**：插入抛异常时连接泄漏。
  - **`mirror_dataframe('margin', batch)` 在 DuckDB 写成功后立即调用**：
    若镜像失败，两库不一致且无告警。
  - **未校验 `len(df)`**：AKShare 返回空表时也会照常删除旧行（**数据减少**）。

【06 维护指引】
  - 若要 CLI 化 → 加 `if __name__ == "__main__":` + `argparse`（`--date`）。
  - 若官方接口恢复提供 `rzche` → 换用 `sync_margin_official.py`，本脚本退为兜底。
  - **必须**在删除前校验 `len(df) > 0`，避免空表把好数据删掉。
"""
import time
import pandas as pd
import akshare as ak

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe

def clean_float(val):
    """Convert a value to float, returning None for invalid/missing values."""
    if pd.isna(val):
        return None
    s = str(val).strip()
    if s in ("", "-", "None", "nan"):
        return None
    try:
        return float(s)
    except (ValueError, TypeError):
        return None

def sync_szse(date_str):
    """date_str like '20261028'. Converts to '2026-10-28' for DB."""
    date_fmt = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
    print(f"Fetching SZSE margin data for {date_fmt}...", flush=True)
    df = ak.stock_margin_detail_szse(date=date_str)
    print(f"  Got {len(df)} rows", flush=True)

    conn = get_connection()

    # Check existing SZSE codes for this date
    existing = conn.execute(
        "SELECT COUNT(*) FROM margin WHERE date = CAST(? AS DATE) "
        "AND (symbol LIKE '0%' OR symbol LIKE '15%' OR symbol LIKE '3%')",
        [date_fmt],
    ).fetchall()[0][0]
    if existing > 0:
        print(f"  Already has {existing} SZSE rows, deleting old ones...", flush=True)
        conn.execute(
            "DELETE FROM margin WHERE date = CAST(? AS DATE) "
            "AND (symbol LIKE '0%' OR symbol LIKE '15%' OR symbol LIKE '3%')",
            [date_fmt],
        )

    rows = []
    for _, row in df.iterrows():
        code = str(row["证券代码"]).zfill(6)
        rows.append((
            code,
            date_fmt,
            clean_float(row["融资余额"]),
            clean_float(row.get("融券余额")),
            clean_float(row["融资买入额"]),
        ))
    inserted = len(rows)

    if rows:
        batch = pd.DataFrame(rows, columns=[
            'symbol', 'date', 'margin_balance', 'short_balance', 'rzmre'])
        conn.register('_margin_batch', batch)
        conn.execute(
            "INSERT OR REPLACE INTO margin "
            "(symbol, date, margin_balance, short_balance, rzmre) "
            "SELECT symbol, CAST(date AS DATE), margin_balance, short_balance, rzmre "
            "FROM _margin_batch"
        )
        conn.unregister('_margin_batch')
        mirror_dataframe('margin', batch)

    conn.close()
    print(f"  Inserted {inserted} rows", flush=True)
    return inserted

if __name__ == "__main__":
    for dt in ["20261028"]:
        sync_szse(dt)
        time.sleep(1)
    print("Done!", flush=True)