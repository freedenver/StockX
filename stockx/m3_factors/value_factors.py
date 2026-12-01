"""stockx/m3_factors/value_factors.py — 价值因子族（M3 因子层 · 估值维度）

【01 模块定位】
  层归属：M3 因子层 · 价值（value）维度因子。
  上游依赖：storage.read_valuation（M1 估值表）、base.normalize_factor、
        registries.FACTOR_REGISTRY。
  下游引用：M4 模型层（composite 按名合成）、M7 验证层（算 IC）。
  一句话原则：价值因子衡量「便宜程度」——低 PE / 低 PB / 低 PS 的股票得高分。

【02 作用与目的】
  把估值指标转成「同向可比」的因子值（越大越贵→越大越好）：
    pe_inverse（盈利收益率 E/P）、pb_inverse（账面市值比 B/P）、
    ps_inverse（市销率倒数 S/P）。
  取倒数的理由：PE 量纲是「倍数」，跨股票差异呈双曲线分布（PE 5 与 PE 100 之间
  的价差远大于 PE 15 与 PE 20），取倒数后 E/P 更接近线性，标准化时不会被极值主导。

  符号约定（M3 全局）：因子值越大 → 预期收益越高。故 PE 越低 → 1/PE 越大 → 得分越高。

【03 输入 / 输出】
  compute_one_day(symbols, as_of) → pd.Series（按 symbol 索引，已 rank 标准化到 [-1,1]）
  三个类 PEInverseFactor / PBInverseFactor / PSInverseFactor，实例化后注册到
  FACTOR_REGISTRY，注册键为 'pe_inverse' / 'pb_inverse' / 'ps_inverse'。

【04 关键口径】
  - 只用 pe_ttm / pb_mrq / ps_ttm 三个字段，均取 as_of 当日截面（point-in-time）。
  - 非正值（PE ≤ 0 亏损、PB ≤ 0 负净资产、PS ≤ 0）一律置 NaN，再**填充为截面最小值**。
    即：不合格标的拿「最便宜那一档」的分数 —— 这是刻意的惩罚设计。
  - 填充后再走 normalize_factor(method="rank")，因此最终输出是截面分位 [-1,1]。
  - 估值表当日为空时返回全 NaN 序列（保持索引对齐，不返回空 Series）。

【05 限制与已知缺陷】
  - **负 PE 填最小值即得最低分**的设计只保证「排序靠后」，但 rank 标准化的最低分
    并非 -1（同一分位多人共享），亏损公司之间无法进一步区分。
  - fill_val 在无任何有效样本时取 0.0，此时 1/PE 语义下的 0 是「收益率 0」，
    与「最差」等价，属可接受的兜底，但会与真实 0 收益样本混淆。
  - 三个类各自重复「读表 → set_index → 取列 → 取倒数 → 填充 → 标准化」流程，
    可抽公共函数（当前为复制粘贴式实现，改口径需改三处）。
  - `set_index("symbol")` 假设估值表无重复 symbol；若有重复行会抛 ValueError。
  - 未做 pe 为 inf/极大值的裁剪，1/inf 会得到 0（正常），但 1/极小值会爆表。
  - 无 storage 时的行为由基类兜底为全 NaN（静默）。

【06 维护指引】
  - 新增价值因子 → 复制任一类的结构，改字段与 name，再在底部注册循环里加一项。
  - 修改「非正值如何处理」→ 三处同步，且需重跑 M7 IC 评估确认因子有效性未劣化。
  - 禁止在此实现硬约束（C1 估值有效性在 hard_constraints.py，本层只做因子）。
"""
from __future__ import annotations

from datetime import date
from typing import Sequence, Set

import pandas as pd
import numpy as np

from .base import BaseFactor, normalize_factor
from ..registries import FACTOR_REGISTRY


class PEInverseFactor(BaseFactor):
    """负 PE 因子：PE 越低，因子值越高。

    使用 E/P（盈利收益率）= 1 / PE_ttm，比直接取负 PE 更平滑。
    排除负 PE（亏损公司），其因子值设为 cross-section 最低分。
    """

    name = "pe_inverse"
    category = "value"
    description = "负 PE 因子（盈利收益率 E/P，排除负 PE）"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 as_of 当日盈利收益率 E/P 并做截面 rank 标准化。

        非正 PE（亏损）置 NaN 后填充为截面最小值 —— 亏损公司排在最后，
        但不参与「谁更便宜」的比较（见模块 05 节）。
        """
        val = self._storage.read_valuation(list(symbols), dates=[as_of])
        if val.empty:
            return pd.Series(float("nan"), index=list(symbols))

        val = val.set_index("symbol")
        pe = val["pe_ttm"].reindex(symbols)
        # E/P：PE > 0 才有效；非正值（亏损/缺失）统一置 NaN
        ep = (1.0 / pe).where(pe > 0, np.nan)
        # 惩罚设计：无效样本拿截面最小 E/P（即「最便宜」那档的分数，排序靠后）
        valid = ep.dropna()
        fill_val = valid.min() if len(valid) > 0 else 0.0
        result = ep.fillna(fill_val)
        return normalize_factor(result, method="rank")


class PBInverseFactor(BaseFactor):
    """负 PB 因子：PB 越低，因子值越高。

    使用账面市值比 B/P = 1/PB，当 PB > 0。
    """

    name = "pb_inverse"
    category = "value"
    description = "负 PB 因子（账面市值比 B/P）"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 as_of 当日账面市值比 B/P 并做截面 rank 标准化。

        非正 PB（负净资产）置 NaN 后填充截面最小值（惩罚设计同 pe_inverse）。
        """
        val = self._storage.read_valuation(list(symbols), dates=[as_of])
        if val.empty:
            return pd.Series(float("nan"), index=list(symbols))

        val = val.set_index("symbol")
        pb = val["pb_mrq"].reindex(symbols)
        # B/P：PB > 0 才有效
        bp = (1.0 / pb).where(pb > 0, np.nan)
        valid = bp.dropna()
        fill_val = valid.min() if len(valid) > 0 else 0.0
        return normalize_factor(bp.fillna(fill_val), method="rank")


class PSInverseFactor(BaseFactor):
    """负 PS 因子：PS 越低（市销率越低），因子值越高。

    S/P = 1/PS_ttm。排除负 PS。
    """

    name = "ps_inverse"
    category = "value"
    description = "负 PS 因子（市销率倒数 S/P）"

    def compute_one_day(self, symbols: Sequence[str], as_of: date) -> pd.Series:
        """计算 as_of 当日市销率倒数 S/P 并做截面 rank 标准化。

        非正 PS 置 NaN 后填充截面最小值（惩罚设计同 pe_inverse）。
        """
        val = self._storage.read_valuation(list(symbols), dates=[as_of])
        if val.empty:
            return pd.Series(float("nan"), index=list(symbols))

        val = val.set_index("symbol")
        ps = val["ps_ttm"].reindex(symbols)
        # S/P：PS > 0 才有效
        sp = (1.0 / ps).where(ps > 0, np.nan)
        valid = sp.dropna()
        fill_val = valid.min() if len(valid) > 0 else 0.0
        return normalize_factor(sp.fillna(fill_val), method="rank")


# 三个价值因子实例化并注册（注册键 = 类的 name 属性）
pe_inv = PEInverseFactor()
pb_inv = PBInverseFactor()
ps_inv = PSInverseFactor()

for f in [pe_inv, pb_inv, ps_inv]:
    FACTOR_REGISTRY[f.name] = f