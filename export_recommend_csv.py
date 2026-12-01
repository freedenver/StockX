"""export_recommend_csv.py — 双风格（价值 / 动量）推荐榜 CSV 导出工具

【01 模块定位】
  层归属：v3 选股链路的**展示层导出**（读 DuckDB → 写 2 个 CSV，不写库）。
  上游依赖：`stockx.db.get_connection`（只读，PRM 20-10）、
           `stock_screener_v3` 的三个打分函数
           （`score_market` / `score_fundamentals` / `score_sentiment` /
           `score_to_rating`）。
  下游引用：人工查看 / Excel 打开；与 `stock_recommend_v2.py` 的 CSV 输出**并列**
           （格式继承其规范）。

【02 作用与目的】
  同一次全市场扫描，产出**两种投资风格**的榜单（各一份 CSV）：
    1. `data/a_stock_value_recommend.csv`    — 价值风格（PE/PB/PEG/基本面）；
    2. `data/a_stock_momentum_recommend.csv` — 动量风格（趋势/量价/涨停/资金流）。

  为什么分两份而不是一份带风格列：
    两种风格的**入选理由与排序键完全不同**，合并会让下游（Excel 筛选、
    企微推送）必须再拆一次；分开导出是**消费侧驱动**的设计。

  **价值综合分（`value_comp`）构成**：
    `f_s * 0.6 + pg + pp + gr`
    - `f_s`：基本面得分（权重 0.6，主导项）
    - `pg`：PEG 分档加分（20 / 15 / 8 / 3）
    - `pp`：PE 分档加分（10 / 8 / 5 / 3 / 1）
    - `gr`：利润增长分档加分（10 / 8 / 5 / 3 / 0）

  **动量综合分（`momentum_comp`）构成**：
    `m_s * 0.4 + s_s * 0.3 + hb + tp + pt`
    - `m_s`：技术面得分（0.4）、`s_s`：情绪面得分（0.3）
    - `hb`：涨停加成（10 / 0）、`tp`：换手分档（10/8/5/2）
    - `pt`：当日涨跌分档（10/8/5/2）

  设计要点：
    - **全量预加载 6 张映射表**（`info_map` / `val_map` / `peg_map` / `hot_set` /
      `bars_map` / `flow_map`），把「逐只股票 N 次查询」压成「每表 1 次查询」；
    - **`code_full()` 手工拼市场前缀**：`6` 开头 → `SH`，其余 → `SZ`
      （**不区分北交所，因候选池已排除 4/8/92 开头**）。

【03 输入 / 输出】
  输入：DuckDB 的 `daily_kline` / `stock_info` / `daily_valuation` /
       `peg_valuation` / `hot_stocks` / `capital_flow`。
  输出：两份 CSV（`utf-8-sig`，Excel 兼容）+ 控制台 Top-10 摘要 + 评级分布。
  退出码：恒 0（无异常处理，异常即崩，见 05 节）。

【04 关键口径】
  - **基准日选取**：`daily_kline` 按日期倒序取 5 天，**选第一个 `COUNT(DISTINCT code) >= 1000` 的日子**
    （跳过数据不全的半成品日）；5 天内都不足 1000 则退化为 `rows[0][0]`（最新日）；
  - **候选池排除规则**：`name NOT LIKE '%ST%'`（含 `*ST`）、
    `code NOT LIKE '4%'/'8%'/'92%'`（**排除北交所**）、`close > 0 且 < 2000`、
    `turn` / `pct_chg` 非空；
  - **估值取「`date <= trade_date` 的最近一行」**（`ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC)`）：
    即**回退口径**（SSM 10-20：当日缺失回退最近可得日）；
  - **`peg_map` 取全表不做日期过滤**（`peg_valuation` 只有最新一批 `calc_date`）；
  - **`main_net_inflow` 单位换算**：库里是元，CSV 输出 `main_net_raw / 1e8` → **亿元**；
  - **打分函数异常降级为 50 分**：`except Exception: m_s, m_d = 50.0, {}`
    —— 中性分兜底（**违反 fail-closed**，见 05 节）；
  - **排序键**：`value_composite` / `momentum_composite` 降序；
  - **`pe_ttm` 为 `None` 时打印 `N/A`**（摘要用 `if r['pe_ttm']` 判断，
    **`0` 也会被判为 `N/A`**，属已知边界缺陷）。

【05 限制与已知缺陷】
  - **打分函数异常降级为 50 分（严重，违反 SSM 10-10 fail-closed）**：
    数据缺失 / 计算失败被伪装成「中性 50 分」，**仍会进入榜单并参与排名**
    —— 与「缺失即淘汰」的项目铁律直接冲突。
  - **`code_full()` 硬编码 `SH_PREFIX = {'6'}`**：科创 688 / 沪主板 60x 都对，
    但**北交所 4/8 开头会被误标为 `SZ`**（当前靠候选池排除规避，属隐式依赖）。
  - **无异常处理**：任何 SQL 失败 / CSV 写入失败直接抛栈，无降级、无日志文件。
  - **`if r['pe_ttm']` 把 0 判为假**：`PE=0` 在摘要里显示 `N/A`（值本身无意义，
    但显示逻辑不严谨）。
  - **`peg_map` 忽略 `calc_date`**：若 `peg_valuation` 有多批 `calc_date`，
    读到的是**行序最后写入**的那批，不是 `trade_date` 对应的那批
    —— 结果依赖写入顺序，**非 point-in-time**。
  - **`hot_stocks` 只查当日**（`date = trade_date`），无回退：
    当日无涨停数据时 `hot_set` 为空，动量分全部少 10 分（**静默降权**）。
  - **`daily_valuation` 回退无窗口上限**：`date <= trade_date` 取最近一行，
    若某股估值停更一年，仍会取到一年前的 PE/PB（**违反 SSM 10-20 的
    `LOOKBACK_DAYS` 窗口约束**）。
  - **与 `stock_recommend_v2.py` 打分口径重复**：本脚本的价值/动量分档阈值
    是**内联硬编码**（20/15/8/3、10/8/5/3/1 等），与 SSM 20-20 的
    `volume_regime_score()` 统一分档**并行两套**，违反 SSM 20-40 口径一致性。
  - **`print` 中文对齐用 `:<10`**：中文字符宽度为 2，列会错位（观感问题）。
  - **硬编码绝对路径** `BASE = Path(r'd:/Python/StockX')`。

【06 维护指引】
  - **必修**：打分异常降级改为「记录失败并剔除该标的」（fail-closed）。
  - **必修**：`peg_map` 按 `calc_date <= trade_date` 取最近一批。
  - **必修**：`daily_valuation` 回退加窗口上限（与 `LOOKBACK_DAYS` 对齐）。
  - 分档阈值 → 按 SSM 20-40 **应**复用 `stockx/strategy_screens.py` 或
    `hard_constraints.py` 的常量，禁止内联第二套。
  - 若本脚本与 `stock_recommend_v2.py` 功能重叠 → 建议**择一保留**，
    并在 `docs/architecture.md` 记录取舍（PRM 10-10）。
"""
from __future__ import annotations
import csv, time, sys
from pathlib import Path
from datetime import datetime
from collections import OrderedDict
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from stockx.db import get_connection

