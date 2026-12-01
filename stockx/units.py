"""stockx/units.py — 跨表单位口径的唯一真相源（PRM 20-30 不得各消费方各自硬编码）

【01 模块定位】
  层归属：M1 数据层 · 口径约定（纯常量 + 纯函数，无 I/O、无外部依赖）。
  上游依赖：无（只依赖标准库）。
  下游引用：任何跨表混算的模块 —— 股息率、市值分档、财务金额对账。
  一句话原则：**单位差异只允许在本模块表达一次，其他地方一律引用常量。**

【02 作用与目的】
  库内三套金额单位长期共存，历史上反复踩坑：
    - `adj_factors.cash_div` 是「每 10 股派现」，直接除股价会把股息率放大 10 倍；
    - `valuation.total_mv / circ_mv` 是「亿元」，与 `financials_raw.value`（元）混算会差 1e8；
    - `bars_1d.amount` 是「元」，而选股阈值常以「亿元」书写。
  把换算收敛到这里，让「除以 10」「除以 1e8」这类魔数有名字、可检索、可测试。

【03 输入 / 输出】
  输入：原始值（float 或可转 float 的值，None 需调用方先行过滤）。
  输出：换算后的 float。

【04 关键口径】
  - `CASH_DIV_PER_SHARES = 10.0`：`cash_div` 的分母是「每 10 股」，故每股分红 = cash_div ÷ 10。
  - `YI = 1e8`：1 亿元 = 1e8 元。
  - 股息率（小数口径）= 近 12 个月 Σ(cash_div) ÷ 10 ÷ 现价；若要百分数再 ×100。
  - 市值（亿元）→ 市值（元）= × YI；反向 ÷ YI。
  - **方向约定**：函数名一律「目标单位结尾」，`cash_div_to_per_share` 表示输出每股。

【05 限制与已知缺陷】
  - 只处理单位，不做缺失值语义：入参 None 时返回 None（不抛错、不填零），
    由调用方决定是跳过还是按缺失处理（PRM 20-30 fail-closed）。
  - 不处理「税前 / 税后」差异：`cash_div` 为税前口径，实际到手需按持有期扣税，
    本模块不建模（属策略层职责）。

【06 维护指引】
  - 新增单位差异 → 在此加常量 + 一个 to_ / from_ 函数，并在【04】登记。
  - 修改口径 → 必须同步 `stockx/m1_data/schemas.py` 对应表的 description，
    并全局搜索 `1e8` 与 `/ 10` 有无其他硬编码遗漏。
"""
from __future__ import annotations

# ============================================================================
# 常量
# ============================================================================

#: `adj_factors.cash_div` 的分红分母：源端（pytdx get_xdxr_info）按「每 10 股」披露
CASH_DIV_PER_SHARES = 10.0

#: 1 亿元 = 1e8 元；`valuation.total_mv` / `circ_mv` 即以亿元为单位
YI = 1e8


# ============================================================================
# 换算函数（None 透传，不抛错）
# ============================================================================

def cash_div_to_per_share(cash_div: float | None) -> float | None:
    """「每 10 股派现」→「每股派现」。

    Args:
        cash_div: `adj_factors.cash_div` 原值（每 10 股，税前，元）。

    Returns:
        每股分红（元）；入参为 None 时返回 None。

    Example:
        >>> cash_div_to_per_share(45.0)   # 10 派 45 元
        4.5
    """
    if cash_div is None:
        return None
    return cash_div / CASH_DIV_PER_SHARES


def dividend_yield_pct(
    cash_div_sum: float | None,
    price: float | None,
) -> float | None:
    """近 12 个月「每 10 股派现之和」+ 现价 → 股息率百分数。

    这条链路最容易出错：`cash_div_sum / price` 会得到 10 倍高估的值。

    Args:
        cash_div_sum: 近 12 个月 Σ(`adj_factors.cash_div`)，每 10 股口径。
        price: 最新收盘价（元）。

    Returns:
        股息率（百分数，如 4.51 表示 4.51%）；任一入参缺失或 price<=0 时返回 None。

    Example:
        >>> dividend_yield_pct(100.0, 22.16)   # 一年累计 10 派 100 元，股价 22.16
        4.5126...
    """
    if cash_div_sum is None or price is None or price <= 0:
        return None
    per_share = cash_div_to_per_share(cash_div_sum)
    return per_share / price * 100.0


def mv_yi_to_yuan(mv_yi: float | None) -> float | None:
    """市值「亿元」→「元」。

    Args:
        mv_yi: `valuation.total_mv` 原值（亿元）。

    Returns:
        市值（元）；入参为 None 时返回 None。
    """
    if mv_yi is None:
        return None
    return mv_yi * YI


def yuan_to_yi(value: float | None) -> float | None:
    """金额「元」→「亿元」。

    Args:
        value: 以元为单位的金额（如 `financials_raw.value`、`bars_1d.amount`）。

    Returns:
        金额（亿元）；入参为 None 时返回 None。
    """
    if value is None:
        return None
    return value / YI
