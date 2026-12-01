"""stockx/m1_data/sources/fund_flow.py — 个股资金流三路获取器（M1 数据层子模块）

【01 模块定位】
  层归属：M1 数据层 · 子数据源（非 DataSource 契约实现，未注册进 registries，
        由同步脚本直接按函数调用）。
  上游依赖：akshare（可选，缺失时自动降级）、requests（仅 clist 路径）、
        标准库 urllib/ssl/json/threading/time/datetime/pathlib；pandas。
  下游引用：资金流同步脚本与落盘层；因子层（M3）从这里取原始资金流后自行合成。
  一句话原则：只负责把东财五档资金流搬回本地，AKShare 优先、直连兜底；
            不在此模块内计算任何资金流因子（属 M3 职责）。

【02 作用与目的】
  提供三条互补的取数路径，用覆盖面与稳定性互补来对冲单一接口失效：
    路径 A（推荐主路径）AKShare stock_individual_fund_flow —— 单标的、字段稳定、含历史；
    路径 B（兜底）东财 push2his 直连 —— 不依赖第三方封装，单标的、可指定天数；
    路径 C（全市场快照）东财 push2 clist —— 一次调用覆盖全市场约 5500 只当日资金流。
  上层可按场景选择：逐股回补用 A/B，全市场当日增量用 C。

【03 输入 / 输出】
  fetch_stock_fund_flow(code, as_of, days, prefer_akshare) → DataFrame（列见 04 节）
  fetch_batch_fund_flow(codes, as_of, delay, prefer_akshare, progress_callback) → 合并 DataFrame
  fetch_all_fund_flow_clist() → 全市场当日快照 DataFrame
  save_to_csv(code, df, csv_dir) → 本次新增行数（int）
  输出列（_FF_DAILY_COLUMNS，与 fund_flow_daily 表对齐）：
    code, date, main_amount, main_pct, super_amount, super_pct,
    big_amount, big_pct, mid_amount, mid_pct, sml_amount, sml_pct
  单位：金额为**元**，占比为百分数（接口原值，不做小数化）。
  date 统一为 8 位字符串 yyyymmdd（横线会被剥离）。

【04 三路接口的字段口径】
  路径 B（push2his klines，逗号分隔）：
    parts[0]=日期；parts[1]=主力净流入额；parts[2]=主力净占比；
    parts[3]=小单净额；parts[4]=中单净额；parts[6]=大单净额；parts[7]=超大单净额；
    parts[10]=小单占比；parts[11]=中单占比；parts[13]=大单占比；parts[8]=超大单占比。
  路径 C（clist f 字段）：f12=代码；f124=日期时间戳；f62=主力净额；f184=主力净占比；
    f66/f69=超大单净额/占比；f72/f75=大单；f78/f81=中单；f84/f87=小单。
  路径 A（AKShare 中文列名）：按「净额 / 净占比」两套列名做 get 兜底，兼容版本差异。
  频率：每日收盘后增量；批量串行间隔 >= delay（默认 1.2s）+ 抖动。

【05 限制与已知缺陷】
  - 三路接口都直连东财（路径 A 经 AKShare 封装），属 PRM 20-20 要求「东财必须走内置
    限流封装」的边界情形：限流只靠 fetch_batch_fund_flow 的 delay 参数，单标的调用
    （fetch_stock_fund_flow）无任何节流，批量外调用容易触发封禁。
  - _EM_SSL_CTX 显式关闭证书校验（check_hostname=False、CERT_NONE），
    存在中间人风险；这是为兼容部分环境证书链而做的取舍，属安全性欠账。
  - days 参数只作用于路径 B；路径 A（AKShare）返回该标的**全部历史**，不截断，
    与 days 语义不一致，调用方不可假定「只拿到最近 N 天」。
  - 路径 B 的字段下标来自对 klines 串的经验解析（parts[13] 取大单占比等），
    东财调整字段顺序时会静默错位且不报错（仅校验 len(parts) >= 7）。
  - 路径 B 用线程 + join(timeout=15) 模拟请求超时：超时后线程仍可能在后台运行，
    结果被丢弃但连接未取消，属资源泄漏隐患。
  - 路径 C 分页循环遇异常直接 break，会静默返回**部分**市场数据，
    且不标记「不完整」，下游若不核对总数会把缺股当成「当日无资金流」。
  - fetch_batch_fund_flow 的 progress_callback 用 `"df" in locals()` 判断成功，
    异常分支下会读到**上一轮残留的 df**，导致进度回调误报成功。
  - 路径 A 对 market 参数做「先猜 sh 再猜 sz」的双重尝试，两次都失败即返回空，
    但无法区分「代码不存在」与「接口故障」。
  - save_to_csv 是 CSV 旁路持久化，与 DuckDB 主库并行存在，两者一致性无人校验；
    正式链路应以 DuckDB 为准，CSV 仅作人工核对。

【06 维护指引】
  - 调整批量间隔 → 只改调用方传入的 delay 或在此统一收敛，禁止散落到脚本里。
  - 新增字段 → 必须同步 _FF_DAILY_COLUMNS 与 SCHEMA.md 的 fund_flow_daily 表定义。
  - 恢复证书校验前需先确认运行环境的 CA 链，勿直接删除 _EM_SSL_CTX 配置。
  - 本文件禁止做因子计算、禁止写 DuckDB（落盘由 storage 层负责）。
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

# ============================================================================
# 双源适配
# ============================================================================

_ak_module: object | None = None
_ak_checked: bool = False


def _get_ak():
    """懒加载并缓存 akshare 模块；未安装时返回 None（由调用方降级）。

    用 _ak_checked 保证「只尝试 import 一次」：akshare 导入失败耗时明显，
    反复重试会拖慢批量流程。模块级缓存使本进程内只探测一次。
    """
    global _ak_module, _ak_checked
    if not _ak_checked:
        _ak_checked = True
        try:
            import akshare
            _ak_module = akshare
        except ImportError:
            _ak_module = None
    return _ak_module


def _market_code(code: str) -> str:
    """把 6 位代码转成东财 secid 的市场码：1=沪，0=深。

    按首位字符猜：6/9 → 1；5/0/1/2/3 → 0；其余默认 0。
    这是启发式规则，不覆盖北交所（8/4 开头会落到 0，接口取数失败）。
    """
    c = str(code).strip()
    if c.startswith(("6", "9")):
        return "1"
    if c.startswith(("5", "0", "1", "2", "3")):
        return "0"
    return "0"


# ============================================================================
# 输出列定义（与 fund_flow_daily 表对齐）
# ============================================================================
_FF_DAILY_COLUMNS = [
    "code", "date",
    "main_amount", "main_pct",
    "super_amount", "super_pct",
    "big_amount", "big_pct",
    "mid_amount", "mid_pct",
    "sml_amount", "sml_pct",
]


def _safe_float(v: str | None) -> float | None:
    """字符串转 float；空串 / "-" / 非数值返回 None。

    返回 None 而非 0，是为了让下游区分「真实为 0 的净流入」与「接口没给值」，
    避免用 0 填充掩盖缺失（SSM 10-10 fail-closed）。
    """
    if v is None or v == "" or v == "-":
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


# ============================================================================
# 路径 B：直连东财 push2his（不依赖第三方封装，作为兜底路径）
# ============================================================================

_EM_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}

# 注意：此处关闭了证书校验（安全性欠账，见模块头 05 节第 2 条）
_EM_SSL_CTX = ssl.create_default_context()
_EM_SSL_CTX.check_hostname = False
_EM_SSL_CTX.verify_mode = ssl.CERT_NONE


def _fetch_em_direct(code: str, days: int = 3) -> list[dict]:
    """路径 B：直连东财 push2his 取单标的最多 days 天的资金流。

    返回 [{列名: 值}, ...]；任何异常（含超时）都折算为空列表，不抛给调用方。
    字段下标为经验解析结果，接口改版会静默错位（见模块头 05 节第 4 条）。
    """
    if not code or len(str(code)) != 6:
        return []

    mkt = _market_code(code)
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
        f"?secid={mkt}.{code}"
        f"&fields1=f1,f2,f3,f7"
        f"&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
        f"&lmt={days}"
        "&ut=b2884a393a59ad64002292a3e90d46a5"
    )

    result: list[dict] = []

    def _do():
        # 线程内吞掉所有异常：结果只能通过 result 列表带回，异常无法传出
        try:
            req = urllib.request.Request(url, headers=_EM_HEADERS)
            with urllib.request.urlopen(req, timeout=12, context=_EM_SSL_CTX) as resp:
                result.append(json.loads(resp.read().decode("utf-8", errors="replace")))
        except Exception:
            pass

    # 用线程 + join 模拟「可中断的硬超时」；超时后线程仍可能在后台跑（见 05 节缺陷 5）
    t = threading.Thread(target=_do, daemon=True)
    t.start()
    t.join(timeout=15)

    if not result:
        return []

    try:
        klines = result[0].get("data", {}).get("klines", [])
        if not klines:
            return []

        rows = []
        for kl in klines:
            parts = kl.split(",")
            # 只校验最小长度：后续 parts[N] 下标越界会走外层 except 整体丢弃
            if len(parts) < 7:
                continue
            rows.append({
                "code": code,
                "date": parts[0],
                "main_amount": _safe_float(parts[1]),    # 主力净流入
                "main_pct": _safe_float(parts[2]) if len(parts) > 2 else None,
                "super_amount": _safe_float(parts[7]) if len(parts) > 7 else None,
                "super_pct": _safe_float(parts[8]) if len(parts) > 8 else None,
                "big_amount": _safe_float(parts[6]) if len(parts) > 6 else None,
                "big_pct": _safe_float(parts[13]) if len(parts) > 13 else None,
                "mid_amount": _safe_float(parts[4]) if len(parts) > 4 else None,
                "mid_pct": _safe_float(parts[11]) if len(parts) > 11 else None,
                "sml_amount": _safe_float(parts[3]) if len(parts) > 3 else None,
                "sml_pct": _safe_float(parts[10]) if len(parts) > 10 else None,
            })
        return rows
    except Exception:
        # 解析整体失败（结构变化 / 数据异常）→ 当作无数据，不抛异常
        return []


# ============================================================================
# 路径 A：AKShare stock_individual_fund_flow（推荐主路径）
# ============================================================================

def _fetch_akshare(code: str) -> list[dict]:
    """路径 A：经 AKShare 取单标的资金流（返回该标的**全部历史**，不截断）。

    中文列名做两套 get 兜底（「-净额 / -净占比」与旧版「净流入 / 净流入占比」），
    以兼容不同 AKShare 版本的列命名差异。
    AKShare 未安装 / 无该接口 / 两次市场参数尝试均失败 → 返回空列表，由调用方降级到路径 B。
    """
    ak = _get_ak()
    if ak is None:
        return []

    if not hasattr(ak, "stock_individual_fund_flow"):
        return []

    try:
        raw: pd.DataFrame = ak.stock_individual_fund_flow(stock=code, market="sh" if code.startswith(("6", "9")) else "sz")
    except Exception:
        # 市场参数猜错是常见失败原因：反转市场后再试一次
        try:
            raw = ak.stock_individual_fund_flow(stock=code, market="sz" if code.startswith(("6", "9")) else "sh")
        except Exception:
            return []

    if raw is None or raw.empty:
        return []

    rows = []
    for _, row in raw.iterrows():
        d = str(row.get("日期", ""))
        # 每个字段都做「新列名 → 旧列名」双取，任一命中即可，未命中则为 None
        rows.append({
            "code": code,
            "date": d,
            "main_amount": _safe_float(str(row.get("主力净流入-净额", row.get("主力净流入", "")))),
            "main_pct": _safe_float(str(row.get("主力净流入-净占比", row.get("主力净流入占比", "")))),
            "super_amount": _safe_float(str(row.get("超大单净流入-净额", row.get("超大单净流入", "")))),
            "super_pct": _safe_float(str(row.get("超大单净流入-净占比", row.get("超大单净流入占比", "")))),
            "big_amount": _safe_float(str(row.get("大单净流入-净额", row.get("大单净流入", "")))),
            "big_pct": _safe_float(str(row.get("大单净流入-净占比", row.get("大单净流入占比", "")))),
            "mid_amount": _safe_float(str(row.get("中单净流入-净额", row.get("中单净流入", "")))),
            "mid_pct": _safe_float(str(row.get("中单净流入-净占比", row.get("中单净流入占比", "")))),
            "sml_amount": _safe_float(str(row.get("小单净流入-净额", row.get("小单净流入", "")))),
            "sml_pct": _safe_float(str(row.get("小单净流入-净占比", row.get("小单净流入占比", "")))),
        })
    return rows


# ============================================================================
# 路径 C：push2 clist 全市场资金流（当日快照，单次调用全市场）
# ============================================================================

_CLIST_FIELDS = (
    "f12,f14,f62,f64,f66,f69,f70,f72,f75,f76,f78,f81,f82,f84,f87,f184,f124"
)
# m:0+t:6=深主板，m:0+t:80=创业板，m:1+t:2=沪主板，m:1+t:23=科创板
# 注意：不含北交所（m:0+t:81），故全市场快照覆盖范围略小于真实全市场
_CLIST_MARKETS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
_CLIST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://data.eastmoney.com/zjlx/",
}


def _ts_to_date_str(ts: int) -> str:
    """将东财返回的 Unix 秒级时间戳转为 yyyymmdd 字符串。"""
    if not ts:
        return ""
    from datetime import datetime
    return datetime.fromtimestamp(int(ts)).strftime("%Y%m%d")


def fetch_all_fund_flow_clist() -> pd.DataFrame:
    """通过 push2 clist 接口一次性拉取全市场当日资金流快照。

    分页拉取（page_size=100，每页间隔 0.3s），累计到 total 为止。
    遇任何异常即 break —— 会返回已拿到的部分数据，且不标记完整性（见模块头 05 节）。

    Returns:
        DataFrame，列与 _FF_DAILY_COLUMNS 对齐。
        一次调用返回全市场约 5500 只个股的当日五档资金流。
        date 字段由接口返回的 f124（日期）填充。
    """
    import requests as _requests

    session = _requests.Session()
    session.headers.update(_CLIST_HEADERS)

    rows = []
    page = 1
    page_size = 100

    while True:
        url = (
            "https://push2.eastmoney.com/api/qt/clist/get"
            f"?pn={page}&pz={page_size}&po=1&np=1"
            "&ut=bd1d9ddb04089700cf9c27f6f7426281"
            "&fltt=2&invt=2&fid=f62"
            f"&fs={_CLIST_MARKETS}"
            f"&fields={_CLIST_FIELDS}"
        )
        try:
            resp = session.get(url, timeout=20)
            data = resp.json()
        except Exception:
            # 静默中断：已拿到的页数原样返回，不补拉、不重试
            break

        if data.get("data") is None:
            break

        diff = data["data"].get("diff") or []
        if not diff:
            break

        for item in diff:
            code = str(item.get("f12", "")).strip()
            # 只接受 6 位代码，过滤接口可能夹带的指数/板块条目
            if len(code) != 6:
                continue
            ts = item.get("f124", 0)
            try:
                trade_date = _ts_to_date_str(ts)
            except Exception:
                continue
            if not trade_date:
                continue
            rows.append({
                "code": code,
                "date": trade_date,
                "main_amount": _safe_float(str(item.get("f62", ""))),
                "main_pct": _safe_float(str(item.get("f184", ""))),
                "super_amount": _safe_float(str(item.get("f66", ""))),
                "super_pct": _safe_float(str(item.get("f69", ""))),
                "big_amount": _safe_float(str(item.get("f72", ""))),
                "big_pct": _safe_float(str(item.get("f75", ""))),
                "mid_amount": _safe_float(str(item.get("f78", ""))),
                "mid_pct": _safe_float(str(item.get("f81", ""))),
                "sml_amount": _safe_float(str(item.get("f84", ""))),
                "sml_pct": _safe_float(str(item.get("f87", ""))),
            })

        # 用 total 判断是否已翻完；total 缺失时为 0，会立刻退出（只拿第一页）
        total = data["data"].get("total", 0)
        if page * page_size >= total:
            break
        page += 1
        time.sleep(0.3)

    if not rows:
        return pd.DataFrame(columns=_FF_DAILY_COLUMNS)

    df = pd.DataFrame(rows)
    for col in _FF_DAILY_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[_FF_DAILY_COLUMNS].sort_values(["code", "date"]).reset_index(drop=True)


# ============================================================================
# 统一入口：双源降级（优先AKShare → EM直连）
# ============================================================================

def fetch_stock_fund_flow(
    code: str,
    as_of: str | date | None = None,
    days: int = 3,
    prefer_akshare: bool = True,
) -> pd.DataFrame:
    """获取单只个股资金流日线数据（统一入口：AKShare 优先 → 东财直连兜底）。

    降级语义：prefer_akshare=True 时先走路径 A，拿不到任何行才走路径 B；
    prefer_akshare=False 时直接走路径 B。两条路径都空 → 返回空表（不抛异常）。
    两条路径均无节流，批量场景必须走 fetch_batch_fund_flow 以获得 delay 控制。

    Args:
        code: 6位股票代码
        as_of: 截止日期（YYYY-MM-DD 或 YYYYMMDD），None=不筛选；
               只做「<= as_of」截断，不做 90 日回退（回退属上层职责）
        days: 拉取最近 N 天（仅路径 B 生效；路径 A 返回全部历史）
        prefer_akshare: True=AKShare优先→EM兜底, False=仅直连EM

    Returns:
        DataFrame with columns per _FF_DAILY_COLUMNS（金额单位为元），按 date 升序
    """
    rows: list[dict] = []

    if prefer_akshare:
        rows = _fetch_akshare(code)
    if not rows:
        rows = _fetch_em_direct(code, days=days)

    if not rows:
        return pd.DataFrame(columns=_FF_DAILY_COLUMNS)

    df = pd.DataFrame(rows)
    # 日期统一归一化为 8 位 yyyymmdd：先剥横线再截前 8 位（兼容带时间的返回）
    if "date" in df.columns:
        df["date"] = df["date"].astype(str).str.replace("-", "", regex=False).str[:8]

    # as_of 截断：只保留 <= as_of 的历史行，避免把未来数据混入截面（point-in-time）
    if as_of:
        as_of_str = str(as_of).replace("-", "")[:8]
        if "date" in df.columns:
            df = df[df["date"] <= as_of_str]

    for col in _FF_DAILY_COLUMNS:
        if col not in df.columns:
            df[col] = None

    return df[_FF_DAILY_COLUMNS].sort_values("date").reset_index(drop=True)


def fetch_batch_fund_flow(
    codes: Sequence[str],
    as_of: str | date | None = None,
    delay: float = 1.2,
    prefer_akshare: bool = True,
    progress_callback=None,
) -> pd.DataFrame:
    """批量获取多只个股资金流，串行 + 延迟控制（本模块唯一的节流点）。

    每次请求前 sleep(delay + jitter)，jitter 由代码哈希派生 0~0.4s，
    目的是打散请求节奏，避免固定周期被东财识别为爬虫。
    单只失败（异常或空表）只累加 fail_count，不中断整批 —— 保证批量不因个别
    标的缺数据而整体作废。

    Args:
        codes: 股票代码列表
        as_of: 截止日期
        delay: 请求间隔（秒），默认 1.2s
        prefer_akshare: 是否优先 AKShare
        progress_callback: 进度回调 fn(idx, total, code, ok)

    Returns:
        所有个股合并的 DataFrame；全部失败时返回空表（列仍对齐）
    """
    frames: list[pd.DataFrame] = []
    total = len(codes)
    ok_count = 0
    fail_count = 0

    for i, code in enumerate(codes):
        if i > 0:
            jitter = (hash(code) % 100) / 250.0  # 0~0.4s 随机抖动
            time.sleep(delay + jitter)

        try:
            df = fetch_stock_fund_flow(
                code, as_of=as_of, days=3, prefer_akshare=prefer_akshare
            )
            if not df.empty:
                frames.append(df)
                ok_count += 1
            else:
                fail_count += 1
        except Exception:
            fail_count += 1

        if progress_callback:
            # 已知缺陷：异常分支下 df 可能残留上一轮的值，回调会误报 ok=True
            progress_callback(i + 1, total, code, not df.empty if "df" in locals() else False)

    if frames:
        result = pd.concat(frames, ignore_index=True)
    else:
        result = pd.DataFrame(columns=_FF_DAILY_COLUMNS)

    return result


# ============================================================================
# CSV 持久化辅助
# ============================================================================

def save_to_csv(code: str, df: pd.DataFrame, csv_dir: Path) -> int:
    """将 DataFrame 追加（按 date 去重）保存到 CSV（旁路持久化，非主链路）。

    合并策略：先按已有 date 集合剔除「已在文件中」的行，再整体 concat 后
    以 date 为键 drop_duplicates(keep="last") —— 同一日期有更新值时保留新值。
    文件编码固定 utf-8-sig（Excel 直接打开不乱码）。

    Returns:
        本次新增行数（仅统计文件中原本不存在的 date）
    """
    if df.empty:
        return 0

    csv_dir.mkdir(parents=True, exist_ok=True)
    fp = csv_dir / f"{code}.csv"

    existing = pd.DataFrame()
    if fp.exists():
        try:
            existing = pd.read_csv(fp, dtype={"date": str}, encoding="utf-8-sig")
        except Exception:
            # 旧文件损坏时按「无历史」处理：会整表覆盖，属已知风险
            pass

    if not existing.empty:
        existing_dates = set(existing["date"].astype(str))
        new_df = df[~df["date"].astype(str).isin(existing_dates)]
        if new_df.empty:
            return 0
        combined = pd.concat([existing, df], ignore_index=True)
    else:
        new_df = df
        combined = df

    combined = combined.drop_duplicates(subset=["date"], keep="last")
    combined = combined.sort_values("date")
    combined.to_csv(fp, index=False, encoding="utf-8-sig")
    return len(new_df)