"""sync_lhb_detail.py — 龙虎榜明细同步（东财 datacenter → `lhb_detail`）

【01 模块定位】
  层归属：M1 数据层的**龙虎榜明细同步脚本**（只写 `lhb_detail` 一张表）。
  上游依赖：东财 `datacenter-web.eastmoney.com/api/data/v1/get`
            （`RPT_DAILYBILLBOARD_DETAILSNEW`，按 `TRADE_DATE` 服务端分页）、
            `stockx.db.get_connection`（唯一连接入口）、
            `stockx.sqlite_mirror.mirror_dataframe`（SQLite 过渡期镜像）。
  下游引用：`screen_peg_export.py` 的 `lhb_times` 列（上榜次数）、
            筹码类因子中「游资是否介入」的判定。

【02 作用与目的】
  补齐全库唯一「有表、有 schema、但**无任何写入方**」的表。
  v5.5.10 数据同步时实测：`lhb_detail` 最新日期停在 2026-11-09，
  而同一时刻东财接口能正常返回 2026-11-16 数据 —— 缺的不是数据源，是写入脚本。

  接口特征（已实测核对）：
    - `reportName=RPT_DAILYBILLBOARD_DETAILSNEW`；
    - `filter=(TRADE_DATE='YYYY-MM-DD')` 服务端过滤；
    - `result.count` / `result.pages` / `result.data` 三段结构；
    - `pageSize=500` 时全市场单日一般 1 页取完（2026-11-16 实测 70 行）；
    - 同一标的同一交易日**可因不同上榜原因产生多条明细**（如「涨幅偏离 7%」
      与「换手率 20%」同时成立），故主键为 `(symbol, trade_date, seq)`。

【03 输入 / 输出】
  CLI：
    `python sync_lhb_detail.py [YYYY-MM-DD]`：**dry-run**（缺省取「昨天且跳过周末」）；
    `python sync_lhb_detail.py [YYYY-MM-DD] --apply`：实际写库；
    `python sync_lhb_detail.py [YYYY-MM-DD] --days 10 --apply`：回补目标日往前 10 个
      **日历日**（跳过周末）。
  输出：控制台逐日统计 + `--apply` 时写 `lhb_detail` 并镜像 SQLite。
  退出码：`0` 成功 / `1` 接口或分页校验失败 / `2` 参数错误。

【04 关键口径】
  - **`seq` 必须确定性生成**：按 `(symbol, trade_date)` 分组后，以
    `(reason, explain, net_buy_amt)` 排序再编号 1..n。这样同一份数据
    重跑两次得到完全相同的 `seq`，`INSERT OR REPLACE` 才能真幂等；
  - **`trade_date` 取 `TRADE_DATE[:10]`**：接口返回 `'2026-11-16 00:00:00'`；
  - **金额单位是元**（`BILLBOARD_NET_AMT` 等为浮点元值，不做万元换算）；
  - **`reason` ← `EXPLANATION`（上榜原因）、`explain` ← `EXPLAIN`（席位解读）**：
    两个字段名与语义极易混淆 —— 接口里 `EXPLANATION` 才是「日涨幅偏离值达到7%的
    前5只证券」这类**上榜原因**，`EXPLAIN` 是「买一主买，成功率28.20%」这类**解读**；
  - **`source` 恒为 `'eastmoney'`**：为日后接入其他榜单源留区分位；
  - **`market` 直接用接口的 `MARKET`**（`SZ` / `SH` / `BJ`），不本地推断；
  - **分页必须取满 `result.pages`**：少取一页即静默丢数据，故每页取完都校验
    累计行数与 `result.count` 是否一致，不一致直接抛错（fail-closed）；
  - **`--days` 按日历日回退且跳过周末**，不查交易日历（节假日该日接口返回
    空 `result`，按「当日无上榜」处理，不报错）。

【05 限制与已知缺陷】
  - **只覆盖东财榜单口径**：不含「机构专用席位明细」「营业部买卖前五」这两级
    更细数据（需另外两个 reportName，本脚本未实现）；
  - **`ACCUM_AMOUNT`（当日总成交额）未落库**：`lhb_detail` 表无对应列，
    「上榜成交额占全天成交额比重」类因子需另行加列；
  - **无断点续跑**：多日回补中途失败后重跑会从头拉（接口幂等 + REPLACE 写入，
    数据不会错，只是重复请求）；
  - **SQLite 镜像侧无对应表**：`stockx_v3.db` 的 31 张表中没有龙虎榜表，
    `mirror_dataframe()` 会打印「未配置映射，跳过 lhb_detail」后正常返回
    —— **不是错误**，DuckDB 主库写入不受影响。若日后需要 SQLite 读路径，
    须先在镜像库建表并加入 `stockx/sqlite_mirror.py::TABLE_MAP`；
  - **页间退避 0.35s 为经验值**：东财 datacenter 限流阈值随 IP 信誉浮动，
    大批量回补时仍可能触发 501，需重跑；
  - **不使用 `socket.setdefaulttimeout`**：改为每请求 `timeout`，
    避免 `sync_kline_tx.py` 那样的全局 socket 副作用。

【06 维护指引】
  - 接口字段变更 → 只改顶部 `COLS` 与 `_row_to_tuple()`，两处必须同步；
  - 新增落库列 → 先改 `stockx/m1_data/schemas.py::TABLE_LHB_DETAIL`，
    再改 `DB_COLS` 与 `_row_to_tuple()`（三处顺序必须一致，`INSERT` 依赖位置）；
  - 新增更细的席位级数据 → 另建 `lhb_seat_detail` 表，**不要**往本表加列
    （粒度不同，混表会让 `lhb_times` 统计口径失真）；
  - 日常：`python sync_lhb_detail.py --apply`（T+1 盘后执行）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stockx.db import get_connection               # noqa: E402
from stockx.sqlite_mirror import mirror_dataframe   # noqa: E402

# ---- 接口常量 ----
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPT_DAILYBILLBOARD_DETAILSNEW"
COLS = (
    "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLAIN,CLOSE_PRICE,CHANGE_RATE,"
    "BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,BILLBOARD_DEAL_AMT,"
    "TURNOVERRATE,EXPLANATION,MARKET"
)
PAGE_SIZE = 500
PAGE_SLEEP = 0.35          # 页间退避（秒）
HTTP_TIMEOUT = 20
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# ---- 落库列（顺序必须与 _row_to_tuple() 一致）----
DB_COLS = (
    "symbol", "trade_date", "seq", "name", "close", "change_pct", "turnover_rate",
    "net_buy_amt", "buy_amt", "sell_amt", "deal_amt", "reason", "explain",
    "market", "source",
)


def _f(v):
    """接口数值转 float；None/空串/'-'/'--' → None（fail-closed，不填 0）。"""
    if v is None or v == "" or v == "-" or v == "--":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_day(ds: str) -> tuple[list[dict], int]:
    """取单日全部明细，返回 `(接口原始 rows, 接口声明的 count)`。

    `success != True` 或 `result` 为空 → 视为「当日无上榜」，返回 `([], 0)`。
    `result` 存在但分页取不满 → 抛 `RuntimeError`（fail-closed，宁报错不丢数）。
    """
    rows: list[dict] = []
    page = 1
    api_count = 0
    pages = 1
    while page <= pages:
        params = {
            "sortColumns": "SECURITY_CODE,TRADE_DATE",
            "sortTypes": "1,-1",
            "pageSize": str(PAGE_SIZE),
            "pageNumber": str(page),
            "reportName": REPORT,
            "columns": COLS,
            "source": "WEB",
            "client": "WEB",
            "filter": f"(TRADE_DATE='{ds}')",
        }
        url = URL + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, headers={"User-Agent": UA, "Referer": "https://data.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            body = json.loads(r.read().decode("utf-8"))

        if not body.get("success") or not body.get("result"):
            if page == 1:
                return ([], 0)
            raise RuntimeError(f"{ds} 第 {page} 页返回空 result（前 {len(rows)} 行）")

        res = body["result"]
        api_count = int(res.get("count") or 0)
        pages = int(res.get("pages") or 1)
        batch = res.get("data") or []
        if not batch:
            break
        rows.extend(batch)
        page += 1
        if page <= pages:
            time.sleep(PAGE_SLEEP)

    if api_count and len(rows) != api_count:
        raise RuntimeError(f"{ds} 分页不完整：取到 {len(rows)} 行，接口声明 {api_count} 行")
    return (rows, api_count)


def _row_to_tuple(d: dict, seq: int) -> tuple:
    """接口 dict → 落库元组（顺序与 `DB_COLS` 严格一致）。"""
    return (
        str(d.get("SECURITY_CODE") or "").zfill(6),
        str(d.get("TRADE_DATE") or "")[:10],
        seq,
        d.get("SECURITY_NAME_ABBR"),
        _f(d.get("CLOSE_PRICE")),
        _f(d.get("CHANGE_RATE")),
        _f(d.get("TURNOVERRATE")),
        _f(d.get("BILLBOARD_NET_AMT")),
        _f(d.get("BILLBOARD_BUY_AMT")),
        _f(d.get("BILLBOARD_SELL_AMT")),
        _f(d.get("BILLBOARD_DEAL_AMT")),
        d.get("EXPLANATION"),   # 上榜原因
        d.get("EXPLAIN"),       # 席位解读
        d.get("MARKET"),
        "eastmoney",
    )


def build_rows(raw: list[dict]) -> list[tuple]:
    """给同一 (symbol, trade_date) 的多条明细编确定性 `seq`（见 04 节）。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for d in raw:
        key = (str(d.get("SECURITY_CODE") or "").zfill(6),
               str(d.get("TRADE_DATE") or "")[:10])
        groups.setdefault(key, []).append(d)

    out: list[tuple] = []
    for key in sorted(groups):
        items = sorted(
            groups[key],
            key=lambda d: (str(d.get("EXPLANATION") or ""),
                           str(d.get("EXPLAIN") or ""),
                           _f(d.get("BILLBOARD_NET_AMT")) or 0.0),
        )
        for i, d in enumerate(items, start=1):
            out.append(_row_to_tuple(d, i))
    return out


