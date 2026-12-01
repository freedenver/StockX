"""tests/test_recommend_pool.py — 推荐股票池的表结构、写入幂等与查询口径回归测试

【01 模块定位】
  层归属：验证域 · 应用层 `stockx/recommend_pool.py`。
  上游依赖：`pytest`、`duckdb`（临时库）、`stockx.db`（真实库冒烟）。
  下游引用：被 `pytest tests/` 收集；改动推荐池字段或主键时以此文件为门禁。
  一句话原则：**字段可以增删，但「主键三元组、价格不变式、PE 分位 0~100 口径」不允许被破坏。**

【02 作用与目的】
  1. 结构层：表已登记在 `AUX_SCHEMAS`，主键为 `(symbol, rec_date, logic_code)`，
     用户要求的 18 个业务字段一个不少；
  2. 行为层：建表幂等、同主键重跑覆盖（不产生重复行）、同标的同日多逻辑并存、
     空输入返回 0；
  3. 口径层：`query_by_date` 缺省取最新日、`query_by_symbol` 按日期倒序、
     真实库内价格不变式与 PE 分位区间成立。

【03 输入 / 输出】
  输入：`tmp_path` 下的临时 DuckDB；真实库 `data/db/stockx.duckdb`（不存在则 skip）。
  输出：断言结果。

【04 关键口径】
  - `pe_pct` 落库为 0~100 百分数（源字段 `pe_pct3y` 是 0~1 小数）；
  - `total_shares` 单位亿股 = `total_mv(亿元) ÷ 现价`；
  - `div_yield` / `roe` 为百分数；
  - 价格不变式：`stop_loss < entry_low <= entry_high < target1`，且 `target2 > entry_high`
    （`target2` 在三条逻辑里是「次目标」，不保证高于 `target1`，故不断言两者大小）。

【05 限制与已知缺陷】
  - 真实库冒烟依赖已生成的推荐池；池为空时 skip 而非失败（生成属人工触发）；
  - 不覆盖 `build_rows` 的全市场筛选（耗时以十秒计），其判定由
    `test_three_logic_screen.py` 负责。

【06 维护指引】
  - 改字段：先改 `schemas.TABLE_RECOMMEND_POOL`，再同步本文件 `REQUIRED_FIELDS`；
  - 运行：`python -m pytest tests/test_recommend_pool.py -q`。
"""
from __future__ import annotations

import pandas as pd
import pytest

from stockx.db import DB_PATH, TABLE_RECOMMEND_POOL, connect
from stockx.m1_data.schemas import AUX_SCHEMAS, TABLE_RECOMMEND_POOL as POOL_SCHEMA
from stockx.recommend_pool import (
    POOL_COLUMNS,
    ensure_table,
    list_dates,
    query_by_date,
    query_by_symbol,
    write_rows,
)

REQUIRED_FIELDS = {
    "rec_date", "logic_code", "logic_text", "name", "price",
    "entry_low", "entry_high", "stop_loss", "target1", "target2", "risk_reward",
    "pe_ttm", "pe_pct", "div_yield", "roe", "total_shares", "eps", "bps",
    "symbol",
}


def _row(symbol="600000", rec_date="2026-11-16", logic_code="A", price=10.0) -> dict:
    """构造一条满足全部列定义的推荐行，供临时库写入测试使用。"""
    base = {name: None for name in POOL_COLUMNS}
    base.update({
        "symbol": symbol,
        "rec_date": rec_date,
        "logic_code": logic_code,
        "logic_text": "测试逻辑",
        "name": "测试标的",
        "price": price,
        "entry_low": price * 0.97,
        "entry_high": price * 1.01,
        "stop_loss": price * 0.92,
        "target1": price * 1.15,
        "target2": price * 1.25,
        "risk_reward": 2.0,
        "pe_ttm": 12.0,
        "pe_pct": 20.0,
        "div_yield": 4.0,
        "roe": 12.0,
        "total_shares": 10.0,
        "eps": 0.8,
        "bps": 8.0,
        "score": 70.0,
        "created_at": pd.Timestamp("2026-11-16 18:00:00"),
    })
    return base


@pytest.fixture()
def tmp_conn(tmp_path):
    import duckdb

    conn = duckdb.connect(str(tmp_path / "pool.duckdb"))
    try:
        yield conn
    finally:
        conn.close()


# ============================================================================
# 1 · 表结构登记
# ============================================================================

