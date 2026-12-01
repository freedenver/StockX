"""fix_bse_scope.py — 关闭北交所口径缺口（默认 dry-run，`--apply` 才落库）

【01 模块定位】
  层归属：M1 数据层的**元数据一次性修复**工具（改 `securities` 表 + 镜像 `stock_info`）。
  上游依赖：`data/db/stockx.duckdb` 的 `securities` / `bars_1d`、
           `data/db/stockx_v3.db` 的 `stock_info`（SQLite 镜像）。
  下游引用：`stockx/m1_data` 的 `read_securities`（universe 读取口径）；
           修复后全项目的北交所过滤由「代码前缀判断」变为「market 字段判断」。

【02 作用与目的】
  修复两类北交所口径缺口：
    1. **138 只失效老代码**（`832/835/873/874` 开头、无名称）：
       标记 `delist_date = 该股末条行情日`、`status = 0`
       —— 让它们退出 universe，但保留历史行情可追溯；
    2. **351 只 `920xxx`**：`market` 纠正为 `BJ`
       —— 由 `read_securities` 的市场过滤（只取 `SH/SZ`）自然排除，
       `status` 保持 1（这些是**在交易的北交所股票**，不是退市）。

  为什么必须修：
    此前 universe 靠「代码前缀黑名单」排除北交所（`NOT LIKE '4%'/'8%'/'92%'`），
    属于**散落在各脚本的硬编码**；修 `market` 字段后口径收敛到数据层一处，
    符合 SSM 25-60 / PRM 20-40 的「唯一实现」原则。

  **默认 dry-run**：不带 `--apply` 只打印现状与影响面，不写任何库。

【03 输入 / 输出】
  CLI：`[--apply]`
  输出：控制台分段报告（末条行情日分布 / 920 现状 / universe 前后对比）
       + `--apply` 时写 DuckDB `securities` 与 SQLite `stock_info`。
  退出码：dry-run 恒 0；`--apply` 时若「无末条行情日」返回 1。

【04 关键口径】
  - **`OLD = SUBSTR(symbol,1,3) IN ('832','835','873','874')`**：失效老代码前缀；
  - **`NEW = SUBSTR(symbol,1,3)='920'`**：新北交所代码前缀；
  - **`delist_date = 自身末条行情日`**：不是统一填一个日期，
    而是**逐只**用 `MAX(date)` —— 退市日各不相同，统一填会造成时间口径错误；
  - **`AND delist_date IS NULL`**：只更新尚未标记过的行（幂等，不覆盖已有值）；
  - **`status = 0`** 只针对失效老代码；`920xxx` **不改 status**（仍在交易）；
  - **`updated_at = CURRENT_DATE`**：两处更新都打时间戳；
  - **SQLite 侧 `delist_date=''` 也视为空**（`OR delist_date=''`）：
    SQLite 旧表的空值是空串而非 NULL，与 DuckDB 语义不同；
  - **`as_of=2026-11-02` 的计数恒为 0**：`list_date` 全表为 NULL，
    该路径无法生效（脚本自己打印了这条说明）。

【05 限制与已知缺陷】
  - **日期硬编码 `'2026-11-02'`**：as_of 对比口径写死在 SQL 里，
    跨日复用会得出错误对比（应改为 CLI 参数或取 `MAX(date)`）；
  - **直接 `import duckdb` + 直接 `sqlite3.connect`（严重，违反 PRM 20-10）**：
    应分别经 `stockx.db.get_connection` 与 `stockx.sqlite_mirror`；
  - **SQL 用 f-string 拼 `symbol` 与 `last_date`**：值来自库内（可信）故无注入风险，
    但属坏习惯，且 `UPDATE` 逐只执行 138 次（未批量）；
  - **DuckDB 与 SQLite 双写无事务/无回滚**：DuckDB 写成功、SQLite 写失败时
    两库不一致，脚本不检测也不报错；
  - **`--apply` 无二次确认**：直接改生产元数据（虽幂等，但误用会污染 `securities`）；
  - **`market='BJ'` 的判定依赖 `920` 前缀**：若未来北交所扩容到其他号段，
    需同步改 `NEW`；
  - **`print` 的 `← list_date 全表为 NULL` 是已知结论**，
    说明 `read_securities` 的 as_of 分支实际不可用（**潜在口径缺口**，见 06 节）。

【06 维护指引】
  - **必修**：改经 `stockx.db` 与 `stockx.sqlite_mirror`（去掉裸驱动）。
  - **必修**：`'2026-11-02'` 改为参数化（或取 `MAX(date)`）。
  - **建议**：`list_date` 为 NULL 是更上游的数据缺口，
    需补 `sync_securities` 的上市日期字段，否则 as_of 路径永久失效。
  - 本工具属**一次性修复**，修复完成后保留作审计留痕，不应重复执行。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

import duckdb

DB = BASE / 'data' / 'db' / 'stockx.duckdb'
SQLITE_DB = BASE / 'data' / 'db' / 'stockx_v3.db'
OLD = "SUBSTR(symbol,1,3) IN ('832','835','873','874')"
NEW = "SUBSTR(symbol,1,3)='920'"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()

    conn = duckdb.connect(str(DB), read_only=not args.apply)

    print('=== 老代码末条行情日 ===')
    rows = conn.execute(
        f"SELECT b.symbol, MAX(b.date) AS last_date, COUNT(*) AS n "
        f"FROM bars_1d b JOIN securities s ON s.symbol=b.symbol "
        f"WHERE SUBSTR(b.symbol,1,3) IN ('832','835','873','874') GROUP BY 1 ORDER BY 2"
    ).fetchall()
    if rows:
        print(f'  覆盖 {len(rows)} 只 | 最早末日 {min(r[1] for r in rows)} | 最晚末日 {max(r[1] for r in rows)}')
        print('  末日分布:')
        from collections import Counter
        for d, c in sorted(Counter(str(r[1]) for r in rows).items()):
            print(f'    {d}: {c} 只')

    print('\n=== 920xxx 现状 ===')
    for r in conn.execute(
        f"SELECT market, status, COUNT(*) FROM securities WHERE {NEW} GROUP BY 1,2 ORDER BY 1,2"
    ).fetchall():
        print(f'  market={r[0]} status={r[1]} → {r[2]} 只')

    print('\n=== 当前 universe（read_securities 新口径：沪深）===')
    n_all = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE status=1 AND market IN ('SH','SZ')"
    ).fetchone()[0]
    n_asof = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE market IN ('SH','SZ') AND list_date IS NOT NULL "
        "AND list_date<='2026-11-02' AND (delist_date IS NULL OR delist_date>'2026-11-02')"
    ).fetchone()[0]
    print(f'  无 as_of（status=1）: {n_all} 只')
    print(f'  as_of=2026-11-02    : {n_asof} 只  ← list_date 全表为 NULL，该路径恒为 0（见下方说明）')

    if not args.apply:
        print('\n[dry-run] 未落库。加 --apply 执行。')
        conn.close()
        return 0

    if not rows:
        print('  无末条行情日，中止')
        conn.close()
        return 1

    print('\n=== 执行更新（逐只 delist_date = 自身末条行情日）===')
    c1 = 0
    for sym, last_date, _n in rows:
        c1 += conn.execute(
            f"UPDATE securities SET delist_date=CAST('{last_date}' AS DATE), status=0, "
            f"updated_at=CURRENT_DATE WHERE symbol='{sym}' AND delist_date IS NULL"
        ).rowcount
    print(f'  老代码标记 delist_date: {c1} 行')

    c2 = conn.execute(
        f"UPDATE securities SET market='BJ', updated_at=CURRENT_DATE WHERE {NEW}"
    ).rowcount
    print(f'  920xxx 纠正 market=BJ: {c2} 行（status 保持 1，由 read_securities 的市场过滤排除）')

    print('\n=== 更新后 ===')
    n_all2 = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE status=1 AND market IN ('SH','SZ')"
    ).fetchone()[0]
    n_asof2 = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE market IN ('SH','SZ') AND list_date IS NOT NULL "
        "AND list_date<='2026-11-02' AND (delist_date IS NULL OR delist_date>'2026-11-02')"
    ).fetchone()[0]
    print(f'  无 as_of（status=1，沪深）: {n_all} → {n_all2}  (-{n_all-n_all2})')
    print(f'  as_of=2026-11-02          : {n_asof} → {n_asof2}')
    n_del = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE delist_date IS NOT NULL").fetchone()[0]
    n_bj = conn.execute(
        "SELECT COUNT(*) FROM securities WHERE market='BJ'").fetchone()[0]
    print(f'  带 delist_date 行数 : {n_del}')
    print(f'  market=BJ 行数      : {n_bj}')
    conn.close()

    print('\n=== 同步 SQLite 镜像 stock_info ===')
    import sqlite3
    sq = sqlite3.connect(str(SQLITE_DB), timeout=60)
    s1 = 0
    for sym, last_date, _n in rows:
        cur = sq.execute(
            "UPDATE stock_info SET delist_date=? WHERE code=? AND (delist_date IS NULL OR delist_date='')",
            (str(last_date)[:10], sym))
        s1 += cur.rowcount
    sq.execute("UPDATE stock_info SET market='BJ' WHERE substr(code,1,3)='920'")
    sq.commit()
    print(f'  老代码 delist_date: {s1} 行')
    n_bj2 = sq.execute("SELECT COUNT(*) FROM stock_info WHERE market='BJ'").fetchone()[0]
    print(f'  920xxx market=BJ : {n_bj2} 行')
    sq.close()

    return 0


if __name__ == '__main__':
    sys.exit(main())