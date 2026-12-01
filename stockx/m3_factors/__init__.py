"""stockx/m3_factors/__init__.py — 因子层入口（M3 · 导出面 + 注册触发点）

【01 模块定位】
  层归属：M3 因子层 · 包入口。
  上游依赖：base.py（BaseFactor / IC 工具）、value_factors / quality_factors /
        momentum_factors（各因子实现，import 即自注册到 FACTOR_REGISTRY）。
  下游引用：M4 模型层（composite 按名取因子）、M7 验证层（IC/ICIR 评估）。
  一句话原则：因子层的职责是生产因子并如实报告其 IC/ICIR 序列 ——
  不筛选、不裁决、不参与选股。

【02 作用与目的】
  本文件做两件事：
    1. 导出 IC 工具与基类（normalize_factor / spearman_ic / rolling_ic_seq / compute_icir）。
    2. import 三个因子模块以**触发自注册** —— 使 FACTOR_REGISTRY 在
       `import stockx.m3_factors` 后即被填充，M4 可直接按名取因子。
  新增因子 = 新增一个文件（内含自注册）+ 此处补一行 import。不修改已有代码。

  因子分类：
    value_factors.py    —— PE/PB/PS 倒数等价值因子
    quality_factors.py  —— ROE / 毛利率 / 杠杆倒数 / 盈利稳定性
    momentum_factors.py —— 20D/60D 动量、短期加速信号

  IC 口径（本层最核心的评估量）：
    IC_t  = SpearmanRankCorr(factor_t, forward_returns_t)
    ICIR  = mean(IC) / std(IC)
  IC 只度量「预测能力」，不代表可交易收益；换手、成本、容量不在本层评估。

【03 输入 / 输出】
  无函数。输出为 __all__ 中的工具与基类符号，以及 import 副作用产生的注册表内容。

【04 关键口径】
  - 因子只输出原始值或截面标准化值，**不做方向裁决**（好坏由 M4/M5 决定）。
  - 归一化一律走 normalize_factor（截面去极值 + 标准化），禁止各因子自行实现一套。
  - 因子值必须 point-in-time：只允许用 as_of 当日及之前的数据（禁止前视）。
  - 因子缺失值不得用 0 填充（0 在标准化后是中位，等于给了中性分）；
    应由上层按 fail-closed 剔除或标记缺失。

【05 限制与已知缺陷】
  - `__all__` 未包含 FACTOR_REGISTRY 与各因子类，调用方只能按名从 registries 取。
  - import 即注册（副作用）：任一因子模块 import 失败会导致整包不可用。
  - 三个因子模块在此被无条件 import，无法按需加载（因子数量增长后启动成本会上升）。
  - 本层不校验因子之间是否高度相关（共线性由 M4 或 M7 负责，见 M7 overfit）。

【06 维护指引】
  - 新增因子 → ① 新文件实现 BaseFactor 子类 + 模块底部自注册；
    ② 此处补 import；③ 在 docs/architecture.md 模块登记表补一行。
  - 修改 IC 工具 → 只改 base.py，禁止在因子文件内复制 IC 实现。
  - 禁止在本层做筛选、排名、组合权重（那是 M2/M4/M5 的职责）。
"""
from .base import (
    BaseFactor,
    normalize_factor,
    spearman_ic,
    rolling_ic_seq,
    compute_icir,
)

# 导入因子模块以触发注册（import 副作用：各模块底部写 FACTOR_REGISTRY）
from . import value_factors
from . import quality_factors
from . import momentum_factors

__all__ = [
    "BaseFactor",
    "normalize_factor",
    "spearman_ic",
    "rolling_ic_seq",
    "compute_icir",
]