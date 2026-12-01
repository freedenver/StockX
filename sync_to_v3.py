"""sync_to_v3.py — CSV 层 → DuckDB 主库的增量同步（含 SQLite 过渡期双写）

【01 模块定位】
  层归属：M1 数据层的**入库总闸**（CSV 落盘后的统一转换层）。
  上游依赖：`data/csv/*` 全部 CSV 目录（`a_daily_kline` / `a_valuation` /
           `a_capital_flow` / `fund_flow_v3` / `a_etf_share_flow` /
           `a_weekly_kline` / `a_peg` / 推荐表）。
  下游引用：因子层、筛选器、报告层——**所有下游都只读 DuckDB，不读 CSV**。
  关键依赖：`stockx.db.get_connection`（唯一连接入口）、
           `stockx.sqlite_mirror.mirror_rows`（过渡期 SQLite 双写）。

【02 作用与目的】
  把「API 源 → CSV 层」落下的数据增量同步到 `stockx.duckdb`。
  数据流：
    `API 源 → full_sync/incremental_sync → CSV 层 → sync_to_v3.py → stockx.duckdb`

  **CSV 是主存储，DuckDB 是查询层** —— 这一设计保证 CSV 可人工核对/可回溯，
  而 DuckDB 提供分析性能。

  v4 表名映射（旧名 → 新实表）：
    `daily_kline → bars_1d`、`weekly_kline → bars_1w`、`daily_valuation → valuation`
  主键列由 `code` 统一改为 `symbol`。

  同步的 9 类数据（`run_sync` 的调用顺序）：
    `bars_1d` → `valuation` → `capital_flow` → `fund_flow_daily`
    → ETF 份额 → `bars_1w` → PEG → 推荐表。

  **增量机制**：每个表先 `_load_max_dates()` 一次性取 `{symbol: MAX(date)}`，
  再逐 CSV 只追加 `date > db_max` 的行 —— 不做全量比对，也不删除库内行。

【03 输入 / 输出】
  CLI：`python sync_to_v3.py`（无参数）。
  输出：DuckDB 各表增量行 + SQLite `stockx_v3.db` 镜像 + 控制台日志。
  退出码：`0` 全部成功 / 非零表示 `run_sync` 内部失败（见文件尾部）。

【04 关键口径】
  - **`BATCH = 20000`**：每 2 万行 flush 一次，平衡内存与事务开销；
  - **`normalize_date`**：兼容 `YYYYMMDD` 与 `YYYY-MM-DD`，统一输出 `YYYY-MM-DD`
    —— 这是跨源日期格式差异的**唯一归一化点**（上游 CSV 格式并不统一）；
  - **`normalize_code`**：剥 `sh/sz/bj` 前缀、剥 `.XX` 后缀、数字补零到 6 位
    —— 上游有的写 `sh600519`、有的写 `600519.SH`、有的丢前导零；
  - **`_is_valid_valuation(pe, pb)`**：脏行剔除 ——
    已知故障是部分 `a_valuation/*.csv` 尾部把「总市值」写进了 `pe_ttm`/`pb_mrq`
    （两列同时 1e5 / 1e4 量级，如 000001 的 2239 亿）；
    正常个股 PE/PB 不会同时超过阈值，故按**联合条件**判定；
    注意 `pe/pb 任一为 None` 时**返回 True（保留）**，缺失值不算脏行；
  - **`_flush` 的 `INSERT OR REPLACE`**：同 `(symbol, date)` 重跑覆盖（幂等）；
  - **`safe_float` 把 `''` / `'None'` / `'-'` 转 None**：CSV 空值的三种表示都要认；
  - **`_load_max_dates` 的 `except: return {}`**：表不存在时返回空字典
    → 所有行都视为「新行」→ 后续 INSERT 会因表不存在而失败（**级联失败**）；
  - **DuckDB 无二级索引**：逐 symbol 查 `MAX(date)` 会全表扫描，
    故必须一次性 `GROUP BY` 预加载（这是性能关键）；
  - **SQLite 双写在同一 `_flush` 内**：DuckDB 写成功后立即镜像，
    但**两者非原子**（镜像失败不回滚 DuckDB）。

【05 限制与已知缺陷】
  - **`BASE = Path(r'd:/Python/StockX')` 硬编码**（违反 PRM 20-10 路径集中）；
  - **`_is_valid_valuation` 的阈值 `1e5` / `1e4` 是魔数**（违反 PRM 20-40）：
    应提为模块顶部常量并附口径说明；
  - **`_load_max_dates` 的 `except Exception: return {}`**：表缺失被静默当成空表，
    错误延后到 `INSERT` 才爆（排障困难）；
  - **`_flush` 的 `mirror_rows` 无异常隔离**：SQLite 镜像失败会让整个 flush 抛异常，
    DuckDB 已写入的行**不会回滚** → 两库不一致；
  - **只追加不校验**：若上游 CSV 修正了历史行（改值而非新增），
    **本脚本不会同步**（增量机制只认 `date > db_max`）；
  - **`INSERT OR REPLACE` 覆盖语义**：同一键重跑会用新值覆盖旧值，无审计留痕；
  - **CSV 全量遍历**：每个 `sync_*` 都 `glob('*.csv')` 遍历全部文件，
    即使当日只有几只更新也要读 5700 个文件（**I/O 放大**）；
  - **无事务边界**：各表独立提交，中途失败会留下「部分表已同步」的中间态；
  - **`log` 为外部传入的回调**：`run_sync(log_fn=None)` 时无日志输出（静默运行）。

【06 维护指引】
  - **必修**：`BASE` 改取 `stockx.m1_data.config` 的路径常量。
  - **必修**：`_is_valid_valuation` 的 `1e5`/`1e4` 提为顶部常量（PRM 20-40）。
  - **建议**：`_load_max_dates` 区分「表不存在」与「表为空」，前者应 raise。
  - **建议**：`mirror_rows` 包 try/except 并记录失败行数，避免镜像问题拖垮主流程。
  - 新增同步表时**必须**同步 `docs/data_pipeline.md` 与 `SCHEMA.md`（PRM 10-10）。
"""
import csv
import time
from pathlib import Path
from datetime import datetime

