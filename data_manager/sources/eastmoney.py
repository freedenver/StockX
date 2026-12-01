"""data_manager/sources/eastmoney.py — 东方财富数据源适配器（EastMoneySource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层（东财 push2 / push2his / datacenter 三类接口）。
  上游依赖：`sources/base.BaseSource`、`schemas.DataType`、`config`、requests（惰性）。
  下游引用：`data_manager/core.py`（源名 "eastmoney"，在 `source_preference` 中
            **排在腾讯 / 交易所 / 新浪之后**，符合 PRM 20-20 的数据源优先级）。
  一句话原则：**东财是「补充源」而非主源** —— 只在其上游源缺失时兜底，
  且必须经本模块的限流 / 多 host 容错封装，禁止业务侧裸请求东财（PRM 20-20）。

【02 作用与目的】
  用纯 HTTP + JSON 直接对接东财接口（不依赖 akshare），换取更高的可控性：
    1. **日 K 线**：`push2his` 的 `kline/get`，`fqt=1` 前复权，一次拉全历史（lmt=50000）。
    2. **个股资金流**：`push2` 的 `fflow/kline/get`（当日 + 历史多档资金）。
    3. **北向资金**：`push2his` 的 `kamt.kline/get`，含沪 / 深 / 合计三列。
    4. **行业 / 概念板块列表**：`push2` 的 `clist/get`，仅板块名单（不含成分股）。
    5. **三层容错**：单 host 重试（`_em_get`）→ 多 host 轮询（`_em_get_multi_host`）
       → datacenter 备用报表（`_datacenter_get`）。
    6. **会话自愈**：请求异常时关闭当前 Session 并重建（应对连接池污染）。

  三类接口的差异（务必区分，混用会取错数据）：
    | 方法 | 域名 | 用途 | 返回结构 |
    |---|---|---|---|
    | `_em_get` | 任意 | 单 URL 单 host，带重试 | 原始 JSON |
    | `_em_get_multi_host` | push2 / push2his | 同路径多 host 轮询 | 原始 JSON |
    | `_datacenter_get` | datacenter-web | 报表型接口（分页） | `result.data` 列表 |

【03 输入 / 输出】
  `_fetch_a_daily_kline(code, start_date, end_date) -> DataFrame`
    列：code / date / open / high / low / close / volume / amount / turn /
        pe_ttm / pb_mrq / ps_ttm / pct_chg（估值三列恒 None）
  `_fetch_a_capital_flow(code, start_date, end_date) -> DataFrame`
    列：code / date / main_net_inflow / main_inflow / main_outflow /
        small / mid / large / super_large_net_inflow
  `_fetch_a_north_flow() -> DataFrame`
    列：date / sh_net_inflow / sz_net_inflow / total_net_inflow
  `_fetch_a_industry_board()` / `_fetch_a_concept_board() -> DataFrame`
    列：board_name / board_code / code / name（**后两列恒为空串**）

  失败一律返回**空 DataFrame**（不抛异常），让 `BaseSource.fetch` 的失败计数生效。

【04 关键口径】
  - **secid 前缀**：`1.<code>` 表示沪市（6/9 开头），`0.<code>` 表示深市，其余一律深市
    （北交所被误判，见 05 节）。
  - **`fqt=1`** = 前复权（0 不复权 / 1 前复权 / 2 后复权）；本模块固定 1。
  - **日期统一 `YYYYMMDD`**：入参允许 `YYYY-MM-DD`，比较前一律 `replace("-","")`。
  - **K 线字段位序**（`fields2` 对应 `p[]` 下标）：
    `p[0]` 日期 / `p[1]` 开 / `p[2]` 收 / `p[3]` 高 / `p[4]` 低 /
    `p[5]` 量 / `p[6]` 额 / `p[8]` 涨跌幅 / `p[10]` 换手率。
  - **`lmt=50000` 与 `end=20500101`**：表示「拉到最新全历史」，不做增量切片，
    由调用方用 `start_date/end_date` 做本地过滤（**每次都全量下载**，见 05 节）。
  - **`ut` token 硬编码**：`b2884a393a59ad64002291a3e7d44e7c`，东财前端公开令牌，
    失效则整源不可用（见 05 节）。
  - **资金流默认区间 90 天**：`start_date` 缺省为「今日 − 90 天」，与 PRM 20-30
    「90 日回退」窗口对齐。
  - **`_safe_data` 默认键 "klines"**：板块接口传 `key="diff"`。

【05 限制与已知缺陷】
  - **板块接口语义不符契约（严重）**：`_fetch_a_industry_board` /
    `_fetch_a_concept_board` 返回的是**板块名单**（`f12` 代码 + `f14` 名称），
    `code` / `name`（成分股）**恒为空串**；契约要求的是「板块 → 成分股」映射，
    当前数据无法用于行业归属计算，下游若直接用会得到全空成分。
  - **`_fetch_capital_flow_push2` 绕过统一封装（严重）**：
    用裸 `req.get(...)` 而非 `_em_get`，**不走多 host 轮询、不重建会话、
    不共享 `_EM_HEADERS`**（自造一套 UA），且 URL 用 **http 明文**
    （`http://push2.eastmoney.com`），与 PRM 20-20「东财必须走限流封装」冲突。
  - **`_fetch_capital_flow_datacenter` 是死代码**：
    `_fetch_a_capital_flow` 只调 push2 路径，datacenter 备用链路**从未被调用**；
    且内部 `em_code` / `sec_id` 两个变量算完不用（无意义赋值）。
  - **`_fetch_capital_flow_push2his` 同样未被调用**（死代码）：
    设计意图应是「push2 失败 → push2his 历史」，实际没有接上。
  - **datacenter 字段映射靠猜测**：`field_map` 里每个目标列给了 2–3 个候选字段名，
    且初始化时已用 `BUY_AMOUNT_SMALL` 等**语义明显错位的字段**预填
    （`main_inflow` ← 小单买入额），若候选名全不命中则错误值被保留。
  - **`_em_get` 的会话重建用局部 `cls`**：`cls = self.__class__` 在 try 块内赋值，
    重建失败被 `except Exception: pass` 静默吞掉；`sess_new` 赋值后未使用。
  - **非 200 状态码直接重试**：429 / 403 无差异化退避（不读取 `Retry-After`），
    东财封 IP 风险高（PRM 20-20 要求限流防封）。
  - **每次全量下载**：`lmt=50000` + 固定 end 日期，无增量水位，
    全市场逐股同步时请求量与耗时都远超必要。
  - **`_session` 是类属性**：所有实例共享一个 Session；某实例异常关闭后，
    其它实例持有的引用失效，并发场景下互相踩踏。
  - **`_EM_HEADERS*` 三套硬编码**：UA / Referer / Accept 散落三处常量，
    改一处容易漏另两处；且 UA 写死 Chrome 120，指纹固定。
  - **无重试次数与超时的集中配置**：`timeout=10/8/15`、`retries=2/1/2` 散落各方法，
    违反 PRM 20-40（数值应集中到常量区）。
  - **北向接口 `kamt.kline/get` 已多次变更**：字段位序若变，`sh/sz/total` 会静默错位，
    且无列名校验。
  - **无任何「数据正确性」校验**：只判断 `len(p) < N` 就跳过，不校验数值可解析性。

【06 维护指引】
  - **必修**：板块接口改为「板块名单 + 逐板块成分股」两段式，
    成分股走 `clist/get` 带 `fs=b:<board_code>` 参数，补齐 `code` / `name`。
  - **必修**：`_fetch_a_capital_flow` 接入三级降级链
    `push2 → push2his → datacenter`，删除或接线现有死代码方法。
  - **必修**：把 `_fetch_capital_flow_push2` 改用 `_em_get_multi_host`，
    并统一 https。
  - **必修**：把 `timeout` / `retries` / `lmt` / `ut` / UA 提到模块顶部常量区
    （PRM 20-40），并对 429/403 单独处理（读 `Retry-After` 后再退避）。
  - 新增数据类型 → `capabilities` 登记 + `_fetch_<value>` 实现，
    并在 `schemas.py` 的 `source_preference` 中排在上游源之后。
  - 改接口字段位序 → 必须同步 `docs/data_pipeline.md` 的字段位序表。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from .base import BaseSource
from ..schemas import DataType
from ..config import DEFAULT_START_DATE, REQUEST_DELAY

# requests 惰性导入缓存：_requests_checked 保证只探测一次
_requests_module = None
_requests_checked = False

_em_logger = logging.getLogger(__name__)


def _get_requests():
    """惰性导入 requests：首次探测并缓存，失败返回 None（不抛异常）。"""
    global _requests_module, _requests_checked
    if not _requests_checked:
        _requests_checked = True
        try:
            import requests
            _requests_module = requests
        except ImportError:
            _requests_module = None
    return _requests_module


# 三套请求头硬编码（通用 / K 线 / 数据中心），差异仅在 Referer 与 Accept
_EM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://data.eastmoney.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}

_EM_HEADERS_KLINE = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}

_EM_HEADERS_DATACENTER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://data.eastmoney.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}

# 多 host 轮询清单：https 优先，http 兜底（见模块 05 节）
PUSH2HIS_HOSTS = [
    "https://push2his.eastmoney.com",
    "http://push2his.eastmoney.com",
]

PUSH2_HOSTS = [
    "https://push2.eastmoney.com",
    "http://push2.eastmoney.com",
]


class EastMoneySource(BaseSource):
    """东方财富数据源适配器（接口差异见模块 02 节的三类接口表）。"""

    name = "eastmoney"
    # 能力声明：日 K / 资金流 / 北向 / 行业板块 / 概念板块（共 5 类）
    capabilities = {
        DataType.A_DAILY_KLINE,
        DataType.A_CAPITAL_FLOW,
        DataType.A_NORTH_FLOW,
        DataType.A_INDUSTRY_BOARD,
        DataType.A_CONCEPT_BOARD,
    }

    def is_available(self) -> bool:
        """requests 是否可用（东财走纯 HTTP，不依赖第三方 SDK）。"""
        return _get_requests() is not None

    # 以下均为类属性：所有实例共享同一会话与可用性探测结果
    _session = None
    _push2his_available = None
    _datacenter_available = None

    @classmethod
    def _get_session(cls):
        """获取（必要时创建）共享 Session；未装 requests 时返回 None。

        Session 挂 `_EM_HEADERS`（通用头），具体接口可覆盖 headers。
        """
        if cls._session is None:
            req = _get_requests()
            if req:
                cls._session = cls._make_requests_session(pool_maxsize=10)
                cls._session.headers.update(_EM_HEADERS)
        return cls._session

    def _em_get(self, url, params, timeout=10, retries=2, headers=None):
        """单 host 重试取 JSON：异常时关闭并重建共享 Session（自愈）。

        Returns: JSON dict / None（非 200 或全部重试失败）。
        """
        sess = self._get_session()
        if not sess:
            return None
        h = headers or _EM_HEADERS
        for attempt in range(retries):
            try:
                resp = sess.get(url, params=params, headers=h, timeout=timeout)
                if resp.status_code == 200:
                    return resp.json()
            except Exception as e:
                _em_logger.debug(f"EM GET attempt {attempt+1}/{retries} failed: {type(e).__name__}")
                # 会话自愈：关闭旧会话并重建（重建失败静默吞掉，见模块 05 节）
                try:
                    sess.close()
                    cls = self.__class__
                    cls._session = None
                    sess_new = self._get_session()
                except Exception:
                    pass
                # 线性退避 0.3 × (attempt+1)
                if attempt < retries - 1:
                    time.sleep(0.3 * (attempt + 1))
        return None

    def _em_get_multi_host(self, path, params, hosts, timeout=8, retries=1, headers=None):
        """多 host 轮询取 JSON：按 hosts 顺序逐个尝试，任一成功即返回。

        Returns: JSON dict / None；`data` 为空也视为失败并继续换 host。
        """
        sess = self._get_session()
        if not sess:
            return None
        h = headers or _EM_HEADERS
        for host in hosts:
            url = host + path
            for attempt in range(retries):
                try:
                    resp = sess.get(url, params=params, headers=h, timeout=timeout)
                    if resp.status_code == 200:
                        data = resp.json()
                        # 空响应体视为失败（可能是被限流返回的壳）
                        if data:
                            return data
                except Exception as e:
                    _em_logger.debug(f"EM multi-host {host} attempt {attempt+1} failed: {type(e).__name__}")
                    if attempt < retries - 1:
                        time.sleep(0.2)
            # 换 host 前的小间隔，避免两个 host 同时被判定为高频
            time.sleep(0.05)
        return None

    def _datacenter_get(self, report_name, columns="ALL", filter_str="",
                        page_size=5000, sort_columns="", sort_types="-1",
                        timeout=15, retries=2):
        """数据中心报表接口（分页）。

        Returns: `result.data` 列表 / None（`success` 为假或无数据均返回 None）。
        """
        sess = self._get_session()
        if not sess:
            return None
        url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
        params = {
            "reportName": report_name,
            "columns": columns,
            "pageSize": str(page_size),
            "sortTypes": sort_types,
            "sortColumns": sort_columns,
            "source": "WEB",
            "client": "WEB",
        }
        if filter_str:
            params["filter"] = filter_str
        for attempt in range(retries):
            try:
                resp = sess.get(url, params=params, headers=_EM_HEADERS_DATACENTER, timeout=timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    # 三层校验：success → result → result.data 非空
                    if data.get("success") and data.get("result") and data["result"].get("data"):
                        return data["result"]["data"]
            except Exception as e:
                _em_logger.debug(f"Datacenter GET attempt {attempt+1} failed: {type(e).__name__}")
                if attempt < retries - 1:
                    time.sleep(0.5)
        return None

    @staticmethod
    def _safe_data(resp_json, key="klines"):
        """安全取 `data.<key>`，任一层缺失都返回空列表（不抛异常）。"""
        d = resp_json.get("data") or {}
        return d.get(key, []) or []

    def _fetch_a_daily_kline(self, code: str = "", start_date: str = "",
                             end_date: str = "", **kwargs) -> pd.DataFrame:
        """A 股日 K 线（`fqt=1` 前复权，全历史一次拉取后本地按区间过滤）。

        字段位序见模块 04 节；`len(p) < 11` 的行直接跳过（脏数据兜底）。
        """
        if not code:
            raise ValueError("code is required")

        # secid：1 = 沪市（6/9 开头），0 = 深市（其余，含被误判的北交所）
        secid = f"1.{code}" if code.startswith(("6", "9")) else f"0.{code}"

        path = "/api/qt/stock/kline/get"
        params = {
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": 101, "fqt": 1, "lmt": 50000, "end": "20500101",
            "ut": "b2884a393a59ad64002291a3e7d44e7c",
        }

        data = self._em_get_multi_host(path, params, PUSH2HIS_HOSTS, headers=_EM_HEADERS_KLINE)
        if not data:
            return pd.DataFrame()

        klines = self._safe_data(data)
        if not klines:
            return pd.DataFrame()

        rows = []
        for line in klines:
            p = line.split(",")
            # 字段数不足的行跳过（脏数据 / 接口变更兜底）
            if len(p) < 11:
                continue
            rows.append({
                "code": code, "date": p[0],
                "open": p[1], "close": p[2], "high": p[3], "low": p[4],
                "volume": p[5], "amount": p[6],
                # p[8] = f59 涨跌幅；p[10] = f61 换手率
                "turn": p[10] if len(p) > 10 else None,
                "pct_chg": p[8] if len(p) > 8 else None,
                # 估值列不由此接口提供
                "pe_ttm": None, "pb_mrq": None, "ps_ttm": None,
            })

        df = pd.DataFrame(rows)
        # 本地区间过滤：统一 YYYYMMDD 字符串比较
        if start_date:
            df = df[df["date"] >= start_date.replace("-", "")]
        if end_date:
            df = df[df["date"] <= end_date.replace("-", "")]

        cols = ["code", "date", "open", "high", "low", "close",
                "volume", "amount", "turn", "pe_ttm", "pb_mrq", "ps_ttm", "pct_chg"]
        return df[[c for c in cols if c in df.columns]]

    def _fetch_a_capital_flow(self, code: str = "", start_date: str = "",
                              end_date: str = "", **kwargs) -> pd.DataFrame:
        """个股资金流入口：**当前只走 push2 单一路径**（无降级链，见模块 05 节）。

        默认区间：今日往前 90 天（与 PRM 20-30 的 90 日窗口对齐）。
        """
        if not code:
            raise ValueError("code is required")
        if not end_date:
            end_date = datetime.now().strftime("%Y%m%d")
        if not start_date:
            start_date = (datetime.now() - timedelta(days=90)).strftime("%Y%m%d")

        df = self._fetch_capital_flow_push2(code, start_date, end_date)
        if df is not None and not df.empty:
            return df

        return pd.DataFrame()

    def _fetch_capital_flow_push2(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        """push2 当日 + 多档资金流。

        **注意**：本方法用裸 requests 直连 http 域名，未走 `_em_get_multi_host`，
        与 PRM 20-20 的「东财必须走限流封装」冲突（见模块 05 节）。
        """
        secid = f"1.{code}" if code.startswith(("6", "9")) else f"0.{code}"

        url = "http://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
        params = {
            "lmt": 0, "klt": 101, "secid": secid,
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63",
        }
        # 自造一套 UA（与 _EM_HEADERS 不一致）
        h = {
            "User-Agent": "Mozilla/5.0 (Windows NT 6.3; WOW64; Trident/7.0; Touch; rv:11.0) like Gecko",
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.8",
        }

        req = _get_requests()
        if not req:
            return pd.DataFrame()

        # for-else：两次均失败（未 break）时走 else 返回空表
        for attempt in range(2):
            try:
                resp = req.get(url, params=params, headers=h, timeout=8)
                if resp.status_code == 200:
                    data = resp.json()
                    break
            except Exception as e:
                _em_logger.debug(f"push2 capital flow {code} attempt {attempt+1} failed: {type(e).__name__}")
                if attempt == 0:
                    time.sleep(0.3)
                continue
        else:
            return pd.DataFrame()

        klines = self._safe_data(data)
        if not klines:
            return pd.DataFrame()

        rows = []
        for line in klines:
            p = line.split(",")
            if len(p) < 6:
                continue
            rows.append({
                "code": code, "date": p[0],
                "main_net_inflow": p[1],
                "small_net_inflow": p[2] if len(p) > 2 else None,
                "mid_net_inflow": p[3] if len(p) > 3 else None,
                "large_net_inflow": p[4] if len(p) > 4 else None,
                "super_large_net_inflow": p[5] if len(p) > 5 else None,
                # 契约要求的主力流入 / 流出分项，本接口不提供
                "main_inflow": None,
                "main_outflow": None,
            })

        df = pd.DataFrame(rows)
        df["date"] = df["date"].astype(str).str.replace("-", "")
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")
        df = df[df["date"] >= sd]
        df = df[df["date"] <= ed]
        cols = ["code", "date", "main_net_inflow", "main_inflow",
                "main_outflow", "small_net_inflow", "mid_net_inflow",
                "large_net_inflow", "super_large_net_inflow"]
        return df[[c for c in cols if c in df.columns]]

    def _fetch_capital_flow_push2his(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        """push2his 历史资金流（**当前无调用方，死代码**，见模块 05 节）。

        设计意图：push2 失败时用它兜底；字段位序与 push2 不同（含 main_inflow/outflow）。
        """
        secid = f"1.{code}" if code.startswith(("6", "9")) else f"0.{code}"

        path = "/api/qt/stock/fflow/daykline/get"
        params = {
            "lmt": 50000, "klt": 101, "secid": secid,
            "fields1": "field1",
            "fields2": "field51,field52,field53,field54,field55,field56,field57,field58,field59,field60,field61,field62,field63,field64,field65",
            "ut": "b2884a393a59ad64002291a3e7d44e7c",
        }

        data = self._em_get_multi_host(path, params, PUSH2HIS_HOSTS, retries=2)
        if not data:
            return pd.DataFrame()

        klines = self._safe_data(data)
        if not klines:
            return pd.DataFrame()

        rows = []
        for line in klines:
            p = line.split(",")
            if len(p) < 7:
                continue
            # 与 push2 不同：p[2]/p[3] 即主力流入 / 流出
            rows.append({
                "code": code, "date": p[0],
                "main_net_inflow": p[1], "main_inflow": p[2], "main_outflow": p[3],
                "small_net_inflow": p[5] if len(p) > 5 else None,
                "mid_net_inflow": p[7] if len(p) > 7 else None,
                "large_net_inflow": p[9] if len(p) > 9 else None,
            })

        df = pd.DataFrame(rows)
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")
        df = df[df["date"] >= sd]
        df = df[df["date"] <= ed]
        cols = ["code", "date", "main_net_inflow", "main_inflow",
                "main_outflow", "small_net_inflow", "mid_net_inflow", "large_net_inflow"]
        return df[[c for c in cols if c in df.columns]]

    def _fetch_capital_flow_datacenter(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        """数据中心报表兜底资金流（**当前无调用方，死代码**，见模块 05 节）。

        报表名降级：`RPT_DAILYBILL_BOARD_DETAILSNEW` → `RPT_DAILYBILL_BOARD_DETAILS`。
        字段映射靠候选名猜测（见模块 05 节）。
        """
        # 两行均为无意义赋值（算完不用），见模块 05 节
        em_code = f"{code}.{code}" if code.startswith(("6", "9")) else f"{code}.{code}"
        sec_id = f"1.{code}" if code.startswith(("6", "9")) else f"0.{code}"

        filter_str = f'(SECURITY_CODE="{code}")'
        items = self._datacenter_get(
            report_name="RPT_DAILYBILL_BOARD_DETAILSNEW",
            columns="ALL",
            filter_str=filter_str,
            page_size=5000,
            sort_columns="TRADE_DATE",
            sort_types="-1",
        )
        # 报表名降级：新报表无数据则试旧报表
        if not items:
            items = self._datacenter_get(
                report_name="RPT_DAILYBILL_BOARD_DETAILS",
                columns="ALL",
                filter_str=filter_str,
                page_size=5000,
                sort_columns="TRADE_DATE",
                sort_types="-1",
            )
        if not items:
            return pd.DataFrame()

        rows = []
        for item in items:
            trade_date = item.get("TRADE_DATE", "")
            # 日期归一：带 T 的时间戳截前 10 位，再统一去横线
            if trade_date:
                trade_date = trade_date[:10] if "T" in trade_date else trade_date
                trade_date = trade_date.replace("-", "")
            # 预填值语义错位（main_inflow ← 小单买入额），见模块 05 节
            row = {
                "code": code,
                "date": trade_date,
                "main_net_inflow": item.get("CHANGE_RATE"),
                "main_inflow": item.get("BUY_AMOUNT_SMALL"),
                "main_outflow": item.get("SELL_AMOUNT_SMALL"),
                "small_net_inflow": item.get("BUY_SM_AMOUNT"),
                "mid_net_inflow": item.get("BUY_MD_AMOUNT"),
                "large_net_inflow": item.get("BUY_LG_AMOUNT"),
            }

            # 候选字段名优先覆盖预填值（命中即停）
            field_map = {
                "main_net_inflow": ["NET_BUY_AMOUNT", "MAIN_NET_INFLOW"],
                "main_inflow": ["BUY_AMOUNT", "MAIN_BUY_AMOUNT", "BUY_LG_AMOUNT"],
                "main_outflow": ["SELL_AMOUNT", "MAIN_SELL_AMOUNT", "SELL_LG_AMOUNT"],
                "small_net_inflow": ["NET_BUY_SM_AMOUNT", "SMALL_NET_INFLOW"],
                "mid_net_inflow": ["NET_BUY_MD_AMOUNT", "MID_NET_INFLOW"],
                "large_net_inflow": ["NET_BUY_LG_AMOUNT", "LARGE_NET_INFLOW"],
            }
            for target, candidates in field_map.items():
                for cand in candidates:
                    if cand in item and item[cand] is not None:
                        row[target] = item[cand]
                        break

            rows.append(row)

        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        sd = start_date.replace("-", "")
        ed = end_date.replace("-", "")
        if "date" in df.columns:
            df = df[df["date"] >= sd]
            df = df[df["date"] <= ed]
        cols = ["code", "date", "main_net_inflow", "main_inflow",
                "main_outflow", "small_net_inflow", "mid_net_inflow", "large_net_inflow"]
        return df[[c for c in cols if c in df.columns]]

    def _fetch_a_north_flow(self, **kwargs) -> pd.DataFrame:
        """北向资金：沪 / 深 / 合计三列（字段位序若变会静默错位，见模块 05 节）。"""
        path = "/api/qt/kamt.kline/get"
        params = {
            "fields1": "field1",
            "fields2": "field51,field52,field53,field54,field55,field56,field57,field58,field59,field60",
            "klt": 101, "lmt": 50000,
            "ut": "b2884a393a59ad64002291a3e7d44e7c", "cb": "",
        }

        data = self._em_get_multi_host(path, params, PUSH2HIS_HOSTS, retries=2)
        if not data:
            return pd.DataFrame()

        klines = self._safe_data(data)
        if not klines:
            return pd.DataFrame()

        rows = []
        for line in klines:
            p = line.split(",")
            if len(p) < 4:
                continue
            # p[1]=沪 / p[2]=深 / p[3]=合计（无列名校验）
            rows.append({
                "date": p[0],
                "sh_net_inflow": p[1] if len(p) > 1 else None,
                "sz_net_inflow": p[2] if len(p) > 2 else None,
                "total_net_inflow": p[3] if len(p) > 3 else None,
            })

        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        cols = ["date", "sh_net_inflow", "sz_net_inflow", "total_net_inflow"]
        return df[[c for c in cols if c in df.columns]]

    def _fetch_a_industry_board(self, **kwargs) -> pd.DataFrame:
        """行业板块名单（**不含成分股**：`code` / `name` 恒为空串，见模块 05 节）。

        `fs=m:90+t:2+f:!50` = 行业板块（t:2），排除板块指数自身（f:!50）。
        """
        path = "/api/qt/clist/get"
        params = {
            "pn": 1, "pz": 200, "po": 1, "np": 1,
            "fltt": 2, "invt": 2, "fid": "f3",
            "fs": "m:90+t:2+f:!50", "fields": "f12,f14",
            "ut": "b2884a393a59ad64002291a3e7d44e7c",
        }

        data = self._em_get_multi_host(path, params, PUSH2_HOSTS)
        if not data:
            return pd.DataFrame()

        # 板块列表接口返回键是 "diff"，不是 "klines"
        items = self._safe_data(data, "diff")
        if not items:
            return pd.DataFrame()

        rows = [{"board_name": i.get("f14", ""), "board_code": i.get("f12", ""),
                 "code": "", "name": ""} for i in items]
        return pd.DataFrame(rows)[["board_name", "board_code", "code", "name"]]

    def _fetch_a_concept_board(self, **kwargs) -> pd.DataFrame:
        """概念板块名单（**不含成分股**：`code` / `name` 恒为空串，见模块 05 节）。

        `fs=m:90+t:3+f:!50` = 概念板块（t:3）。
        """
        path = "/api/qt/clist/get"
        params = {
            "pn": 1, "pz": 500, "po": 1, "np": 1,
            "fltt": 2, "invt": 2, "fid": "f3",
            "fs": "m:90+t:3+f:!50", "fields": "f12,f14",
            "ut": "b2884a393a59ad64002291a3e7d44e7c",
        }

        data = self._em_get_multi_host(path, params, PUSH2_HOSTS)
        if not data:
            return pd.DataFrame()

        items = self._safe_data(data, "diff")
        if not items:
            return pd.DataFrame()

        rows = [{"board_name": i.get("f14", ""), "board_code": i.get("f12", ""),
                 "code": "", "name": ""} for i in items]
        return pd.DataFrame(rows)[["board_name", "board_code", "code", "name"]]