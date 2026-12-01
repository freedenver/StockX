"""data_manager/sources/baostock.py — BaoStock 数据源适配器（BaoStockSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（BaoStock 免费历史行情 / 估值源）。
  上游依赖：`sources/base.BaseSource`、`schemas.DataType`、`config`、baostock（惰性）。
  下游引用：`data_manager/core.py`（源名 "baostock"）。
  一句话原则：**BaoStock 只提供「日 / 周 / 月 K + 估值 + 财报」，
  且必须先在进程级登录一次（`login` / `logout` 是全局状态）。**

【02 作用与目的】
  BaoStock 的优势是「免费、历史长、带 PE/PB/PS/PCF 估值列」，
  因此在本项目里主要承担 **A 股估值（`A_VALUATION`）的兜底源**，
  以及日 / 周 / 月 K 的备选源。

  能力清单（`capabilities`，共 6 类）：
    A 股列表 / 日 K / 周 K / 月 K / 估值 / 财报

  设计要点：
    - **惰性导入**：`_get_bs()` 首次调用才 `import baostock`。
    - **进程级登录**：`_BS_LOGGED_IN` 是模块级全局标记，`_ensure_login()` 幂等；
      析构依赖 `_logout()`（**但无人调用**，见 05 节）。
    - **代码制式转换**：本地用 6 位纯数字，BaoStock 用 `sh.600000` / `sz.000001`，
      由 `_bs_code` / `_raw_code` 双向转换。
    - **行式结果集**：BaoStock 返回 `rs` 游标，需 `while rs.next()` 逐行取，
      再用 `rs.fields` 作列名重建 DataFrame。

【03 输入 / 输出】
  `_fetch_a_stock_list() -> DataFrame`
    列：code / name / industry / list_date / delist_date / market / list_status
    （`name` / `industry` / `delist_date` 恒为空，见 05 节）
  `_fetch_a_daily_kline(code, start_date, end_date) -> DataFrame`
    列：code / date / open / high / low / close / volume / amount / turn /
        pe_ttm / pb_mrq / ps_ttm / pct_chg（估值三列恒 None）
  `_fetch_a_weekly_kline` / `_fetch_a_monthly_kline -> DataFrame`
    列：date / code / open / high / low / close / volume / amount（**未改名**）
  `_fetch_a_valuation(code, start_date, end_date) -> DataFrame`
    列：code / date / pe_ttm / pb_mrq / ps_ttm / pcf_ttm
  `_fetch_a_financials(code, start_year) -> DataFrame`
    列：code / report_date / roe / net_margin / gross_margin

【04 关键口径】
  - **`adjustflag`（复权标志）**：`"1"` 后复权 / `"2"` 前复权 / `"3"` 不复权。
    日 / 周 / 月 K 用 `"2"`（前复权）；**估值用 `"3"`（不复权）** ——
    估值与价格无关，用不复权可避免复权因子污染 PE/PB 计算。
  - **日期双制式**：本地 `YYYY-MM-DD` ↔ BaoStock `YYYY-MM-DD`；
    代码里先 `replace("-","")` 再重切三段，等价于格式校验。
  - **登录是全局状态**：`bs.login()` 成功后，所有查询共享同一连接；
    多线程 / 多进程下会互相串台（见 05 节）。
  - **财报固定取 Q4**：`query_profit_data(quarter=4)` 只拿年报，
    季报 / 中报不取（见 05 节）。

【05 限制与已知缺陷】
  - **`_logout()` 从未被调用（严重）**：模块级 `_BS_LOGGED_IN` 一旦置 True
    就再不复位，进程退出时也不登出 —— 服务端会话泄漏，长期运行会占满连接数。
  - **登录无异常处理**：`bs.login()` 返回值未检查，登录失败后
    `_BS_LOGGED_IN` 仍被置 True，后续所有查询都返回空表而无提示。
  - **`_fetch_a_stock_list` 的 `name` 恒为空（严重）**：`query_all_stock` 只返回
    code + tradeDate，代码把 `tradeDate` 改名为 `list_date`（**语义错误**：
    交易日 ≠ 上市日），`name` / `industry` 置空 —— 股票名称全丢，下游无法展示。
  - **周 / 月 K 未重命名列**：`_fetch_a_weekly_kline` / `_fetch_a_monthly_kline`
    直接返回 BaoStock 原始列（`pctChg` 未转 `pct_chg` 等），
    与日 K 的列契约不一致，下游统一处理会 KeyError。
  - **周 / 月 K 无 `turn` / 估值列**：与日 K 的列集不同，契约不齐。
  - **`query_all_stock(day=today)` 用今天**：非交易日返回空表，
    且没有「回退最近交易日」逻辑（违反 PRM 20-30 的 90 日回退口径）。
  - **`rs.next()` 循环无错误检查**：BaoStock 的 `rs.error_code` 未校验，
    查询失败时静默得到空表（fail-closed 方向正确，但无法区分「无数据」与「出错」）。
  - **`_fetch_a_valuation` 用不复权 `"3"`**：虽合理，但未在文档中说明，
    与日 K 的前复权并存时容易被误认为口径不一致。
  - **无分页 / 批量接口**：逐股查询，全市场 5000+ 只时耗时极长。
  - **`time.sleep(REQUEST_DELAY)` 未使用**：本模块 import 了但基本没用，
    限流完全依赖 `BaseSource._rate_limit()`。

【06 维护指引】
  - **必修**：在 `DataManager` 或进程退出钩子里调用 `_logout()`；
    或改为「每次查询前登录、查询后登出」的短连接模式。
  - **必修**：`_fetch_a_stock_list` 改用 `query_stock_basic`（含 `ipoDate` / `stock_name`），
    不要用 `query_all_stock`（那个只返回交易日历内的代码）。
  - **必修**：周 / 月 K 补 `rename` 与 `pct_chg` 列，与日 K 列契约对齐。
  - **必修**：`query_all_stock(day=...)` 加 90 日回退（PRM 20-30）。
  - 新增能力 → `capabilities` 登记 + `_fetch_<value>` 实现。
  - 注意 `adjustflag` 语义：估值类必须 `"3"`，价格类用 `"2"`，改前先查文档。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# baostock 惰性导入缓存 + 进程级登录标记（见模块 05 节）
_bs_module = None
_bs_checked = False
_BS_LOGGED_IN = False


def _get_bs():
    """惰性导入 baostock：首次探测并缓存，失败返回 None（不抛异常）。"""
    global _bs_module, _bs_checked
    if not _bs_checked:
        _bs_checked = True
        try:
            import baostock
            _bs_module = baostock
        except ImportError:
            _bs_module = None
    return _bs_module


def _bs_code(raw: str) -> str:
    """6 位代码 → BaoStock 制式：6/9 开头加 `sh.`，其余加 `sz.`；已带前缀则原样返回。"""
    if "." in raw:
        return raw
    if raw.startswith(("6", "9")):
        return f"sh.{raw}"
    return f"sz.{raw}"


def _raw_code(bs_code: str) -> str:
    """BaoStock 制式 → 6 位纯数字（取 `.` 后一段）。"""
    return bs_code.split(".")[-1]


class BaoStockSource(BaseSource):
    """BaoStock 数据源适配器（能力与口径见模块 02 / 04 节）。"""

    name = "baostock"
    # 能力声明：列表 / 日 K / 周 K / 月 K / 估值 / 财报（共 6 类）
    capabilities = {
        DataType.A_STOCK_LIST,
        DataType.A_DAILY_KLINE,
        DataType.A_WEEKLY_KLINE,
        DataType.A_MONTHLY_KLINE,
        DataType.A_VALUATION,
        DataType.A_FINANCIALS,
    }

    def is_available(self) -> bool:
        """baostock 是否已安装（注意：可安装 ≠ 已登录成功）。"""
        return _get_bs() is not None

    def _ensure_login(self):
        """幂等登录：仅在未登录时调用 `bs.login()`。

        **不检查登录返回值**（见模块 05 节）。
        """
        global _BS_LOGGED_IN
        bs = _get_bs()
        if not _BS_LOGGED_IN and bs:
            bs.login()
            _BS_LOGGED_IN = True

    def _logout(self):
        """登出并复位标记（**当前无任何调用方**，见模块 05 节）。"""
        global _BS_LOGGED_IN
        bs = _get_bs()
        if _BS_LOGGED_IN and bs:
            bs.logout()
            _BS_LOGGED_IN = False

    def _fetch_a_stock_list(self, **kwargs) -> pd.DataFrame:
        """A 股列表：仅 code / market 有效，`name` / `industry` / `delist_date` 恒空。

        `tradeDate` 被改名为 `list_date`（语义错误：交易日 ≠ 上市日，见模块 05 节）。
        """
        bs = _get_bs()
        self._ensure_login()
        # 用「今天」作为交易日历参数：非交易日返回空表（无回退逻辑）
        today = datetime.now().strftime("%Y-%m-%d")

        rs = bs.query_all_stock(day=today)
        rows = []
        # BaoStock 行式游标：必须 while rs.next() 逐行取
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        # 只保留标准 A 股代码（过滤指数等 sh.000001 之外的非股票代码）
        df = df[df["code"].str.match(r"^(sh|sz)\.\d{6}$")]
        rename_map = {}
        if "tradeDate" in df.columns:
            # 语义错位：tradeDate（交易日）被当作 list_date（上市日）
            rename_map["tradeDate"] = "list_date"
        df = df.rename(columns=rename_map)
        # 名称与行业该接口不提供 → 置空（下游无法展示股票名）
        df["name"] = ""
        df["industry"] = ""
        if "list_date" not in df.columns:
            df["list_date"] = ""
        df["delist_date"] = ""
        df["list_status"] = "1"
        df["market"] = df["code"].apply(
            lambda c: "SH" if str(c).startswith("sh") else "SZ"
        )
        df["code"] = df["code"].apply(_raw_code)
        return df[["code", "name", "industry", "list_date", "delist_date",
                    "market", "list_status"]]

    def _fetch_a_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股日 K（`adjustflag="2"` 前复权）；估值三列恒 None。"""
        bs = _get_bs()
        self._ensure_login()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")
        # 日期制式：先去横线再重切三段（等价于格式校验）
        sd = start_date.replace("-", "")
        sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
        ed = end_date.replace("-", "")
        ed = f"{ed[:4]}-{ed[4:6]}-{ed[6:8]}"
        bsc = _bs_code(code)

        rs = bs.query_history_k_data_plus(
            bsc,
            "date,code,open,high,low,close,volume,amount,turn,pctChg",
            start_date=sd, end_date=ed,
            frequency="d", adjustflag="2"
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        df = df.rename(columns={
            "date": "date", "open": "open", "high": "high",
            "low": "low", "close": "close", "volume": "volume",
            "amount": "amount", "turn": "turn", "pctChg": "pct_chg",
        })
        df["code"] = code
        # 估值列不由此接口提供
        df["pe_ttm"] = None
        df["pb_mrq"] = None
        df["ps_ttm"] = None

        result_cols = ["code", "date", "open", "high", "low", "close",
                       "volume", "amount", "turn", "pe_ttm", "pb_mrq",
                       "ps_ttm", "pct_chg"]
        return df[[c for c in result_cols if c in df.columns]]

    def _fetch_a_weekly_kline(self, code: str = "", start_date: str = "",
                              end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股周 K（前复权）。

        **列未重命名**：返回 BaoStock 原始列，与日 K 的列契约不一致（见模块 05 节）。
        """
        bs = _get_bs()
        self._ensure_login()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")
        sd = start_date.replace("-", "")
        sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
        ed = end_date.replace("-", "")
        ed = f"{ed[:4]}-{ed[4:6]}-{ed[6:8]}"
        bsc = _bs_code(code)

        rs = bs.query_history_k_data_plus(
            bsc,
            "date,code,open,high,low,close,volume,amount",
            start_date=sd, end_date=ed,
            frequency="w", adjustflag="2"
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        df["code"] = code
        # 直接返回原始列（未 rename、无 pct_chg，见模块 05 节）
        return df

    def _fetch_a_monthly_kline(self, code: str = "", start_date: str = "",
                               end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股月 K（前复权）；列同样未重命名（见模块 05 节）。"""
        bs = _get_bs()
        self._ensure_login()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")
        sd = start_date.replace("-", "")
        sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
        ed = end_date.replace("-", "")
        ed = f"{ed[:4]}-{ed[4:6]}-{ed[6:8]}"
        bsc = _bs_code(code)

        rs = bs.query_history_k_data_plus(
            bsc,
            "date,code,open,high,low,close,volume,amount",
            start_date=sd, end_date=ed,
            frequency="m", adjustflag="2"
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        df["code"] = code
        return df

    def _fetch_a_valuation(self, code: str = "", start_date: str = "",
                           end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股估值（PE/PB/PS/PCF）。

        `adjustflag="3"` 不复权：估值与价格无关，避免复权因子污染（见模块 04 节）。
        """
        bs = _get_bs()
        self._ensure_login()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")
        sd = start_date.replace("-", "")
        sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:8]}"
        ed = end_date.replace("-", "")
        ed = f"{ed[:4]}-{ed[4:6]}-{ed[6:8]}"
        bsc = _bs_code(code)

        rs = bs.query_history_k_data_plus(
            bsc,
            "date,code,peTTM,pbMRQ,psTTM,pcfNCFTTM",
            start_date=sd, end_date=ed,
            # 不复权（估值口径）
            frequency="d", adjustflag="3"
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        df = df.rename(columns={
            "date": "date", "peTTM": "pe_ttm",
            "pbMRQ": "pb_mrq", "psTTM": "ps_ttm",
            "pcfNCFTTM": "pcf_ttm",
        })
        df["code"] = code
        target = ["code", "date", "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_financials(self, code: str = "", start_year: str = "",
                            **kwargs) -> pd.DataFrame:
        """A 股财报：**固定取 Q4（年报）**，季报 / 中报不取（见模块 05 节）。"""
        bs = _get_bs()
        self._ensure_login()
        if not code:
            raise ValueError("code is required")
        if not start_year:
            start_year = DEFAULT_START_DATE[:4]
        bsc = _bs_code(code)

        # 固定 quarter=4：只取年报，季报 / 中报被丢弃
        rs = bs.query_profit_data(
            code=bsc, year=int(start_year), quarter=4
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=rs.fields)
        df["code"] = code
        df = df.rename(columns={
            "statDate": "report_date",
            "roeAvg": "roe",
            "netProfitMargin": "net_margin",
            "gpMargin": "gross_margin",
        })
        target = ["code", "report_date", "roe", "net_margin", "gross_margin"]
        return df[[c for c in target if c in df.columns]]