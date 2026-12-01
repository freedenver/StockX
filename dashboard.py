"""dashboard.py — 推荐股票池 Web Dashboard（本地只读服务）

【01 模块定位】
  层归属：应用层·展示出口，只读 `recommend_pool` 与行情/财务表，不写任何数据。
  上游依赖：标准库 `http.server`（零新增依赖）、`stockx.db.connect(read_only=True)`、
           `stockx/recommend_pool.py` 的池表名与查询口径。
  下游引用：浏览器访问 `http://127.0.0.1:8765/`；页面静态文件 `dashboard_web/index.html`。
  一句话原则：**只做「读库 → 组装 JSON → 前端渲染」，选股判定与价位方案不在此重算。**

【02 作用与目的】
  提供三类能力：
    1. 按推荐日期浏览当日推荐池（代码 / 名称 / 逻辑 / 现价 / 买入区间 / 止损 / 目标 / 盈亏比 / 估值质量）；
    2. 按代码 / 名称 / 逻辑关键词检索，并查看某只股票的历史推荐记录；
    3. 点选个股后下钻：K 线（含均线与支撑压力）、大资金流向、价格预判、财务与估值明细。

【03 输入 / 输出】
  CLI：`python dashboard.py [--host 127.0.0.1] [--port 8765]`
    --host   监听地址，默认 `127.0.0.1`（仅本机可访问）。**禁止**改成 `0.0.0.0`：
             本服务无鉴权、无并发限流，暴露到公网等于把全库行情与财务数据公开。
    --port   监听端口，默认 `8765`。被占用时换端口（如 `--port 9000`），前端无需改（同源访问）。
  接口（全部 GET，返回 UTF-8 JSON；失败统一为 `{"ok": false, "error": "..."}`）：
    `/api/health`                                   健康检查，返回 `{"ok": true}`
    `/api/dates`                                    推荐日期列表（含当日条数与股票数）
    `/api/recommendations?date=&symbol=&q=&limit=`  推荐池查询（三条件可任意组合，`limit` 默认 500）
    `/api/stock/<symbol>?days=&flow_days=`          个股详情（估值/财务/K线/资金流/价格预判/推荐历史/同花顺外链）
      days       K 线取最近 N 个交易日，默认 250（约一年），用于前端 MA60 与近端高低点计算；
      flow_days  资金流取最近 N 个交易日，默认 60，用于主力 5 日 / 20 日统计与柱状图。
      `<symbol>` 必须是 6 位数字，非法代码直接返回 400（`_SYMBOL_RE` 门禁）。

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
    北交所走 `stockpage.10jqka.com.cn/{code}/`（北交所 marketId 无公开可靠取值，故不猜数字）。

【05 限制与已知缺陷】
  - 单机本地服务，无鉴权、无并发限流，仅绑定 127.0.0.1 时用于本机查看；
  - K 线图依赖 ECharts CDN，离线环境下图表不可用（表格与数值仍可用）；
  - 价格预判只做静态技术位，不含公告、业绩、跳空等事件冲击；
  - 每请求新建只读连接（DuckDB 多进程写入时不宜长驻连接），单请求开销可接受；
  - **改本文件必须重启进程才生效**：`index.html` 每次请求读盘（改完刷新即可），
    但 Python 代码与常量在启动时已载入内存。

【06 维护指引】
  - 新增接口 → 在 `Handler.do_GET` 的 `path` 分支里加一段，并同步本文件 03 段接口清单、
    `docs/architecture.md` 7.6.1 与 `docs/data_pipeline.md` 7.1；
  - 新增 CLI 参数 → 在 `main()` 的 `argparse` 里加，并同步本文件 03 段与 `docs/data_pipeline.md` 7.1；
  - 改字段口径 → 先改 `stockx/recommend_pool.py` / `stockx/units.py`，本文件只消费；
  - 改同花顺映射 → 只动顶部 `_THS_*` 常量区，门禁为 `tests/test_dashboard_ths_link.py`（23 项）；
  - 前端改动只动 `dashboard_web/index.html`，不在 Python 里内嵌大段 HTML。
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from stockx.db import TABLE_RECOMMEND_POOL, connect
from stockx.units import CASH_DIV_PER_SHARES

_ROOT = Path(__file__).resolve().parent
_WEB_DIR = _ROOT / "dashboard_web"
_INDEX = _WEB_DIR / "index.html"
_SYMBOL_RE = re.compile(r"^[0-9]{6}$")

YI = 1e8

_THS_ANALYSIS_URL = "https://search.10jqka.com.cn/stock-analysis?stockCode={code}&marketId={market_id}"
_THS_STOCKPAGE_URL = "http://stockpage.10jqka.com.cn/{code}/"
_THS_MARKET_ID = {"SH": 17, "SZ": 33}
_THS_BJ_CODE_PREFIXES = ("4", "8", "92")

API_LIMIT_DEFAULT = 500
API_KLINE_DAYS_DEFAULT = 250
API_FLOW_DAYS_DEFAULT = 60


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