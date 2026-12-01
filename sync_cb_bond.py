"""sync_cb_bond.py — 可转债双低策略数据同步（腾讯行情 + 东财元数据 → `cb_bond_daily`）

【01 模块定位】
  层归属：M1 数据层的**可转债专用同步管道**（与股票管道并行，独立成表）。
  上游依赖：
    - 腾讯 `qt.gtimg.cn` 批量报价（当日快照）；
    - 东财 datacenter `RPT_BOND_CB_LIST`（转债元数据 + 报价列）；
    - 通达信官网盘后包 `g4day/{yyyymmdd}.zip`（历史日全市场不复权收盘）；
    - 腾讯日线 `fqkline`（历史日降级路径）；
    - 本地 `bars_1d`（正股收盘降级 + 交易日历 + 快照日兜底）。
  下游引用：`stockx/strategy_screens.py::screen_cb_double_low`（SSM 25-70 双低榜）、
           `stock_screening` 报告的转债独立榜单。
  落点：DuckDB `cb_bond_daily`（结构见 `stockx/m1_data/schemas.py::TABLE_CB_BOND_DAILY`）。

【02 作用与目的】
  为 SSM 25-70「可转债双低（独立成榜）」提供**价格 / 转股价值 / 溢价率 / 评级 / 规模**
  五要素齐全的日频数据。转债与股票是两类资产（有债底、强赎条款、转股价值锚），
  故**独立成表、独立基准日、独立榜单**，禁止与股票池混池打分。

  三种运行模式：
    1. **当日快照**（默认）：腾讯实时报价 + 东财元数据 → 当日一行/只；
    2. **单日历史**（`--date`）：通达信盘后包不复权收盘 → 指定历史日；
    3. **缺失日回补**（`--backfill`）：扫 `bars_1d` 交易日历对比 `cb_bond_daily`，
       从最早缺失日补到最新交易日，`--max-days` 可分批断点重跑（UPSERT 幂等）。

  **核心口径（SSM 25-71 强制）**：
    - 溢价率**本地自算** `转债价格 / 转股价值 - 1`，**禁止**直接采用东财给出的
      `TRANSFER_PREMIUM_RATIO`（外部口径与本地价格不同刻，会不自洽）；
    - 历史日转债价与正股价**同取不复权收盘**（前复权会把分红送股折算到历史价上，
      与未复权的转股价错配，系统性扭曲转股价值与溢价率）；
    - 转股价 / 评级 / 剩余规模取东财元数据的**当前快照**，历史日的转股价调整
      无法还原 —— 该偏差**禁止**插值或反推修正，须在报告口径说明中标注。

【03 输入 / 输出】
  CLI：
    `python sync_cb_bond.py`                        dry-run 快照，只打印统计
    `python sync_cb_bond.py --apply`                快照落库
    `python sync_cb_bond.py --apply --date YYYY-MM-DD`      单日历史回补
    `python sync_cb_bond.py --backfill --apply [--max-days N] [--start/--end]`  缺失日回补
  输出：控制台统计报告（价格/溢价率/双低值区间、各阈值命中数、评级覆盖率、双低前 10）
       + `--apply` 时 `INSERT OR REPLACE INTO cb_bond_daily`。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **`QUOTE_COLUMNS` 必须带 `quoteColumns` + `quoteType=0`**：
    否则东财返回的 转股价 / 转股价值 / 溢价率 三列全为空（接口行为，非可选参数）；
  - **`_market_prefix`**：按 `SECUCODE` 后缀（`.SH` / `.SZ`）判市场，**不看代码首位**
    —— 转债代码号段（110/113/118/123/127/128）与正股号段不同，不能按首位推断；
  - **`_code_prefix`（正股兜底用）**：`6→sh`、`0/3→sz`、其余 `bj`；
  - **快照日优先级**：`--date` 覆盖 > 腾讯报价时间戳（`parts[30]` 前 8 位）
    > `bars_1d` 最新日 —— 报价与行情同一时刻，避免把盘中价标成上一交易日；
  - **`stamp_counts.most_common(1)`**：取**出现次数最多**的报价日期，
    单只异常报价不会污染整体快照日；
  - **入表过滤**：无 `LISTING_DATE`（未上市）或有 `DELIST_DATE`（已退市）的转债**不入表**；
    历史模式则按 `listed <= day` 且 `(delisted is None or delisted > day)` 判定；
  - **`conv_value` 双路径**：优先用东财 `TRANSFER_VALUE`，缺失时回退
    `100 / 转股价 × 正股价格`；
  - **`double_low = price + premium_pct`**：SSM 25-70 的双低值定义
    （价格 + 溢价率百分点，两者量纲对齐）；
  - **`premium_pct` 单位是「百分点」**（`× 100`），不是小数 —— 与 `double_low` 直接相加；
  - **盘后包结构校验（fail-closed）**：`.cod` 长度必须整除 150、`.md1` 必须整除 512、
    两者条数必须相等、单块必须 `len == 512`；任一不符即当日**整体不可用**
    （宁可降级也不用残缺数据）；
  - **`PACKAGE_MIN_RECORDS = 10000`**：有价记录少于 1 万条视为残缺包（沪深全市场
    正常在 5000+ 只 × 2 市场量级，1 万是安全下限）；
  - **腾讯 501 冷却机制**：`_KLINE_COOLDOWN` 记录每个域名的解禁时间，
    命中 403/429/501 即冷却 60 秒并轮转到下一域名（`KLINE_HOSTS` 三域名）；
  - **`KLINE_COUNT = 30`**：区间模式下腾讯只返回最近 30 根，故 `day_closes` 传
    `[day-10, day+3]` 的窗口，确保目标日落在返回区间内；
  - **`load_stock_closes` 的 `bars_1d` 是前复权口径**：仅作兜底，精度低于不复权，
    降级时输出 `（tencent）` 标记，报告口径需标注。

【05 限制与已知缺陷】
  - **`ssl` 校验全局关闭**（`_CTX.check_hostname=False` + `CERT_NONE`）：
    所有请求可被中间人劫持 —— 为规避证书问题而全局关闭是过度妥协；
  - **`fetch_quotes` 的 `except ValueError: pass`**：单只价格解析失败被静默跳过，
    表现为「该只无报价」，与「接口未返回」不可区分（仅计数差可间接发现）；
  - **`build_rows` 的 `_num` 对 `bool` 返回 `None`**：东财偶尔把数值字段返回
    `True/False`（0/1 语义），此处按缺失处理 —— **可能误杀有效值**（保守选择）；
  - **历史模式转股价为当前快照**：历史上发生过转股价调整（分红送股）的转债，
    该日 `conv_value` / `premium_pct` 带系统偏差，**无法修正**（SSM 25-71 已声明）；
  - **`--backfill` 每日重新 `fetch_cb_meta()` 之外的重复下载**：`meta` 只取一次是对的，
    但每个交易日都要下载**一个盘后包（数十 MB）**，N 日回补 = N 次全量下载，耗时长；
  - **`parse_package` 用 `struct.unpack("<4d", block[12:44])` 取 `values[3]` 为收盘**：
    偏移量与字段序来自通达信盘后包格式的**隐式知识**，格式变更即静默错值
    （有 `isfinite` 与 `close > 0` 守卫，但不校验量级）；
  - **`ensure_table` 用 `CREATE TABLE IF NOT EXISTS`**：表已存在时**不会**补列，
    schema 变更需手动 `ALTER`（`migrate.py` 未覆盖本表）；
  - **`write_rows` 用 `INSERT OR REPLACE` 全字段覆盖**：同一 `(symbol, date)` 重跑
    会用新数据整行替换（幂等，但历史修正会覆盖旧值，无审计留痕）；
  - **`missing_trade_dates` 的 `have` 集合全量载入内存**：`SELECT DISTINCT date`
    取全表日期（量小，可接受），但若扩到分钟级会爆内存；
  - **`load_stock_closes` 的 `IN (...)` 拼数千个代码**：SQL 长度随转债数增长；
  - **无并发上限保护**：`KLINE_WORKERS = 4` + 每请求 0.25s 间隔，
    回补多日时对腾讯的压力仍是线性的；
  - **`_report` 的阈值 `120.0` / `140.0` 硬编码**：与 `hard_constraints.py` 的
    `CB_MAX_PRICE` / `CB_MAX_DOUBLE_LOW` **并行两套**，违反 PRM 20-40
    （报告口径与实际筛选口径可能漂移，属**观感统计**而非判定，故影响有限但应统一）。

【06 维护指引】
  - **必修**：`_report` 的 120/140 改为引用 `hard_constraints.CB_MAX_PRICE` /
    `CB_MAX_DOUBLE_LOW`（PRM 20-40 单一数值来源）。
  - **必修**：恢复 `ssl` 校验，或改用项目统一 session 封装（PRM 20-20）。
  - **建议**：`--backfill` 增加「盘后包本地缓存」（同一日只下载一次），
    多日回补可节省 N 倍流量。
  - **建议**：`ensure_table` 后接 `migrate.py` 的列补齐逻辑，避免 schema 漂移。
  - 本模块的判定口径改动必须同步 `docs/CHANGELOG.md` 与 SSM 25-70（PRM 10-10）。
"""
from __future__ import annotations

