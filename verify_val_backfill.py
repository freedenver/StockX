"""verify_val_backfill.py — 估值 CSV 补建后的覆盖率复核（只读诊断）

【01 模块定位】
  层归属：运维诊断工具（只读 DuckDB + 只读 CSV 目录，写一份日志）。
  上游依赖：`data/db/stockx.duckdb` 的 `securities` 表、
           `data/csv/a_daily_kline/` 与 `data/csv/a_valuation/` 两个 CSV 层目录。
  下游引用：人工复核（`sync_valuation_em.py` / `sync_valuation_tx.py` 补建后调用）。

【02 作用与目的】
  回答三个问题：
    1. 沪深在市 scope 有多少只？K 线 CSV 覆盖多少？估值 CSV 覆盖多少？
    2. 「有 K 线但无估值」还剩多少只（补建是否彻底）？
    3. 「在市但无 K 线」有多少只（数据源层面的漏抓）？
  输出同时打印到控制台与 `data/tmp/verify_val_backfill.log`，便于贴进交付说明。

  设计要点：
    - **scope 取自 `securities` 表而非 CSV 文件名**：以「官方在市清单」为分母，
      避免「拿 CSV 覆盖 CSV」的自证循环；
    - **显式排除 BJ（北交所）**：北交所估值口径与沪深不同，不参与本复核；
    - **显式统计 `delist_date` 非空只数**：退市股天然无估值，不进缺口分母；
    - **`w()` 追加写 + 开头 `unlink`**：每次运行重建日志，不累积历史。

【03 输入 / 输出】
  输入：DuckDB（`read_only=True`）、两个 CSV 目录的文件名集合。
  输出：`data/tmp/verify_val_backfill.log`（覆盖写）+ 控制台。

【04 关键口径】
  - **`scope` 条件：`status=1 AND market IN ('SH','SZ')`** —— 在市 + 沪深；
  - **`stems()` 只认「6 位纯数字文件名」**：过滤 `_index.csv` 等辅助文件；
  - **缺口定义 `miss = (scope & k) - v`**：既要「在市」又要「有 K 线」，
    再减掉「已有估值」——三个集合的差集才是真实缺口；
  - **`nok = scope - k`**：在市却连 K 线都没有，属数据源漏抓（与估值无关）；
  - 连接 `read_only=True`（PRM 20-10 只读场景强制）。

【05 限制与已知缺陷】
  - **直接 `import duckdb` 并自行 `connect`**：违反 PRM 20-10
    「数据库入口唯一（必须经 stockx/db.py 的 get_connection）」；
    库路径也是硬编码拼接，未取 `DUCKDB_PATH` 常量。
  - **`stems()` 对目录不存在未做保护**：`d.glob` 在目录缺失时返回空集，
    会把「目录没建」误报成「缺口 100%」。
  - **只统计「有无文件」，不校验文件内容**：估值 CSV 存在但只有 3 行
    也会被算作「已覆盖」——覆盖率结论偏乐观。
  - **`w()` 每次 open/close 文件**：行数多时 IO 开销可观（当前只十余行，可接受）。
  - **无退出码语义**：无论缺口多少都返回 0，无法在 CI / 流水线里做门禁。

【06 维护指引】
  - 若升级为门禁脚本 → 有缺口时 `return 1`，并接入 `sync_all.py` 汇总。
  - 若补建口径变化（如纳入北交所）→ 同步改 `scope` 条件与本文件 04 节。
  - 建议改用 `stockx.db.get_connection(read_only=True)`（PRM 20-10）。
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

import duckdb

DB = BASE / 'data' / 'db' / 'stockx.duckdb'
KLINE = BASE / 'data' / 'csv' / 'a_daily_kline'
VAL = BASE / 'data' / 'csv' / 'a_valuation'
OUT = BASE / 'data' / 'tmp' / 'verify_val_backfill.log'


def w(m: str) -> None:
    print(m, flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open('a', encoding='utf-8') as f:
        f.write(m + '\n')


def stems(d: Path) -> set[str]:
    return {f.stem for f in d.glob('*.csv') if len(f.stem) == 6 and f.stem.isdigit()}


def main() -> int:
    OUT.unlink(missing_ok=True)
    conn = duckdb.connect(str(DB), read_only=True)
    scope = {r[0] for r in conn.execute(
        "SELECT symbol FROM securities WHERE status=1 AND market IN ('SH','SZ')"
    ).fetchall()}
    bj = conn.execute("SELECT COUNT(*) FROM securities WHERE market='BJ'").fetchone()[0]
    delisted = conn.execute("SELECT COUNT(*) FROM securities WHERE delist_date IS NOT NULL").fetchone()[0]
    conn.close()

    k, v = stems(KLINE), stems(VAL)
    w(f'沪深在市 scope      : {len(scope):,}')
    w(f'market=BJ（已排除） : {bj}')
    w(f'带 delist_date      : {delisted}')
    w(f'K线 CSV             : {len(k):,}')
    w(f'估值 CSV            : {len(v):,}')

    miss = sorted((scope & k) - v)
    w(f'\n沪深 & 有K线 & 仍无估值 : {len(miss)} 只  {miss[:10]}')
    nok = sorted(scope - k)
    w(f'沪深 scope 无 K线 CSV   : {len(nok)} 只  {nok}')

    w('\n=== 抽查 3 只新文件的完整性 ===')
    for s in ('300592', '688809', '600760'):
        p = VAL / f'{s}.csv'
        if not p.exists():
            w(f'  {s}: 缺失')
            continue
        lines = p.read_text(encoding='utf-8').splitlines()
        w(f'  {s}: {len(lines)-1} 行 | 首 {lines[1].split(",")[1] if len(lines)>1 else "-"} '
          f'| 末 {lines[-1].split(",")[1] if lines else "-"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())