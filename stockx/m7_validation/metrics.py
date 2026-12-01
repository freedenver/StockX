"""stockx/m7_validation/metrics.py — 策略验证指标（M7 验证层 · 绩效度量）

【01 模块定位】
  层归属：M7 验证层 · 绩效度量（把收益序列折算成可信度指标）。
  上游依赖：组合日收益序列、可选的基准日收益序列（纯计算，不访问数据库）。
  下游引用：`full_report()` 的 verdict 供报告层 / 人工评审判断策略是否可用。
  一句话原则：验证层**不优化、不做决策** —— 只给结论打可信度分数。

【02 作用与目的】
  八类指标，覆盖收益、风险、形态三个视角：
    收益类：annualized_return / calmar_ratio / information_ratio / excess_return
    风险类：annualized_volatility / sharpe_ratio / sortino_ratio / max_drawdown /
            max_drawdown_duration
    分布类：win_rate / profit_loss_ratio / skewness / kurtosis
  `full_report()` 汇总全部指标，并给出 4 项简单 pass/fail 启发式判断。

【03 输入 / 输出】
  各指标函数：`pd.Series`（日收益，小数形式）→ `float`
  rolling_sharpe(returns, window=252) → `pd.Series`（滚动夏普，供可视化）
  full_report(portfolio_returns, benchmark_returns=None, ...) → `dict`
     键含全部指标 + `verdict`（sharpe_ok / calmar_ok / mdd_below_30pct /
     win_rate_above_50pct 四项布尔）。

【04 关键口径】
  - 收益一律按**小数**输入（0.05 = 5%），年化周期默认 252 个交易日。
  - 年化收益用**几何年化**：`(1+r).prod() ** (252/n) - 1`，n 为样本长度。
  - 夏普用**超额收益**口径：先扣 `risk_free / periods_per_year` 再取均值/标准差。
  - 最大回撤用净值曲线（`(1+r).cumprod()`）的峰谷跌幅，返回**负值**（如 −0.32）。
  - Sortino 只用**下行样本**的标准差（`excess[excess<0].std()`）。
  - 无下行样本且均值为正时返回 `inf`；均值非正时返回 0。
  - 盈亏比在无亏损样本时返回 `inf`（无亏损 ≠ 无限好，见 05 节）。
  - verdict 阈值：夏普 > 0.5、Calmar > 0.5、|MDD| < 30%、胜率 > 50%（硬编码）。

【05 限制与已知缺陷】
  - **`inf` 会污染下游数值**：sortino_ratio / calmar_ratio / profit_loss_ratio 在
    「无下行 / 无回撤 / 无亏损」时返回 `inf`，写入 JSON 报告会变成非标准 `Infinity`，
    且任何后续比较（如 `inf > 0.5`）都会误判为优秀 —— 样本过短时最易触发。
  - **`full_report` 的 verdict 阈值是魔数**（0.5 / 0.30 / 0.50），未集中到常量区，
    违反 PRM 20-40；改阈值需逐个改函数体。
  - `sharpe_ratio` 中 `if excess.std() == 0` 用严格相等比较浮点，
    极接近 0 时会产生极大夏普（应改为 `< 1e-12` 阈值，与 pipeline.standardize 一致）。
  - `rolling_sharpe` 内硬编码 252（未使用 `periods_per_year` 参数化），
    且与其它函数的年化口径靠调用方自觉保持。
  - `max_drawdown_duration` 用 `in_dd.groupby(groups).sum()` 统计连续 True 个数，
    依赖布尔可加性；`drawdown < -1e-8` 的阈值是魔数。
  - `annualized_return` 对 `n < 1` 返回 0，但 `(1+r).prod()` 在含 −1 收益（−100%）时
    得 0，年化结果为 −1（正确），而含 `inf`/NaN 时未做防护。
  - 所有函数未处理 NaN：`returns` 含 NaN 会污染 mean/std/quantile 结果，
    上游必须先 dropna（本层不强制）。
  - 指标之间无一致性校验（如 Calmar 与 Sharpe 同时「通过」但 MDD 很大时无人报警）。
  - `full_report` 的基准对齐用 `pd.concat(...).dropna()`，取**交集**；
    若基准与组合交易日不同（如基准缺失某日），该日被整体丢弃，可能显著改变年化值。

【06 维护指引】
  - 新增指标 → 保持「pd.Series → float」单值签名，并在 full_report 中登记。
  - 修改 verdict 阈值 → 建议先收敛到模块顶部常量区（PRM 20-40），再同步 CHANGELOG。
  - 修复 inf 透出 → 改为返回 None 或大有限值，并在报告层显式标注「样本不足」。
"""
from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd


