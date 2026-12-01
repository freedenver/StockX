"""stockx/m3_factors/pipeline.py — 因子标准化管道（M3 因子层 · 预处理）

【01 模块定位】
  层归属：M3 因子层 · 预处理（把原始因子转成可合成、可比较的截面分值）。
  上游依赖：numpy / pandas（纯计算，不访问数据库）。
  下游引用：M4 模型层（合成前的统一预处理）、M5（打分排序前的最后一道加工）。
  一句话原则：管道按固定顺序执行「去极值 → 缺失填充 → 标准化 → 行业中性化 →
  市值中性化」，**顺序不可颠倒** —— 行业中性化是截面回归，残差量纲取决于输入量纲，
  故必须排在标准化之后。

【02 作用与目的】
  五个步骤各自解决的问题：
    WINSORIZE（去极值）    —— 裁剪分位外的极端值，防止单点异常主导截面
    FILL_NA（缺失填充）    —— 用截面中位数填补，保证后续回归样本完整
    STANDARDIZE（标准化）  —— z 分数，统一量纲使不同因子可加权相加
    INDUSTRY_NEUTRALIZE    —— 减去行业内均值，剥离行业系统性偏差
    MARKET_CAP_NEUTRALIZE  —— 对 log(市值) 做 OLS 取残差，剥离市值暴露

  为什么必须中性化：不中性化时，任何因子都会隐式携带行业与市值的暴露，
  合成后的得分实际是「大市值/某行业」的代理，而非因子本身的信息。

【03 输入 / 输出】
  winsorize(factor, lower, upper) → Series（同索引）
  fill_na_median(factor) → Series（无 NaN）
  standardize(factor) → Series（均值≈0、std≈1）
  industry_neutralize(factor, industry_map) → Series（行业内残差）
  market_cap_neutralize(factor, market_caps) → Series（对 log 市值回归的残差）
  run_pipeline(factor, industry_map=..., market_caps=...) → Series（五步串联）
  FactorPipeline(steps) + validate_order() → bool（仅做顺序校验，不执行）

【04 关键口径】
  - 步骤顺序由 PipelineStep 枚举的整数值固化（WINSORIZE=0 … MARKET_CAP_NEUTRALIZE=4），
    值越小越先执行；`FactorPipeline(steps)` 只校验顺序，**不会**自动重排。
  - 去极值默认分位 1% / 99%（winsorize_lower / winsorize_upper）。
  - 标准化用样本标准差（ddof=1）；std < 1e-12 视为常数序列，返回全 0。
  - 行业中性化要求行业内样本 ≥ 3，否则该行业**跳过**（保持原值不中性化）。
  - 市值中性化要求有效公共样本 ≥ 10，否则直接返回原值（不中性化）。
  - 无 industry_map / market_caps 时，对应步骤整体跳过（非报错）。

【05 限制与已知缺陷】
  - **FILL_NA 用中位数填充与 fail-closed 冲突**：SSM 10-10 要求缺失即不通过，
    而本管道把缺失当作「截面中位」—— 语义上是给缺失值一个中性分。
    本管道属**打分加工**而非**准入闸门**，两套口径并存是项目现状；
    若在闸门路径上复用本管道会造成「缺数据也能过闸」，禁止这样使用。
  - 行业中性化用「行业均值相减」近似哑变量回归，只去掉截距项，
    **不去掉行业内的斜率差异**（严格做法是行业×因子交互回归）。
  - 行业中性化对未分类标的保持原值，等于让其携带原始（未中性化）暴露，
    与已中性化的标的不可比。
  - 市值中性化是单变量 OLS，**未做稳健回归**，极端市值点会显著拉动 beta。
  - 市值中性化只对 `common` 索引回填残差，非公共索引保留原（已中性化）值 ——
    同一输出序列里混有两种口径。
  - `market_cap_neutralize` 未处理市值为 0 或负数（log 会产生 -inf / NaN）。
  - `industry_neutralize` 的循环对每个行业做一次全索引扫描（O(行业数×股票数)），
    大池上较慢；可用 groupby 向量化。
  - `FactorPipeline` 只校验顺序，无任何执行入口；`run_pipeline` 才是实际执行者，
    两者职责分离易被误认为「构造 FactorPipeline 就会跑管道」。

【06 维护指引】
  - 新增步骤 → 在 PipelineStep 枚举末尾追加（**禁止**插到中间，会改变既有顺序语义），
    并在 run_pipeline 内对应位置接入。
  - 修改去极值分位 → 属因子口径变更，需重跑 M7 IC 并记录 docs/CHANGELOG.md。
  - 禁止在闸门（hard_constraints）路径复用本管道（原因见 05 节第一条）。
"""
from __future__ import annotations

from enum import Enum, auto
from typing import Sequence

import numpy as np
import pandas as pd


# ============================================================================
# 管道步骤枚举（顺序即语义）
# ============================================================================

class PipelineStep(Enum):
    """因子标准化管道的步骤枚举。

    整数值即执行顺序（0 最先）。禁止插入到中间：新增步骤一律追加在末尾，
    否则会改变既有步骤的相对顺序语义。
    """
    WINSORIZE = 0
    FILL_NA = 1
    STANDARDIZE = 2
    INDUSTRY_NEUTRALIZE = 3
    MARKET_CAP_NEUTRALIZE = 4


# ============================================================================
# 各步骤实现
# ============================================================================