import argparse
import io
import json
import math
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

from stockx.db import get_connection
from stockx.m1_data.schemas import TABLE_CB_BOND_DAILY

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

META_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
META_REPORT = "RPT_BOND_CB_LIST"
QUOTE_COLUMNS = (
    "f2~01~CONVERT_STOCK_CODE~CONVERT_STOCK_PRICE,"
    "f235~10~SECURITY_CODE~TRANSFER_PRICE,"
    "f236~10~SECURITY_CODE~TRANSFER_VALUE,"
    "f2~10~SECURITY_CODE~CURRENT_BOND_PRICE,"
    "f237~10~SECURITY_CODE~TRANSFER_PREMIUM_RATIO,"
    "f239~10~SECURITY_CODE~RESALE_TRIG_PRICE,"
    "f240~10~SECURITY_CODE~REDEEM_TRIG_PRICE,"
    "f23~01~CONVERT_STOCK_CODE~PBV_RATIO"
)
QUOTE_URL = "https://qt.gtimg.cn/q="
PAGE_SIZE = 500
PAGE_INTERVAL_SEC = 0.3
QUOTE_BATCH = 40
QUOTE_INTERVAL_SEC = 0.2
MAX_RETRIES = 3
RETRY_INTERVAL_SEC = 1.0

PACKAGE_URL = "https://www.tdx.com.cn/products/data/data/g4day/{ymd}.zip"
PACKAGE_MARKETS = ("sh", "sz")
PACKAGE_TIMEOUT_SEC = 90
PACKAGE_MAX_RETRIES = 2
PACKAGE_INTERVAL_SEC = 0.15
PACKAGE_MIN_RECORDS = 10000

