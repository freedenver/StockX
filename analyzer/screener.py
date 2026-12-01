"""analyzer/screener.py — 推荐结果二次筛选器（v3 架构 · 筛选层）

【01 模块定位】
  层归属：v3 架构「分析域」末端筛选（AnalysisEngine 产出 rows 后的最后一道过滤 + 排序）。
  上游依赖：pandas DataFrame（列名如 score / signal / pe_ttm）。
  下游引用：`AnalysisEngine.run()` → `self._screener.run(df)`；
            reporter 层消费筛选后的推荐表。
  一句话原则：**筛选器只做「按列比较 + 排序」，不解释业务含义；
  业务口径必须来自调用方给出的条件，不得在筛选器内硬编码。**

【02 作用与目的】
  提供链式（fluent）条件筛选：
    add_condition(column, op, value) —— 追加一条「列 op 值」比较条件
    set_sort(by, ascending)          —— 设置排序键与方向
    filter(df) / sort(df) / run(df)  —— 执行过滤 / 排序 / 两者串联
    Screener.default()               —— 内置默认条件（score>0 且 signal==bullish）

  设计要点：条件按**逻辑与**（AND）叠加；列不存在时该条件被**静默忽略**。

【03 输入 / 输出】
  add_condition / set_sort → 返回 self（支持链式调用）
  filter(df) → 过滤后的 DataFrame（空表原样返回）
  sort(df)   → 排序后的 DataFrame（空表或排序列缺失时原样返回）
  run(df)    → sort(filter(df))

【04 关键口径】
  - 支持运算符：`>` `>=` `<` `<=` `==` `!=`；**其它运算符一律返回 False**
    （即：拼错运算符 = 该行被全部淘汰，属 fail-closed 但静默）。
  - `check(val)` 前置转换：None → False；不可转 float → False。
    **因此字符串列（如 signal）只能与 `==` / `!=` 比较**，用 `>` 会全部返回 False。
  - 缺失列的条件**不参与计算**（相当于跳过，不是淘汰）—— 与 SSM 10-10
    「缺失即不通过」相反，属已知口径冲突（见 05 节）。
  - 默认排序键为 `score`，降序。
  - `Screener.default()` 的条件为：`score > 0` 且 `signal == "bullish"`。

【05 限制与已知缺陷】
  - **缺失列静默跳过**：`if cond.column in df.columns` 不成立时条件整体失效，
    数据缺列会让筛选「放宽」而不是「淘汰」—— 违背 fail-closed（SSM 10-10）。
  - **运算符未校验**：`add_condition` 不检查 op 合法性，非法 op 只在运行期
    对每行返回 False（全部淘汰），无任何告警。
  - **数值强转掩盖类型错误**：`float(val)` 对字符串数字（"12.3"）会成功转换，
    对 `"bullish"` 失败 → False；因此对非数值列做大小比较会**静默全淘汰**。
  - `==` / `!=` 走的是 `float` 比较，`signal == "bullish"` 依赖
    `float("bullish")` 抛异常返回 False 的路径 —— 意味着 `==` 对**字符串永远为 False**。
    **已实测确认**：`Screener.default().run(pd.DataFrame([{"score":50,"signal":"bullish"}])`
    返回 `rows_in 1 → rows_out 0`，即默认筛选器会淘汰全部字符串 signal 行。
    若上游 signal 为字符串，最终推荐表将恒为空 —— 这是本模块最高优先修复项。
  - 无「或」（OR）条件、无分组、无范围条件（如 `between`）。
  - 无 `reset_index()`：过滤后索引保留原行号，下游按下标取值易错位。
  - 无筛选结果计数 / 无淘汰原因回传：被过滤掉多少、因为哪条条件，全部不可见。
  - 无样本量下限校验（如「筛选后少于 N 只则告警」）。
  - `sort_values` 对含 NaN 的列会把 NaN 排到末尾（pandas 默认 na_position='last'），
    未显式声明，跨 pandas 版本行为需留意。

【06 维护指引】
  - 若要修 `signal == "bullish"` → 应在 check() 内先判断「列 dtype 为字符串」
    再走字符串比较，而不是无差别 float 强转。
  - 若要 fail-closed → 缺失列应判定为「不通过」，而非跳过条件。
  - 若需淘汰原因 → 建议 `filter()` 返回 (df, dropped_stats) 或新增 `explain()`。
  - 新增运算符 → 建议先定义白名单常量并在 add_condition 校验。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class ScreenCondition:
    """单条筛选条件（列名 + 运算符 + 阈值），支持按行判定。

    check() 的判定顺序：None → False；不可转 float → False；
    再按 op 做数值比较。**字符串比较不支持**（见模块 05 节）。
    """

    column: str
    op: str
    value: Any

    def check(self, val) -> bool:
        """单值判定：返回该行是否满足本条件。

        Args:
            val: 待判定的单元格值。

        Returns:
            True = 满足；False = 不满足（含缺值 / 类型错误 / 非法运算符）。
        """
        # 缺值一律不满足（fail-closed 单点）
        if val is None:
            return False
        try:
            # 强制数值化：不可转则视为不满足（字符串列的大小比较会因此全淘汰）
            val = float(val)
        except (ValueError, TypeError):
            return False
        # 六个受支持运算符；其余一律 False（无告警，见模块 05 节）
        if self.op == ">":
            return val > self.value
        elif self.op == ">=":
            return val >= self.value
        elif self.op == "<":
            return val < self.value
        elif self.op == "<=":
            return val <= self.value
        elif self.op == "==":
            return val == self.value
        elif self.op == "!=":
            return val != self.value
        return False


class Screener:
    """条件筛选器：对推荐结果进行过滤和排序。

    内部状态为「条件列表 + 排序键 + 方向」，通过 add_condition / set_sort
    逐步构造（两者均返回 self，支持链式调用）。

    口径提醒：条件按 AND 叠加；缺失列的条件被跳过；字符串列不支持比较
    （详见模块 04/05 节）。
    """

    def __init__(self):
        self._conditions: list[ScreenCondition] = []
        # 默认排序键 score、降序（与「分数越高越好」的业务语义一致）
        self._sort_by: str = "score"
        self._sort_ascending: bool = False

    def add_condition(self, column: str, op: str, value: Any) -> "Screener":
        """追加一条筛选条件（不校验 op 合法性，见模块 05 节）。

        Returns:
            self（支持链式调用）。
        """
        self._conditions.append(ScreenCondition(column=column, op=op, value=value))
        return self

    def set_sort(self, by: str, ascending: bool = False) -> "Screener":
        """设置排序键与方向（默认降序）。

        Returns:
            self（支持链式调用）。
        """
        self._sort_by = by
        self._sort_ascending = ascending
        return self

    def filter(self, df: pd.DataFrame) -> pd.DataFrame:
        """按已注册条件逐条 AND 过滤。

        缺失列的条件**被跳过**（不放宽也不淘汰，见模块 05 节）；
        空表原样返回。
        """
        if df.empty:
            return df
        # 全 True 掩码：逐条条件与之做逻辑与
        mask = pd.Series([True] * len(df), index=df.index)
        for cond in self._conditions:
            # 缺列则跳过该条件（fail-open，与 SSM 10-10 冲突）
            if cond.column in df.columns:
                mask &= df[cond.column].apply(cond.check)
        return df[mask]

    def sort(self, df: pd.DataFrame) -> pd.DataFrame:
        """按 _sort_by 排序；空表或排序列缺失时原样返回。"""
        if df.empty or self._sort_by not in df.columns:
            return df
        return df.sort_values(self._sort_by, ascending=self._sort_ascending)

    def run(self, df: pd.DataFrame) -> pd.DataFrame:
        """先过滤后排序（引擎调用的唯一入口）。"""
        return self.sort(self.filter(df))

    @classmethod
    def default(cls) -> "Screener":
        """内置默认筛选器：score>0 且 signal=="bullish"，按 score 降序。

        警告：`signal == "bullish"` 在当前 check() 实现下恒为 False
        （字符串无法转 float），实测会把全部行淘汰，见模块 05 节。
        """
        s = cls()
        s.add_condition("score", ">", 0)
        s.add_condition("signal", "==", "bullish")
        s.set_sort("score", ascending=False)
        return s