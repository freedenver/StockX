"""stockx/registries.py — M1–M8 实现注册表（服务定位器）

【01 模块定位】
  层归属：横切的装配层（composition root 的一半），只被入口与编排层引用。
  上游依赖：stockx/contracts.py（仅用于类型标注，不导入任何实现）。
  下游引用：main.py / stockx/pipeline.py 通过 resolve_source()、get_filter() 取实现。
  设计原则（金字塔原理）：主程序不感知具体实现；新增模块 = 新文件 + 一次注册，
            不修改任何既有代码。

【02 作用与目的】
  把「名字 → 实现」的映射集中到五个注册表，使层间依赖倒置：
  入口只依赖名字与契约，具体实现可在启动时按配置装配与替换。
  这是本项目实现「换数据源不改业务代码」的唯一机制（PRM 20-20）。

【03 输入 / 输出】
  输入：注册时传入的 name 字符串与类 / 实例；解析时传入 name。
  输出：注册返回类本身（供装饰器用法）；解析返回**新实例**（数据源 / 因子 / 模型）
        或**既有单例实例**（筛选器 / 告警通道）。
  状态：全部为进程内模块级字典，无持久化、无并发保护。

【04 五张注册表（层 → 注册表 → 注册方式 → 解析语义）】
  M1 数据源  DATA_SOURCE_REGISTRY  @register_data_source(name)  每次解析 new 一个实例
  M2 筛选器  FILTER_REGISTRY       register_filter(instance)    解析返回同一实例（单例）
  M3 因子    FACTOR_REGISTRY       @register_factor(name)       每次解析 new 一个实例
  M4 模型    MODEL_REGISTRY        @register_model(name)        每次解析 new 一个实例
  M8 告警    ALERT_CHANNEL_REGISTRY register_alert_channel(ch)   解析返回同一实例（单例）
  另有 resolve_source() —— 未指定名字时取**第一个**注册的数据源。

【05 限制与已知缺陷】
  - resolve_source(None) 依赖「第一个注册者」的隐式插入顺序，即依赖 import 顺序。
    新增数据源若在更早的模块被导入，会静默改变默认源，属隐式行为。
    生产路径应显式传名字，禁止依赖默认。
  - FILTER_REGISTRY / ALERT_CHANNEL_REGISTRY 存的是**实例**而非类：
    注册即构造，构造期异常会中断导入；且状态被全局共享，测试间可能互相污染。
  - 数据源 / 因子 / 模型的解析每次都新建实例，无法复用连接或缓存；
    需要共享状态时须由调用方自行持有。
  - 注册表无注销接口（仅筛选器有 disable_filter），重复注册同名会覆盖旧值且无告警。
  - 全模块无锁：多线程 / 多进程场景下注册与解析不是线程安全的。
  - 本模块不校验实现是否满足契约（不做 isinstance 断言），注册了不合规的类也能通过。

【06 维护指引】
  - 新增实现 → 新建实现文件 + 在本文件对应分区注册一次，并在 docs/architecture.md 登记。
  - 删除实现 → 删除注册调用，同时清理 FILTER_REGISTRY 的实例构造点。
  - 禁止在本文件写业务逻辑、数据访问或配置读取。
"""
from __future__ import annotations

from .contracts import DataSource, UniverseFilter, Factor, Model, AlertChannel


# ============================================================================
# M1 数据源注册表
# ============================================================================
# 新增数据源 = 新增一个实现类 + 一次 register_data_source() 调用
DATA_SOURCE_REGISTRY: dict[str, type] = {}

def register_data_source(name: str):
    """装饰器：把 DataSource 实现类登记到 M1 数据源注册表。"""
    def decorator(cls):
        DATA_SOURCE_REGISTRY[name] = cls
        return cls
    return decorator

def get_data_source(name: str) -> DataSource:
    """按名字取数据源实例；未注册时抛 KeyError 并列出全部可用名字。"""
    cls = DATA_SOURCE_REGISTRY.get(name)
    if cls is None:
        raise KeyError(f"DataSource '{name}' not registered. Available: {list(DATA_SOURCE_REGISTRY)}")
    return cls()


# ============================================================================
# M2 哲学家筛选器注册表
# ============================================================================
# 新增哲学家 = 新增一个实现类 + 一次 register_filter() 调用
FILTER_REGISTRY: dict[str, UniverseFilter] = {}

def register_filter(filter_instance: UniverseFilter):
    """登记一个**已构造**的筛选器实例，键为其 name 属性（单例语义）。"""
    FILTER_REGISTRY[filter_instance.name] = filter_instance

def get_filter(name: str) -> UniverseFilter:
    """按名字取筛选器实例；未注册时抛 KeyError 并列出全部可用名字。"""
    f = FILTER_REGISTRY.get(name)
    if f is None:
        raise KeyError(f"UniverseFilter '{name}' not registered. Available: {list(FILTER_REGISTRY)}")
    return f

def list_filters() -> list[str]:
    """列出全部已登记筛选器名字。"""
    return list(FILTER_REGISTRY.keys())

def disable_filter(name: str) -> None:
    """从注册表移除筛选器；不存在时静默返回（幂等）。"""
    FILTER_REGISTRY.pop(name, None)


# ============================================================================
# M3 因子注册表 (Phase 3)
# ============================================================================
FACTOR_REGISTRY: dict[str, type] = {}

def register_factor(name: str):
    """装饰器：把 Factor 实现类登记到 M3 因子注册表（Phase 3 启用）。"""
    def decorator(cls):
        FACTOR_REGISTRY[name] = cls
        return cls
    return decorator


# ============================================================================
# M4 模型注册表 (Phase 3)
# ============================================================================
MODEL_REGISTRY: dict[str, type] = {}

def register_model(name: str):
    """装饰器：把 Model 实现类登记到 M4 模型注册表（Phase 3 启用）。"""
    def decorator(cls):
        MODEL_REGISTRY[name] = cls
        return cls
    return decorator


# ============================================================================
# M8 告警通道注册表
# ============================================================================
ALERT_CHANNEL_REGISTRY: dict[str, AlertChannel] = {}

def register_alert_channel(channel: AlertChannel):
    """登记一个**已构造**的告警通道实例，键为其 name 属性（单例语义）。"""
    ALERT_CHANNEL_REGISTRY[channel.name] = channel


# ============================================================================
# 便捷函数：服务定位器
# ============================================================================

def resolve_source(name: str | None = None) -> DataSource:
    """解析数据源实例。

    传名字 → 精确解析；不传名字 → 取**第一个**注册的数据源。
    注意：默认分支依赖注册顺序（即 import 顺序），属隐式行为（见 05 节缺陷 1），
    生产路径应显式传名字，禁止依赖默认。
    """
    if name is not None:
        return get_data_source(name)
    # 默认分支：取注册表中最早登记的数据源（顺序敏感，勿依赖）
    if DATA_SOURCE_REGISTRY:
        first_key = next(iter(DATA_SOURCE_REGISTRY))
        return get_data_source(first_key)
    raise RuntimeError("No DataSource registered. Call register_data_source() first.")