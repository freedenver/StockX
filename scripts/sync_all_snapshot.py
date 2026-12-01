"""sync_all_snapshot.py — 全市场行情快照同步（腾讯批量报价接口，无限流）

【01 模块定位】
  层归属：M1 数据层的**快照同步脚本**（运维目录 `scripts/`）。
  上游依赖：`stockx.db.get_connection`、腾讯 `qt.gtimg.cn`（批量报价接口）。
  落点：DuckDB `stock_snapshot` 表（`symbol / name / close / change / change_pct /
  volume / amount / turnover / pe_ttm / pb / total_mv / circ_mv`）。

【02 作用与目的】
  一次性补齐全市场**当前时点**的行情快照（收盘价、涨跌、成交量额、换手、
  PE/PB、总市值/流通市值）。**腾讯接口无频控，可按 50 只/批高速批拉**
  （对比 `sync_all_boards.py` 的东财 1.5 秒限流，本脚本快 100 倍以上）。

  增量策略：查 `stock_snapshot` 已有 `symbol`，**只补缺失的股票**。

【03 输入 / 输出】
  CLI：`python scripts/sync_all_snapshot.py`（无参数）。
  输入：`securities` 表全部 `symbol`。
  输出：控制台进度 + `stock_snapshot` 表写入。
  退出码：恒 0。

【04 关键口径】
  - **`BATCH_SIZE = 50`**：腾讯单次 URL 承载 50 个 `sh600000` 形式的代码；
  - **腾讯字段位（`vals` 数组下标，`~` 分隔）**：
    `[1]` 名称 / `[3]` 现价 / `[4]` 昨收 / `[6]` 成交量(手) / `[37]` 成交额(元) /
    `[38]` 换手率% / `[39]` PE(TTM) / `[44]` 流通市值(亿) / `[45]` 总市值(亿) /
    `[46]` PB —— **字段位是腾讯私有协议，接口改版即全错位**；
  - **`change` / `change_pct` 本地自算**：`price - last_close` 与
    `(price - last_close)/last_close*100`，**分母为 0 时返回 `None`**（不除零）；
  - **`len(vals) < 53` 直接跳过**：腾讯对无效代码返回短数组（防越界）；
  - **`get_prefix()` 市场判定**（与 `sync_all_boards.py` / `sync_all_financial.py`
    **三处重复实现**）：指数白名单 `SH_INDEX`、`92`→bj、`5/6/9`→sh、`4/8`→bj、余→sz；
  - **`decode("gbk")`**：腾讯返回 GBK 编码（非 UTF-8）；
  - **`INSERT OR REPLACE` 语义**：重跑会用**新快照覆盖旧快照**（表只保留最新一份）。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 即发起全市场请求（导入期副作用）；
  - **`except Exception as e` 只打印 `[ERR]` 并返回 `{}`**：整批 50 只一起失败，
    **无单只重试**（一批失败即该批 50 只全丢，且不记入失败清单）；
  - **`stock_snapshot` 只有「最新一份」**：无 `trade_date` 维度，
    **历史快照被覆盖**（无法回溯某日快照，与 point-in-time 原则冲突）；
  - **`get_prefix()` 三处复制**（本脚本 / `sync_all_boards.py` /
    `sync_all_financial.py`）：任一处市场判定变更需三处同步修改；
  - **腾讯字段位硬编码**（`vals[37]` / `vals[44]` …）：**无命名常量**（PRM 20-40），
    且注释未记录每个下标的业务含义；
  - **`errors` 变量累加但未在结尾汇总打印**（统计了却没输出）；
  - **`sys.stdout.reconfigure` 在导入期执行**：作为模块 import 会改宿主编码；
  - **`sys.path.insert` 依赖脚本位置**：路径非集中管理（PRM 20-10 精神）。

【06 维护指引】
  - **必修**：全流程包进 `main()` + `if __name__ == '__main__':`。
  - **必修**：腾讯字段位提为顶部命名常量（`TX_IDX_CLOSE = 3` 等，PRM 20-40），
    并标注每个字段的业务含义。
  - **必修**：`stock_snapshot` 增加 `trade_date` 维度或改为按日分区，
    避免历史快照被覆盖。
  - **必修**：`get_prefix()` 抽到共享工具模块，三处复用。
  - **建议**：批次失败改**单只重试**（50 只拆成 50 次单请求），
    并记录失败清单便于续跑。
  - **建议**：结尾打印 `errors` 汇总（当前变量算了不用）。
"""
import urllib.request, time, os, sys, json
from datetime import datetime
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