KLINE_HOSTS = (
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,{start},{end},{count},qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param={sym},day,{start},{end},{count},qfq",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,{start},{end},{count},qfq",
)
KLINE_WORKERS = 4
KLINE_INTERVAL_SEC = 0.25
KLINE_MAX_RETRIES = 3
KLINE_COUNT = 30
KLINE_BLOCK_COOLDOWN_SEC = 60

_KLINE_COOLDOWN: dict[str, float] = {}
_KLINE_LOCK = threading.Lock()

RATING_PATTERN = "AAA|AA\\+|AA-|AA|A\\+|A-|BBB\\+|BBB-|BBB|BB\\+|BB-|BB|CCC|CC|C"

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Referer": "https://data.eastmoney.com/",
}
_KLINE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
}


def _get_text(url: str, encoding: str = "utf-8") -> str:
    last_err = None
    for attempt in range(MAX_RETRIES):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=20, context=_CTX) as resp:
                return resp.read().decode(encoding, "replace")
        except Exception as exc:
            last_err = exc
            time.sleep(RETRY_INTERVAL_SEC * (attempt + 1))
    raise RuntimeError(f"接口请求失败（{MAX_RETRIES} 次重试）：{last_err}")


def fetch_cb_meta() -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        query = urllib.parse.urlencode({
            "reportName": META_REPORT,
            "columns": "ALL",
            "quoteColumns": QUOTE_COLUMNS,
            "quoteType": "0",
            "pageNumber": page,
            "pageSize": PAGE_SIZE,
            "sortColumns": "PUBLIC_START_DATE",
            "sortTypes": -1,
            "source": "WEB",
            "client": "WEB",
        })
        payload = json.loads(_get_text(f"{META_URL}?{query}"))
        result = payload.get("result") or {}
        batch = result.get("data") or []
        rows.extend(batch)
        pages = result.get("pages") or 1
        if not batch or page >= pages:
            break
        page += 1
        time.sleep(PAGE_INTERVAL_SEC)
    return rows


def _market_prefix(secucode: str) -> str:
    suffix = (secucode or "").rsplit(".", 1)[-1].upper()
    return "sh" if suffix == "SH" else "sz"


