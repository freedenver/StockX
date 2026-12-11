"""dashboard.py — 推荐股票池 Web Dashboard（本地只读服务 + 本地收藏夹）

【01 模块定位】
  层归属：应用层·展示出口，只读 `recommend_pool` 与行情/财务表，**不写任何业务表**。
  唯一写操作：用户收藏（`data/favorites.json`），属个人状态文件，不入 DuckDB、不参与选股。
  上游依赖：标准库 `http.server`（零新增依赖）、`stockx.db.connect(read_only=True)`、
           `stockx/recommend_pool.py` 的池表名与查询口径。
  下游引用：浏览器访问 `http://127.0.0.1:8765/`；页面静态文件 `dashboard_web/index.html`。
  一句话原则：**只做「读库 → 组装 JSON → 前端渲染」，选股判定与价位方案不在此重算。**

【02 作用与目的】
  提供五类能力：
    1. 按推荐日期浏览当日推荐池（代码 / 名称 / 逻辑 / 现价 / 买入区间 / 止损 / 目标 / 盈亏比 / 估值质量）；
    2. 按代码 / 名称 / 逻辑关键词检索，并查看某只股票的历史推荐记录；
    3. 点选个股后下钻：K 线（含均线与支撑压力）、大资金流向、价格预判、财务与估值明细；
    4. 展示 UZI 66 人评委的本地复核结果（`data/_uzi_review/` 产物，只读 JSON，不重算分数）；
    5. 收藏夹：自定义文件夹 + 每只股票一条注释，持久化到 `data/favorites.json`。

【03 输入 / 输出】
  CLI：`python dashboard.py [--host 127.0.0.1] [--port 8765]`
    --host   监听地址，默认 `127.0.0.1`（仅本机可访问）。**禁止**改成 `0.0.0.0`：
             本服务无鉴权、无并发限流，暴露到公网等于把全库行情与财务数据公开。
    --port   监听端口，默认 `8765`。被占用时换端口（如 `--port 9000`），前端无需改（同源访问）。
  接口（全部 GET，返回 UTF-8 JSON；失败统一为 `{"ok": false, "error": "..."}`）：
    `/api/health`                                   健康检查，返回 `{"ok": true}`
    `/api/dates`                                    推荐日期列表（含当日条数与股票数）
    `/api/recommendations?date=&symbol=&q=&limit=`  推荐池查询（三条件可任意组合，`limit` 默认 500）
    `/api/uzi?date=`                                UZI 66 人评委复核结果（读 `uzi_eval.json` + `uzi_eval_meta.json`）
       `date` 与 meta 的 `rec_date` 不一致时返回 `available: false` 并给出原因（不返回错期数据）
    `/api/favorites`                                收藏夹全量状态（`folders` / `codes` / `total` / `default_folder`）
    `/api/stock/<symbol>?days=&flow_days=`          个股详情（估值/财务/K线/资金流/价格预判/推荐历史/同花顺外链）
      days       K 线取最近 N 个交易日，默认 250（约一年），用于前端 MA60 与近端高低点计算；
      flow_days  资金流取最近 N 个交易日，默认 60，用于主力 5 日 / 20 日统计与柱状图。
      `<symbol>` 必须是 6 位数字，非法代码直接返回 400（`_SYMBOL_RE` 门禁）。
  写接口（唯一）：
    `POST /api/favorites`   body = `{"action": "...", ...}`，返回与 GET 同构的全量状态。
      `add_folder`     `{name}`                                 新建文件夹（≤20 字，重名报错）
      `rename_folder`  `{folder, name}`                         改名（「默认收藏」不可改）
      `delete_folder`  `{folder}`                               删除文件夹（其内股票一并移除，「默认收藏」不可删）
      `add_stock`      `{folder?, code, name?, note?}`          加股票；已存在则更新注释/名称（不重复加）
      `update_note`    `{folder, code, note}`                   改注释（≤200 字）
      `move_stock`     `{folder, code, to}`                     跨文件夹移动（目标已有同码则报错）
      `remove_stock`   `{folder, code}`                         从单个文件夹移除
      `unfavorite`     `{code}`                                 从全部文件夹移除（前端 ★ 取消收藏）

【04 关键口径】
  - 金额：`fund_flow_daily.main_amount` 等字段**原始单位为元**，`/api/stock` 的 `fund_flow` 数组
    原样透出（由前端 `renderFlow` 除以 `1e8` 显示为亿元）；仅 `forecast.fund.main_5d_yi` /
    `main_20d_yi` 在后端已换算为亿元，两处口径不同，勿混用；
  - 市值：`valuation.total_mv` / `circ_mv` 已是亿元，原样输出；
  - 总股本：`total_mv(亿元) ÷ 最新收盘价(元)` = **亿股**；
  - PE 分位：取最近 3 年 `pe_ttm>0` 样本，当前 PE 在其中的分位（0~100）；
  - 股息率：近 365 天 `adj_factors.cash_div` 之和 ÷ 10 ÷ 收盘价 × 100（走 `stockx.units` 口径）；
  - 价格预判是**技术位推演**（均线 / 近端高低点 / ATR），不是收益承诺，页面必须标注免责声明；
  - 同花顺外链 `ths_url` 由后端 `ths_url()` 统一生成（前端不再自算 marketId）：沪 17 / 深 33 /
    北交所走 `stockpage.10jqka.com.cn/{code}/`（北交所 marketId 无公开可靠取值，故不猜数字）；
  - UZI 复核：`/api/uzi` 只读 `data/_uzi_review/uzi_eval.json`（最新一次）与 `uzi_eval_meta.json`
    （`rec_date` / `codes` / `n` / `marked` / `generated_at`），**不在服务端重算任何评委分数或共识**；
    UZI 共识与推荐池评分是**两套独立体系，禁止在前端加权合并成一个总分**；
  - **U 标记**（`uzi_mark`）由 `_uzi_local_eval.py` 的 `judge_uzi_pass` 判定并写入产物，
    本服务只透传 `uzi_mark` / `uzi_pass` / `uzi_pass_checks` 三个字段，**不在此处复算阈值**；
  - **方向复核**（`uzi_dir_mark`，值 `D`）由 `judge_uzi_direction` 判定并写入产物，
    只透传 `uzi_dir_mark` / `uzi_dir_pass` / `uzi_dir_checks`，同样**不复算**；
    它与 `U` 只在第③条不同（`D` 比 `bullish > bearish`，`U` 比 `buy > avoid`），
    **两套标记并列展示、禁止合并**（合并即改变 `U` 的语义）；
  - **两套分布原样透传**：`signal_distribution`（方向票 多/中/空）与
    `vote_distribution`（动作票 强买/买入/关注/观望/回避/跳过），前端只做展示与求和，
    服务端**不做任何合并或改口径**。
  - 收藏夹口径：`data/favorites.json` 为**用户个人状态**（非行情数据），一文件存全部文件夹；
    默认收藏夹「默认收藏」恒存在且不可改名/删除（前端主表格 ★ 一键收藏的落点）；
    同一只股票可在多个文件夹各存一条注释，`codes` 是去重后的并集，仅用于主表格 ★ 高亮；
    写入走「临时文件 + `os.replace`」原子替换，进程内 `_FAV_LOCK` 串行化，**并发写不丢数据**。

【05 限制与已知缺陷】
  - 单机本地服务，无鉴权、无并发限流，仅绑定 127.0.0.1 时用于本机查看；
  - K 线图依赖 ECharts CDN，离线环境下图表不可用（表格与数值仍可用）；
  - 价格预判只做静态技术位，不含公告、业绩、跳空等事件冲击；
  - 每请求新建只读连接（DuckDB 多进程写入时不宜长驻连接），单请求开销可接受；
  - `/api/uzi` 依赖 `_uzi_local_eval.py` 的产物文件，**未生成时返回 `available: false`**（不报错）；
    UZI 22 维中约 12 维本地无数据源，共识分只反映可本地化的维度，**不可与线上 UZI 直接对比**；
  - **改本文件必须重启进程才生效**：`index.html` 每次请求读盘（改完刷新即可），
    但 Python 代码与常量在启动时已载入内存；
  - 收藏夹是单用户设计：多浏览器窗口同时改同一文件夹时以「最后落盘」为准（无版本号/冲突合并）。

【06 维护指引】
  - 新增接口 → 在 `Handler.do_GET` 的 `path` 分支里加一段，并同步本文件 03 段接口清单、
    `docs/architecture.md` 7.6.1 与 `docs/data_pipeline.md` 7.1；
  - 收藏夹改动 → 后端只动 `_fav_*` / `favorites_state()` / `favorite_action()` 三处，
    新增动作必须在 `favorite_action` 的 `act` 分支里显式实现（未知动作一律报错，不静默通过）；
    数据文件位置与容量上限在顶部 `_FAV_*` 常量区；
  - 新增 CLI 参数 → 在 `main()` 的 `argparse` 里加，并同步本文件 03 段与 `docs/data_pipeline.md` 7.1；
  - 改字段口径 → 先改 `stockx/recommend_pool.py` / `stockx/units.py`，本文件只消费；
  - 改同花顺映射 → 只动顶部 `_THS_*` 常量区，门禁为 `tests/test_dashboard_ths_link.py`（23 项）；
  - UZI 复核数据更新 → 先跑 `python _uzi_local_eval.py --date <推荐日>` 再跑 `_uzi_report.py`，
    本服务只读产物，不负责生成；
  - 前端改动只动 `dashboard_web/index.html`，不在 Python 里内嵌大段 HTML。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from stockx.db import TABLE_RECOMMEND_POOL, connect
from stockx.result_store import query_uzi as _db_query_uzi
from stockx.units import CASH_DIV_PER_SHARES

_ROOT = Path(__file__).resolve().parent
_WEB_DIR = _ROOT / "dashboard_web"
_INDEX = _WEB_DIR / "index.html"
_SYMBOL_RE = re.compile(r"^[0-9]{6}$")

_UZI_DIR = _ROOT / "data" / "_uzi_review"
_UZI_LATEST = _UZI_DIR / "uzi_eval.json"
_UZI_META = _UZI_DIR / "uzi_eval_meta.json"

YI = 1e8

_THS_ANALYSIS_URL = "https://search.10jqka.com.cn/stock-analysis?stockCode={code}&marketId={market_id}"
_THS_STOCKPAGE_URL = "http://stockpage.10jqka.com.cn/{code}/"
_THS_MARKET_ID = {"SH": 17, "SZ": 33}
_THS_BJ_CODE_PREFIXES = ("4", "8", "92")

API_LIMIT_DEFAULT = 500
API_KLINE_DAYS_DEFAULT = 250
API_FLOW_DAYS_DEFAULT = 60
UZI_TOP_INVESTORS = 3

_FAV_PATH = _ROOT / "data" / "favorites.json"
_FAV_DEFAULT_FOLDER = "默认收藏"
_FAV_FOLDER_MAX = 20
_FAV_NOTE_MAX = 200
_FAV_NAME_MAX = 40
_FAV_LOCK = threading.Lock()


def _val(v):
    """把 NaN / NaT / numpy 标量 / 日期转成 JSON 可序列化的原生值。"""
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):
        return v.item()
    return v


def _records(df: pd.DataFrame) -> list[dict]:
    """DataFrame → JSON 友好 dict 列表。"""
    if df is None or df.empty:
        return []
    return [{k: _val(v) for k, v in rec.items()} for rec in df.to_dict("records")]


def _round(v, n=4):
    v = _val(v)
    return None if v is None else round(float(v), n)


def _num(v, default=None):
    v = _val(v)
    return default if v is None else float(v)


def _ma(series: pd.Series, n: int):
    if len(series) < n:
        return None
    return _round(series.tail(n).mean(), 3)


def _forecast(kline: pd.DataFrame, flow: pd.DataFrame) -> dict:
    """技术位推演：均线 / 近端高低点 / ATR / 主力资金，给出支撑压力与区间。"""
    if kline.empty:
        return {"ok": False, "reason": "无 K 线数据"}
    close_s = kline["close"].astype(float)
    high_s = kline["high"].astype(float)
    low_s = kline["low"].astype(float)
    close = float(close_s.iloc[-1])

    ma5, ma10 = _ma(close_s, 5), _ma(close_s, 10)
    ma20, ma60 = _ma(close_s, 20), _ma(close_s, 60)
    ma120, ma250 = _ma(close_s, 120), _ma(close_s, 250)

    tr = pd.concat(
        [high_s - low_s, (high_s - close_s.shift(1)).abs(), (low_s - close_s.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr14 = _round(tr.tail(14).mean(), 3)

    low20, low60 = _round(low_s.tail(20).min(), 3), _round(low_s.tail(60).min(), 3)
    high20, high60 = _round(high_s.tail(20).max(), 3), _round(high_s.tail(60).max(), 3)
    high250 = _round(high_s.tail(250).max(), 3)

    trend = "震荡"
    if ma20 and ma60 and ma120:
        if close > ma20 > ma60 > ma120:
            trend = "多头排列"
        elif close < ma20 < ma60 < ma120:
            trend = "空头排列"

    bias20 = _round((close / ma20 - 1) * 100, 2) if ma20 else None

    def _uniq(seq):
        out = []
        for k, v in seq:
            if all(abs(v - x) > 1e-6 for _, x in out):
                out.append((k, v))
        return out

    sup_candidates = [("20日低点", low20), ("60日低点", low60), ("MA20", ma20), ("MA60", ma60)]
    support = _uniq(sorted(
        [(k, v) for k, v in sup_candidates if v and v < close], key=lambda x: -x[1]
    ))[:3]
    res_candidates = [("20日高点", high20), ("60日高点", high60), ("250日高点", high250),
                      ("MA20", ma20), ("MA60", ma60)]
    resistance = _uniq(sorted(
        [(k, v) for k, v in res_candidates if v and v > close], key=lambda x: x[1]
    ))[:3]

    atr_pct = (atr14 / close * 100) if atr14 and close else 0.0
    target1 = resistance[0][1] if resistance else _round(close * (1 + 1.5 * atr_pct / 100), 3)
    target2 = resistance[1][1] if len(resistance) > 1 else _round(close * (1 + 3.0 * atr_pct / 100), 3)
    if target2 is not None and target1 is not None and target2 <= target1:
        target2 = _round(target1 + (atr14 or close * 0.02), 3)
    floor1 = support[0][1] if support else _round(close * (1 - 1.5 * atr_pct / 100), 3)

    dates_k = kline["date"].astype(str)
    d5 = dates_k.iloc[-5] if len(dates_k) >= 5 else dates_k.iloc[0]
    d20 = dates_k.iloc[-20] if len(dates_k) >= 20 else dates_k.iloc[0]
    main5 = main20 = main_ratio20 = None
    if not flow.empty:
        flow_dates = flow["date"].astype(str)
        main5 = _round(flow.loc[flow_dates >= d5, "main_amount"].astype(float).sum() / YI, 3)
        sum20 = float(flow.loc[flow_dates >= d20, "main_amount"].astype(float).sum())
        main20 = _round(sum20 / YI, 3)
        amt20 = float(kline["amount"].astype(float).tail(20).sum()) if "amount" in kline else 0.0
        if amt20 > 0:
            main_ratio20 = _round(sum20 / amt20 * 100, 2)

    notes = []
    notes.append(f"均线状态：{trend}；收盘价相对 MA20 偏离 {bias20}%。" if bias20 is not None
                 else f"均线状态：{trend}。")
    if atr14:
        notes.append(f"近 14 日 ATR≈{atr14} 元（约 {atr_pct:.2f}%），日常波动区间参考。")
    if support:
        notes.append("下方支撑：" + "、".join(f"{k} {v}" for k, v in support) + "。")
    if resistance:
        notes.append("上方压力：" + "、".join(f"{k} {v}" for k, v in resistance) + "。")
    if main20 is not None:
        direction = "净流入" if main20 > 0 else "净流出"
        notes.append(f"主力资金近 5 日 {main5} 亿、近 20 日 {main20} 亿（{direction}）。")
    if main_ratio20 is not None:
        notes.append(f"近 20 日主力净流入占成交额 {main_ratio20}%。")

    confidence = "中性"
    if trend == "多头排列" and (main5 or 0) > 0:
        confidence = "较高"
    elif trend == "空头排列" or (main5 is not None and main5 < 0):
        confidence = "谨慎"

    return {
        "ok": True,
        "close": _round(close, 3),
        "trend": trend,
        "confidence": confidence,
        "ma": {"ma5": ma5, "ma10": ma10, "ma20": ma20, "ma60": ma60,
               "ma120": ma120, "ma250": ma250},
        "atr14": atr14,
        "atr_pct": _round(atr_pct, 2),
        "bias20_pct": bias20,
        "support": [{"label": k, "price": v} for k, v in support],
        "resistance": [{"label": k, "price": v} for k, v in resistance],
        "range": {"low": floor1, "high": target1},
        "target1": target1,
        "target2": target2,
        "fund": {"main_5d_yi": main5, "main_20d_yi": main20, "main_ratio_20d_pct": main_ratio20},
        "notes": notes,
        "disclaimer": "以上为基于历史价格与资金流的技术位推演，不构成投资建议。",
    }


def ths_url(symbol: str, market: str | None = None) -> str:
    """同花顺外链：北交所走个股页（无公开 marketId），沪深走 stock-analysis。

    判定顺序：market == 'BJ' 或代码前缀 4/8/92 → 个股页；
    其次 market 为 SH / SZ 直接取映射表；market 缺失或未知时以代码 '6' 开头兜底为沪市。
    """
    code = str(symbol or "").strip()
    mk = str(market or "").strip().upper()
    if mk == "BJ" or code.startswith(_THS_BJ_CODE_PREFIXES):
        return _THS_STOCKPAGE_URL.format(code=code)
    if mk not in _THS_MARKET_ID:
        mk = "SH" if code.startswith("6") else "SZ"
    return _THS_ANALYSIS_URL.format(code=code, market_id=_THS_MARKET_ID[mk])


def stock_detail(symbol: str, days: int = 250, flow_days: int = 60) -> dict:
    """个股详情：基础信息 + 估值财务 + K 线 + 资金流 + 价格预判 + 推荐历史。"""
    with connect(read_only=True) as conn:
        info = conn.execute(
            """
            SELECT s.symbol, s.name, s.industry, s.market, s.list_date, si.is_st
            FROM securities s LEFT JOIN stock_info si ON si.code = s.symbol
            WHERE s.symbol = ?
            """,
            [symbol],
        ).df()

        kline = conn.execute(
            """
            SELECT b.date, b.open, b.high, b.low, b.close, b.volume, b.amount,
                   coalesce(b.turnover_rate, v.turnover_rate) AS turnover_rate,
                   coalesce(b.pct_chg, v.pct_chg) AS pct_chg
            FROM bars_1d b
            LEFT JOIN valuation v ON v.symbol = b.symbol AND v.date = b.date
            WHERE b.symbol = ?
            ORDER BY b.date DESC LIMIT ?
            """,
            [symbol, days],
        ).df()
        kline = kline.sort_values("date").reset_index(drop=True) if not kline.empty else kline

        valuation = conn.execute(
            """
            SELECT date, pe_ttm, pb_mrq, ps_ttm, pcf_ttm, total_mv, circ_mv,
                   turnover_rate, pct_chg
            FROM valuation WHERE symbol = ? ORDER BY date DESC LIMIT 1
            """,
            [symbol],
        ).df()

        fin = conn.execute(
            """
            SELECT report_date, roe, net_margin, gross_margin, revenue, net_profit,
                   revenue_growth, eps, bps, debt_ratio, current_ratio
            FROM financials WHERE symbol = ? ORDER BY report_date DESC LIMIT 1
            """,
            [symbol],
        ).df()

        flow = conn.execute(
            """
            SELECT date, main_amount, main_pct, super_amount, super_pct,
                   big_amount, big_pct, mid_amount, mid_pct, sml_amount, sml_pct
            FROM fund_flow_daily WHERE symbol = ?
            ORDER BY date DESC LIMIT ?
            """,
            [symbol, flow_days],
        ).df()
        flow = flow.sort_values("date").reset_index(drop=True) if not flow.empty else flow

        history = conn.execute(
            f"SELECT * FROM {TABLE_RECOMMEND_POOL} WHERE symbol = ? "
            f"ORDER BY rec_date DESC, logic_code",
            [symbol],
        ).df()

        latest_date = _val(kline["date"].iloc[-1]) if not kline.empty else None
        pe_pct = None
        div_yield = None
        if latest_date:
            pe_row = valuation.iloc[0] if not valuation.empty else None
            pe_cur = _num(pe_row["pe_ttm"]) if pe_row is not None else None
            if pe_cur and pe_cur > 0:
                start = (pd.Timestamp(latest_date) - timedelta(days=365 * 3)).strftime("%Y-%m-%d")
                pct = conn.execute(
                    """
                    SELECT count(*) FILTER (WHERE pe_ttm <= ?) AS below, count(*) AS total
                    FROM valuation
                    WHERE symbol = ? AND date >= ? AND date <= ? AND pe_ttm > 0
                    """,
                    [pe_cur, symbol, start, latest_date],
                ).fetchone()
                if pct and pct[1]:
                    pe_pct = round(pct[0] / pct[1] * 100, 2)
            div_start = (pd.Timestamp(latest_date) - timedelta(days=365)).strftime("%Y-%m-%d")
            div_sum = conn.execute(
                "SELECT sum(cash_div) FROM adj_factors "
                "WHERE symbol = ? AND ex_date >= ? AND ex_date <= ?",
                [symbol, div_start, latest_date],
            ).fetchone()[0]
            close_last = _num(kline["close"].iloc[-1])
            if div_sum and close_last:
                div_yield = round(float(div_sum) / CASH_DIV_PER_SHARES / close_last * 100, 2)

    base = _records(info)[0] if not info.empty else {"symbol": symbol}
    v = _records(valuation)[0] if not valuation.empty else {}
    f = _records(fin)[0] if not fin.empty else {}
    close_last = _num(kline["close"].iloc[-1]) if not kline.empty else None
    total_mv = _num(v.get("total_mv"))
    total_shares = round(total_mv / close_last, 4) if total_mv and close_last else None
    eps = _num(f.get("eps"))
    pe_ttm = _num(v.get("pe_ttm"))
    if eps is None and pe_ttm and pe_ttm > 0 and close_last:
        eps = round(close_last / pe_ttm, 4)

    metrics = {
        "price": _round(close_last, 3),
        "change_pct": _round(kline["pct_chg"].iloc[-1], 2) if not kline.empty else None,
        "pe_ttm": _round(pe_ttm, 2),
        "pe_pct": pe_pct,
        "pb": _round(v.get("pb_mrq"), 2),
        "ps_ttm": _round(v.get("ps_ttm"), 2),
        "div_yield": div_yield,
        "roe": _round(f.get("roe"), 2),
        "total_shares": total_shares,
        "eps": _round(eps, 4),
        "bps": _round(f.get("bps"), 4),
        "total_mv_yi": _round(total_mv, 2),
        "circ_mv_yi": _round(v.get("circ_mv"), 2),
        "turnover_rate": _round(kline["turnover_rate"].iloc[-1], 2) if not kline.empty else None,
        "gross_margin": _round(f.get("gross_margin"), 2),
        "debt_ratio": _round(f.get("debt_ratio"), 2),
        "revenue_growth": _round(f.get("revenue_growth"), 2),
        "report_date": f.get("report_date"),
    }

    return {
        "ok": True,
        "symbol": symbol,
        "basic": base,
        "ths_url": ths_url(symbol, base.get("market")),
        "metrics": metrics,
        "kline": _records(kline),
        "fund_flow": _records(flow),
        "forecast": _forecast(kline, flow),
        "pool_history": _records(history),
    }


def recommendations(date=None, symbol=None, q=None, limit=500) -> list[dict]:
    """推荐池查询：日期 / 代码 / 关键词三者可任意组合。"""
    sql = f"SELECT * FROM {TABLE_RECOMMEND_POOL} WHERE 1=1"
    params: list = []
    if date:
        sql += " AND rec_date = ?"
        params.append(date)
    if symbol:
        sql += " AND symbol = ?"
        params.append(symbol)
    if q:
        sql += " AND (symbol LIKE ? OR name LIKE ? OR logic_text LIKE ? OR logic_code LIKE ?)"
        params += [f"%{q}%"] * 4
    sql += " ORDER BY rec_date DESC, logic_code, score DESC LIMIT ?"
    params.append(int(limit))
    with connect(read_only=True) as conn:
        return _records(conn.execute(sql, params).df())


def dates() -> list[dict]:
    """推荐日期列表（含当日条数与覆盖股票数）。"""
    with connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            SELECT rec_date, count(*) AS rows_n, count(DISTINCT symbol) AS stocks_n
            FROM {TABLE_RECOMMEND_POOL}
            GROUP BY 1 ORDER BY 1 DESC
            """
        ).df()
    return _records(df)


