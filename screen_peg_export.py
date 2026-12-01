"""screen_peg_export.py — PEG 优先口径的全市场选股 + CSV 导出

【01 模块定位】
  层归属：应用层（选股与输出），与 `export_recommend_csv.py` 同层、口径不同。
  上游依赖：`stockx.db.get_connection()`（PRM 20-10）、
           `stockx.hard_constraints`（C1–C7 闸门唯一实现，SSM 05）、
           本地表 `securities` / `bars_1d` / `valuation` / `peg_valuation` /
           `profit_forecast` / `ff_daily` / `margin` / `holder_number` /
           `lockup_expiry` / `hot_stocks` / `concept_blocks`、
           东财龙虎榜 `RPT_DAILYBILLBOARD_DETAILSNEW`（走内置限流 `em_get()`）、
           同花顺强势股归因 `getharden`。
  下游引用：人工决策；产出 `data/a_stock_peg_screen_{date}.csv`；
           DuckDB `lhb_detail` / `screen_peg_result` / `hot_stocks`（落盘后其他
           应用可直接查库，不必再实时打东财/同花顺接口）。

【02 作用与目的】
  在「硬约束闸门已通过」的集合内，再叠加用户指定的六条附加闸门，
  按「PEG<1 优先 → 消化年数<2 年 → 题材热度 → 北向标的」四段排序，
  导出含 13 列的 CSV，供人工复核。

  附加闸门（叠加在 C1–C7 之后，SSM 00-30：硬约束是入场券）：
    1. 机构覆盖 ≥ `MIN_ANALYSTS`（`profit_forecast` 最新一期分析师数）；
    2. 近 `FLOW_WINDOW_DAYS` 日主力净流入 > `FLOW_MIN_YI` 且窗口内数据不缺日；
    3. 近 `LHB_WINDOW_DAYS` 日至少上龙虎榜 `LHB_MIN_TIMES` 次；
    4. 未来 `UNLOCK_WINDOW_DAYS` 天解禁比例 < `UNLOCK_MAX_RATIO_PCT`；
    5. 两融余额 > 0（缺失即淘汰）；
    6. 股东户数环比为负（筹码集中），缺失即淘汰。

【03 输入 / 输出】
  CLI：`python screen_peg_export.py [--date YYYY-MM-DD] [--out PATH] [--no-persist]`
  输出：① CSV（utf-8-sig，Excel 直开不乱码），列顺序见 `COLUMNS`；
        ② DuckDB 三张表 —— `lhb_detail`（近端龙虎榜明细，按窗口整体替换）、
           `screen_peg_result`（本日最终名单 + rank + 生成时间）、
           `hot_stocks`（当日同花顺题材归因，并镜像 SQLite）。
  控制台：各闸门覆盖数 + 逐条淘汰归因 + 漏斗统计 + Top15 预览。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **基准日必须显式传 `--date`**：默认取 `bars_1d` 最新日，不猜「T-1 工作日」
    （避免节假日空跑，PRM 20-30）；
  - **消化年数**：`log(PE_TTM / PE_ANCHOR) / log(1 + EPS 同比增速)`，
    `PE_TTM <= PE_ANCHOR` 直接记 0（已在目标锚下方，无需消化）；
    增速 ≤ 0 或 PE ≤ 0 时记空（fail-closed，不插值）；
  - **PEG 取库内 `peg_valuation` 最新 `calc_date`**，不在本脚本内重算
    （口径一致性，SSM 20-40）；
  - **排序四段**：`PEG<1` → `消化年数<2` → 题材标签条数降序 → 沪深股通标的优先；
    末段同分按 PEG 升序、代码升序，保证结果可复现；
  - **题材标签三级回退**：当日同花顺归因 → 库内 `hot_stocks` → `concept_blocks` 概念名前 4；
  - **解禁比例单位自适应**：`unlock_ratio <= 1` 视为小数（×100），否则按百分数；
  - **fail-closed**：任一附加闸门字段缺失即淘汰，不默认通过（SSM 10-10）。

【05 限制与已知缺陷】
  - **龙虎榜为近端窗口而非全历史**：`LHB_WINDOW_DAYS` 内未上榜即淘汰，
    会把「质地好但近期无游资参与」的标的整批筛掉，是本脚本最紧的一条闸门；
  - **机构覆盖取 `profit_forecast` 最新一期**：`retrieved_date` 相同时按
    `fiscal_year` 升序取，若同股多期并存，取的是最早年度而非最新年度；
  - **北向只用「是否沪深股通标的」代理**：`concept_blocks` 的板块归属不等于
    当日净买入方向，真实方向需 `hsgt_flow`，本脚本未接入；
  - **`em_get()` 的分页上限 12 页 × 500 条**：龙虎榜超过 6000 条明细的窗口会截断
    （当前 60 日实测 2403 条，未触发）；
  - **同花顺接口无重试**：`errocode != 0` 时静默返回空，题材退化为概念名；
  - **股东户数覆盖依赖披露节奏**：季报窗口内覆盖广、窗口外大面积缺失，
    该闸门在披露淡季淘汰率会显著抬高；
  - **不做涨停/连板/量能判定**：本脚本只做估值与资金面截面，技术面见
    `stock_screener_v3.py`；
  - **`lhb_detail.seq` 依赖上游返回顺序**：同股同日多条明细的 seq 在重跑时可能
    变化，故落盘采用「按窗口先 DELETE 再插入」而非纯主键覆盖；跨源比对不要用 seq。

【06 维护指引】
  - 改阈值 → 只改本文件顶部常量区（PRM 20-40），并在 `docs/CHANGELOG.md` 记录；
  - 改硬约束 → 只改 `stockx/hard_constraints.py`，本脚本不复制判定逻辑（SSM 25-60）；
  - 新增输出列 → 同时改 `COLUMNS` 与 `rows` 字典，并在 `docs/architecture.md`
    7.4 的产出说明中同步列清单；
  - 运行：`python screen_peg_export.py --date 2026-11-09`
    （前置：当日 `bars_1d` / `valuation` / `ff_daily` / `peg_valuation` 已同步完成）。
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import requests

from stockx import hard_constraints as hc
from stockx.db import get_connection
from stockx.m1_data.migrate import ensure_tables
from stockx.m1_data.schemas import TABLE_LHB_DETAIL, TABLE_SCREEN_PEG_RESULT
from stockx.sqlite_mirror import mirror_rows

MIN_ANALYSTS = 3
FLOW_WINDOW_DAYS = 5
FLOW_MIN_YI = 0.0
LHB_WINDOW_DAYS = 60
LHB_MIN_TIMES = 1
UNLOCK_WINDOW_DAYS = 90
UNLOCK_MAX_RATIO_PCT = 3.0
MIN_AMOUNT_WAN = 1000.0
HOLDER_MAX_AGE_DAYS = 200
PE_ANCHOR = 30.0
PEG_PREF_MAX = 1.0
DIGEST_PREF_MAX = 2.0
TAG_CONCEPT_LIMIT = 4
TOP_PREVIEW = 15
LHB_MAX_PAGES = 12
LHB_PAGE_SIZE = 500
LHB_SOURCE = "eastmoney"
HOT_SOURCE = "ths_getharden"

EM_DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
THS_HOT = ("http://zx.10jqka.com.cn/event/api/getharden/date/{d}"
           "/orderby/date/orderway/desc/charset/GBK/")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

COLUMNS = ["代码", "名称", "最新价", "PE_TTM", "PEG", "消化年数", "机构覆盖",
           "题材标签", "主力净流入(亿)", "龙虎榜次数", "解禁预警", "两融余额(亿)",
           "股东户数环比%"]

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA})
_LAST_CALL = [0.0]


def em_get(url: str, params=None, timeout: int = 25):
    """东财统一限流入口：串行 + 抖动 + 会话复用（防 IP 级封禁）。"""
    wait = 1.2 - (time.time() - _LAST_CALL[0])
    if wait > 0:
        time.sleep(wait + random.uniform(0.1, 0.4))
    try:
        return _SESSION.get(url, params=params, timeout=timeout)
    finally:
        _LAST_CALL[0] = time.time()


def to_float(raw):
    """东财字段宽松转 float：空串/None/'-' 一律 None（不插值、不补零）。"""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if text in ("", "-", "None", "nan", "null", "NaN"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def fetch_lhb(begin: str, end: str) -> tuple[dict[str, int], list[dict]]:
    """近端龙虎榜：返回（上榜次数, 明细行）。

    上榜次数按 (代码, 交易日) 去重 —— 同一标的同日可因不同原因多次上榜，
    明细行按 (代码, 交易日) 组内序号 seq 区分，主键 (symbol, trade_date, seq)。
    """
    seen = set()
    details: list[dict] = []
    seq_map: dict[tuple[str, str], int] = {}
    page = 1
    while page <= LHB_MAX_PAGES:
        params = {"reportName": "RPT_DAILYBILLBOARD_DETAILSNEW", "columns": "ALL",
                  "filter": f"(TRADE_DATE>='{begin}')(TRADE_DATE<='{end}')",
                  "pageNumber": str(page), "pageSize": str(LHB_PAGE_SIZE),
                  "sortColumns": "TRADE_DATE", "sortTypes": "-1",
                  "source": "WEB", "client": "WEB"}
        try:
            resp = em_get(EM_DATACENTER, params=params)
            resp.encoding = "utf-8"
            payload = resp.json()
        except Exception as exc:
            print(f"  [LHB] page{page} 失败: {exc}")
            break
        result = payload.get("result") or {}
        rows = result.get("data") or []
        if not rows:
            break
        for row in rows:
            code = str(row.get("SECURITY_CODE") or "")
            day = str(row.get("TRADE_DATE") or "")[:10]
            if not code or not day:
                continue
            seen.add((code, day))
            key = (code, day)
            seq_map[key] = seq_map.get(key, 0) + 1
            details.append({
                "symbol": code,
                "trade_date": day,
                "seq": seq_map[key],
                "name": row.get("SECURITY_NAME_ABBR"),
                "close": to_float(row.get("CLOSE_PRICE")),
                "change_pct": to_float(row.get("CHANGE_RATE")),
                "turnover_rate": to_float(row.get("TURNOVERRATE")),
                "net_buy_amt": to_float(row.get("BILLBOARD_NET_AMT")),
                "buy_amt": to_float(row.get("BILLBOARD_BUY_AMT")),
                "sell_amt": to_float(row.get("BILLBOARD_SELL_AMT")),
                "deal_amt": to_float(row.get("BILLBOARD_DEAL_AMT")),
                "reason": row.get("EXPLANATION"),
                "explain": row.get("EXPLAIN"),
                "market": row.get("MARKET"),
                "source": LHB_SOURCE,
            })
        if page >= (result.get("pages") or 1):
            break
        page += 1
    counts: dict[str, int] = {}
    for code, _day in seen:
        counts[code] = counts.get(code, 0) + 1
    print(f"  [LHB] {begin}~{end}: 去重 {len(seen)} 条, 明细 {len(details)} 行, "
          f"覆盖 {len(counts)} 只")
    return counts, details


def ths_hot_tags(day: str) -> dict[str, str]:
    """同花顺强势股题材归因（人工运营 tags）。"""
    try:
        payload = requests.get(THS_HOT.format(d=day),
                               headers={"User-Agent": UA}, timeout=12).json()
    except Exception as exc:
        print(f"  [THS] 请求失败: {exc}")
        return {}
    if payload.get("errocode", 0) != 0:
        print(f"  [THS] errocode={payload.get('errocode')} msg={payload.get('errormsg')}")
        return {}
    out = {}
    for row in (payload.get("data") or []):
        code = str(row.get("code") or "").zfill(6)
        reason = str(row.get("reason") or "").strip()
        if code and reason:
            out[code] = reason
    print(f"  [THS] {day} 强势股归因 {len(out)} 只")
    return out


def digest_years(pe, growth_pct):
    """以 PE_ANCHOR 为目标锚，按 EPS 复合增速反推估值消化年数。"""
    if pe is None or pe <= 0:
        return None
    if pe <= PE_ANCHOR:
        return 0.0
    if growth_pct is None:
        return None
    growth = growth_pct / 100.0
    if growth <= 0:
        return None
    return math.log(pe / PE_ANCHOR) / math.log(1 + growth)


def resolve_date(db, override: str | None) -> str:
    if override:
        return override
    latest = db.execute("SELECT MAX(date) FROM bars_1d").fetchone()[0]
    return str(latest)


def load_base(db, trade_date: str):
    """一次性预加载全部截面数据，把 O(N) 次查询压成 O(表数) 次。"""
    info = {r[0]: (r[1], r[2], r[3], r[4]) for r in db.execute(
        "SELECT symbol, name, industry, status, delist_date FROM securities").fetchall()}

    bars = {r[0]: r for r in db.execute(
        "SELECT symbol, close, volume, amount FROM bars_1d "
        "WHERE date = CAST(? AS DATE)", (trade_date,)).fetchall()}

    peg_date = db.execute("SELECT MAX(calc_date) FROM peg_valuation").fetchone()[0]
    peg = {r[0]: (r[1], r[2]) for r in db.execute(
        "SELECT symbol, peg, eps_yoy FROM peg_valuation WHERE calc_date = ?",
        (peg_date,)).fetchall()}
    print(f"[peg] calc_date={peg_date} 覆盖 {len(peg)} 只")

    analysts = {r[0]: r[1] for r in db.execute("""
        SELECT symbol, analysts FROM (
            SELECT symbol, analysts,
                   ROW_NUMBER() OVER (PARTITION BY symbol
                                      ORDER BY retrieved_date DESC, fiscal_year ASC) rn
            FROM profit_forecast
        ) WHERE rn = 1
    """).fetchall()}
    print(f"[coverage] 机构覆盖 {len(analysts)} 只")

    flow = {r[0]: (r[1], r[2]) for r in db.execute(f"""
        SELECT code, SUM(main_amount), COUNT(*) FROM (
            SELECT code, main_amount,
                   ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) rn
            FROM ff_daily WHERE date <= CAST('{trade_date}' AS DATE)
        ) WHERE rn <= {FLOW_WINDOW_DAYS} GROUP BY code
    """).fetchall()}
    print(f"[flow] 近{FLOW_WINDOW_DAYS}日资金流覆盖 {len(flow)} 只")

    margin = {r[0]: (r[1], str(r[2])) for r in db.execute("""
        SELECT symbol, margin_balance, date FROM (
            SELECT symbol, margin_balance, date,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
            FROM margin
        ) WHERE rn = 1
    """).fetchall()}
    print(f"[margin] 两融覆盖 {len(margin)} 只")

    holder = {r[0]: (r[1], str(r[2])) for r in db.execute(f"""
        SELECT symbol, change_ratio, report_date FROM (
            SELECT symbol, change_ratio, report_date,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY report_date DESC) rn
            FROM holder_number
            WHERE report_date >= CAST('{trade_date}' AS DATE) - INTERVAL {HOLDER_MAX_AGE_DAYS} DAY
        ) WHERE rn = 1
    """).fetchall()}
    print(f"[holder] 股东户数覆盖 {len(holder)} 只")

    lockup = {r[0]: (str(r[1]), r[2]) for r in db.execute(f"""
        SELECT symbol, MIN(unlock_date), SUM(unlock_ratio) FROM lockup_expiry
        WHERE unlock_date >= CAST('{trade_date}' AS DATE)
          AND unlock_date <= CAST('{trade_date}' AS DATE) + INTERVAL {UNLOCK_WINDOW_DAYS} DAY
        GROUP BY symbol
    """).fetchall()}
    print(f"[lockup] 未来{UNLOCK_WINDOW_DAYS}天解禁涉及 {len(lockup)} 只")

    hot_date = db.execute("SELECT MAX(date) FROM hot_stocks").fetchone()[0]
    hot = {r[0]: r[1] for r in db.execute(
        "SELECT symbol, topic_tags FROM hot_stocks WHERE date = ?", (hot_date,)).fetchall()
        if r[1]}
    print(f"[tags] 库内题材 {hot_date} 覆盖 {len(hot)} 只")

    concepts: dict[str, list[str]] = {}
    for symbol, kind, name in db.execute(
            "SELECT symbol, concept_type, concept_name FROM concept_blocks").fetchall():
        if kind == "concept" and name:
            concepts.setdefault(symbol, []).append(name)
    print(f"[concept] 概念覆盖 {len(concepts)} 只")

    north = {r[0] for r in db.execute(
        "SELECT DISTINCT symbol FROM concept_blocks "
        "WHERE concept_name IN ('沪股通', '深股通')").fetchall()}
    print(f"[north] 沪深股通标的 {len(north)} 只")

    return dict(info=info, bars=bars, peg=peg, analysts=analysts, flow=flow,
                margin=margin, holder=holder, lockup=lockup, hot=hot,
                concepts=concepts, north=north)


def build_universe(info, bars) -> list[str]:
    """剔除 ST / 停牌 / 僵尸报价 / 退市标的，只留可交易 A 股。"""
    universe = []
    for code, (name, _industry, status, delist) in info.items():
        if status != 1 or delist is not None:
            continue
        if code[:1] in ("4", "8") or code[:2] == "92":
            continue
        if "ST" in (name or ""):
            continue
        bar = bars.get(code)
        if not bar:
            continue
        close, volume, amount = bar[1], bar[2], bar[3]
        if not close or close <= 0 or not volume or volume <= 0:
            continue
        if not amount or amount < MIN_AMOUNT_WAN * 10000:
            continue
        universe.append(code)
    return universe


def unlock_ratio_pct(raw):
    """解禁比例单位自适应：<=1 视为小数，否则按百分数。"""
    if raw is None:
        return None
    return raw * 100 if raw <= 1 else raw


def persist_to_db(trade_date: str, rows: list[dict], lhb_details: list[dict],
                  tags_today: dict[str, str], begin: str) -> None:
    """把本轮全部产出落到 DuckDB（lhb_detail / screen_peg_result / hot_stocks）。

    写入口径：先按「批次范围」DELETE 再 INSERT OR REPLACE —— 明细的 seq 依赖
    上游返回顺序，只靠主键覆盖会在重跑时留下上一次的残留序号行。
    """
    hot_cols = ["symbol", "date", "topic_tags", "source", "reason",
                "rank", "popularity"]
    hot_rows = [(code, trade_date, tags, HOT_SOURCE, tags, None, None)
                for code, tags in tags_today.items()]

    lhb_cols = ["symbol", "trade_date", "seq", "name", "close", "change_pct",
                "turnover_rate", "net_buy_amt", "buy_amt", "sell_amt",
                "deal_amt", "reason", "explain", "market", "source"]
    lhb_rows = [tuple(row[col] for col in lhb_cols) for row in lhb_details]

    res_cols = ["symbol", "trade_date", "name", "price", "pe_ttm", "peg",
                "digest_years", "analyst_count", "topic_tags", "main_net_inflow",
                "lhb_times", "lockup_warning", "margin_balance",
                "holder_change_pct", "rank", "generated_at"]
    generated_at = f"{trade_date} {time.strftime('%H:%M:%S')}"
    res_rows = []
    for idx, row in enumerate(rows, start=1):
        res_rows.append((
            row["代码"], trade_date, row["名称"], row["最新价"],
            row["PE_TTM"] or None, row["PEG"] or None,
            row["消化年数"] or None, row["机构覆盖"] or None,
            row["题材标签"], (row["主力净流入(亿)"] or 0) * 1e8,
            row["龙虎榜次数"], row["解禁预警"],
            (row["两融余额(亿)"] or 0) * 1e8, row["股东户数环比%"],
            idx, generated_at,
        ))

    conn = get_connection()
    try:
        ensure_tables(conn, [TABLE_LHB_DETAIL, TABLE_SCREEN_PEG_RESULT])
        conn.execute("DELETE FROM lhb_detail WHERE trade_date >= ? "
                     "AND trade_date <= ?", [begin, trade_date])
        if lhb_rows:
            conn.executemany(
                f"INSERT OR REPLACE INTO lhb_detail ({', '.join(lhb_cols)}) "
                f"VALUES ({', '.join(['?'] * len(lhb_cols))})", lhb_rows)
        conn.execute("DELETE FROM screen_peg_result WHERE trade_date = ?",
                     [trade_date])
        if res_rows:
            conn.executemany(
                f"INSERT OR REPLACE INTO screen_peg_result ({', '.join(res_cols)}) "
                f"VALUES ({', '.join(['?'] * len(res_cols))})", res_rows)
        if hot_rows:
            conn.executemany(
                f"INSERT OR REPLACE INTO hot_stocks ({', '.join(hot_cols)}) "
                f"VALUES ({', '.join(['?'] * len(hot_cols))})", hot_rows)
        print(f"  [db] lhb_detail +{len(lhb_rows)} 行（{begin}~{trade_date} 整体替换）")
        print(f"  [db] screen_peg_result {len(res_rows)} 行（{trade_date}）")
        print(f"  [db] hot_stocks {len(hot_rows)} 行（{trade_date}）")
    finally:
        conn.close()

    mirror_rows("hot_stocks", hot_cols, hot_rows, quiet=True)
    print("  [db] SQLite 镜像 hot_stocks 已同步")


def main():
    parser = argparse.ArgumentParser(description="PEG 优先口径选股并导出 CSV")
    parser.add_argument("--date", help="基准日 YYYY-MM-DD，默认 bars_1d 最新日")
    parser.add_argument("--out", help="输出 CSV 路径，默认 data/a_stock_peg_screen_{date}.csv")
    parser.add_argument("--no-persist", action="store_true",
                        help="只出 CSV，不写 DuckDB（默认写库）")
    args = parser.parse_args()

    db = get_connection(read_only=True)
    trade_date = resolve_date(db, args.date)
    base_date = date.fromisoformat(trade_date)
    out_path = args.out or f"data/a_stock_peg_screen_{trade_date.replace('-', '')}.csv"
    print(f"[date] 基准日 {trade_date} → {out_path}")

    data = load_base(db, trade_date)
    universe = build_universe(data["info"], data["bars"])
    print(f"[universe] 剔除ST/停牌/僵尸报价/退市后 {len(universe)} 只")

    snapshots = hc.load_snapshot(db, trade_date, universe)
    gate = hc.apply_hard_constraints(db, trade_date, universe, snapshot=snapshots)
    print(f"[gate] C1-C7 通过 {len(gate.passed)} 只")
    for line in gate.audit_lines():
        print(line)

    begin = (base_date - timedelta(days=LHB_WINDOW_DAYS)).isoformat()
    lhb, lhb_details = fetch_lhb(begin, trade_date)
    tags_today = ths_hot_tags(trade_date)

    passed, rejects, funnel = [], {}, {}
    for code in gate.passed:
        reasons = []
        analysts = data["analysts"].get(code)
        if analysts is None or analysts < MIN_ANALYSTS:
            reasons.append(f"机构覆盖不足({analysts})")
        flow = data["flow"].get(code)
        if flow is None or flow[1] < FLOW_WINDOW_DAYS:
            reasons.append("资金流缺失")
        elif (flow[0] or 0) <= FLOW_MIN_YI * 1e8:
            reasons.append(f"近{FLOW_WINDOW_DAYS}日主力净流出({(flow[0] or 0) / 1e8:.2f}亿)")
        if lhb.get(code, 0) < LHB_MIN_TIMES:
            reasons.append(f"近{LHB_WINDOW_DAYS}日无龙虎榜")
        lock = data["lockup"].get(code)
        if lock:
            ratio_pct = unlock_ratio_pct(lock[1])
            if ratio_pct is not None and ratio_pct >= UNLOCK_MAX_RATIO_PCT:
                reasons.append(f"未来{UNLOCK_WINDOW_DAYS}天解禁{ratio_pct:.1f}%")
        margin = data["margin"].get(code)
        if margin is None or not margin[0] or margin[0] <= 0:
            reasons.append("两融余额缺失/为零")
        holder = data["holder"].get(code)
        if holder is None or holder[0] is None:
            reasons.append("股东户数缺失")
        elif holder[0] >= 0:
            reasons.append(f"股东户数环比增{holder[0]:.2f}%")
        if reasons:
            rejects[code] = reasons
        else:
            passed.append(code)
    print(f"[extra] 叠加六条附加闸门后 {len(passed)} 只")

    for label, keyword in [("机构覆盖", "机构覆盖"), ("资金流", "主力净"),
                           ("龙虎榜", "龙虎榜"), ("解禁", "解禁"),
                           ("两融", "两融"), ("股东户数", "股东户数")]:
        hit = sum(1 for rs in rejects.values() if any(keyword in x for x in rs))
        funnel[label] = hit
        print(f"    {label} 命中 {hit} 只")

    rows = []
    for code in passed:
        snap = snapshots[code]
        name = data["info"][code][0]
        bar = data["bars"][code]
        peg_row = data["peg"].get(code)
        peg = peg_row[0] if peg_row else None
        growth = peg_row[1] if peg_row else None
        digest = digest_years(snap.pe_ttm, growth)
        tags = (tags_today.get(code) or data["hot"].get(code)
                or "+".join(data["concepts"].get(code, [])[:TAG_CONCEPT_LIMIT]))
        heat = len([x for x in tags.split("+") if x.strip()])
        lock = data["lockup"].get(code)
        lock_text = "无"
        if lock:
            ratio_pct = unlock_ratio_pct(lock[1])
            lock_text = (f"{lock[0]} 解禁{ratio_pct:.1f}%"
                         if ratio_pct is not None else f"{lock[0]} 解禁")
        margin = data["margin"].get(code)
        holder = data["holder"].get(code)
        flow = data["flow"].get(code)
        rows.append({
            "代码": code,
            "名称": name,
            "最新价": round(bar[1], 2),
            "PE_TTM": round(snap.pe_ttm, 2) if snap.pe_ttm else "",
            "PEG": round(peg, 2) if peg is not None else "",
            "消化年数": round(digest, 2) if digest is not None else "",
            "机构覆盖": data["analysts"].get(code, ""),
            "题材标签": tags,
            "主力净流入(亿)": round((flow[0] or 0) / 1e8, 3),
            "龙虎榜次数": lhb.get(code, 0),
            "解禁预警": lock_text,
            "两融余额(亿)": round((margin[0] or 0) / 1e8, 3),
            "股东户数环比%": round(holder[0], 2),
            "_tier_peg": 0 if (peg is not None and peg < PEG_PREF_MAX) else 1,
            "_tier_digest": 0 if (digest is not None and digest < DIGEST_PREF_MAX) else 1,
            "_heat": heat,
            "_north": 1 if code in data["north"] else 0,
            "_peg": peg if peg is not None else 99.0,
        })

    rows.sort(key=lambda r: (r["_tier_peg"], r["_tier_digest"], -r["_heat"],
                             -r["_north"], r["_peg"], r["代码"]))

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    print(f"\n[out] {out_path} 共 {len(rows)} 行")
    for row in rows[:TOP_PREVIEW]:
        print(f"  {row['代码']} {row['名称']} 价{row['最新价']} PE{row['PE_TTM']} "
              f"PEG{row['PEG']} 消化{row['消化年数']} 覆盖{row['机构覆盖']} "
              f"龙虎{row['龙虎榜次数']} | {str(row['题材标签'])[:40]}")
    db.close()

    if args.no_persist:
        print("[db] 已跳过落盘（--no-persist）")
        return
    persist_to_db(trade_date, rows, lhb_details, tags_today, begin)


if __name__ == "__main__":
    main()