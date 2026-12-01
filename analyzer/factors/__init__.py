"""analyzer/factors/__init__.py — 因子层包入口（v3 架构）

【01 模块定位】
  层归属：v3 架构「因子域」包入口（因子子包的公开导出面）。
  上游依赖：同包内 base / technical / fundamental / capital。
  下游引用：`analyzer/strategies/*`（各策略按因子族取用）、外部脚本按
            `from analyzer.factors import TechnicalFactors` 取用。
  一句话原则：**包入口只做导出（re-export），不含任何业务逻辑。**

【02 作用与目的】
  把因子层的公开类型统一从一个入口透出，避免下游写深路径导入
  （`from analyzer.factors.technical import TechnicalFactors`）。

【03 输入 / 输出】
  无输入；导出 `BaseFactor` / `FactorResult` / `TechnicalFactors` /
  `FundamentalFactors` / `CapitalFactors` 五个符号，由 `__all__` 声明公开面。

【04 关键口径】
  - `__all__` 是唯一公开契约：未列入的符号不应被下游使用。
  - 三个因子族均为「命名空间类」（内部嵌套因子类），导出的是命名空间而非实例。

【05 限制与已知缺陷】
  - **无因子注册表**：新增因子族必须手工补 import 与 `__all__`，
    无法按名称解析因子（对比 M2 层的注册表设计）。
  - **无因子元数据导出**：包级不暴露因子清单 / 单位 / 方向 / 窗口，
    下游要枚举可用因子只能读源码。
  - **不导出 `np` / `pd` 等依赖**（正确做法），但因子族内部硬依赖 pandas 列名，
    包级无法声明「需要哪些列」的契约。
  - 包导入会连带加载 numpy / pandas（导入开销非零，可接受）。

【06 维护指引】
  - 新增因子族 → 必须同步在此补 import 与 `__all__`。
  - 若要做因子字典 → 建议在 base.py 增加 `FACTOR_REGISTRY`，
    本包入口改为动态遍历导出，并附单位 / 方向 / 窗口元数据。
"""
from .base import BaseFactor, FactorResult
from .technical import TechnicalFactors
from .fundamental import FundamentalFactors
from .capital import CapitalFactors

__all__ = ["BaseFactor", "FactorResult", "TechnicalFactors", "FundamentalFactors", "CapitalFactors"]