def winsorize(
    factor: pd.Series,
    lower: float = 0.01,
    upper: float = 0.99,
) -> pd.Series:
    """按分位裁剪极端值（去极值）。

    参数:
        factor: 按 symbol 索引的因子值。
        lower / upper: 下/上分位边界，默认 1% / 99%。

    常数序列（唯一值 ≤ 1）直接返回副本，避免分位相等导致 clip 无意义。
    """
    # 唯一值 ≤ 1 说明截面无差异，裁剪无意义且会浪费计算
    if factor.nunique() <= 1:
        return factor.copy()

    lo = factor.quantile(lower)
    hi = factor.quantile(upper)
    # 只压边界，不改变中间分布形状
    result = factor.clip(lower=lo, upper=hi)
    result.name = factor.name
    return result


def fill_na_median(factor: pd.Series) -> pd.Series:
    """用截面中位数填补缺失值。

    全为 NaN 时填 0（无中位数可用的兜底）。
    注意：本步骤与 SSM 10-10 fail-closed 冲突，仅适用于打分加工路径（见模块 05 节）。
    """
    result = factor.copy()
    if result.isna().all():
        # 全缺失：无中位数可用，退化为 0
        result[:] = 0.0
    else:
        median_val = result.median()
        result.fillna(median_val, inplace=True)
    result.name = factor.name
    return result


def standardize(factor: pd.Series) -> pd.Series:
    """z 分数标准化：减均值、除样本标准差（ddof=1）。

    标准差 < 1e-12 视为常数序列，返回全 0（避免除零放大噪声）。
    """
    std = factor.std(ddof=1)
    if std < 1e-12:
        return pd.Series(0.0, index=factor.index, name=factor.name)
    result = (factor - factor.mean()) / std
    result.name = factor.name
    return result


def industry_neutralize(
    factor: pd.Series,
    industry_map: dict[str, str],
) -> pd.Series:
    """行业内去均值（行业中性化）。

    对每只票取「因子值 − 所属行业均值」，等价于对行业哑变量回归后取残差
    （只去截距，不去斜率差异，见模块 05 节）。

    **必须在 standardize() 之后调用**：残差量纲取决于输入量纲。

    行业内样本 < 3 的行业直接跳过（样本不足无法估计行业效应）；
    未分类标的保持原值（携带未中性化暴露）。
    """
    result = factor.copy()

    for ind in set(industry_map.values()):
        ind_symbols = [s for s in factor.index if industry_map.get(s) == ind]
        # 行业内样本过少：不估计行业效应，保持原值
        if len(ind_symbols) < 3:
            continue  # Too few stocks to estimate industry effect
        ind_mean = factor[ind_symbols].mean()
        result[ind_symbols] = factor[ind_symbols] - ind_mean

    result.name = factor.name
    return result


def market_cap_neutralize(
    factor: pd.Series,
    market_caps: pd.Series,
) -> pd.Series:
    """市值中性化：对 log(市值) 做单变量 OLS，取残差。

    residual = factor − (alpha + beta·log(market_cap))。
    **必须在 industry_neutralize() 之后调用**。

    公共样本 < 10 时不做中性化（直接返回原值副本）。
    """
    # 对齐索引：只对两边都存在的标的做回归
    common = factor.index.intersection(market_caps.index)
    if len(common) < 10:
        return factor.copy()

    x = np.log(market_caps[common].values)
    y = factor[common].values

    # 单变量 OLS 解析解：y = alpha + beta·x + epsilon
    x_mean = x.mean()
    y_mean = y.mean()
    beta = np.sum((x - x_mean) * (y - y_mean)) / np.sum((x - x_mean) ** 2)
    alpha = y_mean - beta * x_mean

    residuals = y - (alpha + beta * x)
    result = factor.copy()
    # 只回填公共索引；其余位置保留中性化前的值（口径混用，见模块 05 节）
    result[common] = residuals
    result.name = factor.name
    return result


# ============================================================================
# 管道运行器
# ============================================================================

class FactorPipeline:
    """有序因子标准化管道。

    强制顺序：winsorize → fill_na → standardize → industry_neutralize →
    market_cap_neutralize。

    注意：本类只持有步骤清单与顺序校验，**不执行任何计算**；
    实际执行入口是模块级函数 run_pipeline()。
    """

    def __init__(self, steps: Sequence[PipelineStep] | None = None):
        # 未指定时取枚举定义顺序（即规范顺序）
        self.steps = list(steps) if steps else list(PipelineStep)

    def validate_order(self) -> bool:
        """校验步骤是否按枚举值非递减排列（即没有把后面的步骤提到前面）。

        返回 True 表示顺序合法；False 表示存在逆序。
        """
        for i in range(1, len(self.steps)):
            if self.steps[i].value < self.steps[i - 1].value:
                return False
        return True


def run_pipeline(
    factor: pd.Series,
    *,
    industry_map: dict[str, str] | None = None,
    market_caps: pd.Series | None = None,
    winsorize_lower: float = 0.01,
    winsorize_upper: float = 0.99,
) -> pd.Series:
    """执行完整五步管道。

    执行顺序（固化，不可颠倒）：
      1. 去极值（裁剪分位外极端值）
      2. 缺失填充（截面中位数）
      3. 标准化（z 分数）
      4. 行业中性化（去行业均值）
      5. 市值中性化（去 log 市值暴露）

    可选步骤 4、5 在未提供对应入参时整体跳过（不报错）。
    """
    result = winsorize(factor, lower=winsorize_lower, upper=winsorize_upper)
    result = fill_na_median(result)
    result = standardize(result)
    # 行业中性化依赖外部行业映射；缺省则跳过
    if industry_map:
        result = industry_neutralize(result, industry_map)
    # 市值中性化依赖外部市值序列；缺省则跳过
    if market_caps is not None:
        result = market_cap_neutralize(result, market_caps)
    return result