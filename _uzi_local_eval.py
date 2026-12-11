r"""_uzi_local_eval.py — 用本地 DuckDB 数据复跑 UZI 引擎，产出 66 人评委裁决

【01 模块定位】
  层归属：**UZI 交叉复核链的适配层**（StockX 榜单 → UZI 评委体系）。
  上游依赖：
    - `stockx.db.get_connection`（本地 DuckDB 只读）；
    - **UZI skill 的脚本目录**（`ROOT/.trae/skills/uzi/skills/deep-analysis/scripts`
      经 `sys.path.insert` 注入，**运行时动态 import** UZI 的打分函数）。
  下游消费：`_uzi_report.py`（读 `data/_uzi_review/uzi_eval.json` 生成 Markdown 表）。
  **本模块不参与选股链路**，是「换一套评委体系复核榜单」的**独立验证工具**。

【02 作用与目的】
  UZI 的 22 维 fetcher 依赖东财 kline / akshare **实时接口**，本机当前被风控拦截
  （`push2his.eastmoney.com RemoteDisconnected`），因此改走**本地数据路径**：

      本地 DuckDB 真实行情 / 财报 / 资金流
        → 组装成 UZI 的 `raw_data` 结构（`build_raw`）
        → 直接调用 UZI 的 `compute_dim_20/21/22` + `score_dimensions` + `generate_panel`
        → 得到 **66 位投资人评委**的量化裁决

  **数据源与 UZI 线上 fetcher 同源**（东财 / 腾讯行情 + 财报三表），只是走本地库。
  这就是**适配层（adapter）**：把本地 schema 翻译成 UZI 期望的 `raw_data` 契约，
  之后**完全复用 UZI 的打分逻辑**，不重写任何评委规则。

  主要构件：
    - `build_*` 系列（`basic` / `financials` / `kline` / `peers` / `valuation` /
      `capital_flow` / `margin` / `holder` / `trap`）：把各表拼成 UZI 的维度数据；
    - `build_raw`：组装 20 个维度槽位（`0_basic` ~ `19_contests`），
      **未本地化的维度填空 dict**（UZI 打分函数会按缺失降级，不报错）；
    - `detect_model_invalid` / `prune_invalid_models`：**建模失效检测与剔除**（SSM 30 章）；
    - `apply_cross_section_irr_check`：**截面 IRR 方差检查**（全截面 SD 趋近 0 即全员失效）；
    - `evaluate` / `summarize`：单票评分与摘要。

【03 输入 / 输出】
  CLI：`python _uzi_local_eval.py [--date YYYY-MM-DD] [--codes 600600,000999] [--limit N]`
    --date   推荐日，缺省取 `recommend_pool` 最新 `rec_date`；同时作为全链基准日 `TD`；
    --codes  逗号分隔的代码清单，缺省从 `recommend_pool` 该日去重取；
    --limit  只评估前 N 只（按代码升序），缺省 0 = 全部。
  输入：`stockx.duckdb` 的 `recommend_pool`（标的清单）+ `financials_raw` / 行情 /
       资金流 / 估值等表（`TD` 由 `--date` 决定）。
  输出（UTF-8，`indent=2`，`default=str` 兜底序列化）：
    - `data/_uzi_review/uzi_eval_{rec_date}.json`：按推荐日归档的原始结果；
    - `data/_uzi_review/uzi_eval.json`：最新一次结果的固定别名（供 `_uzi_report.py` 与
      `dashboard.py` 的 `/api/uzi` 消费）；
    - `data/_uzi_review/uzi_eval_meta.json`：`rec_date` / `codes` / `n` / `generated_at`。
  单票结果字段 `uzi_mark`（`'U'` / `''`）、`uzi_pass`（bool）、`uzi_pass_checks`
  （三条件逐项通过情况）由 `judge_uzi_pass` 计算，供 Dashboard 标记使用。
  退出码：`main()` 恒返回 0；**单票失败不中断全批**（记入 `error` 字段）。

【04 关键口径】
  - **标的清单来自 `recommend_pool` 当日去重代码**（`CODES` 仅作为运行时载体，
    `main()` 用 `CODES[:] = ...` 原地填充，保持 `_uzi_report.py` 的导入兼容）；
  - **`TD`（基准日）由 `--date` 决定**：全链路**单一基准日**，缺省 `TD_DEFAULT`；
  - **`YI = 1e8`**：亿元换算常量（财报单位统一到「亿」）；
  - **财务字段名常量**（`REV` / `NP_PARENT` / `NP_ALL` / `EQUITY_PARENT` /
    `ASSET` / `LIAB` / `OCF` / `CAPEX` / `RD` / `EBIT_PROFIT` 等）：
    与 `financials_raw.item_code` **逐字匹配的中文科目名** ——
    **东财科目改名即全链断**（无模糊匹配兜底）；
  - **`_fin_map` / `_g`**：前者把 `(item_code, value)` 转 dict，
    后者「`None` 时取默认值」—— **`_g` 的默认值是 `None`，不做零填充**
    （符合 SSM 10-10，缺失保持缺失）；
  - **`build_raw` 的 `ticker` 后缀**：`code[0] in "03"` → `.SZ`，否则 `.SH`
    —— **北交所（4/8 开头）会被错标为 `.SH`**（当前 CODES 无北交所，风险未暴露）；
  - **未本地化维度填 `{}`**：`3_macro` / `5_chain` / `6_research` / `7_industry` /
    `8_materials` / `9_futures` / `11_governance` / `13_policy` / `14_moat` /
    `15_events` / `17_sentiment` / `19_contests` 共 12 个维度**空数据**
    → UZI 打分对这些维度**降级为中性**（**结果与线上不完全可比**）；
  - **`16_lhb` 显式标注 `verified=False / status='no_local_source'`**：
    **诚实声明数据缺失**，而非伪造零值（这是本模块最值得保留的设计）；
  - **建模失效判据（SSM 30-10）**：
    `DCF 内在价值 <= 0` 或 `DCF 无输出` 或 `verdict` 含「负/不可用/N/A」→ invalid；
    `IRR 方差趋近 0`（`IRR_CROSS_SECTION_SD_MAX = 0.5`）→ invalid；
  - **剔除幂等（SSM 30-30）**：`prune_invalid_models` **在已有剔除清单上累加**，
    不重建列表；`apply_cross_section_irr_check` 返回本次新增命中数；
  - **`detect_model_invalid` 的关键词匹配**（`DCF_RULE_KEYWORDS` / `IRR_RULE_KEYWORDS`）
    **对 UZI 规则文案的耦合**：文案改名即漏检；
  - **U 标记口径（`judge_uzi_pass`）三条件全满足才打 `U`**：
    ① `consensus_valid is True`（建模未失效，共识可信）；
    ② `panel_consensus >= UZI_MARK_MIN_CONSENSUS`（共识分下限，模块顶部常量区）；
    ③ `strongly_buy + buy > avoid`（买入票严格多于回避票）。
    **口径只用 UZI 原生字段**（`consensus_valid` / `panel_consensus` / `vote_distribution`），
    不引入任何与 UZI 无关的自造指标；阈值变更**只改常量**，不改判定逻辑。
  - **方向复核口径（`judge_uzi_direction`，产出 `uzi_dir_mark = 'D'`）**：
    条件 ①② 同上（`UZI_DIR_MIN_CONSENSUS` 独立常量），
    ③ 改为 `signal_distribution.bullish > bearish`（**多头方向人数严格多于空头方向人数**）。
    与 U 标记的差别只在第③条：**U 比动作档位（buy vs avoid），D 比方向票（bullish vs bearish）**。
    `vote_distribution` 的 `avoid` 只是「明确回避」，方向看空但动作「观望」的人不计入 avoid，
    因此两套口径结论会分叉（例：东鹏饮料 U 通过 / D 不通过）。
    **`D` 仅并列展示，禁止并入 `uzi_mark`**（会改变 U 的语义）；两者各用各的常量，互不覆盖。

【05 限制与已知缺陷】
  - **`ROOT = Path(r'd:\Python\StockX')` + 两处 `sys.path.insert`**：路径硬编码，
    **且把 `.trae/skills/...` 加入 `sys.path`** —— 依赖 **skill 目录存在**，
    换机 / 换 skill 版本即 `ImportError`（违反 PRM 20-10 精神）；
  - **`sys.stdout.reconfigure` 在导入期执行**：作为模块 import 会改宿主编码；
  - **全部逻辑无 `if __name__ == '__main__'` 保护之外的重依赖导入**：
    模块顶层就执行 `sys.path` 注入，**import 本模块必然触发副作用**；
  - **12 个维度空数据**：UZI 22 维中**过半维度缺失**，评委共识分与线上
    **不可直接对比**（`_uzi_report.py` 的「保真度校验」就是为此而设，
    但只能对比 1 只票的 2 个指标，样本严重不足）；
  - **`ticker` 后缀 `code[0] in "03"` 的判断**：**北交所错标 `.SH`**，
    且 `6/9` 开头判 `.SH` 是隐式的（靠 else 分支，未显式声明）；
  - **财务科目名逐字匹配**（`REV` / `NP_PARENT` 等中文常量）：东财科目改名即断链，
    **无同义词表 / 无模糊匹配**；
  - **`detect_model_invalid` 靠 verdict 文案关键词**（「负」「不可用」「N/A」）：
    UZI 规则文案改动即**静默漏检**（建模失效漏判会污染共识）；
  - **`IRR_CROSS_SECTION_SD_MAX = 0.5` 是函数区常量**：与 `hard_constraints`
    顶部常量区风格不一致（PRM 20-40）；
  - **`CODES` 与 `deep_analyze_top10_v2.TOP10_CODES` 是两批不同的票**：
    两处清单各自硬编码，**同一「TOP10」名义下标的完全不同**，极易混淆；
  - **`except Exception` 捕获后只留 `traceback[-800:]`**：栈被截断，
    深层调用链信息丢失；
  - **依赖 UZI skill 目录结构**（`.trae/skills/uzi/skills/deep-analysis/scripts`）：
    skill 升级改路径即失效，且**无版本校验**。

【06 维护指引】
  - **必修**：`ROOT` 改 `Path(__file__).resolve().parent`（PRM 20-10）。
  - **必修**：`sys.path.insert` / `sys.stdout.reconfigure` 移入 `main()` 或
    `if __name__ == '__main__':` 内，消除导入期副作用。
  - **已完成**：`CODES` 改为从 `recommend_pool` 当日代码读取（`--date` 可覆盖），
    与榜单同源，不再硬编码某一期快照。
  - **必修**：`ticker` 后缀判断显式覆盖北交所（`4/8` → `.BJ`）。
  - **必修**：`IRR_CROSS_SECTION_SD_MAX` 提为模块顶部常量区（PRM 20-40）。
  - **建议**：财务科目名改为「同义词表 + 首选科目」的解析策略，
    抵抗东财科目改名。
  - **建议**：`detect_model_invalid` 改判定 UZI 返回的**结构化字段**
    （如 `dcf_intrinsic is None` / `irr_sd`）而非匹配文案关键词。
  - **建议**：补齐 `3_macro` / `13_policy` 等可本地化的维度，
    提高与线上结果的可比性；空维度应在报告中显式标注「本次未参与打分」。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

ROOT = Path(r'd:\Python\StockX')
SCRIPTS = ROOT / '.trae' / 'skills' / 'uzi' / 'skills' / 'deep-analysis' / 'scripts'
OUT = ROOT / 'data' / '_uzi_review'

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from stockx.db import TABLE_RECOMMEND_POOL, get_connection

CODES: list[str] = []
TD_DEFAULT = date(2026, 11, 3)
TD = TD_DEFAULT
META_FILE = OUT / 'uzi_eval_meta.json'
LATEST_FILE = OUT / 'uzi_eval.json'
LIMIT_DEFAULT = 0

UZI_MARK_MIN_CONSENSUS = 40.0
UZI_DIR_MIN_CONSENSUS = 40.0

YI = 1e8

REV = '营业收入'
NP_PARENT = '归属于母公司所有者的净利润'
NP_ALL = '净利润'
EQUITY_PARENT = '归属于母公司股东权益合计'
EQUITY_ALL = '所有者权益(或股东权益)合计'
ASSET = '资产总计'
LIAB = '负债合计'
CUR_ASSET = '流动资产合计'
CUR_LIAB = '流动负债合计'
CASH = '货币资金'
ST_DEBT = '短期借款'
LT_DEBT = '长期借款'
BOND = '应付债券'
OCF = '经营活动产生的现金流量净额'
CAPEX = '购建固定资产、无形资产和其他长期资产所支付的现金'
RD = '研发费用'
GROSS = '营业成本'
SALES = '销售费用'
ADMIN = '管理费用'
FIN_EXP = '财务费用'
INT_EXP = '利息费用'
EBIT_PROFIT = '营业利润'


def _fin_map(db, code: str, report_date: date) -> dict:
    rows = db.execute(
        "select item_code, value from financials_raw where symbol = ? and report_date = ?",
        (code, report_date),
    ).fetchall()
    return {k: v for k, v in rows if v is not None}


def _g(m: dict, key: str, default=None):
    v = m.get(key)
    return default if v is None else v


def build_basic(db, code: str) -> dict:
    sec = db.execute(
        "select name, industry, list_date from securities where symbol = ?", (code,)
    ).fetchone()
    snap = db.execute(
        "select name, close, change_pct, turnover, pe_ttm, pb, total_mv, circ_mv "
        "from stock_snapshot where symbol = ?", (code,)
    ).fetchone()
    name = snap[0] if snap else (sec[0] if sec else code)
    industry = sec[1] if sec else None
    return {
        'code': code,
        'name': name,
        'industry': industry,
        'price': snap[1] if snap else None,
        'change_pct': snap[2] if snap else None,
        'turnover_rate': snap[3] if snap else None,
        'pe_ttm': snap[4] if snap else None,
        'pb': snap[5] if snap else None,
        'market_cap': snap[6] if snap else None,
        'market_cap_raw': (snap[6] * YI) if snap and snap[6] else None,
        'circulating_cap': snap[7] if snap else None,
        'circulating_cap_raw': (snap[7] * YI) if snap and snap[7] else None,
        'listed_date': str(sec[2]) if sec and sec[2] else '',
    }


def build_financials(db, code: str) -> dict:
    dates = [r[0] for r in db.execute(
        "select distinct report_date from financials_raw where symbol = ? order by report_date",
        (code,),
    ).fetchall()]
    if not dates:
        return {}
    maps = {d: _fin_map(db, code, d) for d in dates}

    annual = [d for d in dates if d.month == 12]
    revenue_history, profit_history, roe_history, years = [], [], [], []
    for d in annual:
        m = maps[d]
        rev = _g(m, REV)
        np_ = _g(m, NP_PARENT)
        eq = _g(m, EQUITY_PARENT) or _g(m, EQUITY_ALL)
        if rev is None or np_ is None:
            continue
        years.append(str(d.year))
        revenue_history.append(round(rev / YI, 2))
        profit_history.append(round(np_ / YI, 2))
        roe_history.append(round(np_ / eq * 100, 2) if eq else 0.0)

    latest = dates[-1]
    m = maps[latest]
    prev_year_same = None
    for d in dates:
        if d.month == latest.month and d.year == latest.year - 1:
            prev_year_same = d
    m_prev = maps.get(prev_year_same, {})

    rev_latest = _g(m, REV)
    np_latest = _g(m, NP_PARENT)
    rev_prev = _g(m_prev, REV)
    np_prev = _g(m_prev, NP_PARENT)

    rev_ttm = np_ttm = None
    if latest.month != 12 and rev_latest is not None and rev_prev is not None:
        last_annual = max(annual) if annual else None
        if last_annual and last_annual.year == latest.year - 1:
            rev_ttm = _g(maps[last_annual], REV) + rev_latest - rev_prev
            np_a = _g(maps[last_annual], NP_PARENT)
            if np_a is not None and np_latest is not None and np_prev is not None:
                np_ttm = np_a + np_latest - np_prev
    elif latest.month == 12:
        rev_ttm, np_ttm = rev_latest, np_latest

    asset = _g(m, ASSET)
    liab = _g(m, LIAB)
    eq_all = _g(m, EQUITY_ALL) or _g(m, EQUITY_PARENT)
    cur_a = _g(m, CUR_ASSET)
    cur_l = _g(m, CUR_LIAB)
    cash = _g(m, CASH)
    debt = sum(x for x in (_g(m, ST_DEBT), _g(m, LT_DEBT), _g(m, BOND)) if x)

    net_margin = (np_ttm / rev_ttm * 100) if rev_ttm and np_ttm is not None else 0.0
    roe_latest = None
    if np_ttm is not None and eq_all:
        roe_latest = np_ttm / eq_all * 100

    growth = None
    if rev_latest is not None and rev_prev:
        growth = (rev_latest / rev_prev - 1) * 100

    health = {
        'current_ratio': round(cur_a / cur_l, 3) if cur_a and cur_l else None,
        'debt_ratio': round(liab / asset * 100, 2) if liab and asset else None,
        'net_margin_pct': round(net_margin, 2),
        'cash': round(cash / YI, 2) if cash else None,
        'total_debt': round(debt / YI, 2) if debt else None,
        'equity': round(eq_all / YI, 2) if eq_all else None,
    }

    dupont = {}
    if rev_ttm and asset and eq_all:
        dupont = {
            'net_margin_pct': round(net_margin, 2),
            'asset_turnover': round(rev_ttm / asset, 3),
            'equity_multiplier': round(asset / eq_all, 2),
            'roe_reconstructed_pct': round(net_margin * (rev_ttm / asset) * (asset / eq_all), 2),
            'roe_quality': 'margin_driven' if net_margin > 15 else 'turnover_driven',
        }

    div_rows = db.execute(
        "select ex_date, cash_div from adj_factors where symbol = ? and cash_div is not null "
        "and cash_div > 0 order by ex_date", (code,)
    ).fetchall()
    div_years, div_amounts, div_yields = [], [], []
    by_year: dict[str, float] = {}
    for d, amt in div_rows:
        if d is None:
            continue
        by_year[str(d.year)] = by_year.get(str(d.year), 0.0) + float(amt)
    price = db.execute("select close from stock_snapshot where symbol = ?", (code,)).fetchone()
    price = price[0] if price else None
    for y in sorted(by_year)[-5:]:
        div_years.append(y)
        div_amounts.append(round(by_year[y], 3))
        div_yields.append(round(by_year[y] / price * 100, 2) if price else 0.0)

    ocf = _g(m, OCF)
    capex = _g(m, CAPEX)
    fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

    return {
        'report_dates': [str(d) for d in dates],
        'financial_period': str(latest),
        'financial_years': years,
        'revenue_history': revenue_history,
        'net_profit_history': profit_history,
        'roe_history': roe_history,
        'revenue_ttm': round(rev_ttm / YI, 2) if rev_ttm else None,
        'net_profit_ttm': round(np_ttm / YI, 2) if np_ttm is not None else None,
        'revenue_growth_yoy': round(growth, 2) if growth is not None else None,
        'revenue_growth': f'{growth:+.1f}%' if growth is not None else '—',
        'revenue_growth_period': str(latest),
        'revenue_growth_basis': 'reported_yoy',
        'revenue_growth_source': 'StockX.financials_raw(合并报表)',
        'roe': f'{roe_latest:.1f}%' if roe_latest is not None else '—',
        'roe_mrq': round(roe_latest, 2) if roe_latest is not None else None,
        'net_margin': f'{net_margin:.1f}%',
        'financial_health': health,
        'dupont': dupont,
        'fcf_yi': round(fcf / YI, 2) if fcf is not None else None,
        'ocf_yi': round(ocf / YI, 2) if ocf is not None else None,
        'dividend_years': div_years,
        'dividend_amounts': div_amounts,
        'dividend_yields': div_yields,
    }


def build_kline(db, code: str) -> dict:
    from fetch_kline import compute_indicators, _extract_for_viz, STAGE_LABEL

    rows = db.execute(
        "select date, open, high, low, close, volume, amount, turnover_rate "
        "from bars_1d where symbol = ? order by date", (code,)
    ).fetchall()
    if not rows:
        return {}
    klines = [{
        '日期': str(r[0]), '开盘': r[1], '最高': r[2], '最低': r[3],
        '收盘': r[4], '成交量': r[5], '成交额': r[6], '换手率': r[7],
    } for r in rows]

    ind = compute_indicators(klines)
    viz = _extract_for_viz(klines)
    stage = ind.get('stage', 0)
    ma_align = '多头排列' if ind.get('ma_bull_alignment') else '非多头'
    dif, hist = ind.get('macd_dif') or 0, ind.get('macd_hist') or 0
    if ind.get('macd_golden_cross') and dif > 0:
        macd_label = '金叉水上'
    elif dif > 0 and hist < 0:
        macd_label = '死叉水上'
    elif dif < 0:
        macd_label = '水下'
    else:
        macd_label = '中性'
    rsi = ind.get('rsi_14')

    data = {
        'kline_count': len(klines),
        'indicators': ind,
        'stage': STAGE_LABEL.get(stage, '—'),
        'ma_align': ma_align,
        'macd': macd_label,
        'rsi': f'{rsi:.0f}' if rsi is not None else '—',
    }
    data.update(viz)
    return data


def build_peers(db, code: str, industry: str | None) -> dict:
    if not industry:
        return {}
    rows = db.execute(
        "select s.symbol, s.name, v.pe_ttm, v.pb_mrq, v.total_mv "
        "from securities s join valuation v on v.symbol = s.symbol and v.date = ? "
        "where s.industry = ? and v.pe_ttm > 0 order by v.total_mv desc limit 12",
        (TD, industry),
    ).fetchall()
    if not rows:
        return {}
    peer_table = []
    for sym, nm, pe, pb, mv in rows:
        peer_table.append({
            'code': sym, 'name': nm,
            'pe': round(pe, 1) if pe else None,
            'pb': round(pb, 2) if pb else None,
            'market_cap_yi': round(mv, 1) if mv else None,
            'is_self': sym == code,
        })
    peers_wo_self = [p for p in peer_table if not p['is_self'] and p['pe']]
    avg_pe = statistics.mean(p['pe'] for p in peers_wo_self) if peers_wo_self else None
    self_row = next((p for p in peer_table if p['is_self']), None)
    return {
        'industry': industry,
        'peer_table': peer_table,
        'peer_count': len(peers_wo_self),
        'peer_avg_pe': round(avg_pe, 1) if avg_pe else None,
        'self_pe': self_row['pe'] if self_row else None,
        'rank': next((i + 1 for i, p in enumerate(peer_table) if p['is_self']), None),
    }


def build_valuation(db, code: str, basic: dict) -> dict:
    hist = db.execute(
        "select date, pe_ttm, pb_mrq from valuation where symbol = ? and date >= ? "
        "and pe_ttm is not null order by date", (code, date(2021, 11, 3)),
    ).fetchall()
    pe_now = basic.get('pe_ttm')
    pb_now = basic.get('pb')
    pe_q = pb_q = None
    if hist:
        pe_series = [r[1] for r in hist if r[1] and r[1] > 0]
        if pe_series and pe_now:
            pe_q = round(sum(1 for v in pe_series if v <= pe_now) / len(pe_series) * 100, 1)
        pb_series = [r[2] for r in hist if r[2] and r[2] > 0]
        if pb_series and pb_now:
            pb_q = round(sum(1 for v in pb_series if v <= pb_now) / len(pb_series) * 100, 1)
    return {
        '_valuation_source': 'StockX.valuation(5年日频)',
        'pe': f'{pe_now:.2f}' if pe_now else '—',
        'pb': f'{pb_now:.2f}' if pb_now else '—',
        'pe_quantile': f'{pe_q}%分位' if pe_q is not None else None,
        'pb_quantile': f'{pb_q}%分位' if pb_q is not None else None,
        'pe_5y_median': round(statistics.median([r[1] for r in hist if r[1] and r[1] > 0]), 2) if hist else None,
        'lookback_days': len(hist),
    }


def build_capital_flow(db, code: str) -> dict:
    rows = db.execute(
        "select date, main_net_inflow from capital_flow where symbol = ? "
        "order by date desc limit 20", (code,),
    ).fetchall()
    flow = [{'日期': str(d), '主力净流入-净额': v} for d, v in rows if v is not None]
    unlock = db.execute(
        "select unlock_date, unlock_ratio from lockup_expiry where symbol = ? "
        "and unlock_date between ? and ?", (code, TD, date(2027, 11, 3)),
    ).fetchall()
    return {
        'main_fund_flow_20d': flow,
        'main_5d_net_yi': round(sum(r[1] for r in rows[:5]) / YI, 3) if rows else None,
        'unlock_schedule': [{'date': str(d), 'ratio': r} for d, r in unlock],
    }


def build_margin(db, code: str) -> dict:
    rows = db.execute(
        "select date, margin_balance from margin where symbol = ? order by date desc limit 3",
        (code,),
    ).fetchall()
    return {'margin_balance_recent': [{'date': str(d), 'balance_yi': round(b / YI, 3)}
                                      for d, b in rows if b]}


def build_holder(db, code: str) -> dict:
    rows = db.execute(
        "select report_date, holder_count, change_ratio from holder_number "
        "where symbol = ? order by report_date desc limit 4", (code,),
    ).fetchall()
    return {'holder_trend': [{'report_date': str(d), 'holders': n, 'change_pct': c}
                             for d, n, c in rows]}


def build_trap(db, code: str, basic: dict, kline: dict) -> dict:
    signals = []
    turnover = basic.get('turnover_rate')
    if turnover is not None and turnover >= 15:
        signals.append(f'当日换手 {turnover:.1f}% ≥15%（情绪过热）')
    mv = basic.get('market_cap')
    if mv is not None and mv < 50:
        signals.append(f'总市值 {mv:.1f} 亿 < 50 亿（微盘壳风险）')
    chg = basic.get('change_pct')
    if chg is not None and chg >= 9.8:
        signals.append(f'当日涨幅 {chg:+.2f}%（涨停板）')
    pe = basic.get('pe_ttm')
    if pe is not None and pe <= 0:
        signals.append('PE_TTM ≤ 0（亏损）')
    return {
        'trap_level': '🟢 安全' if not signals else '🟡 需注意',
        'trap_score': max(0, 9 - len(signals) * 3),
        'signals_hit': f'{len(signals)}/8',
        'signals_hit_count': len(signals),
        'signals_hit_detail': signals or None,
        'recommendation': '本地量化信号未发现异常' if not signals else '；'.join(signals),
        'evidence_count': len(signals),
        'source': 'StockX 本地硬约束信号（非 UZI 全网舆情抓取）',
    }


def build_raw(db, code: str) -> dict:
    basic = build_basic(db, code)
    fin = build_financials(db, code)
    kline = build_kline(db, code)
    peers = build_peers(db, code, basic.get('industry'))
    valuation = build_valuation(db, code, basic)
    cap = build_capital_flow(db, code)
    raw = {
        'ticker': f'{code}.{"SZ" if code[0] in "03" else "SH"}',
        'market': 'A',
        'fetched_at': str(TD),
        '_profile_depth': 'lite-local',
        'fund_managers': [],
        'similar_stocks': [],
        'dimensions': {
            '0_basic': {'data': basic},
            '1_financials': {'data': fin},
            '2_kline': {'data': kline},
            '3_macro': {'data': {}},
            '4_peers': {'data': peers},
            '5_chain': {'data': {}},
            '6_research': {'data': {}},
            '7_industry': {'data': {}},
            '8_materials': {'data': {}},
            '9_futures': {'data': {}},
            '10_valuation': {'data': valuation},
            '11_governance': {'data': {}},
            '12_capital_flow': {'data': cap},
            '13_policy': {'data': {}},
            '14_moat': {'data': {}},
            '15_events': {'data': {}},
            '16_lhb': {'data': {'verified': False, 'status': 'no_local_source',
                                'lhb_count_30d': None}},
            '17_sentiment': {'data': {}},
            '18_trap': {'data': build_trap(db, code, basic, kline)},
            '19_contests': {'data': {}},
        },
        '_extra_local': {
            'margin': build_margin(db, code),
            'holder': build_holder(db, code),
        },
    }
    return raw


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


DCF_RULE_KEYWORDS = ('dcf', '内在价值', '安全边际', 'intrinsic')
IRR_RULE_KEYWORDS = ('irr', 'lbo', '杠杆收购')
IRR_CROSS_SECTION_SD_MAX = 0.5


def detect_model_invalid(models: dict, raw: dict) -> dict:
    """建模失效检测：DCF 内在价值 <=0 或 IRR 方差=0 时打 invalid 标记。

    失效判据（经济学含义）：
      1. DCF < 0 / 无输出：负内在价值意味着永续增长假设或折现率与商业模式不匹配，
         该模型对估值的任何结论都不再具备解释力；
      2. IRR 方差 = 0：LBO 股本或退出价值退化导致 IRR 恒为 0，或多情景收益率完全相同
         （模型退化为单一线性外推），说明杠杆收购检验没有产生有效信息。
    """
    dcf = models.get('dcf') or {}
    dcf_reasons: list[str] = []
    if models.get('dcf_error'):
        dcf_reasons.append('DCF 计算异常（异常栈见 model_errors）')
    intrinsic = dcf.get('dcf_intrinsic')
    if intrinsic is None:
        dcf_reasons.append('DCF 无内在价值输出')
    elif _f(intrinsic) <= 0:
        dcf_reasons.append(f'DCF 内在价值 {_f(intrinsic):.2f} <= 0')
    verdict_txt = str(dcf.get('dcf_verdict') or '')
    if any(k in verdict_txt for k in ('负', '不可用', 'N/A')):
        dcf_reasons.append(f'DCF 判定失效（{verdict_txt}）')

    irr_reasons: list[str] = []
    irr = dcf.get('lbo_irr_pct')
    if models.get('dcf_error'):
        irr_reasons.append('LBO 计算异常')
    if irr is None:
        irr_reasons.append('LBO IRR 无输出')
    elif _f(irr) == 0.0:
        irr_reasons.append('LBO IRR = 0（股本/退出价值退化，方差为 0）')

    scen_ret: list[float] = []
    try:
        d22 = (raw.get('dimensions', {}).get('22_deep_methods') or {}).get('data') or {}
        scen = ((d22.get('ic_memo') or {}).get('sections') or {}).get('VII_returns_scenarios') or []
        scen_ret = [_f(s.get('return_pct')) for s in scen
                    if isinstance(s, dict) and s.get('return_pct') is not None]
    except Exception:
        scen_ret = []
    if len(scen_ret) >= 2 and (max(scen_ret) - min(scen_ret)) == 0.0:
        irr_reasons.append(f'{len(scen_ret)} 情景收益率完全相同（{scen_ret[0]:.1f}%），模型方差为 0')

    return {
        'dcf_invalid': bool(dcf_reasons),
        'dcf_reasons': dcf_reasons,
        'irr_invalid': bool(irr_reasons),
        'irr_reasons': irr_reasons,
        'irr_scenarios': scen_ret,
        'invalid': bool(dcf_reasons or irr_reasons),
    }


def prune_invalid_models(panel: dict, flags: dict, ticker: str) -> dict:
    """从评委裁决中剔除依赖失效模型的票，并用原生公式重算共识。"""
    if not flags['invalid']:
        panel['invalid_models'] = flags
        panel['excluded_investors'] = []
        panel['consensus_before_prune'] = panel.get('panel_consensus')
        return panel

    kw: list[str] = []
    if flags['dcf_invalid']:
        kw.extend(DCF_RULE_KEYWORDS)
    if flags['irr_invalid']:
        kw.extend(IRR_RULE_KEYWORDS)
    reason = '建模失效剔除：' + '；'.join(flags['dcf_reasons'] + flags['irr_reasons'])

    excluded: list[dict] = list(panel.get('excluded_investors') or [])
    for m in panel.get('investors') or []:
        if m.get('mandate') == 'short' or m.get('signal') == 'skip':
            continue
        evidence = (m.get('pass') or []) + (m.get('fail') or [])
        text = ' '.join(str(r.get(k) or '') for r in evidence
                        for k in ('name', 'msg')).lower()
        if not any(k in text for k in kw):
            continue
        excluded.append({'investor_id': m.get('investor_id'), 'name': m.get('name'),
                         'group': m.get('group'), 'signal': m.get('signal'),
                         'score': m.get('score')})
        m.update({'signal': 'skip', 'score': None, 'confidence': 0,
                  'pass': [], 'fail': [], 'weight_pass': 0, 'weight_total': 0,
                  'model_invalid_excluded': True,
                  'abstention_category': 'missing_model',
                  'skip_reason': reason, 'verdict': '建模失效剔除',
                  'headline': reason, 'reasoning': reason, 'comment': reason})

    before = panel.get('consensus_before_prune')
    if before is None:
        before = panel.get('panel_consensus')
    from lib.pipeline.score_fns import _summarize_panel
    new = _summarize_panel(panel['investors'], ticker)
    new['invalid_models'] = flags
    new['excluded_investors'] = excluded
    new['consensus_before_prune'] = before
    return new


def evaluate(code: str, db) -> dict:
    from compute_deep_methods import compute_dim_20, compute_dim_21, compute_dim_22
    from lib.stock_features import extract_features, sanitize_features
    from lib.pipeline.score_fns import score_dimensions, generate_panel

    raw = build_raw(db, code)
    feats = sanitize_features(extract_features(raw, raw['dimensions']))

    models = {}
    try:
        raw['dimensions']['20_valuation_models'] = compute_dim_20(feats, raw)
        models['dcf'] = (raw['dimensions']['20_valuation_models']['data'] or {}).get('summary')
    except Exception:
        models['dcf_error'] = traceback.format_exc()[-300:]
    try:
        d20 = (raw['dimensions'].get('20_valuation_models') or {}).get('data') or {}
        raw['dimensions']['21_research_workflow'] = compute_dim_21(feats, raw, d20)
        models['research'] = (raw['dimensions']['21_research_workflow']['data'] or {}).get('summary')
    except Exception:
        models['research_error'] = traceback.format_exc()[-300:]
    try:
        d20 = (raw['dimensions'].get('20_valuation_models') or {}).get('data') or {}
        d21 = (raw['dimensions'].get('21_research_workflow') or {}).get('data') or {}
        raw['dimensions']['22_deep_methods'] = compute_dim_22(feats, raw, d20, d21)
        models['deep'] = (raw['dimensions']['22_deep_methods']['data'] or {}).get('summary')
    except Exception:
        models['deep_error'] = traceback.format_exc()[-300:]

    dims = score_dimensions(raw)
    panel = generate_panel(dims, raw)
    flags = detect_model_invalid(models, raw)
    panel = prune_invalid_models(panel, flags, raw['ticker'])
    return {'raw': raw, 'features': feats, 'dims': dims, 'panel': panel,
            'models': models, 'model_flags': flags}


def judge_uzi_pass(panel: dict) -> dict:
    cons = panel.get('panel_consensus')
    valid = panel.get('consensus_valid') is True
    votes = panel.get('vote_distribution') or {}
    buy = (votes.get('strongly_buy') or 0) + (votes.get('buy') or 0)
    avoid = votes.get('avoid') or 0
    checks = [
        {'name': '共识有效', 'pass': valid,
         'detail': f'consensus_valid={valid}'},
        {'name': f'共识分 ≥ {UZI_MARK_MIN_CONSENSUS}',
         'pass': cons is not None and cons >= UZI_MARK_MIN_CONSENSUS,
         'detail': f'{cons}'},
        {'name': '买入票 > 回避票', 'pass': buy > avoid,
         'detail': f'{buy} vs {avoid}'},
    ]
    ok = all(c['pass'] for c in checks)
    return {'pass': ok, 'mark': 'U' if ok else '', 'checks': checks}


def judge_uzi_direction(panel: dict) -> dict:
    """方向复核（独立于 U 标记的**方向口径**，仅用于并列展示，不参与 U 判定）。

    与 `judge_uzi_pass` 的差别只在第三条件：这里比的是**方向票**
    （`signal_distribution.bullish` vs `bearish`），而非动作档位
    （`vote_distribution` 的 buy vs avoid）。
    两者会给出不同结论（例：某票买入档位多于回避档位，但空头方向人数更多），
    这是刻意的：`U` 回答「评委集体愿不愿意动手买」，方向复核回答「评委集体方向看不看多」。
    **禁止把本函数结果并入 `uzi_mark`**（会改变 U 语义）。
    """
    cons = panel.get('panel_consensus')
    valid = panel.get('consensus_valid') is True
    sig = panel.get('signal_distribution') or {}
    bull = sig.get('bullish') or 0
    bear = sig.get('bearish') or 0
    checks = [
        {'name': '共识有效', 'pass': valid,
         'detail': f'consensus_valid={valid}'},
        {'name': f'共识分 ≥ {UZI_DIR_MIN_CONSENSUS}',
         'pass': cons is not None and cons >= UZI_DIR_MIN_CONSENSUS,
         'detail': f'{cons}'},
        {'name': '多头方向 > 空头方向', 'pass': bull > bear,
         'detail': f'{bull} vs {bear}'},
    ]
    ok = all(c['pass'] for c in checks)
    return {'pass': ok, 'mark': 'D' if ok else '', 'checks': checks}


def summarize(code: str, res: dict) -> dict:
    basic = res['raw']['dimensions']['0_basic']['data']
    fin = res['raw']['dimensions']['1_financials']['data']
    val = res['raw']['dimensions']['10_valuation']['data']
    kline = res['raw']['dimensions']['2_kline']['data']
    trap = res['raw']['dimensions']['18_trap']['data']
    dims = res['dims']
    panel = res['panel']

    inv = panel.get('investors') or []
    longs = [m for m in inv if m.get('mandate') != 'short' and m.get('signal') != 'skip']
    top_bull = sorted(longs, key=lambda m: -m.get('score', 0))[:5]
    top_bear = sorted(longs, key=lambda m: m.get('score', 0))[:5]

    mflags = res.get('model_flags') or {}
    dcf_raw = res['models'].get('dcf')
    research_raw = res['models'].get('research')
    if mflags.get('dcf_invalid'):
        dcf_out = None
        research_out = dict(research_raw or {})
        if research_out:
            research_out.update({'target_price': None, 'upside_pct': None,
                                 'invalid_note': 'DCF 失效：目标价依赖失效模型，已从裁决中剔除'})
    else:
        dcf_out = dcf_raw
        research_out = research_raw
    if mflags.get('irr_invalid') and dcf_out:
        dcf_out = dict(dcf_out)
        for k in list(dcf_out):
            if k.startswith('lbo'):
                dcf_out[k] = None
        dcf_out['lbo_excluded'] = 'IRR 模型方差为 0（无区分度），LBO/IRR 结论已剔除'

    dim_rows = {k: {'score': v.get('score'), 'weight': v.get('weight'),
                    'label': v.get('label')}
                for k, v in (dims.get('dimensions') or {}).items()}

    uzi_pass = judge_uzi_pass(panel)
    uzi_dir = judge_uzi_direction(panel)

    return {
        'code': code,
        'name': basic.get('name'),
        'industry': basic.get('industry'),
        'price': basic.get('price'),
        'pe_ttm': basic.get('pe_ttm'),
        'pb': basic.get('pb'),
        'market_cap_yi': basic.get('market_cap'),
        'turnover': basic.get('turnover_rate'),
        'pe_quantile': val.get('pe_quantile'),
        'pe_5y_median': val.get('pe_5y_median'),
        'revenue_ttm_yi': fin.get('revenue_ttm'),
        'net_profit_ttm_yi': fin.get('net_profit_ttm'),
        'roe': fin.get('roe'),
        'net_margin': fin.get('net_margin'),
        'debt_ratio': (fin.get('financial_health') or {}).get('debt_ratio'),
        'revenue_growth': fin.get('revenue_growth'),
        'financial_years': fin.get('financial_years'),
        'stage': kline.get('stage'),
        'rsi': kline.get('rsi'),
        'kline_stats': kline.get('kline_stats'),
        'trap': {'level': trap.get('trap_level'), 'signals': trap.get('signals_hit_detail')},
        'uzi_fundamental_score': dims.get('fundamental_score'),
        'uzi_dims': dim_rows,
        'uzi_consensus': panel.get('panel_consensus'),
        'uzi_verdict': (f'共识{panel.get("panel_consensus")}' if panel.get('panel_consensus') is not None
                        else '共识不可用'),
        'consensus_valid': panel.get('consensus_valid'),
        'consensus_warning': panel.get('consensus_warning'),
        'hollow_pct': panel.get('hollow_pct'),
        'signal_distribution': panel.get('signal_distribution'),
        'vote_distribution': panel.get('vote_distribution'),
        'consensus_formula': panel.get('consensus_formula'),
        'school_scores': {g: {'label': s['label'], 'consensus': s['consensus'],
                              'verdict': s['verdict'], 'active': s['n_active'],
                              'bull': s['bullish'], 'neu': s['neutral'],
                              'bear': s['bearish']}
                          for g, s in (panel.get('school_scores') or {}).items()},
        'top_bullish': [{'name': m['name'], 'score': m['score'], 'verdict': m['verdict'],
                         'headline': m['headline']} for m in top_bull],
        'top_bearish': [{'name': m['name'], 'score': m['score'], 'verdict': m['verdict'],
                         'headline': m['headline']} for m in top_bear],
        'dcf': dcf_out,
        'dcf_raw': dcf_raw,
        'research': research_out,
        'model_errors': {k: v for k, v in res['models'].items() if k.endswith('error')},
        'model_invalid': res.get('model_flags', {}).get('invalid', False),
        'model_invalid_flags': res.get('model_flags'),
        'excluded_investors': panel.get('excluded_investors') or [],
        'consensus_before_prune': panel.get('consensus_before_prune'),
        'uzi_mark': uzi_pass['mark'],
        'uzi_pass': uzi_pass['pass'],
        'uzi_pass_checks': uzi_pass['checks'],
        'uzi_dir_mark': uzi_dir['mark'],
        'uzi_dir_pass': uzi_dir['pass'],
        'uzi_dir_checks': uzi_dir['checks'],
    }


def apply_cross_section_irr_check(evaluated: dict) -> int:
    """截面 IRR 方差检测：全样本 IRR 完全相同即判定模型无区分度。

    单只标的的 IRR 方差为 0 已在 detect_model_invalid 中处理；但若所有标的 IRR
    都等于同一常数（如默认参数下的 21.7%），说明 LBO 模型只做了模板输出，
    对标的没有任何区分能力，属于建模失效，需整批打 invalid 并从裁决中剔除。
    """
    irr_vals = []
    for res in evaluated.values():
        v = (res['models'].get('dcf') or {}).get('lbo_irr_pct')
        if v is not None:
            irr_vals.append(_f(v))
    if len(irr_vals) < 3:
        return 0
    mean = sum(irr_vals) / len(irr_vals)
    sd = (sum((v - mean) ** 2 for v in irr_vals) / len(irr_vals)) ** 0.5
    if sd > IRR_CROSS_SECTION_SD_MAX:
        return 0

    hit = 0
    reason = (f'全样本 {len(irr_vals)} 只 IRR 标准差 {sd:.2f}pct'
              f'（区间 {min(irr_vals):.1f}%~{max(irr_vals):.1f}%），方差趋近于 0，'
              'LBO 模型无区分度')
    for res in evaluated.values():
        flags = res['model_flags']
        if flags['irr_invalid']:
            continue
        flags['irr_invalid'] = True
        flags['irr_reasons'].append(reason)
        flags['invalid'] = True
        hit += 1
        res['panel'] = prune_invalid_models(res['panel'], flags, res['raw']['ticker'])
    return hit


def latest_rec_date(db) -> date | None:
    row = db.execute(f"select max(rec_date) from {TABLE_RECOMMEND_POOL}").fetchone()
    return row[0] if row else None


def rec_codes(db, rec_date: date) -> list[str]:
    rows = db.execute(
        f"select distinct symbol from {TABLE_RECOMMEND_POOL} where rec_date = ? order by symbol",
        (rec_date,),
    ).fetchall()
    return [str(r[0]) for r in rows]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description='用本地 DuckDB 数据复跑 UZI 66 人评委打分（标的缺省取 recommend_pool 当日清单）')
    p.add_argument('--date', help='推荐日 YYYY-MM-DD，缺省取 recommend_pool 最新 rec_date')
    p.add_argument('--codes', help='逗号分隔的代码清单，缺省从 recommend_pool 该日去重取')
    p.add_argument('--limit', type=int, default=LIMIT_DEFAULT,
                   help=f'只评估前 N 只（按代码升序），缺省 {LIMIT_DEFAULT} = 全部')
    p.add_argument('--apply', action='store_true',
                   help='评估后把结果 UPSERT 进 DuckDB 表 uzi_review（缺省只写 JSON 文件）')
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    global TD
    args = parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    db = get_connection(read_only=True)

    if args.date:
        rec_date = date.fromisoformat(args.date)
    else:
        rec_date = latest_rec_date(db)
        if rec_date is None:
            print('❌ recommend_pool 为空，无法确定推荐日；请先运行 '
                  '`python -m stockx.recommend_pool --apply` 或用 --date 指定', flush=True)
            db.close()
            return 0

    if args.codes:
        codes = [c.strip() for c in args.codes.split(',') if c.strip()]
    else:
        codes = rec_codes(db, rec_date)
    if args.limit > 0:
        codes = codes[:args.limit]

    if not codes:
        print(f'❌ {rec_date} 的 {TABLE_RECOMMEND_POOL} 无标的，未评估', flush=True)
        db.close()
        return 0

    TD = rec_date
    CODES[:] = codes
    print(f'基准日 {TD} · 标的 {len(codes)} 只：{", ".join(codes)}', flush=True)

    evaluated = {}
    results = {}
    for code in CODES:
        print(f'▶ {code} ...', flush=True)
        try:
            evaluated[code] = evaluate(code, db)
            print('   已评分', flush=True)
        except Exception:
            results[code] = {'code': code, 'error': traceback.format_exc()[-800:]}
            print(f'   ❌ {code} 失败:\n{traceback.format_exc()[-400:]}', flush=True)
    db.close()

    n_cross = apply_cross_section_irr_check(evaluated)
    if n_cross:
        print(f'⚠️ 截面 IRR 方差为 0，{n_cross} 只标的追加 IRR invalid 标记', flush=True)

    for code, res in evaluated.items():
        s = summarize(code, res)
        results[code] = s
        print(f'   ✅ {s["name"]} 基本面 {s["uzi_fundamental_score"]} · 共识 {s["uzi_consensus"]} · '
              f'{s["uzi_verdict"]} · invalid={s["model_invalid"]} · '
              f'剔除评委 {len(s["excluded_investors"])} · 票型 {s["signal_distribution"]} · '
              f'标记 {s["uzi_mark"] or "-"} · 方向 {s["uzi_dir_mark"] or "-"}', flush=True)

    payload = json.dumps(results, ensure_ascii=False, indent=2, default=str)
    dated = OUT / f'uzi_eval_{rec_date}.json'
    dated.write_text(payload, encoding='utf-8')
    LATEST_FILE.write_text(payload, encoding='utf-8')
    meta = {
        'rec_date': str(rec_date),
        'codes': list(CODES),
        'n': len(CODES),
        'evaluated': len(evaluated),
        'failed': len(results) - len(evaluated),
        'marked': len([c for c, s in results.items() if s.get('uzi_mark')]),
        'marked_codes': [c for c, s in results.items() if s.get('uzi_mark')],
        'mark_rule': {
            'min_consensus': UZI_MARK_MIN_CONSENSUS,
            'require_valid': True,
            'require_buy_over_avoid': True,
        },
        'dir_marked': len([c for c, s in results.items() if s.get('uzi_dir_mark')]),
        'dir_marked_codes': [c for c, s in results.items() if s.get('uzi_dir_mark')],
        'dir_rule': {
            'min_consensus': UZI_DIR_MIN_CONSENSUS,
            'require_valid': True,
            'require_bull_over_bear': True,
        },
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    META_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\n写入 {dated}\n写入 {LATEST_FILE}\n写入 {META_FILE}', flush=True)

    if args.apply:
        from stockx.result_store import uzi_rows_from_payload, write_uzi_rows
        rows = uzi_rows_from_payload(results, str(rec_date),
                                     datetime.fromisoformat(meta['generated_at']))
        with get_connection() as wdb:
            n = write_uzi_rows(wdb, rows)
        print(f'[APPLY] {rec_date} 写入 {n} 行 -> uzi_review', flush=True)

    return 0


if __name__ == '__main__':
    sys.exit(main())