def annualized_return(returns: pd.Series, periods_per_year: int = 252) -> float:
    """几何年化收益率：由区间累计净值折算到年度。

    公式：(1+r) 的连乘 ^ (252/n) − 1。
    注意 n < 1 时返回 0（空序列无定义），未处理 NaN/inf 入参（见模块 05 节）。
    """
    total = (1 + returns).prod()
    n = len(returns)
    if n < 1:
        return 0.0
    return float(total ** (periods_per_year / n) - 1)


def annualized_volatility(returns: pd.Series, periods_per_year: int = 252) -> float:
    """年化波动率：日收益标准差 × √252（平方根法则）。"""
    return float(returns.std() * np.sqrt(periods_per_year))


def sharpe_ratio(
    returns: pd.Series,
    risk_free: float = 0.02,
    periods_per_year: int = 252,
) -> float:
    """年化夏普比率 = 超额收益均值 / 超额收益标准差 × √252。

    risk_free 为**年化**无风险利率，需先折算成单期（除以 periods_per_year）再扣减。
    """
    # 单期超额收益：年化无风险利率折算到日频
    excess = returns - risk_free / periods_per_year
    # 严格相等比较浮点，见模块 05 节
    if excess.std() == 0:
        return 0.0
    return float(excess.mean() / excess.std() * np.sqrt(periods_per_year))


def sortino_ratio(
    returns: pd.Series,
    risk_free: float = 0.02,
    periods_per_year: int = 252,
) -> float:
    """Sortino 比率：只用下行波动率作分母。

    无下行样本时返回 inf（若均值为正）或 0，inf 会污染下游（见模块 05 节）。
    """
    excess = returns - risk_free / periods_per_year
    # 只取亏损样本作为下行风险代理
    downside = excess[excess < 0]
    if len(downside) == 0 or downside.std() == 0:
        return float("inf") if excess.mean() > 0 else 0.0
    return float(excess.mean() / downside.std() * np.sqrt(periods_per_year))


def max_drawdown(returns: pd.Series) -> float:
    """最大回撤：净值曲线相对历史峰值的最大跌幅（返回负值）。"""
    cumulative = (1 + returns).cumprod()
    peak = cumulative.cummax()
    drawdown = (cumulative - peak) / peak
    return float(drawdown.min())


def max_drawdown_duration(returns: pd.Series) -> int:
    """最大回撤持续期（连续处于回撤状态的最长交易日数）。"""
    cumulative = (1 + returns).cumprod()
    peak = cumulative.cummax()
    drawdown = (cumulative - peak) / peak
    # 标记处于回撤的交易日（-1e-8 用于过滤浮点噪声）
    in_dd = drawdown < -1e-8
    if not in_dd.any():
        return 0
    # 用「布尔变化点」累加编号，把连续回撤切成若干段
    groups = (in_dd != in_dd.shift()).cumsum()
    # 每段内 True 个数求和（布尔可加）
    durations = in_dd.groupby(groups).sum()
    return int(durations.max())


def calmar_ratio(
    returns: pd.Series,
    periods_per_year: int = 252,
) -> float:
    """Calmar 比率 = 年化收益 / |最大回撤|。

    无回撤时返回 inf（若年化收益为正）或 0，inf 会污染下游（见模块 05 节）。
    """
    ann_ret = annualized_return(returns, periods_per_year)
    mdd = max_drawdown(returns)
    if mdd == 0:
        return float("inf") if ann_ret > 0 else 0.0
    return ann_ret / abs(mdd)


