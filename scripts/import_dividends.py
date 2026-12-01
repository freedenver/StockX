"""import_dividends.py — 单只标的（600595）分红历史一次性导入 adj_factors

【01 模块定位】
  层归属：M1 数据层的**一次性补数脚本**（运维目录 `scripts/`），
  **本质是「救火脚本」**：只服务一只标的（`600595`），用于在其分红数据
  缺失时手工补入 `adj_factors`，使复权与红利策略可正常计算。
  上游依赖：`stockx.db.get_connection`、本地 CSV
  `data/600595/4_4_dividend_history.csv`。
  落点：DuckDB `adj_factors` 表。

【02 作用与目的】
  读取单只股票的除权除息 CSV，把每行转换为 `adj_factors` 的一条记录：
    `symbol='600595'`（**硬编码**）/ `ex_date`（除权日）/
    `cash_div`（每股现金分红，来自 `bonus_rmb`）/
    `share_div_ratio`（送转比例，来自 `bonus_ratio`）/
    `sg_ratio=None`（**该字段恒写 `None`**）。
  写入后回读 `adj_factors` 总行数用于确认。

  注意：`sync_all_eastmoney.py` 的 `adj_factors` 任务走**东财接口**批量补全；
  本脚本是**手工兜底**，接口拿不到该股分红时的补救手段。

【03 输入 / 输出】
  CLI：`python scripts/import_dividends.py`（无参数、无参数化能力）。
  输入：`CSV_PATH = data/600595/4_4_dividend_history.csv`（UTF-8）。
  输出：控制台「Dividend rows imported: N, total adj_factors now: N」+
        `adj_factors` 写入。
  退出码：恒 0。

【04 关键口径】
  - **`INSERT OR REPLACE`（非 `INSERT OR IGNORE`）**：以 `(symbol, ex_date)`
    为键，**重跑会用 CSV 值覆盖库内旧值** —— 与本项目其它导入脚本的
    幂等策略**相反**（这里允许修正，但也意味着**CSV 数据旧于库内时会被覆盖成旧值**）；
  - **`symbol` 硬编码 `'600595'`**：**代码中三处出现该字符串**
    （模块文档、`rows.append`、`print`），改标的需同步改三处；
  - **`cash_div` 取 `bonus_rmb`**、**`share_div_ratio` 取 `bonus_ratio`**：
    字段名映射是**本项目私有约定**（`bonus_rmb` = 每股派息金额）；
  - **`sg_ratio` 恒 `None`**：送股/转增比例字段在本链路**不填**，
    若下游依赖该字段计算复权因子会得到缺失值（SSM 10-10 fail-closed 下判不通过）；
  - **`ex_date` 无效则 `dropna` 丢弃**（不计数、不告警）；
  - **`sf()` 数值清洗**：空串 / `'None'` → `None`，失败静默 `None`。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 即执行导入（导入期副作用）；
  - **`symbol` 与 `CSV_PATH` 双重硬编码**：**脚本无法复用**，
    每补一只股票都要改代码（应改为 CLI 参数 `--symbol --csv`）；
  - **`INSERT OR REPLACE`**：会**静默覆盖**库内已有记录，
    若库内数据更新（如东财接口已补齐）而 CSV 陈旧，**会被回退成旧值**；
  - **`sg_ratio` 恒 `None`**：`adj_factors` 三要素缺一，**复权因子不完整**；
  - **`count` 统计的是 CSV 行数，不是入库行数**：
    `dropna` 丢弃的行仍计入 `count`（**统计口径误导**）；
  - **无文件存在性检查**：`open()` 抛 `FileNotFoundError` 直接崩溃（无友好提示）；
  - **无日志落盘**：仅终端回显（PRM 30-20）；
  - **`CSV_PATH` 硬编码 `d:/Python/StockX/data/600595/...`**（PRM 20-10）。

【06 维护指引】
  - **必修**：改为 CLI 参数化（`--symbol` / `--csv` / `--dry-run`），
    使其成为**可复用的通用分红导入工具**，而非单标的救火脚本。
  - **必修**：包进 `main()` + `if __name__ == '__main__':`。
  - **必修**：`INSERT OR REPLACE` 改为「同键值不同才更新」，避免旧 CSV 覆盖新数据。
  - **必修**：`count` 改为统计**实际入库行数**（`dropna` 之后）。
  - **建议**：补 `sg_ratio` 数据源（送转比例），使 `adj_factors` 完整。
  - **建议**：`CSV_PATH` 改取 `m1_data.config` 常量；加文件存在性检查与友好报错。
"""
import csv, sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stockx.db import get_connection

CSV_PATH = r'd:\Python\StockX\data\600595\4_4_dividend_history.csv'


def sf(v):
    if v is None or v == '' or v == 'None': return None
    try: return float(v)
    except: return None


conn = get_connection()

print("Importing adj_factors for 600595...")
count = 0
rows = []
with open(CSV_PATH, 'r', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    for row in reader:
        ex_date = row.get('date', '')
        if not ex_date:
            continue
        rows.append((
            '600595',
            ex_date,
            sf(row.get('bonus_rmb')),
            sf(row.get('bonus_ratio')),
            None,
        ))
        count += 1

if rows:
    import pandas as pd
    batch = pd.DataFrame(rows, columns=[
        'symbol', 'ex_date', 'cash_div', 'share_div_ratio', 'sg_ratio'])
    batch['ex_date'] = pd.to_datetime(batch['ex_date'], errors='coerce').dt.date
    batch = batch.dropna(subset=['ex_date'])
    conn.register('_div_batch', batch)
    conn.execute(
        "INSERT OR REPLACE INTO adj_factors "
        "(symbol, ex_date, cash_div, share_div_ratio, sg_ratio) "
        "SELECT symbol, CAST(ex_date AS DATE), cash_div, share_div_ratio, sg_ratio "
        "FROM _div_batch"
    )
    conn.unregister('_div_batch')

n = conn.execute("SELECT COUNT(*) FROM adj_factors").fetchall()[0][0]
conn.close()
print(f"Dividend rows imported: {count}, total adj_factors now: {n}")