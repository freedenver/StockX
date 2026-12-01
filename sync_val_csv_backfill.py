"""sync_val_csv_backfill.py — 逐只补建估值 CSV（2020-01-01 至今，东财 datacenter）

【01 模块定位】
  层归属：M1 数据层的**估值 CSV 补建工具**（写 `data/csv/a_valuation/{symbol}.csv`）。
  上游依赖：东财 `datacenter-web` 的 `RPT_VALUEANALYSIS_DET`（**单只全历史**）。
  下游引用：`sync_to_v3.py`（CSV → `valuation` 表）→ C1/C4 估值闸门
           → 估值分位因子（`analyzer/factors/fundamental.py`）。
  与 `sync_hist_backfill.py valuation` 的分工：
    - 本脚本 → **写 CSV 层**（单只全历史，2020 年起）；
    - `sync_hist_backfill.py valuation` → **写 DB 层**（按交易日分页，全市场）。

【02 作用与目的】
  **背景**：`data/csv/a_valuation/` 下曾有 543 只沪深标的**完全没有估值 CSV**
  （原先只有 K 线 CSV），因子层/回测读 CSV 时这批标的估值全为空。

  本脚本按「**单只全历史**」方式补齐：过滤 `(SECURITY_CODE="xxxxxx")(TRADE_DATE>='2020-01-01')`，
  按日期升序分页，写回 `a_valuation/{symbol}.csv`。

  **输出与既有文件同构**：列 `code,date,pe_ttm,pb_mrq,ps_ttm,pcf_ttm`。
  **已存在的文件默认跳过**（`--overwrite` 强制重拉）。

【03 输入 / 输出】
  CLI：`python sync_val_csv_backfill.py`（跑全部缺口）
       `python sync_val_csv_backfill.py --symbols 300592 600519`（指定标的）
       `python sync_val_csv_backfill.py --limit 20`（先试 20 只）
       `... --overwrite`（强制重拉已有文件）
  输入清单：`_target_val_backfill.txt`（每行一个代码，缺口清单）。
  输出：`data/csv/a_valuation/{symbol}.csv` + 日志 `data/tmp/_val_csv_backfill.log`。
  退出码：恒 0。

【04 关键口径】
  - **`START = '2020-01-01'` 硬编码**：只补 2020 年至今，
    **更早历史不补**（C4 的 PE 分位需要 5 年样本，2020 起约 6 年，刚好够）；
  - **`PAGE_SIZE = 500`**：单页 500 条（约 2 年交易日），单只需 2~3 页；
  - **`INTERVAL`（环境变量 `VAL_CSV_INTERVAL`，默认 0.25 秒）/ `WORKERS`（默认 3）**：
    **真实 QPS ≈ WORKERS / INTERVAL ≈ 12 次/秒** —— 东财限流阈值附近，
    调大 `WORKERS` 极易触发封禁；
  - **`Retry(total=3, backoff_factor=1.0, status_forcelist=(429,500,502,503,504))`**：
    只对 `GET` 重试，`429` 走 urllib3 内置退避；
  - **`_f(v)` 失败返回 `''`（空串）而非 `None`**：CSV 落盘时空值写空串
    （与 `sync_valuation_tx.py` 的空串口径一致，**便于 CSV 文本读写**）；
  - **`throttle()` 按线程独立**（`_local.last`）：线程间不共享节流状态；
  - **`_lock` 保护 `log()`**：多线程日志串行化（`print` + 追加写都在锁内）；
  - **`columns` 只取 6 列**（`SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,PCF_OCF_TTM`）
    —— 注意 `PCF_OCF_TTM`（经营现金流口径）而非自由现金流。

【05 限制与已知缺陷】
  - **`TARGET_FILE = BASE / '_target_val_backfill.txt'` 是根目录 `_` 前缀文件**：
    **违反 PRM 10-40**（禁止新增 `_` 前缀长期文件）；且该清单是**一次性快照**，
    缺口变化后不会自动更新（需人工重生成）；
  - **`START = '2020-01-01'` 硬编码**（违反 PRM 20-40 数值集中）；
    若要满足 C4 的 5 年分位，**未来需随年份滚动**，硬编码会逐渐不足；
  - **`WORKERS` 默认 3 × 0.25 秒 ≈ 12 QPS**：接近东财封禁阈值，
    未做「连续 429 → 自动降速」的自适应保护；
  - **`log()` 的 `LOG_PATH.parent.mkdir` 每次调用都执行**（冗余 I/O）；
  - **`sys.path.insert(0, str(BASE))`**：模块内改写导入路径（隐式副作用）；
  - **CSV 写入无原子性**：直接 `open('w')` 写，中断即留半截文件；
  - **`--overwrite` 是全量覆盖**：重拉失败时**原文件已被截断**
    （应先写 `.tmp` 再 `os.replace`）；
  - **日志落 `data/tmp/`**：临时目录可能被清理（PRM 10-30）；
  - **无「补齐后校验」**：写完不核对行数/日期连续性，
    部分页失败会留下**有洞的 CSV**且不告警。

【06 维护指引】
  - **必修**：`TARGET_FILE` 移出根目录（改 `data/checkpoints/`），
    并明确由哪一步生成（PRM 10-40）。
  - **必修**：CSV 写入改「`.tmp` + `os.replace`」原子替换，
    避免 `--overwrite` 失败截断原文件。
  - **必修**：`START` 提为常量并说明与 C4 `PE_QUANTILE_YEARS` 的关系（PRM 20-40）。
  - **建议**：加「连续 N 次 429 → 自动降 `WORKERS`」的自适应保护。
  - **建议**：写完校验「行数 == 交易日数」并告警缺口（SSM 10-10 精神）。
"""
from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = Path(__file__).resolve().parent
VAL_DIR = BASE / 'data' / 'csv' / 'a_valuation'
TARGET_FILE = BASE / '_target_val_backfill.txt'
LOG_PATH = BASE / 'data' / 'tmp' / '_val_csv_backfill.log'

