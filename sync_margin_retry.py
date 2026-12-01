"""sync_margin_retry.py — 深交所融资融券单日补数的「带超时 + 重试」一次性脚本

【01 模块定位】
  层归属：运维一次性脚本（**日期硬编码为 2026-10-28**，属历史排障留痕）。
  上游依赖：`akshare`、`stockx/db.py`（`get_connection`）、
           `stockx/sqlite_mirror.py`（`mirror_dataframe`）。
  下游引用：无（一次性使用，保留作「同类故障的标准处理范式」参考）。

【02 作用与目的】
  与 `sync_margin_szse.py` 同一件事（补深市某日融资融券），
  但额外做了**导入超时保护**：
    AKShare 的 `import` 会拉取大量依赖，偶发卡死数十秒；
    本脚本用 `signal.alarm(30)` 给 import 加 30 秒硬超时，超时即 `sys.exit(1)`。

  为什么用 signal 而不用线程：
    本脚本是**单线程一次性流程**，`SIGALRM` 最简单；
    但 `SIGALRM` **仅 Unix 可用**（Windows 上 `hasattr(signal,'SIGALRM')` 为假，
    超时保护整体失效，见 05 节）。

【03 输入 / 输出】
  输入：无（日期 `20261028` 与 `2026-10-28` 硬编码在脚本内）。
  输出：控制台进度；写 DuckDB `margin` + 镜像 SQLite。
  退出码：0 成功；1 导入超时 / 导入异常 / 抓取异常。

【04 关键口径】
  - **先删后插**：删 `date = DATE '2026-10-28'` 且深市代码段
    （`0%` / `15%` / `3%`）的旧行，再插入 —— 幂等；
  - **`clean_float` 内 `import pandas` 写在 try 里**：pandas 导入失败时
    退化为「只做字符串判断」，不因缺依赖整脚本崩（但也失去 NaN 判定）；
  - **`rzche` 不写入**：AKShare 深交所接口无此字段（同 sync_margin_szse）。

【05 限制与已知缺陷】
  - **Windows 上超时保护失效（严重）**：`signal.SIGALRM` 不存在，
    `hasattr` 判空后**整段超时逻辑跳过**，`akshare` 卡死时脚本同样卡死 ——
    该脚本的核心卖点在 Windows（本项目唯一运行环境）**不成立**。
  - **日期硬编码**：无法复用为日常工具，改日期需改代码。
  - **裸顶层代码**：无 `main()`，import 即执行（会真的写库）。
  - **`except:` 裸捕获**（`clean_float` 内）：会吞掉 `KeyboardInterrupt`。
  - **`deleted` 先 SELECT COUNT 再 DELETE**：两次查询间无事务，
    统计值与实际删除数可能不符（仅影响日志准确性）。
  - **删除前未校验 `len(df)`**：抓取到空表时会先删后插空，导致该日数据清空。
  - **`signal.alarm(0)` 在 import 成功后才取消**：import 抛异常时 alarm 仍挂着
    （进程即将 exit，实际无影响，但属逻辑瑕疵）。

【06 维护指引】
  - 该脚本**已被 `sync_margin_szse.py` 取代**（后者参数化日期）；
    新需求请改后者，本文件仅作历史留痕，**不建议**继续修改。
  - 若确需跨平台超时 → 改用 `concurrent.futures.ThreadPoolExecutor` +
    `future.result(timeout=30)`（线程超时在 Windows 可用）。
"""
import sys, time, signal

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe

class TimeoutError(Exception): pass

def handler(signum, frame):
    raise TimeoutError("Import timed out")

# 30s timeout for AKShare import
signal.signal(signal.SIGALRM, handler) if hasattr(signal, 'SIGALRM') else None
if hasattr(signal, 'SIGALRM'):
    signal.alarm(30)

try:
    print("Importing AKShare...", flush=True)
    import akshare as ak
    if hasattr(signal, 'SIGALRM'):
        signal.alarm(0)
    print("AKShare imported OK", flush=True)
except TimeoutError:
    print("AKShare import TIMEOUT after 30s", flush=True)
    sys.exit(1)
except Exception as e:
    print(f"AKShare import ERROR: {e}", flush=True)
    sys.exit(1)

def clean_float(val):
    try:
        import pandas as pd
        if pd.isna(val): return None
    except:
        pass
    s = str(val).strip()
    if s in ("", "-", "None", "nan"): return None
    try: return float(s)
    except: return None

print("Fetching SZSE margin 20261028...", flush=True)
try:
    df = ak.stock_margin_detail_szse(date="20261028")
except Exception as e:
    print(f"Fetch ERROR: {type(e).__name__}: {e}", flush=True)
    sys.exit(1)

print(f"Got {len(df)} rows", flush=True)

conn = get_connection()

# Delete existing SZSE entries for 2026-10-28
deleted = conn.execute(
    "SELECT COUNT(*) FROM margin WHERE date = DATE '2026-10-28' "
    "AND (symbol LIKE '0%' OR symbol LIKE '15%' OR symbol LIKE '3%')"
).fetchall()[0][0]
conn.execute(
    "DELETE FROM margin WHERE date = DATE '2026-10-28' "
    "AND (symbol LIKE '0%' OR symbol LIKE '15%' OR symbol LIKE '3%')"
)
print(f"  Deleted {deleted} old rows", flush=True)

rows = []
for _, row in df.iterrows():
    rows.append((
        str(row["证券代码"]).zfill(6),
        "2026-10-28",
        clean_float(row["融资余额"]),
        clean_float(row.get("融券余额")),
        clean_float(row["融资买入额"]),
    ))
inserted = len(rows)

if rows:
    import pandas as pd
    batch = pd.DataFrame(rows, columns=[
        'symbol', 'date', 'margin_balance', 'short_balance', 'rzmre'])
    conn.register('_margin_retry', batch)
    conn.execute(
        "INSERT OR REPLACE INTO margin "
        "(symbol, date, margin_balance, short_balance, rzmre) "
        "SELECT symbol, CAST(date AS DATE), margin_balance, short_balance, rzmre "
        "FROM _margin_retry"
    )
    conn.unregister('_margin_retry')
    mirror_dataframe('margin', batch)

conn.close()
print(f"Inserted {inserted} SZSE margin rows for 2026-10-28", flush=True)