def fetch_quotes(codes: list[tuple[str, str]]) -> tuple[dict[str, float], date | None]:
    prices: dict[str, float] = {}
    stamp_counts: Counter[date] = Counter()
    for start in range(0, len(codes), QUOTE_BATCH):
        chunk = codes[start:start + QUOTE_BATCH]
        query = ",".join(f"{prefix}{code}" for code, prefix in chunk)
        raw = _get_text(f"{QUOTE_URL}{query}", encoding="gbk")
        for line in raw.split(";"):
            line = line.strip()
            if "=" not in line:
                continue
            parts = line.split("=", 1)[1].strip('"').split("~")
            if len(parts) < 4 or not parts[2]:
                continue
            try:
                price = float(parts[3])
            except ValueError:
                continue
            if price > 0:
                prices[parts[2]] = price
            if len(parts) > 30:
                stamp = parts[30].strip()
                if len(stamp) >= 8 and stamp[:8].isdigit():
                    try:
                        stamp_counts[date(
                            int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8])
                        )] += 1
                    except ValueError:
                        pass
        if start + QUOTE_BATCH < len(codes):
            time.sleep(QUOTE_INTERVAL_SEC)
    quote_date = stamp_counts.most_common(1)[0][0] if stamp_counts else None
    return prices, quote_date


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def build_rows(meta: list[dict], prices: dict[str, float], snapshot: date) -> pd.DataFrame:
    records: list[dict] = []
    for r in meta:
        code = r.get("SECURITY_CODE")
        if not code or not r.get("LISTING_DATE") or r.get("DELIST_DATE"):
            continue
        price = prices.get(code)
        if price is None:
            price = _num(r.get("CURRENT_BOND_PRICE"))
        conv_price = _num(r.get("TRANSFER_PRICE"))
        conv_value = _num(r.get("TRANSFER_VALUE"))
        if conv_value is None or conv_value <= 0:
            stock_price = _num(r.get("CONVERT_STOCK_PRICE"))
            if conv_price and conv_price > 0 and stock_price and stock_price > 0:
                conv_value = 100.0 / conv_price * stock_price
        if price is None or price <= 0 or conv_value is None or conv_value <= 0:
            continue
        premium_pct = (price / conv_value - 1) * 100
        records.append({
            "symbol": str(code),
            "date": snapshot,
            "name": r.get("SECURITY_NAME_ABBR"),
            "stock_code": r.get("CONVERT_STOCK_CODE"),
            "price": price,
            "conv_price": conv_price,
            "conv_value": conv_value,
            "premium_pct": premium_pct,
            "double_low": price + premium_pct,
            "rating": r.get("RATING"),
            "remain_scale_yi": _num(r.get("ACTUAL_ISSUE_SCALE")),
        })
    return pd.DataFrame(records, columns=[c for c, _ in TABLE_CB_BOND_DAILY.columns])


def _date_prefix(value) -> str | None:
    """东财日期字段可能是 `2020-01-01 00:00:00` 或 `2020-01-01`，统一取前 10 位。"""
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return None


def download_package(day: date) -> bytes:
    """下载通达信官网当日盘后包（沪深全市场不复权日线，一次请求覆盖全部标的）。"""
    ymd = day.strftime("%Y%m%d")
    last_err = None
    for attempt in range(PACKAGE_MAX_RETRIES):
        try:
            req = urllib.request.Request(
                PACKAGE_URL.format(ymd=ymd), headers=_KLINE_HEADERS
            )
            with urllib.request.urlopen(
                req, timeout=PACKAGE_TIMEOUT_SEC, context=_CTX
            ) as resp:
                content = resp.read()
            if not content.startswith(b"PK"):
                raise RuntimeError("盘后包不是 zip，可能是错误页或当日无包")
            return content
        except Exception as exc:
            last_err = exc
            time.sleep(RETRY_INTERVAL_SEC * (attempt + 1))
        finally:
            time.sleep(PACKAGE_INTERVAL_SEC)
    raise RuntimeError(f"{day} 盘后包下载失败：{last_err}")