EM_DC = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
START = '2020-01-01'
PAGE_SIZE = 500
INTERVAL = float(os.environ.get('VAL_CSV_INTERVAL', '0.25'))
WORKERS = int(os.environ.get('VAL_CSV_WORKERS', '3'))

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0 Safari/537.36'),
    'Referer': 'https://data.eastmoney.com/',
    'Accept': 'application/json, text/plain, */*',
}

_local = threading.local()
_lock = threading.Lock()


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    with _lock:
        print(line, flush=True)
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open('a', encoding='utf-8') as f:
            f.write(line + '\n')


def session() -> requests.Session:
    s = getattr(_local, 'sess', None)
    if s is None:
        s = requests.Session()
        retry = Retry(total=3, backoff_factor=1.0,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=('GET',))
        s.mount('https://', HTTPAdapter(max_retries=retry, pool_maxsize=4))
        s.headers.update(HEADERS)
        _local.sess = s
        _local.last = 0.0
    return s


def throttle() -> None:
    wait = INTERVAL - (time.time() - getattr(_local, 'last', 0.0))
    if wait > 0:
        time.sleep(wait + random.uniform(0, 0.05))
    _local.last = time.time()


def _f(v):
    try:
        if v in (None, '', '-'):
            return ''
        return float(v)
    except (TypeError, ValueError):
        return ''


