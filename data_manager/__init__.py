"""data_manager/__init__.py — v3 数据层包入口（懒加载门面）

【01 模块定位】
  层归属：v3 架构「数据域」包入口（data_manager 子系统的公开导出面）。
  上游依赖：同包内 core / schemas / updater（**仅在首次访问属性时才导入**）。
  下游引用：根目录同步脚本、`analyzer` 上层编排。
  一句话原则：**包入口用 PEP 562 的模块级 `__getattr__` 做懒加载，
  避免 `import data_manager` 就把 pandas / akshare / pytdx 全部拖进来。**

【02 作用与目的】
  对外暴露三个符号，且都按需导入：
    - `DataManager`      → 懒加载 `core.DataManager`（同步编排器）
    - `DataType` / `DATA_TYPES` → 懒加载 `schemas`
    - `UpdateTracker`    → 懒加载 `updater.UpdateTracker`（更新水位记录）
  好处：只 import 包名不触发重量级依赖（akshare / pytdx 首次导入常达数百毫秒）。

【03 输入 / 输出】
  无输入；通过 `__getattr__` 动态返回上述符号。
  未登记的名字一律抛 `AttributeError`（**不做兜底返回 None**）。

【04 关键口径】
  - 只支持 `from data_manager import DataManager` 与 `data_manager.DataType` 两种写法；
    `from data_manager import *` **不生效**（本文件未定义 `__all__`）。
  - 未登记属性抛 `AttributeError` 并带模块名与属性名，便于定位拼写错误。

【05 限制与已知缺陷】
  - **未定义 `__all__`**：IDE 无法补全、`import *` 无效，公开面只能靠读代码。
  - **无类型标注 / 无 stub**：懒加载使静态检查器（mypy / pyright）无法推断
    `DataManager` 等符号的类型，类型安全在入口处即断链。
  - **每次属性访问都走 `__getattr__`**：虽然 Python 会缓存模块属性（首次导入后
    该名字不写回 `globals()`，因此**每次访问都重复执行分支判断**），
    属轻微性能损耗，且行为依赖 CPython 的模块属性查找实现。
  - **`DataType` / `DATA_TYPES` 分支嵌套较深**：可读性差，容易在新增符号时改错。
  - **`AttributeError` 消息是自造的**，与标准模块提示格式不同，
    部分工具链（如 hasattr 探测）能识别但提示语不统一。

【06 维护指引】
  - 新增导出符号 → 在 `__getattr__` 增加一条分支，并**建议同时补 `__all__`**。
  - 若需要静态类型 → 引入 `data_manager/__init__.pyi`（stub），
    或在 `TYPE_CHECKING` 分支下写 `from .core import DataManager` 等真实导入。
  - 保持「不写回 globals()」的现状：一旦写回，懒加载语义会变成一次性缓存，
    后续 monkeypatch / 重载行为会变化，改动前须评估测试影响。
"""


def __getattr__(name):
    """模块级懒加载（PEP 562）：按需导入重依赖，未登记名字抛 AttributeError。"""
    if name == "DataManager":
        from .core import DataManager
        return DataManager
    if name in ("DataType", "DATA_TYPES"):
        from .schemas import DataType, DATA_TYPES
        # 注意：一次导入两个符号，再按请求名返回其一
        if name == "DataType":
            return DataType
        return DATA_TYPES
    if name == "UpdateTracker":
        from .updater import UpdateTracker
        return UpdateTracker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")