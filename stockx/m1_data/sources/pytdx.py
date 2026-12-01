"""stockx/m1_data/sources/pytdx.py — pytdx TCP 主数据源（K 线主通道）

【01 模块定位】
  层归属：M1 数据层 · 数据源实现。以 @register_data_source("pytdx") 登记到
        stockx/registries.py，供 resolve_source("pytdx") 解析。
  上游依赖：pytdx（第三方，懒加载）、pandas、标准库 time/random/datetime；
        ../config（BATCH_SIZE、MAX_BATCH_SYMBOLS、RETRY_ATTEMPTS、RETRY_BASE_DELAY、
        MAX_CONSECUTIVE_FAILURES、SOURCE_COOLDOWN_SECONDS、SOURCE_MIN_INTERVALS）。
  下游引用：M1 同步脚本与编排层按注册名取用，禁止业务模块直接 import 本类。
  一句话原则：pytdx 是 K 线主通道 —— TCP 直连通达信、不走 HTTP Anti-Bot、
            本地复权因子推算、增量水位线驱动。它是「稳定性」代表，不是「覆盖面」代表。

【02 作用与目的】
  承担 M1 最核心的三类取数：
    ① 日/周/月 K 线（OHLCV + 成交额）—— 供硬约束 C2/C5/C6/C7 与策略层均线动量计算；
    ② 证券主数据（沪深股票列表 + 名称 + 板块描述）；
    ③ 除权除息明细（现金分红 / 送转 / 配股），供本地推算复权因子。
  设计上以 TCP 直连替代 HTTP 抓取，规避反爬与 IP 封禁，是长周期回补的首选通道。

【03 输入 / 输出】
  fetch_bars(symbols, start, end, adjust) → DataFrame[date, open, high, low, close, volume, amount]
  fetch_securities(as_of)               → DataFrame[symbol, name, market, industry, status, updated_at]
  fetch_adj_factors(symbols, start, end) → DataFrame[symbol, ex_date, cash_div, share_div_ratio, sg_ratio]
  fetch_financials(...)                 → 空 DataFrame（pytdx 不支持财报，属契约占位）
  is_available()                        → bool（含冷却期判定）
  副作用：实例内维护连接对象 _api、限流时刻 _last_call、失败计数、冷却截止时刻、
        以及当前最优服务器 _best_ip/_best_port。

【04 关键口径】
  周期映射：'1d' → 日线（代码里用 category=9 的日线通道）；'1w' → 周线；'1M' → 月线。
  市场码映射（_tdx_market）：0 = 深圳，1 = 上海，-1 = 无法识别（调用方应跳过）。
  单次上限：count 被 min(count, 800) 截断 —— 超过约 800 个自然日的区间需分段拉取。
  失败策略：单标的失败只累加失败计数并跳过，不中断整批（换取整体可用性）。
  冷却策略：连续失败达 MAX_CONSECUTIVE_FAILURES 即置 _disabled_until，
            is_available() 在冷却期内直接返回 False。
  退避策略：重试等待 = RETRY_BASE_DELAY × (attempt+1) × (1 + random)，指数化 + 抖动。

【05 限制与已知缺陷】
  - fetch_bars 存在明确的实现缺陷：`df["symbol"] = symbol` 用的是**循环结束后的
    残留变量**，整表会被打上最后一个标的的代码，且 _fetch_single_bars 返回的行本身
    不含 symbol 列。多标的调用会得到错误归属的 K 线 —— 调用方必须以单标的粒度调用，
    或先修复该缺陷（代码内注释亦已标注 "will be overwritten per-symbol"）。
  - fetch_bars 未实现 adjust 参数：传入 qfq/hfq 会被静默忽略，返回的是**不复权**价。
    复权须由调用方用 fetch_adj_factors 的因子本地推算。
  - _date_to_tdx_offset 恒返回 0，即每次都从「最早可得」位置取 count 根，
    再靠 count 截断近似区间；start 早于服务端数据起点时实际区间会偏移。
  - fetch_securities 只取每市场第 0 页（get_security_list(market, 0)），
    沪深各约 1000 条/页，股票数超过一页时会**静默截断**成分。
  - 北交所（4/8 开头）在 _tdx_market 中会被判为上海（1），代码段与实际市场不符。
  - fetch_financials 返回空表而非抛异常，属契约占位；调用方若不判空会误认为「无财报」。
  - 服务器列表硬编码 5 个 IP，无自动更新机制；全部失效时抛 ConnectionError。
  - _best_ip/_best_port 记录后未被使用，连接复用依赖 _api 自身状态。

【06 维护指引】
  - 改批量/重试/冷却参数 → 只改 stockx/m1_data/config.py，禁止在此写死数值。
  - 新增周期 → 需同步 contracts.py 的 freq 语义与 M1 落盘表的周期字段。
  - 修复 fetch_bars 的 symbol 归属缺陷时，须同步补多标的回归测试。
  - 本文件禁止写库、禁止做复权口径判断（复权因子只取原始明细，推算属存储层）。
"""
from __future__ import annotations

