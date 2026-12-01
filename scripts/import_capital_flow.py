"""import_capital_flow.py — 历史资金流 CSV 批量导入 capital_flow 表

【01 模块定位】
  层归属：M1 数据层的**离线 CSV 导入脚本**（运维目录 `scripts/`），
  用于把历史遗留的 CSV 目录（`data/csv/a_capital_flow/*.csv`）
  一次性灌入 DuckDB `capital_flow` 表，属于**历史数据迁移/回填工具**。
  上游依赖：`stockx.db.get_connection`、本地 CSV 文件。
  落点：DuckDB `capital_flow` 表。

【02 作用与目的】
  历史 CSV 是按**个股一文件**组织的（`<代码>.csv`，`fp.stem` 即 `symbol`），
  每行含日期与四类资金流（主力/小/中/大/超大单）的净流入与流入/流出。
  本脚本遍历目录、逐文件解析、**每 10000 行批量 flush** 落库。

  与实时接口的差别：`sync_all_eastmoney.py` 的 `fund_flow_daily` 是**在线增量**，
  本脚本是**离线一次性回填**；两者落点是不同表（`capital_flow` vs
  `fund_flow_daily`），**字段口径也不完全相同**（本表无占比字段）。

【03 输入 / 输出】
  CLI：`python scripts/import_capital_flow.py`（无参数）。
  输入：`CSV_DIR = data/csv/a_capital_flow` 下全部 `*.csv`。
  输出：控制台「Found N files / Imported N rows / Total now N」+ `capital_flow` 写入。
  退出码：恒 0（**即使全部文件失败也返回 0**）。

【04 关键口径】
  - **`COLS` 九列**：`symbol / date / main_net_inflow / main_inflow /
    main_outflow / small_net_inflow / mid_net_inflow / large_net_inflow /
    super_large_net_inflow`；
  - **`symbol` 取自文件名 `fp.stem`**（**不校验是否为合法 A 股代码**）；
  - **`sf()` 数值清洗**：空串 / `'None'` / `None` → `None`，其余 `float()`，
    **转换失败静默返回 `None`**（不告警）；
  - **`date` 强制转换**：`pd.to_datetime(..., errors='coerce').dt.date` +
    `dropna` —— **无效日期行被静默丢弃**；
  - **批量阈值 `len(batch) >= 10000`**：按**行数**而非文件切批
    （大文件可能跨批，小文件会攒批）；
  - **`INSERT OR IGNORE`**：`(symbol, date)` 为键，**重跑幂等**，
    已存在日期不覆盖（**历史 CSV 修正后重跑不生效**）；
  - **CSV 编码固定 `utf-8`**：GBK 编码的旧文件会整体解析失败（见 05 节）。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 即扫描并导入（导入期副作用）；
  - **`except Exception: pass  # skip problematic files`**：单文件解析失败
    **完全静默跳过**，最终只打印「Imported N rows」，**无法知道哪些文件没导进去**
    （这是本脚本最大的排障风险）；
  - **`INSERT OR IGNORE`**：CSV 数据被修正后重跑**不会更新**，
    必须手工 `DELETE` 后重导；
  - **`CSV_DIR` 路径硬编码 `d:/Python/StockX/data/csv/a_capital_flow`**（PRM 20-10）；
  - **`sf()` 与 `flush()` 与其它导入脚本重复**（`sf` 在 `scripts/` 下已有
    至少四份同名实现）；
  - **不校验 `symbol` 合法性**：文件名若含非股票代码（如 `readme`）会**污染主表**；
  - **`conn.close()` 后仍读 `new_count`**（先查后关，顺序正确，但
    `print` 在关闭后执行 —— 无隐患，仅记录）；
  - **无日志文件落盘**：进度只在终端回显（PRM 30-20 要求自检结论落正式文件）；
  - **`csv.DictReader` 不校验表头**：列名变更会**静默得到大量 `None`**。

【06 维护指引】
  - **必修**：包进 `main()` + `if __name__ == '__main__':`。
  - **必修**：`except Exception: pass` 改为**记录失败文件名与异常到清单**，
    结尾汇总输出（当前静默吞掉是最高优先修复项）。
  - **必修**：`CSV_DIR` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **必修**：导入前校验 `fp.stem` 是否为 `securities` 表中的合法 `symbol`。
  - **建议**：表头校验（缺列直接报错退出，避免静默写 `None`）。
  - **建议**：`sf()` / `flush()` 抽到 `stockx` 共享工具模块。
"""
import csv, sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stockx.db import get_connection

CSV_DIR = Path(r'd:\Python\StockX\data\csv\a_capital_flow')

COLS = ['symbol', 'date', 'main_net_inflow', 'main_inflow', 'main_outflow',
        'small_net_inflow', 'mid_net_inflow', 'large_net_inflow', 'super_large_net_inflow']


def sf(v):
    if v is None or v == '' or v == 'None': return None
    try: return float(v)
    except: return None


def flush(conn, batch):
    import pandas as pd
    df = pd.DataFrame(batch, columns=COLS)
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.date
    df = df.dropna(subset=['date'])
    if df.empty:
        return 0
    conn.register('_cf_batch', df)
    conn.execute(
        "INSERT OR IGNORE INTO capital_flow "
        "(symbol, date, main_net_inflow, main_inflow, main_outflow, "
        "small_net_inflow, mid_net_inflow, large_net_inflow, super_large_net_inflow) "
        "SELECT symbol, CAST(date AS DATE), main_net_inflow, main_inflow, main_outflow, "
        "small_net_inflow, mid_net_inflow, large_net_inflow, super_large_net_inflow "
        "FROM _cf_batch"
    )
    conn.unregister('_cf_batch')
    return len(df)


conn = get_connection()

files = list(CSV_DIR.glob('*.csv'))
print(f"Found {len(files)} capital_flow CSV files")
print(f"Current capital_flow rows: {conn.execute('SELECT COUNT(*) FROM capital_flow').fetchall()[0][0]}")

total = 0
batch = []
for fp in files:
    code = fp.stem
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                batch.append((
                    code,
                    row.get('date', ''),
                    sf(row.get('main_net_inflow')),
                    sf(row.get('main_inflow')),
                    sf(row.get('main_outflow')),
                    sf(row.get('small_net_inflow')),
                    sf(row.get('mid_net_inflow')),
                    sf(row.get('large_net_inflow')),
                    sf(row.get('super_large_net_inflow'))
                ))
                if len(batch) >= 10000:
                    total += flush(conn, batch)
                    batch = []
    except Exception:
        pass  # skip problematic files

if batch:
    total += flush(conn, batch)

new_count = conn.execute('SELECT COUNT(*) FROM capital_flow').fetchall()[0][0]
conn.close()

print(f"Imported: {total} rows processed")
print(f"Total capital_flow now: {new_count}")