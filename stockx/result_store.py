"""stockx/result_store.py — 结果落库：把文件形态的选股/UZI 产物写进 DuckDB

【01 模块定位】
  层归属：应用层的「归档闸门」，位于结果产物（JSON / CSV）与 DuckDB 之间。
  上游依赖：`stockx.db`（唯一连接入口）、`stockx.m1_data.schemas`（表结构唯一事实源）、
            `_uzi_local_eval.py` 的 JSON 产物、`stock_recommend_v2.py` 的 CSV 产物。
  下游引用：`_uzi_local_eval.py`（`--apply` 落库）、`dashboard.py`（优先读库）、
            `tests/test_result_store.py`。
  一句话原则：**本模块只做「文件 → 表」的形状翻译与 UPSERT，不重算任何分数、不改判定口径。**

【02 作用与目的】
  此前结果只以 `data/_uzi_review/*.json` 与 `data/*.csv` 存在，无法用 SQL 复核、无法与
  推荐池按 (symbol, rec_date) 联查。本模块把它们落成两张表：
    `uzi_review`            —— UZI 66 人评委复核（主键 symbol + rec_date）
    `stock_recommend_v2`    —— 多因子全量选股截面（主键 symbol + rank_date）
  落库后 DuckDB 成为结果的权威存放地，JSON / CSV 退化为导出与人工查看格式。

【03 输入 / 输出】
  CLI：`python -m stockx.result_store [--uzi-json PATH] [--v2-csv PATH]
        [--date YYYY-MM-DD] [--apply]`
  默认 dry-run 只统计待写行数；`--apply` 才建表并 UPSERT。
  查询函数：`query_uzi` / `query_v2`，返回 `pandas.DataFrame`。

【04 关键口径】
  - 主键 UPSERT：同 (symbol, rec_date) / (symbol, rank_date) 重跑覆盖，不产生重复行；
  - 嵌套结构（checks / school_scores / top 投资人 / model_invalid_flags）以 JSON 文本入库，
    **不做降维、不丢字段**；票型与动作票拆成独立整数列以便 SQL 过滤；
  - 字符串型指标（`pe_quantile` / `roe` / `net_margin` / `revenue_growth` / `rsi`）保留源字符串，
    不臆造数值转换（源产物本身就是 "21.1%" / "3.7%分位" 这类展示串）；
  - `stock_recommend_v2` 的 `rank_date` 取 `bars_1d` 最新交易日（可用 `--date` 覆盖），
    因为 CSV 本身不带日期列；
  - 两套体系互不合并：`uzi_review.uzi_consensus` 与 `recommend_pool.score` 分表存放，
    禁止跨表加权成一个总分。

【05 限制与已知缺陷】
  - `stock_recommend_v2.csv` 无日期列，`rank_date` 只能由调用方指定或取库内最新交易日推断，
    跨日重跑同一 CSV 会覆盖到推断日，需人工确认；
  - 全量 CSV 约 3,300 行，一次性 UPSERT 耗时以秒计，非实时链路；
  - JSON 明细列（如 `school_scores`）入库后需在 SQL 里用 `json_extract` 解析，不能直接比较；
  - 本模块不校验 UZI 产物与推荐池的标的集合是否一致，一致性由调用方（评估脚本）保证。

【06 维护指引】
  - 新增列 → 先改 `stockx/m1_data/schemas.py` 的 `TABLE_UZI_REVIEW` / `TABLE_STOCK_RECOMMEND_V2`，
    再改本模块的映射函数，最后同步 `SCHEMA.md` 与 `docs/CHANGELOG.md`；
  - 新增结果类型 → 在 schemas 里定义表，在本模块加 `*_rows_from_*` + `write_*` 一对函数；
  - 运行：`python -m stockx.result_store --uzi-json <path> --v2-csv <path> --apply`。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from stockx.db import (  # noqa: E402
    TABLE_STOCK_RECOMMEND_V2,
    TABLE_UZI_REVIEW,
    connect,
)
from stockx.m1_data.schemas import (  # noqa: E402
    TABLE_STOCK_RECOMMEND_V2 as V2_SCHEMA,
    TABLE_UZI_REVIEW as UZI_SCHEMA,
)

UZI_COLUMNS = [name for name, _ in UZI_SCHEMA.columns]
V2_COLUMNS = [name for name, _ in V2_SCHEMA.columns]


def _clean(value):
    """把 NaN / NaT / numpy 标量转成可入 SQL 的 Python 原生值。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        return value.item()
    return value


