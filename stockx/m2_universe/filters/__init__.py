"""stockx/m2_universe/filters/__init__.py — 哲学家筛选器集合入口（M2 股票池 · 子包）

【01 模块定位】
  层归属：M2 股票池层 · filters 子包入口（导出面 + 注册副作用触发点）。
  上游依赖：本包下各筛选器模块（graham / buffett_munger / lynch_garp /
        fisher_growth / dalio_risk_tag / trend_follower / dividend_low_vol）。
  下游引用：stockx/m2_universe/core.py（UniverseBuilder 按名取池）、
        测试与运维脚本（直接 import 类）。
  一句话原则：每位哲学家都是一个独立的、可配置、可注册的 UniverseFilter。

【02 作用与目的】
  本文件承担两件事：
    1. **导出面**：把各筛选器类集中暴露（__all__ 显式声明，便于静态检查）。
    2. **注册副作用**：import 各模块时，其模块底部的 `FILTER_REGISTRY[name] = instance`
       会执行 —— 因此「import 本包」等价于「把全部哲学家装入注册表」。
  扩展方式：新增一位哲学家 = 新增一个文件（内含自注册）+ 在此处补一行 import
  与一条 __all__ 条目。不修改主程序、不修改现有筛选器。

【03 输入 / 输出】
  无函数。输入为各子模块 import，输出为类名集合与 FILTER_REGISTRY 内容。

【04 关键口径】
  - 筛选器名（注册键）与类名**不是**一一对应：如 TrendFollowerFilter → 'trend_follower'，
    DividendLowVolFilter → 其 name 由模块内定义。取池一律用注册键，不用类名。
  - FisherTagSet 是辅助标签集，**不是筛选器**，不参与 FILTER_REGISTRY。
  - 各筛选器判定逻辑的唯一实现位置：
      策略类（trend / dividend）→ stockx/strategy_screens.py
      哲学家类（graham / buffett / lynch / fisher / dalio）→ 各文件内 _screen_* 方法
    （SSM 25-60 只约束策略类；哲学家类目前各自实现，属已知口径分散）。

【05 限制与已知缺陷】
  - 导入即注册（副作用），因此「只想用某一个筛选器」也必须触发全部模块 import，
    任一模板块 import 期异常会连带整个包不可用。
  - 各筛选器的 name 字符串与类名映射需人工核对，新增时容易漏改 __all__。
  - 本文件不做任何参数校验与依赖检查，storage=None 的筛选器会静默返回空集。

【06 维护指引】
  - 新增筛选器 → ① 新文件内实现类 + 模块底部自注册；② 此处补 import 与 __all__；
    ③ 在 docs/architecture.md 的模块登记表补一行。
  - 删除筛选器 → 三处同步删除，避免 __all__ 指向不存在的名字。
"""
from .graham import GrahamDefensiveFilter, GrahamNCAVFilter
from .buffett_munger import BuffettMungerFilter, MungerAntiPatternFilter
from .lynch_garp import LynchGARPFilter
from .fisher_growth import FisherGrowthFilter, FisherTagSet
from .dalio_risk_tag import DalioRiskTagFilter, DalioAllWeatherFilter
from .trend_follower import TrendFollowerFilter
from .dividend_low_vol import DividendLowVolFilter

__all__ = [
    "GrahamDefensiveFilter",
    "GrahamNCAVFilter",
    "BuffettMungerFilter",
    "MungerAntiPatternFilter",
    "LynchGARPFilter",
    "FisherGrowthFilter",
    "FisherTagSet",
    "DalioRiskTagFilter",
    "DalioAllWeatherFilter",
    "TrendFollowerFilter",
    "DividendLowVolFilter",
]