def get_prefix(code):
    c = str(code).strip().upper()
    if '.' in c:
        c, sfx = c.split('.')
        if sfx in ('SH', 'XSHG'): return 'sh'
        if sfx in ('SZ', 'XSHE'): return 'sz'
        if sfx in ('BJ'): return 'bj'
    lo = c.lower()
    if lo.startswith('sh'): return 'sh'
    if lo.startswith('sz'): return 'sz'
    if lo.startswith('bj'): return 'bj'
    if c.startswith('92'): return 'bj'
    if c in ('000300','000905','000016','000688','000852','000010'): return 'sh'
    if c.startswith(('5','6','9')): return 'sh'
    if c.startswith(('4','8')): return 'bj'
    return 'sz'

SH_INDEX = {"000300","000905","000016","000688","000852","000010"}

def tencent_quote(codes):
    prefixed = []
    key_of = {}
    for c in codes:
        c = str(c).strip()
        low = c.lower()
        if low.startswith(("sh", "sz", "bj")):
            p = low
        elif c.startswith("92"):
            p = f"bj{c}"
        elif c in SH_INDEX or c.startswith(("5", "6", "9")):
            p = f"sh{c}"
        elif c.startswith(("4", "8")):
            p = f"bj{c}"
        else:
            p = f"sz{c}"
        prefixed.append(p)
        key_of[p] = c

    url = "https://qt.gtimg.cn/q=" + ",".join(prefixed)
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "Mozilla/5.0")
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        data = resp.read().decode("gbk")
    except Exception as e:
        print(f"  [ERR] tencent_quote request failed: {e}")
        return {}

    result = {}
    for line in data.strip().split(";"):
        if not line.strip() or "=" not in line or '"' not in line:
            continue
        key = line.split("=")[0].split("_")[-1]
        vals = line.split('"')[1].split("~")
        if len(vals) < 53:
            continue
        code = key_of.get(key, key[2:])
        price = float(vals[3]) if vals[3] else None
        last_close = float(vals[4]) if vals[4] else None
        change_val = round(price - last_close, 2) if (price is not None and last_close is not None) else None
        change_pct_val = round((price - last_close) / last_close * 100, 2) if (price is not None and last_close is not None and last_close != 0) else None
        result[code] = {
            "name": vals[1],
            "close": price,
            "change": change_val,
            "change_pct": change_pct_val,
            "volume": float(vals[6]) if vals[6] else None,
            "amount": float(vals[37]) if vals[37] else None,
            "turnover": float(vals[38]) if vals[38] else None,
            "pe_ttm": float(vals[39]) if vals[39] else None,
            "pb": float(vals[46]) if vals[46] else None,
            "total_mv": float(vals[45]) if vals[45] else None,
            "circ_mv": float(vals[44]) if vals[44] else None,
        }
    return result

conn = get_connection()

# Get all stock codes
codes = [r[0] for r in conn.execute(
    "SELECT symbol FROM securities ORDER BY symbol").fetchall()]
print(f"Total stocks to sync: {len(codes)}")

# Check existing snapshots
existing = set(r[0] for r in conn.execute("SELECT symbol FROM stock_snapshot").fetchall())
missing = [c for c in codes if c not in existing]
print(f"Already have snapshots: {len(existing)}")
print(f"Need to fetch: {len(missing)}")

BATCH_SIZE = 50
total_inserted = 0
errors = 0

for i in range(0, len(missing), BATCH_SIZE):
    batch = missing[i:i+BATCH_SIZE]
    print(f"  [{i+1}-{min(i+BATCH_SIZE, len(missing))}/{len(missing)}] Fetching {len(batch)} stocks...", end=" ")

    quotes = tencent_quote(batch)
    rows = []
    for code in batch:
        q = quotes.get(code)
        if not q:
            continue
        rows.append((
            code, q.get('name'), q.get('close'), q.get('change'), q.get('change_pct'),
            q.get('volume'), q.get('amount'), q.get('turnover'),
            q.get('pe_ttm'), q.get('pb'), q.get('total_mv'), q.get('circ_mv')))

    inserted = len(rows)
    if rows:
        import pandas as pd
        df = pd.DataFrame(rows, columns=[
            'symbol', 'name', 'close', 'change', 'change_pct', 'volume',
            'amount', 'turnover', 'pe_ttm', 'pb', 'total_mv', 'circ_mv'])
        conn.register('_snap_batch', df)
        conn.execute(
            "INSERT OR REPLACE INTO stock_snapshot "
            "(symbol, name, close, change, change_pct, volume, amount, "
            "turnover, pe_ttm, pb, total_mv, circ_mv) "
            "SELECT symbol, name, close, change, change_pct, volume, amount, "
            "turnover, pe_ttm, pb, total_mv, circ_mv FROM _snap_batch"
        )
        conn.unregister('_snap_batch')

    total_inserted += inserted
    print(f"OK ({inserted} inserted)")

    if i + BATCH_SIZE < len(missing):
        time.sleep(0.3)  # light delay between batches

conn.close()
print(f"\nDone! Inserted: {total_inserted}, Errors: {errors}")