def _uzi_json_dict(value):
    """把库内 JSON 文本列还原成 dict / list；空值回落空容器。"""
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _uzi_rows_from_db(date=None):
    """从 DuckDB `uzi_review` 读取复核结果并重建前端所需结构。

    只做字段搬运与 JSON 解码，不重算共识分、不复算 U 标记 / D 标记阈值。
    表内该日无数据时返回 None，由调用方回退到 JSON 产物。
    """
    try:
        with connect(read_only=True) as conn:
            df = _db_query_uzi(conn, date)
    except Exception:  # 表未建或库被占用时静默回退到 JSON
        return None
    if df is None or df.empty:
        return None

    rec_date = str(df.iloc[0]["rec_date"])[:10]

    def _i(v):
        return 0 if v is None or pd.isna(v) else int(v)

    rows: list[dict] = []
    for _, r in df.iterrows():
        row = {
            "code": r["symbol"],
            "name": r["name"],
            "industry": r["industry"],
            "price": r["price"],
            "pe_ttm": r["pe_ttm"],
            "pe_quantile": r["pe_quantile"],
            "uzi_fundamental_score": r["uzi_fundamental_score"],
            "uzi_consensus": r["uzi_consensus"],
            "verdict": r["uzi_verdict"],
            "consensus_valid": bool(r["consensus_valid"]) if not pd.isna(r["consensus_valid"]) else None,
            "consensus_warning": r["consensus_warning"],
            "hollow_pct": r["hollow_pct"],
            "signal_distribution": {
                "bullish": _i(r["signal_bullish"]), "neutral": _i(r["signal_neutral"]),
                "bearish": _i(r["signal_bearish"]), "skip": _i(r["signal_skip"]),
            },
            "vote_distribution": {
                "strongly_buy": _i(r["vote_strongly_buy"]), "buy": _i(r["vote_buy"]),
                "watch": _i(r["vote_watch"]), "wait": _i(r["vote_wait"]),
                "avoid": _i(r["vote_avoid"]), "n_a": _i(r["vote_na"]), "skip": _i(r["vote_skip"]),
            },
            "school_scores": _uzi_json_dict(r["school_scores"]) or {},
            "top_bullish": (_uzi_json_dict(r["top_bullish"]) or [])[:UZI_TOP_INVESTORS],
            "top_bearish": (_uzi_json_dict(r["top_bearish"]) or [])[:UZI_TOP_INVESTORS],
            "model_invalid": bool(r["model_invalid"]),
            "excluded_investors": _i(r["excluded_investors"]),
            "uzi_pass": bool(r["uzi_pass"]),
            "uzi_mark": r["uzi_mark"] or "",
            "uzi_pass_checks": _uzi_json_dict(r["uzi_pass_checks"]) or [],
            "uzi_dir_pass": bool(r["uzi_dir_pass"]),
            "uzi_dir_mark": r["uzi_dir_mark"] or "",
            "uzi_dir_checks": _uzi_json_dict(r["uzi_dir_checks"]) or [],
            "dcf_intrinsic": r["dcf_intrinsic"],
            "target_price": r["target_price"],
        }
        rows.append({k: _val(v) for k, v in row.items()})

    marked_codes = [x["code"] for x in rows if x["uzi_mark"]]
    dir_marked_codes = [x["code"] for x in rows if x["uzi_dir_mark"]]
    meta = {
        "rec_date": rec_date,
        "codes": [x["code"] for x in rows],
        "n": len(rows),
        "evaluated": len(rows),
        "failed": 0,
        "marked": len(marked_codes),
        "marked_codes": marked_codes,
        "dir_marked": len(dir_marked_codes),
        "dir_marked_codes": dir_marked_codes,
        "generated_at": str(df["generated_at"].max())[:19],
        "source": "duckdb.uzi_review",
    }
    rows.sort(key=lambda x: -(x.get("uzi_consensus") if x.get("uzi_consensus") is not None else -1))
    return {"ok": True, "available": True, "meta": meta, "rows": rows}


