"""portfolio/models.py — 推荐记录数据模型（Recommendation / 列定义）

【01 模块定位】
  层归属：v3 架构「输出域」· 组合（Portfolio）子层的数据契约。
  上游依赖：标准库 `dataclasses`、`pandas`（仅用于类型标注，无运行时逻辑）。
  下游引用：`portfolio/active.py`（活跃表）、`portfolio/history.py`（历史表）、
           `portfolio/manager.py`（转换）、`reporter/wechat_push.py`（推送格式化）。
  一句话原则：**Recommendation 是「推荐记录」的唯一内存形态**，
  活跃表 / 历史表两张 CSV 的行结构都由它派生，字段口径在此集中定义。

【02 作用与目的】
  用 dataclass 描述「一只被推荐的标的 + 当日全部快照字段」：
  代码 / 名称 / 评分 / 置信度 / 理由 / 板块 / 资金流细分 / 估值 / 当日 OHLC /
  首推日 / 最新推荐日 / 多周期涨跌幅。

  并提供两个「导出为 CSV 行」的方法：
    - `to_active_row()`：供活跃推荐表（`ACTIVE_COLUMNS`）使用，
      把 `sectors` 列表**展开成 sector_1..sector_5** 扁平列；
    - `to_history_row()`：供历史推荐表（`HISTORY_COLUMNS`）使用，
      只保留追溯所需字段（无板块、无涨跌幅）。

  `ACTIVE_COLUMNS` / `HISTORY_COLUMNS` 是**列顺序的唯一来源**，
  保证 CSV 表头稳定（读回时列序不漂移）。

【03 输入 / 输出】
  输入：构造 `Recommendation(...)`（除 code / name 外全部有默认值）。
  输出：`to_active_row() -> dict`、`to_history_row() -> dict`；
        `ACTIVE_COLUMNS`（31 列）、`HISTORY_COLUMNS`（14 列）常量。

【04 关键口径】
  - **板块最多展开 5 个**：`enumerate(self.sectors[:5], 1)`，
    第 6 个及以后**静默丢弃**（见 05 节）。
  - **`change_pcts` 是动态列**：键名即列名（如 `change_pct_1d`），
    `to_active_row()` 原样铺进行 dict，与 `ACTIVE_COLUMNS` 中预置的
    `change_pct_1d/3d/5d/10d/20d/30d` 六列对齐。
  - **缺失值统一用 `None`**：所有数值字段类型为 `float | None`，
    `None` 表示「当日无该字段」而非 0（SSM 10-10 fail-closed 口径）。
  - **`to_history_row` 的日期取 `latest_recommend_date`**：
    历史表列名是 `recommend_date`，值来自最新推荐日（**不是首推日**）。
  - **`to_active_row` 不含 `signal`**：`signal` 字段存在于模型但**不落任何表**
    （活跃表与历史表都没有该列，见 05 节）。

【05 限制与已知缺陷】
  - **`signal` 字段是「死字段」**：定义了、可赋值，但两个 `to_*_row()` 都不输出，
    也不在 `ACTIVE_COLUMNS` / `HISTORY_COLUMNS` 中，**任何落盘都不会保留它**。
  - **板块超 5 个静默截断**：`self.sectors[:5]` 无告警，
    第 6 个板块直接消失，且下游无法感知（历史表更是完全不含板块）。
  - **`to_active_row` 动态列无校验**：`change_pcts` 若键名不在
    `ACTIVE_COLUMNS` 里，会在 CSV 末尾追加新列（`ActivePortfolio.save`
    允许追加列），**表头随运行漂移**，跨版本读回时列不一致。
  - **无 `from_row` 反向构造**：从 CSV 行还原 `Recommendation` 的能力缺失，
    `manager._df_to_recommendations` 另行手写了一支转换（口径可能漂移，
    见 `portfolio/manager.py` 05 节）。
  - **字段无类型校验**：dataclass 不做运行时类型检查，
    传 `score="abc"` 不报错，直到 `f"{score:.1f}"` 格式化时才炸（见 `wechat_push`）。
  - **`datetime` 被 import 但未使用**（冗余依赖）。

【06 维护指引】
  - 新增字段 → 同时改 dataclass、`to_active_row` / `to_history_row`、
    `ACTIVE_COLUMNS` / `HISTORY_COLUMNS`、以及 `manager._df_to_recommendations`，
    **四处缺一即丢字段**。
  - 决定字段是否落盘时，先判断「活跃表需要（当日展示） / 历史表需要（追溯）」，
    两边语义不同，不要为了省事两边都加。
  - 若需要 `signal` 落盘 → 加列到 `ACTIVE_COLUMNS` 并在 `to_active_row` 输出。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pandas as pd


@dataclass
class Recommendation:
    """单条推荐记录（字段口径见模块 04 节）

    除 `code` / `name` 外全部字段有默认值，便于增量扩展而不破坏旧调用方。
    """
    code: str
    name: str
    score: float = 0.0
    signal: str = "neutral"
    confidence: float = 0.0
    reason: str = ""
    sectors: list[str] = field(default_factory=list)
    main_net_inflow: float | None = None
    main_inflow: float | None = None
    main_outflow: float | None = None
    small_net_inflow: float | None = None
    large_net_inflow: float | None = None
    capital_analysis: str = ""
    pe_ttm: float | None = None
    pb_mrq: float | None = None
    ps_ttm: float | None = None
    open_price: float | None = None
    close_price: float | None = None
    high_price: float | None = None
    low_price: float | None = None
    first_recommend_date: str = ""
    latest_recommend_date: str = ""
    change_pcts: dict[str, float | None] = field(default_factory=dict)

    def to_active_row(self) -> dict[str, Any]:
        """导出为「活跃推荐表」一行（扁平化板块 + 动态涨跌幅列）。

        注意：`signal` 不在输出中；板块超过 5 个会被截断（见模块 05 节）。
        """
        row = {
            "code": self.code, "name": self.name,
            "score": self.score, "confidence": self.confidence,
            "reason": self.reason,
            "main_net_inflow": self.main_net_inflow,
            "main_inflow": self.main_inflow,
            "main_outflow": self.main_outflow,
            "small_net_inflow": self.small_net_inflow,
            "large_net_inflow": self.large_net_inflow,
            "capital_analysis": self.capital_analysis,
            "first_recommend_date": self.first_recommend_date,
            "latest_recommend_date": self.latest_recommend_date,
            "pe_ttm": self.pe_ttm, "pb_mrq": self.pb_mrq, "ps_ttm": self.ps_ttm,
            "open_price": self.open_price, "close_price": self.close_price,
            "high_price": self.high_price, "low_price": self.low_price,
        }
        # 板块扁平化：最多 5 个，超出静默丢弃
        for si, s in enumerate(self.sectors[:5], 1):
            row[f"sector_{si}"] = s
        # 涨跌幅为动态列：键名即列名，直接铺进行 dict
        for key, val in self.change_pcts.items():
            row[key] = val
        return row

    def to_history_row(self) -> dict[str, Any]:
        """导出为「历史推荐表」一行（只保留追溯字段）。

        `recommend_date` 取 `latest_recommend_date`（不是首推日）。
        """
        return {
            "code": self.code, "name": self.name,
            "recommend_date": self.latest_recommend_date,
            "score": self.score, "confidence": self.confidence,
            "reason": self.reason,
            "pe_ttm": self.pe_ttm, "pb_mrq": self.pb_mrq,
            "open_price": self.open_price, "close_price": self.close_price,
            "high_price": self.high_price, "low_price": self.low_price,
            "main_net_inflow": self.main_net_inflow,
            "capital_analysis": self.capital_analysis,
        }


# 活跃推荐表列顺序（唯一来源，保证 CSV 表头稳定）
ACTIVE_COLUMNS = [
    "code", "name",
    "sector_1", "sector_2", "sector_3", "sector_4", "sector_5",
    "main_net_inflow", "main_inflow", "main_outflow",
    "small_net_inflow", "large_net_inflow", "capital_analysis",
    "first_recommend_date", "latest_recommend_date",
    "change_pct_1d", "change_pct_3d", "change_pct_5d",
    "change_pct_10d", "change_pct_20d", "change_pct_30d",
    "pe_ttm", "pb_mrq", "ps_ttm",
    "score", "confidence", "reason",
    "open_price", "close_price", "high_price", "low_price",
]

# 历史推荐表列顺序（唯一来源）
HISTORY_COLUMNS = [
    "code", "name", "recommend_date",
    "score", "confidence", "reason",
    "pe_ttm", "pb_mrq",
    "open_price", "close_price", "high_price", "low_price",
    "main_net_inflow", "capital_analysis",
]