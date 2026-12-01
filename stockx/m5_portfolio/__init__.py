"""stockx/m5_portfolio/__init__.py — M5 组合层包入口

【01 模块定位】
  层归属：M5 组合层（权重分配 / 约束优化 / 调仓）。
  上游依赖：M4 模型层的 composite 得分 Series。
  下游引用：M6 风控层（独立校验权重是否在约束内）、报告层。
  一句话原则：组合层不选股、不预测 —— 只把已排序的候选集转成可执行的持仓权重序列。

【02 作用与目的】
  统一导出组合层对外可见的四类分配器、分配器注册表与两个调仓器：
    ALLOCATORS 内的 topn_softmax / proportional / equal_weight / equal_dollar
    TurnoverMinimizingRebalancer（控换手）、FullRebalancer（全量重建）

【03 输入 / 输出】
  本文件无输入输出，仅做符号再导出；`__all__` 显式声明对外可见符号。

【04 关键口径】
  - 注意 `optimizer.allocate_with_constraints` **未在此导出**：需要行业中性约束的调用方
    必须显式 `from stockx.m5_portfolio.optimizer import allocate_with_constraints`。
    这是有意的导出面收窄（优化器接口仍在演进），见 05 节。

【05 限制与已知缺陷】
  - 优化器（optimizer.py）的三个符号均未导出，容易被误判为「M5 只有分配器、没有约束优化」。
  - ALLOCATORS 内为模块级单例，参数改动会污染全局（见 allocators.py 04 节）。
  - allocators 与 rebalance 的 `allocate` / `rebalance` 签名无共同基类，仅靠约定一致。

【06 维护指引】
  - 新增分配器 / 调仓器 → 在此加入 import 与 `__all__`，并同步 allocators 的 ALLOCATORS。
  - 若决定公开优化器 → 在此追加 `allocate_with_constraints` 并更新本节说明。
"""
from .allocators import (
    TopNSoftmaxAllocator,
    ProportionalAllocator,
    EqualWeightAllocator,
    EqualDollarAllocator,
    ALLOCATORS,
)
from .rebalance import TurnoverMinimizingRebalancer, FullRebalancer

__all__ = [
    "TopNSoftmaxAllocator",
    "ProportionalAllocator",
    "EqualWeightAllocator",
    "EqualDollarAllocator",
    "ALLOCATORS",
    "TurnoverMinimizingRebalancer",
    "FullRebalancer",
]