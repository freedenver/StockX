"""scripts/build_financials_wide.py — financials_raw(EAV) → financials(宽表) 派生链路

【01 模块定位】
  层归属：M1 数据层 · 派生链路（`financials_raw` 明细科目 → `financials` 宽表）。
  上游依赖：`financials_raw`（EAV：`symbol / report_date / item_code / value`）、
           `securities`（限定在册标的）、`stockx/db.py`（唯一连接入口，PRM 20-10）、
           `stockx.m1_data.storage.DuckDBStorage.write_financials`（官方写入口）。
  下游引用：`read_financials` 及其全部调用方 —— M2 哲学家筛选器
           （Graham NCAV / Buffett-Munger / Munger 逆向 / Fisher / Lynch）。
  一句话原则：**宽表的每一列都由 EAV 明细推导，不引入任何外部数据源。**

【02 作用与目的】
  修复结构性数据缺口：`financials` 宽表 0 行（`docs/duckdb_guide.md` 记载「无任何写入方」），
  导致依赖它的筛选器恒返回空池。本模块补齐「EAV → 宽表」这一环。

  12 列口径（列定义见 `stockx/m1_data/schemas.py::TABLE_FINANCIALS`）：
    revenue        营业总收入（缺失回退营业收入）TTM
    net_profit     归属于母公司所有者的净利润 TTM
    eps            基本每股收益（**报告期累计原值**，非 TTM）
    bps            每股净资产 = 归母权益 / 实收资本(或股本)
    roe            net_profit_ttm / 归母权益 × 100
    net_margin     net_profit_ttm / revenue_ttm × 100
    gross_margin   (营业收入_ttm − 营业成本_ttm) / 营业收入_ttm × 100
    revenue_growth revenue_ttm / 上年同期 revenue_ttm − 1（×100）
    debt_ratio     负债合计 / 资产总计 × 100
    current_ratio  流动资产合计 / 流动负债合计（倍）

【03 输入 / 输出】
  输入：`--apply`（缺省 dry-run）、`--since`（起始报告期，缺省全量）、
        `--prune`（删除派生结果中已不存在的孤儿行，须与 `--apply` 同用）。
  输出：控制台覆盖率、`flow_basis` 分布、各期增速中位数；`--apply` 时写 `financials` 宽表。

【04 关键口径】
  - **流量科目走 TTM，存量科目走时点**：`financials_raw` 的利润表 / 现金流量表是
    「年初至报告期末」累计口径，直接当单期值会让 Q1 的 ROE 只有年度的 1/4。
    因此流量科目换算成滚动 12 个月：
      mo=12 → TTM = 本期累计；
      mo≠12 → TTM = 上年年报 + 本期累计 − 上年同期累计；
      **上年年报或上年同期缺失 → TTM = NULL（不再回退累计值）**。
  - **⚠️ v5.5.7 修复（静默回退污染同比）**：旧实现写作
    `COALESCE(annual + ytd − same, ytd)`，当「上年同期」缺失时把**累计值**留在了 TTM 列，
    而 `revenue_growth` 又拿它当分母。库内 `2024-03-31 / 2024-06-30` 仅有 312 / 322 只
    （覆盖率 5.6%），导致 `2025-03-31 / 2025-06-30` 两期整列回退成累计值，
    再被 `2026-03-31 / 2026-06-30` 的同比当分母 → 全市场营收增速中位数被推到
    **354% / 117%**（真实值约 5%）。修复后该字段口径如下：
  - **`revenue_growth` 恒为「累计同比」（YTD YoY）**：`YTD(t) / YTD(t−4Q) − 1`。
    这是 A 股通用的「营收同比增长率」口径，全期可算、时间轴上口径统一（Q1 即单季同比，
    年报即全年同比），不受 TTM 缺口影响。
  - **`revenue_growth_ttm` 为「TTM 同比」辅助列**：仅当本期与上年同期的 TTM 都可算时才有值，
    用于与估值（PE_TTM）配套验证；为 NULL 表示数据缺口，**禁止**用累计同比去填空。
  - **`flow_basis` 标注本行流量口径**：'TTM' = TTM 可算；'YTD' = TTM 不可算、
    `revenue` / `net_profit` / `roe` 等已回退为同期累计值（比率类如 `net_margin` /
    `gross_margin` / `debt_ratio` 不受累计影响，`roe` 会被低估，下游需自行判断）。
  - **ROE 分母用期末归母权益**（不用期初期末平均），与 `value_screens.load_fundamentals`
    的年报 ROE 口径一致，保证同一条票在两处口径下数值可比。
  - **gross_margin 的分子分母都用「营业收入」**（不用营业总收入）：
    营业总收入含利息/手续费等其它业务收入，与「营业成本」不配对，会系统性抬高毛利率。
    `revenue` 列本身仍按 `营业总收入` 优先，与 `value_screens` 口径一致。
  - **单位统一为百分数**：roe / net_margin / gross_margin / debt_ratio / revenue_growth
    均存 0–100 的百分数（筛选器阈值 MIN_ROE=15 / MAX_DEBT_RATIO=60 即按此口径）。
    `current_ratio` 是倍数，`eps`/`bps` 是元/股。
  - **保留全部报告期**（不裁成只剩年报）：Lynch 筛选器明确取 `tail(4)` 近似 4 个季度，
    只有季度行才能满足；裁成年度会让其增长率窗口变成 4 年。
  - **幂等**：`INSERT OR REPLACE` 按 `(symbol, report_date)` 覆盖，可反复执行；
    新增列由 `_ensure_columns()` 以 `ALTER TABLE ... IF NOT EXISTS` 自愈。

【05 限制与已知缺陷】
  - **依赖 `financials_raw` 的科目命名**：科目名是中文原文（新浪/东财口径），
    源端改名（如「归属于母公司的净利润」→「归属于母公司所有者的净利润」）时需同步
    `_ITEM_*` 常量；本模块对常见别名做了 IN 兜底，但仍可能漏。
  - **`2025-03-31` / `2025-06-30` 两期 TTM 永久不可算**：库内 `2024-03-31` / `2024-06-30`
    只有 312 / 322 只标的，缺「上年同期」这一项，TTM 在数学上无法重建（不能用年报反推，
    会引入 2025 下半年数据的前视）。这两行 `flow_basis='YTD'`、`revenue_growth_ttm=NULL`，
    `revenue_growth` 仍可用（同期累计同比，仅覆盖 311 / 322 只）。
  - **`revenue_growth` 在 2025Q1/H1 只覆盖约 320 只**：同源于上述缺口，属数据可得性约束。
  - **`bps` 依赖「实收资本(或股本)」的元单位假设**：面值非 1 元的标的（极少）会失真。
  - **金融股 `gross_margin` 为 NULL**：银行/保险不披露营业成本，按缺失处理（不插值、不填零，
    PRM 20-30）；Fisher 的毛利率门槛因此会把金融股排除在外，属口径使然而非缺陷。
  - **不做 as_of 截断**：与 `read_financials` 一致，本表是「按报告期」的完整历史，
    point-in-time 截断由调用方按 `report_date` 自行处理。
  - **首次全量耗时**：约 6 百万行 EAV 做一次透视，单次数秒到数十秒，非增量。

【06 维护指引】
  - 科目映射变更 → 只改顶部 `_ITEM_*` 常量。
  - 新增宽表列 → 先改 `schemas.py::TABLE_FINANCIALS`，再改 `WIDE_SQL` 的 SELECT 清单，
    最后补 `_ensure_columns()` 的 ALTER 清单（保持三处列顺序一致，`INSERT ... SELECT *` 依赖位置）。
  - 口径变更后必跑校验：`python scripts/build_financials_wide.py`（dry-run 会打印
    `flow_basis` 分布与各期增速中位数），确认全市场营收增速中位数落在 −10%~+15% 再 `--apply`。
  - 运行：`python scripts/build_financials_wide.py` → 加 `--apply` 写库。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stockx.m1_data.storage.duckdb import DuckDBStorage

ITEM_REV_TOTAL = ("营业总收入",)
ITEM_REV = ("营业收入",)
ITEM_COST = ("营业成本",)
ITEM_NP_PARENT = ("归属于母公司所有者的净利润", "归属于母公司的净利润")
ITEM_EPS = ("基本每股收益",)
ITEM_EQ_PARENT = (
    "归属于母公司股东权益合计",
    "归属于母公司的股东权益合计",
    "归属于母公司股东的权益",
)
ITEM_EQ_ALL = ("所有者权益(或股东权益)合计",)
ITEM_TA = ("资产总计",)
ITEM_TL = ("负债合计",)
ITEM_CA = ("流动资产合计",)
ITEM_CL = ("流动负债合计",)
ITEM_SHARES = ("实收资本(或股本)",)

WIDE_COLUMNS = (
    "symbol", "report_date", "roe", "net_margin", "gross_margin", "revenue",
    "net_profit", "revenue_growth", "eps", "bps", "debt_ratio", "current_ratio",
    # v5.5.7 追加（必须保持在末尾，与 schemas.py 顺序、ALTER 追加顺序一致）
    "revenue_growth_ttm", "flow_basis",
)

ALL_ITEMS = (
    ITEM_REV_TOTAL + ITEM_REV + ITEM_COST + ITEM_NP_PARENT + ITEM_EPS
    + ITEM_EQ_PARENT + ITEM_EQ_ALL + ITEM_TA + ITEM_TL + ITEM_CA + ITEM_CL
    + ITEM_SHARES
)


def _in_list(items: tuple[str, ...]) -> str:
    return ", ".join(f"'{i}'" for i in items)


# v5.5.7 新增列：顺序必须与 WIDE_COLUMNS 尾部一致（write_financials 用 SELECT * 位置匹配）
NEW_COLUMNS = (("revenue_growth_ttm", "DOUBLE"), ("flow_basis", "VARCHAR"))


def _ensure_columns(st: DuckDBStorage) -> None:
    """为已存在的旧表补新列（幂等）：ALTER TABLE ADD COLUMN 会追加到末尾，与 WIDE_COLUMNS 对齐。"""
    existing = {r[0] for r in st.execute("DESCRIBE financials").fetchall()}
    for name, typ in NEW_COLUMNS:
        if name not in existing:
            st.execute(f"ALTER TABLE financials ADD COLUMN {name} {typ}")
            print(f"[migrate] financials 新增列 {name} {typ}")


WIDE_SQL = f"""
WITH pit AS (
    SELECT
        symbol,
        report_date,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_REV_TOTAL)}) THEN value END) AS rev_total_ytd,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_REV)})       THEN value END) AS rev_ytd,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_COST)})      THEN value END) AS cost_ytd,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_NP_PARENT)}) THEN value END) AS np_ytd,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_EPS)})       THEN value END) AS eps,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_EQ_PARENT)}) THEN value END) AS eq_parent,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_EQ_ALL)})    THEN value END) AS eq_all,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_TA)})        THEN value END) AS ta,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_TL)})        THEN value END) AS tl,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_CA)})        THEN value END) AS ca,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_CL)})        THEN value END) AS cl,
        MAX(CASE WHEN item_code IN ({_in_list(ITEM_SHARES)})    THEN value END) AS shares
    FROM financials_raw
    WHERE item_code IN ({_in_list(ALL_ITEMS)})
    GROUP BY symbol, report_date
),
keyed AS (
    SELECT *, YEAR(report_date) AS yr, MONTH(report_date) AS mo FROM pit
),
joined AS (
    SELECT
        k.symbol, k.report_date, k.mo,
        k.rev_total_ytd, k.rev_ytd, k.cost_ytd, k.np_ytd,
        k.eps, k.eq_parent, k.eq_all, k.ta, k.tl, k.ca, k.cl, k.shares,
        a.rev_total_ytd AS rev_total_annual,
        a.rev_ytd       AS rev_annual,
        a.cost_ytd      AS cost_annual,
        a.np_ytd        AS np_annual,
        s.rev_total_ytd AS rev_total_same,
        s.rev_ytd       AS rev_same,
        s.cost_ytd      AS cost_same,
        s.np_ytd        AS np_same
    FROM keyed k
    LEFT JOIN keyed a ON a.symbol = k.symbol AND a.yr = k.yr - 1 AND a.mo = 12
    LEFT JOIN keyed s ON s.symbol = k.symbol AND s.yr = k.yr - 1 AND s.mo = k.mo
),
ttm AS (
    SELECT
        symbol, report_date, eps, eq_parent, eq_all, ta, tl, ca, cl, shares,
        rev_total_ytd, rev_ytd, cost_ytd, np_ytd,
        rev_total_same, rev_same, cost_same, np_same,
        -- 上年年报或上年同期缺失时 TTM 置 NULL（v5.5.7：不再静默回退累计值）
        CASE WHEN mo = 12 THEN rev_total_ytd
             WHEN rev_total_annual IS NOT NULL AND rev_total_same IS NOT NULL
                  THEN rev_total_annual + rev_total_ytd - rev_total_same
        END AS rev_total_ttm,
        CASE WHEN mo = 12 THEN rev_ytd
             WHEN rev_annual IS NOT NULL AND rev_same IS NOT NULL
                  THEN rev_annual + rev_ytd - rev_same
        END AS rev_ttm,
        CASE WHEN mo = 12 THEN cost_ytd
             WHEN cost_annual IS NOT NULL AND cost_same IS NOT NULL
                  THEN cost_annual + cost_ytd - cost_same
        END AS cost_ttm,
        CASE WHEN mo = 12 THEN np_ytd
             WHEN np_annual IS NOT NULL AND np_same IS NOT NULL
                  THEN np_annual + np_ytd - np_same
        END AS np_ttm
    FROM joined
),
scored AS (
    SELECT
        t.symbol,
        t.report_date,
        -- 流量科目：TTM 优先，不可算时回退同期累计（由 flow_basis 显式标注）
        COALESCE(t.rev_total_ttm, t.rev_total_ytd) AS revenue,
        COALESCE(t.np_ttm, t.np_ytd)               AS net_profit,
        CASE WHEN COALESCE(t.eq_parent, t.eq_all) > 0
             THEN COALESCE(t.np_ttm, t.np_ytd) / COALESCE(t.eq_parent, t.eq_all) * 100 END AS roe,
        CASE WHEN COALESCE(t.rev_total_ttm, t.rev_total_ytd) > 0
             THEN COALESCE(t.np_ttm, t.np_ytd)
                  / COALESCE(t.rev_total_ttm, t.rev_total_ytd) * 100 END AS net_margin,
        CASE WHEN COALESCE(t.rev_ttm, t.rev_ytd) > 0
                  AND COALESCE(t.cost_ttm, t.cost_ytd) IS NOT NULL
             THEN (COALESCE(t.rev_ttm, t.rev_ytd) - COALESCE(t.cost_ttm, t.cost_ytd))
                  / COALESCE(t.rev_ttm, t.rev_ytd) * 100 END AS gross_margin,
        -- 主同比：累计同比（YTD YoY）—— 全期可算、时间轴口径统一
        CASE WHEN t.rev_total_same > 0
             THEN (t.rev_total_ytd / t.rev_total_same - 1) * 100 END AS revenue_growth,
        -- 辅同比：TTM 同比 —— 仅当本期与上年同期 TTM 均可算
        CASE WHEN p.rev_total_ttm > 0 AND t.rev_total_ttm IS NOT NULL
             THEN (t.rev_total_ttm / p.rev_total_ttm - 1) * 100 END AS revenue_growth_ttm,
        t.eps AS eps,
        CASE WHEN t.shares > 0
             THEN COALESCE(t.eq_parent, t.eq_all) / t.shares END AS bps,
        CASE WHEN t.ta > 0 THEN t.tl / t.ta * 100 END AS debt_ratio,
        CASE WHEN t.cl > 0 THEN t.ca / t.cl END AS current_ratio,
        CASE WHEN t.rev_total_ttm IS NOT NULL THEN 'TTM' ELSE 'YTD' END AS flow_basis
    FROM ttm t
    LEFT JOIN ttm p
           ON p.symbol = t.symbol
          AND p.report_date = CAST(t.report_date - INTERVAL 1 YEAR AS DATE)
),
scoped AS (
    SELECT w.*
    FROM scored w
    JOIN securities s ON s.symbol = w.symbol
    WHERE w.report_date >= CAST(? AS DATE)
)
SELECT {", ".join(WIDE_COLUMNS)} FROM scoped ORDER BY symbol, report_date
"""


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="financials_raw(EAV) → financials(宽表)")
    ap.add_argument("--apply", action="store_true", help="实际写库（缺省 dry-run）")
    ap.add_argument("--since", default="1990-01-01", help="起始报告期，缺省全量")
    ap.add_argument(
        "--prune",
        action="store_true",
        help="删除 financials 中不在本次派生结果里的孤儿行（须与 --apply 同用）",
    )
    args = ap.parse_args()

    with DuckDBStorage() as st:
        _ensure_columns(st)
        df = st.execute(WIDE_SQL, [args.since]).df()

        print(f"派生行数 {len(df)}｜标的 {df['symbol'].nunique()} 只｜"
              f"报告期 {df['report_date'].min()} ~ {df['report_date'].max()}")

        print("\n各列非空覆盖率：")
        for col in WIDE_COLUMNS[2:]:
            n = int(df[col].notna().sum())
            pct = n / len(df) * 100 if len(df) else 0.0
            print(f"  {col:20s} {n:7d} 行（{pct:6.1f}%）")

        print("\nflow_basis 分布（TTM 可算 / 回退同期累计）：")
        print(df["flow_basis"].value_counts(dropna=False).to_string())

        print("\n各报告期营收同比中位数（校验：累计同比应落在 -10%~+15%）：")
        recent = df[df["report_date"] >= pd.Timestamp("2025-03-31")]
        if not recent.empty:
            g = recent.groupby("report_date").agg(
                n=("revenue_growth", "count"),
                med_ytd=("revenue_growth", "median"),
                n_ttm=("revenue_growth_ttm", "count"),
                med_ttm=("revenue_growth_ttm", "median"),
            )
            print(g.round(2).to_string())

        print("\n抽检（最新报告期前 5 只）：")
        latest = df[df["report_date"] == df["report_date"].max()]
        for _, r in latest.head(5).iterrows():
            print(f"  {r['symbol']} {r['report_date']} roe={r['roe']:.2f} "
                  f"gm={r['gross_margin']} nm={r['net_margin']} "
                  f"g_ytd={r['revenue_growth']} g_ttm={r['revenue_growth_ttm']} "
                  f"basis={r['flow_basis']}")

        if not args.apply:
            print("\n[dry-run] 未写库。加 --apply 执行写入。")
            return

        written = st.write_financials(df)
        print(f"\n已写入 financials 宽表 {written} 行")

        if args.prune:
            before = st.count("financials")
            # 孤儿行 = 表里有、但 financials_raw 中已无该 (symbol, report_date) 有效科目的行。
            # 典型来源：源端修正/删除了原始科目，宽表却保留了旧版脚本写入的那一行
            # （新列因此为 NULL）。此处用 financials_raw 反连接判定，与派生范围等价，
            # 避免依赖已被 write_financials 释放的 _tmp_fin 临时视图。
            st.execute(f"""
                DELETE FROM financials
                WHERE (symbol, report_date) NOT IN (
                    SELECT symbol, report_date FROM financials_raw
                    WHERE item_code IN ({_in_list(ALL_ITEMS)})
                    GROUP BY symbol, report_date
                )
            """)
            removed = before - st.count("financials")
            print(f"[prune] 清理孤儿行 {removed} 行（{before} → {st.count('financials')}）")

        print(f"financials 现总行数 {st.count('financials')}")


if __name__ == "__main__":
    main()