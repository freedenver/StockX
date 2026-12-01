"""stockx/m1_data/__init__.py — M1 数据层包入口（对外统一导出面）

【01 模块定位】
  层归属：M1 数据层 · 包入口（re-export 门面，不含任何逻辑）。
  下游引用：M2 及以上各层通过 `from stockx.m1_data import ...` 取常量与存储实现。

【02 作用与目的】
  把 M1 对外真正需要的 6 个符号集中导出，使上层无需关心 M1 内部的
  config / schemas / storage 三级目录结构。一句话原则：
  数据层只做「获取、清洗、落盘」——不计算任何与策略相关的判断，
  唯一产出是一组 schema 稳定、可被 SQL 直接查询的本地表。

【03 输入 / 输出】
  无函数。导出：DataType（数据类型枚举）、DUCKDB_PATH（库路径）、
  SOURCE_MIN_INTERVALS（各源最小请求间隔）、ALL_SCHEMAS（全部表定义）、
  TABLE_WATERMARK（水位表定义）、DuckDBStorage（写入门面）。

【04 关键口径】
  - 导出面即契约面：新增导出必须同步 __all__，否则 `import *` 取不到。
  - 本文件禁止出现任何计算逻辑或副作用（不得在此建连接、建表、读文件）。

【05 限制与已知缺陷】
  - 导入本包即连带导入 storage.duckdb（pandas / duckdb 依赖），
    纯常量消费方也会付出完整导入开销，无法做到「只取常量」。
  - 未导出 as_of_guard / views / migrate，需按完整路径单独引用。

【06 维护指引】
  - 新增对外符号 → 在此 import 并写入 __all__，同时在 docs/architecture.md 登记。
  - 禁止在此放任何初始化副作用（连接、建表、环境变量修改）。
"""
from .config import DUCKDB_PATH, SOURCE_MIN_INTERVALS
from .schemas import DataType, ALL_SCHEMAS, TABLE_WATERMARK
from .storage.duckdb import DuckDBStorage

__all__ = [
    "DataType",
    "DUCKDB_PATH",
    "SOURCE_MIN_INTERVALS",
    "ALL_SCHEMAS",
    "TABLE_WATERMARK",
    "DuckDBStorage",
]