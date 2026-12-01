"""tests/test_units.py — 跨表单位口径（cash_div 每10股 / total_mv 亿元）回归测试

【01 模块定位】
  层归属：验证域 · M1 数据层 `stockx/units.py`。
  上游依赖：`pytest`。
  下游引用：被 `pytest tests/` 收集；任何跨表金额/分红混算的改动以此文件为门禁。
  一句话原则：**「除以 10」和「除以 1e8」只能在这里出现一次，且必须被断言住。**

【02 作用与目的】
  锁死三类历史事故，防止回归：
    1. 股息率漏掉 ÷10 → 数值放大 10 倍（曾把 4.5% 显示成 45%）；
    2. `total_mv`（亿元）与 `financials_raw.value`（元）混算 → 差 1e8；
    3. None 被静默当 0 参与运算 → 产生「股息率 0%」这类伪结论（PRM 20-30 fail-closed）。

【03 输入 / 输出】
  输入：手算的已知值（10 派 45 元 = 每股 4.5 元等）。
  输出：断言结果。

【04 关键口径】
  - `cash_div` 是「每 10 股派现（元，税前）」，故每股 = cash_div / 10；
  - `total_mv` / `circ_mv` 是亿元，故元 = 亿元 × 1e8；
  - 入参 None 一律返回 None（不抛错、不填 0）。

【05 限制与已知缺陷】
  - 不含税金建模（持有期扣税属策略层）；
  - 不覆盖 SQL 侧的换算，SQL 由 `test_three_logic_screen.py` 的真实库冒烟间接验证。

【06 维护指引】
  - 新增单位 → 在 `stockx/units.py` 加常量与函数，并在本文件补一组「手算对照」用例；
  - 运行：`python -m pytest tests/test_units.py -q`。
"""
from __future__ import annotations

import pytest

from stockx.units import (
    CASH_DIV_PER_SHARES,
    YI,
    cash_div_to_per_share,
    dividend_yield_pct,
    mv_yi_to_yuan,
    yuan_to_yi,
)


class TestConstants:
    def test_cash_div_divisor(self):
        """cash_div 分母必须是 10（每 10 股），改成 1 会让所有股息率翻 10 倍。"""
        assert CASH_DIV_PER_SHARES == 10.0

    def test_yi(self):
        """1 亿元 = 1e8 元。"""
        assert YI == 1e8


class TestCashDiv:
    def test_ten_shares_45_yuan(self):
        """10 派 45 元 → 每股 4.5 元。"""
        assert cash_div_to_per_share(45.0) == pytest.approx(4.5)

    def test_zero(self):
        assert cash_div_to_per_share(0.0) == pytest.approx(0.0)

    def test_none_passthrough(self):
        """缺失必须透传 None，不能变 0（否则会算出「股息率 0%」的伪结论）。"""
        assert cash_div_to_per_share(None) is None

    def test_negative(self):
        """负数（数据异常）不做业务判断，只做纯换算，由调用方过滤。"""
        assert cash_div_to_per_share(-10.0) == pytest.approx(-1.0)


class TestDividendYield:
    def test_normal(self):
        """近一年累计「10 派 10 元」、股价 22.16 → 每股 1 元 → 1/22.16 = 4.5126%。"""
        assert dividend_yield_pct(10.0, 22.16) == pytest.approx(4.5126, abs=1e-3)

    def test_no_double_division(self):
        """反向保护：若实现里漏掉 ÷10，结果会是 45%+，此断言立刻失败。"""
        y = dividend_yield_pct(10.0, 22.16)
        assert y < 10.0, f"股息率 {y}% 明显是漏了 ÷10 的 10 倍高估"

    def test_zero_price_returns_none(self):
        """股价 0（停牌/缺失）不能除零，应返回 None。"""
        assert dividend_yield_pct(10.0, 0.0) is None

    def test_negative_price_returns_none(self):
        assert dividend_yield_pct(10.0, -1.0) is None

    def test_none_inputs(self):
        assert dividend_yield_pct(None, 22.16) is None
        assert dividend_yield_pct(10.0, None) is None

    def test_zero_dividend(self):
        """不分红 → 0.0（是「确定没有」，不是「不知道」，故不返回 None）。"""
        assert dividend_yield_pct(0.0, 22.16) == pytest.approx(0.0)


class TestMarketValue:
    def test_yi_to_yuan(self):
        """茅台 17941.92 亿 → 1.79e12 元。"""
        assert mv_yi_to_yuan(17941.92) == pytest.approx(1.794192e12)

    def test_yuan_to_yi_roundtrip(self):
        """来回换算必须回到原值（浮点容差内）。"""
        assert yuan_to_yi(mv_yi_to_yuan(17941.92)) == pytest.approx(17941.92)

    def test_none_passthrough(self):
        assert mv_yi_to_yuan(None) is None
        assert yuan_to_yi(None) is None

    def test_orders_of_magnitude(self):
        """亿元与元的量级差必须是 8 个数量级 —— 防止有人把 1e8 写成 1e6。"""
        assert mv_yi_to_yuan(1.0) == pytest.approx(100_000_000.0)
