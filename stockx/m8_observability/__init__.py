"""stockx/m8_observability/__init__.py — M8 可观测性层包入口

【01 模块定位】
  层归属：M8 可观测性层（数据新鲜度 / 因子健康 / 告警分发）的对外统一入口。
  上游依赖：本包内 freshness / alerts / factor_health（此处仅再导出，无副作用）。
  下游引用：调度脚本、报告层、任何需要「管道自检」的环节。
  一句话原则：**没有监控的管道等于没有管道** —— 可观测性层回答的不是「赚了多少」，
  而是「数据是否新鲜、因子是否在失效、约束是否被违反」。

【02 作用与目的】
  把 M8 的核心监控器与告警通道扁平化导出，让调用方无需记忆子模块路径：
    FreshnessMonitor           —— 水位线 vs 交易日历的新鲜度巡检
    ConsoleAlert / FileAlert   —— 两个告警分发通道
    FactorICMonitor            —— 因子 IC 衰减 / ICIR 转负 / 波动放大
    CorrelationStabilityMonitor—— 因子对相关性结构性断裂与高相关

【03 输入 / 输出】
  纯再导出模块，无函数、无副作用。
  `__all__` 共 5 项：3 个监控器 + 2 个告警通道。

【04 关键口径】
  - 监控器统一返回 `MonitorResult`（name / status / message / detail / checked_at）。
  - status 三态语义见 freshness（ok / warning / error），factor_health 只用 ok / warning。
  - 告警通道只负责分发，**判断逻辑属于 Monitor**（分层职责隔离）。

【05 限制与已知缺陷】
  - **导出面不完整**：`audit.AuditTrail`（行数守恒审计）、`crowding.compute_overlap_ratio`
    （拥挤度）、`drift.compute_weight_drift`（权重偏差）**均未导出**。
    而这三项正是需求文档明确要求的「拥挤度、行数守恒、权重偏差」——
    最关键的合规能力在包入口处不可见，调用方极易漏接。
  - 无「统一巡检入口」（如 `run_all_checks()`）：调用方需自行组合多个 monitor，
    且各 monitor 的构造参数差异较大（storage / ic_history / factor_panel），
    组合成本高。
  - 无「监控结果聚合 / 去重」层：多个 monitor 同时报同一根因（如数据断供）
    会产生重复告警。
  - 无版本号 / 无 `__version__`。

【06 维护指引】
  - 新增监控能力 → 必须同步加入 `__all__`，否则视为「对上层不可见」。
  - 建议补充导出 AuditTrail / compute_overlap_ratio / compute_weight_drift
    （属行为变更，需记录 docs/CHANGELOG.md）。
  - 建议新增 `run_all_checks()` 统一巡检入口（需先统一各 monitor 的构造契约）。
"""
from .freshness import FreshnessMonitor
from .alerts import ConsoleAlert, FileAlert
from .factor_health import FactorICMonitor, CorrelationStabilityMonitor

__all__ = [
    "FreshnessMonitor",
    "ConsoleAlert",
    "FileAlert",
    "FactorICMonitor",
    "CorrelationStabilityMonitor",
]