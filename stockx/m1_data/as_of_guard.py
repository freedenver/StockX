"""stockx/m1_data/as_of_guard.py — Point-in-time（时点）读取强制校验

【01 模块定位】
  层归属：M1 数据层的横切守卫（guard），不取数、不落盘，只校验入参时点。
  上游依赖：仅标准库 datetime / functools / typing。
  下游引用：所有读取历史数据的函数都应装饰 @as_of_read_only 或显式调用 enforce_as_of()。
  一句话原则：任何数据读取都必须携带 as_of 时点 —— 禁止用最新数据回填历史截面。

【02 作用与目的】
  这是整个金字塔架构中最重要的横切关注点：
  没有它，幸存者偏差（survivorship bias）与前视偏差（look-ahead bias）
  对 M7 验证层完全不可见 —— 回测曲线会好看，但实盘必然失效。
  本模块把「必须传时点」从口头约定升级为运行期硬失败（fail-fast）。

【03 输入 / 输出】
  输入：as_of（datetime.date 或 None）。
  输出：校验通过的 date 对象；非法入参一律抛 ValueError，不返回哨兵值。
  装饰器 as_of_read_only 用于包裹读取函数，把 as_of 参数前置校验后再调用原函数。

【04 校验规则（逐条硬性，违者 ValueError）】
  1. as_of 不得为 None —— 无时点即无时点口径。
  2. as_of 必须是 date 对象 —— 字符串日期有歧义（格式/时区/口径），一律拒收。
  3. as_of 不得是 datetime —— datetime 自带时分秒，与日线口径不匹配，
     调用方须先 .date() 显式截断，避免隐式取整带来的口径漂移。
  4. as_of 不得晚于今天 —— 未来日期必然引入前视偏差。

【05 限制与已知缺陷】
  - 只校验「传入的时点是否合法」，**不校验**下游 SQL 是否真的按该时点过滤。
    装饰器无法阻止函数内部改用 MAX(date) 取最新数据，属约定之外的漏洞。
  - 未来日期判断用 date.today()（本机时区），跨时区或服务器时钟漂移会误判。
  - 不处理交易日历：传入周末/节假日的合法日期不会被拒，
    该日无数据时由下游按 SSM 10-20 的 90 日回退口径处理。
  - 装饰器只校验 as_of 位置参数/关键字参数是否存在，不校验其命名，
    改签名后可能静默失效（见 as_of_read_only 实现）。
  - 本模块不做任何缓存或统计，无法在报告中汇总「有多少次读取漏传时点」。

【06 维护指引】
  - 新增读取函数 → 必须装饰 @as_of_read_only 或首行调用 enforce_as_of()。
  - 禁止放宽本模块的四条校验；确需放宽须走 SSM 50 章变更程序并记入 CHANGELOG。
  - 本模块禁止引入 pandas / duckdb 等重依赖，保持零成本可被任何层引用。
"""
from __future__ import annotations

from datetime import date, datetime
from functools import wraps
from typing import Callable


def enforce_as_of(as_of: date | None) -> date:
    """校验并返回 as_of 时点。

    Args:
        as_of: 时点日期。不得为 None、不得是未来、不得是字符串或 datetime。

    Returns:
        校验通过的 date 对象（原样返回，不做任何转换）。

    Raises:
        ValueError: as_of 为 None、为未来日期、或类型不是 date 时抛出。
    """
    if as_of is None:
        raise ValueError(
            "as_of is required for point-in-time reads. "
            "Reading without as_of introduces look-ahead bias."
        )
    if not isinstance(as_of, date):
        raise ValueError(
            f"as_of must be a date object, got {type(as_of).__name__}. "
            f"String dates are ambiguous — always pass datetime.date objects."
        )
    # datetime 是 date 的子类，必须在其之后单独判定，否则会被上面 isinstance 放行
    if isinstance(as_of, datetime):
        raise ValueError(
            f"as_of must be a date object, not a datetime. "
            f"Use as_of.date() to convert."
        )
    if as_of > date.today():
        raise ValueError(
            f"as_of {as_of} is in the future. "
            f"Point-in-time reads must not use future dates."
        )
    return as_of


def as_of_read_only(func: Callable) -> Callable:
    """装饰器：强制被装饰函数收到合法的 as_of 时点。

    适用于任何读历史数据、且必须 point-in-time 安全的函数。
    被装饰函数**必须**存在名为 as_of 的关键字参数。

    示例：
        @as_of_read_only
        def read_bars(symbols, as_of=None):
            ...

    Raises:
        ValueError: as_of 缺失、非法或为未来日期。

    注意：本实现只从 kwargs 取 as_of（见 05 节缺陷 4）——
    若调用方以位置参数传入 as_of，校验会被绕过并因取到 None 而误报。
    """
    @wraps(func)
    def wrapper(*args, **kwargs):
        # 只查关键字参数：位置参数形式的 as_of 无法在此识别
        as_of = kwargs.get("as_of", None)
        enforce_as_of(as_of)
        return func(*args, **kwargs)
    return wrapper