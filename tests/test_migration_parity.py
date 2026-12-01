"""tests/test_migration_parity.py — SQLite（源）↔ DuckDB（目标）逐表迁移一致性对账

【01 模块定位】
  层归属：验证域 · M1 数据层迁移（`stockx/m1_data/migrate.py`）的验收测试。
  上游依赖：`sqlite3`（源库只读 URI）、`duckdb`（目标库只读）、
            `stockx.db` 的 `DB_PATH` / `SQLITE_PATH`、`pytest`。
  下游引用：被 `pytest tests/` 收集；迁移完成后作为 GREEN 门禁。
  一句话原则：**对账口径必须与迁移脚本解耦** —— 源侧用纯 SQL 谓词过滤，
  不复用迁移脚本的转换逻辑，否则两边同错会互相掩盖。

【02 作用与目的】
  对 `SPECS` 登记的 20 张表做四类对账 + 三类专项检查：
    1. **结构**：目标必须是 BASE TABLE（兼容视图无法承载迁移数据）；
    2. **行数**：默认要求目标 == 源；标 `superset=True` 的表要求目标 >= 源；
    3. **主键**：目标表主键组合不得有重复；
    4. **日期跨度**：默认要求起止日与源一致；`superset` 表要求不窄于源；
    5. **bars_1d 专项**：逐日行数对账、代码合法性 / 基金指数污染检查、
       5 个 (代码, 日期) 数值抽样比对；
    6. **valuation 专项**：最新日不得凭空超前、不得残留 PE/PB 被写成总市值的脏行；
    7. **覆盖专项**：`bars_1d` 必须覆盖到源库最新日期（过渡期双写同步推进）。

【03 输入 / 输出】
  输入：`data/db/` 下的 SQLite 源库与 DuckDB 目标库（均只读打开）；
        任一库不存在则 `pytest.skip`（不判失败）。
  输出：断言结果；无写入。

【04 关键口径】
  - **源侧过滤谓词**：`CODE6`（6 位数字 GLOB）与 `DATE10`（`YYYY-MM-DD` GLOB）
    剔除非个股代码与非日期字符串，避免脏行进入计数。
  - **`superset` 语义**：这些表由 `sync_to_v3.py` 从 CSV 层持续增量补录，
    CSV 比 SQLite 快照更全（北交所 301xxx、clist 资金流、更早历史、后续交易日），
    故只要求「不少于源、不窄于源」。
  - **估值脏行识别**：`NOT (ABS(pe_ttm) > 100000 AND ABS(pb_mrq) > 10000)` ——
    两列同时出现 1e5 / 1e4 量级即判定「市值被写进估值列」（CSV 尾行常见故障）。
  - **`live` 表口径**：`peg_valuation` 迁移后仍持续重算，行数与日期跨度只在
    源表覆盖区间内比较（`BETWEEN src_lo AND src_hi`）。
  - **列错位表**：`dividend_history` 源表代码列与日期列互换，用 `src_date="cash_div"`
    指定真实日期表达式；`block_trade` 旧版整列右移，DuckDB 侧已重建为
    `code/date/seq/volume/amount`，对账恢复为直接比较。
  - **`bars_1d` 容差**：允许目标单日多于源（CSV 更全），但**不允许**少于源、
    不允许出现源表没有的日期、不允许单日超过源 2 倍（整日灌入脏数据的签名）。

【05 限制与已知缺陷】
  - **数值抽样只覆盖 5 个点**：`000001` / `688007` / `300750` / `601318` 的 5 组
    (代码, 日期)，不足以发现局部数值污染，属抽样风险。
  - **对账强依赖本地库现状**：源库若被重新冻结、目标库若继续增量补录，
    `test_valuation_max_date_matches_source` 这类「不得超前」断言会误报。
  - **`block_trade` 源表历史错位**：旧 SQLite 快照列语义已损坏，本文件按 DuckDB
    重建后的结构直接比较，等于放弃对源表该表的历史校验。
  - **未覆盖表结构（列类型 / 列数）**：只校验 `table_type` 与主键唯一性，
    列类型漂移（如 `date` 从 DATE 变 VARCHAR）不会被发现。
  - **未覆盖外键与索引**：迁移是否丢失索引 / 约束不在校验范围。

【06 维护指引】
  - 新增同步表 → 在 `SPECS` 追加一条（src / dst / pk / 过滤 / 日期列 / superset 标记），
    并在 `docs/architecture.md` 与 `SCHEMA.md` 同步登记（PRM 10-10）。
  - 迁移脚本改转换口径 → 先确认源侧纯 SQL 谓词仍成立，再重跑本文件。
  - 运行：`python -m pytest tests/test_migration_parity.py -q`（迁移后必跑）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import duckdb
import pytest

from stockx.db import DB_PATH, SQLITE_PATH

CODE6 = "[0-9][0-9][0-9][0-9][0-9][0-9]"
DATE10 = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"

# 估值脏行：PE_TTM / PB_MRQ 被误写成总市值，两列同时出现 1e5 以上量级
DIRTY_VALUATION = "NOT (ABS(pe_ttm) > 100000 AND ABS(pb_mrq) > 10000)"

SPECS = [
    dict(src="daily_kline", dst="bars_1d", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date", superset=True),
    dict(src="weekly_kline", dst="bars_1w", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date", superset=True),
    dict(src="daily_valuation", dst="valuation", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}' AND {DIRTY_VALUATION}",
         src_date="date", dst_date="date", superset=True),
    dict(src="stock_info", dst="securities", pk=("symbol",),
         src_filter="1=1", src_date=None, dst_date=None),
    dict(src="margin_trading", dst="margin", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date", superset=True),
    dict(src="etf_share_flow", dst="etf_share_flow", pk=("fund_code", "date"),
         src_filter="1=1", src_date="date", dst_date="date", superset=True),
    dict(src="fund_flow_daily", dst="fund_flow_daily", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date", superset=True),
    dict(src="capital_flow", dst="capital_flow", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date", superset=True),
    dict(src="concept_blocks", dst="concept_blocks", pk=("symbol", "concept_type", "concept_name"),
         src_filter=f"code GLOB '{CODE6}'", src_date=None, dst_date=None),
    dict(src="financial_data", dst="financials_raw", pk=("symbol", "report_date", "item_code"),
         src_filter=f"code GLOB '{CODE6}' AND report_date GLOB '{DATE10}'",
         src_date="report_date", dst_date="report_date", superset=True),
    dict(src="holder_number", dst="holder_number", pk=("symbol", "report_date"),
         src_filter=f"code GLOB '{CODE6}' AND report_date GLOB '{DATE10}'",
         src_date="report_date", dst_date="report_date"),
    dict(src="hot_stocks", dst="hot_stocks", pk=("symbol", "date"),
         src_filter=f"code GLOB '{CODE6}' AND date GLOB '{DATE10}'",
         src_date="date", dst_date="date"),
    dict(src="hsgt_flow", dst="hsgt_flow", pk=("date",),
         src_filter=f"date GLOB '{DATE10}'", src_date="date", dst_date="date"),
    dict(src="lockup_expiry", dst="lockup_expiry", pk=("symbol", "unlock_date", "unlock_type", "source"),
         src_filter=f"code GLOB '{CODE6}' AND unlock_date GLOB '{DATE10}'",
         src_date="unlock_date", dst_date="unlock_date"),
    dict(src="peg_valuation", dst="peg_valuation", pk=("symbol", "calc_date"),
         src_filter=f"code GLOB '{CODE6}' AND calc_date GLOB '{DATE10}'",
         src_date="calc_date", dst_date="calc_date", live=True, superset=True),
    dict(src="profit_forecast", dst="profit_forecast", pk=("symbol", "retrieved_date", "fiscal_year"),
         src_filter=f"code GLOB '{CODE6}' AND retrieved_date GLOB '{DATE10}'",
         src_date="retrieved_date", dst_date="retrieved_date"),
    dict(src="stock_recommendation", dst="stock_recommendation", pk=("symbol", "rank_date"),
         src_filter=f"code GLOB '{CODE6}' AND rank_date GLOB '{DATE10}'",
         src_date="rank_date", dst_date="rank_date", superset=True),
    dict(src="stock_snapshot", dst="stock_snapshot", pk=("symbol",),
         src_filter=f"code GLOB '{CODE6}'", src_date=None, dst_date=None),
    dict(src="dividend_history", dst="adj_factors", pk=("symbol", "ex_date"),
         src_filter=f"ex_date GLOB '{CODE6}' AND cash_div GLOB '{DATE10}'",
         src_date="cash_div", dst_date="ex_date",
         src_count_sql=(
             "SELECT COUNT(*) FROM (SELECT DISTINCT ex_date, cash_div FROM dividend_history "
             f"WHERE ex_date GLOB '{CODE6}' AND cash_div GLOB '{DATE10}')"
         )),
    dict(src="block_trade", dst="block_trade", pk=("symbol", "trade_date", "seq"),
         src_filter="1=1", src_date="date", dst_date="trade_date"),
]

IDS = [s["dst"] for s in SPECS]


@pytest.fixture(scope="module")
def sq():
    if not SQLITE_PATH.exists():
        pytest.skip(f"SQLite 源库不存在: {SQLITE_PATH}")
    con = sqlite3.connect(f"file:{SQLITE_PATH}?mode=ro", uri=True)
    yield con
    con.close()


@pytest.fixture(scope="module")
def dk():
    if not DB_PATH.exists():
        pytest.skip(f"DuckDB 目标库不存在: {DB_PATH}")
    con = duckdb.connect(str(DB_PATH), read_only=True)
    yield con
    con.close()


def _src_count(sq, spec) -> int:
    if spec.get("src_count_sql"):
        return sq.execute(spec["src_count_sql"]).fetchone()[0]
    return sq.execute(f"SELECT COUNT(*) FROM [{spec['src']}] WHERE {spec['src_filter']}").fetchone()[0]


def _src_span(sq, spec):
    if not spec["src_date"]:
        return None
    return sq.execute(
        f"SELECT MIN([{spec['src_date']}]), MAX([{spec['src_date']}]) FROM [{spec['src']}] "
        f"WHERE {spec['src_filter']}"
    ).fetchone()


def _dst_span(dk, spec):
    if not spec["dst_date"]:
        return None
    lo, hi = dk.execute(
        f'SELECT MIN("{spec["dst_date"]}"), MAX("{spec["dst_date"]}") FROM "{spec["dst"]}"'
    ).fetchone()
    return (str(lo) if lo is not None else None, str(hi) if hi is not None else None)


# ---------------------------------------------------------------- 结构
@pytest.mark.parametrize("spec", SPECS, ids=IDS)
def test_target_table_is_base_table(dk, spec):
    """目标必须是实表，不能是兼容视图（视图无法承载迁移数据）。"""
    kind = dk.execute(
        "SELECT table_type FROM information_schema.tables WHERE table_name = ?", [spec["dst"]]
    ).fetchone()
    assert kind is not None, f"目标表缺失: {spec['dst']}"
    assert kind[0] == "BASE TABLE", f"{spec['dst']} 是 {kind[0]}，应为 BASE TABLE"


# ---------------------------------------------------------------- 行数
@pytest.mark.parametrize("spec", SPECS, ids=IDS)
def test_row_count_parity(sq, dk, spec):
    src_n = _src_count(sq, spec)
    if spec.get("live"):
        src_lo, src_hi = _src_span(sq, spec)
        dst_n = dk.execute(
            f'SELECT COUNT(*) FROM "{spec["dst"]}" '
            f'WHERE "{spec["dst_date"]}" BETWEEN ? AND ?',
            [str(src_lo), str(src_hi)],
        ).fetchone()[0]
    else:
        dst_n = dk.execute(f'SELECT COUNT(*) FROM "{spec["dst"]}"').fetchone()[0]
    if spec.get("superset"):
        assert dst_n >= src_n, (
            f"{spec['dst']}: 目标 {dst_n:,} 少于源 {src_n:,}，存在源数据丢失"
        )
    else:
        assert dst_n == src_n, f"{spec['dst']}: 目标 {dst_n:,} != 源 {src_n:,}"


# ---------------------------------------------------------------- 主键
@pytest.mark.parametrize("spec", SPECS, ids=IDS)
def test_primary_key_unique(dk, spec):
    cols = ", ".join(f'"{c}"' for c in spec["pk"])
    dup = dk.execute(
        f'SELECT COUNT(*) FROM (SELECT {cols} FROM "{spec["dst"]}" GROUP BY {cols} HAVING COUNT(*) > 1)'
    ).fetchone()[0]
    assert dup == 0, f"{spec['dst']}: {dup} 个重复主键"


# ---------------------------------------------------------------- 日期跨度
@pytest.mark.parametrize("spec", [s for s in SPECS if s["src_date"]], ids=[s["dst"] for s in SPECS if s["src_date"]])
def test_date_range_parity(sq, dk, spec):
    src_lo, src_hi = _src_span(sq, spec)
    dst_lo, dst_hi = _dst_span(dk, spec)
    if spec.get("live"):
        dst_lo, dst_hi = dk.execute(
            f'SELECT MIN("{spec["dst_date"]}"), MAX("{spec["dst_date"]}") FROM "{spec["dst"]}" '
            f'WHERE "{spec["dst_date"]}" BETWEEN ? AND ?',
            [str(src_lo), str(src_hi)],
        ).fetchone()
        dst_lo = str(dst_lo) if dst_lo is not None else None
        dst_hi = str(dst_hi) if dst_hi is not None else None
    if spec.get("superset"):
        assert dst_lo is not None and dst_lo <= str(src_lo), (
            f"{spec['dst']} 起始日 {dst_lo} 晚于源 {src_lo}，丢失早期数据"
        )
        assert dst_hi is not None and dst_hi >= str(src_hi), (
            f"{spec['dst']} 结束日 {dst_hi} 早于源 {src_hi}，缺失最新数据"
        )
    else:
        assert dst_lo == str(src_lo), f"{spec['dst']} 起始日 {dst_lo} != 源 {src_lo}"
        assert dst_hi == str(src_hi), f"{spec['dst']} 结束日 {dst_hi} != 源 {src_hi}"


# ---------------------------------------------------------------- 脏数据
def test_bars_1d_daily_row_counts_match_source(sq, dk):
    """逐日行数对账，可捕获 2026-10-27 这类整日灌入的垃圾数据。

    CSV 层比 SQLite 快照更全（北交所 301xxx 等在旧库漏采），因此允许
    目标单日行数多于源，但**不允许**少于源、也不允许出现源表没有的日期。
    """
    src = dict(sq.execute(
        "SELECT date, COUNT(*) FROM daily_kline "
        f"WHERE code GLOB '{CODE6}' AND date GLOB '{DATE10}' GROUP BY date"
    ).fetchall())
    dst = dict(dk.execute(
        'SELECT CAST(date AS VARCHAR), COUNT(*) FROM bars_1d GROUP BY 1'
    ).fetchall())
    bad = {d: (n, dst.get(d, 0)) for d, n in src.items() if dst.get(d, 0) < n}
    extra_dates = {d: dst[d] for d in set(dst) - set(src)}
    assert not bad, f"目标行数少于源 {len(bad)} 天，样例: {list(bad.items())[:5]}"
    assert not extra_dates, f"目标出现源表没有的日期 {len(extra_dates)} 个，样例: {list(extra_dates.items())[:5]}"
    over = {d: (n, dst[d]) for d, n in src.items() if dst.get(d, 0) > n * 2}
    assert not over, f"目标单日行数超过源 2 倍 {len(over)} 天，疑似整日灌入脏数据，样例: {list(over.items())[:5]}"


def test_bars_1d_no_fund_or_index_contamination(sq, dk):
    """bars_1d 不能混入基金/指数代码，也不能丢失源表已有的 symbol。

    目标允许比源多：CSV 层比 SQLite 快照更全（如 301xxx 创业板新股在旧库
    整体缺失）。但多出的 symbol 必须是合法 6 位数字代码，且在 CSV 层有源文件，
    以此排除 `sh600000`、`000001.SH`、指数/基金等非个股代码。
    """
    src_syms = {r[0] for r in sq.execute(
        "SELECT DISTINCT code FROM daily_kline "
        f"WHERE code GLOB '{CODE6}' AND date GLOB '{DATE10}'"
    ).fetchall()}
    dst_syms = {r[0] for r in dk.execute("SELECT DISTINCT symbol FROM bars_1d").fetchall()}
    extra = dst_syms - src_syms
    missing = src_syms - dst_syms

    bad_format = {s for s in extra if not (len(s) == 6 and s.isdigit())}
    csv_dir = SQLITE_PATH.parent.parent / "csv" / "a_daily_kline"
    no_source = {s for s in extra if not (csv_dir / f"{s}.csv").exists()}

    assert not bad_format, f"bars_1d 混入非法代码 {len(bad_format)} 个，样例: {sorted(bad_format)[:10]}"
    assert not no_source, f"bars_1d 多出 {len(no_source)} 个 CSV 层无源文件的 symbol，样例: {sorted(no_source)[:10]}"
    assert not missing, f"bars_1d 缺少 {len(missing)} 个 symbol，样例: {sorted(missing)[:10]}"


# ---------------------------------------------------------------- 数值抽样
@pytest.mark.parametrize("symbol,day", [
    ("000001", "2026-10-27"),
    ("000001", "2026-10-29"),
    ("688007", "2026-10-27"),
    ("300750", "2026-10-27"),
    ("601318", "2026-10-26"),
])
def test_bars_1d_value_spot_check(sq, dk, symbol, day):
    src = sq.execute(
        "SELECT open, high, low, close, volume FROM daily_kline WHERE code=? AND date=?",
        (symbol, day),
    ).fetchone()
    assert src is not None, f"源表无 {symbol} {day}"
    dst = dk.execute(
        'SELECT open, high, low, close, volume FROM bars_1d WHERE symbol=? AND date=CAST(? AS DATE)',
        [symbol, day],
    ).fetchone()
    assert dst is not None, f"目标表无 {symbol} {day}"
    for a, b, col in zip(src, dst, ("open", "high", "low", "close", "volume")):
        assert pytest.approx(a, rel=1e-6) == b, f"{symbol} {day} {col}: 源 {a} vs 目标 {b}"


# ---------------------------------------------------------------- CSV 补录
def test_valuation_max_date_matches_source(sq, dk):
    """SQLite 的 daily_valuation 只到 2026-10-28，目标不应凭空多出 10-29。

    注意：data/csv/a_valuation/*.csv 的 2026-10-29 行是脏数据
    （PE_TTM 高达 2.2e11），因此**不能**用 CSV 补录该日估值。
    """
    src_max = sq.execute(
        f"SELECT MAX(date) FROM daily_valuation WHERE code GLOB '{CODE6}' AND date GLOB '{DATE10}'"
    ).fetchone()[0]
    dst_max = dk.execute("SELECT MAX(date) FROM valuation").fetchone()[0]
    assert str(dst_max) == str(src_max), f"valuation 最新日期 {dst_max}，源为 {src_max}"


def test_valuation_has_no_dirty_rows(dk):
    """估值表不得残留 PE/PB 被写成总市值的脏行（CSV 尾部常见该故障）。"""
    n = dk.execute(
        'SELECT COUNT(*) FROM valuation WHERE ABS(pe_ttm) > 100000 AND ABS(pb_mrq) > 10000'
    ).fetchone()[0]
    assert n == 0, f"valuation 残留 {n:,} 行脏估值"


def test_bars_1d_covers_latest_source_date(sq, dk):
    """目标库必须覆盖到源库的最新日期（过渡期双写，两边应同步推进）。"""
    src_max = sq.execute("SELECT MAX(date) FROM daily_kline").fetchone()[0]
    latest = dk.execute("SELECT MAX(date) FROM bars_1d").fetchone()[0]
    assert str(latest) >= str(src_max), f"bars_1d 最新 {latest} 落后于源库 {src_max}"