"""stockx/recommend_pool.py — 推荐股票池：生成 / 落库 / 按日期与按股票查询

【01 模块定位】
  层归属：应用层（与 `three_logic_screen.py` 同级），只消费数据层与既有选股判定，不改任何行情数据。
  上游依赖：`stockx.db`（唯一连接入口）、`three_logic_screen`（三套逻辑与价位方案，判定只此一份）。
  下游引用：`dashboard.py`（Web Dashboard 的只读数据源）、`tests/test_recommend_pool.py`。
  一句话原则：**推荐池只做「记录与查询」，选股判定与价位计算一律复用 `three_logic_screen.py`，不在此重复实现。**

【02 作用与目的】
  把「某日按某条逻辑推荐了哪些股票、价位方案是什么、估值质量如何」沉淀成一张可追溯的表，
  解决三个问题：
    1. 按推荐日期查：某天推荐了哪些股票、各自属于哪条选股逻辑；
    2. 按股票查：某只股票历史上在哪些日期被推荐过、当时的逻辑与价位；
    3. 供 Web Dashboard 展示与下钻（K 线 / 资金流 / 价格预判）。

【03 输入 / 输出】
  CLI：`python -m stockx.recommend_pool [--date YYYY-MM-DD] [--top N] [--apply]`
  默认 dry-run 只打印；`--apply` 才写入 `recommend_pool` 表。
  查询函数：`list_dates` / `query_by_date` / `query_by_symbol`，均返回 `pandas.DataFrame`。

【04 关键口径】
  - 推荐日 `rec_date` 取 `bars_1d` 最后一个交易日（可用 `--date` 覆盖），不做插值、不补零；
  - 价位五件套（买入区间 / 止损 / 目标1 / 目标2 / 盈亏比）直接取 `three_logic_screen` 的
    `price_plan_a/b/c` 结果，**禁止在本模块另算一套**；
  - `pe_pct` 为 0~100 百分数（源字段 `pe_pct3y` 是 0~1 小数，落库前 ×100）；
  - `div_yield` / `roe` 均为百分数；`total_shares` 单位为**亿股**（`valuation.total_mv` 亿元 ÷ 现价）；
  - `eps` 优先取 `financials` 最新一期（报告期不晚于推荐日），缺失时用 `close / pe_ttm` 兜底；
  - 主键 `(symbol, rec_date, logic_code)`：同一标的同一天可因多条逻辑各占一行。

【05 限制与已知缺陷】
  - 生成依赖 `three_logic_screen.build_features` 的全市场截面，耗时以十秒计，非实时行情；
  - B 逻辑依赖 `profit_forecast`（约 680 只有机构覆盖），无覆盖标的走「低估补偿」车道；
  - 止损是静态技术位，不含跳空保护；目标价隐含「估值回中枢」假设，业绩下修时失效；
  - 本模块不做回测，也不做收益跟踪（回测请走 M7 验证层）。

【06 维护指引】
  - 新增字段 → 同步 `stockx/m1_data/schemas.py` 的 `TABLE_RECOMMEND_POOL`、`SCHEMA.md`、
    `docs/architecture.md` 登记表与 `docs/CHANGELOG.md`；
  - 改选股阈值 → 只改 `three_logic_screen.py` 顶部常量区，本模块不复制阈值；
  - 运行：`python -m stockx.recommend_pool --apply`。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from stockx.db import TABLE_RECOMMEND_POOL, connect  # noqa: E402
from stockx.m1_data.schemas import TABLE_RECOMMEND_POOL as POOL_SCHEMA  # noqa: E402
from three_logic_screen import (  # noqa: E402
    SCREENS,
    base_universe,
    build_features,
    latest_trade_date,
    market_regime,
)

LOGIC_TEXT = {
    "A": (
        "A 深度价值：PE≤18、PE 三年分位≤35%、股息率≥3.5% 且近三年连续分红、ROE≥9%、"
        "负债率≤65%；120 日线附近分批建仓，赚估值修复的钱"
    ),
    "B": (
        "B 质量成长：ROE≥15%、毛利率≥25%、负债率≤55%、现金含量≥0.7、PE 分位≤60%；"
        "回踩 60 日线买入，赚业绩增长的钱"
    ),
    "C": (
        "C 短线突破：60 日新高 + 放量 + 主力净流入，流通市值 50~500 亿、当日涨幅 2.5%~9.5%；"
        "突破确认后 1~5 个交易日快进快出"
    ),
    "X": (
        "X Sequoia-X 技术动量：接近60日新高+成交额过亿+阳线真涨；"
        "或均线多头排列+放量；或60日涨幅为正+接近250日高点+估值不过贵；"
        "或接近250日高点+缩量。取四条条件并集，适合追踪强势趋势与突破机会。"
    ),
}

POOL_COLUMNS = [name for name, _ in POOL_SCHEMA.columns]


def ensure_table(conn) -> None:
    """幂等建表：按 schemas.py 的 TABLE_RECOMMEND_POOL 定义 CREATE TABLE IF NOT EXISTS。"""
    col_defs = [f"{name} {sql_type}" for name, sql_type in POOL_SCHEMA.columns]
    pk = ", ".join(POOL_SCHEMA.primary_key)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE_RECOMMEND_POOL} ("
        f"{', '.join(col_defs)}, PRIMARY KEY ({pk}))"
    )


def _clean(value):
    """把 NaN / NaT / numpy 标量转成可入 JSON / 入 SQL 的 Python 原生值。"""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return value


def build_rows(dt: str | None = None, top: int = 8) -> list[dict]:
    """生成推荐池行：按三套逻辑各取前 top 名，拼齐字段后返回 dict 列表。"""
    with connect(read_only=True) as conn:
        rec_date = dt or latest_trade_date(conn)
        features = build_features(conn, rec_date)
        universe = base_universe(features)
        ctx = market_regime(conn, rec_date)

        extra = conn.execute(
            f"""
            WITH f AS (
                SELECT symbol, eps, bps,
                       row_number() OVER (PARTITION BY symbol ORDER BY report_date DESC) rn
                FROM financials WHERE report_date <= DATE '{rec_date}'
            )
            SELECT symbol, eps, bps FROM f WHERE rn = 1
            """
        ).df()
        universe = universe.merge(extra, on="symbol", how="left")

    rows: list[dict] = []
    for code, (title, screen) in SCREENS.items():
        hits = screen(universe, ctx)
        if hits.empty:
            continue
        for _, r in hits.head(top).iterrows():
            close = _clean(r.get("close"))
            pe_ttm = _clean(r.get("pe_ttm"))
            eps = _clean(r.get("eps"))
            if eps is None and pe_ttm and pe_ttm > 0:
                eps = round(close / pe_ttm, 4) if close else None
            total_mv = _clean(r.get("total_mv"))
            total_shares = round(total_mv / close, 4) if total_mv and close else None
            rows.append(
                {
                    "symbol": str(r["symbol"]),
                    "rec_date": rec_date,
                    "logic_code": code,
                    "logic_text": LOGIC_TEXT[code],
                    "name": _clean(r.get("name")),
                    "price": close,
                    "entry_low": _clean(r.get("entry_low")),
                    "entry_high": _clean(r.get("entry_high")),
                    "stop_loss": _clean(r.get("stop")),
                    "target1": _clean(r.get("target")),
                    "target2": _clean(r.get("target2")),
                    "risk_reward": _clean(r.get("rr")),
                    "pe_ttm": pe_ttm,
                    "pe_pct": round(_clean(r.get("pe_pct3y")) * 100, 2)
                    if _clean(r.get("pe_pct3y")) is not None
                    else None,
                    "div_yield": _clean(r.get("div_yield")),
                    "roe": _clean(r.get("roe")),
                    "total_shares": total_shares,
                    "eps": eps,
                    "bps": _clean(r.get("bps")),
                    "score": _clean(r.get("score")),
                    "created_at": datetime.now(),
                }
            )
    return rows


def write_rows(conn, rows: list[dict]) -> int:
    """按主键 upsert 写入推荐池，返回写入行数；同键重跑覆盖当日结论。"""
    ensure_table(conn)
    if not rows:
        return 0
    df = pd.DataFrame(rows)[POOL_COLUMNS]
    conn.register("_pool_rows", df)
    cols = ", ".join(POOL_COLUMNS)
    updates = ", ".join(
        f"{c} = excluded.{c}" for c in POOL_COLUMNS if c not in POOL_SCHEMA.primary_key
    )
    conn.execute(
        f"INSERT INTO {TABLE_RECOMMEND_POOL} ({cols}) "
        f"SELECT {cols} FROM _pool_rows "
        f"ON CONFLICT ({', '.join(POOL_SCHEMA.primary_key)}) DO UPDATE SET {updates}"
    )
    conn.unregister("_pool_rows")
    return len(df)


def list_dates(conn, limit: int = 120) -> list[str]:
    """返回推荐池内出现过的推荐日期（倒序）。"""
    rows = conn.execute(
        f"SELECT DISTINCT rec_date FROM {TABLE_RECOMMEND_POOL} "
        f"ORDER BY rec_date DESC LIMIT ?",
        [limit],
    ).fetchall()
    return [str(r[0]) for r in rows]


def query_by_date(conn, rec_date: str | None = None) -> pd.DataFrame:
    """按推荐日期查询；不传日期时取池内最新一天。"""
    if rec_date is None:
        dates = list_dates(conn, limit=1)
        if not dates:
            return pd.DataFrame()
        rec_date = dates[0]
    return conn.execute(
        f"SELECT * FROM {TABLE_RECOMMEND_POOL} WHERE rec_date = ? "
        f"ORDER BY logic_code, score DESC",
        [rec_date],
    ).df()


def query_by_symbol(conn, symbol: str) -> pd.DataFrame:
    """按股票代码查询历史推荐记录（推荐日倒序）。"""
    return conn.execute(
        f"SELECT * FROM {TABLE_RECOMMEND_POOL} WHERE symbol = ? "
        f"ORDER BY rec_date DESC, logic_code",
        [symbol],
    ).df()


def recent_trade_dates(conn, n: int) -> list[str]:
    """取 bars_1d 最近 n 个交易日（升序返回，便于按时间顺序生成）。"""
    rows = conn.execute(
        "SELECT DISTINCT date FROM bars_1d ORDER BY date DESC LIMIT ?", [n]
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


def _print_rows(rows: list[dict]) -> None:
    if not rows:
        print("无命中标的。")
        return
    show = [
        "rec_date", "logic_code", "symbol", "name", "price", "entry_low", "entry_high",
        "stop_loss", "target1", "target2", "risk_reward", "pe_ttm", "pe_pct",
        "div_yield", "roe", "total_shares", "eps", "bps",
    ]
    df = pd.DataFrame(rows)[show]
    with pd.option_context("display.max_rows", None, "display.width", 220,
                           "display.max_columns", None):
        print(df.to_string(index=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="生成并写入推荐股票池（recommend_pool）")
    parser.add_argument("--date", help="推荐日 YYYY-MM-DD，缺省取 bars_1d 最新交易日")
    parser.add_argument("--days", type=int, default=1, help="回补最近 N 个交易日（默认 1）")
    parser.add_argument("--top", type=int, default=8, help="每条逻辑保留前 N 名（默认 8）")
    parser.add_argument("--apply", action="store_true", help="写入 DuckDB；缺省只打印")
    args = parser.parse_args()

    if args.days > 1:
        with connect(read_only=True) as conn:
            dates = recent_trade_dates(conn, args.days)
    else:
        dates = [args.date]

    total = 0
    for dt in dates:
        rows = build_rows(dt=dt, top=args.top)
        _print_rows(rows)
        total += len(rows)
        if args.apply and rows:
            with connect() as conn:
                written = write_rows(conn, rows)
            print(f"[APPLY] {rows[0]['rec_date']} 写入 {written} 行")

    if args.apply:
        print(f"\n[APPLY] 完成：{len(dates)} 个推荐日，共 {total} 行 -> {TABLE_RECOMMEND_POOL}")
    else:
        print(f"\n[DRY-RUN] 共 {total} 行，未写库；加 --apply 落库。")


if __name__ == "__main__":
    main()