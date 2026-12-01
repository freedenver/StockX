"""portfolio/manager.py — 推荐组合主管理器（PortfolioManager）

【01 模块定位】
  层归属：v3 架构「输出域」· 组合（Portfolio）子层的编排入口。
  上游依赖：`data_manager.config.DATA_DIR`（落盘根目录）、
           `analyzer.engine.AnalysisEngine`（选股引擎）、
           `analyzer.screener.Screener`（**已 import 但未使用**，见 05 节）、
           `portfolio/active.py` / `portfolio/history.py` / `portfolio/models.py`。
  下游引用：`portfolio/__init__.py` 对外暴露、各日更脚本 / CLI 入口。
  一句话原则：**本模块只做编排，不做判定** —— 选股逻辑在 `analyzer`，
  组合状态维护在 `ActivePortfolio` / `HistoryPortfolio`，这里负责串起来。

【02 作用与目的】
  把「引擎选股 → 转成 Recommendation → 更新活跃表 → 追加历史表 → 返回结果」
  这条日更流水线封装成一个方法 `run_daily()`。

  日更四步（与模块 04 节口径对应）：
    1. `AnalysisEngine.run()` 产出 `recommendations` DataFrame；
    2. `_df_to_recommendations()` 把 DataFrame 逐行转成 `Recommendation` 对象
       （含板块拆分、资金分析文案生成、数值安全转换）；
    3. `ActivePortfolio.update()` 维护活跃表（增量更新 / 新增 / 淘汰）；
    4. `HistoryPortfolio.append()` 追加历史流水。

  设计要点：
    - **结果字典化**：`run_daily()` 返回 dict（`date` / `today_new` /
      `today_updated` / `active_df` / `analysis_result` / `recommendations`），
      便于上层按需取用而不必理解内部结构；
    - **新旧分类在调用前算**：先读旧表算 `new_codes` / `updated_codes`，
      再调 `update()`，避免「更新后无法区分新增与更新」；
    - **空推荐短路**：引擎无推荐时提前返回，不写盘、不追加历史；
    - **数值安全转换**：`_to_float()` 统一把 `nan` / `None` / `""` 归一为 `None`。

【03 输入 / 输出】
  `PortfolioManager(engine=None, active_path=None, history_path=None)`
    - `engine` 为 None 时自建 `AnalysisEngine(data_manager=None)`（**未注入数据管理器**，见 05 节）
    - 两个路径为 None 时用模块常量 `ACTIVE_PATH` / `HISTORY_PATH`
  `run_daily(codes=None, callback=None) -> dict[str, Any]`
  `get_active() -> DataFrame`、`get_history(date=None) -> DataFrame`

【04 关键口径】
  - **`today` 唯一来源**：`datetime.now().strftime("%Y-%m-%d")`，
    与 `ActivePortfolio` / `HistoryPortfolio` 的默认 `today` 完全一致；
  - **`today_new` / `today_updated` 的判定基准**：以**运行前**活跃表为准，
    `new = today_codes - existing_codes`、`updated = today_codes & existing_codes`；
  - **`existing_codes` 取字符串形态**：`astype(str)`，
    防止 CSV 读回的 code 被 pandas 推断为数值后与 `rec.code`（str）不匹配；
  - **板块拆分口径**：`sector_1..sector_5` 逐列取，过滤 `None` / `"nan"` / `""`
    三种空值形态（CSV 读回 `NaN` 会变成字符串 `"nan"`）；
  - **资金分析文案**（`_build_capital_analysis`）：
    主力净额以「万」为单位取整（`abs(main_net)/1e4:.0f`），
    再叠加「大单 + 小单」四种组合定性：吸筹 / 出逃 / 一致流入 / 一致流出；
  - **`_to_float` 的白名单**：`None` / `"nan"` / `"None"` / `""` 视为缺失返回 None，
    其余 `float(val)`，转换失败返回 None（**不抛异常**）。

【05 限制与已知缺陷】
  - **`Screener` 被 import 但从未使用**（冗余依赖，且会连带加载筛选项链）。
  - **`AnalysisEngine(data_manager=None)` 的默认构造可能不完整**：
    引擎需要数据管理器才能取数，传 `None` 是否能跑取决于引擎内部兜底逻辑；
    若内部也懒建，则**每次实例化都会重复建连**；若不兜底则**必然失败**。
  - **`_build_capital_analysis` 的第四分支是死逻辑**：
    ```python
    elif large is not None and small is not None:
        parts.append("资金一致流出")
    ```
    该分支进入时 `large > 0 and small < 0`、`large < 0 and small > 0`、
    `large > 0 and small > 0` 都已排除，**只剩 `large <= 0 且 small <= 0`**；
    但 `large == 0` / `small == 0` 的「零流入」也会被误判成「一致流出」。
    且 `elif` 条件与前面的 `if large is not None and small is not None:` 完全重复，
    属冗余判断。
  - **`run_daily` 未处理 `analysis_result.recommendations` 缺列**：
    若引擎输出缺 `code` / `score` 等列，`row.get(...)` 返回 None，
    `float(None or 0)` 对 `score` 恰好安全（`None or 0 → 0`），
    但 `code` 会变成字符串 `"None"`，**污染活跃表主键**。
  - **`run_daily` 未做 fail-closed 校验**：不检查推荐是否通过了硬约束闸门
    （SSM 00-30 / 10-30 要求最终组合必须 `assert_no_violation()`），
    本层**完全信任引擎输出**，是硬约束的最后一道缺口。
  - **`run_daily` 无异常兜底**：`ActivePortfolio.update` 若因 CSV 损坏
    / 日期格式异常抛错，整个日更流程中断，且**历史表可能已写入一半**。
  - **`callback` 参数透传但无契约**：`AnalysisEngine.run(callback=...)` 的
    回调签名未在本模块约束，传错会由引擎侧抛错。
  - **`get_history(date=None)` 语义分叉**：有 date 走 `get_by_date`（过滤），
    无 date 走 `load()`（整表），返回行数与列都不同，调用方需自行判断。
  - **模块级路径常量在 import 时求值**：`DATA_DIR / "portfolio"` 固定，
    无法通过环境变量切换数据目录（除非改 `data_manager.config`）。
  - **日志用 f-string 而非惰性格式化**：`logger.info(f"...")` 在 DEBUG 关闭时
    仍会构造字符串（性能小损耗，且 `logger.info` 级别固定，无级别可调）。

【06 维护指引】
  - **必修**：`run_daily` 在调用 `update()` 前对 `recs` 做硬约束终检
    （复用 `assert_no_violation()`），否则 SSM 10-30 在本链路失效。
  - **必修**：删除未使用的 `Screener` import。
  - **必修**：`_build_capital_analysis` 的第四分支改为 `large <= 0 and small <= 0`
    且区分「零流入」与「一致流出」。
  - 建议：`AnalysisEngine` 通过构造注入（而非 `None` 兜底），
    便于测试与复用同一实例。
  - 建议：`run_daily` 增加 try/except，失败时明确「活跃表已改 / 历史表未写」的状态。
  - 新增结果字段 → 同步更新返回 dict 与调用方（`docs/architecture.md` 记录）。
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from data_manager.config import DATA_DIR
from analyzer.engine import AnalysisEngine, AnalysisResult
from analyzer.screener import Screener
from .active import ActivePortfolio
from .history import HistoryPortfolio
from .models import Recommendation, ACTIVE_COLUMNS

logger = logging.getLogger(__name__)

# 落盘路径常量（import 时求值，无法运行期切换，见模块 05 节）
PORTFOLIO_DIR = DATA_DIR / "portfolio"
ACTIVE_PATH = PORTFOLIO_DIR / "active_recommendations.csv"
HISTORY_PATH = PORTFOLIO_DIR / "recommendation_history.csv"


class PortfolioManager:
    """推荐组合主管理器

    每日运行入口:
    1. 分析引擎选出推荐股票
    2. 维护活跃推荐表（增删改）
    3. 追加历史推荐记录
    4. 返回当日推荐结果

    使用示例:
        from portfolio import PortfolioManager
        pm = PortfolioManager()
        result = pm.run_daily()
        print(f"今日推荐 {len(result['today_new'])} 只新股")
    """

    def __init__(self, engine: AnalysisEngine | None = None,
                 active_path: str | Path | None = None,
                 history_path: str | Path | None = None):
        # 未注入引擎时自建（data_manager=None，见模块 05 节）
        self._engine = engine or AnalysisEngine(data_manager=None)
        self._active = ActivePortfolio(active_path or ACTIVE_PATH)
        self._history = HistoryPortfolio(history_path or HISTORY_PATH)

    def _df_to_recommendations(self, df: pd.DataFrame,
                               today: str) -> list[Recommendation]:
        """把引擎输出的 DataFrame 逐行转成 `Recommendation`。

        板块按 `sector_1..sector_5` 取，过滤 `None` / `"nan"` / `""`；
        数值字段统一走 `_to_float()`（缺失 → None）。
        """
        recs = []
        for _, row in df.iterrows():
            sectors = []
            for i in range(1, 6):
                s = row.get(f"sector_{i}")
                # CSV 读回的 NaN 会变成字符串 "nan"，需一并过滤
                if s and str(s) != "nan" and str(s) != "":
                    sectors.append(str(s))

            large_net = row.get("large_net_inflow")
            small_net = row.get("small_net_inflow")
            # 资金分析文案由数值现场生成，不依赖上游是否已给
            cap_analysis = self._build_capital_analysis(row)

            rec = Recommendation(
                code=str(row.get("code", "")),
                name=str(row.get("name", "")),
                # score/confidence 用 `or 0` 兜底：None/NaN 都归 0（评分不是缺失敏感字段）
                score=float(row.get("score", 0) or 0),
                confidence=float(row.get("confidence", 0) or 0),
                reason=str(row.get("reason", "")),
                sectors=sectors,
                main_net_inflow=self._to_float(row.get("main_net_inflow")),
                main_inflow=self._to_float(row.get("main_inflow")),
                main_outflow=self._to_float(row.get("main_outflow")),
                small_net_inflow=self._to_float(row.get("small_net_inflow")),
                large_net_inflow=self._to_float(row.get("large_net_inflow")),
                capital_analysis=cap_analysis,
                pe_ttm=self._to_float(row.get("pe_ttm")),
                pb_mrq=self._to_float(row.get("pb_mrq")),
                ps_ttm=self._to_float(row.get("ps_ttm")),
                open_price=self._to_float(row.get("open_price")),
                close_price=self._to_float(row.get("close_price")),
                high_price=self._to_float(row.get("high_price")),
                low_price=self._to_float(row.get("low_price")),
                first_recommend_date=today,
                latest_recommend_date=today,
            )
            recs.append(rec)
        return recs

    def _build_capital_analysis(self, row: pd.Series) -> str:
        """生成资金流定性文案：主力净额（万）+ 大单/小单四种组合。

        主力净额口径：`abs(main_net)/1e4` 取整为「万元」。
        组合口径：大单流入 + 小单流出 = 吸筹；反向 = 出逃；
        同向流入 = 一致流入；其余（含双零）= 一致流出（见模块 05 节缺陷）。
        """
        large = self._to_float(row.get("large_net_inflow"))
        small = self._to_float(row.get("small_net_inflow"))
        main_net = self._to_float(row.get("main_net_inflow"))
        parts = []
        if main_net is not None:
            direction = "流入" if main_net > 0 else "流出"
            parts.append(f"主力净{direction}{abs(main_net)/1e4:.0f}万")
        if large is not None and small is not None:
            if large > 0 and small < 0:
                parts.append("主力吸筹散户出逃")
            elif large < 0 and small > 0:
                parts.append("主力出逃散户接盘")
            elif large > 0 and small > 0:
                parts.append("资金一致流入")
            elif large is not None and small is not None:
                # 该条件与上层 if 完全重复，实际只剩「双非正」情形（见模块 05 节）
                parts.append("资金一致流出")
        return "; ".join(parts) if parts else ""

    @staticmethod
    def _to_float(val: Any) -> float | None:
        """安全转 float：`None` / `"nan"` / `"None"` / `""` → None；失败 → None。"""
        if val is None or str(val) in ("nan", "None", ""):
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    def run_daily(self, codes: list[str] | None = None,
                  callback=None) -> dict[str, Any]:
        """日更主流程：选股 → 转模型 → 更新活跃表 → 追加历史 → 返回结果。

        `codes` 为 None 时由引擎决定全市场扫描范围。
        **本方法不做硬约束终检**（见模块 05 节）。
        """
        today = datetime.now().strftime("%Y-%m-%d")
        logger.info(f"PortfolioManager daily run: {today}")

        analysis_result = self._engine.run(codes=codes, callback=callback)
        if analysis_result.recommendations.empty:
            # 空推荐短路：不写盘、不追加历史，直接返回当前活跃表
            logger.info("No recommendations today")
            return {
                "date": today, "today_new": [], "today_updated": [],
                "active_df": self._active.load(),
                "analysis_result": analysis_result,
            }

        recs = self._df_to_recommendations(analysis_result.recommendations, today)

        # 新旧分类必须在 update 之前算：update 之后旧表已包含今天全部代码
        active_before = self._active.load()
        existing_codes = set(active_before["code"].astype(str)) if not active_before.empty and "code" in active_before.columns else set()
        today_codes = set(r.code for r in recs)
        new_codes = today_codes - existing_codes
        updated_codes = today_codes & existing_codes

        active_df = self._active.update(recs, today=today)
        history_count = self._history.append(recs, today=today)

        logger.info(f"Daily run complete: {len(new_codes)} new, "
                    f"{len(updated_codes)} updated, "
                    f"{history_count} history records appended")

        return {
            "date": today,
            "today_new": list(new_codes),
            "today_updated": list(updated_codes),
            "active_df": active_df,
            "analysis_result": analysis_result,
            "recommendations": recs,
        }

    def get_active(self) -> pd.DataFrame:
        """读活跃推荐表（空表时列 = `ACTIVE_COLUMNS`）。"""
        return self._active.load()

    def get_history(self, date: str | None = None) -> pd.DataFrame:
        """有 `date` 按日过滤，无 `date` 返回整表（语义分叉，见模块 05 节）。"""
        if date:
            return self._history.get_by_date(date)
        return self._history.load()