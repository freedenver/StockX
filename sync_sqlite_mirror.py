"""sync_sqlite_mirror.py — DuckDB → SQLite 双写一致性检查与补齐（过渡期工具）

【01 模块定位】
  层归属：运维工具 / 数据一致性层（CLI 入口）。
  上游依赖：`stockx/db.py`（`DB_PATH` / `SQLITE_PATH` / `get_connection`）、
           `stockx/sqlite_mirror.py`（`catch_up` / `parity_report` 两个原子能力）。
  下游引用：`sync_all.py`（流水线第 7 步「SQLite 双写校验」）。

【02 作用与目的】
  过渡期（SQLite `stockx_v3.db` 与 DuckDB `stockx.duckdb` 并行维护）专用：
  比对两库各表的「行数 + 最新日期」，不一致的表按 DuckDB 侧数据补齐 SQLite。

  为什么需要：v3 老链路读 SQLite、M1–M8 新链路写 DuckDB，
  若双写漏掉某天，老链路会静默使用旧数据（无任何报错）。
  本工具把「不一致」显式暴露成报告，并提供幂等补齐。

  补齐逻辑见 `stockx/sqlite_mirror.py::catch_up`：
  以 SQLite 各表 `MAX(date)` 为起点，把 DuckDB 中该日期及之后的行
  `INSERT OR REPLACE` 重放到 SQLite，**幂等可重复执行**。
  无日期列的全量快照表（`stock_snapshot`）整表重放，一致性改比行数。

  方向铁律：**DuckDB 是主库**，本工具只读 DuckDB、只写 SQLite，
  方向永远是 DuckDB → SQLite，**禁止**反向。

【03 输入 / 输出】
  CLI 参数：
    `--report-only`：只看报告，不写 SQLite；
    `--tables`：逗号分隔的 DuckDB 表名（默认全部）；
    `--since`：补齐起点 `YYYY-MM-DD`（默认按 SQLite 各表 `MAX(date)`）。
  输出：控制台报告（每表 行数 / 最新日期 / OK|DIFF）+ 补齐统计。
  退出码：0（一致或补齐成功）；见 05 节关于「补齐失败仍返回 0」的缺陷。

【04 关键口径】
  - **一致性判据只看 `duck_max == sqlite_max`**（最新日期相等即视为 OK），
    **不比行数**：历史行数差异（如 SQLite 曾截断）不会报警（见 05 节）；
  - **`--report-only` 严格只读**：命中该分支即 `return 0`，不触碰 SQLite；
  - **`tables=None` 表示全表**：由 `parity_report` / `catch_up` 内部展开；
  - **`since` 优先级**：显式传参 > SQLite `MAX(date)` 推断；
  - 连接经 `get_connection()`（PRM 20-10）。

【05 限制与已知缺陷】
  - **已修复（2026-11-18）**：`stock_snapshot` / `lockup_expiry` / `profit_forecast` /
    `holder_number` 四张表曾在 `DATE_COLUMN_MAP` 登记不存在的 `'date'` 列，
    `catch_up` 拼 SQL 触发 DuckDB Binder Error 并被 `except` 吞掉，
    四表 SQLite 镜像长期缺补且无告警。现改为「先 `DESCRIBE` 验列、再拼 SQL」，
    并把 `stock_snapshot`（无日期列）归入 `FULL_REPLAY_TABLES` 整表重放。
  - **`--since` 只影响补齐，不影响报告**：报告永远是全表当前状态，
    容易误读为「指定日期后的差异」。
  - **判据偏弱（严重）**：只比最新日期，不比行数 / 不比主键集合 ——
    「最新日期相同但中间缺 300 天」会显示 OK，是最典型的漏检场景。
  - **补齐失败不报错**：`catch_up` 返回的 `stats` 只有「写入行数」，
    若某表重放异常被内部吞掉，本工具仍打印成功并返回 0。
  - **无 `--dry-run` 预览**：只能「报告」或「直接写」，没有「只算不写」的中间态
    （`--report-only` 不计算补齐量）。
  - **输出宽度依赖终端**：表头 `:24s` / `:12s` 固定宽度，表名超 24 字符会错位。
  - **`conn` 未在异常路径关闭**：`try/finally` 缺失（见文件尾部）。

【06 维护指引】
  - 若要把本工具升级为门禁 → 加「行数一致性」判据与 `return 1`，
    并在 `sync_all.py` 中把非零返回视为流水线失败。
  - 新增需要镜像的表 → 在 `stockx/sqlite_mirror.py` 的表清单里登记，
    本工具无需改动（自动全表扫描）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stockx.db import DB_PATH, SQLITE_PATH, get_connection
from stockx.sqlite_mirror import catch_up, parity_report


def _same(r: dict) -> bool:
    """一致性判据：有日期列的表比最新日期；全量快照表（无日期列）比行数。"""
    if r.get('compare') == 'rows':
        return r['duck_rows'] == r['sqlite_rows']
    return r['duck_max'] == r['sqlite_max']


def main():
    parser = argparse.ArgumentParser(description='DuckDB → SQLite 双写一致性检查/补齐')
    parser.add_argument('--report-only', action='store_true', help='只打印报告，不写 SQLite')
    parser.add_argument('--tables', help='逗号分隔的 DuckDB 表名，默认全部')
    parser.add_argument('--since', help='补齐起点日期 YYYY-MM-DD，默认按 SQLite MAX(date)')
    args = parser.parse_args()

    tables = [t.strip() for t in args.tables.split(',')] if args.tables else None

    print('=== 双写一致性报告 ===')
    print(f'DuckDB : {DB_PATH}')
    print(f'SQLite : {SQLITE_PATH}')

    # 本工具对 DuckDB 只读（只写 SQLite），按 PRM 20-10 以只读模式打开，
    # 避免与其他写进程争抢 DuckDB 的独占写锁。
    conn = get_connection(read_only=True)
    try:
        report = parity_report(conn, tables)
        print(f'\n{"表":24s} {"DuckDB行数":>12s} {"最新":>11s} {"SQLite行数":>12s} {"最新":>11s} 状态')
        diffs = []
        for r in report:
            same = _same(r)
            status = 'OK' if same else 'DIFF'
            if not same:
                diffs.append(r['table'])
            print(f"{r['table']:24s} {r['duck_rows']:>12,} {r['duck_max']:>11s} "
                  f"{r['sqlite_rows']:>12,} {r['sqlite_max']:>11s} {status}")

        if args.report_only:
            print(f'\n不一致表: {diffs if diffs else "无"}')
            return 0

        print('\n=== 补齐缺口 (DuckDB → SQLite) ===')
        stats = catch_up(conn, tables, since=args.since)
        for table, n in stats.items():
            if n:
                print(f'  {table:24s} +{n:,} rows')

        print('\n=== 补齐后复查 ===')
        after = parity_report(conn, tables)
        still = [r['table'] for r in after if not _same(r)]
        for r in after:
            mark = 'OK' if _same(r) else 'DIFF'
            print(f"  {r['table']:24s} duck={r['duck_rows']:>10,} ({r['duck_max']}) "
                  f"sqlite={r['sqlite_rows']:>10,} ({r['sqlite_max']}) {mark}")
        print(f'\n仍不一致: {still if still else "无"}')
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(main())