"""stockx/m1_data/sources/etf_flow.py — ETF 份额流获取器（M1 数据层子模块）

【01 模块定位】
  层归属：M1 数据层 · 子数据源（非 DataSource 契约实现，未注册进 registries，
        由 ETF 同步脚本直接按函数调用）。
  上游依赖：akshare（必需，缺失则全函数返回空表）、pandas、标准库 time/datetime/pathlib。
  下游引用：ETF 份额同步脚本与落盘层；因子层若使用 ETF 资金流须自行读取落盘结果。
  一句话原则：只从沪深交易所搬 ETF 日度份额并按日差分，不在本模块计算任何因子。

【02 作用与目的】
  ETF 的申购赎回（份额变化）是真实资金进出的直接证据，比二级市场成交量更能反映
  机构配置方向。交易所只公开「份额总量快照」，因此必须靠**相邻交易日差分**才能
  得到净申赎；本模块专门负责这条链路：
    上交所 fund_etf_scale_sse（当日快照） + 深交所 fund_scale_daily_szse（区间历史）
    → 合并 → 按 fund_code 分组做 shift(1) 差分 → 输出 share_change。
  货币/理财类 ETF 被主动剔除：其份额变化由申赎套利驱动，与权益仓位无关，混入会污染
  资金流信号。

【03 输入 / 输出】
  fetch_sse_etf_shares(stat_date) → DataFrame(fund_code, fund_name, date, share_total, market)
  fetch_szse_etf_shares(latest_date, lookback_days) → 同上（market="SZSE"）
  fetch_all_etf_shares(latest_date, lookback_days) → 差分后的合并表（_ETF_COLUMNS）
  save_etf_to_csv(df, csv_path) → 本次新增行数（int）
  输出列（_ETF_COLUMNS）：
    fund_code, date, share_total, share_change, est_net_flow,
    share_unit_verified, market, fund_name
  单位：share_total / share_change 为「份」（上交所接口原单位是万份，见 05 节第 1 条）；
        est_net_flow 当前恒为 None（占位字段，未实现估算）。

【04 关键口径】
  - 差分窗口：同 fund_code 内按 date 排序后取前一行，首个样本必然为 NaN 被过滤。
  - 过滤条件：share_change 非空、非 0，且 share_total / prev_share 都非空；
    即「无变化」与「无上一日样本」都不输出（避免把缺样本当成 0 变化）。
  - 量纲校验：share_total < min_share（默认 1000 万份）时 share_unit_verified=False，
    提示该行份额单位可能不一致（万份 vs 份），须人工复核后才可信。
  - 日期口径：深交所区间查询上限 6 个月，默认只回看 lookback_days（10 天）；
    上交所接口按 stat_date 取单日快照。
  - 频率：每日收盘后一次，依赖 T+1 的交易所份额披露。

【05 限制与已知缺陷】
  - **上交所与深交所份额单位不一致风险**：上交所 fund_etf_scale_sse 返回「万份」，
    深交所 fund_scale_daily_szse 的「基金份额」单位视版本而定；本模块未做统一换算，
    只靠 share_unit_verified 标记，跨市场合并后 share_total 量纲可能相差 1 万倍。
  - 上交所路径的 date 字段直接写回入参 stat_date；当 stat_date=None 时写空串，
    后续 str[:10] 仍为空串 → 该行无法参与差分，等于被静默丢弃。
  - 所有取数异常统一 `return pd.DataFrame()`，无日志、无区分「接口故障 / 无数据 / 无权限」，
    排障只能靠外部复现。
  - 字段名靠 row.get(主名, row.iloc[下标]) 兜底：AKShare 若调整列顺序，会静默取错列。
  - est_net_flow 恒为 None：资金净申赎估算未实现，下游不得据此判断「无净流入」。
  - 深交所区间查询按自然日计算 lookback_days，含周末与节假日，实际覆盖交易日少于
    名义天数；长假日可能拿不到两个样本，导致整批 share_change 为空。
  - 货币 ETF 识别靠中文关键词（货币/货基/保证金/现金/闲钱/理财金），改名或新增
    同类产品会漏判。
  - save_etf_to_csv 是 CSV 旁路持久化，与 DuckDB 主库并行，一致性无人校验。

【06 维护指引】
  - 统一份额量纲时，必须同时改 _compute_share_diff 的 min_share 阈值与 SCHEMA.md。
  - 新增输出列 → 同步 _ETF_COLUMNS 与 etf_share_flow 表定义。
  - 货币 ETF 关键词表如需扩充，只改 _is_money_etf，禁止在下游再判一次。
  - 本文件禁止做因子计算、禁止写 DuckDB（落盘由 storage 层负责）。
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd

_ak_module: object | None = None
_ak_checked: bool = False


def _get_ak():
    """懒加载并缓存 akshare；未安装返回 None（各 fetch 函数据此直接返回空表）。"""
    global _ak_module, _ak_checked
    if not _ak_checked:
        _ak_checked = True
        try:
            import akshare
            _ak_module = akshare
        except ImportError:
            _ak_module = None
    return _ak_module


# ============================================================================
# 输出列
# ============================================================================
_ETF_COLUMNS = [
    "fund_code", "date", "share_total",
    "share_change", "est_net_flow",
    "share_unit_verified", "market", "fund_name",
]


def _safe_float(v) -> float | None:
    """转 float 并剥离千分位逗号（含全角逗号）；失败返回 None。

    交易所接口的数字常带千分位（"1,234,567"），直接 float() 会失败，
    因此先做字符清洗；清洗后仍失败才判为缺失（不用 0 兜底，见 SSM 10-10）。
    """
    if v is None:
        return None
    try:
        s = str(v).replace(",", "").replace("，", "").strip()
        return float(s)
    except (ValueError, TypeError):
        return None


def _is_money_etf(name: str) -> bool:
    """判断是否为货币/理财类 ETF（命中任一关键词即剔除）。

    剔除理由：货币 ETF 的份额变化由申赎套利与现金搬家驱动，与权益仓位无关，
    混入会污染「ETF 资金流」信号。关键词为启发式，改名产品可能漏判。
    """
    if not name:
        return False
    n = str(name)
    money_keywords = ["货币", "货基", "保证金", "现金", "闲钱", "理财金"]
    return any(k in n for k in money_keywords)


# ============================================================================
# 上交所 ETF 份额
# ============================================================================

def fetch_sse_etf_shares(stat_date: str | date | None = None) -> pd.DataFrame:
    """从上交所获取 ETF 份额数据（fund_etf_scale_sse，单日快照）。

    Args:
        stat_date: 统计日期，格式 YYYY-MM-DD 或 YYYYMMDD。None=最近交易日。

    Returns:
        DataFrame columns: fund_code, fund_name, date, share_total, market
        注意：date 直接写回入参；stat_date=None 时该列为空串（见模块头 05 节第 2 条）
    """
    ak = _get_ak()
    if ak is None:
        return pd.DataFrame()

    if not hasattr(ak, "fund_etf_scale_sse"):
        return pd.DataFrame()

    try:
        if stat_date:
            sdate = str(stat_date).replace("-", "")[:8]
            y, m, d = sdate[:4], sdate[4:6], sdate[6:8]
            raw = ak.fund_etf_scale_sse(date=f"{y}-{m}-{d}")
        else:
            raw = ak.fund_etf_scale_sse()
    except Exception as e:
        return pd.DataFrame()

    if raw is None or raw.empty:
        return pd.DataFrame()

    rows = []
    for _, row in raw.iterrows():
        # 基金名称优先按列名取，列名变化时退化为按位置取第 2 列
        name = str(row.get("基金名称", row.iloc[1] if len(row) > 1 else ""))
        if _is_money_etf(name):
            continue

        # 份额列名有两个历史版本；再退化为按位置取第 6 列
        share_raw = row.get("基金份额（万份）", row.get("基金份额", row.iloc[5] if len(row) > 5 else None))
        share = _safe_float(share_raw)

        rows.append({
            "fund_code": str(row.get("基金代码", row.iloc[0] if len(row) > 0 else "")).strip(),
            "fund_name": name,
            "date": stat_date if stat_date else "",
            "share_total": share,
            "market": "SSE",
        })

    return pd.DataFrame(rows)


# ============================================================================
# 深交所 ETF 份额
# ============================================================================

def _fetch_szse_etf_for_date_range(
    start_date: str, end_date: str
) -> pd.DataFrame:
    """按日期范围获取深交所 ETF 份额（交易所接口单次不超过 6 个月）。

    调用方必须保证 start_date / end_date 为 yyyymmdd 且区间 <= 6 个月，
    本函数不做区间合法性校验，超限时由接口报错并被统一折算为空表。
    """
    ak = _get_ak()
    if ak is None:
        return pd.DataFrame()

    if not hasattr(ak, "fund_scale_daily_szse"):
        return pd.DataFrame()

    try:
        raw = ak.fund_scale_daily_szse(
            symbol="ETF",
            start_date=start_date,
            end_date=end_date,
        )
    except Exception:
        return pd.DataFrame()

    if raw is None or raw.empty:
        return pd.DataFrame()

    rows = []
    for _, row in raw.iterrows():
        name = str(row.get("名称", row.get("基金简称", "")))
        if _is_money_etf(name):
            continue

        share_raw = row.get("基金份额", row.get("规模", None))
        share = _safe_float(share_raw)

        rows.append({
            "fund_code": str(row.get("基金代码", row.get("代码", ""))).strip(),
            "fund_name": name,
            "date": str(row.get("日期", row.get("统计日期", "")))[:10],
            "share_total": share,
            "market": "SZSE",
        })

    return pd.DataFrame(rows)


def fetch_szse_etf_shares(
    latest_date: str | date | None = None,
    lookback_days: int = 10,
) -> pd.DataFrame:
    """从深交所获取 ETF 份额数据（fund_scale_daily_szse）。

    单次最多查询 6 个月范围。这里取最近 lookback_days 天作为查询窗口。

    注意：lookback_days 按**自然日**计算（含周末与节假日），实际覆盖的交易日
    少于名义天数；长假日期间可能不足两个交易日样本，导致后续差分整批为空。

    Args:
        latest_date: 目标日期，None=今天
        lookback_days: 回看天数（自然日）

    Returns:
        DataFrame with fund_code, fund_name, date, share_total, market
    """
    if latest_date:
        end_dt = datetime.strptime(str(latest_date)[:10].replace("-", ""), "%Y%m%d")
    else:
        end_dt = datetime.now()

    start_dt = end_dt - timedelta(days=lookback_days)

    start_str = start_dt.strftime("%Y%m%d")
    end_str = end_dt.strftime("%Y%m%d")

    return _fetch_szse_etf_for_date_range(start_str, end_str)


# ============================================================================
# 统一入口：全市场 ETF 份额 + 差分计算
# ============================================================================

def _compute_share_diff(
    df: pd.DataFrame, min_share: float = 10_000_000
) -> pd.DataFrame:
    """对每个 ETF 计算份额日度变化（核心差分逻辑）。

    步骤：
      1. 按 (fund_code, date) 排序，保证 shift(1) 取到的是前一交易日而非任意行；
      2. groupby fund_code 后 shift(1) 得到 prev_share（跨基金不串行）；
      3. share_change = 当日份额 - 前一日份额；
      4. 量纲校验：低于 min_share 标记 share_unit_verified=False；
      5. 过滤「无变化 / 无样本 / 份额缺失」的行。

    首个样本的 prev_share 必为 NaN，因此每只基金至少需要两个交易日样本才会输出。

    Args:
        df: 含 fund_code, date, share_total 的 DataFrame
        min_share: 最小份额阈值（低于此值标记为未验证），默认 1000 万份

    Returns:
        DataFrame with share_change, share_unit_verified columns added
    """
    if df.empty:
        return pd.DataFrame(columns=_ETF_COLUMNS)

    df = df.sort_values(["fund_code", "date"]).copy()
    # 组内取上一行：同一基金的时间序列差分，不同基金之间互不干扰
    df["prev_share"] = df.groupby("fund_code")["share_total"].shift(1)
    df["share_change"] = df["share_total"] - df["prev_share"]

    # 量纲可疑标记（不是淘汰，只标注，供下游人工复核）
    df["share_unit_verified"] = df["share_total"].apply(
        lambda s: False if s is None or s < min_share else True
    )

    for col in _ETF_COLUMNS:
        if col not in df.columns:
            df[col] = None

    # 只输出真实有变化的行：无变化=0 与无样本=NaN 都被排除
    return df[
        (df["share_change"].notna())
        & (df["share_change"] != 0)
        & (df["share_total"].notna())
        & (df["prev_share"].notna())
    ][_ETF_COLUMNS].reset_index(drop=True)


def fetch_all_etf_shares(
    latest_date: str | date | None = None,
    lookback_days: int = 10,
) -> pd.DataFrame:
    """全市场 ETF 份额获取 + 差分计算（本模块统一入口）。

    流程:
      1. 上交所 fund_etf_scale_sse（快照）
      2. 深交所 fund_scale_daily_szse（历史窗口）
      3. 合并 → 按 fund_code 排序 → 计算 share_change
      4. 返回仅含份额变化的行（share_change 为 0 或缺失的行被过滤）

    Args:
        latest_date: 目标截止日期
        lookback_days: 深交所回看天数（自然日）

    Returns:
        DataFrame: fund_code, date, share_total, share_change,
                   est_net_flow(暂为None), share_unit_verified, market, fund_name
    """
    # 上交所：单日快照（date 由入参回填）
    df_sse = fetch_sse_etf_shares(latest_date)

    # 深交所：区间历史（按 lookback_days 自然日回看）
    df_szse = fetch_szse_etf_shares(latest_date, lookback_days=lookback_days)

    # 合并：任一市场为空时仍保留另一市场的数据（不因单边失败而整体作废）
    frames = []
    if not df_sse.empty:
        frames.append(df_sse)
    if not df_szse.empty:
        frames.append(df_szse)

    if not frames:
        return pd.DataFrame(columns=_ETF_COLUMNS)

    combined = pd.concat(frames, ignore_index=True)

    # 日期统一截成 10 位 YYYY-MM-DD，便于跨市场排序与差分
    if "date" in combined.columns:
        combined["date"] = combined["date"].astype(str).str[:10]

    result = _compute_share_diff(combined)

    # 净申赎估算未实现：占位 None，下游禁止据此推断「无净流入」
    result["est_net_flow"] = None

    return result


# ============================================================================
# CSV 持久化
# ============================================================================

def save_etf_to_csv(df: pd.DataFrame, csv_path: Path) -> int:
    """追加保存 ETF 份额流数据到 CSV（旁路持久化，非主链路）。

    去重键为 (fund_code, date) 复合键：同一 ETF 同一日期只保留最新值。
    旧文件读取失败按「无历史」处理，会整表覆盖（已知风险）。

    Args:
        df: 份额流 DataFrame
        csv_path: CSV 文件路径

    Returns:
        本次新增行数（仅统计原本不存在的复合键）
    """
    if df.empty:
        return 0

    csv_path.parent.mkdir(parents=True, exist_ok=True)

    existing = pd.DataFrame()
    if csv_path.exists():
        try:
            existing = pd.read_csv(csv_path, dtype={"date": str, "fund_code": str}, encoding="utf-8-sig")
        except Exception:
            pass

    if not existing.empty:
        existing_keys = set(
            existing["fund_code"].astype(str) + "_" + existing["date"].astype(str)
        )
        new_keys = df["fund_code"].astype(str) + "_" + df["date"].astype(str)
        new_df = df[~new_keys.isin(existing_keys)]
        if new_df.empty:
            return 0
        combined = pd.concat([existing, df], ignore_index=True)
    else:
        new_df = df
        combined = df

    combined = combined.drop_duplicates(
        subset=["fund_code", "date"], keep="last"
    )
    combined = combined.sort_values(["fund_code", "date"])
    combined.to_csv(csv_path, index=False, encoding="utf-8-sig")
    return len(new_df)