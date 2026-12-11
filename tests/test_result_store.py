"""tests/test_result_store.py — 结果落库（uzi_review / stock_recommend_v2）回归测试

【01 模块定位】
  层归属：验证域 · 应用层 `stockx/result_store.py`。
  上游依赖：`pytest`、`duckdb`（临时库）、`stockx.db`（真实库冒烟）。
  下游引用：被 `pytest tests/` 收集；改动结果表字段或主键时以此文件为门禁。
  一句话原则：**落库只做形状翻译，主键幂等、嵌套明细不丢、两套体系不合表。**

【02 作用与目的】
  1. 结构层：两张表登记在 `AUX_SCHEMAS`，主键分别为 `(symbol, rec_date)` / `(symbol, rank_date)`，
     列顺序与 `schemas.py` 一致；
  2. 翻译层：`uzi_rows_from_payload` 正确映射票型 / 动作票 / JSON 明细、跳过失败标的；
     `v2_rows_from_df` 把股票代码统一补齐为 6 位字符串；
  3. 行为层：建表幂等、同主键重跑覆盖不重复、空输入返回 0、缺省取最新日；
  4. 冒烟层：真实库若已落库，校验行数与主键唯一。

【03 输入 / 输出】
  输入：`tmp_path` 下的临时 DuckDB；真实库 `data/db/stockx.duckdb`（表缺失则 skip）。
  输出：断言结果。

【04 关键口径】
  - 共识分 `uzi_consensus` 原样搬运，**不做任何缩放或加权**；
  - 字符串型指标（`pe_quantile` / `roe` / `rsi` 等）保留源展示串，不强行转数值；
  - `uzi_mark` / `uzi_dir_mark` 空值落库为 `''` 而非 NULL，便于 SQL 直接判空串；
  - 嵌套结构（`checks` / `school_scores` / `top_*` / `model_invalid_flags`）以 JSON 文本入库，
    行内不丢字段。

【05 限制与已知缺陷】
  - 不覆盖 `main()` 的 CLI 文件发现逻辑（依赖磁盘产物路径）；
  - 真实库冒烟只校验形状与主键唯一，不校验分数是否等于 JSON 产物（那属评估脚本职责）。

【06 维护指引】
  - 改字段：先改 `schemas.TABLE_UZI_REVIEW` / `TABLE_STOCK_RECOMMEND_V2`，再同步本文件；
  - 运行：`python -m pytest tests/test_result_store.py -q`。
"""
from __future__ import annotations

import json
from datetime import datetime

import pandas as pd
import pytest

from stockx.db import DB_PATH, TABLE_STOCK_RECOMMEND_V2, TABLE_UZI_REVIEW, connect
from stockx.m1_data.schemas import (
    AUX_SCHEMAS,
    TABLE_STOCK_RECOMMEND_V2 as V2_SCHEMA,
    TABLE_UZI_REVIEW as UZI_SCHEMA,
)
from stockx.result_store import (
    UZI_COLUMNS,
    V2_COLUMNS,
    ensure_table,
    query_uzi,
    query_v2,
    uzi_rows_from_payload,
    v2_rows_from_df,
    write_uzi_rows,
    write_v2_rows,
)

REQUIRED_UZI_FIELDS = {
    "symbol", "rec_date", "name", "price", "pe_ttm", "uzi_fundamental_score",
    "uzi_consensus", "uzi_verdict", "consensus_valid", "uzi_mark", "uzi_pass",
    "uzi_dir_mark", "uzi_dir_pass", "model_invalid", "school_scores", "top_bullish",
}
REQUIRED_V2_FIELDS = {
    "symbol", "rank_date", "composite", "signal", "trap_risk", "close", "rank",
}


@pytest.fixture()
def tmp_conn(tmp_path):
    import duckdb

    conn = duckdb.connect(str(tmp_path / "result.duckdb"))
    try:
        yield conn
    finally:
        conn.close()


