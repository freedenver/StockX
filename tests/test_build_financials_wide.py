"""tests/test_build_financials_wide.py — financials 宽表 TTM / 同比口径回归测试

【01 模块定位】
  层归属：验证域 · M1 数据层 `scripts/build_financials_wide.py`。
  上游依赖：`pytest`、`pandas`、`stockx.db.connect`（真实库校验）。
  下游引用：被 `pytest tests/` 收集；改动 TTM 公式或同比口径时以此文件为门禁。
  一句话原则：**「算不出来」必须留 NULL，绝不允许静默回退成另一个口径的值。**

【02 作用与目的】
  锁死 v5.5.7 修复的那个事故：旧实现
  `COALESCE(annual + ytd − same, ytd)` 在上年同期缺失时把**累计值**留在 TTM 列，
  `revenue_growth` 再拿它当分母，导致全市场营收同比中位数被推到 354% / 117%。
  三层断言：
    1. 结构层：`WIDE_COLUMNS` 与 `schemas.TABLE_FINANCIALS` 列一致、新列在末尾；
    2. 语义层：`revenue_growth` 是累计同比、`revenue_growth_ttm` 才是 TTM 同比、
       `flow_basis` 正确标注；合成数据下手算校验；
    3. 数据层：真实库中全市场营收同比中位数落在合理区间（不再是三位数）。

【03 输入 / 输出】
  输入：合成数值（语义层）；真实库 `data/db/stockx.duckdb`（数据层，
        库不存在则 `pytest.skip`）。
  输出：断言结果。

【04 关键口径】
  - 累计同比 = `YTD(t) / YTD(t−4Q) − 1`；
  - TTM 同比 = `TTM(t) / TTM(t−4Q) − 1`，任一端不可算则为 NULL；
  - TTM = 年报 + 本期累计 − 上年同期累计（mo≠12）；mo=12 时 TTM = 累计；
  - `flow_basis ∈ {'TTM','YTD'}`，'YTD' 表示流量科目已回退为同期累计。

【05 限制与已知缺陷】
  - 语义层用手算函数复刻公式，不跑真实 SQL（避免测试期写库）；
    公式与脚本的一致性由「不许出现 COALESCE 回退」的源码断言守住；
  - 不验证 `bps` 的股本面值假设（已知缺陷，见脚本 05 节）。

【06 维护指引】
  - 改 TTM 公式 → 同步本文件 `TestTtmFormula` 的手算期望值；
  - 运行：`python -m pytest tests/test_build_financials_wide.py -q`。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stockx.db import DB_PATH, connect  # noqa: E402
from stockx.m1_data.schemas import TABLE_FINANCIALS  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "build_financials_wide", ROOT / "scripts" / "build_financials_wide.py"
)
bfw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bfw)


# ============================================================================
# 1. 结构层：列定义三处必须对齐
# ============================================================================

class TestColumnContract:
    def test_wide_columns_match_schema(self):
        """WIDE_SQL 的输出列必须与 schemas.TABLE_FINANCIALS 完全一致（顺序敏感）。

        `write_financials` 用 `INSERT ... SELECT *` 按位置匹配，
        列数不一致会静默错位（比报错更危险）。
        """
        schema_cols = tuple(name for name, _ in TABLE_FINANCIALS.columns)
        assert bfw.WIDE_COLUMNS == schema_cols, (
            f"列不一致\n  WIDE_COLUMNS : {bfw.WIDE_COLUMNS}\n  schema       : {schema_cols}"
        )

    def test_new_columns_at_tail(self):
        """新增列必须在末尾 —— ALTER TABLE ADD COLUMN 只能追加，无法插到中间。"""
        assert bfw.WIDE_COLUMNS[-2:] == ("revenue_growth_ttm", "flow_basis")

    def test_new_columns_registered(self):
        """NEW_COLUMNS 与 WIDE_COLUMNS 尾部一一对应，否则迁移会漏列。"""
        assert tuple(n for n, _ in bfw.NEW_COLUMNS) == bfw.WIDE_COLUMNS[-2:]

    def test_no_coalesce_fallback_in_ttm(self):
        """核心回归：TTM 计算块里不允许再出现 COALESCE(...ytd) 形式的静默回退。

        这是 v5.5.7 事故的根因写法，任何人改回去都必须先让这个断言失败。
        """
        sql = bfw.WIDE_SQL
        ttm_block = sql[sql.index("ttm AS ("):sql.index("scored AS (")]
        assert "COALESCE(rev_total_annual" not in ttm_block
        assert "COALESCE(np_annual" not in ttm_block
        assert "IS NOT NULL" in ttm_block, "缺少 IS NOT NULL 保护"


# ============================================================================
# 2. 语义层：手算对照（不依赖数据库）
# ============================================================================

def _ttm(ytd: float, annual: float | None, same: float | None, mo: int) -> float | None:
    """复刻脚本 04 节的 TTM 公式，用于手算对照。"""
    if mo == 12:
        return ytd
    if annual is None or same is None:
        return None
    return annual + ytd - same


class TestTtmFormula:
    def test_annual_report_ttm_equals_ytd(self):
        """年报（mo=12）：TTM 就是累计值本身。"""
        assert _ttm(1741.44, None, None, 12) == pytest.approx(1741.44)

    def test_q3_ttm(self):
        """茅台 2025Q3：上年年报 1741.44 + 本期累计 1309.04 − 上年同期 1231.23。"""
        assert _ttm(1309.04, 1741.44, 1231.23, 9) == pytest.approx(1819.25)

    def test_missing_same_returns_none(self):
        """核心回归：上年同期缺失必须返回 None，不能回退成 1309.04（累计值）。"""
        assert _ttm(1309.04, 1741.44, None, 9) is None

    def test_missing_annual_returns_none(self):
        assert _ttm(1309.04, None, 1231.23, 9) is None

    def test_yoy_ytd_vs_ttm_differ(self):
        """同一只票的累计同比与 TTM 同比数值不同，证明两列口径确实分离。"""
        g_ytd = (1309.04 / 1231.23 - 1) * 100
        assert g_ytd == pytest.approx(6.32, abs=0.01)

        ttm_2025q3 = 1819.25
        ttm_2024q3 = 1231.23 + (1741.44 - 1231.23)
        g_ttm = (ttm_2025q3 / ttm_2024q3 - 1) * 100
        assert g_ttm != pytest.approx(g_ytd, abs=0.01), "两列口径不应相同"


# ============================================================================
# 3. 数据层：真实库分布（核心价值断言）
# ============================================================================

_db_ready = pytest.mark.skipif(
    not DB_PATH.exists(), reason=f"库文件不存在：{DB_PATH}"
)


def _has_column(conn, table: str, col: str) -> bool:
    return col in {r[0] for r in conn.execute(f"DESCRIBE {table}").fetchall()}


@_db_ready
class TestRealDatabase:
    def test_columns_exist(self):
        """修复脚本跑过后，两个新列必须已存在。"""
        with connect(read_only=True) as conn:
            assert _has_column(conn, "financials", "revenue_growth_ttm")
            assert _has_column(conn, "financials", "flow_basis")

    def test_flow_basis_domain(self):
        """flow_basis 只能取 TTM / YTD 两个值。"""
        with connect(read_only=True) as conn:
            rows = conn.execute(
                "SELECT DISTINCT flow_basis FROM financials"
            ).fetchall()
        vals = {r[0] for r in rows}
        assert vals, "flow_basis 全为空"
        assert vals <= {"TTM", "YTD"}, f"出现非法 flow_basis：{vals}"

    def test_revenue_growth_median_sane(self):
        """核心断言：全市场营收同比中位数必须是「个位数百分比」，不能是三位数。

        修复前 2026-03-31 为 354.48、2026-06-30 为 117.01；
        修复后应落在 -10% ~ +15%（当前实测 5.30 / 5.43）。
        """
        with connect(read_only=True) as conn:
            rows = conn.execute("""
                SELECT report_date, count(*) n, median(revenue_growth) med
                FROM financials
                WHERE report_date >= DATE '2026-03-31'
                  AND revenue_growth IS NOT NULL
                GROUP BY 1 ORDER BY 1
            """).fetchall()
        assert rows, "无 2026-03-31 之后的营收同比数据"
        for report_date, n, med in rows:
            if n < 100:  # 覆盖过少的报告期不做分布断言
                continue
            assert -10.0 <= med <= 15.0, (
                f"{report_date} 营收同比中位数 {med:.2f}% 越界 —— "
                f"疑似 TTM 静默回退回归（事故值 354%/117%）"
            )

    def test_ttm_growth_only_when_basis_ttm(self):
        """revenue_growth_ttm 有值时，flow_basis 必须是 TTM（口径自洽）。"""
        with connect(read_only=True) as conn:
            bad = conn.execute("""
                SELECT count(*) FROM financials
                WHERE revenue_growth_ttm IS NOT NULL AND flow_basis <> 'TTM'
            """).fetchone()[0]
        assert bad == 0, f"{bad} 行的 TTM 同比与 flow_basis 不一致"

    def test_known_gap_periods_mostly_ytd(self):
        """2025Q1/H1 的 TTM 大面积不可算（库内 2024Q1/H1 原始数据只有 300 余只），
        这两期应「少量 TTM（约 280 只）、绝大多数 YTD」，不允许整列都是 TTM。

        若将来补全了 2024Q1/H1 历史数据，这条断言会自然失效 —— 届时把阈值调宽即可，
        但**不能**改成「允许 TTM 与 YTD 混杂而不报错」，因为混杂正是事故的形态。
        """
        with connect(read_only=True) as conn:
            rows = conn.execute("""
                SELECT report_date, flow_basis, count(*) n
                FROM financials
                WHERE report_date IN (DATE '2025-03-31', DATE '2025-06-30')
                GROUP BY 1, 2 ORDER BY 1, 2
            """).fetchall()
        assert rows, "2025Q1/H1 无数据"

        by_period: dict[str, dict[str, int]] = {}
        for report_date, basis, n in rows:
            by_period.setdefault(str(report_date), {})[basis] = n

        for period, dist in by_period.items():
            n_ttm = dist.get("TTM", 0)
            n_ytd = dist.get("YTD", 0)
            assert n_ytd > n_ttm * 5, (
                f"{period} 的 TTM/YTD 分布异常（TTM={n_ttm}, YTD={n_ytd}）："
                f"该期上年同期数据缺口未按预期生效"
            )

    def test_no_null_flow_basis(self):
        """flow_basis 不允许为 NULL —— NULL 说明存在未经新口径回填的孤儿行。

        修复时执行过 `build_financials_wide.py --apply --prune`，孤儿行应已清零。
        """
        with connect(read_only=True) as conn:
            n = conn.execute(
                "SELECT count(*) FROM financials WHERE flow_basis IS NULL"
            ).fetchone()[0]
        assert n == 0, (
            f"{n} 行 flow_basis 为 NULL，请重跑 "
            f"`python scripts/build_financials_wide.py --apply --prune`"
        )