def parse_package(content: bytes, day: date) -> dict[tuple[str, str], float]:
    """解析盘后包：每市场一对 `.cod`（代码表 150B/条）+ `.md1`（行情块 512B/块）。

    返回 {(市场, 代码): 收盘价}，市场为 `sh` / `sz`。京市无转债，跳过。
    结构校验与 `sync_kline_tdx.py` 同口径：块长度必须整除、条数必须对齐，
    否则说明文件残缺或格式变更，按当日不可用处理（fail-closed）。
    """
    ymd = day.strftime("%Y%m%d")
    archive = zipfile.ZipFile(io.BytesIO(content))
    names = set(archive.namelist())
    closes: dict[tuple[str, str], float] = {}
    for market in PACKAGE_MARKETS:
        cod_name, md1_name = f"{market}{ymd[2:]}.cod", f"{market}{ymd[2:]}.md1"
        if cod_name not in names or md1_name not in names:
            raise RuntimeError(f"盘后包缺少 {cod_name}/{md1_name}")
        cod, md1 = archive.read(cod_name), archive.read(md1_name)
        if len(cod) % 150 or len(md1) % 512:
            raise RuntimeError(f"{market} 代码表或行情块长度不是整块")
        if len(cod) // 150 != len(md1) // 512:
            raise RuntimeError(f"{market} 代码表与行情块条数对不上")
        for offset in range(0, len(cod), 150):
            record = cod[offset:offset + 150]
            code = record[0:6].rstrip(b"\x00 ").decode("ascii", "replace")
            if not code.isdigit() or len(code) != 6:
                continue
            seq = struct.unpack("<H", record[32:34])[0]
            block = md1[seq * 512:(seq + 1) * 512]
            if len(block) != 512:
                raise RuntimeError(f"{market}{code} 行情块越界")
            values = struct.unpack("<4d", block[12:44])
            if not all(math.isfinite(v) for v in values):
                continue
            close = values[3]
            if close > 0:
                closes[(market, code)] = close
    if len(closes) < PACKAGE_MIN_RECORDS:
        raise RuntimeError(f"盘后包有价记录过少（{len(closes)}），疑似残缺")
    return closes


def _available_kline_hosts() -> list[str]:
    now = time.time()
    with _KLINE_LOCK:
        return [h for h in KLINE_HOSTS if _KLINE_COOLDOWN.get(h, 0.0) < now]


def _mark_kline_blocked(tpl: str, seconds: int = KLINE_BLOCK_COOLDOWN_SEC) -> None:
    with _KLINE_LOCK:
        _KLINE_COOLDOWN[tpl] = time.time() + seconds


def _kline_series(
    prefix: str, code: str, start: date, end: date, count: int = KLINE_COUNT
) -> dict[str, float]:
    """取腾讯日线（区间模式，可回溯任意历史日），返回 {YYYY-MM-DD: 收盘价}。

    腾讯对高频请求返回 501 人机校验页：命中即把该域名冷却 60s 并换下一域名，
    三域名全部冷却时短等后重试（与 `sync_kline_tx.py` 同一套降级策略）。
    """
    key = f"{prefix}{code}"
    for attempt in range(KLINE_MAX_RETRIES):
        hosts = _available_kline_hosts()
        if not hosts:
            time.sleep(5)
            continue
        for tpl in hosts:
            url = tpl.format(
                sym=key,
                start=start.isoformat(),
                end=end.isoformat(),
                count=count,
            )
            try:
                req = urllib.request.Request(url, headers=_KLINE_HEADERS)
                with urllib.request.urlopen(req, timeout=10, context=_CTX) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "replace"))
                node = payload.get("data", {}).get(key)
                if not isinstance(node, dict):
                    continue
                rows = node.get("day") or node.get("qfqday") or []
                out: dict[str, float] = {}
                for row in rows:
                    if not row:
                        continue
                    try:
                        out[str(row[0])] = float(row[2])
                    except (TypeError, ValueError, IndexError):
                        continue
                return out
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 429, 501):
                    _mark_kline_blocked(tpl)
                continue
            except Exception:
                continue
            finally:
                time.sleep(KLINE_INTERVAL_SEC)
        time.sleep(0.3 * (attempt + 1))
    return {}


def fetch_kline_series(
    items: list[tuple[str, str]], start: date, end: date, count: int = KLINE_COUNT
) -> dict[str, dict]:
    """并发取一批标的的日线序列，返回 {code: {日期: 收盘价}}。"""
    series: dict[str, dict] = {}

    def work(item: tuple[str, str]):
        code, prefix = item
        return code, _kline_series(prefix, code, start, end, count)

    with ThreadPoolExecutor(max_workers=KLINE_WORKERS) as pool:
        for code, node in pool.map(work, items):
            if node:
                series[code] = node
    return series


