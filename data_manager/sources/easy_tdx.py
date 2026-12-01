"""data_manager/sources/easy_tdx.py — 通达信行情源适配器（EasyTdxSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（pytdx 直连通达信行情服务器的二进制协议源）。
  上游依赖：`sources/base.BaseSource`、`schemas.DataType`、`config`、pytdx（惰性）。
  下游引用：`data_manager/core.py`（源名 "easy_tdx"）。
  一句话原则：**通达信源是「不封 IP 的官方行情通道」**（PRM 20-20 里的
  首选类源之一），代价是**必须自己维护服务器地址池 + 自己算复权因子**。

【02 作用与目的】
  pytdx 走 TCP 二进制协议直连通达信行情服务器，优点是：
    1. 不依赖网页反爬，不会被 IP 封禁；
    2. 提供分钟线（5/15/30/60 分钟）等网页源不易拿到的周期；
    3. 提供 `get_xdxr_info`（除权除息明细），是**复权因子的原始来源**。

  能力清单（`capabilities`，共 8 类）：
    A 股列表 / 日 K / 周 K / 月 K / 复权因子 / 资金流 / 港股列表 / 港股日 K

  设计要点：
    - **惰性导入 + 全局连接**：`_TDX_API` / `_TDX_CONNECTED` 是模块级单例，
      全进程共享一条 TCP 连接。
    - **服务器池**：`TDX_HOSTS` 硬编码 7 个 IP:PORT，逐个尝试直到连通。
    - **临时超时**：`_ensure_connect()` 临时把 `socket.getdefaulttimeout()` 设为 5 秒，
      `finally` 中恢复原值（避免污染全局 socket 默认超时）。
    - **分页拉取**：`get_security_bars` 每次 800 根，循环直到返回不足 800 根。
    - **周期映射**：`FREQ_MAP` 把 "d"/"w"/"m"/"5m"/"15m"/"30m"/"60m" 映射到
      pytdx 的 category 整数（9/8/7/0/1/2/3）。

【03 输入 / 输出】
  `_fetch_a_stock_list() -> DataFrame`
    列：code / name / industry / list_date / delist_date / market / list_status
  `_fetch_kline(code, freq, start_date, end_date) -> DataFrame`
    日线：code / date / open / high / low / close / volume / amount / turn /
          pe_ttm / pb_mrq / ps_ttm / pct_chg（后 5 列恒 None）
    其它周期：code / date / open / high / low / close / volume / amount
  `_fetch_a_adj_factor(code, ...) -> DataFrame`
    列：code / ex_date / cash_div / share_div_ratio / sg_ratio /
        adj_factor_pre / adj_factor_post（**后两列恒 "1.0"**）
  `_fetch_h_stock_list()` / `_fetch_h_daily_kline(code, ...) -> DataFrame`

  失败一律返回**空 DataFrame**（不抛异常），让失败计数生效。

【04 关键口径】
  - **market 编码**：`1` = 沪市（6/9/5 开头），`0` = 深市；港股用 `71`。
    `_tdx_market` 把 5 开头（ETF / 基金）也算作沪市。
  - **复权**：pytdx 的 `get_security_bars` **只返回不复权价**，
    复权需自行用 `get_xdxr_info` 的除权除息明细计算 —— 但本模块
    **`adj_factor_pre` / `adj_factor_post` 恒写 "1.0"**（未计算，见 05 节）。
  - **日期格式**：pytdx 返回 `datetime` 字符串，统一 `pd.to_datetime().strftime("%Y-%m-%d")`。
  - **分页终止条件**：`len(batch) < count_per_req(800)` 视为到底。
  - **`start_pos` 递增**：按「已取条数」推进，而非按页号。
  - **港股列表上限 3000**：`range(0, min(count, 3000), 1000)` 硬截断。

【05 限制与已知缺陷】
  - **复权因子恒为 1.0（严重）**：`_fetch_a_adj_factor` 把
    `adj_factor_pre` / `adj_factor_post` 直接写死 `"1.0"`，**完全没有计算**。
    该表被下游当作复权依据时会导致「复权后价格 == 不复权价格」，
    **前复权 / 后复权全部失效**，且无任何告警。这是本模块最高优先缺陷。
  - **`A_CAPITAL_FLOW` 声明支持但无 handler（严重）**：`capabilities` 里有
    `DataType.A_CAPITAL_FLOW`，但本类**没有 `_fetch_a_capital_flow` 方法**，
    `BaseSource.fetch` 会抛 `NotImplementedError`；若 `DataManager` 的
    `source_preference` 把它排在前面，资金流同步会直接失败。
  - **全局单连接、无重连**：`_TDX_API` 一旦连上就不再重连；服务器踢线后
    所有查询静默返回空表（`except Exception: break/continue`），
    且 `_TDX_CONNECTED` 仍为 True，**永不触发重连**。
  - **`socket.setdefaulttimeout` 是全局副作用**：即使 `finally` 恢复，
    在并发场景下其它线程的 socket 也会被临时改成 5 秒。
  - **服务器地址池硬编码且无健康检查**：7 个 IP 全是明文常量，
    无延迟探测、无成功率统计、无黑名单剔除。
  - **`get_security_list` 无分页保护**：`range(0, count, 1000)` 若 `count` 异常大
    会长时间阻塞；每页 `time.sleep(0.05)` 是唯一节流。
  - **`_fetch_a_stock_list` 的过滤正则可疑**：`df["code"].str.startswith(("39", "20[0-9]"))`
    把字面量 `"20[0-9]"` 当普通字符串前缀比较（不是正则），
    **该条件永远不命中**，等于只过滤了 "39" 开头的代码。
  - **`name` / `industry` 依赖服务器返回**：通达信名称字段可能含全角空格 / 简称，
    未做清洗。
  - **港股日 K 无 `amount` 兜底**：若 `amount` 缺失，直接裁剪掉该列，
    与 A 股日 K 的列集不一致。
  - **`_fetch_h_daily_kline` 与 `_fetch_kline` 逻辑重复**：港股那段是 A 股
    `_fetch_kline` 的复制粘贴（分页 / 重命名 / 过滤都一样），未复用。
  - **`time.sleep(0.05)` 硬编码**：未走 `_rate_limit()`，也未读 `REQUEST_DELAY`。
  - **分钟线能力声明缺失**：`FREQ_MAP` 支持 5/15/30/60 分钟，
    但 `capabilities` 未声明对应 `DataType`，实际不可达。

【06 维护指引】
  - **必修**：实现真正的复权因子计算 —— 用 `get_xdxr_info` 的
    `cash_dividend` / `share_dividend_ratio` / `sg_ratio` 按除权公式递推，
    输出累计 `adj_factor`；在完成前应把 `A_ADJ_FACTOR` 从 `capabilities` 摘除，
    避免下游误用恒 1.0 的假因子。
  - **必修**：补 `_fetch_a_capital_flow` 或从 `capabilities` 移除 `A_CAPITAL_FLOW`。
  - **必修**：加连接健康检查（`api.get_security_count(0)` 探活），
    失败即 `_TDX_CONNECTED = False` 触发重连。
  - 修正 `startswith(("39", "20[0-9]"))` 为真正的正则过滤（`str.match`）。
  - 新增周期 → 在 `FREQ_MAP` 加映射 + 在 `capabilities` 登记对应 `DataType`。
  - 服务器池 → 建议改为配置文件 + 启动时探测延迟排序。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# pytdx 惰性导入缓存 + 全局单连接状态（见模块 05 节）
_tdx_module = None
_tdx_checked = False
_TDX_CONNECTED = False
_TDX_API = None

# 通达信行情服务器地址池（硬编码，无健康检查，见模块 05 节）
TDX_HOSTS = [
    ("119.147.212.81", 7709),
    ("112.74.214.43", 7709),
    ("221.231.141.60", 7709),
    ("101.227.73.20", 7709),
    ("101.227.77.254", 7709),
    ("14.215.128.18", 7709),
    ("59.173.18.67", 7709),
]


def _get_tdx():
    """惰性导入 pytdx 的 `TdxHq_API` 类：首次探测并缓存，失败返回 None。"""
    global _tdx_module, _tdx_checked
    if not _tdx_checked:
        _tdx_checked = True
        try:
            from pytdx.hq import TdxHq_API
            _tdx_module = TdxHq_API
        except ImportError:
            _tdx_module = None
    return _tdx_module


def _ensure_connect():
    """建立全局单连接：遍历服务器池，首个连通即缓存并返回 api。

    临时把 socket 默认超时设为 5 秒，`finally` 恢复原值
    （全局副作用见模块 05 节）；全部失败返回 None。
    """
    global _TDX_CONNECTED, _TDX_API
    if _TDX_CONNECTED and _TDX_API:
        return _TDX_API
    TdxHq_API = _get_tdx()
    if not TdxHq_API:
        return None
    api = TdxHq_API()
    import socket
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(5.0)
    try:
        for host, port in TDX_HOSTS:
            try:
                if api.connect(host, port):
                    _TDX_API = api
                    _TDX_CONNECTED = True
                    return api
            except Exception:
                # 单个服务器失败即换下一个（无日志、无统计）
                continue
    finally:
        # 恢复全局 socket 超时，避免污染其它模块
        socket.setdefaulttimeout(old_timeout)
    return None


def _tdx_market(code: str) -> int:
    """代码 → 市场编码：6/9/5 开头为沪市（1），其余深市（0）。"""
    if code.startswith(("6", "9", "5")):
        return 1
    return 0


# 周期字符串 → pytdx category 整数（9=日 / 8=周 / 7=月 / 0~3=分钟线）
FREQ_MAP = {
    "d": 9,
    "w": 8,
    "m": 7,
    "5m": 0,
    "15m": 1,
    "30m": 2,
    "60m": 3,
}


class EasyTdxSource(BaseSource):
    """通达信行情源适配器（能力与口径见模块 02 / 04 节）。"""

    name = "easy_tdx"
    # 能力声明：8 类（注意 A_CAPITAL_FLOW 无对应 handler，见模块 05 节）
    capabilities = {
        DataType.A_STOCK_LIST,
        DataType.A_DAILY_KLINE,
        DataType.A_WEEKLY_KLINE,
        DataType.A_MONTHLY_KLINE,
        DataType.A_ADJ_FACTOR,
        DataType.A_CAPITAL_FLOW,
        DataType.H_STOCK_LIST,
        DataType.H_DAILY_KLINE,
    }

    def is_available(self) -> bool:
        """pytdx 是否已安装（不探测服务器连通性）。"""
        return _get_tdx() is not None

    def _fetch_a_stock_list(self, **kwargs) -> pd.DataFrame:
        """A 股列表：遍历深（0）/ 沪（1）两市场，每 1000 条一页。

        过滤条件 `startswith(("39", "20[0-9]"))` 中的 `"20[0-9]"` 不是正则，
        该分支永不命中（见模块 05 节）。
        """
        api = _ensure_connect()
        if not api:
            return pd.DataFrame()

        rows = []
        for market in [0, 1]:
            try:
                count = api.get_security_count(market)
                # 每页 1000 条；count 异常大时无保护（见模块 05 节）
                for start in range(0, count, 1000):
                    batch = api.get_security_list(market, start)
                    if batch:
                        for item in batch:
                            code = item.get("code", "")
                            # 只保留数字开头的代码（过滤板块 / 指数条目）
                            if code and code[0].isdigit():
                                name = item.get("name", "")
                                rows.append({
                                    "code": code,
                                    "name": name,
                                    "industry": "",
                                    "list_date": "",
                                    "delist_date": "",
                                    "market": "SH" if market == 1 else "SZ",
                                    "list_status": "1",
                                })
                    time.sleep(0.05)
            except Exception:
                # 整个市场失败静默跳过
                continue

        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        # 注意：第二个条件是字面量而非正则，实际只过滤 39 开头
        df = df[~df["code"].str.startswith(("39", "20[0-9]"), na=False)]
        return df[["code", "name", "industry", "list_date", "delist_date",
                    "market", "list_status"]]

    def _fetch_kline(self, code: str, freq: str = "d",
                     start_date: str = "", end_date: str = "",
                     **kwargs) -> pd.DataFrame:
        """通用 K 线拉取：按 `FREQ_MAP` 映射周期，分页 800 根直到取尽。

        日线补 5 个空列（turn / pe_ttm / pb_mrq / ps_ttm / pct_chg）；
        其它周期只返回 8 列（见模块 05 节）。
        """
        api = _ensure_connect()
        if not api:
            return pd.DataFrame()
        if not code:
            raise ValueError("code is required")

        market = _tdx_market(code)
        category = FREQ_MAP.get(freq, 9)

        all_rows = []
        start_pos = 0
        count_per_req = 800

        # 分页：返回不足 800 根即视为到底
        while True:
            try:
                batch = api.get_security_bars(
                    category, market, code, start_pos, count_per_req
                )
            except Exception:
                break
            if not batch:
                break
            all_rows.extend(batch)
            if len(batch) < count_per_req:
                break
            start_pos += len(batch)
            time.sleep(0.05)

        if not all_rows:
            return pd.DataFrame()

        df = pd.DataFrame(all_rows)
        df = df.rename(columns={
            "open": "open", "high": "high", "low": "low",
            "close": "close", "vol": "volume", "amount": "amount",
        })
        # pytdx 返回 datetime 字段，统一裁成 YYYY-MM-DD
        if "datetime" in df.columns:
            df["date"] = pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d")
        elif "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
        df["code"] = code

        # 本地区间过滤（YYYY-MM-DD 字符串比较）
        if start_date:
            df = df[df["date"] >= start_date]
        if end_date:
            df = df[df["date"] <= end_date]

        if freq == "d":
            # 通达信不提供换手率 / 估值 / 涨跌幅 → 全部置 None
            df["turn"] = None
            df["pe_ttm"] = None
            df["pb_mrq"] = None
            df["ps_ttm"] = None
            df["pct_chg"] = None
            target = ["code", "date", "open", "high", "low", "close",
                      "volume", "amount", "turn", "pe_ttm", "pb_mrq",
                      "ps_ttm", "pct_chg"]
        else:
            target = ["code", "date", "open", "high", "low", "close", "volume", "amount"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_a_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股日 K（`_fetch_kline` 的薄壳，category=9）。"""
        return self._fetch_kline(code, "d", start_date, end_date, **kwargs)

    def _fetch_a_weekly_kline(self, code: str = "", start_date: str = "",
                              end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股周 K（`_fetch_kline` 的薄壳，category=8）。"""
        return self._fetch_kline(code, "w", start_date, end_date, **kwargs)

    def _fetch_a_monthly_kline(self, code: str = "", start_date: str = "",
                               end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股月 K（`_fetch_kline` 的薄壳，category=7）。"""
        return self._fetch_kline(code, "m", start_date, end_date, **kwargs)

    def _fetch_a_adj_factor(self, code: str = "",
                            start_date: str = "", end_date: str = "",
                            **kwargs) -> pd.DataFrame:
        """复权因子：**只透出除权除息明细，因子恒为 "1.0"**（见模块 05 节）。

        真正的复权因子需要按除权公式递推计算，本方法未实现。
        """
        api = _ensure_connect()
        if not api or not code:
            return pd.DataFrame()
        market = _tdx_market(code)
        try:
            records = api.get_xdxr_info(market, code)
        except Exception:
            return pd.DataFrame()
        if not records:
            return pd.DataFrame()

        rows = []
        for item in records:
            rows.append({
                "code": code,
                # 除权日：取前 10 位（pytdx 返回 YYYY-MM-DD 字符串）
                "ex_date": str(item.get("date", ""))[:10],
                "cash_div": str(item.get("cash_dividend", 0) or 0),
                "share_div_ratio": str(item.get("share_dividend_ratio", 0) or 0),
                "sg_ratio": str(item.get("sg_ratio", 0) or 0),
                # 恒为 "1.0"：未计算，下游若当真实因子用会得到不复权结果
                "adj_factor_pre": "1.0",
                "adj_factor_post": "1.0",
            })

        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)

        # 注意：ex_date 是 YYYY-MM-DD，而过滤基准被去掉了横线（YYYYMMDD），
        # 两者制式不一致 → 该过滤实际不生效（见模块 05 节）
        if start_date:
            df = df[df["ex_date"] >= start_date.replace("-", "")]
        if end_date:
            df = df[df["ex_date"] <= end_date.replace("-", "")]

        target = ["code", "ex_date", "cash_div", "share_div_ratio",
                  "sg_ratio", "adj_factor_pre", "adj_factor_post"]
        return df[[c for c in target if c in df.columns]]

    def _fetch_h_stock_list(self, **kwargs) -> pd.DataFrame:
        """港股列表（market=71）：**上限 3000 条硬截断**（见模块 05 节）。"""
        api = _ensure_connect()
        if not api:
            return pd.DataFrame()

        rows = []
        try:
            count = api.get_security_count(71)
            # 硬截断 3000：港股数量超过时尾部标的会丢失
            for start in range(0, min(count, 3000), 1000):
                batch = api.get_security_list(71, start)
                if batch:
                    for item in batch:
                        code = item.get("code", "")
                        if code:
                            rows.append({
                                "code": code,
                                "name": item.get("name", ""),
                                "industry": "",
                                "list_date": "",
                            })
                time.sleep(0.05)
        except Exception:
            # 静默吞异常：失败与「无数据」不可区分
            pass

        if not rows:
            return pd.DataFrame()
        return pd.DataFrame(rows)[["code", "name", "industry", "list_date"]]

    def _fetch_h_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """港股日 K（market=71，category=9）。

        **与 `_fetch_kline` 逻辑重复**（分页 / 重命名 / 过滤完全一致），
        只是 market 固定为 71（见模块 05 节）。
        """
        api = _ensure_connect()
        if not api:
            return pd.DataFrame()
        if not code:
            raise ValueError("code is required")

        all_rows = []
        start_pos = 0
        count_per_req = 800

        while True:
            try:
                batch = api.get_security_bars(9, 71, code, start_pos, count_per_req)
            except Exception:
                break
            if not batch:
                break
            all_rows.extend(batch)
            if len(batch) < count_per_req:
                break
            start_pos += len(batch)
            time.sleep(0.05)

        if not all_rows:
            return pd.DataFrame()

        df = pd.DataFrame(all_rows)
        df = df.rename(columns={"vol": "volume"})
        if "datetime" in df.columns:
            df["date"] = pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d")
        df["code"] = code
        if start_date:
            df = df[df["date"] >= start_date]
        if end_date:
            df = df[df["date"] <= end_date]
        target = ["code", "date", "open", "high", "low", "close", "volume", "amount"]
        return df[[c for c in target if c in df.columns]]