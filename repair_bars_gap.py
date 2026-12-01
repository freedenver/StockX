"""repair_bars_gap.py — 用通达信盘后包回补 bars_1d / CSV 缺失的 amount 与 turnover_rate

【01 模块定位】
  层归属：M1 数据层的**字段级补数**工具（同时写 CSV 层与 DuckDB `bars_1d`）。
  上游依赖：`sync_kline_tdx.py`（`download_package` / `parse_package`，
           通达信官网盘后全市场包）、东财 datacenter `RPT_VALUEANALYSIS_DET`
           （当日流通市值）。
  下游引用：`sync_to_v3.py`（若补的是 CSV）、因子层（换手率均值类因子）。

【02 作用与目的】
  修复 2026-10-12 ~ 2026-11-03 的 `amount` / `turnover_rate` 覆盖缺口
  （该段覆盖率只有 0~74%）：其中 10-27~11-02 由**腾讯源**补齐，
  而**腾讯日 K 不返回成交额与换手率，字段整列为空**。
  这段缺口正好落在最近 20/60 日因子的窗口内，会让换手率均值类因子失效。

  **修复口径（两个字段各有独立数据源，这是本模块的核心设计）**：
    1. **`amount`（成交额）**：通达信盘后包按交易日给出**全市场**成交额，
       一次下载即全市场覆盖，**精确值**（非估算）；
    2. **`turnover_rate`（换手率）**：东财 datacenter 的
       `RPT_VALUEANALYSIS_DET` 提供当日**流通市值**，本地自算：
         `turnover_rate = volume * close / 流通市值 * 100`
       与行情口径一致；
    3. **只填空值**：已有非空值**不覆盖**（`COALESCE(现有, 新值)` +
       CSV 侧 `if f[7] == ''`），CSV 与 DuckDB 同步写入。

  为什么换手率要自算而不是直接取：
    外部接口给的换手率口径不统一（有的按总股本、有的按流通股本），
    自算能保证与 `volume/close` 口径自洽（同 SSM 25-71 的「本地自算」原则）。

【03 输入 / 输出】
  CLI：`--start <必填> --end <必填>`（区间内**逐交易日**处理）。
  输入：通达信盘后包、东财流通市值接口、现有 CSV、DuckDB `bars_1d`。
  输出：原地改 CSV（只改 `amount`/`turn` 两列的空单元格）
       + `UPDATE bars_1d SET amount/turnover_rate`（COALESCE 语义）。
  退出码：见 `main()` 尾部。

【04 关键口径】
  - **`NCOL = 13`**：CSV 的列数（`code,date,open,high,low,close,volume,amount,turn,
    pe_ttm,pb_mrq,ps_ttm,pct_chg`）；行不足 13 列时**补空列**再写；
  - **`f[7]` = `amount`、`f[8]` = `turn`**（CSV 列序号硬编码）；
  - **`trading_dates()` 从 `bars_1d` 取区间内交易日**（不是日历推算），
    保证只处理真实交易日；
  - **`load_floatcap` 分页 + `sleep(1.2)`**：东财接口限流保护
    （PRM 20-20 要求东财走已内置限流的封装，此处为内联实现）；
  - **`turn_map` 的三重守卫**：`cap > 0` 且 `close > 0` 且 `volume > 0` 才计算，
    否则该行 `turn` 留空（**fail-closed**，不写 0）；
  - **`fmt(amt, 2)` / `fmt(trn, 4)`**：成交额 2 位小数、换手率 4 位小数；
  - **`fix_db` 用 TEMP 表 + JOIN 更新**：`_fix` 临时表装载全量补丁，
    一条 `UPDATE ... FROM` 完成，避免逐行 UPDATE；
  - **`n_amt` / `n_trn` 先统计「实际会补的行数」**再更新（预演口径）；
  - **DB 打开重试 6 次 × 15 秒**：其他同步脚本可能独占写锁。

【05 限制与已知缺陷】
  - **直接 `import duckdb` / `requests` / `urllib`（违反 PRM 20-10 / 20-20）**：
    `trading_dates` 与 `fix_db` 裸连 DuckDB；东财接口未走项目内置限流封装；
  - **`ssl` 校验未关闭但用了自定义 headers**：`load_floatcap` 无重试，
    单页失败即 `raise` 导致该日整体跳过（`build_fix` 的 `except` 捕获后 `continue`）；
  - **`fix_csv` 用 `ln.split(',')` 手工解析 CSV**：若任一字段含逗号
    （如名称带逗号）会错列 —— 当前 CSV 无文本列，属**隐式前提**；
  - **`fix_csv` 遍历全部 CSV 文件**（5000+ 个），每文件读一次全文，
    **不按 `start/end` 过滤**（区间外的行靠 `amount_map.get` 返回 None 自然跳过，
    但仍要读全文，耗时大）；
  - **CSV 写回无原子性**（`write_text` 直接覆盖）；
  - **`turnover_rate` 的 `volume` 单位**：若 `bars_1d` 的 `volume` 是「股」
    而通达信 `r['volume']` 是「手」，两者混用会让换手率差 100 倍
    —— **本模块未显式声明单位口径**，属高风险隐含假设（见 06 节）；
  - **`fix_db` 与 `fix_csv` 独立执行**：一个成功一个失败会造成两库不一致，
    脚本不检测；
  - **`NCOL` 与 `f[7]`/`f[8]` 位置硬编码**：CSV 列序调整即静默错列。

【06 维护指引】
  - **必修**：确认并显式声明 `volume` 单位（股 / 手），
    在 `turn_map` 计算处加单位换算常量，并在模块头部登记口径。
  - **必修**：改经 `stockx.db` 取连接；东财接口改走内置限流封装。
  - **建议**：`fix_csv` 改为按 `(code, date)` 索引直接定位行，
    或先按 `amount_map` 的 code 集合只处理涉及的 CSV 文件。
  - 本工具属**一次性补数**，补完应记录到 `docs/CHANGELOG.md`（PRM 10-10）。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
DC_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
DC_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0 Safari/537.36',
    'Referer': 'https://data.eastmoney.com/',
}
NCOL = 13


def log(msg: str) -> None:
    print(msg, flush=True)


def trading_dates(start: str, end: str) -> list[str]:
    import duckdb
    conn = duckdb.connect(str(BASE / 'data' / 'db' / 'stockx.duckdb'), read_only=True)
    rows = conn.execute(
        'SELECT CAST(date AS VARCHAR) FROM bars_1d WHERE date BETWEEN ? AND ? '
        'GROUP BY 1 ORDER BY 1', [start, end]
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


def load_tdx(date: str) -> dict[str, dict]:
    from sync_kline_tdx import download_package, parse_package
    content = download_package(date.replace('-', ''))
    rows = parse_package(content, date.replace('-', ''))
    return {r['code']: r for r in rows}


def load_floatcap(date: str) -> dict[str, float]:
    import requests
    out: dict[str, float] = {}
    page, pages = 1, 1
    while page <= pages:
        p = {
            'reportName': 'RPT_VALUEANALYSIS_DET',
            'columns': 'SECURITY_CODE,NOTLIMITED_MARKETCAP_A',
            'filter': f"(TRADE_DATE='{date}')",
            'pageNumber': page, 'pageSize': 500,
            'sortColumns': 'SECURITY_CODE', 'sortTypes': 1,
            'source': 'WEB', 'client': 'WEB',
        }
        j = requests.get(DC_URL, params=p, headers=DC_HEADERS, timeout=25).json()
        res = j.get('result') or {}
        pages = res.get('pages') or 0
        for r in res.get('data') or []:
            code = str(r.get('SECURITY_CODE') or '').strip()
            cap = r.get('NOTLIMITED_MARKETCAP_A')
            if len(code) == 6 and code.isdigit() and isinstance(cap, (int, float)) and cap > 0:
                out[code] = float(cap)
        page += 1
        if page <= pages:
            time.sleep(1.2)
    return out


def build_fix(dates: list[str]) -> tuple[dict, dict, dict]:
    """返回 (amount_map, turn_map, stats)，key 均为 (code, date)。"""
    amount_map: dict[tuple[str, str], float] = {}
    turn_map: dict[tuple[str, str], float] = {}
    stats: dict[str, int] = {}
    for d in dates:
        try:
            tdx = load_tdx(d)
            caps = load_floatcap(d)
        except Exception as e:
            log(f'  {d} 数据源失败，跳过：{type(e).__name__}: {e}')
            continue
        for code, r in tdx.items():
            amount_map[(code, d)] = r['amount']
            cap = caps.get(code)
            if cap and r['close'] > 0 and r['volume'] > 0:
                turn_map[(code, d)] = round(r['volume'] * r['close'] / cap * 100, 4)
        stats[d] = len(tdx)
        log(f'  {d} 通达信 {len(tdx):,} 只 | 流通市值 {len(caps):,} 只')
    return amount_map, turn_map, stats


def fmt(v: float, nd: int) -> str:
    return f'{v:.{nd}f}'


def fix_csv(amount_map: dict, turn_map: dict) -> tuple[int, int]:
    """逐文件读一次，批量改多日；返回 (改动文件数, 改动行数)。"""
    files_changed = rows_changed = 0
    for path in CSV_DIR.glob('*.csv'):
        code = path.stem
        if not (len(code) == 6 and code.isdigit()):
            continue
        try:
            lines = path.read_text(encoding='utf-8-sig').splitlines()
        except Exception:
            continue
        out = []
        touched = False
        for ln in lines:
            f = ln.split(',')
            if len(f) < 9 or f[0] != code:
                out.append(ln)
                continue
            d = f[1]
            amt = amount_map.get((code, d))
            trn = turn_map.get((code, d))
            if amt is None and trn is None:
                out.append(ln)
                continue
            while len(f) < NCOL:
                f.append('')
            changed = False
            if amt is not None and f[7] == '':
                f[7] = fmt(amt, 2)
                changed = True
            if trn is not None and f[8] == '':
                f[8] = fmt(trn, 4)
                changed = True
            if changed:
                touched = True
                rows_changed += 1
                out.append(','.join(f))
            else:
                out.append(ln)
        if touched:
            path.write_text('\n'.join(out) + '\n', encoding='utf-8-sig')
            files_changed += 1
    return files_changed, rows_changed


def fix_db(amount_map: dict, turn_map: dict) -> tuple[int, int]:
    import duckdb
    conn = None
    for i in range(6):
        try:
            conn = duckdb.connect(str(BASE / 'data' / 'db' / 'stockx.duckdb'))
            break
        except Exception as e:
            log(f'  DB 打开失败重试 {i + 1}/6：{str(e).splitlines()[0]}')
            time.sleep(15)
    if conn is None:
        return 0, 0

    rows = []
    for (code, d), amt in amount_map.items():
        rows.append((code, d, amt, turn_map.get((code, d))))
    conn.execute('CREATE TEMP TABLE _fix(symbol VARCHAR, date DATE, amount DOUBLE, turnover DOUBLE)')
    conn.executemany('INSERT INTO _fix VALUES (?,?,?,?)', rows)
    n_amt = conn.execute(
        'SELECT COUNT(*) FROM _fix f JOIN bars_1d b ON b.symbol=f.symbol AND b.date=f.date '
        'WHERE b.amount IS NULL AND f.amount IS NOT NULL'
    ).fetchone()[0]
    n_trn = conn.execute(
        'SELECT COUNT(*) FROM _fix f JOIN bars_1d b ON b.symbol=f.symbol AND b.date=f.date '
        'WHERE b.turnover_rate IS NULL AND f.turnover IS NOT NULL'
    ).fetchone()[0]
    conn.execute(
        'UPDATE bars_1d SET amount=COALESCE(bars_1d.amount, f.amount), '
        'turnover_rate=COALESCE(bars_1d.turnover_rate, f.turnover) '
        'FROM _fix f WHERE bars_1d.symbol=f.symbol AND bars_1d.date=f.date'
    )
    conn.close()
    return n_amt, n_trn


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    args = ap.parse_args()

    dates = trading_dates(args.start, args.end)
    log(f'目标交易日 {len(dates)} 天：{dates[0]} ~ {dates[-1]}')

    log('\n[1/3] 抓取通达信成交额与东财流通市值')
    amount_map, turn_map, _ = build_fix(dates)
    log(f'  可回补 amount {len(amount_map):,} 条 / turnover {len(turn_map):,} 条')

    log('\n[2/3] 回写 CSV 层')
    files_changed, rows_changed = fix_csv(amount_map, turn_map)
    log(f'  改动 {files_changed:,} 个文件 / {rows_changed:,} 行')

    log('\n[3/3] 回写 DuckDB')
    n_amt, n_trn = fix_db(amount_map, turn_map)
    log(f'  补 amount {n_amt:,} 行 / 补 turnover_rate {n_trn:,} 行')
    return 0


if __name__ == '__main__':
    sys.exit(main())