def _json_text(value) -> str | None:
    """把 dict / list 序列化为紧凑 JSON 文本；空值统一存 NULL。"""
    if value is None:
        return None
    if isinstance(value, (dict, list)) and not value:
        return "{}" if isinstance(value, dict) else "[]"
    return json.dumps(value, ensure_ascii=False, default=str)


def _int_of(value) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def uzi_rows_from_payload(payload: dict, rec_date: str,
                          generated_at: datetime | None = None) -> list[dict]:
    """把 UZI 评估 JSON（code -> 结果 dict）翻译成 uzi_review 行。

    评估失败（含 `error` 键）的标的跳过，不写半截行。
    """
    ts = generated_at or datetime.now()
    rows: list[dict] = []
    for code, r in payload.items():
        if not isinstance(r, dict) or "error" in r:
            continue
        sig = r.get("signal_distribution") or {}
        vote = r.get("vote_distribution") or {}
        dcf = r.get("dcf") or {}
        research = r.get("research") or {}
        rows.append({
            "symbol": code,
            "rec_date": rec_date,
            "name": _clean(r.get("name")),
            "industry": _clean(r.get("industry")),
            "price": _clean(r.get("price")),
            "pe_ttm": _clean(r.get("pe_ttm")),
            "pb": _clean(r.get("pb")),
            "market_cap_yi": _clean(r.get("market_cap_yi")),
            "turnover": _clean(r.get("turnover")),
            "pe_quantile": _clean(r.get("pe_quantile")),
            "pe_5y_median": _clean(r.get("pe_5y_median")),
            "revenue_ttm_yi": _clean(r.get("revenue_ttm_yi")),
            "net_profit_ttm_yi": _clean(r.get("net_profit_ttm_yi")),
            "roe": _clean(r.get("roe")),
            "net_margin": _clean(r.get("net_margin")),
            "debt_ratio": _clean(r.get("debt_ratio")),
            "revenue_growth": _clean(r.get("revenue_growth")),
            "stage": _clean(r.get("stage")),
            "rsi": _clean(r.get("rsi")),
            "trap_level": _clean((r.get("trap") or {}).get("level")),
            "uzi_fundamental_score": _clean(r.get("uzi_fundamental_score")),
            "uzi_consensus": _clean(r.get("uzi_consensus")),
            "uzi_verdict": _clean(r.get("uzi_verdict")),
            "consensus_valid": _clean(r.get("consensus_valid")),
            "consensus_warning": _clean(r.get("consensus_warning")),
            "hollow_pct": _clean(r.get("hollow_pct")),
            "signal_bullish": _int_of(sig.get("bullish")),
            "signal_neutral": _int_of(sig.get("neutral")),
            "signal_bearish": _int_of(sig.get("bearish")),
            "signal_skip": _int_of(sig.get("skip")),
            "vote_strongly_buy": _int_of(vote.get("strongly_buy")),
            "vote_buy": _int_of(vote.get("buy")),
            "vote_watch": _int_of(vote.get("watch")),
            "vote_wait": _int_of(vote.get("wait")),
            "vote_avoid": _int_of(vote.get("avoid")),
            "vote_na": _int_of(vote.get("n_a")),
            "vote_skip": _int_of(vote.get("skip")),
            "uzi_mark": _clean(r.get("uzi_mark")) or "",
            "uzi_pass": bool(r.get("uzi_pass")),
            "uzi_dir_mark": _clean(r.get("uzi_dir_mark")) or "",
            "uzi_dir_pass": bool(r.get("uzi_dir_pass")),
            "model_invalid": bool(r.get("model_invalid")),
            "excluded_investors": len(r.get("excluded_investors") or []),
            "consensus_before_prune": _clean(r.get("consensus_before_prune")),
            "dcf_intrinsic": _clean(dcf.get("dcf_intrinsic")),
            "dcf_safety_margin_pct": _clean(dcf.get("dcf_safety_margin_pct")),
            "lbo_irr_pct": _clean(dcf.get("lbo_irr_pct")),
            "research_rating": _clean(research.get("rec_rating")),
            "target_price": _clean(research.get("target_price")),
            "upside_pct": _clean(research.get("upside_pct")),
            "uzi_pass_checks": _json_text(r.get("uzi_pass_checks")),
            "uzi_dir_checks": _json_text(r.get("uzi_dir_checks")),
            "school_scores": _json_text(r.get("school_scores")),
            "top_bullish": _json_text(r.get("top_bullish")),
            "top_bearish": _json_text(r.get("top_bearish")),
            "model_invalid_flags": _json_text(r.get("model_invalid_flags")),
            "generated_at": ts,
        })
    return rows