def write(conn, rows: list[tuple]) -> int:
    """按主键 `(symbol, trade_date, seq)` REPLACE 写入，并镜像 SQLite。"""
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=list(DB_COLS))
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.date
    df = df.dropna(subset=["trade_date", "symbol"])
    df = df[df["symbol"].str.len() == 6]
    if df.empty:
        return 0

    col_sql = ", ".join(DB_COLS)
    sel_sql = ", ".join(
        "CAST(trade_date AS DATE)" if c == "trade_date" else c for c in DB_COLS)
    conn.register("_lhb_batch", df)
    try:
        conn.execute(
            f"INSERT OR REPLACE INTO lhb_detail ({col_sql}) "
            f"SELECT {sel_sql} FROM _lhb_batch")
    finally:
        conn.unregister("_lhb_batch")
    mirror_dataframe("lhb_detail", df)
    return len(df)


def date_range_days(end: str, days: int) -> list[str]:
    """从 `end` 往前取 `days` 个日历日（含 end、跳过周末），升序返回。"""
    d = date.fromisoformat(end)
    out: list[str] = []
    guard = 0
    while len(out) < days and guard < days * 3 + 10:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
        guard += 1
    return sorted(out)


def resolve_target(explicit: str | None) -> str:
    """默认「昨天且跳过周末」（与 sync_kline_tx.py / sync_all.py 同语义）。"""
    if explicit:
        return explicit
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()