BASE = Path(r'd:\Python\StockX')
VALUE_CSV   = BASE / 'data' / 'a_stock_value_recommend.csv'
MOMENTUM_CSV = BASE / 'data' / 'a_stock_momentum_recommend.csv'

from stock_screener_v3 import (
    score_market, score_fundamentals, score_sentiment,
    score_to_rating,
)

VALUE_COLUMNS = OrderedDict([
    ("代码", "code"), ("code_full", "code_full"), ("名称", "name"),
    ("行业", "industry"), ("现价", "close"), ("涨跌%", "pct_chg"),
    ("PE_TTM", "pe_ttm"), ("PB_MRQ", "pb_mrq"), ("PEG", "peg"),
    ("利润增%", "eps_yoy"), ("基本面得分", "fundamentals_score"),
    ("价值综合", "value_composite"), ("评级", "rating"), ("入选理由", "reasons"),
])

MOMENTUM_COLUMNS = OrderedDict([
    ("代码", "code"), ("code_full", "code_full"), ("名称", "name"),
    ("行业", "industry"), ("现价", "close"), ("涨跌%", "pct_chg"),
    ("20日涨%", "pct_20d"), ("60日涨%", "pct_60d"), ("量比", "vol_ratio"),
    ("技术面得分", "market_score"), ("主力净流入(亿)", "main_net_inflow"),
    ("换手率%", "turn"), ("情绪面得分", "sentiment_score"),
    ("涨停板", "hot_stock"), ("动量综合", "momentum_composite"),
    ("评级", "rating"), ("入选理由", "reasons"),
])

