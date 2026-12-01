"""analyzer/engine.py — 股票/基金分析引擎主入口（v3 架构 · 分析编排层）

【01 模块定位】
  层归属：v3 架构「分析域」顶层编排器（analyzer 包的门面）。
  上游依赖：data_manager（DataManager / DataType / DATA_TYPES）、
            analyzer.strategies.*（动量 / 价值 / 资金流 / 复合）、analyzer.screener。
  下游引用：根目录 stock_recommend_v2.py / top10_recommend.py 等脚本、
            reporter 层（消费 AnalysisResult.recommendations）。
  一句话原则：**引擎只做「取数 → 评分 → 过滤 → 汇总」的流水线编排，
  所有业务判定必须下沉到 strategy / screener，引擎里不写评分口径。**

  说明：v3 架构（data_manager + analyzer + portfolio + reporter）与
  M1–M8 分层重构（stockx/）**并行存在**，二者共用同一 DuckDB 库，
  但流程互不调用；本模块属于 v3 一侧。

【02 作用与目的】
  对一批股票代码执行完整分析链路：
    1. `_get_kline` / `_get_valuation` / `_get_capital_flow` / `_get_stock_info`
       / `_get_sectors` —— 逐个存储后端尝试取数（取到即用，取不到静默跳过）
    2. `CompositeStrategy.evaluate()` —— 多策略加权打分，产出 StrategyResult
    3. `Screener.run()` —— 对「看多」标的做二次筛选与排序
    4.（可选）`LLMStrategy` 参与打分 + `LLMReportGenerator` 产出个股点评与市场综述
  输出统一的 `AnalysisResult`（含推荐表 DataFrame、错误字典、耗时）。

【03 输入 / 输出】
  输入：
    codes: list[str] | None —— 形如 ["sh600519", "sz000858"]；None 时自动扫描
                               本地 CSV 目录发现全部代码（`_discover_local_codes`）
    callback: ProgressCallback = (code, index, total, stage) -> None —— 进度回调
  输出：
    AnalysisResult{date, total_analyzed, recommended, elapsed, recommendations, errors}
    recommendations 的列：code / name / score / signal / confidence / reason /
      sector_1..sector_5 / 资金流列 / 估值列 / 价格列（按可得性动态出现）

【04 关键口径】
  - 代码前缀：`sh` = 6 开头，`sz` = 0/3 开头，`bj` = 4/8 开头；
    存储层统一用**无前缀纯代码**（`_strip_code_prefix`），对外输出**带前缀**。
  - K 线最少 20 根才参与评分（`len(kline) < 20` 直接跳过）。
  - 估值缺失时**回退**用 K 线自带的 `pe_ttm/pb_mrq/ps_ttm/pct_chg` 列（tail(1)）。
  - 默认策略权重：momentum 0.40 / value 0.40 / capital_flow 0.20；
    启用 LLM 后再追加 `llm` 策略（权重 0.30）。
  - `min_score=30.0` / `min_confidence=0.3` 为引擎级门槛，透传给 CompositeStrategy。
  - 只有 `sr.is_bullish` 为真才进入推荐表（看空 / 中性一律丢弃）。
  - `total_analyzed` 统计的是**输入代码总数**，不是成功分析数（见 05 节）。

【05 限制与已知缺陷】
  - **多处 `except Exception: pass` 静默吞异常**：`_get_kline` / `_get_valuation` /
    `_get_capital_flow` / `_get_stock_info` / `_get_sectors` 全部如此 ——
    取数失败与「数据本来就没有」无法区分，排障必须逐存储后端手工打点。
  - **直穿私有成员**：通过 `self._dm._storages` 访问 DataManager 私有列表，
    与 data_manager 的内部实现强耦合（对方改字段名即崩）。
  - **`_compute_change_pcts` 是死代码**：定义了但全文无调用点。
    且其实现用 `first_idx + day` 取「第 N 个**行号**」，不是「第 N 个**交易日**」，
    遇到停牌缺行会错位；同时 `day` 是整数偏移而非按 `date` 匹配，语义脆弱。
  - **`_get_sectors` 无 code 过滤保护**：若板表缺 `code` 列则整表静默跳过，
    概念板块与行业板块的 code 语义若不同（一个是个股代码、一个是板块代码）会串味。
  - **`_generate_llm_reports` 只取前 20 条**（`rows[:20]` 硬编码魔数，PRM 20-40），
    且对每条标的**重新取一遍 K 线/估值/资金流**（run() 里已取过一次），
    等于全量重复 I/O，成本翻倍。
  - `_generate_llm_reports` 外层 `try/except Exception` 包住整个循环，
    个股失败只 warning 不中断（可接受），但最外层异常同样只 warning，
    LLM 报告「静默缺失」且 result 中无任何标记。
  - **无 point-in-time 守卫**：全部取「最新可得」数据，`run()` 的 `date` 仅用于
    结果标注，**不支持回测历史截面**（用最新数据回填历史会引入未来函数）。
  - `errors` 字典用 `"_"` 作为「无代码可用」的哨兵键，与真实代码键混用同一字典，
    消费方需特判。
  - 进度回调 `callback(code, i, total, "analyzing")` 只在开始时报，
    **无完成态回调**（"done"），UI 无法显示逐条完成。
  - `_discover_local_codes` 依赖 CSV 目录结构（`data_manager.config.CSV_DIR`），
    迁移到纯 DuckDB 后该分支会静默返回空列表。
  - 无并发：逐只串行取数，全市场分析耗时线性增长。

【06 维护指引】
  - 新增策略 → 在 `__init__` 的 else 分支加实例与权重，**不要**在 run() 内联打分。
  - 调整门槛（min_score / min_confidence）→ 属于口径变更，需记 docs/CHANGELOG.md。
  - 修死代码 `_compute_change_pcts` → 若启用，必须改为按 `date` 匹配而非行号偏移。
  - 若需回测能力 → 必须引入 as_of 参数并把所有 `_get_*` 改为带日期截断的查询。
  - 静默吞异常 → 建议至少 `logger.debug` 记录，否则线上无法定位取数断点。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import pandas as pd

from data_manager.core import DataManager
from data_manager.schemas import DataType, DATA_TYPES
from .strategies.base import BaseStrategy, StrategyResult
from .strategies.momentum import MomentumStrategy
from .strategies.value import ValueStrategy
from .strategies.capital_flow import CapitalFlowStrategy
from .strategies.composite import CompositeStrategy
from .screener import Screener

logger = logging.getLogger("stockx.engine")


@dataclass
class AnalysisResult:
    """单次引擎运行的结果载体（供 reporter / 脚本消费）。

    date: 结果标注日期（**仅标注，不代表数据截面日期**，见模块 05 节）
    total_analyzed: 输入代码总数（含失败与跳过项）
    recommended: 最终进入推荐表的条数
    recommendations: 推荐明细表（列按数据可得性动态出现）
    errors: {code: 异常字符串}；哨兵键 "_" 表示「无代码可用」
    """

    date: str
    total_analyzed: int = 0
    recommended: int = 0
    elapsed: float = 0.0
    recommendations: pd.DataFrame = field(default_factory=lambda: pd.DataFrame())
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        """一行摘要字符串，便于日志与 CLI 输出。"""
        return (f"[{self.date}] analyzed={self.total_analyzed} "
                f"recommended={self.recommended} time={self.elapsed:.1f}s")


ProgressCallback = Callable[[str, int, int, str], None]


class AnalysisEngine:
    """股票/基金分析引擎主入口 —— 协调「取数 → 因子 → 策略评分 → 信号 → 筛选排序」。

    使用示例:
        from data_manager import DataManager
        from analyzer import AnalysisEngine

        dm = DataManager()
        engine = AnalysisEngine(data_manager=dm)

        result = engine.run(codes=["sh600519", "sz000858"])
        print(result.summary)
        print(result.recommendations)

    设计约束（见模块 04/05 节）：
      - 引擎只编排，不实现评分口径（口径唯一实现于 strategies/）。
      - 策略可外部注入（`strategies` + `strategy_weights`），不注入则用默认三策略。
      - `data_manager` 可延迟初始化：构造时传 None 则首次 run() 时才建连接。
    """

    def __init__(self, data_manager: DataManager | None = None,
                 strategies: list[BaseStrategy] | None = None,
                 strategy_weights: dict[str, float] | None = None,
                 screener: Screener | None = None,
                 min_score: float = 30.0,
                 min_confidence: float = 0.3,
                 enable_llm: bool = False,
                 llm_client=None):
        """构造引擎。

        Args:
            data_manager: 数据管理器；None 表示延迟到首次 run() 再初始化。
            strategies: 自定义策略列表；None 时用「动量 + 价值 + 资金流」默认组合。
            strategy_weights: 策略权重字典；None / 空字典时默认组合用自己的默认权重。
            screener: 二次筛选器；None 时用 `Screener.default()`。
            min_score: 综合分门槛（透传 CompositeStrategy）。
            min_confidence: 置信度门槛（透传 CompositeStrategy）。
            enable_llm: 是否启用 LLM 增强（需 openai 可用且 client 可初始化）。
            llm_client: 外部注入的 LLM 客户端；None 时按 enable_llm 自行创建。
        """
        self._dm = data_manager
        # 标记是否已初始化：用于延迟构造 DataManager（见 _ensure_dm）
        self._dm_initialized = data_manager is not None
        self._screener = screener or Screener.default()
        self._min_score = min_score
        self._min_confidence = min_confidence
        self._enable_llm = enable_llm
        self._llm_client = llm_client

        if strategies:
            # 外部注入策略：权重缺省为空字典（由 CompositeStrategy 自行兜底）
            self._composite = CompositeStrategy(
                strategies=strategies,
                weights=strategy_weights or {},
                min_score=min_score,
                min_confidence=min_confidence,
            )
        else:
            # 默认三策略组合：动量 0.40 / 价值 0.40 / 资金流 0.20（口径见模块 04 节）
            momentum = MomentumStrategy()
            value = ValueStrategy()
            cap_flow = CapitalFlowStrategy()
            default_weights = {"momentum": 0.4, "value": 0.4, "capital_flow": 0.20}
            self._composite = CompositeStrategy(
                strategies=[momentum, value, cap_flow],
                weights=default_weights,
                min_score=min_score,
                min_confidence=min_confidence,
            )

        if enable_llm:
            # LLM 增强为可选链路：初始化失败会静默降级（见 _init_llm）
            self._init_llm()

    def _init_llm(self):
        """初始化 LLM 增强链路（失败即静默降级，不抛异常）。

        成功条件：openai 库可导入 + LLMClient 可用（is_available 为真）。
        失败处理：置 `_enable_llm = False` 并记 info 日志，主流程继续跑纯量化。
        """
        try:
            from llm.client import LLMClient
            from .llm_strategy import LLMStrategy, LLMReportGenerator
            if self._llm_client is None:
                self._llm_client = LLMClient()
            if self._llm_client.is_available:
                # LLM 策略以权重 0.3 追加进复合策略（与默认三策略并存）
                llm_strategy = LLMStrategy(client=self._llm_client)
                self._composite.add_strategy(llm_strategy, weight=0.3)
                self._llm_reporter = LLMReportGenerator(client=self._llm_client)
                logger.info(f"LLM增强已启用: provider={self._llm_client.provider}")
            else:
                # 客户端不可用（无 API Key / 无网络）：降级为纯量化
                self._enable_llm = False
                logger.info("LLM未配置, 跳过增强")
        except ImportError:
            # openai 未安装：降级为纯量化
            self._enable_llm = False
            logger.info("openai库未安装, LLM增强不可用")

    @staticmethod
    def _strip_code_prefix(code: str) -> str:
        """剥离市场前缀，得到存储层使用的纯数字代码（如 sh600519 → 600519）。"""
        for prefix in ("sh", "sz", "bj", "SH", "SZ", "BJ"):
            if code.startswith(prefix):
                return code[len(prefix):]
        return code

    @staticmethod
    def _add_code_prefix(code: str) -> str:
        """按首位数字推断市场并加前缀：6→sh，0/3→sz，4/8→bj。

        无法识别时**原样返回**（不猜测、不报错），由下游自行处理。
        """
        pure = AnalysisEngine._strip_code_prefix(code)
        if pure.startswith(("6",)):
            return f"sh{pure}"
        elif pure.startswith(("0", "3")):
            return f"sz{pure}"
        elif pure.startswith(("4", "8")):
            return f"bj{pure}"
        return code

    def _get_kline(self, code: str, days: int = 120) -> pd.DataFrame:
        """取日 K 线（默认最近 120 根）。

        逐个存储后端尝试，**取到第一个非空即返回**（短路）；
        全部失败或为空则返回空 DataFrame（调用方需自行判空）。
        异常被静默吞掉（见模块 05 节）。
        """
        pure = self._strip_code_prefix(code)
        meta = DATA_TYPES.get(DataType.A_DAILY_KLINE)
        if meta is None:
            return pd.DataFrame()
        for storage in self._dm._storages:
            try:
                df = storage.load(DataType.A_DAILY_KLINE, meta, code=pure)
                if not df.empty:
                    return df.tail(days)
            except Exception:
                # 单后端失败不影响后续后端尝试（静默吞异常，见模块 05 节）
                pass
        return pd.DataFrame()

    def _get_valuation(self, code: str) -> pd.DataFrame:
        """取最新一期估值（只保留最后一行 tail(1)）。

        与 _get_kline 同样的多后端短路策略；无数据返回空 DataFrame。
        """
        pure = self._strip_code_prefix(code)
        meta = DATA_TYPES.get(DataType.A_VALUATION)
        if meta is None:
            return pd.DataFrame()
        for storage in self._dm._storages:
            try:
                df = storage.load(DataType.A_VALUATION, meta, code=pure)
                if not df.empty:
                    return df.tail(1)
            except Exception:
                pass
        return pd.DataFrame()

    def _get_capital_flow(self, code: str, days: int = 10) -> pd.DataFrame:
        """取资金流（默认最近 10 个交易日）。

        与 _get_kline 同样的多后端短路策略；无数据返回空 DataFrame。
        """
        pure = self._strip_code_prefix(code)
        meta = DATA_TYPES.get(DataType.A_CAPITAL_FLOW)
        if meta is None:
            return pd.DataFrame()
        for storage in self._dm._storages:
            try:
                df = storage.load(DataType.A_CAPITAL_FLOW, meta, code=pure)
                if not df.empty:
                    return df.tail(days)
            except Exception:
                pass
        return pd.DataFrame()

    def _get_stock_info(self, code: str) -> dict[str, Any]:
        """取个股静态信息（名称 / 行业等），返回首行转成的字典。

        全表扫描后按 code_column 过滤（无索引，全市场调用时开销显著）。
        无匹配返回空字典。
        """
        pure = self._strip_code_prefix(code)
        meta = DATA_TYPES.get(DataType.A_STOCK_LIST)
        if meta is None:
            return {}
        for storage in self._dm._storages:
            try:
                df = storage.load(DataType.A_STOCK_LIST, meta)
                if not df.empty and meta.code_column in df.columns:
                    row = df[df[meta.code_column].astype(str) == str(pure)]
                    if not row.empty:
                        return row.iloc[0].to_dict()
            except Exception:
                pass
        return {}

    def _get_sectors(self, code: str) -> list[str]:
        """取个股所属行业板块 + 概念板块名称（去重前原样拼接）。

        行业与概念两类板块**分别**扫描；任一后端异常静默跳过。
        返回列表长度不设上限（调用方 run() 截取前 5 个）。
        """
        pure = self._strip_code_prefix(code)
        sectors = []
        for dt in (DataType.A_INDUSTRY_BOARD, DataType.A_CONCEPT_BOARD):
            meta = DATA_TYPES.get(dt)
            if meta is None:
                continue
            for storage in self._dm._storages:
                try:
                    df = storage.load(dt, meta)
                    if not df.empty and "code" in df.columns:
                        matches = df[df["code"].astype(str) == str(pure)]
                        if not matches.empty and "board_name" in matches.columns:
                            sectors.extend(matches["board_name"].tolist())
                except Exception:
                    pass
        return sectors

    def _compute_change_pcts(self, kline: pd.DataFrame,
                             first_date: str) -> dict[str, float | None]:
        """计算自 first_date 起 1/3/5/10/20/30 日涨跌幅。

        **当前为死代码（全文无调用点）**，且实现按行号偏移而非按交易日匹配，
        停牌缺行会错位（详见模块 05 节）。

        Args:
            kline: 含 date / close 列的日 K 线。
            first_date: 基准日期（字符串，按字典序比较）。

        Returns:
            {"change_pct_{n}d": pct or None}；基准价无效时返回空字典。
        """
        # 前置校验：缺列 / 空表直接返回空结果
        if kline.empty or "date" not in kline.columns or "close" not in kline.columns:
            return {}
        result = {}
        # 强制数值化：非数值转 NaN，避免字符串参与算术
        close = pd.to_numeric(kline["close"], errors="coerce")
        dates = kline["date"].astype(str)
        try:
            # 找到第一个 >= first_date 的行（字典序比较，要求日期为 YYYY-MM-DD）
            first_idx = dates[dates >= first_date].index[0]
            base_price = close.loc[first_idx]
        except (IndexError, KeyError):
            return result
        # 基准价异常（0 或 NaN）时不做除法，直接返回空
        if base_price == 0 or base_price != base_price:
            return result
        for day in (1, 3, 5, 10, 20, 30):
            # 注意：这里是「行号 + day」而非「交易日 + day」（见模块 05 节）
            target_idx = first_idx + day
            if target_idx in close.index:
                pct = (close.loc[target_idx] - base_price) / base_price * 100
                # NaN 结果统一落为 None，便于下游 JSON 序列化
                result[f"change_pct_{day}d"] = round(pct, 2) if pct == pct else None
            else:
                result[f"change_pct_{day}d"] = None
        return result

    def _discover_local_codes(self) -> list[str]:
        """扫描本地 CSV 目录下的 K 线文件名，推断全部可分析代码。

        codes 来源为文件名 stem（纯代码），输出补回市场前缀后按字典序排序。
        目录不存在时返回空列表（不报错）。
        """
        from data_manager.config import CSV_DIR
        kline_dir = CSV_DIR / DataType.A_DAILY_KLINE.value
        if not kline_dir.exists():
            return []
        codes = []
        for f in kline_dir.glob("*.csv"):
            code = f.stem
            codes.append(self._add_code_prefix(code))
        return sorted(codes)

    def _ensure_dm(self):
        """懒初始化 DataManager（仅当构造时未注入 data_manager）。"""
        if not self._dm_initialized:
            self._dm = DataManager()
            self._dm_initialized = True

    def run(self, codes: list[str] | None = None,
            callback: ProgressCallback | None = None) -> AnalysisResult:
        """执行一次完整分析（主入口）。

        Args:
            codes: 待分析代码列表；None 时自动扫描本地 CSV 目录发现代码。
            callback: 进度回调 (code, index, total, stage)；可选。

        Returns:
            AnalysisResult —— 推荐表、错误字典、耗时、计数。
            无任何代码可用时，errors["_"] 置为提示串并返回空结果。
        """
        self._ensure_dm()
        # date 仅作结果标注，不参与取数（无 point-in-time 能力，见模块 05 节）
        today = datetime.now().strftime("%Y-%m-%d")
        t0 = time.time()
        result = AnalysisResult(date=today)

        if codes is None:
            codes = self._discover_local_codes()

        # 无代码可用：用哨兵键 "_" 记录并提前返回
        if not codes:
            result.errors["_"] = "no stock codes available"
            result.elapsed = time.time() - t0
            return result

        rows = []
        total = len(codes)
        for i, code in enumerate(codes):
            if callback:
                callback(code, i, total, "analyzing")

            try:
                kline = self._get_kline(code)
                # K 线不足 20 根无法计算有效技术指标，直接跳过（不计入 errors）
                if kline.empty or len(kline) < 20:
                    continue

                valuation = self._get_valuation(code)
                if valuation.empty and not kline.empty:
                    # 估值表缺失时回退：用 K 线自带的估值列（尾行）
                    val_cols = [c for c in ("pe_ttm", "pb_mrq", "ps_ttm", "pct_chg") if c in kline.columns]
                    if val_cols:
                        valuation = kline[val_cols].tail(1)
                capital = self._get_capital_flow(code)

                # 复合策略打分（口径全部下沉在 strategies/，此处不做任何再判断）
                sr = self._composite.evaluate(code, kline, valuation, capital)
                # 非看多信号一律不入池（SSM 00-30：未过闸不参与排名）
                if not sr.is_bullish:
                    continue

                info = self._get_stock_info(code)
                sectors = self._get_sectors(code)
                name = info.get("name", code)

                row = {
                    "code": code, "name": name,
                    "score": sr.score, "signal": sr.signal,
                    "confidence": sr.confidence,
                    "reason": "; ".join(sr.reasons),
                }

                # 板块列最多保留 5 个（硬编码上限，见模块 05 节）
                for si, s in enumerate(sectors[:5], 1):
                    row[f"sector_{si}"] = s

                if not capital.empty:
                    # 资金流：只取最后一行，逐列容错转换（转换失败则跳过该列）
                    last_cap = capital.iloc[-1]
                    for col in ("main_net_inflow", "main_inflow", "main_outflow",
                                "small_net_inflow", "large_net_inflow"):
                        if col in last_cap.index:
                            try:
                                row[col] = float(last_cap[col])
                            except (ValueError, TypeError):
                                pass

                if not valuation.empty:
                    # 估值：只取最后一行，逐列容错转换
                    last_val = valuation.iloc[-1]
                    for col in ("pe_ttm", "pb_mrq", "ps_ttm"):
                        if col in last_val.index:
                            try:
                                row[col] = float(last_val[col])
                            except (ValueError, TypeError):
                                pass

                if not kline.empty:
                    # 价格：只取最后一根 K 线的 OHLC，逐列容错转换
                    last_k = kline.iloc[-1]
                    for col in ("open", "high", "low", "close"):
                        if col in last_k.index:
                            try:
                                row[f"{col}_price"] = float(last_k[col])
                            except (ValueError, TypeError):
                                pass

                rows.append(row)

            except Exception as e:
                # 单只标的失败不中断整批，异常串记录进 errors 供排查
                result.errors[code] = str(e)

        if rows:
            # 二次筛选：排序 / 截断 / 附加列（口径唯一实现于 screener）
            df = pd.DataFrame(rows)
            df = self._screener.run(df)
            result.recommendations = df
            result.recommended = len(df)

        # LLM 报告为可选后处理：仅在启用且 reporter 已成功初始化时执行
        if self._enable_llm and rows and hasattr(self, '_llm_reporter'):
            self._generate_llm_reports(result, rows)

        result.total_analyzed = total
        result.elapsed = time.time() - t0
        return result

    def _generate_llm_reports(self, result: AnalysisResult, rows: list[dict]):
        """为推荐标的生成 LLM 个股点评 + 市场综述（全链路静默降级）。

        注意：
          - 只处理前 20 条（`rows[:20]`，硬编码上限，见模块 05 节）。
          - 每条标的会**重新取一遍** K 线/估值/资金流（重复 I/O，见模块 05 节）。
          - 任何异常只记 warning，不写回 result，也不中断主流程。
        """
        try:
            from .llm_strategy import LLMStrategy
            logger.info("生成LLM分析报告...")
            # 只取前 20 条：控制 LLM 调用成本（魔数，PRM 20-40）
            recs_for_review = rows[:20]
            for row in recs_for_review:
                code = row.get("code", "")
                name = row.get("name", code)
                try:
                    # 重复取数：run() 阶段已取过，此处为 LLM 上下文重新拉一遍
                    kline = self._get_kline(code)
                    valuation = self._get_valuation(code)
                    capital = self._get_capital_flow(code)
                    # 复用 LLMStrategy 的摘要提取器，保证 prompt 口径一致
                    kline_s = LLMStrategy._extract_kline_summary(kline)
                    val_s = LLMStrategy._extract_valuation_summary(valuation)
                    cap_s = LLMStrategy._extract_capital_summary(capital)
                    sectors = [row.get(f"sector_{i}", "") for i in range(1, 6)]
                    sectors = [s for s in sectors if s]
                    self._llm_reporter.analyze_stock(
                        code=code, name=name,
                        score=row.get("score", 0),
                        signal=row.get("signal", "neutral"),
                        confidence=row.get("confidence", 0),
                        reasons=row.get("reason", "").split("; "),
                        kline_summary=kline_s,
                        valuation_summary=val_s,
                        capital_summary=cap_s,
                        sectors=sectors,
                    )
                except Exception as e:
                    # 个股失败不中断（继续下一条）
                    logger.warning(f"LLM分析 {code} 失败: {e}")
            try:
                # 市场综述：基于推荐表整体生成
                self._llm_reporter.generate_market_review(
                    recommendations=rows,
                )
            except Exception as e:
                logger.warning(f"LLM市场综述失败: {e}")
            logger.info("LLM分析报告生成完成")
        except Exception as e:
            # 最外层兜底：LLM 链路整体失败不得影响已算好的量化结果
            logger.warning(f"LLM报告生成异常: {e}")