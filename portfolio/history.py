"""portfolio/history.py — 历史推荐记录（HistoryPortfolio，仅追加）

【01 模块定位】
  层归属：v3 架构「输出域」· 组合（Portfolio）子层的审计日志。
  上游依赖：`portfolio/models.Recommendation` / `HISTORY_COLUMNS`、pandas。
  下游引用：`portfolio/manager.py`（`run_daily` 调用 `append`）、
           `reporter/csv_writer.py`（导出用）。
  一句话原则：**历史表是「只增不改」的推荐流水账** ——
  每一轮推荐的当时快照都要留痕，用于事后追溯「当时为什么推它」。

【02 作用与目的】
  维护 `data/portfolio/recommendation_history.csv`，把每一轮推荐追加成若干行
  （`HISTORY_COLUMNS` 14 列：代码 / 名称 / 推荐日 / 评分 / 置信度 / 理由 /
  估值 / 当日 OHLC / 主力净流入 / 资金分析）。

  提供四个只读查询：按日期、按代码、按日期区间、整表。

  设计要点：
    - **无 UPSERT**：`append()` 只 `concat` 新行，**同一天重复运行会产生重复记录**
      （这是刻意保留的流水语义，见 05 节）；
    - **全列字符串落盘**：`dtype=str` 读写，不做任何数值转换，
      **消费方必须自行 `to_numeric`**（与 `ActivePortfolio.load` 的口径不同）；
    - **缺列补齐**：`for col in HISTORY_COLUMNS: if col not in row: row[col] = None`，
      保证每行都是 14 列，`concat` 时不会因列缺造成 NaN 列错位。

【03 输入 / 输出】
  `HistoryPortfolio(path)`：构造即建父目录（不建文件）。
  `load() -> DataFrame`：不存在 / 读失败 → 空表（列 = `HISTORY_COLUMNS`）。
  `save(df) -> None`：整表覆盖写，`utf-8-sig`。
  `append(recs, today=None) -> int`：返回本次追加行数（空列表返回 0，不写盘）。
  `get_by_date(date) / get_by_code(code) -> DataFrame`：等值过滤，返回原行。
  `get_date_range() -> (min_date, max_date)`：无数据时返回 `(None, None)`。

【04 关键口径】
  - **`recommend_date` = `rec.latest_recommend_date`**（`append` 会先把它改成
    `today`，再调 `to_history_row()`），因此历史表的日期**永远是运行日**，
    不是「首次推荐日」。
  - **日期过滤是字符串等值比较**：`df["recommend_date"] == date`，
    要求 `date` 与落盘格式严格一致（`YYYY-MM-DD`）。
  - **`get_date_range` 用 `sort_values()` 取首尾**：字符串排序，
    依赖 `YYYY-MM-DD` 定长格式才能正确排序。
  - **`append` 不判重**：同一天跑两次 → 同 code 出现两行（流水语义）。
  - **`append` 会修改传入的 `Recommendation` 对象**：`rec.latest_recommend_date = today`
    是**就地赋值**，调用方的对象状态被改变（副作用，见 05 节）。

【05 限制与已知缺陷】
  - **`append` 就地改写入参（副作用）**：`rec.latest_recommend_date = today`
    会污染调用方持有的对象。`PortfolioManager.run_daily` 先调
    `_active.update(recs)` 再调 `_history.append(recs)`，两次都改同一批对象，
    **当前恰好值相同所以不出错**，但任何一处改口径都会互相干扰。
  - **无去重（严重）**：同日重跑 / 补跑会把同一批推荐重复入库，
    历史表出现重复行，按日期统计「当日推荐数」会虚高。
  - **`load()` 吞掉所有异常**：CSV 损坏 → 返回空表 → 下次 `append` 只写新行，
    **历史记录整体丢失**（与 `ActivePortfolio.load` 同一类问题，且这里后果更重，
    因为历史表是唯一审计源）。
  - **无原子写**：`to_csv` 覆盖原文件，写一半崩溃 → 文件截断 → 下次读空 → 全丢。
  - **全列字符串无类型**：`score` / `pe_ttm` / 价格全是 str，
    调用方若直接 `df["score"].mean()` 会得到字符串拼接 / TypeError。
  - **`get_by_date` 返回带原索引**：未 `reset_index`，下游 `iloc[0]` 用得对、
    `loc[0]` 可能 KeyError。
  - **`get_date_range` 返回 str 而非 date**：类型口径不统一，调用方需自行解析。
  - **无分页 / 无时间窗裁剪**：文件只增不减，长期运行后全表读写成本线性上升。

【06 维护指引】
  - **必修**：`append` 增加「同日同 code 去重」或改为「同日覆盖」
    （二选一，需在 `docs/CHANGELOG.md` 记录口径变更）。
  - **必修**：`append` 不修改入参对象，改为构造新行时用 `today` 覆盖字段。
  - **必修**：`load()` 失败应抛异常，禁止静默返回空表。
  - **必修**：`save()` 改原子写（临时文件 + `os.replace`）。
  - 建议：`load()` 增加数值列还原（与 `ActivePortfolio.load` 对齐口径）。
  - 建议：加「按月归档」策略，历史表只保留近 N 个月，其余转归档文件。
  - 列变更 → 同步 `HISTORY_COLUMNS`（`portfolio/models.py`）与 `docs/CHANGELOG.md`。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from .models import HISTORY_COLUMNS, Recommendation


class HistoryPortfolio:
    """历史推荐记录（仅追加）

    每次推荐都追加一行，记录当天推荐了哪些股票/基金、当日信息、推荐理由
    作为追溯推荐股票的历史记录
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        # 构造即建父目录，避免首次 save 时才失败
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> pd.DataFrame:
        """读整表（**全列字符串，不做数值还原**）；异常时返回空表（见模块 05 节）。"""
        if not self._path.exists():
            return pd.DataFrame(columns=HISTORY_COLUMNS)
        try:
            return pd.read_csv(self._path, dtype=str, encoding="utf-8-sig")
        except Exception:
            # 静默降级为空表 → 下次 append 只写新行，历史整体丢失
            return pd.DataFrame(columns=HISTORY_COLUMNS)

    def save(self, df: pd.DataFrame):
        """整表覆盖写（无原子性，见模块 05 节）。"""
        df.to_csv(self._path, index=False, encoding="utf-8-sig")

    def append(self, recommendations: list[Recommendation],
               today: str | None = None) -> int:
        """追加一批推荐记录，返回本次追加行数（0 表示未写盘）。

        **会就地修改 `rec.latest_recommend_date`**（见模块 05 节）。
        """
        if today is None:
            today = datetime.now().strftime("%Y-%m-%d")
        if not recommendations:
            return 0

        df = self.load()
        rows = []
        for rec in recommendations:
            # 就地赋值：历史表的日期永远是「本次运行日」
            rec.latest_recommend_date = today
            row = rec.to_history_row()
            # 补齐缺列，保证 concat 时列不错位
            for col in HISTORY_COLUMNS:
                if col not in row:
                    row[col] = None
            rows.append(row)

        new_df = pd.DataFrame(rows)
        df = pd.concat([df, new_df], ignore_index=True) if not df.empty else new_df
        self.save(df)
        return len(rows)

    def get_by_date(self, date: str) -> pd.DataFrame:
        """按推荐日等值过滤（字符串比较，格式须为 `YYYY-MM-DD`）。"""
        df = self.load()
        if df.empty or "recommend_date" not in df.columns:
            return pd.DataFrame(columns=HISTORY_COLUMNS)
        return df[df["recommend_date"] == date]

    def get_by_code(self, code: str) -> pd.DataFrame:
        """按代码等值过滤（返回该标的所有历史推荐行）。"""
        df = self.load()
        if df.empty or "code" not in df.columns:
            return pd.DataFrame(columns=HISTORY_COLUMNS)
        return df[df["code"] == code]

    def get_date_range(self) -> tuple[str | None, str | None]:
        """返回 `(最早推荐日, 最晚推荐日)`；无数据返回 `(None, None)`。

        依赖字符串排序，仅对定长 `YYYY-MM-DD` 格式正确。
        """
        df = self.load()
        if df.empty or "recommend_date" not in df.columns:
            return None, None
        dates = df["recommend_date"].dropna().sort_values()
        if dates.empty:
            return None, None
        return dates.iloc[0], dates.iloc[-1]