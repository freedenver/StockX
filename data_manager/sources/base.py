"""data_manager/sources/base.py — v3 数据源适配器基类（BaseSource）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层基类 —— 定义所有数据源的统一契约。
  上游依赖：`schemas.DataType`、`config`（限流间隔 / SSL / 代理开关）。
  下游引用：`sources/akshare_src.py`、`baostock.py`、`eastmoney.py`、
            `easy_tdx.py`、`tushare_src.py`、`yfinance_src.py`（六个具体适配器）。
  一句话原则：**「能力声明 + 命名约定 + 统一限流」是本层的全部职责，
  任何字段级清洗、口径转换、复权计算都不属于源适配层。**

【02 作用与目的】
  用抽象基类 + 命名约定把「一个数据源该长什么样」固化下来：
    1. **能力声明**：子类用 `capabilities: set[DataType]` 声明自己支持哪些类型，
       `supports()` 据此判断；`DataManager` 的源选择完全依赖它。
    2. **命名约定分发**：`fetch(data_type)` 按 `_fetch_<data_type.value>` 找处理方法，
       新增类型只需在子类加一个同名方法，**基类无需改动**（开闭原则）。
    3. **统一限流**：`_rate_limit()` 保证同源两次调用至少间隔 `min_interval`，
       并叠加抖动（0.05~0.15s）避免请求节奏过于机械被识别。
    4. **自适应退避**：连续空结果 / 失败时 `_rate_limit_errors` 递增，
       等待时间按 `min_interval × (1 + errors × 0.5)` 放大（上限无界，见 05 节）。
    5. **重试与超时**：`_retry()` 提供带指数退避的重试，可选线程池超时。
    6. **HTTP 会话工厂**：`_make_requests_session()` 统一连接池、SSL、代理策略。

【03 输入 / 输出】
  `fetch(data_type, **kwargs) -> pd.DataFrame`
    输入：数据类型 + 该类型 handler 需要的参数（如 code / start_date / end_date）。
    输出：原始数据表（列名对齐 `DataTypeMeta.columns`，由子类负责）。
  `supports(data_type) -> bool`
  `is_available() -> bool`（抽象，子类判断依赖 / token / 网络是否就绪）
  `_retry(fn, attempts=3, delay=1.0, timeout=0) -> Any`
  `_make_requests_session(pool_maxsize=5) -> requests.Session`

【04 关键口径】
  - **分发键 = `DataType.value`**：handler 名必须是 `_fetch_a_daily_kline` 这类
    与枚举值完全一致的名字，改名会直接导致 `NotImplementedError`。
  - **`min_interval` 来自 `config.SOURCE_MIN_INTERVALS`**，按 `name` 查表，
    查不到回落 1.0 秒 —— 所以子类的 `name` 必须与 config 的键名一致。
  - **限流是「调用前等待」**：以 `_last_call` 为基准算 `elapsed`，
    不足 `wait` 则补齐并叠加抖动；**不区分成功与失败**，失败也占一个间隔。
  - **退避系数**：`_rate_limit_errors > 3` 才启动放大，放大倍数 `1 + errors × 0.5`。
  - **重试退避**：`delay × (i+1) × (1 + U(0,0.5))`，第 i 次失败后线性 + 随机抖动。
  - **超时实现**：用单线程 `ThreadPoolExecutor` + `future.result(timeout)`；
    `future.cancel()` **无法真正中断已运行的线程**（见 05 节）。

【05 限制与已知缺陷】
  - **`__post_init__` 不会被自动调用**：它只在 `@dataclass` 上自动触发，
    而本类是普通 ABC 子类（子类也不是 dataclass），因此
    `self.min_interval` **仍是类属性默认值 1.0**，`SOURCE_MIN_INTERVALS` 实际未生效
    （**最高优先缺陷**：限流参数形同虚设，全部源按 1 秒跑）。
  - **`_last_call` / `_rate_limit_errors` 是类属性**：若子类未在 `__init__`
    覆盖为实例属性，则**同源所有实例共享一个限流时间戳与错误计数**，
    多实例并发时会互相影响；且 `self._last_call = ...` 会隐式创建实例属性，
    导致「首个实例写实例属性、其余实例读类属性」的混乱状态。
  - **退避无上限**：`_rate_limit_errors` 只增不减（成功时仅 `-1`），
    持续失败后等待时间可放大到分钟级，且无熔断配合（熔断在 DataManager 侧）。
  - **`_retry` 的 timeout 不可靠**：线程无法被 `cancel()` 杀死，
    超时后线程仍在后台跑，可能继续打接口；同时每次重试都新建线程池（开销）。
  - **`_retry` 最后一次失败后仍 sleep**：循环末尾无条件 `sleep(backoff)`，
    即使已是最后一次尝试，白白多等一个退避周期。
  - **`raise last_err` 语义弱**：抛出的是最后一次异常而非聚合信息，
    丢失了前几次失败的上下文；且 `last_err` 可能为 None（attempts=0 时）。
  - **无统一响应码处理**：429 / 403 等限流响应码不会触发 `_rate_limit_errors`，
    只有「返回空表」才算失败，HTTP 错误由子类自行处理。
  - **`_make_requests_session` 设 `max_retries=0`**：交给 `_retry` 做重试，
    但两者语义重叠，容易在子类里被重复使用（双重重试放大请求量）。
  - **无 User-Agent / 请求头统一策略**：各子类自行设置，反爬特征不一致。

【06 维护指引】
  - **必修**：在 `BaseSource.__init__` 中显式设置
    `self.min_interval = SOURCE_MIN_INTERVALS.get(self.name, 1.0)`，
    并初始化 `self._last_call = 0.0`、`self._rate_limit_errors = 0`
    （或在子类统一调用一个 `_init_state()`），彻底消除类属性共享问题。
  - **必修**：给退避设上限（如 `min_interval × 8`），超过上限应上报「源不可用」
    让 DataManager 熔断，而不是无限拉长等待。
  - 新增数据类型 → 子类加 `_fetch_<value>` 方法 + 在 `capabilities` 登记，
    并确认 `DataManager` 的 `source_preference` 里包含该源名。
  - 新增数据源 → `name` 必须与 `config.SOURCE_MIN_INTERVALS` 的键一致，
    否则限流取不到（结合上面的必修项一并解决）。
"""
from __future__ import annotations