SH_PREFIX = {'6'}

def code_full(code: str) -> str:
    return f"SH{code}" if code[0] in SH_PREFIX else f"SZ{code}"

def main():
    db = get_connection(read_only=True)

    # ---- 日期 ----
    rows = db.execute("""
        SELECT date, COUNT(DISTINCT code) FROM daily_kline
        WHERE turn IS NOT NULL AND pct_chg IS NOT NULL AND close>0 AND close<2000
        GROUP BY date ORDER BY date DESC LIMIT 5
    """).fetchall()
    trade_date = None
    for r in rows:
        if r[1] >= 1000: trade_date = r[0]; break
    if not trade_date: trade_date = rows[0][0]
    print(f"[日期] {trade_date}")

    # ---- 候选池 ----
    cand_rows = db.execute("""
        SELECT dk.code FROM daily_kline dk
        JOIN stock_info si ON dk.code=si.code
        WHERE dk.date=CAST(? AS DATE) AND dk.close>0 AND dk.close<2000
        AND dk.turn IS NOT NULL AND dk.pct_chg IS NOT NULL
        AND si.name NOT LIKE '%ST%' AND si.name NOT LIKE '%*ST%'
        AND si.code NOT LIKE '4%' AND si.code NOT LIKE '8%' AND si.code NOT LIKE '92%'
    """, (trade_date,)).fetchall()
    candidates = [r[0] for r in cand_rows]
    print(f"[候选] {len(candidates)} 只 (排除ST/北交)")

    # ---- 预加载 ----
    info_map = {}
    for r in db.execute("SELECT code, name, industry FROM stock_info").fetchall():
        info_map[r[0]] = (r[1] or r[0], r[2] or "")

    val_map = {}
    for r in db.execute("""
        SELECT code, pe_ttm, pb_mrq FROM (
            SELECT code, pe_ttm, pb_mrq,
                   ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) AS rn
            FROM daily_valuation
            WHERE date <= CAST(? AS DATE)
        ) WHERE rn = 1
    """, (trade_date,)).fetchall():
        val_map[r[0]] = {"pe_ttm": r[1], "pb_mrq": r[2]}

    peg_map = {}
    for r in db.execute("SELECT symbol, peg, eps_yoy FROM peg_valuation").fetchall():
        peg_map[r[0]] = {"peg": r[1], "eps_yoy": r[2]}

    hot_rows = db.execute("SELECT symbol, topic_tags FROM hot_stocks WHERE date=CAST(? AS DATE)", (trade_date,)).fetchall()
    hot_set = {r[0] for r in hot_rows}
    hot_tags = {r[0]: r[1] for r in hot_rows}

    # 当日行情与资金流一次性预加载：DuckDB 没有二级索引，逐只股票查询会全表扫描 500 万行
    bars_map = {r[0]: (r[1], r[2], r[3]) for r in db.execute("""
        SELECT code, "close", pct_chg, turn FROM daily_kline
        WHERE date = CAST(? AS DATE)
    """, (trade_date,)).fetchall()}

    flow_map = {}
    for r in db.execute("""
        SELECT symbol, main_net_inflow FROM (
            SELECT symbol, main_net_inflow,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM capital_flow
            WHERE date <= CAST(? AS DATE)
        ) WHERE rn = 1
    """, (trade_date,)).fetchall():
        flow_map[r[0]] = r[1]

    # ---- 评分循环 ----
    print("[评分] 扫描中...")
    t0 = time.time()
    value_rows = []
    momentum_rows = []

    for i, code in enumerate(candidates):
        name, ind = info_map.get(code, (code, ""))
        cf = code_full(code)

        kl = bars_map.get(code)
        close   = round(kl[0], 2) if kl and kl[0] is not None else None
        pct_chg = round(kl[1], 2) if kl and kl[1] is not None else None
        turn    = round(kl[2], 2) if kl and kl[2] is not None else None

        val = val_map.get(code, {})
        pe  = round(val.get("pe_ttm"), 2) if val.get("pe_ttm") is not None else None
        pb  = round(val.get("pb_mrq"), 2) if val.get("pb_mrq") is not None else None
        peg_v   = round(peg_map.get(code, {}).get("peg", 0) or 0, 2) if peg_map.get(code, {}) else None
        eps_yoy = round(peg_map.get(code, {}).get("eps_yoy", 0) or 0, 1) if peg_map.get(code, {}) else None

        try: m_s, m_d = score_market(db, code, trade_date)
        except Exception: m_s, m_d = 50.0, {}
        try: f_s, f_d = score_fundamentals(db, code, trade_date)
        except Exception: f_s, f_d = 50.0, {}
        try: s_s, s_d = score_sentiment(db, code, trade_date)
        except Exception: s_s, s_d = 50.0, {}

        pct_20d   = round(m_d.get("pct_20d", 0), 2) if isinstance(m_d, dict) else None
        pct_60d   = round(m_d.get("pct_60d", 0), 2) if isinstance(m_d, dict) else None
        vol_ratio = round(m_d.get("vol_ratio", 1), 2) if isinstance(m_d, dict) else None

        main_net_raw = flow_map.get(code)
        main_net = round(main_net_raw / 1e8, 2) if main_net_raw is not None else None

        is_hot = code in hot_set

        # ---------- 价值综合分 ----------
        pg = (20 if (peg_v and 0 < peg_v < 1) else 15 if (peg_v and peg_v < 1.5) else 8 if (peg_v and peg_v < 3) else 3) if peg_v is not None else 3
        pp = (10 if (pe and 0 < pe < 10) else 8 if (pe and pe < 15) else 5 if (pe and pe < 25) else 3 if (pe and pe < 40) else 1) if pe is not None else 1
        gr = (10 if (eps_yoy and eps_yoy > 25) else 8 if (eps_yoy and eps_yoy > 15) else 5 if (eps_yoy and eps_yoy > 10) else 3 if (eps_yoy and eps_yoy > 5) else 0) if eps_yoy is not None else 0
        value_comp = round(f_s * 0.6 + pg + pp + gr, 1)

        v_parts = []
        if pe and 0 < pe < 15: v_parts.append(f"PE={pe}低估")
        if pb is not None and pb < 1.5: v_parts.append(f"PB={pb}破净" if pb < 1 else f"PB={pb}低")
        if peg_v and 0 < peg_v < 1: v_parts.append(f"PEG={peg_v}")
        if eps_yoy and eps_yoy > 15: v_parts.append(f"利润增{eps_yoy}%")

        value_rows.append({
            "code": code, "code_full": cf, "name": name, "industry": ind or "",
            "close": close, "pct_chg": pct_chg, "pe_ttm": pe, "pb_mrq": pb,
            "peg": peg_v, "eps_yoy": eps_yoy, "fundamentals_score": round(f_s, 1),
            "value_composite": value_comp, "rating": score_to_rating(value_comp),
            "reasons": ", ".join(v_parts) if v_parts else "价值面中性",
        })

        # ---------- 动量综合分 ----------
        hb = 10 if is_hot else 0
        tp = (10 if (turn is not None and turn > 10) else 8 if (turn is not None and turn > 5) else 5 if (turn is not None and turn > 2) else 2)
        pt = (10 if (pct_chg is not None and pct_chg > 5) else 8 if (pct_chg is not None and pct_chg > 2) else 5 if (pct_chg is not None and pct_chg > 0) else 2)
        momentum_comp = round(m_s * 0.4 + s_s * 0.3 + hb + tp + pt, 1)

        m_parts = []
        if pct_20d and pct_20d > 10: m_parts.append(f"20日涨+{pct_20d}%")
        if pct_60d and pct_60d > 20: m_parts.append(f"60日涨+{pct_60d}%")
        if vol_ratio and vol_ratio > 2: m_parts.append(f"放量{vol_ratio}x")
        if main_net and main_net > 0.5: m_parts.append(f"主力流入{main_net}亿")
        if is_hot:
            tags = hot_tags.get(code, "")
            m_parts.append(f"涨停({tags})" if tags else "涨停")

        momentum_rows.append({
            "code": code, "code_full": cf, "name": name, "industry": ind or "",
            "close": close, "pct_chg": pct_chg, "pct_20d": pct_20d,
            "pct_60d": pct_60d, "vol_ratio": vol_ratio, "market_score": round(m_s, 1),
            "main_net_inflow": main_net, "turn": turn,
            "sentiment_score": round(s_s, 1), "hot_stock": "YES" if is_hot else "",
            "momentum_composite": momentum_comp,
            "rating": score_to_rating(momentum_comp),
            "reasons": ", ".join(m_parts) if m_parts else "动量面中性",
        })

        if (i + 1) % 1000 == 0:
            print(f"  进度: {i+1}/{len(candidates)} ({time.time()-t0:.1f}s)")

    elapsed = time.time() - t0
    print(f"[完成] {len(candidates)}只, 耗时{elapsed:.1f}s")

    # ---- 排序 ----
    value_rows.sort(key=lambda x: x["value_composite"], reverse=True)
    momentum_rows.sort(key=lambda x: x["momentum_composite"], reverse=True)

    # ---- 写 CSV ----
    for csv_path, cols, rows, label in [
        (VALUE_CSV, VALUE_COLUMNS, value_rows, "价值"),
        (MOMENTUM_CSV, MOMENTUM_COLUMNS, momentum_rows, "动量"),
    ]:
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(cols.keys()), extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                out = {cn: row.get(k) for cn, k in cols.items()}
                writer.writerow(out)
        print(f"[{label}CSV] {csv_path.name} ({len(rows)} 条)")

    # ---- 摘要 ----
    print(f"\n{'='*70}")
    print("  价值投资 Top-10:")
    print(f"  {'排名':<4} {'代码':<8} {'名称':<10} {'行业':<10} {'PE':>7} {'PEG':>7} {'价值':>6} {'评级'}")
    print(f"  {'-'*65}")
    for i, r in enumerate(value_rows[:10], 1):
        pe_s = f"{r['pe_ttm']:.1f}" if r['pe_ttm'] else "N/A"
        pg_s = f"{r['peg']:.2f}" if r['peg'] else "N/A"
        print(f"  {i:<4} {r['code']:<8} {r['name']:<10} {r['industry']:<10} {pe_s:>7} {pg_s:>7} {r['value_composite']:>6.1f} {r['rating']}")

    print(f"\n{'='*70}")
    print("  动量投资 Top-10:")
    print(f"  {'排名':<4} {'代码':<8} {'名称':<10} {'行业':<10} {'涨跌%':>7} {'20日%':>7} {'动量':>6} {'涨停':<4}")
    print(f"  {'-'*65}")
    for i, r in enumerate(momentum_rows[:10], 1):
        p_s  = f"{r['pct_chg']:+.2f}" if r['pct_chg'] is not None else "N/A"
        p20  = f"{r['pct_20d']:+.1f}" if r['pct_20d'] is not None else "N/A"
        print(f"  {i:<4} {r['code']:<8} {r['name']:<10} {r['industry']:<10} {p_s:>7} {p20:>7} {r['momentum_composite']:>6.1f} {'是' if r['hot_stock'] else ''}")

    # 评级分布
    vd = {}; md = {}
    for r in value_rows: vd[r["rating"]] = vd.get(r["rating"], 0) + 1
    for r in momentum_rows: md[r["rating"]] = md.get(r["rating"], 0) + 1
    print(f"\n价值评级: Buy={vd.get('Buy',0)} Overweight={vd.get('Overweight',0)} Hold={vd.get('Hold',0)} Underweight={vd.get('Underweight',0)}")
    print(f"动量评级: Buy={md.get('Buy',0)} Overweight={md.get('Overweight',0)} Hold={md.get('Hold',0)} Underweight={md.get('Underweight',0)}")
    print(f"\n导出完成: {VALUE_CSV}")
    print(f"导出完成: {MOMENTUM_CSV}")

    db.close()

if __name__ == "__main__":
    main()