def test_schema_registered_in_aux_schemas():
    assert POOL_SCHEMA in AUX_SCHEMAS
    assert POOL_SCHEMA.name == TABLE_RECOMMEND_POOL


def test_primary_key_is_symbol_date_logic():
    assert POOL_SCHEMA.primary_key == ("symbol", "rec_date", "logic_code")


def test_required_business_fields_present():
    names = {name for name, _ in POOL_SCHEMA.columns}
    assert REQUIRED_FIELDS <= names


def test_pool_columns_follow_schema_order():
    assert POOL_COLUMNS == [name for name, _ in POOL_SCHEMA.columns]


# ============================================================================
# 2 · 建表与写入行为
# ============================================================================

def test_ensure_table_is_idempotent(tmp_conn):
    ensure_table(tmp_conn)
    ensure_table(tmp_conn)
    cols = [r[0] for r in tmp_conn.execute(
        f"SELECT column_name FROM information_schema.columns "
        f"WHERE table_name = '{TABLE_RECOMMEND_POOL}'"
    ).fetchall()]
    assert cols == POOL_COLUMNS


def test_write_empty_rows_returns_zero(tmp_conn):
    assert write_rows(tmp_conn, []) == 0


def test_upsert_same_key_overwrites(tmp_conn):
    assert write_rows(tmp_conn, [_row(price=10.0)]) == 1
    assert write_rows(tmp_conn, [_row(price=11.0)]) == 1
    rows = tmp_conn.execute(
        f"SELECT count(*), max(price) FROM {TABLE_RECOMMEND_POOL}"
    ).fetchall()[0]
    assert rows[0] == 1
    assert rows[1] == pytest.approx(11.0)


def test_same_symbol_same_date_two_logics_coexist(tmp_conn):
    write_rows(tmp_conn, [_row(logic_code="A"), _row(logic_code="B")])
    n = tmp_conn.execute(
        f"SELECT count(*) FROM {TABLE_RECOMMEND_POOL} WHERE symbol = '600000'"
    ).fetchall()[0][0]
    assert n == 2


# ============================================================================
# 3 · 查询口径
# ============================================================================

def test_query_by_date_defaults_to_latest(tmp_conn):
    write_rows(tmp_conn, [_row(rec_date="2026-11-13"), _row(rec_date="2026-11-16")])
    df = query_by_date(tmp_conn)
    assert len(df) == 1
    assert pd.Timestamp(df.iloc[0]["rec_date"]).strftime("%Y-%m-%d") == "2026-11-16"


def test_query_by_symbol_is_date_desc(tmp_conn):
    write_rows(tmp_conn, [
        _row(rec_date="2026-11-13"), _row(rec_date="2026-11-16"),
        _row(rec_date="2026-11-17", logic_code="B"),
    ])
    df = query_by_symbol(tmp_conn, "600000")
    assert list(df["rec_date"].astype(str)) == ["2026-11-17", "2026-11-16", "2026-11-13"]


# ============================================================================
# 4 · 真实库冒烟
# ============================================================================

@pytest.mark.skipif(not DB_PATH.exists(), reason="DuckDB 库不存在")
def test_real_pool_price_and_valuation_invariants():
    with connect(read_only=True) as conn:
        dates = list_dates(conn, limit=5)
        if not dates:
            pytest.skip("推荐池尚未生成（python -m stockx.recommend_pool --apply）")
        df = query_by_date(conn, dates[0])
        if df.empty:
            pytest.skip("最新推荐日无记录")

    assert (df["stop_loss"] < df["entry_low"]).all()
    assert (df["entry_low"] <= df["entry_high"]).all()
    assert (df["entry_high"] < df["target1"]).all()
    assert (df["entry_high"] < df["target2"]).all()
    assert df["pe_pct"].dropna().between(0, 100).all()
    assert df["total_shares"].dropna().gt(0).all()
    assert df["symbol"].astype(str).str.len().eq(6).all()


@pytest.mark.skipif(not DB_PATH.exists(), reason="DuckDB 库不存在")
def test_real_pool_symbol_history_visible():
    with connect(read_only=True) as conn:
        dates = list_dates(conn, limit=1)
        if not dates:
            pytest.skip("推荐池尚未生成")
        df = query_by_date(conn, dates[0])
        symbol = str(df.iloc[0]["symbol"])
        hist = query_by_symbol(conn, symbol)
    assert not hist.empty
    assert dates[0] in set(hist["rec_date"].astype(str))