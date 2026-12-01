"""stockx/m4_models/__init__.py — M4 模型层包入口

【01 模块定位】
  层归属：M4 模型层（因子合成 / 截面打分）。
  上游依赖：M3 因子层输出的截面因子值 + M7 产出的 IC 历史。
  下游引用：M5 组合层（按合成分排序取前 N）。
  一句话原则：模型层只做一件事 —— 用滚动 ICIR 把已批准的因子合成为一个截面得分。

【02 作用与目的】
  统一导出三套合成模型与按名索引表，使上层无需关心具体实现类：
    ICIRWeightedModel —— ICIR 加权（负 ICIR 因子权重压 0）
    EqualWeightModel  —— 等权（基准对照）
    ICDecayModel      —— 近期 IC 指数衰减加权
    MODELS            —— {'icir_weighted' / 'equal_weight' / 'ic_decay'} 的实例表

【03 输入 / 输出】
  本文件无输入输出，仅做符号再导出（re-export）。
  `__all__` 显式声明对外可见符号，避免 `from stockx.m4_models import *` 泄漏内部名。

【04 关键口径】
  - MODELS 内的模型实例是**模块级单例**：`ICIRWeightedModel()` 等在 import 时即构造。
    若上层要改模型参数（如 min_icir / decay_lambda），必须自行实例化，
    **禁止**直接改 MODELS 里的单例属性 —— 会污染其它调用方的全局状态。

【05 限制与已知缺陷】
  - 单例可被跨模块修改且无保护（见 04 节），属隐性全局状态。
  - `composite.py` 顶部的 `from typing import Dict` 未被使用（未清理的死导入）。
  - 三个模型无共同抽象基类，接口一致性仅靠约定维持。

【06 维护指引】
  - 新增模型 → 在 composite.py 实现并在此加入 import 与 `__all__`，同时登记 MODELS。
  - 修改导出面 → 同步检查 M5 与报告层的按名调用是否受影响。
"""
from .composite import ICIRWeightedModel, EqualWeightModel, ICDecayModel, MODELS

__all__ = [
    "ICIRWeightedModel",
    "EqualWeightModel",
    "ICDecayModel",
    "MODELS",
]