"""top10_recommend.py — 多维度 TOP10 综合推荐引擎（v3 主榜单输出）

【01 模块定位】
  层归属：v3 架构的**榜单编排层**（事实上的 M5 组合 + M6 风控 + M8 审计串联点）。
  上游依赖：
    - `stock_screener_v3.py` 的 7 个 `score_*` + `WEIGHTS` + 评级函数
      （**评分唯一实现**，本模块只复用不重写）；
    - `stockx.hard_constraints` 的 `apply_hard_constraints` / `assert_no_violation`
      / `CONSTRAINT_VERSION`（C1–C7 闸门 + 终检断言）；
    - `stockx.pipeline.Pipeline`（**M1–M8 分层管道**）；
    - `stockx.strategy_screens`（策略筛选层：红利低估值 / 趋势跟随）。
  下游引用：`push_wecom.py`（企微推送）、`export_recommend_csv.py`（CSV 导出）。

【02 作用与目的】
  扫描全市场候选（约 3700 只），收集 **7 维度独立得分 + 价值因子 + 热点涨停**，
  输出：**各维度 Top-3**、**跨维度出现次数排名**、**综合 TOP10**。

  三个版本的演进（模块内注释保留了版本语义）：
    - v2.1（2026-10-29）：接入 **M1–M8 Pipeline**，
      自动过 **M5（行业中性分配）+ M6（风控验证）+ M8（审计）**；
    - v2.2（2026-11-04）：接入**策略筛选层**（红利低估值 / 趋势跟随），
      命中按**策略优先级加分**（SSM 25-40 的 `STRATEGY_PRIORITY_BASE` /
      `STRATEGY_PRIORITY_SCORE_WEIGHT` / `STRATEGY_PRIORITY_MAX`）。

  评分与加分的顺序（**这是本模块最关键的语义**）：
    1. `get_candidates` 取候选（按成交额降序，排除 ST / 北交所）；
    2. **硬约束闸门** `apply_hard_constraints` → 未过闸标的**立即出池**；
    3. **策略筛选** `run_strategy_screens`（**只对已过闸标的**，SSM 25-10）；
    4. 7 维度评分 → 综合排名 → TOP10；
    5. **终检断言** `assert_no_violation`（SSM 10-30：组合内不得存在违反硬约束者）。

【03 输入 / 输出】
  CLI：`python top10_recommend.py`（无参数）。
  输出：控制台榜单 + 日志文件 `data/_top10_report.txt`。
  退出码：恒 0（异常由 Python 默认栈透出；`assert_no_violation` 失败会抛
           `HardConstraintViolation` 中断流程）。

【04 关键口径】
  - **基准日选取**：`daily_kline` 中 `pct_chg` 非空且 `close` 在 `(0, 2000)` 的
    **最近 5 个交易日**里，取**首个**「有效标的分 > 1000」的日期
    —— 与 `stock_screener_v3.py` 的选取口径**一致**（1000 只门槛 + 价格上限）；
  - **`get_candidates` 的排除规则**：
    `name NOT LIKE '%ST%' / '%*ST%'`（排除风险警示股）、
    `code NOT LIKE '4%' / '8%' / '92%'`（排除北交所）——
    **北交所被排除是硬编码**，非按 `market` 字段；
  - **候选排序 `ORDER BY dk.amount DESC`**：按成交额降序（流动性优先）；
  - **`load_val_latest`**：取「`trade_date` 及之前最近一条估值」
    （`ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) WHERE rn=1`）
    —— **等价于 point-in-time 快照**，避免用未来估值；
    结果缓存在模块级 `_VAL_LATEST`（`global` 改写，非线程安全）；
  - **`close < 2000` 上限**：排除脏价格行（与 `stock_screener_v3.py` 一致）；
  - **策略加分**：`strategy_bonus_for` 按策略优先级折算，
    红利低估值基准分高于趋势跟随（SSM 25-40），单条上限 `STRATEGY_PRIORITY_MAX`；
  - **`include_cb=False`**：可转债**不进股票榜**（SSM 25-70 / 25-72 独立成榜）；
  - **`sys.stdout.reconfigure(encoding='utf-8', errors='replace')` 在导入期执行**：
    解决 Windows 控制台 GBK 编码问题（**属导入期副作用**）。

【05 限制与已知缺陷】
  - **`BASE = Path(r'd:/Python/StockX')` 硬编码**（违反 PRM 20-10）；
  - **`sys.stdout.reconfigure` 在模块导入期执行**：任何 import 本模块的程序
    **stdout 编码都会被改写**（隐式副作用，影响宿主程序）；
  - **使用 v3 旧表名（`daily_kline` / `daily_valuation` / `stock_info`）**：
    与 M1 分层的新表并存，两套 schema 需人工保持一致；
  - **`_VAL_LATEST` 是模块级全局字典 + `global` 改写**：
    并发/多次调用会互相覆盖（当前为单进程串行，风险有限）；
  - **`load_val_latest` 的 `WHERE date <= CAST(? AS DATE)` 无下界**：
    会扫描全部历史估值（`ROW_NUMBER` 窗口函数在大表上开销显著，
    **每次运行都全表扫一遍**）；
  - **`except Exception`（策略筛选段）**：策略层异常时
    `strat_results, strat_hits, strat_ok = {}, {}, False`
    —— **策略加分整体失效但流程继续**（静默降级，不告警）；
  - **基准日「取首个 ≥1000 只的日期」**：若当日数据恰好 999 只有效，
    会跳到**更早**的日期，导致榜单**基准日意外回退**且无提示；
  - **硬编码 1000 / 2000 / 5（回看天数）三处魔数**（违反 PRM 20-40）；
  - **`log()` 定义在文件末尾（`main()` 之后）**：依赖 Python 运行期解析，
    可读性差（函数使用在定义之前）。

【06 维护指引】
  - **必修**：`sys.stdout.reconfigure` 移入 `if __name__ == '__main__':` 内
    （当前作为库 import 会改宿主编码）。
  - **必修**：`BASE` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **必修**：1000 / 2000 / 5 三处魔数提为顶部常量（PRM 20-40）。
  - **必修**：`load_val_latest` 加日期下界（如 `trade_date - 90 天`），
    避免每次全表窗口扫描。
  - **建议**：策略层失败应**显式告警**（当前静默降级，榜单会少加分项）。
  - **建议**：`_VAL_LATEST` 改为函数参数传递，去掉模块级全局状态。
"""
from __future__ import annotations

