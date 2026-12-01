"""portfolio/__init__.py — 组合包门面（仅导出 PortfolioManager）

【01 模块定位】
  层归属：v3 架构「输出域」· 组合（Portfolio）子层包入口（门面 / Facade）。
  上游依赖：`portfolio/manager.py`。
  下游引用：日更脚本、CLI 入口、`reporter` 相关流程。

【02 作用与目的】
  对外只暴露 `PortfolioManager` 一个编排入口，**刻意不暴露**
  `ActivePortfolio` / `HistoryPortfolio` / `Recommendation` ——
  后三者是内部状态实现与数据契约，由 manager 统一调度，
  避免调用方绕过编排直接改状态文件。

【03 输入 / 输出】
  无输入。import 后暴露 1 个符号（`PortfolioManager`）。

【04 关键口径】
  - **门面最小化原则**：只导出「调用方需要的编排入口」，
    内部类按需用 `from portfolio.active import ActivePortfolio` 显式取用。
  - **`__all__` 是公开契约**：`from portfolio import *` 只拿到 `PortfolioManager`。

【05 限制与已知缺陷】
  - **需要单独用 `Recommendation` 时得绕道**：如 `reporter/wechat_push.py`
    就是从 `portfolio.models` 直接 import，**绕过了门面**，
    说明门面导出面过窄（`Recommendation` 实际上是跨层共享的数据契约）。
  - **无版本 / 无向后兼容标记**：若未来把 `PortfolioManager` 拆成多个入口，
    `__all__` 变更无迁移提示。

【06 维护指引】
  - 若 `Recommendation` 需要被多个下游层使用（当前已是事实），
    `宜` 把它补进本门面导出，避免下游散落 `from portfolio.models import`。
  - 新增公开符号 → 同步 import 与 `__all__`。
"""
from .manager import PortfolioManager

__all__ = ["PortfolioManager"]