def load_stock_closes(
    conn, stock_codes: list[str], day: date
) -> dict[tuple[str, str], float]:
    """降级路径：从本地 `bars_1d` 取正股当日收盘，返回 {(市场, 代码): 收盘价}。

    注意 `bars_1d` 是前复权口径，仅作盘后包不可用时的兜底，精度低于不复权。
    """
    codes = sorted({c for c in stock_codes if c and str(c).isdigit()})
    if not codes:
        return {}
    in_list = ", ".join(f"'{c}'" for c in codes)
    rows = conn.execute(
        f"""SELECT symbol, "close" FROM bars_1d
            WHERE date = DATE '{day.isoformat()}'
              AND "close" > 0 AND symbol IN ({in_list})"""
    ).fetchall()
    return {(_code_prefix(str(r[0])), str(r[0])): float(r[1]) for r in rows}


def day_closes(
    conn, meta: list[dict], day: date
) -> tuple[dict[tuple[str, str], float], str]:
    """取历史日收盘价字典 {(市场, 代码): 收盘}，返回 (收盘字典, 来源标记)。

    首选通达信盘后包（一次请求覆盖全市场，转债与正股同源不复权）；
    下载或结构校验失败时降级为「正股取 bars_1d + 转债取腾讯日线」，来源标记为 `tencent`。
    """
    try:
        return parse_package(download_package(day), day), "tdx"
    except Exception as exc:
        print(f"  [{day}] 盘后包不可用（{exc}），降级腾讯日线 + bars_1d")
    closes = load_stock_closes(conn, _stock_codes(meta), day)
    items = _listed_items(meta, True)
    series = fetch_kline_series(items, day - timedelta(days=10),
                                day + timedelta(days=3), KLINE_COUNT)
    prefix_by_code = dict(items)
    for code, node in series.items():
        price = node.get(day.isoformat())
        if price and price > 0:
            closes[(prefix_by_code.get(code, "sz"), code)] = price
    return closes, "tencent"


def build_rows_history(
    meta: list[dict],
    closes: dict[tuple[str, str], float],
    target: date,
) -> tuple[pd.DataFrame, Counter]:
    """按历史日组装行：转债价与正股价均取该日不复权收盘，转股价值按 `100/转股价×正股收盘` 自算。"""
    day = target.isoformat()
    records: list[dict] = []
    stats: Counter = Counter()
    for r in meta:
        code = r.get("SECURITY_CODE")
        if not code:
            stats["无代码"] += 1
            continue
        listed = _date_prefix(r.get("LISTING_DATE"))
        delisted = _date_prefix(r.get("DELIST_DATE"))
        if not listed or listed > day or (delisted and delisted <= day):
            stats["未上市或已退市"] += 1
            continue
        market = _market_prefix(r.get("SECUCODE"))
        price = closes.get((market, str(code)))
        if not price or price <= 0:
            stats["无当日转债收盘"] += 1
            continue
        conv_price = _num(r.get("TRANSFER_PRICE"))
        if not conv_price or conv_price <= 0:
            stats["无转股价"] += 1
            continue
        stock_code = str(r.get("CONVERT_STOCK_CODE") or "")
        stock_price = closes.get((market, stock_code))
        if not stock_price or stock_price <= 0:
            stats["无正股收盘"] += 1
            continue
        conv_value = 100.0 / conv_price * stock_price
        premium_pct = (price / conv_value - 1) * 100
        records.append({
            "symbol": str(code),
            "date": target,
            "name": r.get("SECURITY_NAME_ABBR"),
            "stock_code": stock_code,
            "price": price,
            "conv_price": conv_price,
            "conv_value": conv_value,
            "premium_pct": premium_pct,
            "double_low": price + premium_pct,
            "rating": r.get("RATING"),
            "remain_scale_yi": _num(r.get("ACTUAL_ISSUE_SCALE")),
        })
    return (
        pd.DataFrame(records, columns=[c for c, _ in TABLE_CB_BOND_DAILY.columns]),
        stats,
    )


