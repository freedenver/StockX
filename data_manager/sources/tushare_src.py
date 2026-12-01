"""data_manager/sources/tushare_src.py — Tushare Pro 数据源适配器（TushareSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（Tushare Pro 付费积分制接口源）。
  上游依赖：`sources/base.BaseSource`、`schemas.DataType`、`config`、tushare（惰性）。
  下游引用：`data_manager/core.py`（源名 "tushare"）。
  一句话原则：**Tushare 需要 token 且按积分限流**，无 token 时整个源静默不可用
  （`is_available()` 返回 False，DataManager 自动跳过）。

【02 作用与目的】
  Tushare Pro 的字段规范、复权与财务口径在业内口碑较好，本项目用它承担：
    - A 股列表（`stock_basic`，含 `name` / `industry` / `list_date` —— 这是
      相比 BaoStock / 通达信最关键的补齐项）；
    - A 股日 K（`daily`，不复权，附带 `pct_chg`）；
    - A 股财务指标（`fina_indicator`，含 ROE / 净利率 / 毛利率）；
    - A 股估值（`daily_basic`，含 PE_TTM / PB / PS_TTM）。

  能力清单（`capabilities`，共 4 类）：
    A 股列表 / 日 K / 财报 / 估值

  设计要点：
    - **双惰性导入**：`_get_ts()` 探测模块，`_get_pro()` 在模块存在且
      `TUSHARE_TOKEN` 环境变量非空时才 `set_token` + `pro_api()`，结果缓存。
    - **token 走环境变量**：不硬编码、不写配置文件（符合安全实践）。
    - **代码后缀推导**：6/9 开头 → `.SH`，其余 → `.SZ`（三处重复实现）。
    - **日期制式**：本地 `YYYY-MM-DD` → Tushare `YYYYMMDD`（去横线）。

【03 输入 / 输出】
  `_fetch_a_stock_list() -> DataFrame`
    列：code / name / industry / list_date / delist_date / market
  `_fetch_a_daily_kline(code, start_date, end_date) -> DataFrame`
    列：code / date / open / high / low / close / volume / amount / turn /
        pe_ttm / pb_mrq / ps_ttm / pct_chg（turn / 估值三列恒 None）
  `_fetch_a_financials(code, start_year) -> DataFrame`
    列：code / report_date / roe / net_margin / gross_margin / revenue_growth
    （`revenue_growth` 恒 None）
  `_fetch_a_valuation(code, start_date, end_date) -> DataFrame`
    列：code / date / pe_ttm / pb_mrq / ps_ttm / pcf_ttm（`pcf_ttm` 恒 None）

  所有失败路径返回**空 DataFrame**，不抛异常（除 `code` 缺失抛 ValueError）。

【04 关键口径】
  - **`daily` 是不复权价**：Tushare 的 `daily` 接口默认不复权，
    前复权需另调 `pro_bar(adj="qfq")` —— 本模块**未做复权**（见 05 节）。
  - **`daily_basic` 的 `pb` 字段**：Tushare 字段名是 `pb`，本地标准列是 `pb_mrq`，
    需 rename；注意 Tushare 的 `pb` 已是 MRQ 口径。
  - **`fina_indicator` 按 `ann_date` 排序**：返回的是「公告日」而非「报告期」，
    rename 成 `report_date` 后**语义已偏移**（见 05 节）。
  - **日期默认值**：`start_date` 缺省取 `DEFAULT_START_DATE`，`end_date` 缺省取今天。
  - **`stock_basic(list_status="L")`**：只取在市标的，退市股不取。

【05 限制与已知缺陷】
  - **`report_date` 语义错位（严重）**：`ann_date`（公告日）被 rename 成
    `report_date`（报告期）。财报实际报告期是 `end_date` 字段，二者可差 1~4 个月。
    下游按 `report_date` 做 PIT（point-in-time）对齐时会**提前看到未来数据**，
    违反 SSM 的 PIT 口径。
  - **`fina_indicator` 未传 `period` / 未按 `start_year` 过滤**：`start_year` 参数
    被**完全忽略**，一次返回该股全部历史财报，数据量与时延都失控。
  - **日 K 不复权（严重）**：`pro.daily` 返回不复权价，但 `capabilities` 声明的是
    `A_DAILY_KLINE`，下游若默认拿到的日 K 是前复权（腾讯 / akshare 源是前复权），
    多源混合入库会**价差异常**且无标记。
  - **代码后缀推导重复三处**：`_fetch_a_daily_kline` / `_fetch_a_financials` /
    `_fetch_a_valuation` 各写一遍 `if code.startswith(("6","9"))`，
    未抽公共函数（PRM 20-40 魔数 / 逻辑收敛）。
  - **`revenue_growth` / `pcf_ttm` / `turn` 恒 None**：声明了列但无数据，
    下游若按列存在性判断可用性会被误导。
  - **`_get_pro()` 无异常处理**：`ts.set_token` / `pro_api()` 抛异常时
    整个进程崩溃（不像其它源那样返回 None）。
  - **`TUSHARE_TOKEN` 无校验**：token 失效（积分不足 / 过期）时
    接口抛异常被 `except Exception: return pd.DataFrame()` 吞掉，
    **与「当日无数据」不可区分**，同步水位可能被误推进。
  - **无积分限流感知**：Tushare 按分钟 / 每日积分限制调用，
    本模块未做任何节流（不读 `REQUEST_DELAY`），高频调用会直接触发限流封禁。
  - **`is_available()` 每次调用都走 `_get_pro()`**：首次会触发 `pro_api()` 网络请求，
    但结果有缓存，影响可控。

【06 维护指引】
  - **必修**：`_fetch_a_financials` 改用 `end_date` 作为 `report_date`，
    并把 `ann_date` 单列保留（PIT 判定必须用 `ann_date`，不能用报告期）。
  - **必修**：`fina_indicator` 加 `period` 或按 `start_year` 过滤。
  - **必修**：日 K 改用 `ts.pro_bar(adj="qfq")` 或明确在 `capabilities`
    标注「不复权」，避免与其它源混用。
  - 抽出 `_ts_code(code)` 公共函数，消除三处重复。
  - `_get_pro()` 加 try/except，失败返回 None（与 `is_available()` 契约一致）。
  - 建议在 `BaseSource._rate_limit()` 之外再加「积分预算」检查。
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# tushare 惰性导入缓存 + Pro 客户端单例（见模块 02 节）
_ts_module = None
_ts_checked = False
_TS_PRO = None


def _get_ts():
    """惰性导入 tushare 模块：首次探测并缓存，失败返回 None。"""
    global _ts_module, _ts_checked
    if not _ts_checked:
        _ts_checked = True
        try:
            import tushare
            _ts_module = tushare
        except ImportError:
            _ts_module = None
    return _ts_module


def _get_pro():
    """构造 Pro 客户端单例：模块存在 + `TUSHARE_TOKEN` 非空才可用。

    **无异常处理**：`set_token` / `pro_api()` 抛异常会向上冒泡（见模块 05 节）。
    """
    global _TS_PRO
    if _TS_PRO is not None:
        return _TS_PRO
    ts = _get_ts()
    if not ts:
        return None
    # token 只从环境变量读，禁止硬编码（安全实践）
    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        return None
    ts.set_token(token)
    _TS_PRO = ts.pro_api()
    return _TS_PRO


class TushareSource(BaseSource):
    """Tushare Pro 数据源适配器（能力与口径见模块 02 / 04 节）。"""

    name = "tushare"
    # 能力声明：列表 / 日 K / 财报 / 估值（共 4 类）
    capabilities = {
        DataType.A_STOCK_LIST,
        DataType.A_DAILY_KLINE,
        DataType.A_FINANCIALS,
        DataType.A_VALUATION,
    }

    def is_available(self) -> bool:
        """token 与模块是否齐备（首次调用会触发 `pro_api()`）。"""
        return _get_pro() is not None

    def _fetch_a_stock_list(self, **kwargs) -> pd.DataFrame:
        """A 股列表：只取在市（`list_status="L"`），带 name / industry / list_date。

        这是本模块相对 BaoStock / 通达信的关键价值 —— 唯一能补齐股票名称的源。
        """
        pro = _get_pro()
        if not pro:
            return pd.DataFrame()
        try:
            df = pro.stock_basic(
                exchange="", list_status="L",
                fields="ts_code,symbol,name,industry,list_date"
            )
        except Exception:
            return pd.DataFrame()
        if df.empty:
            return pd.DataFrame()

        # symbol 即 6 位纯数字代码
        df["code"] = df["symbol"]
        # 市场由 ts_code 后缀推导（.SH / .SZ）
        df["market"] = df["ts_code"].apply(
            lambda x: "SH" if str(x).endswith(".SH") else "SZ"
        )
        # 退市日对在市标的不适用 → 置空
        df["delist_date"] = ""
        return df[["code", "name", "industry", "list_date", "delist_date", "market"]]

    def _fetch_a_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股日 K：**`pro.daily` 返回不复权价**（见模块 05 节）；估值三列恒 None。"""
        pro = _get_pro()
        if not pro:
            return pd.DataFrame()
        if not code:
            raise ValueError("code is required")

        # 代码 → Tushare 制式（此段推导在三处重复，见模块 05 节）
        if code.startswith(("6", "9")):
            ts_code = f"{code}.SH"
        else:
            ts_code = f"{code}.SZ"

        if not start_date:
            start_date = DEFAULT_START_DATE.replace("-", "")
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")

        try:
            df = pro.daily(
                ts_code=ts_code, start_date=sd, end_date=ed,
                fields="ts_code,trade_date,open,high,low,close,vol,amount,pct_chg"
            )
        except Exception:
            # 失败与「无数据」不可区分（见模块 05 节）
            return pd.DataFrame()
        if df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "trade_date": "date", "vol": "volume",
        })
        df["code"] = code
        # `daily` 不含换手率与估值 → 全部置 None
        df["turn"] = None
        df["pe_ttm"] = None
        df["pb_mrq"] = None
        df["ps_ttm"] = None

        target = ["code", "date", "open", "high", "low", "close",
                  "volume", "amount", "turn", "pe_ttm", "pb_mrq",
                  "ps_ttm", "pct_chg"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_financials(self, code: str = "", start_year: str = "",
                            **kwargs) -> pd.DataFrame:
        """A 股财务指标：**`ann_date` 被 rename 成 `report_date`（语义错位）**，
        `start_year` 参数被完全忽略（见模块 05 节）。
        """
        pro = _get_pro()
        if not pro:
            return pd.DataFrame()
        if not code:
            raise ValueError("code is required")

        if code.startswith(("6", "9")):
            ts_code = f"{code}.SH"
        else:
            ts_code = f"{code}.SZ"

        try:
            # 未传 period / 未按 start_year 过滤 → 返回全部历史财报
            df = pro.fina_indicator(
                ts_code=ts_code,
                fields="ts_code,ann_date,roe,netprofit_margin,grossprofit_margin"
            )
        except Exception:
            return pd.DataFrame()
        if df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            # 语义错位：公告日 → 报告期（下游 PIT 对齐会看到未来数据）
            "ann_date": "report_date",
            "netprofit_margin": "net_margin",
            "grossprofit_margin": "gross_margin",
        })
        df["code"] = code
        # 该接口不提供营收增速 → 恒 None
        df["revenue_growth"] = None
        target = ["code", "report_date", "roe", "net_margin", "gross_margin",
                  "revenue_growth"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_valuation(self, code: str = "", start_date: str = "",
                           end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股估值：`daily_basic` 取 PE_TTM / PB(MRQ) / PS_TTM；`pcf_ttm` 恒 None。"""
        pro = _get_pro()
        if not pro:
            return pd.DataFrame()
        if not code:
            raise ValueError("code is required")

        if code.startswith(("6", "9")):
            ts_code = f"{code}.SH"
        else:
            ts_code = f"{code}.SZ"

        if not start_date:
            start_date = DEFAULT_START_DATE.replace("-", "")
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")

        try:
            df = pro.daily_basic(
                ts_code=ts_code, start_date=sd, end_date=ed,
                fields="ts_code,trade_date,pe_ttm,pb,ps_ttm"
            )
        except Exception:
            return pd.DataFrame()
        if df.empty:
            return pd.DataFrame()

        df = df.rename(columns={
            "trade_date": "date",
            # Tushare 的 `pb` 已是 MRQ 口径 → 映射到本地标准列名
            "pb": "pb_mrq",
        })
        df["code"] = code
        # 该接口未取 PCF → 恒 None
        df["pcf_ttm"] = None
        target = ["code", "date", "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"]
        return df[[c for c in target if c in df.columns]]