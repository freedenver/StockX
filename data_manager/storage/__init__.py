"""data_manager/storage/__init__.py — 存储适配层子包入口（仅作包标记）

【01 模块定位】
  层归属：v3 架构「数据域」· 存储适配层子包。
  上游依赖：无（本文件不 import 具体存储实现）。
  下游引用：`data_manager/core.py` 通过显式 `from .storage.csv_store import CsvStorage`
  等语句取具体后端。

【02 作用与目的】
  仅用于把 `data_manager/storage/` 标记为 Python 包，**不导出任何符号**。
  与 `sources/__init__.py` 同理：具体后端（csv / sql）各有自己的第三方依赖
  （`sql_store` 依赖 sqlite3，`csv_store` 只依赖 pandas），
  统一在此 import 会造成「只想用 CSV 也被迫加载 SQL 后端」的耦合。

【03 输入 / 输出】
  无。空包，import 后不产生任何副作用。

【04 关键口径】
  - 新增存储后端时**不需要**在此处登记，由 `core.py` 按 `storage` 参数选择。
  - 契约定义在 `storage/base.py`，本包内所有实现必须继承 `BaseStorage`。

【05 限制与已知缺陷】
  - 无已知缺陷。
  - 风险提示：同 `sources/__init__.py`，禁止在此写顶层 import。

【06 维护指引】
  - **保持为空**。需要统一门面时用 PEP 562 懒加载。
"""