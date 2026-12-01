"""data_manager/sources/akshare_src.py — akshare 数据源适配器（AKShareSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（akshare 源的具体实现）。
  上游依赖：`sources/base.BaseSource`（契约与限流）、`schemas.DataType`、
            `config`（默认起始日 / 请求间隔）、akshare（**可选依赖，惰性导入**）。
  下游引用：`data_manager/core.py`（经 `_register_sources` 注册，源名 "akshare"）。
  一句话原则：**本文件只负责「akshare 返回什么 → 重命名成本地列契约」的翻译，
  不做任何复权、估值推算、缺口填充。**

【02 作用与目的】
  akshare 是覆盖面最广的免费源（A/H 股列表、日 K、财报指标、资金流、北向、
  两融、龙虎榜、行业 / 概念板块），本适配器把这些接口统一映射到
  `DataTypeMeta.columns` 声明的列名，供 `DataManager` 无差别落盘。

  能力清单（`capabilities`，共 12 类）：
    A 股：列表 / 日 K / 财报 / 资金流 / 北向 / 两融 / 龙虎榜 / 行业板块 / 概念板块
    港股：列表 / 日 K / 基本信息

  设计要点：
    - **惰性导入**：`_get_ak()` 首次调用才 `import akshare`，且只探测一次
      （`_ak_checked` 标记），避免 import 本包时拖入重依赖。
    - **重试包装**：所有网络调用统一走 `self._retry(...)`，带退避；
      资金流 / 龙虎榜类接口额外设 `timeout=20`。
    - **列裁剪**：返回前统一 `df[[c for c in target if c in df.columns]]`，
      缺列不报错、多余列丢弃（**静默降级**，见 05 节）。

【03 输入 / 输出】
  所有 `_fetch_*` 方法接收 kwargs（由 `BaseSource.fetch` 透传），
  返回列名已对齐契约的 DataFrame；取不到数据统一返回**空 DataFrame**
  （而不是 None），以便 `BaseSource.fetch` 的失败计数生效。

  典型入参：
    `code`（6 位 A 股代码 / 5 位港股代码）、`start_date` / `end_date`（YYYY-MM-DD 或 YYYYMMDD）、
    `start_year`（财报起始年）。

【04 关键口径】
  - **日期格式双制式**：入参允许 `YYYY-MM-DD`，调 akshare 前统一 `replace("-","")`
    转 `YYYYMMDD`；`start_date` 缺省 `DEFAULT_START_DATE`，`end_date` 缺省今天。
  - **日 K 一律 `adjust="qfq"`（前复权）**：注意与 SSM 25-71 的转债口径冲突 ——
    转债 / 正股需**不复权**，本适配器只服务股票，转债不走此源（见 05 节）。
  - **估值列恒为 None**：`_fetch_a_daily_kline` 显式把 `pe_ttm/pb_mrq/ps_ttm` 置 None，
    真实估值须由 `A_VALUATION` 表提供（避免两表口径混用）。
  - **市场前缀**：`_market_prefix` 仅按首位判断（6/9 → sh，其余 → sz），
    北交所（8/4 开头）会被误判为 sz（见 05 节）。
  - **资金流降级链**：先取个股资金流，失败再取「今日排行」并按代码过滤；
    两次都空才返回空表。
  - **板块只取前 20 个**：`boards.head(20)` 硬编码，非全量（见 05 节）。

【05 限制与已知缺陷】
  - **板块只取前 20 个（严重）**：`_fetch_a_industry_board` / `_fetch_a_concept_board`
    用 `boards.head(20).iterrows()`，全市场行业板块约 90+、概念板块 300+，
    **实际覆盖率不足 10%**，且无任何提示；`board_code` 恒为空串（契约要求该列）。
  - **`_fetch_a_margin` 调错接口**：`ak.stock_margin_detail_sse(date="")`
    传空日期，返回的是「某日全市场」而非「该股全部历史」，
    且只覆盖上交所（深交所标的两融数据缺失）；`rq_sell` 语义错位
    （融券卖出量是股数，契约里与金额并列）。
  - **`_fetch_a_financials` 列映射脆弱**：靠中文关键字模糊匹配
    （`"营收" and "同"` → revenue_growth），akshare 改列名即静默漏列；
    且契约要求的 `revenue / net_profit / eps / bps / debt_ratio / current_ratio`
    **全部未产出**（只出 4 列），财报类下游计算会大面积缺字段。
  - **`_fetch_a_capital_flow` 的 rename 字典重复键语义含糊**：
    两个中文列名同时映射到 `main_net_inflow`，取决于 akshare 返回哪一列；
    `main_inflow` / `main_outflow` 恒为 None，而 `_validate_data` 恰好校验这三列，
    导致校验实际只靠 `main_net_inflow` 单列兜底。
  - **`_fetch_a_north_flow` 的 `sh/sz` 分项恒为 None**：契约要求
    `sh_net_inflow` / `sz_net_inflow`，实际只填了 `total_net_inflow`，
    北向分市场分析不可用。
  - **异常吞噬**：板块循环内 `except Exception: continue` 无日志，
    某板块取失败与「该板块无成分股」不可区分。
  - **`_get_ak()` 只探测一次**：首次 ImportError 后即使后续装了包，
    本进程内也永远返回 None（`_ak_checked` 不再复位）。
  - **`time.sleep(REQUEST_DELAY)` 绕过限流**：板块循环里直接 sleep 常量，
    没有走 `_rate_limit()`，与 `config.SOURCE_MIN_INTERVALS` 的精细限流脱节。
  - **无 User-Agent / 无代理配置**：akshare 内部自行处理，本层无法统一管控。
  - **`adjust="qfq"` 与 `A_ADJ_FACTOR` 表并存**：前复权价与复权因子两条路径
    可能得出不同结果，下游须明确以哪条为准（当前无口径声明）。
  - **港股代码补零 `zfill(5)`**：仅适配雪球接口格式，若换源会错位。

【06 维护指引】
  - **必修**：板块接口去掉 `head(20)`，改为全量遍历 + 进度回调；
    并补齐 `board_code`（akshare 板块列表里通常带代码列）。
  - **必修**：财报接口补全契约列（`revenue / net_profit / eps / bps /
    debt_ratio / current_ratio`），改用 `stock_financial_abstract` 类接口
    而非指标接口，避免中文关键字匹配。
  - **必修**：两融改调个股级接口（`stock_margin_detail_szse` / 按 code 过滤的明细），
    并明确 `rq_sell` 单位。
  - 新增能力 → 在 `capabilities` 登记 + 写 `_fetch_<data_type.value>`，
    并在 `schemas.py` 的 `source_preference` 中安排优先级位置。
  - 改列名 → 必须同步 `docs/data_pipeline.md` 与 `SCHEMA.md`（PRM 10-10）。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# akshare 惰性导入缓存：_ak_checked 保证只探测一次（见模块 05 节）
_ak_module = None
_ak_checked = False


def _get_ak():
    """惰性导入 akshare：首次调用探测并缓存，失败返回 None（不抛异常）。"""
    global _ak_module, _ak_checked
    if not _ak_checked:
        _ak_checked = True
        try:
            import akshare
            _ak_module = akshare
        except ImportError:
            _ak_module = None
    return _ak_module


def _market_prefix(code: str) -> str:
    """按代码首位判断交易所前缀：6/9 → sh，其余 → sz。

    注意：北交所（8/4 开头）会被误判为 sz（见模块 05 节）。
    """
    if code.startswith(("6", "9")):
        return "sh"
    return "sz"


class AKShareSource(BaseSource):
    """akshare 数据源适配器（能力与口径见模块 02 / 04 节）。"""

    name = "akshare"
    # 能力声明：共 12 类（A 股 9 类 + 港股 3 类）
    capabilities = {
        DataType.A_STOCK_LIST,
        DataType.A_DAILY_KLINE,
        DataType.A_FINANCIALS,
        DataType.A_CAPITAL_FLOW,
        DataType.A_NORTH_FLOW,
        DataType.A_MARGIN,
        DataType.A_LHB,
        DataType.A_INDUSTRY_BOARD,
        DataType.A_CONCEPT_BOARD,
        DataType.H_STOCK_LIST,
        DataType.H_DAILY_KLINE,
        DataType.H_BASIC,
    }

    def is_available(self) -> bool:
        """akshare 是否已安装（惰性探测，失败即视为不可用）。"""
        return _get_ak() is not None

    def _fetch_a_stock_list(self, **kwargs) -> pd.DataFrame:
        """A 股列表：代码 + 名称，其余字段（行业 / 上市日 / 退市日）**留空**。

        注意：`industry` / `list_date` / `delist_date` 恒为空串，
        行业与上市日期需其它源或后补（见模块 05 节）。
        """
        ak = _get_ak()
        df = self._retry(lambda: ak.stock_info_a_code_name())
        if df is None or df.empty:
            return pd.DataFrame()
        # 恒等 rename（akshare 已返回 code/name），保留以显式声明列契约
        df = df.rename(columns={"code": "code", "name": "name"})
        df["industry"] = ""
        df["list_date"] = ""
        df["delist_date"] = ""
        # 市场标记：6/9 开头记 SH，其余记 SZ（北交所会被误标）
        df["market"] = df["code"].apply(
            lambda c: "SH" if str(c).startswith(("6", "9")) else "SZ"
        )
        # 列表接口只返回在市标的，故统一标 1（正常交易）
        df["list_status"] = "1"
        return df[["code", "name", "industry", "list_date", "delist_date",
                    "market", "list_status"]]

    def _fetch_a_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股日 K 线（**前复权 qfq**）；估值三列显式置 None。

        日期入参允许 `YYYY-MM-DD`，调接口前统一去横线。
        """
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")
        # 日期制式转换：YYYY-MM-DD → YYYYMMDD
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")

        df = self._retry(
            lambda: ak.stock_zh_a_hist(
                symbol=code, period="daily",
                start_date=sd, end_date=ed, adjust="qfq"
            )
        )
        if df is None or df.empty:
            return pd.DataFrame()

        # 中 → 英列名映射（akshare 中文列契约）
        df = df.rename(columns={
            "日期": "date", "开盘": "open", "收盘": "close",
            "最高": "high", "最低": "low", "成交量": "volume",
            "成交额": "amount", "换手率": "turn", "涨跌幅": "pct_chg",
        })
        df["code"] = code
        # 估值列不在此源提供：显式置 None，避免与 A_VALUATION 表混用口径
        df["pe_ttm"] = None
        df["pb_mrq"] = None
        df["ps_ttm"] = None

        result_cols = ["code", "date", "open", "high", "low", "close",
                       "volume", "amount", "turn", "pe_ttm", "pb_mrq",
                       "ps_ttm", "pct_chg"]
        # 缺列不报错（静默裁剪，见模块 05 节）
        return df[[c for c in result_cols if c in df.columns]]

    def _fetch_a_financials(self, code: str = "", start_year: str = "",
                            **kwargs) -> pd.DataFrame:
        """A 股财报指标：靠中文关键字模糊匹配列名（**脆弱映射**，见模块 05 节）。

        只产出 4 个契约列（roe / net_margin / gross_margin / revenue_growth），
        契约中的 revenue / net_profit / eps / bps / debt_ratio / current_ratio 均缺。
        """
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        if not start_year:
            start_year = DEFAULT_START_DATE[:4]

        df = self._retry(
            lambda: ak.stock_financial_analysis_indicator(
                symbol=code, start_year=start_year
            )
        )
        if df is None or df.empty:
            return pd.DataFrame()

        # 关键字模糊匹配：akshare 改列名会静默漏列（无告警）
        rename_map = {}
        for col in df.columns:
            cl = col.lower()
            if "日期" in col or "date" in cl:
                rename_map[col] = "report_date"
            elif "净资产收益率" in col or "roe" in cl:
                rename_map[col] = "roe"
            elif "净利率" in col:
                rename_map[col] = "net_margin"
            elif "毛利率" in col:
                rename_map[col] = "gross_margin"
            elif "营收" in col and "同" in col:
                rename_map[col] = "revenue_growth"
        df = df.rename(columns=rename_map)
        df["code"] = code

        target = ["code", "report_date", "roe", "net_margin", "gross_margin",
                  "revenue_growth"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_capital_flow(self, code: str = "", start_date: str = "",
                              end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股个股资金流；主接口失败时降级到「今日排行」再按代码过滤。

        降级链：个股资金流（20s 超时）→ 今日排行（20s 超时）→ 空表。
        `main_inflow` / `main_outflow` 恒为 None（见模块 05 节）。
        """
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        market = _market_prefix(code)

        df = self._retry(
            lambda: ak.stock_individual_fund_flow(
                stock=code, market=market
            ),
            timeout=20,
        )
        # 降级一：主接口空 → 取全市场「今日」排行并按代码过滤
        if df is None or df.empty:
            df = self._retry(
                lambda: ak.stock_individual_fund_flow_rank(
                    indicator="今日"
                ),
                timeout=20,
            )
            if df is not None and not df.empty:
                df = df[df["代码"] == code] if "代码" in df.columns else pd.DataFrame()
            if df is None or df.empty:
                return pd.DataFrame()

        # 注意：两个中文列名同时映射到 main_net_inflow（取接口实际返回者）
        df = df.rename(columns={
            "日期": "date", "主力净流入-净额": "main_net_inflow",
            "主力净流入-净流入": "main_net_inflow",
            "小单净流入-净额": "small_net_inflow",
           "中单净流入-净额": "mid_net_inflow",
            "大单净流入-净额": "large_net_inflow",
        })
        df["code"] = code
        # 契约要求的主力流入 / 流出分项，本接口不提供 → 置 None
        df["main_inflow"] = None
        df["main_outflow"] = None

        # 日期区间过滤（统一转 YYYYMMDD 字符串比较）
        if start_date:
            sd = start_date.replace("-", "")
            if "date" in df.columns:
                df["date"] = df["date"].astype(str).str.replace("-", "")
                df = df[df["date"] >= sd]
        if end_date:
            ed = end_date.replace("-", "")
            if "date" in df.columns:
                df = df[df["date"] <= ed]

        target = ["code", "date", "main_net_inflow", "main_inflow",
                  "main_outflow", "small_net_inflow", "mid_net_inflow",
                  "large_net_inflow"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_north_flow(self, **kwargs) -> pd.DataFrame:
        """北向资金：只填 `total_net_inflow`，沪深分项恒为 None（见模块 05 节）。"""
        ak = _get_ak()
        df = self._retry(
            lambda: ak.stock_hsgt_north_net_flow_in_em(symbol="北向")
        )
        if df is None or df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "日期": "date", "当日净流入": "total_net_inflow",
            "当日成交净买额": "total_net_inflow",
        })
        # 契约要求沪深分项，本接口不提供 → 置 None
        df["sh_net_inflow"] = None
        df["sz_net_inflow"] = None

        target = ["date", "sh_net_inflow", "sz_net_inflow", "total_net_inflow"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_margin(self, code: str = "", **kwargs) -> pd.DataFrame:
        """融资融券明细。

        **接口选择有误**：`stock_margin_detail_sse(date="")` 传空日期，
        取到的是「某日全市场」快照而非该股历史，且仅覆盖上交所（见模块 05 节）。
        """
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        df = self._retry(
            lambda: ak.stock_margin_detail_sse(date="")
        )
        if df is None or df.empty:
            return pd.DataFrame()
        # 按标的代码过滤；无「标的代码」列则视为无数据
        df = df[df["标的代码"] == code] if "标的代码" in df.columns else pd.DataFrame()
        if df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "标的代码": "code", "信用交易日期": "date",
            "融资余额": "rzye", "融券余额": "rqye",
            "融资买入金额": "rz_buy", "融券卖出量": "rq_sell",
        })
        # 契约要求的融资余额字段，本接口不单独提供 → 置 None
        df["rz_balance"] = None
        target = ["code", "date", "rzye", "rqye", "rz_buy", "rq_sell", "rz_balance"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_lhb(self, start_date: str = "", end_date: str = "",
                     **kwargs) -> pd.DataFrame:
        """龙虎榜：默认取最近 7 天区间。"""
        ak = _get_ak()
        # 默认区间：近 7 天（含今日）
        if not start_date:
            start_date = (datetime.now() - timedelta(days=7)).strftime("%Y%m%d")
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")

        df = self._retry(
            lambda: ak.stock_lhb_detail_em(
                start_date=start_date.replace("-", ""),
                end_date=end_date.replace("-", ""),
            )
        )
        if df is None or df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "代码": "code", "名称": "name", "上榜原因": "reason",
            "买入额": "buy_amount", "卖出额": "sell_amount",
            "净额": "net_amount", "买入比例": "buy_rate", "卖出比例": "sell_rate",
        })
        if "日期" in df.columns:
            df = df.rename(columns={"日期": "date"})

        target = ["date", "code", "name", "reason", "buy_amount",
                  "sell_amount", "net_amount", "buy_rate", "sell_rate"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_industry_board(self, **kwargs) -> pd.DataFrame:
        """行业板块成分：**只遍历前 20 个板块**（覆盖率不足 10%，见模块 05 节）。

        `board_code` 恒为空串；单板块失败静默 continue（无日志）。
        """
        ak = _get_ak()
        boards = self._retry(lambda: ak.stock_board_industry_name_em())
        if boards is None or boards.empty:
            return pd.DataFrame()

        all_rows = []
        # 板块名列名容错：优先「板块名称」，否则取第一列
        board_col = "板块名称" if "板块名称" in boards.columns else boards.columns[0]
        for _, row in boards.head(20).iterrows():
            board_name = str(row[board_col])
            try:
                cons = ak.stock_board_industry_cons_em(symbol=board_name)
                if cons is not None and not cons.empty:
                    cons["board_name"] = board_name
                    # 板块代码未取（契约列留空）
                    cons["board_code"] = ""
                    all_rows.append(cons)
                # 直接 sleep 常量，绕过 _rate_limit（见模块 05 节）
                time.sleep(REQUEST_DELAY)
            except Exception:
                # 静默跳过：与「该板块无成分股」不可区分
                continue

        if not all_rows:
            return pd.DataFrame()
        df = pd.concat(all_rows, ignore_index=True)
        df = df.rename(columns={"代码": "code", "名称": "name"})
        target = ["board_name", "board_code", "code", "name"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_concept_board(self, **kwargs) -> pd.DataFrame:
        """概念板块成分：**只遍历前 20 个板块**（概念板块约 300+，覆盖率极低）。"""
        ak = _get_ak()
        boards = self._retry(lambda: ak.stock_board_concept_name_em())
        if boards is None or boards.empty:
            return pd.DataFrame()

        all_rows = []
        board_col = "板块名称" if "板块名称" in boards.columns else boards.columns[0]
        for _, row in boards.head(20).iterrows():
            board_name = str(row[board_col])
            try:
                cons = ak.stock_board_concept_cons_em(symbol=board_name)
                if cons is not None and not cons.empty:
                    cons["board_name"] = board_name
                    cons["board_code"] = ""
                    all_rows.append(cons)
                time.sleep(REQUEST_DELAY)
            except Exception:
                continue

        if not all_rows:
            return pd.DataFrame()
        df = pd.concat(all_rows, ignore_index=True)
        df = df.rename(columns={"代码": "code", "名称": "name"})
        target = ["board_name", "board_code", "code", "name"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_h_stock_list(self, **kwargs) -> pd.DataFrame:
        """港股列表：代码 + 名称，行业 / 上市日留空。"""
        ak = _get_ak()
        df = self._retry(lambda: ak.stock_hk_spot_em())
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.rename(columns={
            "代码": "code", "名称": "name",
        })
        df["industry"] = ""
        df["list_date"] = ""
        target = ["code", "name", "industry", "list_date"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_h_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """港股日 K 线（**前复权 qfq**，与 A 股同口径）。"""
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        if not start_date:
            start_date = DEFAULT_START_DATE
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")

        df = self._retry(
            lambda: ak.stock_hk_hist_em(
                symbol=code, period="daily",
                start_date=sd, end_date=ed, adjust="qfq"
            )
        )
        if df is None or df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "日期": "date", "开盘": "open", "收盘": "close",
            "最高": "high", "最低": "low", "成交量": "volume",
            "成交额": "amount",
        })
        df["code"] = code
        target = ["code", "date", "open", "high", "low", "close", "volume", "amount"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_h_basic(self, code: str = "", **kwargs) -> pd.DataFrame:
        """港股基本信息：雪球接口的 item/value 两列转成一行宽表。

        `code.zfill(5)` 是雪球接口的代码格式要求（见模块 05 节）。
        """
        ak = _get_ak()
        if not code:
            raise ValueError("code is required")
        # 雪球要求 5 位代码（如 00700）
        code5 = code.zfill(5)
        df = self._retry(
            lambda: ak.stock_individual_basic_info_hk_xq(symbol=code5)
        )
        if df is None or df.empty:
            return pd.DataFrame()
        # item/value 纵向两列 → 横向字典
        info = dict(zip(df["item"], df["value"]))
        result = pd.DataFrame([{
            "code": code,
            "name": info.get("comcnname", ""),
            "industry": "",
            "chairman": info.get("chairman", ""),
            "list_date": info.get("lsdateipo", ""),
            "main_business": info.get("mbu", ""),
        }])
        return result