import time
import random
from abc import ABC, abstractmethod
from typing import Any

import pandas as pd

from ..schemas import DataType
from ..config import SOURCE_MIN_INTERVALS, TRUST_ENV, VERIFY_SSL


class BaseSource(ABC):
    """数据源适配器抽象基类（契约见模块 02 节）。

    子类必须实现 `is_available()`，并按需实现 `_fetch_<data_type.value>` 方法。
    """

    # 源名：必须与 config.SOURCE_MIN_INTERVALS 的键一致
    name: str = ""
    # 能力声明：该源支持的数据类型集合
    capabilities: set[DataType] = set()
    # 最小调用间隔（秒）；注意 __post_init__ 不会被自动调用（见模块 05 节）
    min_interval: float = 1.0
    # 以下两个是类属性：子类未在 __init__ 覆盖时会跨实例共享（见模块 05 节）
    _last_call: float = 0.0
    _rate_limit_errors: int = 0

    def __post_init__(self):
        """按源名读取配置的限流间隔。

        **实际不会被自动调用**（本类及其子类都不是 dataclass），
        因此 `min_interval` 恒为类属性默认值（见模块 05 节）。
        """
        self.min_interval = SOURCE_MIN_INTERVALS.get(self.name, 1.0)

    @abstractmethod
    def is_available(self) -> bool:
        """该源当前是否可用（依赖已装 / token 已配 / 网络可达）。"""
        ...

    def supports(self, data_type: DataType) -> bool:
        """是否支持某数据类型（查 capabilities 集合）。"""
        return data_type in self.capabilities

    def _rate_limit(self):
        """调用前限流：补足最小间隔并叠加 0.05~0.15s 抖动。

        连续失败超过 3 次时按 `1 + errors × 0.5` 放大等待（无上限）。
        """
        elapsed = time.time() - self._last_call
        if self._rate_limit_errors > 3:
            wait = self.min_interval * (1 + self._rate_limit_errors * 0.5)
        else:
            wait = self.min_interval
        if elapsed < wait:
            sleep_time = wait - elapsed + random.uniform(0.05, 0.15)
            time.sleep(sleep_time)
        self._last_call = time.time()

    def fetch(self, data_type: DataType, **kwargs) -> pd.DataFrame:
        """统一取数入口：能力检查 → 按命名约定分发 → 限流 → 调 handler → 反馈计数。

        Args:
            data_type: 数据类型；分发键即 `data_type.value`。
            **kwargs: 透传给 `_fetch_<value>` 的参数。

        Raises:
            NotImplementedError: 不支持该类型，或子类缺少对应 handler。
        """
        if not self.supports(data_type):
            raise NotImplementedError(
                f"{self.name} does not support {data_type.value}"
            )
        # 命名约定分发：handler 名必须与枚举值完全一致
        handler = getattr(self, f"_fetch_{data_type.value}", None)
        if handler is None:
            raise NotImplementedError(
                f"{self.name} has no handler for {data_type.value}"
            )
        self._rate_limit()
        result = handler(**kwargs)
        # 成功（非空）递减错误计数，空结果递增 —— 空表即视为「源当前不给数据」
        if result is not None and not result.empty:
            self._rate_limit_errors = max(0, self._rate_limit_errors - 1)
        else:
            self._rate_limit_errors += 1
        return result

    def _retry(self, fn, attempts: int = 3, delay: float = 1.0, timeout: float = 0) -> Any:
        """带退避的重试包装。

        退避公式：`delay × (i+1) × (1 + U(0,0.5))`；
        timeout > 0 时用单线程池 + `future.result(timeout)` 实现软超时
        （**无法真正中断线程**，见模块 05 节）。
        """
        import concurrent.futures
        last_err = None
        for i in range(attempts):
            try:
                if timeout > 0:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(fn)
                        try:
                            return future.result(timeout=timeout)
                        except concurrent.futures.TimeoutError:
                            future.cancel()
                            raise TimeoutError(f"Function timed out after {timeout}s")
                else:
                    return fn()
            except Exception as e:
                last_err = e
                # 线性退避 + 随机抖动；注意最后一次也会 sleep（见模块 05 节）
                backoff = delay * (i + 1) * (1 + random.uniform(0, 0.5))
                time.sleep(backoff)
        raise last_err

    @staticmethod
    def _make_requests_session(pool_maxsize: int = 5):
        """构造统一 HTTP 会话：连接池复用 + 按 config 的 SSL / 代理策略。

        `max_retries=0` 表示不在 urllib3 层重试（重试交给 `_retry`）。
        """
        import requests
        from requests.adapters import HTTPAdapter
        sess = requests.Session()
        sess.trust_env = TRUST_ENV
        sess.verify = VERIFY_SSL
        adapter = HTTPAdapter(
            pool_connections=pool_maxsize,
            pool_maxsize=pool_maxsize,
            max_retries=0,
        )
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        return sess