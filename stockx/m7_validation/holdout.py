"""stockx/m7_validation/holdout.py — 样本外日期管理（M7 验证层 · 数据隔离）

【01 模块定位】
  层归属：M7 验证层 · 样本外（holdout）日期锁定与切分。
  上游依赖：无（纯内存状态管理，不访问数据库）。
  下游引用：所有回测 / 调参流程必须先经本模块切分，测试段数据不得参与任何拟合。
  一句话原则：**样本外日期一旦锁定，任何人不得修改** —— 这是防过拟合的最后一道物理隔离。

  需求原文：
    「样本外日期必须锁定，任何人不得在锁后再改。」
    「HoldoutManager.lock() 之后，修改 holdout_start 必须抛出异常。」

【02 作用与目的】
  用一个「锁」把 holdout_start 固化成不可变契约：
    - lock() 之前：允许 set_holdout_start() 调整起点（研究阶段）
    - lock() 之后：set_holdout_start() 抛 ValueError（评审 / 上线阶段）
  split() 按 `holdout_start` 把收益序列切成「训练段（< 起点）」与「测试段（>= 起点）」。

【03 输入 / 输出】
  HoldoutManager(holdout_start=None) → 实例（初始未锁定）
  is_locked → bool（只读属性）
  lock() → None（幂等，可重复调用）
  set_holdout_start(new_date) → None；已锁定则抛 ValueError
  split(returns) → (train, test)；holdout_start 未设置抛 ValueError

【04 关键口径】
  - 切分边界是**左开右闭**：训练段 `index < holdout_start`，测试段 `index >= holdout_start`。
    即 holdout_start 当日本身属于**测试段**，训练段不含该日（无泄漏）。
  - 比较时把 `date` 转成 `pd.Timestamp`（零点），因此若收益索引带时分秒，
    当日的非零点时间戳会落入测试段（仍是 >= 零点）。
  - lock() 无解锁接口 —— 单向门，一旦锁定进程内无法回退。

【05 限制与已知缺陷】
  - **锁只在内存中生效**：进程重启后 `_locked` 归 False，holdout_start 可再次被改 ——
    这使「任何人不得改」的承诺在跨进程/跨会话场景下**不成立**；
    要真正固化必须把 holdout_start 与锁状态写入持久化配置（当前未实现）。
  - 锁是**实例级**而非全局：新建一个 HoldoutManager 就绕过所有限制。
  - 无「锁定后读取校验」：split() 不检查是否已锁定，未锁也能切分（缺少流程强约束）。
  - `set_holdout_start` 不校验新日期是否晚于已有数据末尾，也不校验是否为交易日。
  - 无区间校验：训练段为空（holdout_start 早于全部数据）或测试段为空
    （晚于全部数据）时**静默返回空 Series**，不报警 —— 易被误读为「回测通过」。
  - 只支持单一 holdout 起点，不支持多段 holdout（如每年留出一段）。
  - `from datetime import date` 仅用于类型标注，运行时接受任意可被 `pd.Timestamp`
    解析的对象（类型契约偏宽松）。

【06 维护指引】
  - 若要真正固化 → 把 holdout_start 写入 `data/` 或配置表，并在构造时校验一致性；
    任何改动须记录 docs/CHANGELOG.md 与选股口径文档。
  - 若需多段 holdout → 改为持有区间列表，split 返回 list[(train, test)]。
"""
from __future__ import annotations

from datetime import date

import pandas as pd


class HoldoutManager:
    """Manages holdout date and splits data into train/test."""

    def __init__(self, holdout_start: date | None = None):
        self._holdout_start: date | None = holdout_start
        self._locked = False

    @property
    def is_locked(self) -> bool:
        return self._locked

    def lock(self):
        """锁定 holdout 日期；之后任何 set_holdout_start 均抛异常（幂等，无解锁）。"""
        self._locked = True

    def set_holdout_start(self, new_date: date):
        """设置样本外起点；已锁定时拒绝修改（硬约束，不可降级为警告）。"""
        if self._locked:
            raise ValueError(
                "HoldoutManager is locked. Cannot change holdout_start."
            )
        self._holdout_start = new_date

    def split(self, returns: pd.Series) -> tuple[pd.Series, pd.Series]:
        """按 holdout_start 切分训练段 / 测试段（左开右闭）。

        Raises:
            ValueError: holdout_start 未设置。
        注意：任一段为空时不报警，静默返回空 Series（见模块 05 节）。
        """
        if self._holdout_start is None:
            raise ValueError("holdout_start not set")

        ts = pd.Timestamp(self._holdout_start)
        # 训练段：严格早于 holdout_start（不含当日，避免泄漏）
        train = returns[returns.index < ts]
        # 测试段：holdout_start 当日及之后（当日归测试）
        test = returns[returns.index >= ts]
        return train, test