def missing_trade_dates(
    conn, start: date | None, end: date | None, max_days: int
) -> tuple[list[date], date, date]:
    """扫描 bars_1d 交易日历中 cb_bond_daily 缺失的日，返回 (缺失日, 起点, 终点)。

    起点默认取 `cb_bond_daily` 最早已有日（转债数据自有覆盖的起点）；
    表为空时回退 `bars_1d` 最近 60 个交易日，避免一次性回溯十年。
    """
    if end is None:
        row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
        if not row or row[0] is None:
            raise RuntimeError("bars_1d 为空，无法确定回补终点")
        end = row[0]
    if start is None:
        row = conn.execute("SELECT MIN(date) FROM cb_bond_daily").fetchone()
        if row and row[0] is not None:
            start = row[0]
        else:
            row = conn.execute(
                "SELECT MIN(date) FROM (SELECT DISTINCT date FROM bars_1d "
                "ORDER BY date DESC LIMIT 60) t"
            ).fetchone()
            start = row[0] if row and row[0] is not None else end

    have = {
        str(r[0])
        for r in conn.execute("SELECT DISTINCT date FROM cb_bond_daily").fetchall()
    }
    rows = conn.execute(
        f"""SELECT DISTINCT date FROM bars_1d
            WHERE date BETWEEN DATE '{start.isoformat()}' AND DATE '{end.isoformat()}'
            ORDER BY date"""
    ).fetchall()
    missing = [r[0] for r in rows if str(r[0]) not in have]
    if max_days > 0:
        missing = missing[:max_days]
    return missing, start, end


def ensure_table(conn) -> None:
    cols = ", ".join(f"{name} {sql}" for name, sql in TABLE_CB_BOND_DAILY.columns)
    pk = ", ".join(TABLE_CB_BOND_DAILY.primary_key)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE_CB_BOND_DAILY.name} "
        f"({cols}, PRIMARY KEY ({pk}))"
    )


