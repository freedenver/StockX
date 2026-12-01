"""stockx/m1_data/storage/__init__.py — 存储实现集合（包入口）

【01 模块定位】
  层归属：M1 数据层 · 存储子包入口。
  下游引用：pipeline / sync 脚本通过 `DuckDBStorage` 写入各业务表。

【02 作用与目的】
  导出存储写入门面。当前只有 DuckDB 一种实现；设计上保留多实现可能
  （如测试用内存实现），故用子包而非单文件承载。

【03 输入 / 输出】
  无函数。导出：DuckDBStorage（DuckDB 写入门面，含各表 upsert 方法）。

【04 关键口径】
  - 存储层只负责「写入 + 建表」，不承担清洗与业务判断（清洗在源实现 / transform 层）。
  - 本包不做连接管理：连接由 stockx/db.py 的 get_connection() 提供（PRM 20-10）。

【05 限制与已知缺陷】
  - 导入即连带导入 duckdb / pandas，开销较大。
  - 未导出 schemas 与 config，需按完整路径引用。

【06 维护指引】
  - 新增存储后端 → 在此 import 并写入 __all__，并在 architecture.md 登记归属层。
"""
from .duckdb import DuckDBStorage

__all__ = ["DuckDBStorage"]