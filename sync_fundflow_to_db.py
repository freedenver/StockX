"""sync_fundflow_to_db.py — 资金流 / ETF 份额 CSV 入库 DuckDB（窄范围同步，不走全量）

【01 模块定位】
  层归属：M1 数据层的**窄范围入库脚本**（只同步 `fund_flow_daily` + `etf_share_flow`）。
  上游依赖：`data/fund_flow_v3/*.csv`（由 `sync_fund_flow_v3.py` 或
           `sync_fund_flow_sina.py` 产出）、`data/csv/a_etf_share_flow/*.csv`
           （由 `sync_etf_flow.py` 产出）。
  下游引用：资金流因子、ETF 资金面指标。
  关键依赖：`stockx.db` 的 `DB_PATH` / `get_connection`、`stockx.sqlite_mirror.mirror_rows`。
  **与 `sync_to_v3.py` 的关系**：`sync_to_v3.py` 也覆盖这两张表，
  本脚本是**只跑这两张表的轻量替代**（不触发全量 9 表同步，节省时间）。

【02 作用与目的】
  只把两类资金面数据入库，**避免为了补两张表而跑全量 `sync_to_v3`**。

  流程：逐 CSV → 查库内 `MAX(date)` → 只追加 `date > db_max` 的行 →
  `INSERT OR REPLACE` 写 DuckDB → **同批镜像到 SQLite `stockx_v3.db`**（过渡期双写）。

  **DuckDB 是主力存储**，schema 定义见 `stockx/m1_data/schemas.py`。

【03 输入 / 输出】
  CLI：无参数（执行即同步两张表）。
  输出：DuckDB `fund_flow_daily` / `etf_share_flow` 增量行
       + SQLite `stockx_v3.db` 镜像 + stdout 日志。
  退出码：恒 0。

【04 关键口径】
  - **`BATCH = 50000`**：每 5 万行 flush（比 `sync_to_v3.py` 的 2 万更大，
    因为本脚本行宽窄、内存压力小）；
  - **`FUND_FLOW_COLS` 12 列**：`symbol` 来自**文件名**（`f.stem`），
    CSV 内**无 code 列**（与 `fund_flow_v3` 格式一致）；
  - **`ETF_COLS` 8 列**：`fund_code, date, share_total, share_change,
    est_net_flow, share_unit_verified, market, fund_name`
    —— `share_unit_verified` 是**数据质量标记列**（由 `sync_etf_flow.py` 置位）；
  - **`normalize_date`**：兼容 `YYYYMMDD` 与 `YYYY-MM-DD`（ETF 源是紧凑格式）；
  - **`safe_float`**：`''` / `'None'` / `'-'` → `None`（三态空值）；
  - **`db_max = str(row[0]) if row and row[0] else ''`**：DuckDB `DATE` 转 `str`
    后再与归一化字符串比较 —— **字符串比较**（`'2026-11-05' > '2026-11-04'` 成立，
    因 ISO 格式字典序与时间序一致）；
  - **`INSERT OR REPLACE`**：同 `(symbol, date)` 重跑覆盖（幂等）；
  - **`mirror_rows` 与 DuckDB 写同批**：非原子（镜像失败不回滚 DuckDB）。

【05 限制与已知缺陷】
  - **`BASE = Path(r'd:/Python/StockX')` 硬编码**（违反 PRM 20-10）；
  - **`import duckdb` 直接裸导入**：**违反 PRM 20-10**（业务模块禁止直连驱动，
    应只经 `stockx.db.get_connection`；此处仅为类型注解 `duckdb.DuckDBPyConnection`
    而引入，属不必要的强依赖）；
  - **`sys.path.insert` 在模块内改写**：隐式副作用（PRM 20-10 精神冲突）；
  - **逐 symbol 查 `MAX(date)`（`WHERE symbol=?`）**：DuckDB 无二级索引 →
    **每只一次全表扫描**，5700 只即 5700 次扫描（比 `sync_to_v3.py` 的
    一次性 `GROUP BY` 预加载**慢一个数量级**）；
  - **`except: row = None`**：查询失败被当成「库内无该 symbol」→
    `db_max=''` → **重灌全历史**（静默放大写入量）；
  - **`safe_float` 的裸 `except:`**：连 `KeyboardInterrupt` 都会被捕（应限定
    `(TypeError, ValueError)`）；
  - **`mirror_rows` 无异常隔离**：镜像失败会让整批抛异常，DuckDB 已写行不回滚；
  - **表不存在时无显式报错**：依赖 DuckDB 的 `INSERT` 自然抛错；
  - **只追加不校验历史修正**：上游改值不会同步（同 `sync_to_v3.py`）。

【06 维护指引】
  - **必修**：去掉 `import duckdb`，类型注解改 `from typing import Any` 或
    `TYPE_CHECKING` 条件导入（PRM 20-10）。
  - **必修**：`BASE` 改取 `m1_data.config` 常量。
  - **必修**：`MAX(date)` 改为一次性 `GROUP BY` 预加载（对齐 `sync_to_v3.py`
    的 `_load_max_dates` 模式，性能提升一个数量级）。
  - **必修**：`except: row = None` 改为**区分「表缺失」与「无数据」**，
    前者应 raise（否则静默重灌全历史）。
  - **建议**：`mirror_rows` 包 try/except 并记录失败行数。
  - 本脚本与 `sync_to_v3.py` 覆盖**相同两张表**，两者混跑会重复写入
    （`INSERT OR REPLACE` 保证结果正确，但浪费 I/O）。
"""
import csv, os, time, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import duckdb

