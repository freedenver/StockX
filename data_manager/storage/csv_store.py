"""data_manager/storage/csv_store.py — CSV 文件存储后端（CsvStorage）

【01 模块定位】
  层归属：v3 架构「数据域」· 存储适配层（CSV 落盘实现）。
  上游依赖：`storage/base.BaseStorage`、`schemas`、`config.CSV_DIR`。
  下游引用：`data_manager/core.py`（`storage="csv"` 时选用）。
  一句话原则：**CSV 后端是「可人工核对 / 可 git diff」的调试型存储**，
  适合小数据量与排障，不适合全市场规模。

【02 作用与目的】
  把 `DataType` 对应的 DataFrame 按「类型目录 + 代码文件」两级组织落盘：
    `CSV_DIR/<data_type.value>/<code>.csv`（按股分文件）
    `CSV_DIR/<data_type.value>/<data_type.value>.csv`（整表一个文件）

  设计要点：
    - **目录懒创建**：`_dir()` 每次调用都 `mkdir(parents=True, exist_ok=True)`，
      幂等且免去初始化步骤。
    - **路径规则唯一入口**：`_stock_path()` 同时供 save / load / last_date / exists 使用，
      保证四个方法路径一致。
    - **增量合并**：`meta.update_mode == "incremental"` 时读旧文件 → concat → 去重。
    - **去重键降级**：优先 `[code_column, date_column]`，缺日期列则降级为
      `[code_column]`（见 05 节，这会造成「一只股票只保留最后一行」）。
    - **编码统一 `utf-8-sig`**：带 BOM，Excel 直接打开中文不乱码。

【03 输入 / 输出】
  `save(data_type, meta, df, **kwargs) -> int`
    输出：落盘后的**总行数**（增量模式为合并后总量，覆盖模式为本次行数）。
  `load(data_type, meta, code="", start="", end="", **kwargs) -> DataFrame`
    输出：日期列会被 `pd.to_datetime` 转成 datetime64，并按 start/end 过滤。
  `last_date(...) -> str | None`：最新日期 `YYYY-MM-DD`。
  `exists(...) -> bool`：对应 csv 文件是否存在。

【04 关键口径】
  - **按股分文件的判定**：`meta.per_stock and code` **同时成立**才走单股文件；
    否则落到「整表文件」。若 `per_stock=True` 但调用方没传 `code`，
    数据会被写进整表文件（路径与预期不符，见 05 节）。
  - **增量去重 keep="last"**：新数据覆盖旧数据（保证更新而非追加脏值）。
  - **全刷模式**：`meta.update_mode == "full_refresh"` 或文件不存在时直接覆盖写。
  - **非增量且文件存在**：读旧 + concat + 按 `meta.sql_primary_key` 去重。
  - **`load` 的日期转换会改变 dtype**：CSV 里是字符串，读出来变 datetime64，
    与 SQL 后端（全 TEXT）返回的 dtype 不一致（见 05 节）。
  - **读取统一 `utf-8-sig`**：兼容带 BOM 与不带 BOM 的文件。

【05 限制与已知缺陷】
  - **去重键降级会丢数据（严重）**：`meta.date_column` 缺失时降级为
    仅按 `[code_column]` 去重，`keep="last"` 会让**该股票的所有历史行
    只剩最后一行**。若某 DataType 未配 date_column 且走增量模式，历史被静默清空。
  - **`per_stock=True` 但未传 `code` 时静默落错文件**：数据写入整表文件，
    后续 `load(code=...)` 找不到（因为 `load` 里 `meta.per_stock and code`
    也会走整表路径，读取反而能命中，但语义已混乱）。
  - **`save` 返回「总行数」而非「新增行数」**：与 `SqlStorage` 返回
    `len(sub_df)`（本次批量）语义不一致（跨后端缺陷，见 `storage/base.py` 05 节）。
  - **全量读入内存**：`pd.read_csv` 每次读整个文件做合并，
    单文件上千行时尚可，全市场分股文件数量大时 IO 放大。
  - **无原子写**：直接 `to_csv(path)` 覆盖，**写入过程中进程崩溃会留下截断文件**，
    下次读会失败或被 `except Exception: pass` 吞掉（`last_date` 返回 None，
    表现为「水位突然归零」）。
  - **`load` 无 dtype 保证**：`pd.read_csv` 自动推断 dtype，
    代码列 `"000001"` 会被推断成 int `1`（**丢失前导零**），
    下游按字符串比较 code 时匹配失败。这是 CSV 后端的隐性数据损坏。
  - **`last_date` 静默吞异常**：`except Exception: pass` 后返回 None，
    无法区分「文件损坏」与「无数据」。
  - **无并发保护**：多进程同时写同一文件会互相覆盖。
  - **`CSV_DIR` 无容量治理**：不清理、不压缩、不归档，长期运行会占满磁盘。
  - **日期列名假设**：所有日期过滤都依赖 `meta.date_column` 存在且列名一致，
    源侧列名漂移（如 `trade_date` 未 rename 成 `date`）时过滤静默失效。

【06 维护指引】
  - **必修**：`load` 对 `meta.code_column` 显式指定 `dtype=str`
    （`pd.read_csv(..., dtype={code_col: str})`），避免前导零丢失。
  - **必修**：增量合并时若 `meta.date_column` 缺失，应**直接覆盖写**
    而非按 `[code_column]` 去重（当前会丢历史）。
  - **必修**：`to_csv` 改为「写临时文件 + `os.replace` 原子替换」。
  - 若要支持全市场规模 → 改用 `SqlStorage` 或 DuckDB（CSV 不适合）。
  - 新增 DataType 时确认 `DataTypeMeta` 里 `per_stock` / `date_column` /
    `sql_primary_key` / `update_mode` 四项都配全，否则上述降级逻辑会被触发。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .base import BaseStorage
from ..schemas import DataType, DataTypeMeta
from ..config import CSV_DIR


class CsvStorage(BaseStorage):
    """CSV 存储后端（路径规则与去重口径见模块 04 节）。"""

    name = "csv"

    def _dir(self, data_type: DataType) -> Path:
        """取（并按需创建）该数据类型的目录：`CSV_DIR/<data_type.value>`。"""
        d = CSV_DIR / data_type.value
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _stock_path(self, data_type: DataType, code: str) -> Path:
        """路径规则唯一入口：有 code → `<code>.csv`；无 code → `<type>.csv`。"""
        d = self._dir(data_type)
        if code:
            return d / f"{code}.csv"
        return d / f"{data_type.value}.csv"

    def save(self, data_type: DataType, meta: DataTypeMeta,
             df: pd.DataFrame, **kwargs) -> int:
        """落盘：按 `per_stock` / `update_mode` 分四种情形处理。

        返回值语义是「落盘后的总行数」（见模块 04 / 05 节）。
        """
        if df is None or df.empty:
            return 0
        # `code` 只能从 kwargs 取（契约不对称，见 storage/base.py 05 节）
        code = kwargs.get("code", "")
        if meta.per_stock and code:
            # ---- 情形一：按股分文件 ----
            path = self._stock_path(data_type, code)
            if path.exists() and meta.update_mode == "incremental":
                # 增量：读旧 + concat + 去重（keep="last" 保证新值覆盖旧值）
                existing = pd.read_csv(path, dtype=str)
                combined = pd.concat([existing, df], ignore_index=True)
                if meta.date_column and meta.date_column in combined.columns:
                    combined = combined.drop_duplicates(
                        subset=[meta.code_column, meta.date_column],
                        keep="last"
                    )
                elif meta.code_column and meta.code_column in combined.columns:
                    # 降级：无日期列时只按 code 去重 → 会丢掉全部历史行（见 05 节）
                    combined = combined.drop_duplicates(
                        subset=[meta.code_column], keep="last"
                    )
                combined.to_csv(path, index=False, encoding="utf-8-sig")
                return len(combined)
            else:
                # 非增量或文件不存在：直接覆盖写
                df.to_csv(path, index=False, encoding="utf-8-sig")
                return len(df)
        else:
            # ---- 情形二：整表一个文件 ----
            # 注意：per_stock=True 但未传 code 时也落到这里（见 05 节）
            path = self._stock_path(data_type, code)
            if meta.update_mode == "full_refresh" or not path.exists():
                df.to_csv(path, index=False, encoding="utf-8-sig")
                return len(df)
            # 非全刷且文件已存在：读旧 + concat + 按主键去重
            existing = pd.read_csv(path, dtype=str)
            combined = pd.concat([existing, df], ignore_index=True)
            pk_cols = [c for c in meta.sql_primary_key if c in combined.columns]
            if pk_cols:
                combined = combined.drop_duplicates(subset=pk_cols, keep="last")
            combined.to_csv(path, index=False, encoding="utf-8-sig")
            return len(combined)

    def load(self, data_type: DataType, meta: DataTypeMeta,
             code: str = "", start: str = "", end: str = "",
             **kwargs) -> pd.DataFrame:
        """读取并做日期区间过滤；日期列会被转成 datetime64（见模块 04 节）。"""
        if meta.per_stock and code:
            path = self._stock_path(data_type, code)
        else:
            path = self._stock_path(data_type, "")
        if not path.exists():
            return pd.DataFrame()
        # 注意：未指定 dtype，代码列前导零可能丢失（见模块 05 节）
        df = pd.read_csv(path, encoding="utf-8-sig")
        if meta.date_column and meta.date_column in df.columns:
            df[meta.date_column] = pd.to_datetime(
                df[meta.date_column], errors="coerce"
            )
            # 字符串区间 → Timestamp 比较
            if start:
                df = df[df[meta.date_column] >= pd.Timestamp(start)]
            if end:
                df = df[df[meta.date_column] <= pd.Timestamp(end)]
        return df

    def last_date(self, data_type: DataType, meta: DataTypeMeta,
                  code: str = "") -> str | None:
        """取最新日期：读整个文件取 `max()`，失败静默返回 None（见模块 05 节）。"""
        if meta.per_stock and code:
            path = self._stock_path(data_type, code)
        else:
            path = self._stock_path(data_type, "")
        if not path.exists():
            return None
        try:
            df = pd.read_csv(path, encoding="utf-8-sig")
            if meta.date_column and meta.date_column in df.columns:
                dates = pd.to_datetime(df[meta.date_column], errors="coerce")
                dates = dates.dropna()
                if not dates.empty:
                    return str(dates.max().date())
        except Exception:
            # 文件损坏 / 编码异常 → 静默当作无数据
            pass
        return None

    def exists(self, data_type: DataType, meta: DataTypeMeta,
               code: str = "") -> bool:
        """判断文件是否存在（不做内容校验）。"""
        if meta.per_stock and code:
            return self._stock_path(data_type, code).exists()
        return self._stock_path(data_type, "").exists()