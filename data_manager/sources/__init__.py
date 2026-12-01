"""data_manager/sources/__init__.py — 源适配层子包入口（仅作包标记）

【01 模块定位】
  层归属：v3 架构「数据域」· 源适配层子包。
  上游依赖：无（本文件不 import 任何具体源，避免导入即触发重依赖）。
  下游引用：`data_manager/core.py` 通过显式 `from .sources.xxx import ...` 取具体源。

【02 作用与目的】
  仅用于把 `data_manager/sources/` 标记为 Python 包，**不导出任何符号**。
  设计上是刻意的：具体源适配器（akshare / eastmoney / baostock / easy_tdx /
  tushare / yfinance）都各自惰性导入自己的第三方依赖，
  若在此处统一 import 会让「只想用 akshare」的场景被迫加载全部第三方库。

【03 输入 / 输出】
  无。空包，import 后不产生任何副作用。

【04 关键口径】
  - 新增源适配器时，**不需要**在此处登记 —— 由 `core.py` 按源名动态选择。
  - 保持本文件为空（或仅注释），是「依赖倒置」的实现手段。

【05 限制与已知缺陷】
  - 无已知缺陷。
  - 风险提示：若未来有人为方便在此处加 `from .akshare_src import AKShareSource`，
    会立即破坏「惰性导入」设计，使 `import data_manager.sources` 变慢并引入
    可选依赖缺失时的 ImportError。

【06 维护指引】
  - **保持为空**。需要统一门面时，用 PEP 562 的模块级 `__getattr__` 懒加载，
    不要写顶层 import。
"""