def v2_rows_from_df(df: pd.DataFrame, rank_date: str,
                    generated_at: datetime | None = None) -> list[dict]:
    """把 stock_recommend_v2.csv 的 DataFrame 翻译成 stock_recommend_v2 行。

    CSV 的 `code` 可能是 6 位字符串也可能被解析成整数，统一补齐为 6 位。
    """
    ts = generated_at or datetime.now()
    rows: list[dict] = []
    for _, r in df.iterrows():
        code = str(r.get("code") if r.get("code") is not None else "").strip()
        if code.endswith(".0"):
            code = code[:-2]
        if not code:
            continue
        rows.append({
            "symbol": code.zfill(6),
            "rank_date": rank_date,
            "code_full": _clean(r.get("code_full")),
            "value_score": _clean(r.get("value_score")),
            "profit_score": _clean(r.get("profit_score")),
            "momentum_score": _clean(r.get("momentum_score")),
            "capital_score": _clean(r.get("capital_score")),
            "trap_risk": _clean(r.get("trap_risk")),
            "composite": _clean(r.get("composite")),
            "signal": _clean(r.get("signal")),
            "reasons": _clean(r.get("reasons")),
            "pe_ttm": _clean(r.get("pe_ttm")),
            "pb_mrq": _clean(r.get("pb_mrq")),
            "ps_ttm": _clean(r.get("ps_ttm")),
            "pcf_ttm": _clean(r.get("pcf_ttm")),
            "close": _clean(r.get("close")),
            "pct_chg": _clean(r.get("pct_chg")),
            "amount": _clean(r.get("amount")),
            "rank": _int_of(r.get("rank")),
            "generated_at": ts,
        })
    return rows


def ensure_table(conn, schema) -> None:
    """幂等建表：按 schemas.py 的 TableSchema 定义 CREATE TABLE IF NOT EXISTS。"""
    col_defs = [f"{name} {sql_type}" for name, sql_type in schema.columns]
    pk = ", ".join(schema.primary_key)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {schema.name} ("
        f"{', '.join(col_defs)}, PRIMARY KEY ({pk}))"
    )


def _upsert(conn, table: str, columns: list[str], primary_key: tuple[str, ...],
            rows: list[dict], staging: str) -> int:
    """把 rows 经临时视图按主键 UPSERT 进目标表，返回写入行数。"""
    if not rows:
        return 0
    df = pd.DataFrame(rows)[columns]
    conn.register(staging, df)
    cols = ", ".join(columns)
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in primary_key)
    conn.execute(
        f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {staging} "
        f"ON CONFLICT ({', '.join(primary_key)}) DO UPDATE SET {updates}"
    )
    conn.unregister(staging)
    return len(df)


def write_uzi_rows(conn, rows: list[dict]) -> int:
    """UPSERT UZI 复核结果到 uzi_review（主键 symbol + rec_date）。"""
    ensure_table(conn, UZI_SCHEMA)
    return _upsert(conn, TABLE_UZI_REVIEW, UZI_COLUMNS, UZI_SCHEMA.primary_key,
                   rows, "_uzi_review_rows")


def write_v2_rows(conn, rows: list[dict]) -> int:
    """UPSERT 多因子选股截面到 stock_recommend_v2（主键 symbol + rank_date）。"""
    ensure_table(conn, V2_SCHEMA)
    return _upsert(conn, TABLE_STOCK_RECOMMEND_V2, V2_COLUMNS, V2_SCHEMA.primary_key,
                   rows, "_v2_rows")


def list_uzi_dates(conn, limit: int = 60) -> list[str]:
    """返回 uzi_review 内出现过的推荐日（倒序）。"""
    rows = conn.execute(
        f"SELECT DISTINCT rec_date FROM {TABLE_UZI_REVIEW} "
        f"ORDER BY rec_date DESC LIMIT ?", [limit]
    ).fetchall()
    return [str(r[0]) for r in rows]


