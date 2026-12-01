"""stockx/m1_data/sources/tencent.py — 腾讯行情 API 数据源（M1 估值/行情兜底源）

【01 模块定位】
  层归属：M1 数据层 · 数据源实现。通过 @register_data_source("tencent") 登记到
        stockx/registries.py 的 DATA_SOURCE_REGISTRY，供 resolve_source("tencent") 解析。
  上游依赖：标准库 urllib/ssl/re/json；pandas；../config（BATCH_SIZE、SOURCE_MIN_INTERVALS）。
  下游引用：同步脚本（sync_valuation 等）与 M1 编排层按名字取用，禁止业务模块直接 import。
  一句话原则：腾讯 HTTP 是估值与实时行情的兜底源 —— 无 IP 封禁风险、返回 GBK 编码的
            88 字段完整行情快照、批量查询效率高。它是「可用性」代表，不是「精度」代表。

【02 作用与目的】
  提供每日估值快照（PE_TTM / PB_MRQ / 总市值 / 流通市值 / 换手率 / 涨跌幅 / 振幅），
  以及单标的实时报价。在交易所官方与通达信不可用时保证 M1 仍有估值字段可用，
  使硬约束 C1/C3/C4 与 SSM 20-30 的估值口径切换不至于因单一数据源故障而整体中断。

【03 输入 / 输出】
  输入：symbols（不带交易所前缀的 6 位代码序列）、target_date（可选，写入快照的日期）。
  输出：DataFrame，列 = symbol + [date] + FIELD_MAP 映射出的估值列（见 04 节）；
        fetch_quote() 返回单标的 dict（name/price/pct_chg/pe_ttm/volume）。
  副作用：仅网络读取；不写库。实例内维护 _last_call（限流）、
        _consecutive_failures 与 _disabled_until（熔断）三个可变状态。

【04 字段映射（FIELD_MAP，下标对应腾讯 ~ 分隔的第 N 个字段）】
  32 → pct_chg        涨跌幅(%)
  38 → turnover_rate  换手率(%)
  39 → pe_ttm         PE(TTM)
  43 → amplitude      振幅(%)
  44 → total_mv       总市值（单位：元，接口原样保留，不做单位换算）
  45 → circ_mv        流通市值（单位：元，同上）
  46 → pb_mrq         PB(MRQ)
  完整 88 字段对照表见历史探针 _test_tx_fields.py（该探针已清理，如需扩展请重跑探针复核下标）。

【05 限制与已知缺陷】
  - 估值快照是**当日实时值**，不是历史值。传 target_date 只给行打上日期标签，
    并不会回溯到该日的历史 PE/PB —— 用它回填历史截面会产生前视偏差。
    历史估值必须由本地每日落盘累积，禁止用本接口补历史。
  - GBK 解码用 errors="ignore"，遇到非法字节会静默丢弃而非报错，
    极端情况下字段错位而不自知；缺少字段数校验（仅要求 >= 47 个字段）。
  - _fetch_batch 异常被 fetch_valuation 整体吞掉（continue 跳过该批），
    单批失败不会中断整体，但也不会记录失败标的 —— 结果可能静默缺股。
  - _tx_prefix 按首位字符猜交易所（6/9 → sh，0/2/3 → sz），
    不覆盖北交所（8/4 开头会落到 sz，必然取数失败）。
  - 熔断只有「连续失败 5 次后 is_available 返回 False」，但 fetch 路径并不检查
    _disabled_until，熔断状态不影响实际取数，属实现不一致。
  - total_mv / circ_mv 保留接口原始单位（元），调用方须自行换算成「亿」，
    与 hard_constraints 的 MIN_TOTAL_MV_YI 口径对齐时极易漏乘除。
  - 无重试机制：单次超时即丢整批，靠上层再跑一轮补数。

【06 维护指引】
  - 扩展字段 → 只在 FIELD_MAP 增补下标，并先用探针复核腾讯当前字段顺序（会变）。
  - 改限流参数 → 改 stockx/m1_data/config.py 的 SOURCE_MIN_INTERVALS，禁止在此写死。
  - 改批量大小 → 改 config.py 的 BATCH_SIZE（受 URL 长度限制，约 50 只/请求）。
  - 本文件禁止写库、禁止做任何估值口径判断（口径判断属 M2/M3 与 hard_constraints）。
"""
from __future__ import annotations

import re
import ssl
import time
import random
from datetime import date
from typing import Sequence
import urllib.request

import pandas as pd

from ..config import BATCH_SIZE, SOURCE_MIN_INTERVALS
from ...registries import DATA_SOURCE_REGISTRY, register_data_source


