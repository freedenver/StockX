"""stockx/m2_universe/__init__.py — M2 股票池层入口（导出面）

【01 模块定位】
  层归属：M2 股票池层 · 包入口（仅做导出，不含逻辑）。
  上游依赖：stockx/m2_universe/core.py（UniverseBuilder）。
  下游引用：M3 因子计算、M5 组合构建、v3 UniverseFilter 适配层、CLI/脚本。
  一句话原则：股票池模块不判断「哪只股票会涨」——只判断「哪只股票属于某一种
  可理解的投资哲学所允许的范围」。它是候选集的收敛器，不是收益的预测器。

【02 作用与目的】
  把 M2 层的对外可见面收敛为单一符号 UniverseBuilder，避免上层跨文件深引用
  （`stockx.m2_universe.core.UniverseBuilder`），也避免上层误以为存在包级函数式 API。

  正确用法（注意：包级**没有** get_universe 函数，必须经 UniverseBuilder 调用）:
      from stockx.m2_universe import UniverseBuilder
      symbols = UniverseBuilder.get_universe("graham", as_of=date.today())

  注意：import 本包**不会**自动加载哲学家筛选器。筛选器注册发生在
  `stockx.m2_universe.filters` 被 import 时（其各模块底部自注册）。
  若只 import 本包就调用 get_universe，会因注册表为空而抛 KeyError。

【03 输入 / 输出】
  无函数。输出为 __all__ 中的类名（当前仅 UniverseBuilder）。

【04 关键口径】
  - 池 id（universe_id）是**注册键**（如 'graham' / 'buffett_munger' / 'trend_follower'），
    不是类名；注册键与类名映射由各筛选器模块的 name 属性决定。
  - as_of 必须显式传入，禁止隐式取最新截面（point-in-time 要求）。
  - 筛选器装载顺序：先 import filters 子包 → 再用 UniverseBuilder 取池。

【05 限制与已知缺陷】
  - 原 docstring 示例写 `from stockx.m2_universe import get_universe`，
    但本包并未导出该函数（也不存在包级同名函数），照抄会 ImportError。
    已在 02 节改为经 UniverseBuilder 调用的正确示例。
  - 入口不触发 filters 子包 import，注册表可能为空；调用方需自行保证装载顺序。
  - 导出面只暴露类，不暴露便捷函数，调用方需自行封装。

【06 维护指引】
  - 若确需包级便捷函数 → 在 core.py 增加模块级函数并在此处导出，同时更新 __all__
    与本文档示例，禁止只改示例不改导出。
  - 新增对外符号 → 同步 __all__ 与 docs/architecture.md 的模块登记表。
"""
from .core import UniverseBuilder

__all__ = ["UniverseBuilder"]