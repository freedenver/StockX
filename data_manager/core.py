"""data_manager/core.py — v3 数据层同步编排器（DataManager）

【01 模块定位】
  层归属：v3 架构「数据域」编排层 —— 本子系统唯一的「调度中枢」。
  上游依赖：`config`（路径 / 限流 / 重试）、`schemas`（类型契约）、
            `sources/*`（6 个数据源适配器）、`storage/*`（CSV / SQL 落盘）、
            `updater`（更新水位记录）、pandas。
  下游引用：根目录同步脚本、`analyzer` 上层编排。
  一句话原则：**DataManager 只做「选源 → 取数 → 校验 → 落盘 → 记水位」的编排，
  不做任何字段级清洗；清洗与口径转换属下游（M1 层 / 因子层）。**

【02 作用与目的】
  解决「一个数据类型可能由多个源提供、某些源会挂、某些源会被限流」的工程问题：
    1. **多源故障转移（failover）**：按 `meta.source_preference` 顺序逐个尝试，
       首个成功即停（PRM 20-20 源优先级的落地实现）。
    2. **源级熔断**：同一源连续失败 `_MAX_CONSECUTIVE_FAILURES` 次即冷却
       `_SOURCE_COOLDOWN` 秒，期间跳过该源，避免在死源上反复超时。
    3. **增量水位**：按 `updater` 记录的上次水位计算 `start_date`，
       逐股同步时已到今天的标的直接 skip，避免重复拉取。
    4. **双存储并写**：CSV（便于人眼核对）+ SQL（便于批量查询）各写一份。
    5. **进度回调**：通过 `ProgressCallback` 把「第几只 / 共几只 / 当前动作」
       推给上层（CLI 进度条 / 日志）。

  两种同步粒度：
    - `_update_bulk_with_failover`：全市场一次拉（`per_stock=False`，如列表 / 板块）
    - `_update_per_stock_with_failover`：逐只拉（`per_stock=True`，如日 K 线）

【03 输入 / 输出】
  `update(data_type, codes=None, force=False, callback=None) -> UpdateResult`
    输入：数据类型、可选标的清单（缺省从列表表反查）、是否强制全量、进度回调。
    输出：`UpdateResult`（total / success / failed / skipped / errors / elapsed）。
  `update_market(market)` / `update_all()` -> list[UpdateResult]
  `get(data_type, code, start, end) -> pd.DataFrame`（**优先走 SQL 存储**）
  `status(data_type=None) -> dict`（透传 updater 的水位状态）
  `source_info() -> dict`（各源可用性与能力清单）
  `storage_info() -> list[str]`（已启用的存储后端名）

【04 关键口径】
  - **成功判据**：取到非空 DataFrame 且通过 `_validate_data` 才算出成功；
    空表 / 校验失败一律视为该源失败，继续尝试下一个源。
  - **`_validate_data` 只对 `A_CAPITAL_FLOW` 做实质校验**（要求三个净流入列
    至少一列有数值），其它类型一律直接返回 True（见 05 节）。
  - **`incremental` 且非 force**：`start_date = 上次水位 + 1 天`；
    若该日已超过今天 → 计入 `skipped` 并跳过（不请求）。
  - **`full_refresh` / `incremental_by_report` 不走水位**，直接全量拉。
  - **失败截断**：`errors` 中的异常消息统一 `str(e)[:200]`，避免日志爆炸。
  - **限流**：逐股同步每只股票后 `sleep(SOURCE_MIN_INTERVALS[源名])`，
    取不到则回退 `REQUEST_DELAY`，实际默认回落源为 akshare（见 05 节）。
  - **`data_dir` 参数会改写 `config` 模块级全局变量**（运行期副作用，见 05 节）。

【05 限制与已知缺陷】
  - **`used_source` 可能未绑定（运行期缺陷）**：逐股循环中若在
    `used_source = None` 赋值**之前**抛异常（如水位日期 `strptime` 失败），
    进入 `except` 后仍会执行 `SOURCE_MIN_INTERVALS.get(used_source.name ...)`
    → `UnboundLocalError`，整个批次中断而非仅该股失败。
  - **`_register_sources` 吞掉所有异常**：任一源构造失败（缺依赖 / 缺 token）
    被静默忽略，`self._sources` 少一个键；上层只看到「所有源都失败」，
    看不到「某源根本没加载」。且无任何日志。
  - **`_pick_source` 是死代码**：定义后无人调用，两个更新方法各自内联了一遍
    「按偏好遍历源」的循环 —— 源选择逻辑实际存在两份实现，改一处会漂移。
  - **`_validate_data` 只校验资金流**：其它 18 个类型的「有数据但全错」
    （如列名全空、日期全 NaT）也会被判定成功并写入库，污染下游。
  - **`data_dir` 改写全局配置**：`config.DATA_DIR` 等被就地赋值，
    同时构造两个 DataManager（不同 data_dir）会互相覆盖，属隐蔽共享状态。
  - **`get()` 的存储优先级隐式**：先找 `sql` 再回退到第一个存储，
    但 `_storages` 的构建顺序由 `storage_formats` 决定 ——
    若用户传 `["csv","sql"]`，`get()` 仍优先 sql，与「先声明先用」的直觉相反。
  - **双写非原子**：CSV 写成功、SQL 写失败时无回滚也无告警，
    两份存储会静默不一致。
  - **`update()` 早退时丢弃 elapsed**：无标的 / 未知类型时返回全新
    `UpdateResult`，`elapsed` 恒为 0，统计口径不完整。
  - **熔断状态不持久化**：进程重启后冷却计数清零，重启即重新打向死源。
  - **无并发**：逐股同步串行 + sleep，全市场日 K 线首同步耗时可达数小时。
  - **`force=True` 不会删除已有数据**：只是重新拉全量，历史脏数据仍在库里
    （`full_refresh` 的「覆盖」语义实际依赖存储层的 UPSERT 实现）。

【06 维护指引】
  - 修 `used_source` 缺陷 → 在循环开头（try 之前）初始化 `used_source = None`，
    并把 sleep 移到 try 块末尾，避免异常路径引用未绑定变量。
  - 修源选择重复实现 → 统一改调 `_pick_source`（或删除内联循环），
    保证「源优先级 + 熔断」只有一份实现。
  - 补校验 → 在 `_validate_data` 按 `DataTypeMeta.columns` 做
    「关键列非空率」检查，缺列直接判失败（对齐 SSM 10-10 的 fail-closed 精神）。
  - 消除全局副作用 → 把 `data_dir` 改为实例属性（`self._paths`），
    由 `storage` 层接收路径，不再改写 `config` 模块变量。
  - 加并发 → 只对 `per_stock` 路径引入线程池，且必须保留
    「每源最小间隔」的令牌桶，否则并发会突破限流。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

import pandas as pd

from .config import (
    DEFAULT_START_DATE, BATCH_SIZE, REQUEST_DELAY,
    RETRY_ATTEMPTS, RETRY_DELAY, STORAGE_FORMATS,
    SOURCE_MIN_INTERVALS,
)
from .schemas import DataType, DataTypeMeta, DATA_TYPES, MARKET_DATA_TYPES
from .sources.base import BaseSource
from .sources.baostock import BaoStockSource
from .sources.akshare_src import AKShareSource
from .sources.yfinance_src import YFinanceSource
from .sources.easy_tdx import EasyTdxSource
from .sources.eastmoney import EastMoneySource
from .sources.tushare_src import TushareSource
from .storage.base import BaseStorage
from .storage.csv_store import CsvStorage
from .storage.sql_store import SqlStorage
from .updater import UpdateTracker


@dataclass
class UpdateResult:
    """单次同步任务的统计结果（上层据此判断成败与重试）。

    total / success / failed / skipped 是计数口径：
      total 为计划处理单元数（bulk 恒为 1，per_stock 为标的数）；
      skipped 表示「无需请求」（已是最新 / 无源可用 / 空数据）。
    errors 为 {标的或 "_all": 异常消息}，消息已截断至 200 字符。
    """

    data_type: str
    total: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    elapsed: float = 0.0

    @property
    def summary(self) -> str:
        """单行汇总字符串（写日志 / 进度回调用）。"""
        return (f"[{self.data_type}] total={self.total} "
                f"ok={self.success} fail={self.failed} "
                f"skip={self.skipped} time={self.elapsed:.1f}s")


@dataclass
class ProgressEvent:
    """进度事件（回调契约）。

    phase：progress=进行中 / complete=完成；message 为人类可读动作描述。
    """

    task: str
    current: int = 0
    total: int = 0
    message: str = ""
    phase: str = "progress"


# 进度回调签名：接收 ProgressEvent，无返回值
ProgressCallback = Callable[[ProgressEvent], None]


class DataManager:
    """多源数据同步编排器（详见模块 02 节）。

    生命周期：构造时注册全部可用源与存储；`update*` 触发同步；
    `get` 读取已落盘数据。**非线程安全**（熔断计数是普通 dict）。
    """

    # 源级熔断：连续失败次数上限
    _MAX_CONSECUTIVE_FAILURES = 5
    # 源级熔断：冷却时长（秒）
    _SOURCE_COOLDOWN = 300

    def __init__(self, storage_formats: list[str] | None = None,
                 data_dir: str | None = None):
        """构造编排器。

        Args:
            storage_formats: 存储后端列表（"csv" / "sql"），缺省取 config 常量。
            data_dir: 自定义数据根目录；**会就地改写 config 的全局路径常量**
                      （副作用，见模块 05 节）。
        """
        if storage_formats is None:
            storage_formats = STORAGE_FORMATS
        # 自定义数据目录：改写 config 模块级变量（影响同进程内所有 DataManager）
        if data_dir:
            from . import config
            config.DATA_DIR = __import__("pathlib").Path(data_dir)
            config.CSV_DIR = config.DATA_DIR / "csv"
            config.DB_DIR = config.DATA_DIR / "db"
            config.DB_PATH = config.DB_DIR / "stockx_legacy.db"
            config.UPDATE_META_PATH = config.DATA_DIR / "update_meta.json"

        self._sources: dict[str, BaseSource] = {}
        self._storages: list[BaseStorage] = []
        self._tracker = UpdateTracker()
        # 熔断状态：{源名: 连续失败次数} / {源名: 冷却截止时间戳}
        self._source_failures: dict[str, int] = {}
        self._source_disabled_until: dict[str, float] = {}

        self._register_sources()
        self._register_storages(storage_formats)

    def _register_sources(self):
        """注册全部数据源；**构造失败的源被静默忽略**（见模块 05 节）。"""
        for cls in [BaoStockSource, AKShareSource, YFinanceSource,
                    EasyTdxSource, EastMoneySource, TushareSource]:
            try:
                src = cls()
                self._sources[src.name] = src
            except Exception:
                # 缺依赖 / 缺 token 时静默跳过（无日志，排障困难）
                pass

    def _register_storages(self, formats: list[str]):
        """按配置注册存储后端；未知格式被忽略（不报错）。"""
        storage_map = {"csv": CsvStorage, "sql": SqlStorage}
        for fmt in formats:
            cls = storage_map.get(fmt)
            if cls:
                self._storages.append(cls())

    def _pick_source(self, data_type: DataType,
                     meta: DataTypeMeta) -> BaseSource | None:
        """按源优先级挑选第一个「支持该类型且未在冷却期」的源。

        **当前为死代码**：两个更新方法各自内联了同样的遍历逻辑（见模块 05 节）。
        """
        for pref in meta.source_preference:
            src = self._sources.get(pref)
            if src and src.supports(data_type) and self._is_source_available(src.name):
                return src
        return None

    def _is_source_available(self, src_name: str) -> bool:
        """源是否不在冷却期（当前时间早于冷却截止时间戳）。"""
        disabled_until = self._source_disabled_until.get(src_name, 0)
        return time.time() >= disabled_until

    def _mark_source_failure(self, src_name: str):
        """记一次源失败；达到阈值即进入冷却并清零计数。"""
        self._source_failures[src_name] = self._source_failures.get(src_name, 0) + 1
        if self._source_failures[src_name] >= self._MAX_CONSECUTIVE_FAILURES:
            self._source_disabled_until[src_name] = time.time() + self._SOURCE_COOLDOWN
            self._source_failures[src_name] = 0

    def _mark_source_success(self, src_name: str):
        """记一次源成功：清零失败计数并解除冷却。"""
        self._source_failures[src_name] = 0
        self._source_disabled_until.pop(src_name, None)

    def _notify(self, callback: ProgressCallback | None,
                task: str, current: int, total: int, message: str = "",
                phase: str = "progress"):
        """向回调推送一条进度事件；callback 为 None 时静默返回。"""
        if callback:
            callback(ProgressEvent(
                task=task, current=current, total=total,
                message=message, phase=phase,
            ))

    def _get_stock_codes(self, data_type: DataType,
                         meta: DataTypeMeta) -> list[str]:
        """从「列表表」反查该市场全部标的代码（去重 + 排序）。

        只有 per_stock 类型才需要；任一存储能提供非空列表即返回，
        全部为空则返回 []（上层据此报「请先同步 stock_list」）。
        """
        if not meta.per_stock:
            return []
        # 市场 → 对应列表数据类型
        list_type = {
            "A": DataType.A_STOCK_LIST,
            "H": DataType.H_STOCK_LIST,
            "U": DataType.U_STOCK_LIST,
        }.get(meta.market)
        if list_type is None:
            return []
        for storage in self._storages:
            list_meta = DATA_TYPES.get(list_type)
            if list_meta:
                df = storage.load(list_type, list_meta)
                if not df.empty and meta.code_column in df.columns:
                    return sorted(df[meta.code_column].astype(str).unique().tolist())
        return []

    def update(self, data_type: DataType,
               codes: list[str] | None = None,
               force: bool = False,
               callback: ProgressCallback | None = None) -> UpdateResult:
        """同步单个数据类型（对外主入口）。

        流程：查契约 → 分派到 bulk / per_stock 路径 → 计总耗时。
        per_stock 且未给 codes 时，自动从列表表反查。
        """
        meta = DATA_TYPES.get(data_type)
        # 未登记类型：直接返回错误结果（不抛异常）
        if meta is None:
            return UpdateResult(data_type=data_type.value, errors={"_": "unknown data type"})

        t0 = time.time()
        result = UpdateResult(data_type=data_type.value)

        if not meta.per_stock:
            # 全市场一次性拉取
            self._update_bulk_with_failover(data_type, meta, force, callback, result)
        else:
            # 逐只拉取：未指定清单则从列表表反查
            if codes is None:
                codes = self._get_stock_codes(data_type, meta)
            if not codes:
                return UpdateResult(data_type=data_type.value,
                                    errors={"_": "no stock codes available; update stock_list first"})
            self._update_per_stock_with_failover(data_type, meta, codes, force, callback, result)

        result.elapsed = time.time() - t0
        return result

    def _try_fetch(self, source: BaseSource, data_type: DataType,
                   **kwargs) -> pd.DataFrame | None:
        """单源取数 + 校验；任何失败（不可用 / 异常 / 空表 / 校验不过）返回 None。

        返回 None 即表示「该源本轮不可用」，由调用方记一次源失败并换下一个源。
        """
        if not source.is_available():
            return None
        try:
            df = source.fetch(data_type, **kwargs)
            # 双重门槛：非空 + 通过校验
            if df is not None and not df.empty:
                if self._validate_data(df, data_type):
                    return df
            return None
        except Exception as e:
            # 仅 debug 级日志：源失败属预期内的高频事件，不打 warning 避免刷屏
            import logging
            logging.getLogger(__name__).debug(
                f"{source.name} fetch {data_type.value} failed: {e}")
            return None

    def _validate_data(self, df: pd.DataFrame, data_type: DataType) -> bool:
        """数据有效性校验。

        **仅 A_CAPITAL_FLOW 有实质校验**（三个净流入列至少一列有数值），
        其它类型一律返回 True（见模块 05 节）。
        """
        if data_type == DataType.A_CAPITAL_FLOW:
            key_cols = ["main_net_inflow", "main_inflow", "main_outflow"]
            for col in key_cols:
                if col in df.columns:
                    non_null = df[col].notna().sum()
                    if non_null > 0:
                        try:
                            numeric_vals = pd.to_numeric(df[col], errors="coerce")
                            if numeric_vals.notna().sum() > 0:
                                return True
                        except Exception:
                            pass
            return False
        return True

    def _update_bulk_with_failover(self, data_type: DataType, meta: DataTypeMeta,
                                   force: bool,
                                   callback: ProgressCallback | None,
                                   result: UpdateResult):
        """全市场一次性拉取路径（per_stock=False）。

        与逐股路径的差异：total 恒为 1；水位键固定为 "_all"；
        熔断跳过的源会推送一条 "skipping" 进度事件。
        """
        result.total = 1
        self._notify(callback, data_type.value, 0, 1, "fetching...")

        try:
            # 增量：从「上次水位 + 1 天」开始拉；全量 / 财报类不带起始日
            kwargs = {}
            if meta.update_mode == "incremental" and not force:
                last = self._tracker.get_last_date(data_type, "_all")
                if last:
                    next_day = (datetime.strptime(last, "%Y-%m-%d")
                                + timedelta(days=1)).strftime("%Y-%m-%d")
                    kwargs["start_date"] = next_day

            df = None
            used_source = None
            # 按源优先级逐个尝试，首个成功即停（源选择逻辑的另一份内联实现）
            for pref in meta.source_preference:
                src = self._sources.get(pref)
                if not src or not src.supports(data_type):
                    continue
                if not self._is_source_available(src.name):
                    self._notify(callback, data_type.value, 0, 1,
                                 f"skipping {src.name} (cooldown)")
                    continue
                self._notify(callback, data_type.value, 0, 1,
                             f"trying {src.name}...")
                df = self._try_fetch(src, data_type, **kwargs)
                if df is not None and not df.empty:
                    used_source = src
                    self._mark_source_success(src.name)
                    break
                else:
                    self._mark_source_failure(src.name)

            # 全部源都失败：计一次 skipped（而非 failed），语义是「本轮无新数据」
            if df is None or df.empty:
                result.skipped = 1
                self._notify(callback, data_type.value, 1, 1, "no new data")
                return

            # 双存储并写（非原子，见模块 05 节）
            for storage in self._storages:
                storage.save(data_type, meta, df)

            # 取本次数据的最大日期作为新水位
            last_date = ""
            if meta.date_column and meta.date_column in df.columns:
                dates = pd.to_datetime(df[meta.date_column], errors="coerce")
                dates = dates.dropna()
                if not dates.empty:
                    last_date = str(dates.max().date())

            self._tracker.track(data_type, "_all", last_date,
                                used_source.name, len(df))
            result.success = 1
            self._notify(callback, data_type.value, 1, 1,
                         f"saved {len(df)} records via {used_source.name}")

        except Exception as e:
            # 整体失败（写盘异常 / 水位异常等）：记为 failed 并截断消息
            result.failed = 1
            result.errors["_all"] = str(e)[:200]
            self._notify(callback, data_type.value, 1, 1, f"error: {e}")

    def _update_per_stock_with_failover(self, data_type: DataType, meta: DataTypeMeta,
                                        codes: list[str], force: bool,
                                        callback: ProgressCallback | None,
                                        result: UpdateResult):
        """逐只标的拉取路径（per_stock=True）。

        每只股票独立 try/except：单只失败只记该股错误，不中断批次。
        **但异常路径下引用 `used_source` 存在未绑定风险**（见模块 05 节）。
        """
        result.total = len(codes)
        today = datetime.now().strftime("%Y-%m-%d")

        for i, code in enumerate(codes):
            self._notify(callback, data_type.value, i, len(codes),
                         f"updating {code}")

            try:
                start_date = DEFAULT_START_DATE
                # 增量：水位 + 1 天；若已超过今天则直接跳过（不发请求）
                if meta.update_mode == "incremental" and not force:
                    last = self._tracker.get_last_date(data_type, code)
                    if last:
                        next_day = (datetime.strptime(last, "%Y-%m-%d")
                                    + timedelta(days=1)).strftime("%Y-%m-%d")
                        if next_day > today:
                            result.skipped += 1
                            continue
                        start_date = next_day

                fetch_kwargs = {"code": code, "start_date": start_date,
                                "end_date": today}

                df = None
                used_source = None
                # 按源优先级逐个尝试（与 bulk 路径重复的源选择逻辑）
                for pref in meta.source_preference:
                    src = self._sources.get(pref)
                    if not src or not src.supports(data_type):
                        continue
                    if not self._is_source_available(src.name):
                        continue
                    df = self._try_fetch(src, data_type, **fetch_kwargs)
                    if df is not None and not df.empty:
                        used_source = src
                        self._mark_source_success(src.name)
                        break
                    else:
                        self._mark_source_failure(src.name)

                if df is None or df.empty:
                    result.skipped += 1
                    continue

                for storage in self._storages:
                    storage.save(data_type, meta, df, code=code)

                # 单只股票的水位：取本次数据的最大日期
                last_date = ""
                if meta.date_column and meta.date_column in df.columns:
                    dates = pd.to_datetime(df[meta.date_column], errors="coerce")
                    dates = dates.dropna()
                    if not dates.empty:
                        last_date = str(dates.max().date())

                self._tracker.track(data_type, code, last_date,
                                    used_source.name, len(df))
                result.success += 1

            except Exception as e:
                # 单只失败：只记该股错误，批次继续
                result.failed += 1
                result.errors[code] = str(e)[:200]

            # 限流：按实际使用的源取间隔；**取不到时回落到 akshare 的间隔**
            # 注意：异常路径下 used_source 可能未绑定（见模块 05 节）
            source_delay = SOURCE_MIN_INTERVALS.get(
                used_source.name if used_source else "akshare", REQUEST_DELAY)
            time.sleep(source_delay)

        self._notify(callback, data_type.value, len(codes), len(codes),
                     result.summary, phase="complete")

    def update_market(self, market: str,
                      callback: ProgressCallback | None = None) -> list[UpdateResult]:
        """按市场（A / H / U）同步该市场登记的全部数据类型，逐个串行执行。"""
        types = MARKET_DATA_TYPES.get(market, [])
        results = []
        for dt in types:
            r = self.update(dt, callback=callback)
            results.append(r)
        return results

    def update_all(self,
                   callback: ProgressCallback | None = None) -> list[UpdateResult]:
        """同步三个市场的全部数据类型（A → H → U，串行，耗时最长）。"""
        results = []
        for market in ["A", "H", "U"]:
            results.extend(self.update_market(market, callback=callback))
        return results

    def get(self, data_type: DataType, code: str = "",
            start: str = "", end: str = "") -> pd.DataFrame:
        """读取已落盘数据：**优先 SQL 存储**，无 SQL 时回退第一个存储。

        未登记的 type 返回空表（不抛异常）；无存储时也返回空表。
        """
        meta = DATA_TYPES.get(data_type)
        if meta is None:
            return pd.DataFrame()
        # 第一优先：SQL 存储（批量查询性能更好）
        for storage in self._storages:
            if storage.name == "sql":
                return storage.load(data_type, meta, code=code,
                                    start=start, end=end)
        # 回退：第一个存储（通常是 CSV）
        for storage in self._storages:
            return storage.load(data_type, meta, code=code,
                                start=start, end=end)
        return pd.DataFrame()

    def status(self, data_type: DataType | None = None) -> dict:
        """查询更新水位状态；不传 type 则返回全部类型的状态。"""
        return self._tracker.get_status(data_type)

    def source_info(self) -> dict[str, dict]:
        """返回各数据源的可用性与能力清单（供运维排查「源是否加载成功」）。"""
        info = {}
        for name, src in self._sources.items():
            info[name] = {
                "available": src.is_available(),
                "capabilities": [dt.value for dt in src.capabilities],
            }
        return info

    def storage_info(self) -> list[str]:
        """返回已启用的存储后端名（顺序即注册顺序）。"""
        return [s.name for s in self._storages]