def _payload(code="600989", consensus=44.8, mark="U") -> dict:
    """构造一份最小可用的 UZI 评估产物（单标的）。"""
    return {
        code: {
            "name": "宝丰能源",
            "industry": "化工",
            "price": 18.5,
            "pe_ttm": 11.2,
            "pe_quantile": "21.1%",
            "uzi_fundamental_score": 62.0,
            "uzi_consensus": consensus,
            "uzi_verdict": "谨慎看多",
            "consensus_valid": True,
            "consensus_warning": "",
            "hollow_pct": 12.5,
            "signal_distribution": {"bullish": 30, "neutral": 20, "bearish": 10, "skip": 6},
            "vote_distribution": {"strongly_buy": 5, "buy": 25, "watch": 20,
                                  "wait": 10, "avoid": 5, "n_a": 0, "skip": 1},
            "school_scores": {"value": {"label": "价值", "consensus": 70.0, "verdict": "看多"}},
            "top_bullish": [{"name": "邓普顿", "score": 100, "verdict": "强烈买入"}],
            "top_bearish": [],
            "model_invalid": True,
            "excluded_investors": ["a", "b"],
            "consensus_before_prune": 45.0,
            "uzi_pass": bool(mark),
            "uzi_mark": mark,
            "uzi_pass_checks": [{"ok": True, "text": "共识达标"}],
            "uzi_dir_pass": False,
            "uzi_dir_mark": "",
            "uzi_dir_checks": [],
            "dcf": {"dcf_intrinsic": 22.0, "dcf_safety_margin_pct": 15.9, "lbo_irr_pct": None},
            "research": {"rec_rating": "买入", "target_price": 24.0, "upside_pct": 29.7},
            "model_invalid_flags": ["irr_var_zero"],
        }
    }


# ============================================================================
# 1 · 表结构登记
# ============================================================================

def test_schemas_registered_in_aux_schemas():
    assert UZI_SCHEMA in AUX_SCHEMAS
    assert V2_SCHEMA in AUX_SCHEMAS
    assert UZI_SCHEMA.name == TABLE_UZI_REVIEW
    assert V2_SCHEMA.name == TABLE_STOCK_RECOMMEND_V2


def test_primary_keys():
    assert UZI_SCHEMA.primary_key == ("symbol", "rec_date")
    assert V2_SCHEMA.primary_key == ("symbol", "rank_date")


def test_required_fields_present():
    assert REQUIRED_UZI_FIELDS <= {n for n, _ in UZI_SCHEMA.columns}
    assert REQUIRED_V2_FIELDS <= {n for n, _ in V2_SCHEMA.columns}


def test_columns_follow_schema_order():
    assert UZI_COLUMNS == [n for n, _ in UZI_SCHEMA.columns]
    assert V2_COLUMNS == [n for n, _ in V2_SCHEMA.columns]


# ============================================================================
# 2 · 翻译层：JSON / CSV → 行
# ============================================================================

def test_uzi_payload_maps_votes_and_details():
    rows = uzi_rows_from_payload(_payload(), "2026-12-10", datetime(2026, 12, 10, 18, 0, 0))
    assert len(rows) == 1
    r = rows[0]
    assert r["symbol"] == "600989"
    assert r["uzi_consensus"] == 44.8
    assert r["uzi_mark"] == "U" and r["uzi_pass"] is True
    assert r["uzi_dir_mark"] == ""
    assert r["signal_bullish"] == 30 and r["signal_skip"] == 6
    assert r["vote_buy"] == 25 and r["vote_na"] == 0
    assert r["excluded_investors"] == 2
    assert r["trap_level"] is None
    assert json.loads(r["school_scores"])["value"]["consensus"] == 70.0
    assert json.loads(r["top_bullish"])[0]["name"] == "邓普顿"
    assert json.loads(r["model_invalid_flags"]) == ["irr_var_zero"]
    assert r["dcf_intrinsic"] == 22.0 and r["target_price"] == 24.0
    assert set(r) == set(UZI_COLUMNS)


def test_uzi_payload_skips_failed_items():
    payload = _payload()
    payload["000001"] = {"error": "no data"}
    rows = uzi_rows_from_payload(payload, "2026-12-10")
    assert [r["symbol"] for r in rows] == ["600989"]


def test_uzi_payload_handles_missing_keys():
    rows = uzi_rows_from_payload({"600000": {"name": "空壳"}}, "2026-12-10")
    assert len(rows) == 1
    assert rows[0]["signal_bullish"] is None
    assert rows[0]["uzi_mark"] == "" and rows[0]["uzi_dir_mark"] == ""


def test_v2_df_pads_symbol_to_six_chars():
    df = pd.DataFrame([
        {"code": 975, "code_full": "000975.SZ", "composite": 70.0, "signal": "bullish",
         "trap_risk": 80.0, "close": 12.3, "rank": 1},
        {"code": "600989", "code_full": "600989.SH", "composite": 65.0, "signal": "bullish",
         "trap_risk": 75.0, "close": 18.5, "rank": 2},
    ])
    rows = v2_rows_from_df(df, "2026-12-10")
    assert [r["symbol"] for r in rows] == ["000975", "600989"]
    assert rows[0]["rank_date"] == "2026-12-10"
    assert rows[0]["rank"] == 1 and rows[0]["composite"] == 70.0
    assert set(rows[0]) == set(V2_COLUMNS)


# ============================================================================
# 3 · 建表与写入行为
# ============================================================================

