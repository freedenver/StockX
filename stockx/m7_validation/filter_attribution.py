"""stockx/m7_validation/filter_attribution.py — 筛选器归因（M7 验证层 · 存活检验）

【01 模块定位】
  层归属：M7 验证层 · 筛选器归因（评估各「哲学家筛选器」在样本外是否仍有效）。
  上游依赖：各筛选器的回测收益序列或已算好的夏普值。
  下游引用：报告层的筛选器归因章节；M2 层据此判断某筛选器是否值得继续启用。
  一句话原则：验证层告诉你哪些筛选器在样本外**活下来了** —— 活下来的才值得信任。

  需求原文：「筛选器归因：哪个哲学家筛选器在样本外还活着？」

【02 作用与目的】
  对每个筛选器计算夏普，并与 `min_sharpe` 比较，产出 `survives` 布尔标记。
  目的是**淘汰**：样本外失效的筛选器不应继续参与股票池构建，否则等于用噪声过滤标的。

【03 输入 / 输出】
  analyze(filter_results, benchmark_returns=None) → dict
    {filter_name: {'sharpe': float, 'survives': bool}}
    filter_results 形如 {筛选器名: {'returns': pd.Series | None, 'sharpe': float}}

【04 关键口径】
  - 夏普优先用 `returns` 现算：`mean / std × √252`（**未扣无风险利率**，见 05 节）。
  - 无 `returns` 时退化为读取传入的 `sharpe` 字段；两者都没有则记 0.0。
  - 存活判定：`sharpe >= min_sharpe`（默认 0.0，即「夏普不为负」即存活）。
  - 年化周期硬编码 252。

【05 限制与已知缺陷】
  - **`benchmark_returns` 与 `max_drawdown_limit` 均未被使用**：
    函数签名承诺了「相对基准的超额」与「回撤上限」，实现里两者都没有落地 ——
    这是本模块最实质的名不副实项，调用方以为设了回撤门槛实际没有。
  - **夏普未扣无风险利率**：与 `metrics.sharpe_ratio`（扣 2% 无风险）口径不一致，
    同一个筛选器在两处会算出不同夏普，横向对比失真。
  - `rets.std()` 为 0（收益恒定）时除法会产生 inf/NaN，**未做防护**。
  - `hasattr(rets, "mean")` 是鸭子类型判断，传入 list 会被判为「无 returns」
    从而静默退化为读取 `sharpe` 字段（不报错，易造成误判）。
  - `float(sharpe) if sharpe else 0.0`：sharpe 为 0.0 时走 else 分支返回 0.0（结果相同），
    但写法掩盖了「0 是有效值」这一语义。
  - 判定只基于**单一阈值**的夏普，未做多重检验校正：
    筛选器越多，「至少一个偶然存活」的概率越高（应配合 overfit 层一起看）。
  - 无样本量下限：收益序列只有 5 个点时也会给出 survives 判定。

【06 维护指引】
  - 若要落地回撤门槛 → 在 report 中加入 `max_drawdown` 并参与 survives 判定，
    同时把 `max_drawdown_limit` 用上（需同步 docs/CHANGELOG.md）。
  - 夏普口径需与 metrics.sharpe_ratio 统一（建议改为复用该函数，避免双口径）。
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


class FilterAttribution:
    """Analyze which filters survive out-of-sample validation."""

    def __init__(self, min_sharpe: float = 0.0, max_drawdown_limit: float = -0.30):
        self.min_sharpe = min_sharpe
        self.max_drawdown_limit = max_drawdown_limit

    def analyze(
        self,
        filter_results: dict[str, dict[str, Any]],
        benchmark_returns: pd.Series | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Produce per-filter attribution report.

        Args:
            filter_results: {filter_name: {sharpe, returns, ...}}
            benchmark_returns: Optional benchmark for excess returns.

        Returns:
            Dict with per-filter metrics including 'survives' flag.
        """
        report: dict[str, dict[str, Any]] = {}

        for name, data in filter_results.items():
            rets = data.get("returns")
            sharpe = data.get("sharpe", 0.0)

            # 有收益序列时现算夏普（未扣无风险，见模块 05 节）；否则沿用传入值
            if rets is not None and hasattr(rets, "mean"):
                sharpe = float(rets.mean() / rets.std() * np.sqrt(252))
            else:
                sharpe = float(sharpe) if sharpe else 0.0

            # 存活判定：单一阈值比较（未做多重检验校正，见模块 05 节）
            survives = sharpe >= self.min_sharpe

            report[name] = {
                "sharpe": round(sharpe, 4),
                "survives": survives,
            }

        return report