@register_data_source("tencent")
class TencentSource:
    """腾讯 qt.gtimg.cn 行情 API 数据源实现。

    批量拉取约 88 字段的完整行情快照，含 PE(TTM)/PB(MRQ)/总市值/流通市值/
    换手率/涨跌幅/振幅等估值字段。

    编码：GBK
    批量：约 50 只/请求（受 URL 长度限制，由 config.BATCH_SIZE 控制）
    """

    name = "tencent"
    _API_URL = "https://qt.gtimg.cn/"

    # 字段下标 → 列名。下标即腾讯返回串中 ~ 分隔的第 N 个字段（0 起）。
    # 完整 88 字段对照曾由 _test_tx_fields.py 探针验证，扩展前请重跑探针复核。
    FIELD_MAP: dict[int, str] = {
        32: "pct_chg",       # 涨跌幅(%)
        38: "turnover_rate", # 换手率(%)
        39: "pe_ttm",        # PE(TTM)
        43: "amplitude",     # 振幅(%)
        44: "total_mv",      # 总市值(元)
        45: "circ_mv",       # 流通市值(元)
        46: "pb_mrq",        # PB(MRQ)
    }

    def __init__(self):
        # 三个实例级可变状态：上次调用时刻（限流基准）、连续失败计数、熔断截止时刻
        self._last_call: float = 0.0
        self._consecutive_failures: int = 0
        self._disabled_until: float = 0.0
        self._ssl_ctx = ssl.create_default_context()
        self._headers = {"User-Agent": "Mozilla/5.0"}

    def is_available(self) -> bool:
        """快速健康检查：探一只指数（sh000001），有返回即视为可达。

        熔断期内（_disabled_until 未到期）直接返回 False。
        注意：失败计数只在此方法累加，fetch 路径不读熔断状态（见 05 节缺陷 5）。
        """
        if time.time() < self._disabled_until:
            return False
        try:
            url = f"{self._API_URL}?q=sh000001"
            req = urllib.request.Request(url, headers=self._headers)
            with urllib.request.urlopen(req, context=self._ssl_ctx, timeout=5) as resp:
                data = resp.read()
            # 长度 > 100 才认为拿到真实行情串（过短多为错误页 / 空响应）
            if data and len(data) > 100:
                self._consecutive_failures = 0
                return True
        except Exception:
            # 健康检查不抛异常，异常一律折算为「不可用」
            pass
        self._consecutive_failures += 1
        return self._consecutive_failures < 5

    def _rate_limit(self):
        """按 SOURCE_MIN_INTERVALS 的腾讯间隔节流，并附加 10~50ms 随机抖动。

        抖动的目的是打散多进程 / 多批次同时发起时的请求相位，避免被源站识别为爬虫。
        """
        interval = SOURCE_MIN_INTERVALS.get("tencent", 0.15)
        elapsed = time.time() - self._last_call
        if elapsed < interval:
            time.sleep(interval - elapsed + random.uniform(0.01, 0.05))
        self._last_call = time.time()

    # ------------------------------------------------------------------
    # 估值快照取数（本数据源的主要用途）
    # ------------------------------------------------------------------

    def fetch_valuation(
        self,
        symbols: Sequence[str],
        target_date: date | None = None,
    ) -> pd.DataFrame:
        """批量取指定标的的估值指标快照。

        返回列：symbol, [date], pe_ttm, pb_mrq, total_mv, circ_mv,
        turnover_rate, pct_chg, amplitude。

        Args:
            symbols: 不带交易所前缀的 6 位代码。
            target_date: 仅作为行标签写入 date 列；**不会**回溯历史估值（见 05 节缺陷 1）。

        说明：单批失败被跳过（不中断整体），因此返回结果可能缺股；
        全部批次都失败时返回空 DataFrame。
        """
        all_results: dict[str, dict] = {}

        for i in range(0, len(symbols), BATCH_SIZE):
            batch = symbols[i:i + BATCH_SIZE]
            try:
                results = self._fetch_batch(batch)
                all_results.update(results)
            except Exception:
                # 单批失败不阻断整体：记录缺失靠上层再跑补数，此处不重试
                continue
            self._rate_limit()

        if not all_results:
            return pd.DataFrame()

        rows = []
        for sym, vals in all_results.items():
            row = {"symbol": sym}
            # 只有调用方显式给了日期才写 date 列；不给则交由落盘层决定
            if target_date:
                row["date"] = target_date
            row.update(vals)
            rows.append(row)

        df = pd.DataFrame(rows)
        return df

    def _fetch_batch(self, symbols: list[str]) -> dict[str, dict]:
        """取单批行情并解析成 {symbol: {列名: 值}}。

        腾讯返回形如 v_sh600000="1~浦发银行~600000~..."; 每行一条，
        字段以 ~ 分隔。字段数不足 47 的直接跳过（无法保证 FIELD_MAP 下标有效）。
        """
        prefixed = [f"{self._tx_prefix(s)}{s}" for s in symbols]
        url = f"{self._API_URL}?q={','.join(prefixed)}"
        req = urllib.request.Request(url, headers=self._headers)

        with urllib.request.urlopen(req, context=self._ssl_ctx, timeout=8) as resp:
            raw = resp.read()

        # 腾讯固定 GBK；errors="ignore" 会静默丢弃非法字节（见 05 节缺陷 2）
        txt = raw.decode("gbk", errors="ignore")
        results: dict[str, dict] = {}

        for line in txt.strip().split("\n"):
            m = re.search(r'v_(\w+)="([^"]*)"', line)
            if not m:
                continue
            sym_full = m.group(1)
            fields = m.group(2).split("~")

            # 字段数不足时下标不可信，整条丢弃（宁可缺失也不错位）
            if len(fields) < 47:
                continue

            try:
                symbol = sym_full[2:]  # 去掉 "sh"/"sz" 前缀，只留 6 位代码
                vals = {}
                for idx, col in self.FIELD_MAP.items():
                    v = self._to_float(fields[idx])
                    if v is not None and col != "total_mv" and col != "circ_mv":
                        vals[col] = v
                    elif v is not None:
                        # 市值两列保持接口原始单位（元），不做换算（见 05 节缺陷 6）
                        vals[col] = v

                if vals:
                    results[symbol] = vals
            except Exception:
                # 单条解析失败只丢该标的，不影响同批其他标的
                continue

        return results

    # ------------------------------------------------------------------
    # 单标的实时报价快照
    # ------------------------------------------------------------------

    def fetch_quote(self, symbol: str) -> dict:
        """取单标的实时报价快照。

        返回 dict：name / price / pct_chg / pe_ttm / volume；
        解析失败或字段不足时返回空 dict（不抛异常）。
        注意：下标为硬编码常量，与 FIELD_MAP 并不共享来源，改字段顺序时须同步核对。
        """
        prefixed = f"{self._tx_prefix(symbol)}{symbol}"
        url = f"{self._API_URL}?q={prefixed}"
        req = urllib.request.Request(url, headers=self._headers)

        with urllib.request.urlopen(req, context=self._ssl_ctx, timeout=5) as resp:
            raw = resp.read()

        txt = raw.decode("gbk", errors="ignore")
        for line in txt.strip().split("\n"):
            m = re.search(r'v_(\w+)="([^"]*)"', line)
            if m:
                fields = m.group(2).split("~")
                # 逐字段做长度检查：腾讯对停牌 / 退市标的会返回截断串
                return {
                    "name": fields[1] if len(fields) > 1 else "",
                    "price": self._to_float(fields[3]) if len(fields) > 3 else None,
                    "pct_chg": self._to_float(fields[32]) if len(fields) > 32 else None,
                    "pe_ttm": self._to_float(fields[39]) if len(fields) > 39 else None,
                    "volume": self._to_float(fields[6]) if len(fields) > 6 else None,
                }
        return {}

    # ------------------------------------------------------------------
    # 辅助函数
    # ------------------------------------------------------------------

    @staticmethod
    def _tx_prefix(symbol: str) -> str:
        """推断腾讯接口的交易所前缀：sh / sz。

        按首位字符猜：6、9 → sh；0、2、3 → sz；其余（含空）默认 sz。
        北交所（8/4 开头）不在覆盖范围内，会误判为 sz 并取数失败（见 05 节缺陷 4）。
        """
        if not symbol:
            return "sz"
        if symbol[0] in "69":
            return "sh"
        if symbol[0] in "023":
            return "sz"
        return "sz"

    @staticmethod
    def _to_float(v: str | None) -> float | None:
        """字符串转 float；空串 / "-" / 非数值一律返回 None（缺失，不用 0 代替）。

        返回 None 而非 0 是 fail-closed 口径的基础（SSM 10-10）：
        0 会被下游当成真实值参与估值判断。
        """
        if v is None or v == "" or v == "-":
            return None
        try:
            return float(v)
        except (ValueError, TypeError):
            return None

    def close(self):
        """无持久连接需要关闭，空实现以满足 DataSource 契约。"""
        pass