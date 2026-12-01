"""reporter/csv_writer.py — CSV 报告写入器（CsvWriter）

【01 模块定位】
  层归属：v3 架构「输出域」· 报告（Reporter）子层的落盘实现。
  上游依赖：pandas、`data_manager.config.DATA_DIR`（默认输出目录，惰性导入）。
  下游引用：`reporter/__init__.py`（门面）、日更脚本。
  一句话原则：**本模块只做「格式化 + 落盘」，不做任何业务判定**
  —— 传进来什么就写什么，涨跌幅的红绿标记只是**文本符号**层面的美化。

【02 作用与目的】
  把推荐结果 DataFrame 写成三种 CSV：
    - `write_active()`：活跃推荐表（`change_pct_*` 列转成「▲+x.xx%」/「▼-x.xx%」）；
    - `write_history()`：历史推荐表（原样写，不做格式化）；
    - `write_daily_report()`：一次写活跃表 + 可选历史表 + 当日快照三份。

  为什么用符号而不是颜色：
    CSV 是纯文本格式，**无法携带样式**；本模块用 `▲` / `▼` 前缀符号
    近似表达「红涨绿跌」，Excel / GUI 渲染层可再据此上色。

  设计要点：
    - **默认目录惰性导入**：`DATA_DIR` 只在 `output_dir is None` 时才 import，
      避免本模块在无数据目录环境下导入即失败；
    - **构造即建目录**：`mkdir(parents=True, exist_ok=True)`，
      首次写入不会因目录缺失报错；
    - **写前 `df.copy()`**：格式化不污染调用方持有的 DataFrame（`write_active` 内）；
    - **统一 `utf-8-sig`**：带 BOM，Excel 直接双击打开中文不乱码。

【03 输入 / 输出】
  `CsvWriter(output_dir=None)`：默认 `DATA_DIR/portfolio`。
  `write_active(df, filename="active_recommendations.csv") -> Path`
  `write_history(df, filename="recommendation_history.csv") -> Path`
  `write_daily_report(active_df, history_df=None, date=None) -> dict[str, Path]`
    返回键：`active`（必写）、`history`（仅当传了 history_df）、
    `daily`（仅当当日有推荐行时）
  `_format_change_pct(val) -> str`：`▲x.xx%` / `▼x.xx%` / `0.00%` / `""`

【04 关键口径】
  - **只格式化 `change_pct_` 前缀列**：其余列（含 `score` / 价格）原样写出；
  - **标记语义**：`POSITIVE_MARK = "▲"`（涨，Excel 中对应红色）、
    `NEGATIVE_MARK = "▼"`（跌，对应绿色）——**符号本身不含颜色信息**；
  - **跌值取绝对值**：`f"{NEGATIVE_MARK}{abs(v):.2f}%"`，
    所以输出是 `▼5.00%` 而不是 `▼-5.00%`（避免双减号）；
  - **零值输出 `0.00%`**（不带任何标记）；
  - **缺失值输出空串**：`None` / `"nan"` / `"None"` / `""` → `""`；
  - **非数值原样转字符串**：`float()` 失败时 `return str(val)`（**不丢数据**）；
  - **`write_daily_report` 的当日判定**：`latest_recommend_date == date`，
    字符串等值比较；当日无推荐时**不写 `daily` 文件**（返回值里无该键）。

【05 限制与已知缺陷】
  - **格式化后的 CSV 无法被程序回读为数值（严重）**：
    `write_active()` 把 `change_pct_*` 写成 `"▲1.23%"` 字符串，
    若下游再次 `pd.read_csv` 并 `to_numeric`，得到的是 `NaN`（`errors="coerce"`）。
    **该文件是「人看」的展示件，不是「机读」的状态件** ——
    与 `portfolio/active.py` 维护的 `active_recommendations.csv` **同名同路径**，
    两者会互相覆盖（见下条）。
  - **与 `ActivePortfolio` 写同一路径（严重冲突）**：
    `CsvWriter` 默认输出目录是 `DATA_DIR/portfolio`，默认文件名
    `active_recommendations.csv`，与 `portfolio/manager.py` 的 `ACTIVE_PATH` **完全相同**。
    若两者都被调用，**后写的覆盖先写的**：
    `ActivePortfolio.save` 写纯数值，`CsvWriter.write_active` 写带 ▲▼ 符号，
    互相覆盖后状态文件要么丢失符号、要么丢失可计算性。
  - **`write_daily_report` 的 `active_df.get(...)` 有隐患**：
    `active_df.get("latest_recommend_date", "") == date` 在**列不存在**时
    返回 `"" == date` → `False`（标量），`active_df[False]` 会抛
    `KeyError`（DataFrame 用标量布尔索引不被支持）——只有列存在才安全。
  - **`write_daily_report` 的 `today_df` 未格式化涨跌幅**：
    直接 `to_csv`，与 `write_active` 的输出口径不一致（同一份数据两种形态）。
  - **无原子写**：`to_csv` 直接覆盖，写一半崩溃留下截断文件。
  - **`_format_change_pct` 是实例方法但无状态依赖**：可改为 `staticmethod`。
  - **文件名参数无路径校验**：传 `"../../x.csv"` 会写到目录外（路径穿越）。
  - **无编码参数**：固定 `utf-8-sig`，无法适配需要 GBK 的下游系统。
  - **无列裁剪**：`write_active` 原样写全部列（含 `ActivePortfolio`
    动态追加的未登记列），表头随数据漂移。

【06 维护指引】
  - **必修**：默认文件名必须与 `ActivePortfolio` 区分
    （如 `active_recommendations_view.csv`），否则状态文件被展示件覆盖。
  - **必修**：`write_daily_report` 先判 `"latest_recommend_date" in active_df.columns`
    再取值，避免标量布尔索引异常。
  - **必修**：`write_daily_report` 的当日快照也走 `_format_change_pct`，
    与 `write_active` 口径统一。
  - 建议：`save` 改原子写（临时文件 + `os.replace`）。
  - 建议：文件名做白名单 / `Path.name` 截断，防路径穿越。
  - 若下游需要机读，`宜` 另出「数值版 CSV」（不加符号），
    与本模块的「展示版 CSV」分开（两份文件、两份用途）。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd


class CsvWriter:
    """CSV报告写入器

    功能:
    - 写入活跃推荐表CSV（涨跌幅正值 ▲ 标记、负值 ▼ 标记）
    - 写入历史推荐记录CSV
    - 支持自定义输出路径

    注意: CSV本身不支持颜色，通过在值前添加标记符号实现
    在Excel中可通过条件格式或后续GUI渲染实现红绿色
    """

    # 涨跌标记符号（符号本身不含颜色，颜色由渲染层决定）
    POSITIVE_MARK = "▲"
    NEGATIVE_MARK = "▼"

    def __init__(self, output_dir: str | Path | None = None):
        if output_dir is None:
            # 惰性导入：仅在未指定目录时才依赖 data_manager.config
            from data_manager.config import DATA_DIR
            output_dir = DATA_DIR / "portfolio"
        self._dir = Path(output_dir)
        # 构造即建目录，避免首次写入失败
        self._dir.mkdir(parents=True, exist_ok=True)

    def write_active(self, df: pd.DataFrame,
                     filename: str = "active_recommendations.csv") -> Path:
        """写活跃表：仅对 `change_pct_*` 列加涨跌符号，其余列原样输出。

        **注意**：默认文件名与 `ActivePortfolio` 的状态文件同名（见模块 05 节）。
        """
        path = self._dir / filename
        out = df.copy()  # 不污染调用方持有的 DataFrame
        for col in out.columns:
            if col.startswith("change_pct_"):
                out[col] = out[col].apply(self._format_change_pct)
        out.to_csv(path, index=False, encoding="utf-8-sig")
        return path

    def write_history(self, df: pd.DataFrame,
                      filename: str = "recommendation_history.csv") -> Path:
        """写历史表：原样输出（历史表本身不含 `change_pct_*` 列）。"""
        path = self._dir / filename
        df.to_csv(path, index=False, encoding="utf-8-sig")
        return path

    def write_daily_report(self, active_df: pd.DataFrame,
                           history_df: pd.DataFrame | None = None,
                           date: str | None = None) -> dict[str, Path]:
        """一次写三份：活跃表、可选历史表、当日快照（无当日行则跳过）。

        返回 dict：`{"active": Path, "history"?: Path, "daily"?: Path}`。
        """
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")
        paths = {}
        paths["active"] = self.write_active(active_df)
        if history_df is not None:
            paths["history"] = self.write_history(history_df)
        daily_path = self._dir / f"daily_report_{date}.csv"
        if not active_df.empty:
            # 列不存在时会退化为标量比较并触发异常（见模块 05 节）
            today_mask = active_df.get("latest_recommend_date", "") == date
            today_df = active_df[today_mask]
            if not today_df.empty:
                # 注意：此处未做涨跌幅格式化，与 write_active 口径不一致
                today_df.to_csv(daily_path, index=False, encoding="utf-8-sig")
                paths["daily"] = daily_path
        return paths

    def _format_change_pct(self, val) -> str:
        """把数值涨跌幅格式化为带符号文本。

        缺失 → `""`；非数值 → 原样字符串；零 → `"0.00%"`；
        正 → `▲x.xx%`；负 → `▼x.xx%`（取绝对值，避免双减号）。
        """
        if val is None or str(val) in ("nan", "None", ""):
            return ""
        try:
            v = float(val)
        except (ValueError, TypeError):
            # 非数值原样透出，不丢数据
            return str(val)
        if v > 0:
            return f"{self.POSITIVE_MARK}{v:.2f}%"
        elif v < 0:
            return f"{self.NEGATIVE_MARK}{abs(v):.2f}%"
        else:
            return "0.00%"