def write_rows(conn, df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    ensure_table(conn)
    conn.register("_tmp_cb", df)
    conn.execute(
        f"INSERT OR REPLACE INTO {TABLE_CB_BOND_DAILY.name} SELECT * FROM _tmp_cb"
    )
    conn.unregister("_tmp_cb")
    return len(df)


def resolve_snapshot(conn, override: str | None, quote_date: date | None) -> date:
    if override:
        return date.fromisoformat(override)
    if quote_date is not None:
        return quote_date
    row = conn.execute("SELECT MAX(date) FROM bars_1d").fetchone()
    if not row or row[0] is None:
        raise RuntimeError("腾讯报价无时间戳且 bars_1d 为空，无法确定快照日；请用 --date 指定")
    return row[0]


def _listed_items(meta: list[dict], include_delisted: bool) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for r in meta:
        code = r.get("SECURITY_CODE")
        if not code or not r.get("LISTING_DATE"):
            continue
        if not include_delisted and r.get("DELIST_DATE"):
            continue
        items.append((str(code), _market_prefix(r.get("SECUCODE"))))
    return items


def _code_prefix(code: str) -> str:
    if code.startswith("6"):
        return "sh"
    if code.startswith(("0", "3")):
        return "sz"
    return "bj"


def _stock_codes(meta: list[dict]) -> list[str]:
    return sorted({
        str(r.get("CONVERT_STOCK_CODE"))
        for r in meta
        if r.get("CONVERT_STOCK_CODE")
    })


def _report(df: pd.DataFrame) -> None:
    print(f"有效记录（价格+转股价值齐全）: {len(df)} 条")
    if df.empty:
        return
    print(f"  转债价格区间: {df['price'].min():.2f} ~ {df['price'].max():.2f}")
    print(f"  转股溢价率区间: {df['premium_pct'].min():.1f}% ~ {df['premium_pct'].max():.1f}%")
    print(f"  双低值区间: {df['double_low'].min():.1f} ~ {df['double_low'].max():.1f}")
    print(f"  价格 ≤ 120 元: {(df['price'] <= 120.0).sum()} 条")
    print(f"  双低值 ≤ 140: {(df['double_low'] <= 140.0).sum()} 条")
    print(f"  评级覆盖: {df['rating'].notna().sum()} / {len(df)}")
    print(df.sort_values("double_low").head(10)[
        ["symbol", "name", "price", "premium_pct", "double_low", "rating"]
    ].to_string(index=False))


def run_snapshot(conn, apply: bool) -> None:
    """当日快照模式（腾讯实时报价）。"""
    meta = fetch_cb_meta()
    items = _listed_items(meta, include_delisted=False)
    print(f"东财转债元数据: {len(meta)} 条，其中在市 {len(items)} 只")

    prices, quote_date = fetch_quotes(items)
    print(f"腾讯报价覆盖: {len(prices)} / {len(items)}，报价时间戳交易日: {quote_date}")

    snapshot = resolve_snapshot(conn, None, quote_date)
    print(f"快照日: {snapshot}")

    df = build_rows(meta, prices, snapshot)
    _report(df)

    if not apply:
        print("dry-run：未落库（加 --apply 写入）")
        return
    written = write_rows(conn, df)
    print(f"已写入 {TABLE_CB_BOND_DAILY.name}: {written} 行（快照日 {snapshot}）")


def run_history_day(conn, day_text: str, apply: bool) -> None:
    """单日历史回补模式（通达信盘后包不复权收盘 + 正股收盘自算转股价值）。"""
    target = date.fromisoformat(day_text)
    meta = fetch_cb_meta()
    print(f"历史模式 目标日: {target}；元数据 {len(meta)} 条（含退市）")

    closes, source = day_closes(conn, meta, target)
    print(f"当日收盘价字典: {len(closes)} 条（来源 {'通达信盘后包' if source == 'tdx' else '腾讯降级'}）")

    df, stats = build_rows_history(meta, closes, target)
    if stats:
        print("  未入表原因: " + "，".join(f"{k} {v} 只" for k, v in stats.items()))
    _report(df)

    if not apply:
        print("dry-run：未落库（加 --apply 写入）")
        return
    written = write_rows(conn, df)
    print(f"已写入 {TABLE_CB_BOND_DAILY.name}: {written} 行（历史日 {target}）")


def run_backfill(conn, args) -> None:
    """缺失日回补模式：从最早缺失日补到最新交易日。"""
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    days, scan_start, scan_end = missing_trade_dates(conn, start, end, args.max_days)
    print(f"扫描区间 {scan_start} ~ {scan_end}，缺失交易日 {len(days)} 天")
    if not days:
        print("无缺失交易日，无需回补")
        return
    preview = ", ".join(d.isoformat() for d in days[:20])
    print(f"缺失日: {preview}" + (" ..." if len(days) > 20 else ""))

    meta = fetch_cb_meta()
    print(f"东财转债元数据 {len(meta)} 条（含退市）")

    total_rows = 0
    total_ok = 0
    degraded = 0
    for d in days:
        closes, source = day_closes(conn, meta, d)
        if source != "tdx":
            degraded += 1
        df, stats = build_rows_history(meta, closes, d)
        total_ok += len(df)
        note = "，".join(f"{k} {v}" for k, v in stats.items())
        print(f"  {d} 有效 {len(df)} 条"
              + (f"（{source}）" if source != "tdx" else "")
              + (f"（未入表: {note}）" if note else ""))
        if args.apply:
            total_rows += write_rows(conn, df)

    if not args.apply:
        print(f"dry-run：共 {len(days)} 个交易日、{total_ok} 条有效记录，"
              f"降级 {degraded} 天，未落库（加 --apply 写入）")
        return
    print(f"回补完成：{len(days)} 个交易日，写入 {total_rows} 行，降级 {degraded} 天")


def main() -> None:
    parser = argparse.ArgumentParser(description="可转债全量快照同步 → cb_bond_daily")
    parser.add_argument("--apply", action="store_true", help="实际落库（默认 dry-run）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--date", type=str, default=None,
        help="单日历史回补 YYYY-MM-DD（通达信盘后包不复权收盘，非实时报价）",
    )
    mode.add_argument(
        "--backfill", action="store_true",
        help="扫描缺失交易日，从最早缺失日补到最新交易日",
    )
    parser.add_argument("--start", type=str, default=None, help="--backfill 起点 YYYY-MM-DD")
    parser.add_argument("--end", type=str, default=None, help="--backfill 终点 YYYY-MM-DD")
    parser.add_argument(
        "--max-days", type=int, default=0,
        help="--backfill 单次最多补几天（0=不限，分批可断点重跑）",
    )
    args = parser.parse_args()

    conn = get_connection()
    try:
        if args.backfill:
            run_backfill(conn, args)
        elif args.date:
            run_history_day(conn, args.date, args.apply)
        else:
            run_snapshot(conn, args.apply)
    finally:
        conn.close()


if __name__ == "__main__":
    main()