def fetch_page(symbol: str, page: int) -> tuple[list[tuple], int]:
    params = {
        'reportName': 'RPT_VALUEANALYSIS_DET',
        'columns': 'SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,PCF_OCF_TTM',
        'filter': f'(SECURITY_CODE="{symbol}")(TRADE_DATE>=\'{START}\')',
        'pageNumber': page,
        'pageSize': PAGE_SIZE,
        'sortColumns': 'TRADE_DATE',
        'sortTypes': 1,
        'source': 'WEB',
        'client': 'WEB',
    }
    throttle()
    resp = session().get(EM_DC, params=params, timeout=20)
    payload = resp.json() or {}
    res = payload.get('result') or {}
    data = res.get('data') or []
    rows = []
    for r in data:
        d = str(r.get('TRADE_DATE') or '')[:10]
        if not d:
            continue
        rows.append((symbol, d, _f(r.get('PE_TTM')), _f(r.get('PB_MRQ')),
                     _f(r.get('PS_TTM')), _f(r.get('PCF_OCF_TTM'))))
    return rows, int(res.get('pages') or 0)


def backfill_one(symbol: str, overwrite: bool = False) -> tuple[str, int, str]:
    path = VAL_DIR / f'{symbol}.csv'
    if path.exists() and not overwrite:
        return symbol, 0, 'skip'

    all_rows: list[tuple] = []
    page, pages = 1, 1
    while page <= pages:
        rows, pages = fetch_page(symbol, page)
        if page == 1 and not rows:
            return symbol, 0, 'empty'
        all_rows.extend(rows)
        page += 1

    if not all_rows:
        return symbol, 0, 'empty'

    all_rows.sort(key=lambda r: r[1])
    tmp = path.with_suffix('.csv.tmp')
    with tmp.open('w', encoding='utf-8', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(['code', 'date', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pcf_ttm'])
        wr.writerows(all_rows)
    tmp.replace(path)
    return symbol, len(all_rows), f'{all_rows[0][1]}~{all_rows[-1][1]}'


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--symbols', nargs='*', default=None)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--overwrite', action='store_true')
    args = ap.parse_args()

    VAL_DIR.mkdir(parents=True, exist_ok=True)

    if args.symbols:
        targets = list(args.symbols)
    else:
        if not TARGET_FILE.exists():
            log(f'缺少目标清单 {TARGET_FILE}，先运行 _probe_val_csv_scope.py')
            return 1
        targets = [s.strip() for s in TARGET_FILE.read_text(encoding='utf-8').splitlines() if s.strip()]
    if args.limit:
        targets = targets[:args.limit]

    log(f'启动：目标 {len(targets)} 只 | 并发 {WORKERS} | 间隔 {INTERVAL}s | 起始 {START}')
    t0 = time.time()
    done = ok = skip = fail = 0
    total_rows = 0
    failed: list[str] = []

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(backfill_one, s, args.overwrite): s for s in targets}
        for fut in as_completed(futs):
            sym = futs[fut]
            done += 1
            try:
                s, n, info = fut.result()
                if info == 'skip':
                    skip += 1
                elif info == 'empty':
                    fail += 1
                    failed.append(s)
                    log(f'[{done}/{len(targets)}] {s} 无数据')
                else:
                    ok += 1
                    total_rows += n
                    log(f'[{done}/{len(targets)}] {s} {n} 行 {info}')
            except Exception as e:
                fail += 1
                failed.append(sym)
                log(f'[{done}/{len(targets)}] {sym} FAIL {type(e).__name__}: {e}')

            if done % 50 == 0:
                el = time.time() - t0
                rate = done / el if el else 0
                eta = (len(targets) - done) / rate if rate else 0
                log(f'--- 进度 {done}/{len(targets)} | 成功 {ok} 跳过 {skip} 失败 {fail} '
                    f'| 累计 {total_rows} 行 | {rate:.1f} 只/分 | 剩余 {eta/60:.1f} 分 ---')

    el = time.time() - t0
    log(f'完成：成功 {ok} | 跳过 {skip} | 失败 {fail} | 累计 {total_rows:,} 行 | 耗时 {el/60:.1f} 分')
    if failed:
        log(f'失败清单（{len(failed)}）: {failed[:30]}')
        (BASE / '_failed_val_backfill.txt').write_text('\n'.join(failed), encoding='utf-8')
    return 0 if fail == 0 else 2


if __name__ == '__main__':
    sys.exit(main())