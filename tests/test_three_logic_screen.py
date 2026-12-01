"""tests/test_three_logic_screen.py — 三逻辑选股器的价格计算与筛选边界回归测试

【01 模块定位】
  层归属：验证域 · 应用层 `three_logic_screen.py`。
  上游依赖：`pytest`、`pandas`、`stockx.db.connect`（真实库冒烟）。
  下游引用：被 `pytest tests/` 收集；改动三套逻辑的阈值或价格算法时以此文件为门禁。
  一句话原则：三套逻辑可以调参，但「止损在入场之下、目标在入场之上、盈亏比与阈值一致」
  这三条不变式不允许被破坏。

【02 作用与目的】
  分三层锁定：
    1. **入场区间**：现价贴近技术锚时按现价给区间；远离技术锚时改为等回踩；
    2. **止损/目标不变式**：stop < entry_low < entry_high < target，rr 与价差一致，
       且止损与入场距离不小于 STOP_MIN_GAP_*（避免被日常波动扫掉）；
    3. **筛选边界**：合成标的满足全部条件时命中，任一硬条件越界时淘汰；
       大盘闸门关闭时 C 逻辑必须返回空（空仓也是仓位）。
  另含真实库冒烟：取最新交易日跑通 `screen_a/b/c`，命中标的全部满足价格不变式。

【03 输入 / 输出】
  输入：合成 `pandas.Series`（价格方案）与两行 `DataFrame`（筛选边界）；
        真实库用例读取 `data/db/stockx.duckdb`，库不存在则 `pytest.skip`。
  输出：断言结果。

【04 关键口径】
  - `_entry_zone(close, anchor, gap)`：`close <= anchor*(1+gap)` 返回 `[close*0.97, close*1.01]`；
    否则返回 `[anchor*1.02, anchor*1.05]`（等回踩）；
  - A 止损 = `min(近60日低点, ma120*0.97, entry_high*0.96)`；
  - B 止损 = `min(ma120*0.95, 近60日低点, entry_high*0.96)`；
  - C 止损 = `min(max(当日低点, close*0.95), close*0.97)`；
  - 风险回报比 = `(target - entry_high) / (entry_high - stop)`。

【05 限制与已知缺陷】
  - 合成用例只覆盖价格与判定分支，不覆盖 SQL 口径（`build_features` 的表连接与单位），
    后者由真实库冒烟间接验证；
  - 真实库冒烟依赖当日截面，命中数量随数据推进变化，故只断言「不变式」不断言「只数」。

【06 维护指引】
  - 改阈值：只改 `three_logic_screen.py` 顶部常量区，再同步本文件断言；
  - 运行：`python -m pytest tests/test_three_logic_screen.py -q`。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from stockx.db import DB_PATH
from three_logic_screen import (
    _entry_zone,
    base_universe,
    build_features,
    latest_trade_date,
    market_regime,
    price_plan_a,
    price_plan_b,
    price_plan_c,
    screen_a,
    screen_b,
    screen_c,
)

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


# ============================================================================
# 1 · 入场区间
# ============================================================================

def test_entry_zone_near_anchor_uses_current_price():
    """现价贴近技术锚（差距小于 gap）→ 按现价 ±3% 给区间。"""
    low, high = _entry_zone(close=10.0, anchor=9.8, gap=0.08)
    assert low == pytest.approx(9.7)
    assert high == pytest.approx(10.1)


def test_entry_zone_far_above_anchor_waits_for_pullback():
    """现价高出技术锚 20%（> gap）→ 区间下移到锚上方 2%~5%，即「等回踩」。"""
    low, high = _entry_zone(close=12.0, anchor=10.0, gap=0.08)
    assert low == pytest.approx(10.2)
    assert high == pytest.approx(10.5)
    assert high < 12.0


# ============================================================================
# 2 · 止损 / 目标不变式
# ============================================================================

def _row(**kw) -> pd.Series:
    base = dict(close=10.0, ma20=9.9, ma60=9.8, ma120=9.5, ma250=9.0,
                low60=9.2, low=9.6, high250=13.0, high60=9.9,
                eps_ttm=1.0, pe_med3y=15.0)
    base.update(kw)
    return pd.Series(base)


@pytest.mark.parametrize("plan,ref", [(price_plan_a, "entry_high"),
                                    (price_plan_b, "entry_high"),
                                    (price_plan_c, "close")])
def test_plan_invariants(plan, ref):
    """三套方案：止损 < 入场下沿 < 入场上沿 < 目标，且 rr 与价差一致。

    C 逻辑的盈亏比以**当日收盘价**（真实可成交价）为基准，
    A/B 以入场区上沿为基准 —— 这是三套逻辑唯一的口径差异，必须显式断言。
    """
    r = _row()
    p = plan(r)
    assert p["stop"] < p["entry_low"] < p["entry_high"] < p["target"]
    assert p["target2"] > p["entry_high"]
    base = p[ref] if ref in p else r[ref]
    expect_rr = (p["target"] - base) / (base - p["stop"])
    assert p["rr"] == pytest.approx(expect_rr)


def test_plan_stop_not_too_tight():
    """止损与入场至少隔 4%（A/B），避免被日常波动扫掉。"""
    r = _row(low60=9.99, low=9.99)      # 60 日低点紧贴现价
    for plan in (price_plan_a, price_plan_b):
        p = plan(r)
        assert p["entry_high"] - p["stop"] >= p["entry_high"] * 0.04 - 1e-9


def test_price_plan_c_stop_uses_tighter_of_day_low_and_5pct():
    """C：当日低点离现价更近时用当日低点，否则用 -5%；两者都不得少于 3% 缓冲。"""
    assert price_plan_c(_row(low=9.8))["stop"] == pytest.approx(9.7)   # max(9.8, 9.5) 再取 3% 缓冲
    assert price_plan_c(_row(low=8.0))["stop"] == pytest.approx(9.5)   # -5% 更近


# ============================================================================
# 3 · 筛选边界
# ============================================================================

def _universe_row(**kw) -> dict:
    """构造一行同时满足 A 与 B 全部条件的基准标的（只让被测项生效）。"""
    row = dict(
        symbol="000001", name="测试股", industry="测试", market="SH", status="1",
        list_date="2010-01-01", list_days=5000, is_st=0, st_flag=False,
        close=10.0, pct_chg=1.0, turn=2.0, vol=1e6, low=9.8, n_bars=250,
        ma20=9.9, ma60=9.8, ma120=9.6, ma250=9.4, high250=13.0, high60=9.9,
        low60=9.3, vol_ratio=1.0, dd250=16.0, ret60=-5.0, amt20=3.0,
        pe_ttm=15.0, pb_mrq=2.0, total_mv=300.0, circ_mv=300.0,
        pe_pct3y=0.20, pe_med3y=18.0, pe_n=700,
        div_ps=0.45, div_years3=3, div_yield=4.5,
        eps26=1.0, eps27=1.2, g_fwd=20.0, peg_fwd=0.75,
        roe=20.0, net_margin=15.0, gross_margin=40.0, revenue_growth=10.0,
        debt_ratio=40.0, current_ratio=1.5, ocf=1.2e9, np=1.0e9, ocf_np=1.2,
        flow5=0.5, flow20=0.8, unlock90=0.0, eps_ttm=0.667,
    )
    row.update(kw)
    return row


def _df(**kw) -> pd.DataFrame:
    return pd.DataFrame([_universe_row(**kw)])


CTX = {"dt": "2026-11-13", "regime_ok": True}


def test_screen_a_hits_clean_target():
    out = screen_a(_df(), CTX)
    assert len(out) == 1
    assert out.iloc[0]["rr"] >= 2.0


def test_screen_a_rejects_high_pe_and_single_year_dividend():
    assert screen_a(_df(pe_ttm=25.0), CTX).empty          # 估值越界
    assert screen_a(_df(div_years3=1), CTX).empty          # 一次性高股息
    assert screen_a(_df(dd250=2.0), CTX).empty             # 追高


def test_screen_b_two_lanes():
    """有分析师覆盖走增速车道；无覆盖时需更高 ROE + 更低分位。"""
    assert len(screen_b(_df(), CTX)) == 1
    no_fcast = _df(g_fwd=None, eps26=None, eps27=None, peg_fwd=None,
                   roe=22.0, pe_pct3y=0.15)
    out = screen_b(no_fcast, CTX)
    assert len(out) == 1 and out.iloc[0]["tag"] == "低估补偿"
    weak = _df(g_fwd=None, eps26=None, eps27=None, peg_fwd=None,
               roe=16.0, pe_pct3y=0.45)
    assert screen_b(weak, CTX).empty


def test_screen_b_rejects_bad_cash_conversion():
    assert screen_b(_df(ocf_np=0.3), CTX).empty


def test_screen_c_requires_breakout_and_volume():
    row = dict(pct_chg=5.0, vol_ratio=1.6, turn=6.0, flow5=0.5, ret60=10.0,
               close=10.0, high60=9.9, low=9.8)
    assert len(screen_c(_df(**row), CTX)) == 1
    assert screen_c(_df(**{**row, "close": 9.0}), CTX).empty      # 未突破
    assert screen_c(_df(**{**row, "vol_ratio": 1.0}), CTX).empty  # 量能不足


def test_screen_c_returns_empty_when_regime_closed():
    row = dict(pct_chg=5.0, vol_ratio=1.6, turn=6.0, flow5=0.5, ret60=10.0)
    assert screen_c(_df(**row), {**CTX, "regime_ok": False}).empty


# ============================================================================
# 4 · 真实库冒烟
# ============================================================================

@pytest.fixture(scope="module")
def real_snapshot():
    if not Path(DB_PATH).exists():
        pytest.skip("DuckDB 库不存在，跳过真实库冒烟")
    from stockx.db import connect
    with connect(read_only=True) as conn:
        dt = latest_trade_date(conn)
        regime = market_regime(conn, dt)
        df = build_features(conn, dt)
    return dt, regime, base_universe(df)


def test_real_screen_invariants(real_snapshot):
    """真实数据下，三套逻辑命中的每只票都必须满足价格不变式。"""
    dt, regime, base = real_snapshot
    assert len(base) > 100, f"{dt} 公共门槛后样本过少：{len(base)}"
    ctx = {"dt": dt, **regime}
    for tag, fn in (("A", screen_a), ("B", screen_b), ("C", screen_c)):
        out = fn(base, ctx)
        if out.empty:
            continue
        assert (out["stop"] < out["entry_low"]).all(), tag
        assert (out["entry_low"] < out["entry_high"]).all(), tag
        assert (out["entry_high"] < out["target"]).all(), tag
        assert (out["rr"] > 0).all(), tag
