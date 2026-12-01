"""stockx/config.py — YAML 配置加载与模块开关访问器

【01 模块定位】
  层归属：横切的基础设施层，位于业务层之下、入口之上。
  上游依赖：仅标准库 Path/typing 与第三方 yaml（PyYAML）。
  下游引用：main.py、stockx/pipeline.py 及各层启动装配代码。
  一句话原则：配置层只负责从 YAML 读取并暴露结构化的 enable/disable 状态，
            不做任何策略判断，也不缓存全局单例。

【02 作用与目的】
  把「哪些模块 / 哪些筛选器开启、各自参数是多少」从代码中剥离到配置文件，
  使同一套代码可通过不同 config.yaml 跑不同组合，而不必改源码。
  本模块只做「读取 + 结构化访问」，把默认值与校验留给调用方。

【03 输入 / 输出】
  输入：config.yaml 路径（可省略，走自动发现）、dotted path 字符串。
  输出：dict（整份配置 / 子树 / 参数字典）、bool（开关状态）、list[str]（启用项名单）。
  无全局状态：不缓存解析结果，每次调用都传入 cfg，便于测试与多配置并存。

【04 配置结构约定（顶层键 → 用途）】
  modules.m1_data.enabled              → M1 数据层总开关
  modules.m2_universe.enabled          → M2 股票池总开关
  modules.m2_universe.filters.<name>.enabled  → 单个哲学家筛选器开关
  modules.m2_universe.filters.<name>.params   → 该筛选器的参数字典
  data.primary_source                  → 数据源名字（对应 registries 注册名）
  其余键按模块自行约定；本模块不校验键名是否存在，缺失一律回落 default。

【05 限制与已知缺陷】
  - 自动发现只尝试两个位置（CWD 的 config.yaml、包目录上一级的 config.yaml）；
    两者都没有即抛 FileNotFoundError，不做多级向上搜索，也不读环境变量。
  - 「解包顶层 stockx 键」仅在**该键是唯一顶层键**时生效；
    若 config.yaml 在 stockx 之外还写了别的顶层键，整份配置会原样返回，
    调用方的 modules.* 路径会静默失效（返回 default 而非报错）。
  - yaml.safe_load 返回空文件时为 None，此处用 `or {}` 兜底成空 dict，
    后续所有 get_config 都会返回 default —— 配置全空不会报错，属静默失败。
  - 所有访问器都不做类型校验：`enabled: "false"`（字符串）会被 bool() 判为 True。
  - 无 schema 校验、无键名拼写检查：dotted path 写错只会静默得到 default。
  - 不做热加载：配置文件改动需重启进程才生效。

【06 维护指引】
  - 新增配置项 → 同步更新项目根目录的 config.yaml 模板与 docs/architecture.md 说明。
  - 新增访问器 → 只做「读 + 结构化」，禁止在此写业务判断或默认阈值。
  - 阈值类数值禁止写进 config.yaml 作为唯一来源：限值唯一来源是
    stockx/hard_constraints.py 顶部常量区（PRM 20-40 / SSM 00 节）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """从 YAML 加载配置。

    Args:
        path: YAML 路径。为 None 时按下列顺序自动发现：
              1. 当前工作目录的 config.yaml
              2. 项目根的 config.yaml（stockx 包目录的上一级）

    Returns:
        解析后的配置 dict；若顶层只有 stockx 一个键，则返回其内部 dict。

    Raises:
        FileNotFoundError: 自动发现与显式路径都找不到文件时抛出。

    说明：本函数不做 schema 校验，也不缓存结果，每次调用都重新读盘。
    """
    if path is not None:
        config_path = Path(path)
    else:
        # 自动发现第 1 顺位：当前工作目录（便于就地覆盖配置做临时实验）
        cwd_config = Path.cwd() / "config.yaml"
        if cwd_config.exists():
            config_path = cwd_config
        else:
            # 自动发现第 2 顺位：项目根（stockx 包目录的上一级）
            stockx_dir = Path(__file__).parent
            project_root = stockx_dir.parent
            config_path = project_root / "config.yaml"

    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found at {config_path}. "
            f"Create config.yaml from the template in the project root."
        )

    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    # 解包顶层 "stockx" 键：仅当它是唯一顶层键时才解包（多顶层键时原样返回，见 05 节缺陷 2）
    if isinstance(raw, dict) and "stockx" in raw and len(raw) == 1:
        stockx_cfg = raw["stockx"]
        if isinstance(stockx_cfg, dict):
            return stockx_cfg
    return raw


# ---------------------------------------------------------------------------
# Config accessors
# ---------------------------------------------------------------------------

def get_config(cfg: dict, dotted_path: str, *, default: Any = None) -> Any:
    """按 dotted path 取嵌套配置值。

    示例：
        get_config(cfg, "data.primary_source")      → "pytdx"
        get_config(cfg, "nonexistent", default=42)  → 42

    路径中任一层缺失、或中途遇到非 dict 节点，都返回 default（不抛异常）。
    """
    keys = dotted_path.split(".")
    node: Any = cfg
    for key in keys:
        if isinstance(node, dict):
            node = node.get(key)
            if node is None:
                return default
        else:
            # 中途遇到非 dict（如字符串 / 列表）即视为路径不可达
            return default
    return node


def is_module_enabled(cfg: dict, module_name: str) -> bool:
    """判断某个顶层模块是否启用。

    Args:
        cfg: 已加载的配置 dict。
        module_name: 模块名，如 "m1_data"、"m2_universe"。

    Returns:
        True 表示启用。注意：缺失该键时默认 **False**（fail-closed，
        未声明即不启用），且不做字符串→布尔的语义转换（见 05 节缺陷 4）。
    """
    return bool(get_config(cfg, f"modules.{module_name}.enabled", default=False))


def is_filter_enabled(cfg: dict, filter_name: str) -> bool:
    """判断某个哲学家筛选器是否启用。

    Args:
        cfg: 已加载的配置 dict。
        filter_name: 筛选器名，如 "graham"、"buffett_munger"。

    Returns:
        True 表示启用；缺失默认 False（未声明即不启用）。
    """
    return bool(get_config(
        cfg, f"modules.m2_universe.filters.{filter_name}.enabled", default=False
    ))


def get_filter_params(cfg: dict, filter_name: str) -> dict:
    """取某个筛选器的参数字典。

    Args:
        cfg: 已加载的配置 dict。
        filter_name: 筛选器名，如 "graham"、"buffett_munger"。

    Returns:
        参数字典的**浅拷贝**（调用方可安全修改而不污染配置）；找不到时返回空 dict。
    """
    return dict(get_config(
        cfg, f"modules.m2_universe.filters.{filter_name}.params", default={}
    ) or {})


def enabled_filters(cfg: dict) -> list[str]:
    """列出全部已启用的哲学家筛选器名。

    Returns:
        启用名单；filters 节点缺失或结构不是 dict 时返回空列表（不抛异常）。
    """
    filters_node = get_config(cfg, "modules.m2_universe.filters", default={})
    if not isinstance(filters_node, dict):
        return []
    # 只认显式 enabled: true 的条目；无 enabled 键的条目视为未启用
    return [name for name, fc in filters_node.items()
            if isinstance(fc, dict) and fc.get("enabled", False)]