def test_ensure_table_is_idempotent(tmp_conn):
    ensure_table(tmp_conn, UZI_SCHEMA)
    ensure_table(tmp_conn, UZI_SCHEMA)
    cols = [r[0] for r in tmp_conn.execute(
        f"SELECT column_name FROM information_schema.columns "
        f"WHERE table_name = '{TABLE_UZI_REVIEW}'"
    ).fetchall()]
    assert cols == UZI_COLUMNS


def test_write_empty_rows_returns_zero(tmp_conn):
    assert write_uzi_rows(tmp_conn, []) == 0
    assert write_v2_rows(tmp_conn, []) == 0


def test_write_uzi_is_idempotent(tmp_conn):
    rows = uzi_rows_from_payload(_payload(), "2026-12-10")
    write_uzi_rows(tmp_conn, rows)
    write_uzi_rows(tmp_conn, rows)
    n = tmp_conn.execute(f"SELECT count(*) FROM {TABLE_UZI_REVIEW}").fetchone()[0]
    assert n == 1


def test_write_uzi_overwrites_same_key(tmp_conn):
    write_uzi_rows(tmp_conn, uzi_rows_from_payload(_payload(), "2026-12-10"))
    write_uzi_rows(tmp_conn, uzi_rows_from_payload(_payload(consensus=55.5, mark=""), "2026-12-10"))
    row = tmp_conn.execute(
        f"SELECT uzi_consensus, uzi_mark FROM {TABLE_UZI_REVIEW}"
    ).fetchone()
    assert row == (55.5, "")


def test_write_v2_is_idempotent(tmp_conn):
    df = pd.DataFrame([{"code": "600989", "composite": 65.0, "rank": 1}])
    rows = v2_rows_from_df(df, "2026-12-10")
    write_v2_rows(tmp_conn, rows)
    write_v2_rows(tmp_conn, rows)
    assert tmp_conn.execute(f"SELECT count(*) FROM {TABLE_STOCK_RECOMMEND_V2}").fetchone()[0] == 1


def test_query_uzi_defaults_to_latest_date(tmp_conn):
    write_uzi_rows(tmp_conn, uzi_rows_from_payload(_payload("600989"), "2026-12-09"))
    write_uzi_rows(tmp_conn, uzi_rows_from_payload(_payload("605499"), "2026-12-10"))
    df = query_uzi(tmp_conn)
    assert list(df["symbol"]) == ["605499"]
    assert query_uzi(tmp_conn, "2026-12-09").iloc[0]["symbol"] == "600989"


def test_query_v2_empty_table_returns_empty(tmp_conn):
    ensure_table(tmp_conn, V2_SCHEMA)
    assert query_v2(tmp_conn).empty


# ============================================================================
# 4 · 真实库冒烟
# ============================================================================

def _has_table(conn, name: str) -> bool:
    return bool(conn.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [name]
    ).fetchone()[0])


def test_real_db_uzi_review_shape():
    if not DB_PATH.exists():
        pytest.skip("真实库不存在")
    with connect(read_only=True) as conn:
        if not _has_table(conn, TABLE_UZI_REVIEW):
            pytest.skip("uzi_review 尚未落库")
        df = query_uzi(conn)
    assert not df.empty
    assert df["symbol"].nunique() == len(df)
    assert df["uzi_consensus"].between(0, 100).all()
    assert set(df["uzi_mark"].unique()) <= {"U", ""}
    assert set(df["uzi_dir_mark"].unique()) <= {"D", ""}


def test_real_db_v2_shape():
    if not DB_PATH.exists():
        pytest.skip("真实库不存在")
    with connect(read_only=True) as conn:
        if not _has_table(conn, TABLE_STOCK_RECOMMEND_V2):
            pytest.skip("stock_recommend_v2 尚未落库")
        df = query_v2(conn)
    assert not df.empty
    assert df["symbol"].str.len().eq(6).all()
    assert df["symbol"].nunique() == len(df)


def test_real_db_uzi_symbols_align_with_pool():
    """UZI 复核标的必须来自推荐池同一推荐日（禁止跨期泄漏）。"""
    from stockx.db import TABLE_RECOMMEND_POOL

    if not DB_PATH.exists():
        pytest.skip("真实库不存在")
    with connect(read_only=True) as conn:
        if not (_has_table(conn, TABLE_UZI_REVIEW) and _has_table(conn, TABLE_RECOMMEND_POOL)):
            pytest.skip("结果表或推荐池尚未落库")
        uzi = query_uzi(conn)
        rec_date = str(uzi.iloc[0]["rec_date"])[:10]
        pool = conn.execute(
            f"SELECT DISTINCT symbol FROM {TABLE_RECOMMEND_POOL} WHERE rec_date = ?",
            [rec_date],
        ).df()
    assert set(uzi["symbol"]) <= set(pool["symbol"])