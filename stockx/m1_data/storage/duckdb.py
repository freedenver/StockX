"""stockx/m1_data/storage/duckdb.py — DuckDB 存储实现（M1 数据层 · 落盘侧）

【01 模块定位】
  层归属：M1 数据层 · 存储实现（写入侧）。是 DataStorage 契约的 DuckDB 实现，
        由 pipeline / 同步脚本实例化后写入各业务表。
  上游依赖：duckdb 直连（**不经** stockx/db.py）、pandas、m1_data/config 的 DUCKDB_PATH、
        m1_data/schemas 的表结构定义（TableSchema / ALL_SCHEMAS / 表名常量）。
  下游引用：所有需要写库的同步链路；因子层只读时不走本类（走 stockx/db.py）。
  一句话原则：DuckDB 是默认存储 —— 5000+ 标的 × 30000+ 根 K 线（1.5 亿行量级）
  不需要服务器进程即可支撑，且能直接跑标准 SQL。

【02 作用与目的】
  1. 幂等建表：启动时按 ALL_SCHEMAS 逐表 CREATE TABLE IF NOT EXISTS，
     使「首次运行」与「重复运行」行为一致，无需人工迁移。
  2. 统一 upsert：所有 write_* 都用 DuckDB 的 INSERT OR REPLACE，
     以主键冲突覆盖旧值 —— 同一交易日重跑同步不会产生重复行。
  3. 水位记录：sync_watermark 表记录每类数据的最后同步日期，供 M8 新鲜度监控。
  4. Parquet 联邦视图：用于分钟线等超大规模数据（本文件当前未实现，见 05 节）。

【03 输入 / 输出】
  __init__(db_path) → 建连 + 幂等建表（db_path 缺省取 DUCKDB_PATH）
  write_bars(df, freq) / read_bars(symbols, start, end, freq, adjust)
  write_securities(df) / read_securities(as_of)
  write_financials(df) / read_financials(symbols, fields, report_dates)
  write_valuation(df) / read_valuation(symbols, dates)
  write_margin(df) / read_margin(symbols, dates)
  write_watermark(data_type, last_date, source, symbol, rows_written)
  read_watermarks() → {data_type: {symbol: {...}}}
  所有 write_* 返回写入行数（int），空表输入统一返回 0。

【04 关键口径】
  - 频率到表名映射：'1d'→bars_1d，'1w'→bars_1w，'1M'→bars_1m；未知 freq 默认落到 bars_1d。
  - 日期列一律 pd.to_datetime 后再入库，避免字符串与 DATE 类型比较时排序错乱。
  - 证券主表口径：**仅沪深**（market IN ('SH','SZ')），北交所（含 920 号段）统一排除，
    避免上游各自打补丁造成口径分裂。
  - point-in-time（as_of 非空时）：list_date <= as_of 且 (delist_date 为空或 > as_of)，
    这是唯一无幸存者偏差的取法。
  - 批量写入用 register 临时视图 + INSERT OR REPLACE ... SELECT *，失败再逐行兜底。

【05 限制与已知缺陷】
  - **复权是空实现**：_apply_fq_adjustment 直接 return df，adjust='qfq'/'hfq' 时
    调用方拿到的是**未复权**价格却以为已复权 —— 静默错误，比报错更危险。
    使用前必须自行确认，或改用 adj_factors 表在查询侧做复权。
  - write_bars 中拼接了 sql / on_conflict / placeholders 三个变量，但实际执行走的是
    register 批量路径，这些变量是**死代码**，易误导维护者以为走的是逐行 SQL。
  - register + `SELECT *` 依赖 DataFrame 列顺序与表结构列顺序完全一致；
    列顺序不同会静默写错列（不报错），调用方须保证列序或显式指定列名。
  - 本类自己 duckdb.connect，**绕过了** stockx/db.py 的唯一连接入口（PRM 20-10），
    连接参数（只读/线程数）与全局配置可能不一致。
  - SQL 全部用字符串插值拼 symbol/date，无参数化；代码与日期来自内部数据时风险低，
    但 symbol 若含引号会直接破坏语句（当前 6 位数字码不会触发）。
  - read_securities(as_of=None) 走 status=1 分支 —— 这是**当前存活**口径，
    会引入幸存者偏差；历史截面分析必须传 as_of。
  - read_bars 的 start/end 为必填，无法一次取全历史；跨多年回补需分段调用。
  - 无显式事务/批量提交控制，大批量写入中途异常可能留下部分已写入行。
  - 所有 write_* 的异常处理极窄（仅写库失败时逐行兜底），逐行兜底里再失败的行被
    静默丢弃，返回值 rows 与实际入库行数可能不符。

【06 维护指引】
  - 表结构变更 → 只改 m1_data/schemas.py，禁止在此手写 DDL 片段。
  - 实现复权时，优先在查询侧用 adj_factors 表 join，避免把复权结果落盘成第二份真相。
  - 新增业务表 → 在 ALL_SCHEMAS 注册即可自动建表，再补 write_/read_ 方法。
  - 需要只读连接时禁止用本类，改走 stockx/db.py 的 get_connection(read_only=True)。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Sequence
import time

import duckdb
import pandas as pd

from ..config import DUCKDB_PATH
from ..schemas import (
    TableSchema, ALL_SCHEMAS, TABLE_WATERMARK,
    TABLE_BARS_1D, TABLE_SECURITIES,
)


class DuckDBStorage:
    """DuckDB 存储门面：建连 + 幂等建表 + 各业务表 upsert / 查询 + 水位读写。

    构造即建表（Schema initialization is idempotent — safe to call on every startup），
    因此可以放心地在每个同步进程启动时 new 一次，不需要额外的迁移步骤。
    支持 with 语法，退出时自动 close()，避免 DuckDB 文件句柄泄漏。
    """

    def __init__(self, db_path: Path | str | None = None):
        # 未显式传路径时用全局唯一库路径（禁止在此硬编码路径，PRM 20-10）
        self._db_path = Path(db_path) if db_path else DUCKDB_PATH
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(str(self._db_path))
        self._init_schema()

    # ------------------------------------------------------------------
    # Schema initialization
    # ------------------------------------------------------------------

    def _init_schema(self):
        """幂等建表：按 ALL_SCHEMAS 逐表 CREATE TABLE IF NOT EXISTS。

        已存在的表不会被修改 —— 这意味着**加列不会自动生效**，
        表结构变更必须走显式迁移（见 SCHEMA.md）。
        """
        for schema in ALL_SCHEMAS:
            col_defs = [f"{name} {sql_type}" for name, sql_type in schema.columns]
            pk = ", ".join(schema.primary_key)
            ddl = (
                f"CREATE TABLE IF NOT EXISTS {schema.name} ("
                f"{', '.join(col_defs)}, "
                f"PRIMARY KEY ({pk})"
                f")"
            )
            self._conn.execute(ddl)

    # ------------------------------------------------------------------
    # Bars (K-line)
    # ------------------------------------------------------------------

    def write_bars(self, df: pd.DataFrame, freq: str = "1d") -> int:
        """写入 K 线，按 (symbol, date) 主键 upsert。freq: '1d' | '1w' | '1M'。

        缺失的必需列会被补成 None 再入库（不因缺列整批失败）；
        date 统一转 datetime。返回实际写入行数（批量路径失败时退化为逐行写入）。
        注意：下方拼接的 sql / on_conflict 变量是历史遗留死代码，不参与执行。
        """
        table = {"1d": "bars_1d", "1w": "bars_1w", "1M": "bars_1m"}.get(freq, "bars_1d")

        if df.empty:
            return 0

        # 必需列：缺哪列补 None，保证 register 时列集合完整
        required = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
        missing = [c for c in required if c not in df.columns]
        for c in missing:
            df[c] = None

        # 日期列归一化：字符串/时间戳统一成 datetime，避免与 DATE 列比较时错乱
        if "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"])

        # 以下三个变量（col_names / placeholders / sql / on_conflict）为死代码，
        # 真正执行的是后面的 register 批量路径（见模块头 05 节第 2 条）
        col_names = [c for c in required if c in df.columns]
        placeholders = ", ".join(["?"] * len(col_names))
        col_list = ", ".join(col_names)

        # DuckDB INSERT OR REPLACE
        update_cols = [c for c in col_names if c not in ("symbol", "date")]
        if update_cols:
            on_conflict = "ON CONFLICT (symbol, date) DO UPDATE SET " + ", ".join(
                f"{c}=EXCLUDED.{c}" for c in update_cols
            )
        else:
            on_conflict = "ON CONFLICT (symbol, date) DO NOTHING"

        sql = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"

        rows = 0
        try:
            # 批量路径：注册临时视图后整批 SELECT，比逐行快一个数量级
            self._conn.register("_tmp_bars", df[col_names])
            self._conn.execute(
                f"INSERT OR REPLACE INTO {table} SELECT * FROM _tmp_bars"
            )
            rows = len(df)
            self._conn.unregister("_tmp_bars")
        except Exception:
            # 兜底路径：逐行插入，单行失败静默跳过（返回值可能与实际入库数不符）
            for _, row in df.iterrows():
                try:
                    vals = tuple(row[c] for c in col_names)
                    self._conn.execute(sql, vals)
                    rows += 1
                except Exception:
                    pass

        return rows

    def read_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        freq: str = "1d",
        adjust: str = "none",
    ) -> pd.DataFrame:
        """读取 K 线区间，可按 adjust 做即时复权。

        symbols 为空列表时生成的 SQL 会变成 `IN ()` —— DuckDB 会报错，
        因此调用方必须保证 symbols 非空。
        adjust='qfq'/'hfq' 会调用 _apply_fq_adjustment，但该方法当前是空实现
        （返回未复权数据），见模块头 05 节第 1 条。
        """
        table = {"1d": "bars_1d", "1w": "bars_1w", "1M": "bars_1m"}.get(freq, "bars_1d")

        # 代码直接拼进 SQL（无参数化），6 位数字码不会破坏语句
        sym_list = ", ".join(f"'{s}'" for s in symbols)
        sql = (
            f"SELECT * FROM {table} "
            f"WHERE symbol IN ({sym_list}) "
            f"AND date >= '{start}' AND date <= '{end}' "
            f"ORDER BY symbol, date"
        )

        df = self._conn.execute(sql).df()
        if df.empty:
            return df

        # 复权分支：当前为 no-op，调用方不得假定返回的是复权价
        if adjust in ("qfq", "hfq"):
            df = self._apply_fq_adjustment(df, adjust)

        return df

    def _apply_fq_adjustment(self, df: pd.DataFrame, method: str) -> pd.DataFrame:
        """【空实现】复权调整占位：直接原样返回未复权数据。

        设计意图是「落盘只存原始价，复权在查询侧用 adj_factors 表计算」，
        但该方法尚未实现 —— 传入 qfq/hfq 会静默返回未复权价，
        下游若按复权价做收益率/回撤计算会得到错误结果。
        """
        # For now, return unadjusted — fq-factor computation is pending
        # Phase 1: store raw data; fq adjustment done at query time via adj_factors table
        return df

    # ------------------------------------------------------------------
    # Securities
    # ------------------------------------------------------------------

    def write_securities(self, df: pd.DataFrame) -> int:
        """写入/更新证券主表（按主键 upsert）。

        updated_at 缺失时自动补当天日期，便于识别陈旧记录。
        注意：register 后 `SELECT *` 依赖 df 列顺序与表结构一致（见 05 节第 3 条）。
        """
        if df.empty:
            return 0
        df = df.copy()
        if "updated_at" not in df.columns:
            df["updated_at"] = pd.Timestamp.now().date()

        self._conn.register("_tmp_sec", df)
        self._conn.execute(
            "INSERT OR REPLACE INTO securities SELECT * FROM _tmp_sec"
        )
        self._conn.unregister("_tmp_sec")
        return len(df)

    def read_securities(self, as_of: date | None = None) -> pd.DataFrame:
        """读取证券主表；as_of 非空时为 point-in-time 安全取法。

        口径：仅沪深（market IN ('SH','SZ')）。北交所（BJ，含 920xxx 号段）不在
        bars_1d / 因子层的覆盖范围内，在此统一排除，避免上游各自打补丁。

        两种分支的语义差异必须分清：
          - as_of 非空：按上市/退市日期还原**历史当时**的可交易集合（无幸存者偏差）；
          - as_of 为空：按 status=1 取**当前存活**标的，含幸存者偏差，禁止用于历史截面。
        """
        if as_of:
            # 历史截面：上市日 <= as_of 且（未退市 或 退市日 > as_of）
            sql = (
                f"SELECT * FROM securities "
                f"WHERE market IN ('SH','SZ') "
                f"AND list_date <= '{as_of}' "
                f"AND (delist_date IS NULL OR delist_date > '{as_of}')"
            )
        else:
            # 当前截面：只看存活标记，会漏掉已退市标的
            sql = (
                "SELECT * FROM securities "
                "WHERE status = 1 AND market IN ('SH','SZ')"
            )
        return self._conn.execute(sql).df()

    # ------------------------------------------------------------------
    # Financials
    # ------------------------------------------------------------------

    def write_financials(self, df: pd.DataFrame) -> int:
        """写入财务三表数据（按 (symbol, report_date) 主键 upsert）。

        关键列 symbol / report_date 任一缺失即整批放弃（返回 0），
        因为缺主键的行无法定位冲突，强行写入会产生重复报表行。
        """
        if df.empty:
            return 0
        required = ["symbol", "report_date"]
        df = df.copy()
        for c in required:
            if c not in df.columns:
                return 0
        # 报告期统一转 datetime，保证与 DATE 列可比较、可排序
        if "report_date" in df.columns:
            df["report_date"] = pd.to_datetime(df["report_date"])

        self._conn.register("_tmp_fin", df)
        self._conn.execute(
            "INSERT OR REPLACE INTO financials SELECT * FROM _tmp_fin"
        )
        self._conn.unregister("_tmp_fin")
        return len(df)

    def read_financials(
        self,
        symbols: Sequence[str],
        fields: Sequence[str],
        report_dates: Sequence[date] | None = None,
    ) -> pd.DataFrame:
        """读取指定标的、指定字段的财务数据（可按报告期过滤）。

        point-in-time 语义说明：本方法**只按 report_date 精确匹配**，不做
        「公告披露日」过滤 —— 报告期与披露日之间存在时滞，若下游需要严格
        point-in-time，必须自行用披露日字段再过滤一层。
        fields 为空时退化为 `SELECT *`（取全列，I/O 成本更高）。
        """
        # 代码直接拼进 SQL；symbols 为空会生成 `IN ()` 并报错
        sym_list = ", ".join(f"'{s}'" for s in symbols)
        field_list = ", ".join(fields) if fields else "*"

        sql = f"SELECT {field_list} FROM financials WHERE symbol IN ({sym_list})"
        if report_dates:
            # 报告期白名单：多个报告期用 IN 一次性取回
            dates = ", ".join(f"'{d}'" for d in report_dates)
            sql += f" AND report_date IN ({dates})"
        sql += " ORDER BY symbol, report_date"

        return self._conn.execute(sql).df()

    # ------------------------------------------------------------------
    # Valuation
    # ------------------------------------------------------------------

    def write_valuation(self, df: pd.DataFrame) -> int:
        """写入日度估值数据（PE/PB/市值/换手等，按 (symbol, date) 主键 upsert）。"""
        if df.empty:
            return 0
        df = df.copy()
        if "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"])

        self._conn.register("_tmp_val", df)
        self._conn.execute(
            "INSERT OR REPLACE INTO valuation SELECT * FROM _tmp_val"
        )
        self._conn.unregister("_tmp_val")
        return len(df)

    def read_valuation(
        self, symbols: Sequence[str], dates: Sequence[date] | None = None
    ) -> pd.DataFrame:
        """读取估值数据；dates 为空则取这些标的的全部历史估值。

        用于计算 PE 分位（C4）时，必须取足够长的历史窗口（PE_QUANTILE_YEARS），
        因此通常不传 dates 而由调用方在本地截取分位窗口。
        """
        # 代码直接拼进 SQL；symbols 为空会生成 `IN ()` 并报错
        sym_list = ", ".join(f"'{s}'" for s in symbols)
        sql = f"SELECT * FROM valuation WHERE symbol IN ({sym_list})"
        if dates:
            date_list = ", ".join(f"'{d}'" for d in dates)
            sql += f" AND date IN ({date_list})"
        sql += " ORDER BY symbol, date"
        return self._conn.execute(sql).df()

    # ------------------------------------------------------------------
    # Margin trading
    # ------------------------------------------------------------------

    def write_margin(self, df: pd.DataFrame) -> int:
        """写入融资融券数据（按 (symbol, date) 主键 upsert）。"""
        if df.empty:
            return 0
        df = df.copy()
        if "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"])

        self._conn.register("_tmp_margin", df)
        self._conn.execute(
            "INSERT OR REPLACE INTO margin SELECT * FROM _tmp_margin"
        )
        self._conn.unregister("_tmp_margin")
        return len(df)

    def read_margin(
        self, symbols: Sequence[str] | None = None, dates: Sequence[date] | None = None
    ) -> pd.DataFrame:
        """读取融资融券数据；symbols / dates 均可选，两个都为空时返回全表。

        注意与 read_bars / read_valuation 的差异：本方法允许 symbols 为空
        （走 `WHERE 1=1` 占位），因此可用于全市场两融总量统计。
        """
        sql = "SELECT * FROM margin WHERE 1=1"
        if symbols:
            sym_list = ", ".join(f"'{s}'" for s in symbols)
            sql += f" AND symbol IN ({sym_list})"
        if dates:
            date_list = ", ".join(f"'{d}'" for d in dates)
            sql += f" AND date IN ({date_list})"
        sql += " ORDER BY symbol, date"
        return self._conn.execute(sql).df()

    # ------------------------------------------------------------------
    # Watermark (M8 freshness monitoring)
    # ------------------------------------------------------------------

    def write_watermark(self, data_type: str, last_date: date | str,
                        source: str = "", symbol: str = "*",
                        rows_written: int = 0) -> None:
        """记录同步水位（供 M8 新鲜度监控判定数据是否过期）。

        主键为 (data_type, symbol)，INSERT OR REPLACE 保证同一数据类型的
        同一条水位线只保留最新值；symbol 默认 '*' 表示全市场级别的同步。
        updated_at 由 SQL 的 NOW() 生成，取的是**数据库侧时间**而非进程时间。
        """
        self._conn.execute(
            "INSERT OR REPLACE INTO sync_watermark "
            "(data_type, symbol, last_date, source, rows_written, updated_at) "
            "VALUES (?, ?, ?, ?, ?, NOW())",
            (data_type, symbol, str(last_date), source, rows_written)
        )

    def read_watermarks(self) -> dict[str, dict]:
        """读取全部水位，按 {data_type: {symbol: {...}}} 两层字典返回。

        空值归一化：last_date / updated_at 为空时转 None 或空串，
        rows_written 为空时转 0，避免下游做 None 比较时抛错。
        """
        rows = self._conn.execute(
            "SELECT data_type, symbol, last_date, source, rows_written, "
            "updated_at FROM sync_watermark ORDER BY data_type, symbol"
        ).fetchall()
        result: dict[str, dict] = {}
        for row in rows:
            dt, sym, ld, src, rw, ua = row
            if dt not in result:
                result[dt] = {}
            result[dt][sym] = {
                "last_date": str(ld) if ld else None,
                "source": src or "",
                "rows_written": rw or 0,
                "updated_at": str(ua) if ua else "",
            }
        return result

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        """关闭 DuckDB 连接（幂等：_conn 已释放时不做动作）。"""
        if self._conn:
            self._conn.close()

    def __enter__(self):
        """支持 with 语法：进入时返回自身，供 `with DuckDBStorage() as s:` 使用。"""
        return self

    def __exit__(self, *args):
        """退出 with 块时无条件关闭连接（异常路径也会执行）。"""
        self.close()

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    def execute(self, sql: str, params=None) -> duckdb.DuckDBPyRelation:
        """执行任意 SQL（逃生舱口），返回 DuckDBPyRelation 而非游标。

        返回 Relation 而不是 cursor 的原因：Relation 支持 .df() / .fetchall()
        等惰性取数方式，且不持有游标生命周期，便于链式调用。
        注意：这是绕过 write_/read_ 封装的口子，禁止在此拼装未经校验的
        外部输入（会破坏表结构约束）。
        """
        if params:
            return self._conn.execute(sql, params)
        return self._conn.execute(sql)

    def table_exists(self, name: str) -> bool:
        """判断表是否存在（查 information_schema，走参数化，不受表名注入影响）。"""
        r = self._conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_name=?",
            (name,)
        ).fetchone()
        return r[0] > 0

    def count(self, table: str, where: str = "") -> int:
        """统计表行数，可选 where 过滤条件。

        注意：table 与 where 都直接拼进 SQL，属调试/自检用途；
        业务查询禁止把用户输入传进 where（无参数化保护）。
        """
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return self._conn.execute(sql).fetchone()[0]