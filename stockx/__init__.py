"""stockx/__init__.py — 金字塔架构量化系统包入口（契约 + 注册表 + 懒加载引导）

【01 模块定位】
  层归属：M1–M8 分层架构的**顶层包入口**（契约层与注册表的统一出口）。
  上游依赖：`stockx/contracts.py`（10 个抽象契约）、`stockx/registries.py`
           （三张注册表 + 注册/取用函数）。
  下游引用：所有 `stockx.m*` 子包、`main.py`、`stockx/pipeline.py`、
          以及一切 `import stockx` 的调用方。

  金字塔四层递进问题（本包的架构纲领）：
    顶层：在哪些股票中选？         → M2 股票池（可插拔哲学家筛选器）
    二层：候选集里谁更好？         → M3 因子 + M4 模型
    三层：排序能否变成可执行持仓？ → M5 组合 + M6 风控
    四层：这个结论可信吗？         → M7 验证
    底座：M1 数据层（可重复、可追溯的本地数据仓库）+ M8 可观测性（监控管道健康）

  三张注册表：
    `DATA_SOURCE_REGISTRY` — 数据源
    `FILTER_REGISTRY`      — 哲学家筛选器
    `FACTOR_REGISTRY`      — 因子
  扩展铁律：**新增模块 = 新增一个文件 + 一次注册，不修改已有代码**（依赖倒置）。

【02 作用与目的】
  两件事：
    1. **重导出契约与注册表**：让调用方只需 `import stockx` 即可拿到
       `DataSource` / `UniverseFilter` / `FILTER_REGISTRY` 等，无需记住子模块路径；
    2. **提供 `bootstrap()` 显式引导**：把所有数据源与筛选器模块 import 一次，
       触发它们**在模块顶层自注册**（副作用式注册）。

  为什么默认不自动注册（懒加载设计）：
    `import stockx` 时若立刻导入 `pytdx` / `duckdb` / `numpy` 等重依赖，
    任何只想要一个契约类的脚本（如单元测试）都会被拖慢甚至因缺依赖失败。
    故**默认只加载轻量的契约与注册表**，重依赖推迟到 `bootstrap()`。

【03 输入 / 输出】
  `import stockx` → 暴露：10 个契约类、3 张注册表、6 个注册/取用函数。
  `stockx.bootstrap()` → 无返回值；副作用 = 注册表被填充。
  `__all__` 声明全部公开符号（契约 + 注册表 + 函数）。

【04 关键口径】
  - **`bootstrap()` 幂等**：Python 模块缓存保证第二次 import 无副作用，
    **可安全重复调用**；
  - **注册顺序不影响结果**：注册表按名索引，后注册者覆盖同名（需注意重名）；
  - **`# noqa: F401`**：所有 bootstrap 内的 import 都是**为了副作用**，
    不使用符号，故显式标注忽略「未使用导入」告警；
  - **`__all__` 是公开契约**：`from stockx import *` 只拿到声明内的符号，
    子模块（`m1_data` 等）**不在 `__all__` 内**，需显式 `import stockx.m1_data`。

【05 限制与已知缺陷】
  - **`bootstrap()` 是硬编码清单**：新增数据源 / 筛选器必须**手工**加一行 import，
    否则注册表为空 —— 与「新增文件即注册」的纲领存在落差（纲领只在
    `bootstrap()` 覆盖范围内成立）。
  - **`bootstrap()` 无错误隔离**：任一模块 import 失败即整次引导失败，
    无法「跳过坏模块继续注册其余」。
  - **重名覆盖无告警**：两个模块注册同名筛选器时，后者静默覆盖前者
    （`register_filter` 的行为，见 `registries.py`）。
  - **`bootstrap()` 不含全部 M 层模块**：当前只导入到 M7 的 `metrics` / `crossval`
    与 M8 的 `factor_health`，M3/M4/M5 的其余模块未在引导清单内。
  - **`__all__` 与 bootstrap 清单可能漂移**：两处需人工同步。

【06 维护指引】
  - 新增数据源 / 筛选器 / 因子 → **必须**同时加进 `bootstrap()` 的 import 清单
    并在 `__all__`（若需公开）中声明。
  - 若引导清单膨胀到难维护 → 改为扫描 `stockx/m*` 目录动态 import
    （但会牺牲「显式可控」的优点，需权衡）。
  - 契约变更 → 同步 `docs/architecture.md`（PRM 10-10）。
"""
from .contracts import (
    DataSource, DataStorage, UniverseFilter,
    Factor, Model, Monitor, MonitorResult, AlertChannel,
    PortfolioConstructor, RiskController, Validator,
)
from .registries import (
    DATA_SOURCE_REGISTRY, FILTER_REGISTRY, FACTOR_REGISTRY,
    register_data_source, register_filter, register_factor,
    get_data_source, get_filter, list_filters,
    resolve_source,
)

# Lazy registration: sources and filters register themselves on first import.
# Call stockx.bootstrap() to eagerly load all registered modules.
# This avoids heavy imports (pytdx, duckdb, numpy) at `import stockx` time.


def bootstrap():
    """Eagerly load and register all sources, filters, and other modules.

    Safe to call multiple times — imports are cached after first call.
    """
    from .m1_data.sources import pytdx as _pytdx  # noqa: F401
    from .m1_data.sources import tencent as _tencent  # noqa: F401
    from .m2_universe.filters import graham as _graham  # noqa: F401
    from .m2_universe.filters import buffett_munger as _bmg  # noqa: F401
    from .m2_universe.filters import lynch_garp as _lynch  # noqa: F401
    from .m2_universe.filters import fisher_growth as _fisher  # noqa: F401
    from .m2_universe.filters import dalio_risk_tag as _dalio  # noqa: F401
    from .m2_universe.filters import trend_follower as _trend  # noqa: F401
    from .m2_universe.filters import dividend_low_vol as _div  # noqa: F401
    from .m3_factors import value_factors as _vf  # noqa: F401
    from .m3_factors import quality_factors as _qf  # noqa: F401
    from .m3_factors import momentum_factors as _mf  # noqa: F401
    from .m4_models import composite as _m4  # noqa: F401
    from .m5_portfolio import allocators as _m5a  # noqa: F401
    from .m5_portfolio import rebalance as _m5r  # noqa: F401
    from .m6_risk import constraints as _m6  # noqa: F401
    from .m7_validation import metrics as _m7m  # noqa: F401
    from .m7_validation import crossval as _m7c  # noqa: F401
    from .m8_observability import factor_health as _m8  # noqa: F401

__all__ = [
    # Contracts
    "DataSource", "DataStorage", "UniverseFilter",
    "Factor", "Model", "Monitor", "MonitorResult", "AlertChannel",
    "PortfolioConstructor", "RiskController", "Validator",
    # Registries
    "DATA_SOURCE_REGISTRY", "FILTER_REGISTRY", "FACTOR_REGISTRY",
    "register_data_source", "register_filter", "register_factor",
    "get_data_source", "get_filter", "list_filters",
    "resolve_source",
]