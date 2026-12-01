"""data_manager/sources/yfinance_src.py — 美股 / 港股数据源适配器（YFinanceSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（Yahoo Finance 海外行情源）。
  上游依赖：`sources/base.BaseSource`、`schemas.DataType`、`config`、yfinance（惰性）。
  下游引用：`data_manager/core.py`（源名 "yfinance"）。
  一句话原则：**本项目唯一的海外数据源**，A 股能力为零；美股代码集**硬编码 41 只**
  （`_US_STOCKS`），不覆盖全市场。

【02 作用与目的】
  yfinance 是免费且无需 token 的 Yahoo Finance 封装，本项目用它承担：
    - 美股股票列表（但**只是硬编码名单**，非全市场扫描）；
    - 美股日 K（`history`，默认取 5 年）；
    - 美股财报（`income_stmt`，年度利润表）；
    - 港股日 K（`<code>.HK` 后缀）。

  能力清单（`capabilities`，共 4 类）：
    美股列表 / 美股日 K / 美股财报 / 港股日 K

  设计要点：
    - **惰性导入**：`_get_yf()` 首次探测并缓存。
    - **代码集硬编码**：`_US_STOCKS` 是 41 只大盘股的静态列表（见 05 节）。
    - **港股后缀**：`f"{code.zfill(4)}.HK"` —— 4 位补零（如 `0700.HK`）。
    - **周期默认**：未传 `start_date` 时取 `period="5y"`。

【03 输入 / 输出】
  `_fetch_u_stock_list() -> DataFrame`
    列：code / name / industry / market_cap（逐只调 `Ticker.info`，极慢）
  `_fetch_u_daily_kline(code, start_date) -> DataFrame`
    列：code / date / open / high / low / close / volume / amount
  `_fetch_u_financials(code) -> DataFrame`
    列：code / report_date / revenue / net_income / gross_margin /
        operating_margin / net_margin / eps
    （`operating_margin` / `eps` 恒 None）
  `_fetch_h_daily_kline(code, start_date) -> DataFrame`
    列：code / date / open / high / low / close / volume / amount

【04 关键口径】
  - **`amount` 是自算的**：yfinance 不提供成交额，本模块用
    `close * volume` 近似（**注意：这是金额近似值，非真实成交额**，
    美股 volume 单位是「股」，港股是「股」，与 A 股的「手」不同）。
  - **`end_date` 参数被完全忽略**：三个 K 线方法签名里有 `end_date`，
    但**从未传给 `t.history`**（`history` 只用了 `start` 或 `period`）。
  - **`report_date` 来自列索引**：`income_stmt` 的列是 `Timestamp`（财年结束日），
    经 `strftime` 转 `YYYY-MM-DD`。
  - **`net_margin` / `gross_margin` 自算**：`ni/rev*100` / `gp/rev*100`，
    保留 2 位小数。
  - **港股代码补零到 4 位**：`zfill(4)`，与 Yahoo 的 `0700.HK` 制式对齐。

【05 限制与已知缺陷】
  - **美股列表是硬编码 41 只（严重）**：`_US_STOCKS` 是静态常量，
    **不是全市场扫描**，新增标的必须改代码；且列表内若有退市股
    （如 `SQ` 已被 Block 收购更名）会永久返回兜底空值行。
  - **`_fetch_u_stock_list` 无失败剔除**：单只 `Ticker.info` 失败时
    仍 append 一行 `{code, name=code, industry="", market_cap=0}`，
    **伪数据混入列表**，下游无法区分「真实 0 市值」与「取数失败」。
  - **`_fetch_u_stock_list` 极慢**：41 只逐只请求 + `time.sleep(REQUEST_DELAY)`，
    单次同步至少 41 个网络往返；且 `Ticker.info` 是 Yahoo 最容易触发限流的接口。
  - **`end_date` 参数被忽略（严重）**：三个 K 线方法的 `end_date` 形同虚设，
    调用方传了区间也拿不到裁剪结果 —— **违反 `fetch` 契约**，
    下游做区间增量同步时会重复拉全量。
  - **`period="5y"` 硬编码**：未传 `start_date` 时固定取 5 年，
    无法拉取更长历史（BaoStock / 通达信能到 10 年+）。
  - **`yf` 未判空即调用**：`_fetch_u_daily_kline` 等方法里 `yf = _get_yf()` 之后
    **没有 `if not yf: return pd.DataFrame()`**，yfinance 未安装时
    会抛 `AttributeError: 'NoneType' object has no attribute 'Ticker'`
    （其它源的同类方法都有判空，此处遗漏）。
  - **`_fetch_u_financials` 无 `yf` 判空**：同上。
  - **`_fetch_h_daily_kline` 无 `yf` 判空**：同上。
  - **财报字段名硬编码英文**：`"Total Revenue"` / `"Net Income"` / `"Gross Profit"`
    依赖 yfinance 的英文行名，Yahoo 改字段名即静默返回 None。
  - **`income_stmt` 只取年度**：季度财报（`quarterly_income_stmt`）不取。
  - **`eps` / `operating_margin` 恒 None**：声明了列但无数据。
  - **`amount = close * volume` 口径不明**：既非成交额也非成交股数，
    混入与 A 股同名列的表中会造成量纲混乱。
  - **港股 `market_cap` 缺失**：`_fetch_u_stock_list` 只覆盖美股，港股列表无实现
    （`capabilities` 里也没声明 `H_STOCK_LIST`，属一致）。

【06 维护指引】
  - **必修**：三个 K 线方法与 `_fetch_u_financials` 补 `yf` 判空。
  - **必修**：`end_date` 真正传入 `t.history(end=...)`，或在模块头明确
    「不支持 end 裁剪」并在 `fetch` 层裁剪。
  - **必修**：`_fetch_u_stock_list` 单只失败应**跳过**而非造伪行；
    或改从 `yf.Tickers` 批量接口取，降低限流风险。
  - `_US_STOCKS` → 建议改为「配置驱动 + 可热更新」，并定期核对退市 / 更名。
  - `amount` 建议改名为 `turnover_value` 或明确标注为近似值。
  - 如需季度财报 → 新增 `_fetch_u_financials_quarterly` 并登记能力。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# yfinance 惰性导入缓存
_yf_module = None
_yf_checked = False


def _get_yf():
    """惰性导入 yfinance 模块：首次探测并缓存，失败返回 None。"""
    global _yf_module, _yf_checked
    if not _yf_checked:
        _yf_checked = True
        try:
            import yfinance
            _yf_module = yfinance
        except ImportError:
            _yf_module = None
    return _yf_module


# 美股标的池：**硬编码 41 只大盘股**，非全市场扫描（见模块 05 节）
_US_STOCKS = [
    "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA", "BRK-B",
    "JPM", "V", "UNH", "MA", "HD", "DIS", "PYPL", "BAC", "CMCSA",
    "ADBE", "CRM", "NFLX", "INTC", "CSCO", "PFE", "KO", "PEP",
    "XOM", "CVX", "ABBV", "LLY", "MRK", "TMO", "ABT", "DHR",
    "QCOM", "TXN", "AVGO", "AMD", "UBER", "SQ", "SHOP", "SNAP",
]


class YFinanceSource(BaseSource):
    """美股 / 港股数据源适配器（能力与口径见模块 02 / 04 节）。"""

    name = "yfinance"
    # 能力声明：4 类（无港股列表，与实现一致）
    capabilities = {
        DataType.U_STOCK_LIST,
        DataType.U_DAILY_KLINE,
        DataType.U_FINANCIALS,
        DataType.H_DAILY_KLINE,
    }

    def is_available(self) -> bool:
        """yfinance 是否已安装。"""
        return _get_yf() is not None

    def _fetch_u_stock_list(self, **kwargs) -> pd.DataFrame:
        """美股列表：逐只调 `Ticker.info` 取名称 / 行业 / 市值。

        **失败时造伪行**（name=code, market_cap=0），下游无法区分（见模块 05 节）。
        """
        yf = _get_yf()
        rows = []
        for sym in _US_STOCKS:
            try:
                t = yf.Ticker(sym)
                info = t.info
                rows.append({
                    "code": sym,
                    "name": info.get("shortName", sym),
                    "industry": info.get("industry", ""),
                    "market_cap": info.get("marketCap", 0),
                })
                time.sleep(REQUEST_DELAY)
            except Exception:
                # 失败也 append：伪数据混入（见模块 05 节）
                rows.append({
                    "code": sym, "name": sym,
                    "industry": "", "market_cap": 0,
                })
        return pd.DataFrame(rows)

    def _fetch_u_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """美股日 K：有 `start_date` 用 `start=`，否则固定 `period="5y"`。

        **`end_date` 被忽略**，`yf` 未判空（见模块 05 节）。
        """
        yf = _get_yf()
        if not code:
            raise ValueError("code is required")
        t = yf.Ticker(code)
        if start_date:
            # YYYY-MM-DD → YYYYMMDD → 重新切三段（格式校验）
            sd = start_date.replace("-", "")
            start_dt = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
            hist = t.history(start=start_dt)
        else:
            # 未传起点时固定 5 年
            hist = t.history(period="5y")
        if hist is None or hist.empty:
            return pd.DataFrame()

        df = hist.reset_index()
        df["code"] = code
        df["date"] = df["Date"].dt.strftime("%Y-%m-%d")
        df = df.rename(columns={
            "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume",
        })
        # 成交额近似：收盘价 × 成交量（口径见模块 04 节）
        df["amount"] = df["close"] * df["volume"]

        target = ["code", "date", "open", "high", "low", "close", "volume", "amount"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_u_financials(self, code: str = "", **kwargs) -> pd.DataFrame:
        """美股财报：从 `income_stmt`（年度利润表）按列（财年）遍历。

        字段名硬编码英文；`operating_margin` / `eps` 恒 None（见模块 05 节）。
        """
        yf = _get_yf()
        if not code:
            raise ValueError("code is required")
        t = yf.Ticker(code)
        inc = t.income_stmt
        if inc is None or inc.empty:
            return pd.DataFrame()

        rows = []
        # 每一列代表一个财年（列索引是财年结束日 Timestamp）
        for col in inc.columns:
            dt = col.strftime("%Y-%m-%d") if hasattr(col, "strftime") else str(col)
            row = {
                "code": code,
                "report_date": dt,
                # 依赖 Yahoo 的英文行名，改字段名即静默 None
                "revenue": inc.loc["Total Revenue", col] if "Total Revenue" in inc.index else None,
                "net_income": inc.loc["Net Income", col] if "Net Income" in inc.index else None,
                "gross_margin": None,
                "operating_margin": None,
                "net_margin": None,
                "eps": None,
            }
            rev = row.get("revenue")
            ni = row.get("net_income")
            # 净利率自算：净利润 / 营收 × 100
            if rev and rev != 0 and ni is not None:
                row["net_margin"] = round(ni / rev * 100, 2)
            gp = inc.loc["Gross Profit", col] if "Gross Profit" in inc.index else None
            # 毛利率自算：毛利 / 营收 × 100
            if rev and rev != 0 and gp is not None:
                row["gross_margin"] = round(gp / rev * 100, 2)
            rows.append(row)

        return pd.DataFrame(rows)

    def _fetch_h_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """港股日 K：代码补零到 4 位后加 `.HK`（如 `0700.HK`）。

        **`end_date` 被忽略**，`yf` 未判空（见模块 05 节）。
        """
        yf = _get_yf()
        if not code:
            raise ValueError("code is required")
        # 港股制式：4 位补零 + .HK 后缀
        symbol = f"{code.zfill(4)}.HK"
        t = yf.Ticker(symbol)
        if start_date:
            sd = start_date.replace("-", "")
            start_dt = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
            hist = t.history(start=start_dt)
        else:
            hist = t.history(period="5y")
        if hist is None or hist.empty:
            return pd.DataFrame()

        df = hist.reset_index()
        df["code"] = code
        df["date"] = df["Date"].dt.strftime("%Y-%m-%d")
        df = df.rename(columns={
            "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume",
        })
        df["amount"] = df["close"] * df["volume"]

        target = ["code", "date", "open", "high", "low", "close", "volume", "amount"]
        return df[[c for c in target if c in df.columns]]