from stockx.db import DB_PATH, get_connection
from stockx.sqlite_mirror import mirror_rows

BASE = Path(r'd:\Python\StockX')
BATCH = 50000

FUND_FLOW_COLS = [
    'symbol', 'date', 'main_amount', 'main_pct', 'super_amount', 'super_pct',
    'big_amount', 'big_pct', 'mid_amount', 'mid_pct', 'sml_amount', 'sml_pct',
]
ETF_COLS = [
    'fund_code', 'date', 'share_total', 'share_change', 'est_net_flow',
    'share_unit_verified', 'market', 'fund_name',
]


def safe_float(x):
    if x is None or x == '' or x == 'None' or x == '-':
        return None
    try:
        return float(x)
    except:
        return None


def normalize_date(d: str) -> str:
    """归一化日期为 YYYY-MM-DD 格式。兼容 YYYYMMDD 和 YYYY-MM-DD 输入。"""
    d = str(d).strip()
    if not d:
        return ''
    d = d.replace('-', '')
    if len(d) == 8:
        return f'{d[:4]}-{d[4:6]}-{d[6:8]}'
    return d


def log(msg, *args):
    ts = time.strftime("%H:%M:%S")
    line = f"{ts} | {msg % args if args else msg}"
    print(line, flush=True)


def sync_fund_flow_v3(conn: duckdb.DuckDBPyConnection):
    """将 fund_flow_v3/ CSV 增量同步到 DuckDB fund_flow_daily 表"""
    src = BASE / 'data' / 'fund_flow_v3'
    if not src.exists():
        log("fund_flow_v3 dir not found, skip")
        return

    files = sorted([f for f in src.iterdir() if f.suffix == '.csv'])
    log("fund_flow_v3: %d CSV files", len(files))

    new_count = 0
    skip_count = 0
    empty_count = 0

    for i, f in enumerate(files):
        symbol = f.stem
        if not symbol.isdigit() or len(symbol) != 6:
            continue

        # 查已有最大日期（增量）
        try:
            row = conn.execute(
                "SELECT MAX(date) FROM fund_flow_daily WHERE symbol=?", (symbol,)
            ).fetchone()
        except Exception:
            row = None
        db_max = str(row[0]) if row and row[0] else ''  # DuckDB DATE → str 比较

        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for r in csv.DictReader(fh):
                    d = normalize_date(r.get('date', ''))
                    if not d or d <= db_max:
                        continue
                    vals = (
                        symbol, d,
                        safe_float(r.get('main_amount')),
                        safe_float(r.get('main_pct')),
                        safe_float(r.get('super_amount')),
                        safe_float(r.get('super_pct')),
                        safe_float(r.get('big_amount')),
                        safe_float(r.get('big_pct')),
                        safe_float(r.get('mid_amount')),
                        safe_float(r.get('mid_pct')),
                        safe_float(r.get('sml_amount')),
                        safe_float(r.get('sml_pct')),
                    )
                    # 跳过全空行（停牌/无数据）
                    if all(v is None for v in vals[2:]):
                        empty_count += 1
                        continue
                    batch.append(vals)
                    if len(batch) >= BATCH:
                        try:
                            conn.executemany(
                                'INSERT OR REPLACE INTO fund_flow_daily '
                                '(symbol,date,main_amount,main_pct,super_amount,super_pct,'
                                'big_amount,big_pct,mid_amount,mid_pct,sml_amount,sml_pct) '
                                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                batch,
                            )
                            new_count += len(batch)
                            mirror_rows('fund_flow_daily', FUND_FLOW_COLS, batch)
                        except Exception as e:
                            log("fund_flow_v3 batch ERR %s: %s", symbol, e)
                        batch.clear()
                if batch:
                    try:
                        conn.executemany(
                            'INSERT OR REPLACE INTO fund_flow_daily '
                            '(symbol,date,main_amount,main_pct,super_amount,super_pct,'
                            'big_amount,big_pct,mid_amount,mid_pct,sml_amount,sml_pct) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                            batch,
                        )
                        new_count += len(batch)
                        mirror_rows('fund_flow_daily', FUND_FLOW_COLS, batch)
                    except Exception as e:
                        log("fund_flow_v3 final batch ERR %s: %s", symbol, e)
                if not batch and db_max:
                    skip_count += 1
        except Exception as e:
            log("fund_flow_v3 ERR %s: %s", symbol, e)

        if (i + 1) % 500 == 0:
            log("fund_flow_v3: %d/%d, +%d new, %d skip, %d empty",
                i + 1, len(files), new_count, skip_count, empty_count)

    conn.commit()
    log("fund_flow_v3 DONE: +%d rows | %d skip | %d empty (no data)",
        new_count, skip_count, empty_count)


