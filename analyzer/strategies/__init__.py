"""analyzer/strategies/__init__.py — 策略层包入口（v3 架构）

【01 模块定位】
  层归属：v3 架构「策略域」包入口（策略子包的公开导出面）。
  上游依赖：同包内 base / momentum / value / capital_flow / composite。
  下游引用：`analyzer/engine.py`（默认策略装配）、`analyzer/llm_strategy.py`、
            外部脚本按 `from analyzer.strategies import CompositeStrategy` 取用。
  一句话原则：**包入口只做导出（re-export），不含任何业务逻辑。**

【02 作用与目的】
  把策略层的公开类型统一从一个入口透出，避免下游到处写深路径导入
  （`from analyzer.strategies.momentum import MomentumStrategy`）。

【03 输入 / 输出】
  无输入；导出 `BaseStrategy` / `StrategyResult` / `MomentumStrategy` /
  `ValueStrategy` / `CapitalFlowStrategy` / `CompositeStrategy` 六个符号，
  并由 `__all__` 显式声明公开面。

【04 关键口径】
  - `__all__` 是唯一公开契约：未列入 `__all__` 的符号不应被下游使用。
  - 导出顺序与引擎默认装配顺序一致（base → 三只基础策略 → composite）。

【05 限制与已知缺陷】
  - **导出面不完整**：`analyzer/llm_strategy.py` 中的 LLM 策略未在本包导出，
    下游只能写 `from analyzer.llm_strategy import ...` 深路径，
    包入口的「统一入口」承诺未完全兑现。
  - **无策略注册表**：新增策略必须手工在此处补一行导入 + `__all__`，
    没有「按名称解析策略」的注册机制（对比 M2 层的注册表设计）。
  - **无版本 / 元数据**：包级不暴露策略清单与其默认权重，
    下游要拿默认权重只能读 `engine.py` 内部实现。
  - 包导入会连带导入 pandas 与全部因子模块（导入开销非零，但可接受）。

【06 维护指引】
  - 新增策略 → 必须同步在此补 import 与 `__all__`，否则「未登记即视为私有」。
  - 若要做注册表 → 建议在 base.py 增加 `STRATEGY_REGISTRY` 字典 + 装饰器注册，
    本包入口改为动态遍历导出。
  - 若要暴露默认权重 → 建议把权重常量提到模块级并在此导出，
    避免 engine.py 内硬编码（PRM 20-40 魔数收敛）。
"""
from .base import BaseStrategy, StrategyResult
from .momentum import MomentumStrategy
from .value import ValueStrategy
from .capital_flow import CapitalFlowStrategy
from .composite import CompositeStrategy

__all__ = ["BaseStrategy", "StrategyResult", "MomentumStrategy",
           "ValueStrategy", "CapitalFlowStrategy", "CompositeStrategy"]