import time
import random
from datetime import date, datetime
from typing import Sequence

import pandas as pd

from ..config import (
    BATCH_SIZE, MAX_BATCH_SYMBOLS,
    RETRY_ATTEMPTS, RETRY_BASE_DELAY,
    MAX_CONSECUTIVE_FAILURES, SOURCE_COOLDOWN_SECONDS,
    SOURCE_MIN_INTERVALS,
)
from ...registries import DATA_SOURCE_REGISTRY, register_data_source


@register_data_source("pytdx")
class PyTdxSource:
    """pytdx TCP 数据源实现。

    K 线周期映射：
    - '1d' → TDXParams.KLINE_TYPE_DAILY
    - '1w' → TDXParams.KLINE_TYPE_WEEKLY
    - '1M' → TDXParams.KLINE_TYPE_MONTHLY

    复权因子来源：get_xdxr_info() → 本地推算复权因子（本类只取原始明细，不推算）。
    """

    name = "pytdx"

    def __init__(self):
        # _api 懒加载：构造时不断言网络可用，首次取数才连（避免导入期阻塞）
        self._api = None
        self._last_call: float = 0.0
        self._consecutive_failures: int = 0
        self._disabled_until: float = 0.0
        self._best_ip: str = ""
        self._best_port: int = 7709

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        """检查 pytdx 是否可达且不处于冷却期。

        探测方式：取 1 根 000001 日线；成功即清零失败计数。
        连续失败达 MAX_CONSECUTIVE_FAILURES 时进入冷却（_disabled_until）。
        """
        if time.time() < self._disabled_until:
            return False
        try:
            self._ensure_api()
            # 最轻量的连通性探测：取 1 根平安银行日线
            self._api.get_security_bars(9, 1, '000001', 0, 1)
            self._consecutive_failures = 0
            return True
        except Exception:
            # 健康检查不抛异常，异常折算为不可用；连续失败触发冷却
            self._consecutive_failures += 1
            if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                self._disabled_until = time.time() + SOURCE_COOLDOWN_SECONDS
            return False

    def _ensure_api(self):
        """懒加载连接：首次调用时创建 API 对象并选出最优服务器。

        注意：_api 一旦创建就不再重建；断线重连依赖 TdxHq_API(auto_retry=True) 自身。
        """
        if self._api is not None:
            return
        from pytdx.hq import TdxHq_API
        self._api = TdxHq_API(auto_retry=True)
        self._find_best_server()

    def _find_best_server(self):
        """按硬编码列表顺序尝试连接，第一个连通的即选中。

        注：这是「先到先得」而非真正的「最快」，不测延迟（见 05 节缺陷 8）。
        全部失败抛 ConnectionError，由上层决定是否降级到其他数据源。
        """
        servers = [
            ("119.147.212.81", 7709),
            ("120.76.152.2", 7709),
            ("47.92.127.202", 7709),
            ("106.120.74.86", 7709),
            ("39.100.68.59", 7709),
        ]
        for ip, port in servers:
            try:
                if self._api.connect(ip, port, time_out=3):
                    self._best_ip = ip
                    self._best_port = port
                    return
            except Exception:
                # 单个服务器失败不影响继续尝试下一个
                continue
        raise ConnectionError("No pytdx server available")

    def _rate_limit(self):
        """按源特定间隔节流，失败越多退避越久（自适应 backoff）。

        退避公式：interval × (1 + 失败次数 × 0.5)，再叠加 10~50ms 随机抖动。
        """
        interval = SOURCE_MIN_INTERVALS.get("pytdx", 0.1)
        elapsed = time.time() - self._last_call
        # 连续失败超过 3 次即线性放大间隔，给服务端恢复时间
        if self._consecutive_failures > 3:
            interval *= (1 + self._consecutive_failures * 0.5)
        if elapsed < interval:
            time.sleep(interval - elapsed + random.uniform(0.01, 0.05))
        self._last_call = time.time()

    # ------------------------------------------------------------------
    # 核心取数方法
    # ------------------------------------------------------------------

    def fetch_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        adjust: str = "none",
    ) -> pd.DataFrame:
        """批量取日线 OHLCV。

        注意：本方法当前实现存在 symbol 归属缺陷（见模块头 05 节第 1 条），
        且忽略 adjust 参数，恒返回不复权价。多标的调用前请先确认该缺陷是否已修复。
        """
        self._ensure_api()

        # 连接可能已断（长任务），用 get_connect_info 做一次存活检查
        if not self._api.get_connect_info():
            self._ensure_api()

        all_rows = []
        for symbol in symbols:
            try:
                rows = self._fetch_single_bars(symbol, start, end)
                all_rows.extend(rows)
            except Exception as e:
                # 单标的失败只累加计数并跳过，不中断整批
                self._consecutive_failures += 1
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    self._disabled_until = time.time() + SOURCE_COOLDOWN_SECONDS
                continue

        if not all_rows:
            return pd.DataFrame()

        df = pd.DataFrame(all_rows, columns=[
            "date", "open", "high", "low", "close", "volume", "amount"
        ])
        # 缺陷点：此处 symbol 是循环结束后的残留变量，整表会被打成最后一个标的
        df["symbol"] = symbol  # will be overwritten per-symbol
        # 说明：_fetch_single_bars 返回的行不含 symbol 列，故此处无法逐行还原归属
        return df

    def _fetch_single_bars(
        self, symbol: str, start: date, end: date
    ) -> list:
        """取单标的日线，返回 [[date, open, high, low, close, volume, amount], ...]。

        实现要点：
          - count 以自然日跨度估算并被 800 截断（pytdx 单次上限）；
          - 失败按 RETRY_ATTEMPTS 重试，等待时间指数化 + 随机抖动；
          - 成功一次即把失败计数减 1（渐进恢复，不直接清零）。
        """
        self._rate_limit()

        market = self._tdx_market(symbol)
        if market == -1:
            # 无法识别市场码的标的不做请求，直接返回空（避免无谓重试）
            return []

        start_offset = self._date_to_tdx_offset(start)
        count = (end - start).days + 1
        count = min(count, 800)  # pytdx 单次最多 800 根

        for attempt in range(RETRY_ATTEMPTS):
            try:
                data = self._api.get_security_bars(
                    9, market, symbol, start_offset, count
                )
                if data:
                    # 渐进恢复失败计数，避免一次成功就把冷却状态完全清零
                    self._consecutive_failures = max(0, self._consecutive_failures - 1)
                    return [
                        [str(datetime.strptime(row["datetime"], "%Y%m%d").date()),
                         row["open"], row["high"], row["low"],
                         row["close"], row["volume"], row["amount"]]
                        for row in data
                    ]
                # 返回空列表是合法结果（该区间无数据），不重试
                return []
            except Exception:
                wait = RETRY_BASE_DELAY * (attempt + 1) * (1 + random.random())
                time.sleep(wait)

        # 重试耗尽：返回空，由上层按缺失处理（SSM 10-10 fail-closed）
        return []

    def fetch_securities(self, as_of: date | None = None) -> pd.DataFrame:
        """取 A 股股票列表（沪深两市）。

        注意：只取每市场第 0 页，超过一页会静默截断（见 05 节缺陷 4）；
        as_of 参数当前未被使用，返回的是当前快照而非历史成分。
        """
        self._ensure_api()
        self._rate_limit()

        markets = [(0, "SZ"), (1, "SH")]  # 0=深圳 1=上海

        rows = []
        for market_id, market_name in markets:
            try:
                count = self._api.get_security_count(market_id)
                data = self._api.get_security_list(market_id, 0)
                if data:
                    for item in data[:count]:
                        code = item.get("code", "")
                        # 过滤非数字开头的条目（指数 / 板块等非股票代码）
                        if not code or not code[0].isdigit():
                            continue
                        rows.append({
                            "symbol": code,
                            "name": item.get("name", ""),
                            "market": market_name,
                            "industry": item.get("desc", ""),
                        })
            except Exception:
                # 单市场失败不影响另一市场
                continue

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        df["status"] = 1
        df["updated_at"] = pd.Timestamp.now().date()
        return df

    def fetch_adj_factors(
        self,
        symbols: Sequence[str],
        start: date | None = None,
        end: date | None = None,
    ) -> pd.DataFrame:
        """取除权除息明细（现金分红 / 送转 / 配股比例）。

        只返回原始明细，不计算 adj_factor_pre/post —— 复权因子推算属存储层职责。
        start/end 用字符串比较过滤（ex_date 为 YYYYMMDD 文本，字典序即时间序）。
        """
        self._ensure_api()

        all_rows = []
        for symbol in symbols:
            self._rate_limit()
            market = self._tdx_market(symbol)
            if market == -1:
                continue
            try:
                data = self._api.get_xdxr_info(market, symbol)
                if data:
                    for row in data:
                        ex_date = str(row.get("date", ""))
                        # 文本比较：YYYYMMDD 的字典序等价于日期序
                        if start and ex_date < str(start):
                            continue
                        if end and ex_date > str(end):
                            continue
                        all_rows.append({
                            "symbol": symbol,
                            "ex_date": ex_date,
                            "cash_div": float(row.get("cash_div", 0) or 0),
                            "share_div_ratio": float(row.get("share_div_ratio", 0) or 0),
                            "sg_ratio": float(row.get("sg_ratio", 0) or 0),
                        })
            except Exception:
                # 单标的失败跳过，缺的因子由上层按缺失处理
                continue

        if not all_rows:
            return pd.DataFrame()

        return pd.DataFrame(all_rows)

    def fetch_financials(
        self,
        symbols: Sequence[str],
        fields: Sequence[str],
        report_dates: Sequence[date] | None = None,
    ) -> pd.DataFrame:
        """pytdx 不支持财报，返回空 DataFrame（契约占位，不抛异常）。

        调用方必须判空，否则会把「通道不支持」误读为「该标的无财报」。
        """
        return pd.DataFrame()

    # ------------------------------------------------------------------
    # 辅助函数
    # ------------------------------------------------------------------

    @staticmethod
    def _tdx_market(symbol: str) -> int:
        """把标的代码转成 TDX 市场码：0=深，1=沪，-1=无法识别。

        支持带前缀形式（sz000001 / sh600000）；前缀先剥离再按首位判断。
        注意：4/8 开头的北交所代码会被判为上海（见 05 节缺陷 5）。
        """
        if not symbol or len(symbol) < 6:
            return -1
        code = symbol
        # 剥离交易所前缀（sz000001 → 000001）
        if len(code) > 6 and code[:2].lower() in ("sz", "sh"):
            code = code[2:]
        if code.startswith(("0", "3", "2")):
            return 0  # 深圳
        if code.startswith(("6", "4", "9")):
            return 1  # 上海
        return -1

    @staticmethod
    def _date_to_tdx_offset(d: date) -> int:
        """把日期换算成 pytdx 的 K 线起始偏移。

        当前实现恒返回 0（从最早可得位置取 count 根），见 05 节缺陷 3；
        保留参数位是为了将来按真实偏移实现时不必改调用方签名。
        """
        # pytdx 的 offset 语义是「从最早可得 K 线起往回数」，日线场景传 0 + count 即可
        return 0

    def close(self):
        """断开连接并释放资源；未连接时静默返回（幂等）。"""
        if self._api:
            try:
                self._api.disconnect()
            except Exception:
                pass
            self._api = None