"""scripts/backfill_list_date.py — securities.list_date 上市日期回填链路

【01 模块定位】
  层归属：M1 数据层 · 主数据回填链路（外部上市日缓存 → DuckDB `securities`）。
  上游依赖：`data/ipo_list.json`（`fetch_ipo_list.py` 落盘的 baostock `stock_basic` 缓存）、
           `stockx/db.py`（唯一连接入口，PRM 20-10）。
  下游引用：`stockx.m1_data.storage.DuckDBStorage.read_securities(as_of=...)` 与
           依赖它的全部 M2 哲学家筛选器（Graham / Buffett-Munger / Fisher / Lynch / Dalio）。
  一句话原则：**本模块只补 `list_date` 一个字段，不新建表、不改表结构、不动其它列。**

【02 作用与目的】
  修复结构性数据缺口：`securities.list_date` 全表 NULL（5,715 行）导致
  `read_securities(as_of=date)` 的 `list_date <= as_of` 条件恒不成立，历史截面恒为空集，
  进而使 8 个哲学家筛选器全部返回空池。

  数据源口径：
    - `data/ipo_list.json` 由 `fetch_ipo_list.py` 从 baostock `query_stock_basic` 落盘，
      字段 `['code','code_name','ipoDate','outDate','type','status']`；
    - 仅取 `type == '1'`（股票，排除指数 type=2 / 概念 type=4,5）；
    - `code` 形如 `sh.600000` / `sz.000001`，取末段 6 位与 `securities.symbol` 对齐。

【03 输入 / 输出】
  输入：`--source`（缺省 `data/ipo_list.json`）、`--apply`（缺省 dry-run）。
  输出：控制台覆盖率报告；`--apply` 时执行 `UPDATE securities SET list_date = ...`。

【04 关键口径】
  - **只补空值**：`WHERE securities.list_date IS NULL`，已有值一律不覆盖（幂等，可反复执行）。
  - **不碰 `updated_at`**：本链路是历史字段回填，不是当日行情同步；改写 `updated_at`
    会让 M8 新鲜度监控误判其它字段也是新的。
  - **范围外标的如实报告**：北交所（`market='BJ'`，920xxx 号段）与 `market='A'`（三板退市）
    不在 baostock 缓存覆盖内，也不在 `read_securities` 的沪深口径内，此处不补、只统计。
  - **不做 delist_date 回填**：`ipo_list.json` 的 `outDate` 目前对存活标的为空，
    且 `status=0` 的 138 行全部是 `market='A'`（已被 `read_securities` 排除），无收益。

【05 限制与已知缺陷】
  - **依赖本地缓存新鲜度**：`ipo_list.json` 不刷新则新上市标的仍为 NULL，
    需先跑 `python fetch_ipo_list.py`。
  - **不校验 name 一致性**：仅按代码对齐，代码复用（退市后号段重发）场景可能错配，
    A 股 6 位号段不复用，风险极低但未做防御。
  - **不做事务回滚**：单条 UPDATE 语句原子执行；中途失败不会留下半张表的状态。

【06 维护指引】
  - 上市日数据源变更 → 只改 `_load_ipo_dates()` 的解析逻辑。
  - 回填范围变更 → 只改 `MARKET_IN_SCOPE`。
  - 运行：先 dry-run 核对覆盖率，再 `--apply`。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stockx.db import get_connection

DEFAULT_SOURCE = Path("data/ipo_list.json")
MARKET_IN_SCOPE = ("SH", "SZ")     # read_securities 的沪深口径；BJ/A 不在覆盖内
IPO_TYPE_STOCK = "1"               # baostock type: 1=股票 2=指数 4/5=概念板块


def _load_ipo_dates(source: Path) -> dict[str, str]:
    """从 ipo_list.json 提取 {6 位代码: YYYY-MM-DD}，仅股票类型。"""
    payload = json.loads(source.read_text(encoding="utf-8"))
    fields = payload["fields"]
    idx_code = fields.index("code")
    idx_date = fields.index("ipoDate")
    idx_type = fields.index("type")

    dates: dict[str, str] = {}
    for row in payload["rows"]:
        if row[idx_type] != IPO_TYPE_STOCK:
            continue
        raw_date = (row[idx_date] or "").strip()
        if not raw_date:
            continue
        symbol = row[idx_code].split(".")[-1]
        if len(symbol) != 6 or not symbol.isdigit():
            continue
        dates[symbol] = raw_date
    return dates


def backfill(source: Path, apply: bool) -> int:
    """执行回填，返回退出码（0=成功）。"""
    if not source.exists():
        print(f"数据源不存在：{source}（先跑 python fetch_ipo_list.py）")
        return 2

    ipo = _load_ipo_dates(source)
    print(f"数据源 {source}｜股票类型上市日 {len(ipo)} 条")

    conn = get_connection()
    try:
        total = conn.execute("SELECT COUNT(*) FROM securities").fetchone()[0]
        null_n = conn.execute(
            "SELECT COUNT(*) FROM securities WHERE list_date IS NULL"
        ).fetchone()[0]
        print(f"securities 共 {total} 行｜list_date 为空 {null_n} 行")

        rows = conn.execute(
            "SELECT symbol, market, list_date FROM securities"
        ).fetchall()

        in_scope = [r for r in rows if r[1] in MARKET_IN_SCOPE]
        out_scope = [r for r in rows if r[1] not in MARKET_IN_SCOPE]

        fillable = [(r[0], ipo[r[0]]) for r in in_scope if r[0] in ipo]
        already = [r for r in in_scope if r[0] not in ipo and r[2] is not None]
        unfillable = [r for r in in_scope if r[0] not in ipo and r[2] is None]

        print(f"沪深在范围内 {len(in_scope)} 行")
        print(f"  可回填 {len(fillable)} 行｜已有值且源未覆盖 {len(already)} 行｜"
              f"源未覆盖且为空 {len(unfillable)} 行")
        print(f"范围外（BJ/A）{len(out_scope)} 行，不补（不在 read_securities 口径内）")
        if unfillable:
            print(f"  源未覆盖样例：{unfillable[:5]}")

        if not apply:
            print("\n[dry-run] 未写库。加 --apply 执行回填。")
            return 0

        if not fillable:
            print("\n无可回填行，跳过写库。")
            return 0

        conn.execute("CREATE OR REPLACE TEMP TABLE _tmp_ipo (symbol VARCHAR, list_date DATE)")
        conn.executemany(
            "INSERT INTO _tmp_ipo VALUES (?, CAST(? AS DATE))", fillable
        )
        updated = conn.execute(
            """
            UPDATE securities SET list_date = i.list_date
            FROM _tmp_ipo i
            WHERE securities.symbol = i.symbol
              AND securities.list_date IS NULL
            """
        ).fetchone()
        conn.execute("DROP TABLE IF EXISTS _tmp_ipo")

        remain = conn.execute(
            "SELECT COUNT(*) FROM securities "
            "WHERE list_date IS NULL AND market IN ('SH','SZ')"
        ).fetchone()[0]
        print(f"\n已回填 {len(fillable)} 行｜沪深仍为空 {remain} 行")
        return 0 if remain == 0 else 1
    finally:
        conn.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="securities.list_date 上市日期回填")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE), help="ipo_list.json 路径")
    ap.add_argument("--apply", action="store_true", help="实际写库（缺省 dry-run）")
    args = ap.parse_args()
    raise SystemExit(backfill(Path(args.source), args.apply))


if __name__ == "__main__":
    main()