"""stockx/m7_validation/__init__.py — M7 验证层包入口

【01 模块定位】
  层归属：M7 验证层（策略可信度评估）的对外统一入口。
  上游依赖：本包内 metrics / crossval（此处仅做再导出，不引入重计算）。
  下游引用：报告层、回测流程、任何需要「结论可信度」的环节。
  一句话原则：验证层不优化、不做决策 —— 只给结论打可信度分数。

【02 作用与目的】
  把 M7 的核心能力扁平化导出，让调用方只需
  `from stockx.m7_validation import full_report, RollingWindowCV`
  即可使用，不必记忆子模块路径。

【03 输入 / 输出】
  纯再导出模块，无函数、无副作用（无数据库连接、无文件 IO）。
  导出清单以 `__all__` 为准：12 个 metrics 函数 + 2 个 CV 类 + 2 个因子分析函数。

【04 关键口径】
  - 本层**只做度量**，不改数据、不优化权重、不产生交易信号。
  - 所有指标的输入均为「日收益序列（小数形式）」，口径详见 metrics.py 04 节。

【05 限制与已知缺陷】
  - **导出面不完整**：`holdout.HoldoutManager`、`overfit` 的 PBO / DSR /
    plateau_score、`filter_attribution.FilterAttribution` 均**未在 __all__ 中导出**，
    调用方必须走子模块全路径 —— 这正是「样本外锁定」与「过拟合检测」两个最关键的
    能力被隐藏的原因，易导致上层流程直接跳过它们。
  - `crossval.factor_ic_decay` 内部依赖 `from ...m3_factors.base import spearman_ic`
    的三层相对导入，故导入本包会间接触发 M3 依赖（非纯计算）。
  - 无版本号、无 `__version__`，无法从包层面判断口径版本。

【06 维护指引】
  - 新增 M7 能力 → 必须同步加入 `__all__`，否则视为「对上层不可见」。
  - 建议补充导出 HoldoutManager / compute_pbo / deflated_sharpe_ratio /
    FilterAttribution（属行为变更，需记录 docs/CHANGELOG.md）。
"""
from .metrics import (
    sharpe_ratio,
    sortino_ratio,
    max_drawdown,
    max_drawdown_duration,
    calmar_ratio,
    win_rate,
    profit_loss_ratio,
    information_ratio,
    annualized_return,
    annualized_volatility,
    rolling_sharpe,
    full_report,
)
from .crossval import (
    RollingWindowCV,
    ExpandingWindowCV,
    factor_ic_decay,
    factor_correlation_matrix,
)

__all__ = [
    "sharpe_ratio",
    "sortino_ratio",
    "max_drawdown",
    "max_drawdown_duration",
    "calmar_ratio",
    "win_rate",
    "profit_loss_ratio",
    "information_ratio",
    "annualized_return",
    "annualized_volatility",
    "rolling_sharpe",
    "full_report",
    "RollingWindowCV",
    "ExpandingWindowCV",
    "factor_ic_decay",
    "factor_correlation_matrix",
]