def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    apply = "--apply" in sys.argv
    days = 1
    argv = sys.argv[1:]
    if "--days" in argv:
        i = argv.index("--days")
        if i + 1 >= len(argv):
            print("--days 需要参数", file=sys.stderr)
            sys.exit(2)
        try:
            days = int(argv[i + 1])
        except ValueError:
            print("--days 必须是整数", file=sys.stderr)
            sys.exit(2)
        del argv[i:i + 2]

    positional = [a for a in argv if not a.startswith("--")]
    if len(positional) > 1:
        print(f"多余的参数: {positional[1:]}", file=sys.stderr)
        sys.exit(2)

    target = resolve_target(positional[0] if positional else None)
    dates = date_range_days(target, max(days, 1))

    print(f"=== 龙虎榜明细同步 | 目标 {target} | 共 {len(dates)} 日 | "
          f"{'WRITE' if apply else 'DRY-RUN'} ===")

    conn = get_connection() if apply else None
    total_rows = 0
    total_days = 0
    failed: list[str] = []

    for ds in dates:
        try:
            raw, api_count = fetch_day(ds)
        except Exception as e:
            print(f"  [{ds}] FAILED: {e}")
            failed.append(ds)
            continue

        rows = build_rows(raw)
        syms = len({r[0] for r in rows})
        print(f"  [{ds}] 接口 {api_count} 行 -> 编 seq 后 {len(rows)} 行 / {syms} 只")
        if not rows:
            continue
        total_rows += len(rows)
        total_days += 1
        if apply and conn is not None:
            print(f"        写入 {write(conn, rows)} 行")

    if apply and conn is not None:
        cnt = conn.execute("SELECT COUNT(*), MAX(trade_date) FROM lhb_detail").fetchone()
        print(f"\n库内 lhb_detail: {cnt[0]} 行 | 最新 {cnt[1]}")
        conn.close()

    print(f"\n汇总: {total_days} 日有数据 / 共 {total_rows} 行"
          f"{'' if apply else '（未写库，加 --apply）'}")
    if failed:
        print(f"失败日期: {failed}")
        sys.exit(1)


if __name__ == "__main__":
    main()