import pandas as pd

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_rows

BASE = Path(r'd:\Python\StockX')
CSV_DIR = BASE / 'data' / 'csv'

BATCH = 20000


def safe_float(x):
    if x is None or x == '' or x == 'None' or x == '-':
        return None
    try:
        return float(x)
    except Exception:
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


def normalize_code(c):
    c = str(c).strip()
    if c.lower().startswith(('sh', 'sz', 'bj')):
        c = c[2:]
    if '.' in c:
        c = c.split('.')[0]
    if len(c) < 6 and c.isdigit():
        c = c.zfill(6)
    return c


def _is_valid_valuation(pe, pb) -> bool:
    """剔除估值脏行。

    已知故障: 部分 a_valuation/*.csv 尾部行把"总市值"写进了 pe_ttm / pb_mrq，
    表现为两列同时出现 1e5 以上量级（如 000001 的 2239 亿）。
    正常个股 PE/PB 不会同时超过该阈值，故按联合条件判定。
    """
    if pe is None or pb is None:
        return True
    return not (abs(pe) > 1e5 and abs(pb) > 1e4)


def is_valid_date(d: str) -> bool:
    """校验 normalize_date 结果是否为合法 YYYY-MM-DD。

    必要性：a_daily_kline 的 CSV 无表头，DictReader 会把首行数据当列名，
    导致 `row.get('date')` 恒为 None；改用位置解析后，仍需挡住
    「列错位」文件（date 位出现 PE 数值）产生的伪日期。
    """
    if len(d) != 10 or d[4] != '-' or d[7] != '-':
        return False
    return d[:4].isdigit() and d[5:7].isdigit() and d[8:10].isdigit()


def _load_max_dates(conn, table: str, key_col: str) -> dict:
    """一次性预加载 {key: MAX(date)}。

    DuckDB 无二级索引，逐 symbol 查询会全表扫描；这里只扫一遍。
    """
    try:
        rows = conn.execute(
            f'SELECT "{key_col}", MAX(date) FROM "{table}" GROUP BY 1'
        ).fetchall()
    except Exception:
        return {}
    return {r[0]: str(r[1]) if r[1] is not None else '' for r in rows}