def win_rate(returns: pd.Series) -> float:
    """胜率：正收益期数占总期数的比例。"""
    if len(returns) == 0:
        return 0.0
    return float((returns > 0).sum() / len(returns))


def profit_loss_ratio(returns: pd.Series) -> float:
    """盈亏比 = 平均盈利 / |平均亏损|。

    无亏损样本时返回 inf —— 样本过短时极易触发（见模块 05 节）。
    """
    gains = returns[returns > 0]
    losses = returns[returns < 0]
    if len(gains) == 0:
        return 0.0
    if len(losses) == 0:
        return float("inf")
    return float(gains.mean() / abs(losses.mean()))


def information_ratio(
    portfolio_returns: pd.Series,
    benchmark_returns: pd.Series,
    periods_per_year: int = 252,
) -> float:
    """信息比率 = 超额收益均值 / 超额收益标准差 × √252（相对基准的主动管理效率）。"""
    excess = portfolio_returns - benchmark_returns
    if excess.std() == 0:
        return 0.0
    return float(excess.mean() / excess.std() * np.sqrt(periods_per_year))


def rolling_sharpe(
    returns: pd.Series,
    window: int = 252,
    risk_free: float = 0.02,
) -> pd.Series:
    """滚动夏普序列（供可视化；注意此处 252 为硬编码，见模块 05 节）。"""
    excess = returns - risk_free / 252
    return excess.rolling(window).mean() / excess.rolling(window).std() * np.sqrt(252)


def full_report(
    portfolio_returns: pd.Series,
    benchmark_returns: pd.Series | None = None,
    risk_free: float = 0.02,
    periods_per_year: int = 252,
) -> dict:
    """汇总生成完整验证报告（指标字典 + verdict 启发式判定）。

    有基准时额外输出 information_ratio / excess_return / benchmark_return；
    基准与组合按日期**取交集**对齐（见模块 05 节最后一条）。
    """
    report: dict = {}

    report["annualized_return"] = annualized_return(portfolio_returns, periods_per_year)
    report["annualized_volatility"] = annualized_volatility(portfolio_returns, periods_per_year)
    report["sharpe_ratio"] = sharpe_ratio(portfolio_returns, risk_free, periods_per_year)
    report["sortino_ratio"] = sortino_ratio(portfolio_returns, risk_free, periods_per_year)
    report["max_drawdown"] = max_drawdown(portfolio_returns)
    report["max_drawdown_duration"] = max_drawdown_duration(portfolio_returns)
    report["calmar_ratio"] = calmar_ratio(portfolio_returns, periods_per_year)
    report["win_rate"] = win_rate(portfolio_returns)
    report["profit_loss_ratio"] = profit_loss_ratio(portfolio_returns)

    # 收益分布形态（偏度 / 峰度，用于判断尾部风险与正态假设偏离）
    report["skewness"] = float(portfolio_returns.skew())
    report["kurtosis"] = float(portfolio_returns.kurtosis())

    # 区间累计收益
    report["cumulative_return"] = float((1 + portfolio_returns).prod() - 1)

    # 基准相对指标（仅在提供基准时计算）
    if benchmark_returns is not None:
        aligned = pd.concat(
            [portfolio_returns, benchmark_returns], axis=1, keys=["portfolio", "benchmark"]
        ).dropna()
        if not aligned.empty:
            report["information_ratio"] = information_ratio(
                aligned["portfolio"], aligned["benchmark"], periods_per_year
            )
            report["excess_return"] = annualized_return(
                aligned["portfolio"] - aligned["benchmark"], periods_per_year
            )
            report["benchmark_return"] = annualized_return(
                aligned["benchmark"], periods_per_year
            )

    # 简单通过 / 不通过启发式（阈值为硬编码魔数，见模块 05 节）
    report["verdict"] = {
        "sharpe_ok": report["sharpe_ratio"] > 0.5,
        "calmar_ok": report["calmar_ratio"] > 0.5,
        "mdd_below_30pct": abs(report["max_drawdown"]) < 0.30,
        "win_rate_above_50pct": report["win_rate"] > 0.50,
    }

    return report