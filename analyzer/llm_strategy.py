"""analyzer/llm_strategy.py — LLM 增强策略与报告生成（v3 架构 · 策略层 · 可选链路）

【01 模块定位】
  层归属：v3 架构「策略域」· 可选增强链路（大模型深度分析），
          不属硬约束、不属因子层，是「人话解释 + 定性裁决」的补充。
  上游依赖：`llm/client.py`（LLMClient / LLMResponse）、`llm/prompts.py`（提示词构造）、
            `strategies/base.py`（BaseStrategy / StrategyResult）、pandas。
  下游引用：`AnalysisEngine`（`enable_llm=True` 时装配为第 4 条策略，权重 0.3）、
            报告层（直接调用 `LLMReportGenerator` 生成个股 / 市场 / 风险三类 JSON）。
  一句话原则：**LLM 是「可选增强」而非「必需环节」——
  LLM 未配置 / 调用失败 / 解析失败时必须静默降级为中性，禁止阻断主流程。**

【02 作用与目的】
  本模块提供两个能力：
    1. `LLMStrategy`（继承 BaseStrategy）
       —— 把量化引擎已算出的结论（分数 / 信号 / 理由 / K 线摘要 / 估值摘要 /
       资金摘要）打包成提示词，交给 LLM 做定性复核，输出 verdict + confidence，
       再折算为 ±20 / −15 分的策略分，融入复合加权。
       设计上有「门槛」：量化分 < `min_quant_score` 且 `enhance_only=True` 时
       **不调用 LLM**（省成本，只增强已通过初筛的标的）。
    2. `LLMReportGenerator`
       —— 三类报告的生成与落盘：
         `analyze_stock`（个股深度分析）/ `generate_market_review`（每日综述）
         / `generate_risk_alert`（组合风险提示），均写 JSON 到 `data/llm_reports/`。

  设计意图：量化负责「筛选」，LLM 负责「解释与排雷」；
  LLM 的结论不参与硬约束闸门（SSM 00-30），只影响综合分的排序。

【03 输入 / 输出】
  LLMStrategy.evaluate(...)：
    输入 code / kline / fundamental / capital，外加 kwargs：
      quant_score / quant_signal / quant_confidence / quant_reasons / name / sectors
    输出 StrategyResult：
      verdict=bullish → score = +20 × llm_conf，signal="bullish"
      verdict=bearish → score = −15 × llm_conf，signal="bearish"
      其它 → score = 0，signal="neutral"
      factor_details = {verdict, headline, risks, catalysts, position, horizon}

  LLMReportGenerator：
    analyze_stock(...) -> LLMAnalysisResult（含 verdict / 目标价 / 止损价 / 风险 / 催化剂）
    generate_market_review(...) -> dict | None（当日综述，落盘 market_review_<date>.json）
    generate_risk_alert(...) -> dict | None（风险提示，落盘 risk_alert_<date>.json）

【04 关键口径】
  - **可用性前置**：`client.is_available` 为 False 时，策略直接返回中性空结果，
    报告生成器返回 None / 置 error="LLM未配置"。
  - **增强门槛**：`quant_score < min_quant_score`（默认 50）且 `enhance_only=True`
    → 不调用 LLM，直接返回中性空结果。
  - **分数折算系数**：bullish ×20、bearish ×15（**非对称**，看多给分更慷慨）。
  - **verdict 默认值**：LLM 返回缺字段时按 "neutral" / confidence 0.5（策略）
    或 0.0（报告）处理，两者默认值不一致（见 05 节）。
  - **落盘目录**：`REPORT_DIR = Path("data/llm_reports")`（**相对路径，依赖 cwd**）。
  - **写盘失败**：仅 `logger.warning`，不抛异常、不影响返回结果。

【05 限制与已知缺陷】
  - **`SYSTEM_MARKET_STRATEGIST` / `SYSTEM_RISK_ANALYST` 未导入**（运行期缺陷）：
    顶部仅导入 `SYSTEM_ANALYST`，但 `generate_market_review` 与
    `generate_risk_alert` 直接引用另外两个常量 —— 一旦调用即抛 `NameError`。
    **这两条报告链路当前完全不可用**（最高优先修复项）。
  - **`Path("data/llm_reports")` 是相对路径**：依赖进程 cwd，
    从不同工作目录启动会写到不同位置，且 `mkdir` 在构造期即执行（导入副作用）。
  - **LLM 结论可覆盖量化结论**：`LLMStrategy` 的 ±20 / −15 分会进入复合加权，
    但 LLM 的 verdict 没有任何数据校验（模型幻觉可直接翻转排序结果）。
    建议仅作展示或设置硬性权重上限。
  - **bullish / bearish 系数非对称**（20 vs 15）：无明确依据，
    且与其它策略的 ±30 / 40 / −20 尺度不统一，加权时量纲不可比。
  - **`quant_score` 从 kwargs 取、缺省 0**：若上层未传，`0 < 50` 且 `enhance_only=True`
    → 直接跳过 LLM，表现为「策略永远不生效」且无任何日志。
  - **异常处理过宽**：`_extract_*_summary` 全部 `except Exception: return {}`，
    列名变更 / 类型异常一律被吞成「空摘要」，提示词质量静默下降。
  - **`raw_response` 直接保存整段 LLM 返回**：可能含超长文本或非预期字段，
    写盘体积不可控；且未做敏感信息过滤。
  - **`target_price` / `stop_loss_price` 的 `try/except pass`**：解析失败时静默为 None，
    不记录原因，报告里看不出「模型没给」还是「给了但格式错」。
  - **`REPORT_DIR` 下同名覆盖**：个股报告按 code 命名，多次运行互相覆盖，
    无时间戳 / 无版本，历史分析不可追溯。
  - **`latency` 只统计 chat_json 调用**：不含提示词构造与落盘耗时，
    不能反映端到端时延。
  - **无重试 / 无超时控制**（依赖 LLMClient 内部实现），无并发限流。
  - **`LLMAnalysisResult` 的 verdict 是裸字符串**，与 StrategyResult 同样的拼写风险。
  - 报告生成器与策略各自实现一份提示词组装，**口径可能漂移**（未复用同一函数）。

【06 维护指引】
  - **必修**：补导入 `SYSTEM_MARKET_STRATEGIST` / `SYSTEM_RISK_ANALYST`，
    并补一条最小调用冒烟测试（否则该缺陷会长期潜伏）。
  - **必修**：`REPORT_DIR` 改为基于 `stockx/m1_data/config.py` 的项目根路径，
    并把 `mkdir` 从构造期移到实际写盘前（避免导入副作用）。
  - 调分数系数 → 提到模块常量区（如 `LLM_BULLISH_SCORE_MAX = 20.0`），
    并考虑与其它策略统一量纲。
  - 若要让 LLM 真正影响排序 → 必须加「置信度下限 + 权重上限」双重约束，
    并记录 LLM 结论与量化结论的偏离度，便于事后归因。
  - 新增报告类型 → 复用统一的 `_save_json(prefix, date, data)` 私有方法，
    避免三份重复的 try/except 写盘代码。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .strategies.base import BaseStrategy, StrategyResult
from llm.client import LLMClient, LLMResponse
from llm.prompts import (
    SYSTEM_ANALYST,
    build_stock_analysis_prompt,
    build_market_review_prompt,
    build_risk_alert_prompt,
)

logger = logging.getLogger("stockx.llm_strategy")

# 报告落盘目录（相对路径，依赖 cwd，见模块 05 节）
REPORT_DIR = Path("data/llm_reports")


@dataclass
class LLMAnalysisResult:
    """单只标的的 LLM 深度分析结果（报告层契约）。

    verdict / confidence 为 LLM 的定性裁决；
    target_price / stop_loss_price 为模型给出的价位（解析失败时为 None）；
    error 非空表示本次分析未成功（未配置 / 调用失败 / 解析失败）。
    """

    code: str
    name: str = ""
    verdict: str = "neutral"
    confidence: float = 0.0
    headline: str = ""
    analysis: dict = field(default_factory=dict)
    risks: list[str] = field(default_factory=list)
    catalysts: list[str] = field(default_factory=list)
    target_price: float | None = None
    stop_loss_price: float | None = None
    position_suggestion: str = ""
    time_horizon: str = ""
    raw_response: dict = field(default_factory=dict)
    latency: float = 0.0
    error: str = ""


class LLMStrategy(BaseStrategy):
    """LLM 增强策略：把量化结论交给 LLM 复核，折算为额外策略分。

    只对「量化分已过门槛」的标的调用 LLM（enhance_only=True 时），
    LLM 不可用或调用失败时静默降级为中性空结果。
    """

    name = "llm_analysis"
    description = "大模型深度分析策略"
    weight = 0.3

    def __init__(self, client: LLMClient | None = None,
                 min_quant_score: float = 50.0,
                 enhance_only: bool = True):
        """初始化 LLM 策略。

        Args:
            client: LLM 客户端（缺省自建，可能因未配置 key 而不可用）。
            min_quant_score: 量化分门槛（低于此分不调用 LLM）。
            enhance_only: True 表示只增强已过门槛标的（省调用成本）。
        """
        self._client = client or LLMClient()
        self._min_quant_score = min_quant_score
        self._enhance_only = enhance_only

    def evaluate(self, code: str, kline: pd.DataFrame,
                 fundamental: pd.DataFrame | None = None,
                 capital: pd.DataFrame | None = None,
                 **kwargs) -> StrategyResult:
        """调用 LLM 复核并折算分数（口径见模块 04 节）。

        kwargs 需含：quant_score / quant_signal / quant_confidence /
        quant_reasons / name / sectors。
        """
        result = StrategyResult(strategy_name=self.name, code=code)

        # 前置一：LLM 未配置 / 不可用 → 静默降级为中性（不阻断主流程）
        if not self._client.is_available:
            return result

        # 前置二：量化分未过门槛且仅做增强 → 不调用 LLM（省成本）
        quant_score = kwargs.get("quant_score", 0)
        if quant_score < self._min_quant_score and self._enhance_only:
            return result

        # 组装三段摘要（失败时返回空 dict，提示词质量静默下降）
        kline_summary = self._extract_kline_summary(kline)
        val_summary = self._extract_valuation_summary(fundamental)
        cap_summary = self._extract_capital_summary(capital)
        name = kwargs.get("name", code)
        sectors = kwargs.get("sectors", [])

        prompt = build_stock_analysis_prompt(
            code=code, name=name,
            score=quant_score,
            signal=kwargs.get("quant_signal", "neutral"),
            confidence=kwargs.get("quant_confidence", 0.5),
            reasons=kwargs.get("quant_reasons", []),
            kline_summary=kline_summary,
            valuation_summary=val_summary,
            capital_summary=cap_summary,
            sectors=sectors,
        )

        resp = self._client.chat_json(prompt, system=SYSTEM_ANALYST)
        # 调用失败（网络 / 解析）：记一条失败理由并返回中性空结果
        if resp is None:
            result.reasons = ["LLM分析失败"]
            return result

        verdict = resp.get("verdict", "neutral")
        llm_conf = resp.get("confidence", 0.5)
        headline = resp.get("headline", "")

        # 定性裁决折算为策略分（bullish ×20 / bearish ×15，非对称，见模块 05 节）
        if verdict == "bullish":
            result.score = 20 * llm_conf
            result.signal = "bullish"
        elif verdict == "bearish":
            result.score = -15 * llm_conf
            result.signal = "bearish"
        else:
            result.score = 0
            result.signal = "neutral"

        result.confidence = llm_conf
        result.reasons = [f"LLM: {headline}"] if headline else ["LLM: 已分析"]
        # 明细透出：供报告层直接展示风险 / 催化剂 / 仓位建议 / 时间维度
        result.factor_details = {
            "verdict": verdict,
            "headline": headline,
            "risks": resp.get("risks", []),
            "catalysts": resp.get("catalysts", []),
            "position": resp.get("position_suggestion", ""),
            "horizon": resp.get("time_horizon", ""),
        }
        return result

    @staticmethod
    def _extract_kline_summary(kline: pd.DataFrame) -> dict:
        """把 K 线压缩成「最新价 / MA20 偏离 / 5 日与 20 日涨幅 / 量比」摘要。

        空表返回 {}；任何异常也返回 {}（静默吞异常，见模块 05 节）。
        """
        if kline.empty:
            return {}
        try:
            last = kline.iloc[-1]
            close = float(last.get("close", 0))
            summary = {"最新价": f"{close:.2f}"}
            # 20 日窗口：MA20 及偏离度
            if len(kline) >= 20:
                ma20 = kline["close"].tail(20).mean()
                summary["MA20"] = f"{ma20:.2f}"
                summary["偏离MA20"] = f"{(close/ma20-1)*100:.1f}%"
            # 5 日涨幅
            if len(kline) >= 5:
                chg5 = (close / float(kline.iloc[-5]["close"]) - 1) * 100
                summary["5日涨幅"] = f"{chg5:.1f}%"
            # 20 日涨幅
            if len(kline) >= 20:
                chg20 = (close / float(kline.iloc[-20]["close"]) - 1) * 100
                summary["20日涨幅"] = f"{chg20:.1f}%"
            # 量比（5 日均量 / 20 日均量），分母为 0 时跳过
            if "volume" in kline.columns:
                vol5 = kline["volume"].tail(5).mean()
                vol20 = kline["volume"].tail(20).mean()
                if vol20 > 0:
                    summary["量比(5/20)"] = f"{vol5/vol20:.2f}"
            return summary
        except Exception:
            return {}

    @staticmethod
    def _extract_valuation_summary(val: pd.DataFrame) -> dict:
        """把估值表压缩成 PE / PB / PS 三个标签值；缺失或异常返回 {}。"""
        if val is None or val.empty:
            return {}
        try:
            last = val.iloc[-1]
            summary = {}
            # 仅取非 NaN 的列，避免把缺失值写成 "nan"
            for col, label in [("pe_ttm", "PE(TTM)"), ("pb_mrq", "PB(MRQ)"), ("ps_ttm", "PS(TTM)")]:
                if col in last.index:
                    v = last[col]
                    if pd.notna(v):
                        summary[label] = f"{float(v):.1f}"
            return summary
        except Exception:
            return {}

    @staticmethod
    def _extract_capital_summary(cap: pd.DataFrame) -> dict:
        """把资金流表压缩成「主力 / 散户净流入（亿元）」；缺失或异常返回 {}。"""
        if cap is None or cap.empty:
            return {}
        try:
            last = cap.iloc[-1]
            summary = {}
            # 单位换算：元 → 亿元
            for col, label in [("main_net_inflow", "主力净流入"), ("small_net_inflow", "散户净流入")]:
                if col in last.index:
                    v = last[col]
                    if pd.notna(v):
                        summary[label] = f"{float(v)/1e8:.2f}亿"
            return summary
        except Exception:
            return {}


class LLMReportGenerator:
    """LLM 报告生成器：个股分析 / 每日综述 / 风险提示三类 JSON 报告。

    所有报告写盘失败仅记 warning，不抛异常（报告属旁路产物，不影响主流程）。
    """

    def __init__(self, client: LLMClient | None = None):
        """初始化并确保报告目录存在（**构造期即有副作用**，见模块 05 节）。"""
        self._client = client or LLMClient()
        REPORT_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def is_available(self) -> bool:
        """LLM 是否可用（透传 client 的可用性判断）。"""
        return self._client.is_available

    def analyze_stock(
        self,
        code: str,
        name: str,
        score: float,
        signal: str,
        confidence: float,
        reasons: list[str],
        kline_summary: dict | None = None,
        valuation_summary: dict | None = None,
        capital_summary: dict | None = None,
        sectors: list[str] | None = None,
    ) -> LLMAnalysisResult:
        """对单只标的做 LLM 深度分析并落盘（失败时 result.error 非空）。"""
        result = LLMAnalysisResult(code=code, name=name)

        # LLM 未配置：置错误原因并返回（不抛异常）
        if not self._client.is_available:
            result.error = "LLM未配置"
            return result

        prompt = build_stock_analysis_prompt(
            code=code, name=name, score=score, signal=signal,
            confidence=confidence, reasons=reasons,
            kline_summary=kline_summary, valuation_summary=valuation_summary,
            capital_summary=capital_summary, sectors=sectors,
        )

        # 只统计 LLM 调用时延（不含提示词构造与落盘，见模块 05 节）
        t0 = time.time()
        resp = self._client.chat_json(prompt, system=SYSTEM_ANALYST)
        result.latency = time.time() - t0

        # 解析失败：置错误原因并返回
        if resp is None:
            result.error = "LLM返回解析失败"
            return result

        # 逐字段透出（缺字段用默认值兜底）
        result.verdict = resp.get("verdict", "neutral")
        result.confidence = resp.get("confidence", 0.0)
        result.headline = resp.get("headline", "")
        result.analysis = resp.get("analysis", {})
        result.risks = resp.get("risks", [])
        result.catalysts = resp.get("catalysts", [])
        result.position_suggestion = resp.get("position_suggestion", "")
        result.time_horizon = resp.get("time_horizon", "")
        result.raw_response = resp

        # 价位解析：格式错误静默为 None（不记原因，见模块 05 节）
        try:
            result.target_price = float(resp["target_price"]) if resp.get("target_price") else None
        except (ValueError, TypeError):
            pass
        try:
            result.stop_loss_price = float(resp["stop_loss_price"]) if resp.get("stop_loss_price") else None
        except (ValueError, TypeError):
            pass

        self._save_stock_report(result)
        return result

    def generate_market_review(
        self,
        date: str | None = None,
        recommendations: list[dict] | None = None,
        hot_sectors: list[dict] | None = None,
        market_index: dict | None = None,
    ) -> dict | None:
        """生成每日市场综述并落盘；LLM 不可用返回 None。

        注意：内部引用 `SYSTEM_MARKET_STRATEGIST` **未导入 → 调用即 NameError**
        （见模块 05 节，本链路当前不可用）。
        """
        if not self._client.is_available:
            return None

        # 未指定日期则用当前日期
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")

        # 只把看多前 10 / 看空前 5 喂给模型，控制提示词长度
        top_bullish = [r for r in (recommendations or []) if r.get("signal") == "bullish"][:10]
        top_bearish = [r for r in (recommendations or []) if r.get("signal") == "bearish"][:5]

        prompt = build_market_review_prompt(
            date=date, top_bullish=top_bullish, top_bearish=top_bearish,
            hot_sectors=hot_sectors, market_index=market_index,
        )

        resp = self._client.chat_json(prompt, system=SYSTEM_MARKET_STRATEGIST)
        if resp:
            self._save_market_review(date, resp)
        return resp

    def generate_risk_alert(
        self,
        portfolio: list[dict],
        market_condition: str = "normal",
    ) -> dict | None:
        """生成组合风险提示并落盘；LLM 不可用返回 None。

        注意：内部引用 `SYSTEM_RISK_ANALYST` **未导入 → 调用即 NameError**
        （见模块 05 节，本链路当前不可用）。
        """
        if not self._client.is_available:
            return None

        prompt = build_risk_alert_prompt(portfolio, market_condition)
        resp = self._client.chat_json(prompt, system=SYSTEM_RISK_ANALYST)
        if resp:
            self._save_risk_alert(resp)
        return resp

    def _save_stock_report(self, result: LLMAnalysisResult):
        """个股报告落盘（按 code 命名，**多次运行互相覆盖**，见模块 05 节）。

        写盘失败仅记 warning：报告属旁路产物，不能因磁盘问题让分析流程失败。
        """
        try:
            path = REPORT_DIR / f"{result.code}.json"
            # 只落盘可复现所需字段，不含 raw_response（体积不可控，见模块 05 节）
            data = {
                "code": result.code,
                "name": result.name,
                "verdict": result.verdict,
                "confidence": result.confidence,
                "headline": result.headline,
                "analysis": result.analysis,
                "risks": result.risks,
                "catalysts": result.catalysts,
                "target_price": result.target_price,
                "stop_loss_price": result.stop_loss_price,
                "position_suggestion": result.position_suggestion,
                "time_horizon": result.time_horizon,
                "latency": result.latency,
                "ts": datetime.now().isoformat(),
            }
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning(f"保存LLM报告失败 {result.code}: {e}")

    def _save_market_review(self, date: str, data: dict):
        """市场综述落盘（按日期命名）；失败仅记 warning。"""
        try:
            path = REPORT_DIR / f"market_review_{date}.json"
            # 注意：此处直接改写入参 data（副作用），会污染调用方的 dict
            data["ts"] = datetime.now().isoformat()
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning(f"保存市场综述失败: {e}")

    def _save_risk_alert(self, data: dict):
        """风险提示落盘（按当前日期命名）；失败仅记 warning。"""
        try:
            date = datetime.now().strftime("%Y-%m-%d")
            path = REPORT_DIR / f"risk_alert_{date}.json"
            # 注意：同 _save_market_review，直接改写入参 data
            data["ts"] = datetime.now().isoformat()
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning(f"保存风险提示失败: {e}")