import math, time, sys
from pathlib import Path
from datetime import datetime, date

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from stockx.db import get_connection
from stockx.hard_constraints import (
    apply_hard_constraints, assert_no_violation, CONSTRAINT_VERSION,
)

BASE = Path(r'd:\Python\StockX')
LOG_PATH = BASE / 'data' / '_top10_report.txt'

# 每只股票在 trade_date 及之前最近一条估值（code -> (pe_ttm, pb_mrq)）
_VAL_LATEST: dict[str, tuple] = {}


def load_val_latest(db, trade_date) -> dict[str, tuple]:
    global _VAL_LATEST
    _VAL_LATEST = {r[0]: (r[1], r[2]) for r in db.execute("""
        SELECT code, pe_ttm, pb_mrq FROM (
            SELECT code, pe_ttm, pb_mrq,
                   ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) AS rn
            FROM daily_valuation
            WHERE date <= CAST(? AS DATE)
        ) WHERE rn = 1
    """, (trade_date,)).fetchall()}
    return _VAL_LATEST

# Import existing scoring engine
from stock_screener_v3 import (
    score_market, score_fundamentals, score_sentiment,
    score_news, score_policy, score_hot_money, score_lockup,
    WEIGHTS, ANALYST_NAMES_CN, score_to_rating, rating_label_en,
    load_valuation_mode, dividend_yield_pct,
)

# ==== M1-M8 Pipeline integration ====
import pandas as pd
from stockx.pipeline import Pipeline

# ==== 策略筛选（高优先级）====
from stockx.strategy_screens import (
    screen_all as run_strategy_screens,
    hits_by_symbol,
    strategy_bonus_for,
    STRATEGY_LABELS,
    STRATEGY_PRIORITY_BASE,
)


