"""stockx/m6_risk/__init__.py — M6 风控层包入口

【01 模块定位】
  层归属：M6 风控层（组合级约束 + 个股级止损）。
  上游依赖：M5 组合层输出的目标权重。
  下游引用：交易执行前的最后一道闸门；M8 审计 / 告警读取判定结果。
  一句话原则：风控层不生成收益 —— 只限制损失。

【02 作用与目的】
  统一导出两个风险控制组件：
    RiskConstraintEngine —— 组合级约束引擎（流动性 / 止损 / 单票上限 / 行业上限）
    SingleStockStopLoss   —— 个股级极简止损器（可独立使用，也可嵌入引擎）

【03 输入 / 输出】
  本文件无输入输出，仅做符号再导出；`__all__` 显式声明对外可见符号。

【04 关键口径】
  - 两个止损实现的默认阈值不同（引擎 −20% / 独立类 −15%），同时启用会出现两套止损线。
  - 引擎的换手与回撤参数目前只存不执行（详见 constraints.py 05 节）。

【05 限制与已知缺陷】
  - 本层只导出两个类，回撤 / 换手约束尚未实现，容易被误判为「风控已完备」。
  - 无 M5→M6 的自动串联，调用方必须显式调用 apply()，漏调即等于无风控。

【06 维护指引】
  - 新增风控组件 → 在此加入 import 与 `__all__`。
  - 补齐换手 / 回撤约束 → 在 constraints.py 实现并更新本节与 docs/CHANGELOG.md。
"""
from .constraints import RiskConstraintEngine, SingleStockStopLoss

__all__ = [
    "RiskConstraintEngine",
    "SingleStockStopLoss",
]