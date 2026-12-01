"""analyzer/__init__.py — 分析域包入口（v3 架构）

【01 模块定位】
  层归属：v3 架构「分析域」包入口（`analyzer` 子系统的公开导出面）。
  上游依赖：`analyzer/engine.py`（AnalysisEngine 编排器）。
  下游引用：根目录入口脚本、`reporter/`、测试用例。
  一句话原则：**包入口只做导出，不含任何业务逻辑、不产生任何副作用。**

【02 作用与目的】
  让下游统一用 `from analyzer import AnalysisEngine` 取用编排器，
  不必写深路径（`from analyzer.engine import AnalysisEngine`）。

【03 输入 / 输出】
  无输入；导出 `AnalysisEngine` 一个符号，由 `__all__` 声明公开面。

【04 关键口径】
  - `__all__` 是唯一公开契约，未列入的符号不应被下游使用。
  - 导入本包会连带加载 engine.py 及其依赖（pandas / strategies / factors / llm 等），
    属「重导入」，对启动时延有影响。

【05 限制与已知缺陷】
  - **公开面过窄**：`StrategyResult` / `BaseStrategy` / 因子族等常用类型未导出，
    下游被迫深路径导入，反而绕开了本包入口。
  - **无版本元数据**：包级不暴露 `__version__` / 构建时间，报告无法标注代码版本。
  - **导入即加载 engine**：无法做到「按需延迟导入」，脚本只想用因子层也要付出全量导入成本。
  - 与 `stockx/m*` 分层架构的入口（`stockx/` 包）无统一门面，
    存在「v3 架构」与「M1–M8 分层」两套导入风格并行（见 docs/architecture.md）。

【06 维护指引】
  - 新增对外类型 → 在此补 import 与 `__all__`；保持「入口只导出」的克制，
    禁止在 `__init__.py` 内写函数 / 类 / 全局状态。
  - 若需要收敛双架构导入风格 → 建议新建顶层 `api.py` 门面，
    由它按用途分别 re-export v3 与 M1–M8 的入口，本文件保持最小。
"""
from .engine import AnalysisEngine

__all__ = ["AnalysisEngine"]