"""data_manager/storage/sql_store.py — SQLite 表存储后端（SqlStorage）

【01 模块定位】
  层归属：v3 架构「数据域」· 存储适配层（SQLite 落盘实现）。
  上游依赖：`storage/base.BaseStorage`、`schemas`、`config.DB_PATH`。
  下游引用：`data_manager/core.py`（`storage="sql"` 时选用）。
  一句话原则：**一个 DataType 对应一张表，表名 == `data_type.value`，
  所有列一律 TEXT**（不做类型推断，避免 pandas dtype 污染）。

【02 作用与目的】
  把 DataFrame 按「表名 = DataType 值」落进 SQLite，支持主键 UPSERT、
  条件查询与 MAX(date) 水位查询，是全市场规模下的主力存储后端。

  设计要点：
    - **连接即开即关**：每个方法内部 `_conn()` 建连、`finally` 关闭，
      **不复用连接池**（简单但每次都有建连开销，见 05 节）。
    - **WAL + synchronous=NORMAL**：`PRAGMA journal_mode=WAL` 提升并发读，
      `synchronous=NORMAL` 牺牲极端断电安全换写入速度。
    - **全 TEXT 表结构**：`_ensure_table` 用 `meta.columns` 生成
      `"col" TEXT` 的 DDL，主键由 `meta.sql_primary_key` 组成。
    - **双写路径**：有完整主键 → `INSERT OR REPLACE`（真 UPSERT）；
      主键不全 → `pandas.to_sql(if_exists="append")`（纯追加，会重复）。
    - **表存在性探测**：`SELECT 1 FROM "table" LIMIT 1` 触发
      `OperationalError` 即视为「表不存在」，返回空表 / None / False。

【03 输入 / 输出】
  `save(data_type, meta, df, **kwargs) -> int`
    输出：**本次写入的行数**（`len(sub_df)`，与 CSV 后端语义不一致，见 05 节）。
  `load(data_type, meta, code="", start="", end="", **kwargs) -> DataFrame`
    输出：全 TEXT 的 DataFrame（**不做 dtype 还原**，见 05 节）。
  `last_date(...) -> str | None`：`MAX(date_column)` 前 10 位。
  `exists(...) -> bool`：表存在且（有 code 时）该 code 至少一行。

【04 关键口径】
  - **表名 = `data_type.value`**：一个枚举值一张表，无前缀、无 schema。
  - **全部列强制 `astype(str)`**：写入前把 NaN 变成字符串 `"nan"`，
    数值精度由调用方保证（见 05 节，这是本模块最大的数据质量风险）。
  - **UPSERT 生效条件**：`meta.sql_primary_key` 非空 **且** 所有主键列
    都在 DataFrame 里，才走 `INSERT OR REPLACE`；否则退回 append。
  - **`load` 的区间比较是字符串比较**：因为列是 TEXT，
    `start` / `end` 必须与落盘日期格式**完全一致**（`YYYY-MM-DD`），
    否则过滤结果错误（如 `"2026-1-5"` 与 `"2026-01-05"` 不等价）。
  - **`last_date` 取前 10 位**：`str(result[0])[:10]`，
    兼容带时间戳的日期字符串。
  - **`exists` 双分支**：有 code 查该 code，无 code 只查表是否有任意行。

【05 限制与已知缺陷】
  - **违反 PRM 20-10「数据库入口唯一」（严重）**：本项目规定所有数据库访问
    必须经 `stockx/db.py` 的 `get_connection()`，且库路径取
    `stockx/m1_data/config.DUCKDB_PATH`（DuckDB）。本模块**直接
    `import sqlite3` + 自建 `DB_PATH` 连接**，属于架构旁路，
    数据与 DuckDB 主库互不可见（v3 与 M1–M8 两套数据实际分离）。
  - **`astype(str)` 把所有列转字符串（严重）**：NaN → `"nan"`、
    None → `"None"`、浮点精度按 str 截断。落盘后数值列无法直接计算，
    `"nan"` 字符串在 SQL 里既不是 NULL 也不可转 float，
    **下游读出来必须重新清洗，且无法区分「缺失」与「字面量 nan」**。
  - **`load` 不做 dtype 还原**：全 TEXT 返回，下游 `df["close"].mean()`
    会得到字符串拼接 / TypeError。
  - **字符串比较做日期过滤**：依赖落盘格式严格为 `YYYY-MM-DD`，
    任一源写入 `YYYYMMDD`（如 Tushare 未转换）后过滤全错。
  - **`INSERT OR REPLACE` 会删旧插新**：`REPLACE` 语义是 DELETE + INSERT，
    若有其它表通过外键引用该行（当前无），会触发级联。
  - **主键不全时静默退回 append（严重）**：`if pk and all(p in sub_df.columns for p in pk)`
    不满足时不报错、不告警，直接 `to_sql(if_exists="append")` ——
    **每次同步都会重复插入全部行**，表体积无限膨胀。
  - **每次调用都新建连接**：`save` 逐股循环时建连 N 次，
    无连接复用、无批量事务（`executemany` 虽有，但连接开销在循环外）。
  - **`_ensure_table` 只建表不改表**：`CREATE TABLE IF NOT EXISTS`，
    **表已存在后新增列不会被补上**，新字段写入会因列不存在而失败
    （实际被 `cols = [c for c in meta.columns if c in df.columns]` 掩盖，
    表现为「新列静默丢失」）。
  - **`_ensure_table` 的 `df` 参数未使用**：签名收了 `df` 但 DDL 只依赖
    `meta`，属冗余参数。
  - **表存在性靠 `OperationalError` 探测**：若数据库文件损坏 / 被锁，
    同样抛 `OperationalError`，会被误判为「表不存在」而返回空表，
    **把严重故障伪装成「无数据」**。
  - **无索引**：除主键外无任何索引，`load` 按 code + 日期过滤时全表扫描。
  - **WAL 文件无清理**：`-wal` / `-shm` 文件长期累积，且未设
    `wal_autocheckpoint` / `journal_size_limit`。
  - **无迁移机制**：表结构变更（加列 / 改主键）无版本化迁移脚本，
    只能手工删表重建。

【06 维护指引】
  - **必修（架构级）**：若本项目主库为 DuckDB，本模块应改为
    「经 `stockx/db.py` 写 DuckDB」，或至少在 `docs/architecture.md`
    明确「v3 数据层用 SQLite 独立库」的分层理由，避免违反 PRM 20-10 而无据可依。
  - **必修**：写入前只对「字符串列」`astype(str)`，数值列保留原生类型
    （或统一 `object` + `None` 而非 `"nan"`）。
  - **必修**：主键不全时应**报错**而非静默 append。
  - **必修**：`load` 后按 `meta` 做 dtype 还原（日期 → datetime、数值 → float）。
  - 建议加 `PRAGMA journal_size_limit` 与定期 `VACUUM`。
  - 建议给 `(code_column, date_column)` 建复合索引。
  - 表结构变更 → 新增迁移函数并在 `docs/data_pipeline.md` 记录。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from .base import BaseStorage
from ..schemas import DataType, DataTypeMeta
from ..config import DB_PATH


class SqlStorage(BaseStorage):
    """SQLite 存储后端（表结构 / 写入口径见模块 02 / 04 节）。"""

    name = "sql"

    def _conn(self) -> sqlite3.Connection:
        """建立连接：确保父目录存在，开启 WAL 与 NORMAL 同步。

        **每次调用都新建连接**，由调用方 `finally: conn.close()`（见模块 05 节）。
        """
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH))
        # WAL：读写不互相阻塞；NORMAL：牺牲极端断电安全换写入速度
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _table_name(self, data_type: DataType) -> str:
        """表名规则唯一入口：表名 == `data_type.value`。"""
        return data_type.value

    def _ensure_table(self, conn: sqlite3.Connection,
                      data_type: DataType, meta: DataTypeMeta,
                      df: pd.DataFrame):
        """建表（若不存在）：所有列 TEXT，主键取 `meta.sql_primary_key`。

        **只建不改**：表已存在时新增列不会被补上（见模块 05 节）。
        `df` 参数未被使用（冗余，见模块 05 节）。
        """
        table = self._table_name(data_type)
        cols = meta.columns
        pk = meta.sql_primary_key
        col_defs = []
        for col in cols:
            # 全 TEXT：不做类型推断，避免 pandas dtype 污染
            col_defs.append(f'"{col}" TEXT')
        pk_str = ", ".join(f'"{p}"' for p in pk) if pk else ""
        if pk_str:
            col_defs.append(f"PRIMARY KEY ({pk_str})")
        ddl = f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(col_defs)})'
        conn.execute(ddl)
        conn.commit()

    def save(self, data_type: DataType, meta: DataTypeMeta,
             df: pd.DataFrame, **kwargs) -> int:
        """写入：有完整主键走 `INSERT OR REPLACE`，否则退回 append（见模块 04 节）。

        返回值是**本次写入行数**（与 CSV 后端的「总量」语义不一致）。
        """
        if df is None or df.empty:
            return 0
        conn = self._conn()
        try:
            self._ensure_table(conn, data_type, meta, df)
            table = self._table_name(data_type)
            # 只取 meta 声明且 df 实际存在的列（未声明的新列会被静默丢弃）
            cols = [c for c in meta.columns if c in df.columns]
            if not cols:
                # 兜底：meta 与 df 完全不匹配时用 df 全部列
                cols = list(df.columns)
            sub_df = df[cols].copy()
            for col in sub_df.columns:
                # 全列转字符串：NaN → "nan"（数据质量风险，见模块 05 节）
                sub_df[col] = sub_df[col].astype(str)
            pk = meta.sql_primary_key
            if pk and all(p in sub_df.columns for p in pk):
                # 主键齐全 → 真 UPSERT
                placeholders = ", ".join(["?"] * len(cols))
                col_names = ", ".join(f'"{c}"' for c in cols)
                sql = f'INSERT OR REPLACE INTO "{table}" ({col_names}) VALUES ({placeholders})'
                conn.executemany(sql, sub_df.values.tolist())
            else:
                # 主键不全 → 纯追加（每次同步都会重复插入，见模块 05 节）
                sub_df.to_sql(table, conn, if_exists="append", index=False)
            conn.commit()
            return len(sub_df)
        finally:
            conn.close()

    def load(self, data_type: DataType, meta: DataTypeMeta,
             code: str = "", start: str = "", end: str = "",
             **kwargs) -> pd.DataFrame:
        """条件查询：code / start / end 三者按 `meta` 的列名拼 WHERE。

        全 TEXT 返回，**不做 dtype 还原**（见模块 05 节）。
        """
        conn = self._conn()
        try:
            table = self._table_name(data_type)
            try:
                conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1')
            except sqlite3.OperationalError:
                # 表不存在（或库损坏，二者不可区分，见模块 05 节）
                return pd.DataFrame()

            conditions = []
            params = []
            if code and meta.code_column:
                conditions.append(f'"{meta.code_column}" = ?')
                params.append(code)
            if start and meta.date_column:
                conditions.append(f'"{meta.date_column}" >= ?')
                params.append(start)
            if end and meta.date_column:
                conditions.append(f'"{meta.date_column}" <= ?')
                params.append(end)

            where = ""
            if conditions:
                where = " WHERE " + " AND ".join(conditions)

            sql = f'SELECT * FROM "{table}"{where}'
            df = pd.read_sql_query(sql, conn, params=params)
            return df
        finally:
            conn.close()

    def last_date(self, data_type: DataType, meta: DataTypeMeta,
                  code: str = "") -> str | None:
        """取 `MAX(date_column)`，截前 10 位作为 `YYYY-MM-DD` 返回。"""
        if not meta.date_column:
            return None
        conn = self._conn()
        try:
            table = self._table_name(data_type)
            try:
                conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1')
            except sqlite3.OperationalError:
                return None

            conditions = []
            params = []
            if code and meta.code_column:
                conditions.append(f'"{meta.code_column}" = ?')
                params.append(code)

            where = ""
            if conditions:
                where = " WHERE " + " AND ".join(conditions)

            sql = f'SELECT MAX("{meta.date_column}") FROM "{table}"{where}'
            result = conn.execute(sql, params).fetchone()
            if result and result[0]:
                # 截前 10 位：兼容带时间戳的日期字符串
                return str(result[0])[:10]
            return None
        finally:
            conn.close()

    def exists(self, data_type: DataType, meta: DataTypeMeta,
               code: str = "") -> bool:
        """表存在性 + （可选）code 行存在性双判定。"""
        conn = self._conn()
        try:
            table = self._table_name(data_type)
            try:
                conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1')
            except sqlite3.OperationalError:
                return False
            if code and meta.code_column:
                sql = f'SELECT 1 FROM "{table}" WHERE "{meta.code_column}" = ? LIMIT 1'
                r = conn.execute(sql, [code]).fetchone()
                return r is not None
            sql = f'SELECT 1 FROM "{table}" LIMIT 1'
            r = conn.execute(sql).fetchone()
            return r is not None
        finally:
            conn.close()