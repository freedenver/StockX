"""data_manager/storage/base.py — 存储适配层抽象基类（BaseStorage）

【01 模块定位】
  层归属：v3 架构「数据域」· 存储适配层（落盘契约定义）。
  上游依赖：`schemas.DataType` / `DataTypeMeta`、pandas。
  下游实现：`storage/csv_store.CsvStorage`、`storage/sql_store.SqlStorage`。
  一句话原则：**源适配层（sources）负责「怎么取」，存储适配层（storage）负责
  「怎么落」，两者靠 `DataTypeMeta` 的元信息解耦。**

【02 作用与目的】
  定义 4 个必须实现的存储能力，让 `data_manager/core.py` 可以对存储后端无感知：
    - `save()`      写入（返回写入后的总行数，用于水位推进）；
    - `load()`      读取（支持按 code + 日期区间过滤）；
    - `last_date()` 取某标的的「已落盘最新日期」（增量同步的起点依据）；
    - `exists()`    判断是否已有该标的 / 该类型的数据。

  设计要点：
    - **纯抽象**：本模块不含任何实现，仅声明契约；`name` 是后端标识字符串。
    - **元信息驱动**：所有方法都收 `DataTypeMeta`，由它告诉存储层
      「主键是什么、日期列叫什么、是否按股票分文件、更新模式是增量还是全刷」。
    - **kwargs 兜底**：每个方法都有 `**kwargs`，允许具体实现扩展参数
      而不破坏契约（如 `code` 在 `save` 里是 kwargs 而非显式参数）。

【03 输入 / 输出】
  `save(data_type, meta, df, **kwargs) -> int`
    输入：数据类型的枚举、该类型的元信息、待落盘 DataFrame、`code`（可选）；
    输出：落盘后的总行数（**注意：语义是「总量」而非「本次写入量」**）。
  `load(data_type, meta, code="", start="", end="", **kwargs) -> DataFrame`
    输出：过滤后的 DataFrame（无数据时返回空表，不抛异常）。
  `last_date(data_type, meta, code="") -> str | None`
    输出：`YYYY-MM-DD` 字符串或 None（无数据 / 无日期列 / 读取失败）。
  `exists(data_type, meta, code="") -> bool`

【04 关键口径】
  - **`save` 返回值的语义是「落盘后的总行数」**，不是「本次新增行数」。
    水位记录器（`data_manager/updater.py`）若按此值推进会误判；
    真实增量应以 `last_date()` 为准。
  - **`code` 在 `save` 里走 kwargs**：调用方必须写 `save(..., code=xxx)`，
    位置参数传不进去（契约不对称，见 05 节）。
  - **`exists` 的语义是「是否有任何数据」**，不保证数据完整 / 不过期。
  - **`last_date` 是增量同步唯一可信起点**（配合 PRM 20-30 的 90 日回退）。

【05 限制与已知缺陷】
  - **`save` 与 `load` 的 `code` 参数形态不对称（严重）**：`save` 的 `code` 在
    `**kwargs` 里，`load` 的 `code` 是显式位置参数。实现类里
    `save` 用 `kwargs.get("code", "")`、`load` 用形参，容易调用错位。
  - **`save` 返回值语义模糊**：CSV 实现返回 `len(combined)`（总量），
    SQL 实现返回 `len(sub_df)`（本次批量），**两个后端语义不一致**。
    调用方无法通过返回值判断「本次新增多少」。
  - **`last_date` 返回 `str` 而非 `date`**：类型退化，下游需再解析。
  - **无删除 / 清空能力**：`BaseStorage` 没有 `delete()` / `truncate()`，
    历史脏数据无法通过契约层清理，只能绕过存储层直连。
  - **无事务 / 批量原子性约束**：契约层不规定「部分失败」行为，
    实现类可能写一半就返回，造成水位与数据不一致。
  - **`DataTypeMeta` 未在此校验**：若 `meta.code_column` / `date_column`
    为空，各方法行为由实现类自由决定（可能静默返回空）。
  - **`exists` 无法区分「表存在但为空」与「表不存在」**：两者都返回 False。

【06 维护指引】
  - **新增存储后端**：继承 `BaseStorage`，实现 4 个抽象方法 + 设 `name`，
    并在 `data_manager/core.py` 的存储选择处登记。
  - **修改契约前**：先查 `core.py` 与 `updater.py` 的调用点，
    尤其 `save` 的返回值语义（当前两后端不一致，改动需同步两处）。
  - 如需删除能力 → 在契约层新增 `delete()` 抽象方法（属破坏性变更，
    需同步改所有实现）。
  - 建议未来把 `save` 的 `code` 提升为显式关键字参数，消除不对称。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd

from ..schemas import DataType, DataTypeMeta


class BaseStorage(ABC):
    """存储后端抽象基类：定义 save / load / last_date / exists 四件套契约。"""

    name: str = ""

    @abstractmethod
    def save(self, data_type: DataType, meta: DataTypeMeta,
             df: pd.DataFrame, **kwargs) -> int:
        """落盘数据，返回**落盘后的总行数**（语义见模块 04 节）。

        `code` 需通过 kwargs 传入（如 `save(..., code="600000")`）。
        """
        ...

    @abstractmethod
    def load(self, data_type: DataType, meta: DataTypeMeta,
             code: str = "", start: str = "", end: str = "",
             **kwargs) -> pd.DataFrame:
        """读取数据，按 code + 日期区间过滤；无数据返回空表（不抛异常）。"""
        ...

    @abstractmethod
    def last_date(self, data_type: DataType, meta: DataTypeMeta,
                  code: str = "") -> str | None:
        """取已落盘的最新日期（`YYYY-MM-DD`）；无数据 / 无日期列返回 None。

        这是增量同步唯一可信起点。
        """
        ...

    @abstractmethod
    def exists(self, data_type: DataType, meta: DataTypeMeta,
               code: str = "") -> bool:
        """判断是否已有该类型（或该标的）的任何数据（不保证完整 / 新鲜）。"""
        ...