def sync_etf_share_flow(conn: duckdb.DuckDBPyConnection):
    """将 a_etf_share_flow/ CSV 同步到 DuckDB etf_share_flow 表"""
    src = BASE / 'data' / 'csv' / 'a_etf_share_flow'
    if not src.exists():
        log("a_etf_share_flow dir not found, skip")
        return

    files = sorted(src.glob('*.csv'))
    log("etf_share_flow: %d CSV files", len(files))

    new_count = 0
    for f in files:
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    fund_code = str(row.get('fund_code', '')).strip()
                    d = normalize_date(row.get('date', ''))
                    if not fund_code or not d:
                        continue
                    # 增量: 跳过已存在的
                    existing = conn.execute(
                        "SELECT 1 FROM etf_share_flow WHERE fund_code=? AND date=?",
                        (fund_code, d)
                    ).fetchone()
                    if existing:
                        continue
                    batch.append((
                        fund_code, d,
                        safe_float(row.get('share_total')),
                        safe_float(row.get('share_change')),
                        safe_float(row.get('est_net_flow')),
                        int(row.get('share_unit_verified', '0') in ('True', 'true', '1', True)),
                        str(row.get('market', '')),
                        str(row.get('fund_name', '')),
                    ))
                    if len(batch) >= BATCH:
                        conn.executemany(
                            'INSERT OR REPLACE INTO etf_share_flow '
                            '(fund_code,date,share_total,share_change,est_net_flow,'
                            'share_unit_verified,market,fund_name) '
                            'VALUES(?,?,?,?,?,?,?,?)',
                            batch,
                        )
                        new_count += len(batch)
                        mirror_rows('etf_share_flow', ETF_COLS, batch)
                        batch.clear()
                if batch:
                    conn.executemany(
                        'INSERT OR REPLACE INTO etf_share_flow '
                        '(fund_code,date,share_total,share_change,est_net_flow,'
                        'share_unit_verified,market,fund_name) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        batch,
                    )
                    new_count += len(batch)
                    mirror_rows('etf_share_flow', ETF_COLS, batch)
        except Exception as e:
            log("etf_share_flow ERR %s: %s", f.name, e)

    conn.commit()
    log("etf_share_flow DONE: +%d rows", new_count)


def main():
    t0 = time.time()
    log("=== sync_fundflow_to_db  %s ===", time.strftime("%Y-%m-%d %H:%M:%S"))

    conn = get_connection()

    # 确保表存在（schema 对齐 stockx/m1_data/schemas.py）
    conn.execute("""CREATE TABLE IF NOT EXISTS fund_flow_daily (
        symbol VARCHAR NOT NULL, date DATE NOT NULL,
        main_amount DOUBLE, main_pct DOUBLE,
        super_amount DOUBLE, super_pct DOUBLE,
        big_amount DOUBLE, big_pct DOUBLE,
        mid_amount DOUBLE, mid_pct DOUBLE,
        sml_amount DOUBLE, sml_pct DOUBLE,
        PRIMARY KEY (symbol, date)
    )""")

    conn.execute("""CREATE TABLE IF NOT EXISTS etf_share_flow (
        fund_code VARCHAR NOT NULL, date DATE NOT NULL,
        share_total DOUBLE, share_change DOUBLE, est_net_flow DOUBLE,
        share_unit_verified INTEGER, market VARCHAR, fund_name VARCHAR,
        PRIMARY KEY (fund_code, date)
    )""")

    log("Syncing fund_flow_daily (V3 clist)...")
    sync_fund_flow_v3(conn)

    log("Syncing etf_share_flow...")
    sync_etf_share_flow(conn)

    # 验证
    ff_cnt = conn.execute("SELECT COUNT(*) FROM fund_flow_daily").fetchone()[0]
    ff_date = conn.execute("SELECT MAX(date) FROM fund_flow_daily").fetchone()[0]
    etf_cnt = conn.execute("SELECT COUNT(*) FROM etf_share_flow").fetchone()[0]

    conn.close()
    log("Verification:")
    log("  fund_flow_daily: %d rows, max_date=%s", ff_cnt, ff_date)
    log("  etf_share_flow: %d rows", etf_cnt)
    log("DONE in %.1fs", time.time() - t0)


if __name__ == '__main__':
    main()