def uzi_evaluations(date=None) -> dict:
    """读取 UZI 复核结果：**优先 DuckDB `uzi_review`，缺表或该日无数据时回退 JSON 产物**。

    两条路径都只搬运产物字段，不在服务端重算任何分数、共识或标记。
    """
    empty = {"ok": True, "available": False, "meta": {}, "rows": []}
    db_result = _uzi_rows_from_db(date)
    if db_result is not None:
        return db_result

    if not _UZI_LATEST.exists() or not _UZI_META.exists():
        return {**empty, "reason": "尚未生成 UZI 复核结果，请先运行 "
                                  "`python _uzi_local_eval.py --date <推荐日> --apply`"}
    try:
        meta = json.loads(_UZI_META.read_text(encoding="utf-8"))
        raw = json.loads(_UZI_LATEST.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {**empty, "reason": f"UZI 产物读取失败：{type(exc).__name__}: {exc}"}

    rec_date = meta.get("rec_date")
    if date and date != rec_date:
        return {**empty, "meta": meta,
                "reason": f"UZI 复核结果仅覆盖 {rec_date}，当前筛选日为 {date}"}

    rows: list[dict] = []
    for code, r in raw.items():
        if "error" in r:
            rows.append({"code": code, "error": r["error"]})
            continue
        schools = r.get("school_scores") or {}
        rows.append({
            "code": code,
            "name": r.get("name"),
            "industry": r.get("industry"),
            "price": r.get("price"),
            "pe_ttm": r.get("pe_ttm"),
            "pe_quantile": r.get("pe_quantile"),
            "uzi_fundamental_score": r.get("uzi_fundamental_score"),
            "uzi_consensus": r.get("uzi_consensus"),
            "verdict": r.get("uzi_verdict"),
            "consensus_valid": r.get("consensus_valid"),
            "consensus_warning": r.get("consensus_warning"),
            "hollow_pct": r.get("hollow_pct"),
            "signal_distribution": r.get("signal_distribution") or {},
            "vote_distribution": r.get("vote_distribution") or {},
            "school_scores": {
                g: {"label": s.get("label"), "consensus": s.get("consensus"),
                    "verdict": s.get("verdict")}
                for g, s in schools.items()
            },
            "top_bullish": (r.get("top_bullish") or [])[:UZI_TOP_INVESTORS],
            "top_bearish": (r.get("top_bearish") or [])[:UZI_TOP_INVESTORS],
            "model_invalid": bool(r.get("model_invalid")),
            "excluded_investors": len(r.get("excluded_investors") or []),
            "uzi_pass": bool(r.get("uzi_pass")),
            "uzi_mark": r.get("uzi_mark") or "",
            "uzi_pass_checks": r.get("uzi_pass_checks") or [],
            "uzi_dir_pass": bool(r.get("uzi_dir_pass")),
            "uzi_dir_mark": r.get("uzi_dir_mark") or "",
            "uzi_dir_checks": r.get("uzi_dir_checks") or [],
            "dcf_intrinsic": (r.get("dcf") or {}).get("dcf_intrinsic"),
            "target_price": (r.get("research") or {}).get("target_price"),
        })
    rows.sort(key=lambda x: -(x.get("uzi_consensus") if x.get("uzi_consensus") is not None else -1))
    return {"ok": True, "available": True, "meta": meta, "rows": rows}


def _fav_now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fav_empty() -> dict:
    """空库形态：默认收藏夹恒存在，前端一键收藏（★）永远有落点。"""
    return {
        "version": 1,
        "folders": [{"name": _FAV_DEFAULT_FOLDER, "created_at": _fav_now(), "stocks": []}],
    }


def _fav_read() -> dict:
    """读 `data/favorites.json`；缺失或损坏一律回落到空库，绝不抛错中断页面。"""
    if not _FAV_PATH.exists():
        return _fav_empty()
    try:
        raw = json.loads(_FAV_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _fav_empty()
    if not isinstance(raw, dict) or not isinstance(raw.get("folders"), list):
        return _fav_empty()
    folders = []
    for f in raw["folders"]:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"].strip():
            continue
        stocks = []
        for s in f.get("stocks") or []:
            if not isinstance(s, dict):
                continue
            code = s.get("code")
            if not isinstance(code, str) or not _SYMBOL_RE.match(code):
                continue
            note = s.get("note") if isinstance(s.get("note"), str) else ""
            stocks.append({
                "code": code,
                "name": (s.get("name") if isinstance(s.get("name"), str) else "")[:_FAV_NAME_MAX],
                "note": note[:_FAV_NOTE_MAX],
                "added_at": s.get("added_at") if isinstance(s.get("added_at"), str) else "",
            })
        folders.append({
            "name": f["name"],
            "created_at": f.get("created_at") if isinstance(f.get("created_at"), str) else "",
            "stocks": stocks,
        })
    if not any(f["name"] == _FAV_DEFAULT_FOLDER for f in folders):
        folders.insert(0, {"name": _FAV_DEFAULT_FOLDER, "created_at": _fav_now(), "stocks": []})
    return {"version": 1, "folders": folders}


def _fav_write(data: dict) -> None:
    """先写临时文件再 `os.replace` 原子替换，避免半截 JSON 损坏用户收藏。"""
    _FAV_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FAV_PATH.with_name(_FAV_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _FAV_PATH)


def _fav_payload(data: dict) -> dict:
    codes = sorted({s["code"] for f in data["folders"] for s in f["stocks"]})
    return {
        "ok": True,
        "default_folder": _FAV_DEFAULT_FOLDER,
        "folders": data["folders"],
        "codes": codes,
        "total": len(codes),
    }


def _fav_folder(data: dict, name):
    for f in data["folders"]:
        if f["name"] == name:
            return f
    return None


def _fav_folder_name(v) -> str:
    name = v.strip() if isinstance(v, str) else ""
    if not name:
        raise ValueError("文件夹名不能为空")
    if len(name) > _FAV_FOLDER_MAX:
        raise ValueError(f"文件夹名不能超过 {_FAV_FOLDER_MAX} 个字符")
    return name


def _fav_code(v) -> str:
    code = v.strip() if isinstance(v, str) else ""
    if not _SYMBOL_RE.match(code):
        raise ValueError("股票代码必须是 6 位数字")
    return code


def _fav_note(v) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ValueError("注释必须是字符串")
    note = v.strip()
    if len(note) > _FAV_NOTE_MAX:
        raise ValueError(f"注释不能超过 {_FAV_NOTE_MAX} 个字符")
    return note


def favorites_state() -> dict:
    """GET /api/favorites：返回全部文件夹与去重后的收藏代码集合。"""
    return _fav_payload(_fav_read())


def favorite_action(action, payload: dict) -> dict:
    """POST /api/favorites 的唯一入口：校验 → 改内存副本 → 原子落盘 → 回传全量状态。

    约束：默认收藏夹不可改名/删除（前端 ★ 一键收藏依赖它恒存在）；
    代码与文件夹名重复一律显式报错，不静默覆盖用户的注释。
    """
    with _FAV_LOCK:
        data = _fav_read()
        act = action.strip() if isinstance(action, str) else ""

        if act == "add_folder":
            name = _fav_folder_name(payload.get("name"))
            if _fav_folder(data, name):
                raise ValueError(f"文件夹「{name}」已存在")
            data["folders"].append({"name": name, "created_at": _fav_now(), "stocks": []})

        elif act == "rename_folder":
            old = _fav_folder_name(payload.get("folder"))
            if old == _FAV_DEFAULT_FOLDER:
                raise ValueError(f"「{_FAV_DEFAULT_FOLDER}」是内置文件夹，不可改名")
            folder = _fav_folder(data, old)
            if folder is None:
                raise ValueError(f"文件夹「{old}」不存在")
            name = _fav_folder_name(payload.get("name"))
            if name != old and _fav_folder(data, name):
                raise ValueError(f"文件夹「{name}」已存在")
            folder["name"] = name

        elif act == "delete_folder":
            name = _fav_folder_name(payload.get("folder"))
            if name == _FAV_DEFAULT_FOLDER:
                raise ValueError(f"「{_FAV_DEFAULT_FOLDER}」是内置文件夹，不可删除")
            if _fav_folder(data, name) is None:
                raise ValueError(f"文件夹「{name}」不存在")
            data["folders"] = [f for f in data["folders"] if f["name"] != name]

        elif act == "add_stock":
            fname = _fav_folder_name(payload.get("folder") or _FAV_DEFAULT_FOLDER)
            folder = _fav_folder(data, fname)
            if folder is None:
                raise ValueError(f"文件夹「{fname}」不存在")
            code = _fav_code(payload.get("code"))
            name = payload.get("name")
            name = name.strip()[:_FAV_NAME_MAX] if isinstance(name, str) else ""
            note = _fav_note(payload.get("note"))
            row = next((s for s in folder["stocks"] if s["code"] == code), None)
            if row is None:
                folder["stocks"].append({
                    "code": code, "name": name, "note": note, "added_at": _fav_now(),
                })
            else:
                row["note"] = note
                if name:
                    row["name"] = name

        elif act == "update_note":
            fname = _fav_folder_name(payload.get("folder"))
            folder = _fav_folder(data, fname)
            if folder is None:
                raise ValueError(f"文件夹「{fname}」不存在")
            code = _fav_code(payload.get("code"))
            row = next((s for s in folder["stocks"] if s["code"] == code), None)
            if row is None:
                raise ValueError(f"文件夹「{fname}」中没有 {code}")
            row["note"] = _fav_note(payload.get("note"))

        elif act == "move_stock":
            fname = _fav_folder_name(payload.get("folder"))
            src = _fav_folder(data, fname)
            if src is None:
                raise ValueError(f"文件夹「{fname}」不存在")
            to = _fav_folder_name(payload.get("to"))
            dst = _fav_folder(data, to)
            if dst is None:
                raise ValueError(f"目标文件夹「{to}」不存在")
            code = _fav_code(payload.get("code"))
            row = next((s for s in src["stocks"] if s["code"] == code), None)
            if row is None:
                raise ValueError(f"文件夹「{fname}」中没有 {code}")
            if any(s["code"] == code for s in dst["stocks"]):
                raise ValueError(f"目标文件夹「{to}」已有 {code}")
            src["stocks"] = [s for s in src["stocks"] if s["code"] != code]
            dst["stocks"].append(row)

        elif act == "remove_stock":
            fname = _fav_folder_name(payload.get("folder"))
            folder = _fav_folder(data, fname)
            if folder is None:
                raise ValueError(f"文件夹「{fname}」不存在")
            code = _fav_code(payload.get("code"))
            folder["stocks"] = [s for s in folder["stocks"] if s["code"] != code]

        elif act == "unfavorite":
            code = _fav_code(payload.get("code"))
            for f in data["folders"]:
                f["stocks"] = [s for s in f["stocks"] if s["code"] != code]

        else:
            raise ValueError("未知操作")

        _fav_write(data)
        return _fav_payload(data)


class Handler(BaseHTTPRequestHandler):
    server_version = "StockXDashboard/1.0"

    def log_message(self, fmt, *args):
        print(f"[dashboard] {self.address_string()} {fmt % args}")

    def _send(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                if not _INDEX.exists():
                    self._send(b"dashboard_web/index.html not found",
                               "text/plain; charset=utf-8", 404)
                    return
                self._send(_INDEX.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._json({"ok": True})
                return

            if path == "/api/dates":
                self._json({"ok": True, "dates": dates()})
                return

            if path == "/api/recommendations":
                self._json({
                    "ok": True,
                    "rows": recommendations(
                        date=query.get("date", [None])[0],
                        symbol=query.get("symbol", [None])[0],
                        q=query.get("q", [None])[0],
                        limit=int(query.get("limit", [str(API_LIMIT_DEFAULT)])[0]),
                    ),
                })
                return

            if path == "/api/uzi":
                self._json(uzi_evaluations(date=query.get("date", [None])[0]))
                return

            if path == "/api/favorites":
                self._json(favorites_state())
                return

            if path.startswith("/api/stock/"):
                symbol = path.split("/")[-1]
                if not _SYMBOL_RE.match(symbol):
                    self._json({"ok": False, "error": "非法股票代码"}, 400)
                    return
                self._json(stock_detail(
                    symbol,
                    days=int(query.get("days", [str(API_KLINE_DAYS_DEFAULT)])[0]),
                    flow_days=int(query.get("flow_days", [str(API_FLOW_DAYS_DEFAULT)])[0]),
                ))
                return

            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self):
        """唯一写入口：`POST /api/favorites`（body 为 JSON，`action` 决定动作）。

        只写 `data/favorites.json`（用户收藏状态），**不触碰 DuckDB 任何表**；
        参数校验失败按 400 返回，落盘失败按 500 返回，前端统一按 `ok:false` 提示。
        """
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path != "/api/favorites":
            self._json({"ok": False, "error": "not found"}, 404)
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
            self._json(favorite_action(payload.get("action"), payload))
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except json.JSONDecodeError:
            self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
        except Exception as exc:
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)


def main() -> None:
    """CLI 入口：`python dashboard.py [--host 127.0.0.1] [--port 8765]`。"""
    parser = argparse.ArgumentParser(
        description="推荐股票池 Web Dashboard（本地只读服务）",
        epilog="示例：python dashboard.py --port 9000",
    )
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="监听地址，默认 127.0.0.1（仅本机）。禁止改 0.0.0.0：本服务无鉴权",
    )
    parser.add_argument(
        "--port", type=int, default=8765,
        help="监听端口，默认 8765；被占用时换一个即可，前端同源访问无需改动",
    )
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[dashboard] serving on http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()