def get_candidates(db, trade_date):
    rows = db.execute("""
        SELECT dk.code FROM daily_kline dk
        JOIN stock_info si ON dk.code=si.code
        WHERE dk.date=CAST(? AS DATE) AND dk.close>0 AND dk.close<2000
        AND dk.pct_chg IS NOT NULL
        AND si.name NOT LIKE '%ST%' AND si.name NOT LIKE '%*ST%'
        AND si.code NOT LIKE '4%' AND si.code NOT LIKE '8%' AND si.code NOT LIKE '92%'
        ORDER BY dk.amount DESC
    """, (trade_date,)).fetchall()
    return [r[0] for r in rows]


def main():
    db = get_connection(read_only=True)

    # Find date
    rows = db.execute("""
        SELECT date, COUNT(DISTINCT code) FROM daily_kline
        WHERE pct_chg IS NOT NULL AND close>0 AND close<2000
        GROUP BY date ORDER BY date DESC LIMIT 5
    """).fetchall()
    trade_date = None
    for r in rows:
        if r[1] >= 1000:
            trade_date = r[0]; break
    if not trade_date:
        trade_date = rows[0][0]
    log(f"分析日期: {trade_date}")

    load_val_latest(db, trade_date)

    candidates = get_candidates(db, trade_date)
    log(f"候选池: {len(candidates)} 只 (排除ST/北交)")

    # ==== 硬约束闸门（C1 估值有效性 / C2 交易不过热 / C3 规模流动性）====
    gate = apply_hard_constraints(db, trade_date, candidates)
    candidates = gate.passed
    log(f"  [硬约束] 出池 {gate.total_out} 只，淘汰 {len(gate.rejected)} 只")

    # 预加载 stock_info
    info_map = {}
    for r in db.execute("SELECT code, name, industry FROM stock_info").fetchall():
        info_map[r[0]] = (r[1] or r[0], r[2] or "")

    # ==== 策略筛选（高优先级：红利低估值 / 趋势跟随）====
    # 硬约束是入场券，策略命中是加分项：先过闸，再按策略优先级加权
    log("  [策略] 红利低估值 / 趋势跟随 筛选中...", end="")
    t_strat = time.time()
    try:
        strat_results = run_strategy_screens(db, trade_date, symbols=candidates, include_cb=False)
        strat_hits = hits_by_symbol(strat_results)
        strat_ok = True
    except Exception as e:
        strat_results, strat_hits, strat_ok = {}, {}, False
        log(f" 失败: {e}")
    if strat_ok:
        log(f" 耗时{time.time() - t_strat:.1f}s")
        for key, hits in strat_results.items():
            log(f"     {STRATEGY_LABELS.get(key, key)}: 命中 {len(hits)} 只"
                f"（基准加分 {STRATEGY_PRIORITY_BASE.get(key, 0.0):.1f}）")

    # 预加载 PEG 数据
    peg_map = {}
    for r in db.execute("SELECT symbol, peg, eps_yoy FROM peg_valuation").fetchall():
        peg_map[r[0]] = {"peg": r[1], "eps_yoy": r[2]}

    # 9 维度评分扫描
    dim_names = [
        ("market",       "技术面",  score_market),
        ("fundamentals", "基本面",  score_fundamentals),
        ("sentiment",    "情绪面",  score_sentiment),
        ("news",         "消息面",  score_news),
        ("policy",       "政策面",  score_policy),
        ("hot_money",    "游资面",  score_hot_money),
        ("lockup",       "解禁面",  score_lockup),
    ]

    # 收集每个维度的(总分, 明细) per stock
    all_scores = {}  # code -> {dim_key: raw_score}
    all_details = {}  # code -> {dim_key: detail_dict}
    dim_top = {}  # dim_key -> [(code, score, reason), ...]

    for dim_key, dim_cn, scorer in dim_names:
        log(f"  [{dim_cn}] 评分中...", end="")
        t0 = time.time()
        dim_results = []
        for code in candidates:
            try:
                raw, detail = scorer(db, code, trade_date)
                if code not in all_scores:
                    all_scores[code] = {}
                    all_details[code] = {}
                all_scores[code][dim_key] = raw
                all_details[code][dim_key] = detail
                dim_results.append((code, raw))
            except Exception:
                pass
        dim_results.sort(key=lambda x: x[1], reverse=True)
        dim_top[dim_key] = dim_results
        elapsed = time.time() - t0
        log(f" {len(dim_results)}只有效, 耗时{elapsed:.1f}s")

    # 价值因子评分 (独立维度)
    log(f"  [价值因子] 评分中...", end="")
    t0_v = time.time()
    val_results = []
    val_modes = {}
    for code in candidates:
        peg = peg_map.get(code, {})
        pe_row = _VAL_LATEST.get(code)
        pe = pe_row[0] if pe_row else None
        pb = pe_row[1] if pe_row else None
        peg_v = peg.get("peg")

        s_pe = 25 if pe and 0 < pe < 12 else 20 if pe and 0 < pe < 18 else 15 if pe and 0 < pe < 25 else 8 if pe and 0 < pe < 40 else 0 if pe and pe <= 0 else 3
        s_pb = 20 if pb and 0 < pb < 1.0 else 16 if pb and 0 < pb < 1.5 else 12 if pb and 0 < pb < 3 else 7 if pb and 0 < pb < 6 else 0 if pb and pb <= 0 else 3
        s_peg = 25 if peg_v and 0 < peg_v < 0.5 else 20 if peg_v and peg_v < 1 else 15 if peg_v and peg_v < 1.5 else 8 if peg_v and peg_v < 3 else 3
        s_growth = 15 if peg.get("eps_yoy") and peg["eps_yoy"] > 25 else 12 if peg.get("eps_yoy") and peg["eps_yoy"] > 15 else 9 if peg.get("eps_yoy") and peg["eps_yoy"] > 10 else 6 if peg.get("eps_yoy") and peg["eps_yoy"] > 5 else 3
        vmode = load_valuation_mode(db, code, trade_date)
        if vmode["switched"]:
            dy = dividend_yield_pct(db, code, trade_date)
            if dy is None:
                s_dy = 8
            elif dy >= 5:
                s_dy = 20
            elif dy >= 3:
                s_dy = 17
            elif dy >= 2:
                s_dy = 13
            elif dy >= 1:
                s_dy = 9
            elif dy > 0:
                s_dy = 5
            else:
                s_dy = 2
            vtotal = min(40, s_pb + 15) + s_dy + s_peg + s_growth
            vmode_label = f"PB+股息率({dy:.2f}%)" if dy is not None else "PB+股息率(无分红)"
        else:
            vtotal = s_pe + s_pb + s_peg + s_growth
            vmode_label = "PE"
        val_results.append((code, vtotal))
        val_modes[code] = vmode_label
    val_results.sort(key=lambda x: x[1], reverse=True)
    dim_top["value"] = val_results
    log(f" {len(val_results)}只有效, 耗时{time.time()-t0_v:.1f}s")

    # 热点维度
    log(f"  [涨停热点] 查询中...", end="")
    hot_rows = db.execute("SELECT symbol, topic_tags FROM hot_stocks WHERE date=CAST(? AS DATE)", (trade_date,)).fetchall()
    hot_map = {r[0]: r[1] for r in hot_rows}
    hot_results = [(c, 100.0) for c in candidates if c in hot_map]
    dim_top["hot"] = hot_results
    log(f" {len(hot_results)}只 (全市场{len(hot_rows)}只涨停)")

    # =====================================================================
    # 输出 Part 1: 各维度独立 Top-3
    # =====================================================================
    report = []
    report.append("=" * 80)
    report.append(f"  StockX 综合多维度 TOP10 推荐引擎 v2")
    report.append(f"  分析日期: {trade_date}  |  候选池: {len(candidates)} 只 (已过硬约束)")
    report.append(f"  方法论: stock_screener_v3(7维度评分) + 原始价值因子 + 同花顺涨停池")
    report.append(f"  硬约束: {CONSTRAINT_VERSION}")
    report.append("=" * 80)

    report.append(f"\n{'='*80}")
    report.append("  Part 0: 硬约束闸门（不通过者不参与任何排名）")
    report.append("=" * 80)
    report.extend(gate.audit_lines())

    report.append(f"\n{'='*80}")
    report.append("  Part 1: 各维度独立 Top-3 推荐")
    report.append("=" * 80)

    for dim_key, dim_cn, _ in dim_names:
        top3 = dim_top[dim_key][:3]
        report.append(f"\n## {dim_cn} ({dim_key})")
        for i, (code, raw) in enumerate(top3, 1):
            name, ind = info_map.get(code, (code, ""))
            detail = all_details.get(code, {}).get(dim_key, {})
            reason = build_reason(dim_key, detail, db, code, trade_date)
            pe_str = get_pe_str(db, code, trade_date)
            report.append(f"  {i}. {code} {name:<8} | {ind:<8} | {pe_str} | {reason}")

    # 价值因子
    vt3 = dim_top["value"][:3]
    report.append(f"\n## 价值因子 (Value)")
    for i, (code, raw) in enumerate(vt3, 1):
        name, ind = info_map.get(code, (code, ""))
        peg = peg_map.get(code, {})
        pe_str = get_pe_str(db, code, trade_date)
        r_parts = []
        if peg.get("peg") and 0 < peg["peg"] < 1:
            r_parts.append(f"PEG={peg['peg']:.2f}")
        if peg.get("eps_yoy") and peg["eps_yoy"] > 20:
            r_parts.append(f"增长{peg['eps_yoy']:.0f}%")
        reason = "价值洼地: " + ", ".join(r_parts) if r_parts else "价值面中性"
        report.append(f"  {i}. {code} {name:<8} | {ind:<8} | {pe_str} | {reason}")

    # 热点
    ht3 = dim_top["hot"][:3]
    report.append(f"\n## 涨停热点 (HotBoard)")
    for i, (code, _) in enumerate(ht3, 1):
        name, ind = info_map.get(code, (code, ""))
        tags = hot_map.get(code, "涨停")
        pe_str = get_pe_str(db, code, trade_date)
        report.append(f"  {i}. {code} {name:<8} | {ind:<8} | {pe_str} | 涨停原因: {tags}")

    # =====================================================================
    # Part 2: 跨维度出现次数
    # =====================================================================
    report.append(f"\n{'='*80}")
    report.append("  Part 2: 跨维度出现次数排名")
    report.append("  (统计: 每维度 Top-20 中出现过的股票)")
    report.append("=" * 80)

    cross = {}
    cross_dims = {}
    for dim_key, results in dim_top.items():
        for code, _ in results[:20]:
            if code not in cross:
                cross[code] = 0
                cross_dims[code] = []
            cross[code] += 1
            cn = dim_key if dim_key in ("value", "hot") else ANALYST_NAMES_CN.get(dim_key, dim_key)
            cross_dims[code].append(cn)

    cross_sorted = sorted(cross.items(), key=lambda x: x[1], reverse=True)
    report.append(f"\n  {'#':<4} {'代码':<8} {'名称':<10} {'行业':<12} {'维度数':<6} {'维度列表'}")
    report.append(f"  {'-'*80}")
    for rank, (code, cnt) in enumerate(cross_sorted[:25], 1):
        if cnt < 2:
            break
        name, ind = info_map.get(code, (code, ""))
        dims = ", ".join(cross_dims[code][:6])
        report.append(f"  {rank:<4} {code:<8} {name:<10} {ind:<12} {cnt:<6} {dims}")

    # =====================================================================
    # Part 4: 综合 TOP10 (原有评分引擎)
    # =====================================================================
    final = {}
    for code in candidates:
        if code not in all_scores:
            continue
        # 7维度加权总分
        weighted = sum(all_scores[code].get(dk, 50) * WEIGHTS[dk] for dk in WEIGHTS)
        # 价值因子(10%影响)
        val_add = 0
        for c, v in val_results:
            if c == code:
                val_add = v * 0.05  # 最多+5分
                break
        # 跨维度奖金
        cross_bonus = cross.get(code, 0) * 3  # 每多一个维度+3分
        # 涨停奖金
        hot_bonus = 5 if code in hot_map else 0
        # 策略高优先级加分（红利低估值 > 趋势跟随，多策略命中累加）
        strat_bonus = strategy_bonus_for(strat_hits.get(code, []))
        final[code] = weighted + val_add + cross_bonus + hot_bonus + strat_bonus

    final_sorted = sorted(final.items(), key=lambda x: x[1], reverse=True)
    top10 = final_sorted[:15]

    # =====================================================================
    # ==== M1-M8 Pipeline: 行业中性分配 + 风控验证 + 审计 ================
    # =====================================================================
    log(f"  [Pipeline] M1-M8 管道运行中...", end="")
    t_pipe = time.time()

    # 构造截面得分 Series
    scores_series = pd.Series(
        {code: score for code, score in final.items()},
        name="composite_score",
    )

    # 构造行业映射 (从预加载的 info_map)
    industry_map = {}
    for code in final:
        name, ind = info_map.get(code, (code, ""))
        industry_map[code] = ind if ind else "其他"

    # 基准行业权重: 按候选池中行业分布计算
    ind_counts = {}
    for code in final:
        ind = industry_map.get(code, "其他")
        ind_counts[ind] = ind_counts.get(ind, 0) + 1
    total_ind = sum(ind_counts.values())
    benchmark_weights = {
        ind: cnt / total_ind for ind, cnt in ind_counts.items()
    }

    # 解析交易日为 date 对象
    if isinstance(trade_date, str):
        as_of_date = date.fromisoformat(trade_date)
    else:
        as_of_date = trade_date  # 已经是 date/str

    # 运行 Pipeline
    pipe = Pipeline()
    try:
        pipe_result = pipe.run(
            as_of=as_of_date,
            top_n=10,
            scores=scores_series,
            industry_map=industry_map,
            benchmark_weights=benchmark_weights,
            infeasible_behavior="warn",  # 生产可改为 "reject"
        )
        pipe_ok = len(pipe_result.errors) == 0
    except Exception as e:
        pipe_result = None
        pipe_ok = False
        pipe_error_msg = str(e)

    elapsed_pipe = time.time() - t_pipe
    status = "✅" if pipe_ok else "⚠️"
    log(f" {status} 耗时{elapsed_pipe:.1f}s")

    # ==== 最终防线：输出组合内不得出现任何违反硬约束的标的 ====
    final_codes = [c for c, _ in top10[:10]]
    if pipe_result is not None and not pipe_result.portfolio.empty:
        final_codes += list(pipe_result.portfolio.index)
    assert_no_violation(final_codes, gate, "TOP10 / M5 组合")
    log(f"  [硬约束] 终检通过: {len(set(final_codes))} 只输出标的全部合规")

    # =====================================================================
    # Part 3: M1-M8 行业中性组合
    # =====================================================================
    report.append(f"\n{'='*80}")
    report.append("  Part 3: M1-M8 Pipeline — 行业中性组合 + 风控验证")
    report.append("=" * 80)

    if pipe_result is not None and not pipe_result.portfolio.empty:
        pf = pipe_result.portfolio
        report.append(f"\n  M5 行业中性权重分配 (Top-10, 行业偏离基准±3%):")
        report.append(f"  {'排名':<4} {'代码':<8} {'名称':<10} {'行业':<12} {'权重%':<8} {'得分':<6} {'PE'}")
        report.append(f"  {'-'*70}")

        for rank, (sym, row) in enumerate(pf.iterrows(), 1):
            name, ind = info_map.get(sym, (sym, ""))
            pe_str = get_pe_str(db, sym, trade_date)
            report.append(
                f"  {rank:<4} {sym:<8} {name:<10} {ind:<12} "
                f"{row['weight']*100:>6.2f}% {row['score']:>5.0f}  {pe_str}"
            )
    else:
        report.append(f"\n  ⚠️ Pipeline 未产出有效组合")
        if pipe_result and pipe_result.errors:
            for e in pipe_result.errors:
                report.append(f"     M6 拒绝: {e}")

    # M8 审计
    if pipe_result is not None:
        audit_summary = pipe_result.audit.summary()
        violations = pipe_result.audit.row_conservation_violations()
        report.append(f"\n  M8 行数审计:")
        for rec in pipe_result.audit.records:
            flag = " ⚠️" if rec["rows_in"] != rec["rows_out"] else ""
            report.append(
                f"     {rec['module']:20s}  {rec['rows_in']:>5} → {rec['rows_out']:>5}"
                f"{flag}"
            )

    report.append(f"\n{'='*80}")
    report.append("  Part 4: 综合 TOP10 最终推荐 (原评分引擎)")
    report.append("  (算法: 7维度加权总分 + 价值因子 + 跨维次数奖金 + 策略优先加分)")
    report.append("=" * 80)
    report.append(f"\n  {'排名':<4} {'代码':<8} {'名称':<10} {'行业':<12} {'总分':<6} {'跨维':<5} {'推荐理由'}")
    report.append(f"  {'-'*90}")
    for rank, (code, score) in enumerate(top10[:10], 1):
        name, ind = info_map.get(code, (code, ""))
        cc = cross.get(code, 0)
        cc_s = f"★{cc}维" if cc >= 3 else f"{cc}维"
        pe_str = get_pe_str(db, code, trade_date)

        # 理由
        r_parts = []
        for h in strat_hits.get(code, []):
            r_parts.append(f"[{h.label}{h.score:.0f}]")
        for dk in ["fundamentals", "market", "sentiment"]:
            if code in all_scores and all_scores[code].get(dk, 0) >= 65:
                r_parts.append(f"{ANALYST_NAMES_CN[dk]}{all_scores[code][dk]:.0f}")
        if code in hot_map:
            r_parts.append(f"涨停池")
        if len(r_parts) < 2:
            for dk in ["policy", "news", "hot_money"]:
                if code in all_scores and all_scores[code].get(dk, 0) >= 70:
                    r_parts.append(f"{ANALYST_NAMES_CN[dk]}{all_scores[code][dk]:.0f}")
                    if len(r_parts) >= 2:
                        break
        reason = " | ".join(r_parts) + f" | {pe_str}" if r_parts else pe_str

        # 评级
        rating = score_to_rating(score)
        rating_icon = "★" if rating == "Buy" else "▲" if rating == "Overweight" else "━" if rating == "Hold" else "▽"

        report.append(f"  {rank:<4} {code:<8} {name:<10} {ind:<12} {score:<6.1f} {cc_s:<5} {rating_icon} {reason}")

    # =====================================================================
    # Part 4-B: 策略高优先级命中（红利低估值 / 趋势跟随）
    # =====================================================================
    report.append(f"\n{'='*80}")
    report.append("  Part 4-B: 策略命中明细（高优先级推荐）")
    report.append("  (红利低估值基准加分最高；命中即在 Part 4 总分中加分)")
    report.append("=" * 80)

    if not strat_ok:
        report.append("\n  ⚠️ 策略筛选执行失败，本段无结果")
    else:
        for key in ("dividend_low_valuation", "trend_following"):
            hits = strat_results.get(key) or []
            label = STRATEGY_LABELS.get(key, key)
            base = STRATEGY_PRIORITY_BASE.get(key, 0.0)
            report.append(f"\n  [{label}] 命中 {len(hits)} 只（基准加分 {base:.1f}）")
            if not hits:
                report.append("     无标的满足全部条件")
                continue
            report.append(f"  {'代码':<8} {'名称':<10} {'策略分':<7} {'加分':<6} {'命中理由'}")
            report.append(f"  {'-'*88}")
            for h in hits[:10]:
                name, _ind = info_map.get(h.symbol, (h.symbol, ""))
                report.append(
                    f"  {h.symbol:<8} {name:<10} {h.score:<7.1f} "
                    f"{strategy_bonus_for([h]):<6.1f} {h.reason_text()}"
                )

    # =====================================================================
    # Part 5: 评级分布
    # =====================================================================
    report.append(f"\n{'='*80}")
    report.append("  Part 5: 评级分布与统计")
    report.append("=" * 80)

    rating_dist = {}
    for code, score in final.items():
        r = score_to_rating(score)
        rating_dist[r] = rating_dist.get(r, 0) + 1

    for rating in ("Buy", "Overweight", "Hold", "Underweight", "Sell"):
        cnt = rating_dist.get(rating, 0)
        bar = "#" * min(cnt // 5, 50)
        report.append(f"  {rating_label_en(rating):<28} {cnt:>5}只  {bar}")

    report.append(f"\n{'='*80}")
    report.append(f"  报告生成: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    report.append(f"  数据来源: stockx.duckdb + TradingAgents-astock 方法论")
    report.append(f"{'='*80}")

    db.close()

    report_text = "\n".join(report)
    print(report_text)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        f.write(report_text)
    log(f"\n报告已保存至: {LOG_PATH}", True)


def log(msg, final=False, end="\n"):
    print(msg, end=end)
    if not final:
        with open(str(LOG_PATH).replace(".txt", ".log"), "a", encoding="utf-8") as f:
            f.write(msg + end)


def get_pe_str(db, code, trade_date):
    row = _VAL_LATEST.get(code)
    pe = row[0] if row else None
    if pe and pe > 0:
        return f"PE={pe:.1f}"
    return "PE=N/A"


def build_reason(dim_key, detail, db, code, trade_date):
    if dim_key == "market":
        p20 = detail.get("pct_20d", 0)
        p60 = detail.get("pct_60d", 0)
        vr = detail.get("vol_ratio", 1)
        parts = []
        if p20 > 10: parts.append(f"20日+{p20:.1f}%")
        if p60 > 20: parts.append(f"60日+{p60:.1f}%")
        if vr > 2: parts.append(f"量比{vr:.1f}x")
        return "; ".join(parts) if parts else "技术面偏强"
    elif dim_key == "fundamentals":
        pe_lv = detail.get("pe_level", "")
        pb_lv = detail.get("pb_level", "")
        roe = detail.get("roe_est")
        parts = []
        if pe_lv in ("极度低估", "低估"): parts.append(f"PE{pe_lv}")
        if pb_lv and pb_lv != "缺失": parts.append(f"PB{pb_lv}")
        if roe and roe > 15: parts.append(f"ROE~{roe:.0f}%")
        return "; ".join(parts) if parts else "基本面中性"
    elif dim_key == "sentiment":
        mni = detail.get("main_net_inflow")
        turn = detail.get("turn")
        parts = []
        if mni and mni > 0.5: parts.append(f"主力流入{mni:.1f}亿")
        if turn and turn > 5: parts.append(f"换手{turn:.1f}%")
        return "; ".join(parts) if parts else "情绪面中性"
    elif dim_key == "news":
        cnt = detail.get("concept_count", 0)
        pos = detail.get("concept_pos", 0)
        avg = detail.get("concept_avg_chg", 0)
        return f"{cnt}概念, {pos}涨, 均+{avg:.1f}%"
    elif dim_key == "policy":
        ind = detail.get("industry", "")
        pg = detail.get("policy_group", "")
        return f"{ind}({pg})"
    elif dim_key == "hot_money":
        bc = detail.get("block_count_30d", 0)
        ba = detail.get("block_amount_30d", 0)
        if bc > 0:
            return f"大宗{bc}笔/{ba:.1f}亿"
        return "游资面中性"
    elif dim_key == "lockup":
        hc = detail.get("holder_change_pct")
        if hc is not None and hc < -5:
            return f"筹码集中{abs(hc):.0f}%"
        return detail.get("lockup_risk", "中性")
    return str(detail)


if __name__ == "__main__":
    # Clear log
    with open(str(LOG_PATH).replace(".txt", ".log"), "w", encoding="utf-8") as f:
        f.write("")
    main()