def _flush(conn, table: str, cols: list, batch: list):
    """把行批写入 DuckDB：DataFrame → register → INSERT OR REPLACE。

    写完 DuckDB 后同步镜像到 SQLite `stockx_v3.db`（过渡期双写）。
    """
    if not batch:
        return 0
    df = pd.DataFrame(batch, columns=cols)
    conn.register('_batch_df', df)
    col_list = ', '.join(f'"{c}"' for c in cols)
    conn.execute(
        f'INSERT OR REPLACE INTO "{table}" ({col_list}) '
        f'SELECT {col_list} FROM _batch_df'
    )
    conn.unregister('_batch_df')
    mirror_rows(table, cols, batch)
    return len(batch)


def sync_daily_kline(conn, log):
    """按日期增量同步日K线: a_daily_kline/*.csv → bars_1d"""
    src_dir = CSV_DIR / 'a_daily_kline'
    if not src_dir.exists():
        log("  bars_1d: CSV dir not found")
        return

    cols = ['symbol', 'date', 'open', 'high', 'low', 'close',
            'volume', 'amount', 'turnover_rate', 'pct_chg']
    files = sorted(src_dir.glob('*.csv'))
    log(f"  bars_1d: found {len(files)} files, processing...")
    max_dates = _load_max_dates(conn, 'bars_1d', 'symbol')
    new_count = 0
    skip_count = 0

    for i, f in enumerate(files):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        db_max = max_dates.get(code, '')
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.reader(fh):
                    if len(row) < 7:
                        continue
                    d = normalize_date(row[1])
                    if not is_valid_date(d) or d <= db_max:
                        continue
                    batch.append((
                        code, d,
                        safe_float(row[2]), safe_float(row[3]),
                        safe_float(row[4]), safe_float(row[5]),
                        safe_float(row[6]),
                        safe_float(row[7]) if len(row) > 7 else None,
                        safe_float(row[8]) if len(row) > 8 else None,
                        safe_float(row[12]) if len(row) > 12 else None,
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'bars_1d', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'bars_1d', cols, batch)
                if not batch and db_max:
                    skip_count += 1
            if (i + 1) % 1000 == 0:
                log(f"  bars_1d: {i + 1}/{len(files)}, +{new_count:,d}")
        except Exception as e:
            log(f"  bars_1d ERR {code}: {e}")
    log(f"  bars_1d done: +{new_count:,d} rows | {skip_count} up-to-date")


def sync_daily_valuation(conn, log):
    """按日期增量同步日估值: a_valuation/*.csv → valuation"""
    src_dir = CSV_DIR / 'a_valuation'
    if not src_dir.exists():
        return

    cols = ['symbol', 'date', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pcf_ttm']
    files = sorted(src_dir.glob('*.csv'))
    max_dates = _load_max_dates(conn, 'valuation', 'symbol')
    new_count = 0
    skip_count = 0
    skipped_bad = 0

    for i, f in enumerate(files):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        db_max = max_dates.get(code, '')
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    d = normalize_date(row.get('date', ''))
                    if not is_valid_date(d) or d <= db_max:
                        continue
                    pe = safe_float(row.get('pe_ttm'))
                    pb = safe_float(row.get('pb_mrq'))
                    if not _is_valid_valuation(pe, pb):
                        skipped_bad += 1
                        continue
                    batch.append((
                        code, d,
                        pe, pb,
                        safe_float(row.get('ps_ttm')), safe_float(row.get('pcf_ttm')),
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'valuation', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'valuation', cols, batch)
                if not batch and db_max:
                    skip_count += 1
            if (i + 1) % 1000 == 0:
                log(f"  valuation: {i + 1}/{len(files)}, +{new_count:,d}")
        except Exception as e:
            log(f"  valuation ERR {code}: {e}")
    log(f"  valuation done: +{new_count:,d} rows | {skip_count} up-to-date | {skipped_bad:,d} 脏行剔除")


def sync_capital_flow(conn, log):
    """按日期增量同步资金流向: a_capital_flow/*.csv → capital_flow"""
    src_dir = CSV_DIR / 'a_capital_flow'
    if not src_dir.exists():
        return

    cols = ['symbol', 'date', 'main_net_inflow', 'main_inflow', 'main_outflow',
            'small_net_inflow', 'mid_net_inflow', 'large_net_inflow',
            'super_large_net_inflow']
    files = sorted(src_dir.glob('*.csv'))
    max_dates = _load_max_dates(conn, 'capital_flow', 'symbol')
    new_count = 0
    skip_count = 0

    for i, f in enumerate(files):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        db_max = max_dates.get(code, '')
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    d = normalize_date(row.get('date', ''))
                    if not is_valid_date(d) or d <= db_max:
                        continue
                    batch.append((
                        code, d,
                        safe_float(row.get('main_net_inflow')),
                        safe_float(row.get('main_inflow')),
                        safe_float(row.get('main_outflow')),
                        safe_float(row.get('small_net_inflow')),
                        safe_float(row.get('mid_net_inflow')),
                        safe_float(row.get('large_net_inflow')),
                        safe_float(row.get('super_large_net_inflow')),
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'capital_flow', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'capital_flow', cols, batch)
                if not batch and db_max:
                    skip_count += 1
            if (i + 1) % 1000 == 0:
                log(f"  capital_flow: {i + 1}/{len(files)}, +{new_count:,d}")
        except Exception as e:
            log(f"  capital_flow ERR {code}: {e}")
    log(f"  capital_flow done: +{new_count:,d} rows | {skip_count} up-to-date")


def _sync_fund_flow_dir(conn, log, src_dir, label):
    """按日期增量同步个股资金流 CSV 目录 → fund_flow_daily 表。"""
    if not src_dir.exists():
        log(f"  fund_flow_daily[{label}]: dir not found, skip")
        return 0, 0

    files = sorted(src_dir.glob('*.csv'))
    if not files:
        log(f"  fund_flow_daily[{label}]: no files, skip")
        return 0, 0

    cols = ['symbol', 'date', 'main_amount', 'main_pct', 'super_amount', 'super_pct',
            'big_amount', 'big_pct', 'mid_amount', 'mid_pct', 'sml_amount', 'sml_pct']
    max_dates = _load_max_dates(conn, 'fund_flow_daily', 'symbol')
    new_count = 0
    skip_count = 0

    for i, f in enumerate(files):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        db_max = max_dates.get(code, '')
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    d = normalize_date(row.get('date', ''))
                    if not d or d <= db_max:
                        continue
                    batch.append((
                        code, d,
                        safe_float(row.get('main_amount')),
                        safe_float(row.get('main_pct')),
                        safe_float(row.get('super_amount')),
                        safe_float(row.get('super_pct')),
                        safe_float(row.get('big_amount')),
                        safe_float(row.get('big_pct')),
                        safe_float(row.get('mid_amount')),
                        safe_float(row.get('mid_pct')),
                        safe_float(row.get('sml_amount')),
                        safe_float(row.get('sml_pct')),
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'fund_flow_daily', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'fund_flow_daily', cols, batch)
                if not batch and db_max:
                    skip_count += 1
            if (i + 1) % 1000 == 0:
                log(f"  fund_flow_daily[{label}]: {i + 1}/{len(files)}, +{new_count:,d}")
        except Exception as e:
            log(f"  fund_flow_daily[{label}] ERR {code}: {e}")
    log(f"  fund_flow_daily[{label}] done: +{new_count:,d} rows | {skip_count} up-to-date")
    return new_count, skip_count


def sync_fund_flow_daily(conn, log):
    """按日期增量同步新版个股资金流（多源 → fund_flow_daily 表）。

    来源:
      - a_fund_flow: sync_fund_flow_v2.py （AKShare优先 + EM直连兜底）
      - fund_flow_v3: sync_fund_flow_v3.py （push2.eastmoney.com clist 全市场快照）
    """
    total_new, total_skip = 0, 0
    n, s = _sync_fund_flow_dir(conn, log, CSV_DIR / 'a_fund_flow', 'v2_akshare')
    total_new += n
    total_skip += s
    n, s = _sync_fund_flow_dir(conn, log, BASE / 'data' / 'fund_flow_v3', 'v3_clist')
    total_new += n
    total_skip += s
    log(f"  fund_flow_daily total: +{total_new:,d} rows | {total_skip} up-to-date")


def sync_etf_share_flow(conn, log):
    """同步 ETF 份额流数据（a_etf_share_flow → etf_share_flow 表）。

    来源: sync_etf_flow.py （上交所 fund_etf_scale_sse + 深交所 fund_scale_daily_szse）
    """
    src_dir = CSV_DIR / 'a_etf_share_flow'
    if not src_dir.exists():
        log("  etf_share_flow: CSV dir not found, skip")
        return

    files = sorted(src_dir.glob('*.csv'))
    if not files:
        log("  etf_share_flow: no files, skip")
        return

    cols = ['fund_code', 'date', 'share_total', 'share_change', 'est_net_flow',
            'share_unit_verified', 'market', 'fund_name']
    max_dates = _load_max_dates(conn, 'etf_share_flow', 'fund_code')
    new_count = 0
    skip_count = 0

    for i, f in enumerate(files):
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    fund_code = str(row.get('fund_code', '')).strip()
                    d = normalize_date(row.get('date', ''))
                    if not fund_code or not d:
                        continue
                    db_max = max_dates.get(fund_code, '')
                    if d <= db_max:
                        continue
                    batch.append((
                        fund_code,
                        d,
                        safe_float(row.get('share_total')),
                        safe_float(row.get('share_change')),
                        safe_float(row.get('est_net_flow')),
                        int(row.get('share_unit_verified', '0') in ('True', 'true', '1', True)),
                        str(row.get('market', '')),
                        str(row.get('fund_name', '')),
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'etf_share_flow', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'etf_share_flow', cols, batch)
                if not batch:
                    skip_count += 1
        except Exception as e:
            log(f"  etf_share_flow ERR {f.stem}: {e}")
    log(f"  etf_share_flow done: +{new_count:,d} rows | {skip_count} up-to-date")


def sync_weekly_kline(conn, log):
    """按日期增量同步周K线: a_weekly_kline/*.csv → bars_1w"""
    src_dir = CSV_DIR / 'a_weekly_kline'
    if not src_dir.exists():
        return

    cols = ['symbol', 'date', 'open', 'high', 'low', 'close', 'volume', 'amount']
    files = sorted(src_dir.glob('*.csv'))
    max_dates = _load_max_dates(conn, 'bars_1w', 'symbol')
    new_count = 0
    skip_count = 0

    for i, f in enumerate(files):
        code = f.stem
        if not code.isdigit() or len(code) != 6:
            continue
        db_max = max_dates.get(code, '')
        try:
            with open(f, 'r', encoding='utf-8-sig') as fh:
                batch = []
                for row in csv.DictReader(fh):
                    d = normalize_date(row.get('date', ''))
                    if not d or d <= db_max:
                        continue
                    batch.append((
                        code, d,
                        safe_float(row.get('open')), safe_float(row.get('high')),
                        safe_float(row.get('low')), safe_float(row.get('close')),
                        safe_float(row.get('volume')), safe_float(row.get('amount')),
                    ))
                    if len(batch) >= BATCH:
                        new_count += _flush(conn, 'bars_1w', cols, batch)
                        batch.clear()
                new_count += _flush(conn, 'bars_1w', cols, batch)
                if not batch and db_max:
                    skip_count += 1
            if (i + 1) % 1000 == 0:
                log(f"  bars_1w: {i + 1}/{len(files)}, +{new_count:,d}")
        except Exception as e:
            log(f"  bars_1w ERR {code}: {e}")
    log(f"  bars_1w done: +{new_count:,d} rows | {skip_count} up-to-date")


def sync_peg(conn, log):
    """同步PEG: a_peg_valuation.csv → peg_valuation"""
    src = CSV_DIR / 'a_peg_valuation.csv'
    if not src.exists():
        log("  PEG: CSV not found")
        return

    cols = ['symbol', 'calc_date', 'peg', 'eps_yoy', 'latest_eps']
    try:
        with open(src, 'r', encoding='utf-8-sig') as fh:
            batch = []
            for row in csv.DictReader(fh):
                code = normalize_code(row.get('code', ''))
                if not code:
                    continue
                pe_ttm = safe_float(row.get('pe_ttm'))
                price = safe_float(row.get('price'))
                latest_eps = round(price / pe_ttm, 4) if (pe_ttm and price) else None
                batch.append((
                    code,
                    normalize_date(row.get('analysis_date', '')) or datetime.now().strftime('%Y-%m-%d'),
                    safe_float(row.get('peg')),
                    safe_float(row.get('growth_rate')),
                    latest_eps,
                ))
                if len(batch) >= BATCH:
                    _flush(conn, 'peg_valuation', cols, batch)
                    batch.clear()
            n = _flush(conn, 'peg_valuation', cols, batch)
            log(f"  PEG done: {n} rows")
    except Exception as e:
        log(f"  PEG ERR: {e}")


def sync_recommendations(conn, log):
    """同步推荐: a_stock_recommendations.csv → stock_recommendation"""
    src = CSV_DIR / 'a_stock_recommendations.csv'
    if not src.exists():
        log("  Recommendations: CSV not found")
        return

    cols = ['symbol', 'rank_date', 'name', 'price', 'pe_ttm', 'pb_mrq', 'peg',
            'growth_rate', 'main_net_inflow', 'pct_5d', 'pct_20d', 'total_score',
            'reasons', 'analysis_date']
    try:
        with open(src, 'r', encoding='utf-8-sig') as fh:
            batch = []
            for row in csv.DictReader(fh):
                code = normalize_code(row.get('code', ''))
                if not code:
                    continue
                d = normalize_date(row.get('analysis_date', '')) or datetime.now().strftime('%Y-%m-%d')
                batch.append((
                    code, d,
                    row.get('name', ''),
                    safe_float(row.get('price')),
                    safe_float(row.get('pe_ttm')), safe_float(row.get('pb_mrq')),
                    safe_float(row.get('peg')), safe_float(row.get('growth_rate')),
                    safe_float(row.get('main_net_inflow')),
                    safe_float(row.get('pct_5d')), safe_float(row.get('pct_20d')),
                    safe_float(row.get('total_score')),
                    row.get('reasons', ''), d,
                ))
                if len(batch) >= BATCH:
                    _flush(conn, 'stock_recommendation', cols, batch)
                    batch.clear()
            n = _flush(conn, 'stock_recommendation', cols, batch)
            log(f"  Recommendations done: {n} rows")
    except Exception as e:
        log(f"  Recommendations ERR: {e}")


def run_sync(log_fn=None):
    """执行完整的CSV→DB增量同步"""
    if log_fn is None:
        log_fn = print

    t0 = time.time()
    log_fn(f"[sync_to_v3] Starting at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    conn = get_connection()
    log_fn(f"  DB: stockx.duckdb")

    log_fn("Syncing daily_kline → bars_1d...")
    sync_daily_kline(conn, log_fn)

    log_fn("Syncing daily_valuation → valuation...")
    sync_daily_valuation(conn, log_fn)

    log_fn("Syncing capital_flow...")
    sync_capital_flow(conn, log_fn)

    log_fn("Syncing fund_flow_daily...")
    sync_fund_flow_daily(conn, log_fn)

    log_fn("Syncing etf_share_flow...")
    sync_etf_share_flow(conn, log_fn)

    log_fn("Syncing weekly_kline → bars_1w...")
    sync_weekly_kline(conn, log_fn)

    log_fn("Syncing PEG...")
    sync_peg(conn, log_fn)

    log_fn("Syncing recommendations...")
    sync_recommendations(conn, log_fn)

    conn.close()
    log_fn(f"[sync_to_v3] Done in {time.time()-t0:.1f}s")


if __name__ == '__main__':
    run_sync()