def query_uzi(conn, rec_date: str | None = None) -> pd.DataFrame:
    """按推荐日查询 UZI 复核结果；不传日期时取表内最新一天。"""
    if rec_date is None:
        dates = list_uzi_dates(conn, limit=1)
        if not dates:
            return pd.DataFrame()
        rec_date = dates[0]
    return conn.execute(
        f"SELECT * FROM {TABLE_UZI_REVIEW} WHERE rec_date = ? "
        f"ORDER BY uzi_consensus DESC NULLS LAST", [rec_date]
    ).df()


def query_v2(conn, rank_date: str | None = None, limit: int = 0) -> pd.DataFrame:
    """按基准日查询多因子选股截面（按 rank 升序）；limit=0 表示不限。"""
    if rank_date is None:
        row = conn.execute(
            f"SELECT MAX(rank_date) FROM {TABLE_STOCK_RECOMMEND_V2}"
        ).fetchone()
        if not row or row[0] is None:
            return pd.DataFrame()
        rank_date = str(row[0])
    sql = (f"SELECT * FROM {TABLE_STOCK_RECOMMEND_V2} WHERE rank_date = ? "
           f"ORDER BY rank NULLS LAST")
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, [rank_date]).df()


def latest_trade_date(conn) -> str | None:
    """取 bars_1d 最新交易日（用于推断 CSV 的 rank_date）。"""
    row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
    return None if not row or row[0] is None else str(row[0])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 UZI JSON / 选股 CSV 结果落库到 DuckDB")
    parser.add_argument("--uzi-json", help="UZI 评估 JSON 路径，缺省 data/_uzi_review/uzi_eval.json")
    parser.add_argument("--v2-csv", help="多因子选股 CSV 路径，缺省 data/stock_recommend_v2.csv")
    parser.add_argument("--date", help="推荐日 / 基准日 YYYY-MM-DD，缺省按文件或库内最新交易日推断")
    parser.add_argument("--apply", action="store_true", help="写入 DuckDB；缺省只统计")
    args = parser.parse_args(argv)

    uzi_path = Path(args.uzi_json) if args.uzi_json else _ROOT / "data" / "_uzi_review" / "uzi_eval.json"
    v2_path = Path(args.v2_csv) if args.v2_csv else _ROOT / "data" / "stock_recommend_v2.csv"
    want_uzi = args.uzi_json is not None or (uzi_path.exists() and args.v2_csv is None)
    want_v2 = args.v2_csv is not None or (v2_path.exists() and args.uzi_json is None)

    with connect(read_only=True) as conn:
        default_date = args.date or latest_trade_date(conn)

    if want_uzi and uzi_path.exists():
        meta_path = uzi_path.parent / "uzi_eval_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        rec_date = args.date or meta.get("rec_date") or default_date
        if not rec_date:
            print("❌ 无法确定 UZI 推荐日，请用 --date 指定", flush=True)
            return 2
        gen = meta.get("generated_at")
        ts = datetime.fromisoformat(gen) if gen else datetime.now()
        payload = json.loads(uzi_path.read_text(encoding="utf-8"))
        uzi_rows = uzi_rows_from_payload(payload, rec_date, ts)
        print(f"UZI  {rec_date} · {uzi_path.name} · 待写 {len(uzi_rows)} 行", flush=True)
        if args.apply and uzi_rows:
            with connect() as conn:
                n = write_uzi_rows(conn, uzi_rows)
            print(f"[APPLY] {rec_date} 写入 {n} 行 -> {TABLE_UZI_REVIEW}", flush=True)

    if want_v2 and v2_path.exists():
        rank_date = args.date or default_date
        if not rank_date:
            print("❌ 无法确定选股基准日，请用 --date 指定", flush=True)
            return 2
        df = pd.read_csv(v2_path)
        v2_rows = v2_rows_from_df(df, rank_date)
        print(f"V2   {rank_date} · {v2_path.name} · 待写 {len(v2_rows)} 行", flush=True)
        if args.apply and v2_rows:
            with connect() as conn:
                n = write_v2_rows(conn, v2_rows)
            print(f"[APPLY] {rank_date} 写入 {n} 行 -> {TABLE_STOCK_RECOMMEND_V2}", flush=True)

    if not args.apply:
        print("\n[DRY-RUN] 未写库；加 --apply 落库。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())