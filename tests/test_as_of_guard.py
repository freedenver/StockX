"""tests/test_as_of_guard.py — M1 数据层 point-in-time（as_of）强制守卫回归测试

【01 模块定位】
  层归属：验证域 · M1 数据层守卫（`stockx/m1_data/as_of_guard.py`）。
  上游依赖：`pytest`、`datetime.date` / `datetime`。
  下游引用：被 `pytest tests/` 收集；无其它模块依赖本文件。
  一句话原则：**历史截面禁止用最新数据回填** —— 本文件把这条口径固化为可执行断言。

【02 作用与目的】
  锁定 `enforce_as_of()` 与 `@as_of_read_only` 装饰器的四类行为：
    1. `as_of=None` 必须抛 `ValueError("as_of is required")`；
    2. `as_of` 为未来日期必须抛（匹配 "future"）；
    3. `as_of` 必须是 `datetime.date` 对象，字符串 / `datetime` 一律拒绝；
    4. 合法过去日期必须静默通过。
  目的：防止后续重构把守卫降级为「告警放行」，导致回测出现未来信息泄漏。

【03 输入 / 输出】
  输入：无外部数据；全部为内存构造的日期对象与被包装的假读函数。
  输出：pytest 断言结果（全绿 = 守卫生效）。

【04 关键口径】
  - **类型口径**：只接受 `datetime.date`；`datetime.datetime` 虽是 `date` 子类
    但同样拒绝（用例显式覆盖），避免时间戳语义混入截面日期比较。
  - **未来判定**：以系统当天为界，用例取 `date(2126, 1, 1)` 保证长期有效。
  - **异常文案即契约**：断言使用 `match="as_of is required"` / `"future"` /
    `"must be a date object"`，守卫实现改文案会直接打红 —— 属有意为之的契约锁定。
  - **装饰器透传**：合法日期调用时，`as_of` 必须原样传入被包装函数
    （用例断言 `result["as_of"] == date(2024, 6, 15)`）。

【05 限制与已知缺陷】
  - **未覆盖「回退窗口内取数」路径**：只验证参数入口，未验证 `LOOKBACK_DAYS`
    回退后仍缺失时是否按 fail-closed 处理（SSM 10-10 / 10-20）。
  - **未覆盖装饰器对 kwargs 透传**：`as_of_read_only` 只测了 `as_of` 位置 / 关键字入参，
    未测被包装函数签名含 `**kwargs` 时的行为。
  - **未覆盖多层包装**：同一函数被 `as_of_read_only` 与其它装饰器叠加时的顺序效应未验证。
  - **未来日期用例依赖系统时钟**：若运行环境时钟被回拨到 2126 年之后该用例会失效。

【06 维护指引】
  - 修改 `as_of_guard.py` 的异常文案 → 同步本文件 `match=` 字符串。
  - 新增守卫（如「as_of 不得早于库内最早交易日」）→ 在此追加用例，一断言一用例。
  - 运行：`python -m pytest tests/test_as_of_guard.py -q`。
"""
from __future__ import annotations

from datetime import date

import pytest


class TestAsOfGuard:
    """as_of parameter must be enforced at data access layer.

    Requirements doc says:
    "任何数据读取都必须携带 as_of 时点，禁止用最新数据回填历史截面。"
    """

    def test_as_of_required_on_read(self):
        """Reading historical data without as_of must raise ValueError."""
        from stockx.m1_data.as_of_guard import enforce_as_of

        with pytest.raises(ValueError, match="as_of is required"):
            enforce_as_of(None)

    def test_as_of_not_future(self):
        """as_of must not be in the future."""
        from stockx.m1_data.as_of_guard import enforce_as_of

        future = date(2126, 1, 1)
        with pytest.raises(ValueError, match="future"):
            enforce_as_of(future)

    def test_as_of_valid_passes(self):
        """Valid as_of (past date) must pass silently."""
        from stockx.m1_data.as_of_guard import enforce_as_of

        past_date = date(2024, 6, 15)
        try:
            enforce_as_of(past_date)
        except ValueError:
            pytest.fail("enforce_as_of() raised ValueError on valid date")

    def test_as_of_must_be_date_type(self):
        """as_of must be a date object, not string or datetime."""
        from stockx.m1_data.as_of_guard import enforce_as_of

        with pytest.raises(ValueError, match="must be a date object"):
            enforce_as_of("2024-01-15")

        from datetime import datetime
        with pytest.raises(ValueError, match="must be a date object"):
            enforce_as_of(datetime(2024, 1, 15))


class TestAsOfReadOnlyDecorator:
    """@as_of_read_only decorator must wrap any function that reads data."""

    def test_decorator_rejects_missing_as_of(self):
        """Calling wrapped function without as_of must raise."""
        from stockx.m1_data.as_of_guard import as_of_read_only

        @as_of_read_only
        def read_some_data(as_of=None, symbols=None):
            return {"data": "ok"}

        with pytest.raises(ValueError, match="as_of is required"):
            read_some_data()

    def test_decorator_rejects_string_as_of(self):
        """Decorator must reject non-date as_of."""
        from stockx.m1_data.as_of_guard import as_of_read_only

        @as_of_read_only
        def read_some_data(as_of=None, symbols=None):
            return {"data": "ok"}

        with pytest.raises(ValueError, match="must be a date object"):
            read_some_data(as_of="2024-01-15")

    def test_decorator_allows_valid_date(self):
        """Decorator must pass through with valid date."""
        from stockx.m1_data.as_of_guard import as_of_read_only

        @as_of_read_only
        def read_some_data(as_of=None, symbols=None):
            return {"data": "ok", "as_of": as_of}

        result = read_some_data(as_of=date(2024, 6, 15))
        assert result["as_of"] == date(2024, 6, 15)