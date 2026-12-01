"""sync_kline_qt.py — 腾讯报价快照补当日日 K（K 线域名 501 风控时的降级路径）

【01 模块定位】
  层归属：M1 数据层的 **CSV 层日 K 补写**脚本（只改 `data/csv/a_daily_kline/*.csv`）。
  上游依赖：腾讯 `qt.gtimg.cn` 批量报价快照（一次请求 50 只，GBK 文本 `v_sh600519="..."`）。
  下游引用：`sync_to_v3.py`（CSV → `bars_1d`）、全部技术因子与硬约束 C1/C6。
  同层替代关系：与 `sync_kline_tx.py`（腾讯逐只 K 线）、`sync_kline_tdx.py`（通达信封）、
           `sync_kline_v2.py`（baostock）并列的**第四套取数源**。

【02 作用与目的】
  腾讯 K 线域名（`ifzq.gtimg.cn` / `web.ifzq.gtimg.cn` / `proxy.finance.qq.com`）
  出现 **IP 级 501 人机校验**时，逐只 K 线接口整批失败；但**报价快照域名
  `qt.gtimg.cn` 仍可用**，且字段更全：快照自带 **成交额 / 换手率 / 涨跌幅**，
  正好补上腾讯 K 线路径写空的 `amount` / `turn` 两列（C1 换手率、C6 量能结构必需）。

  两种落盘形态（按 CSV 末行日期自动判别）：
    1. **末行已是目标日** → 原位替换该行（补齐 amount / turn，不新增行）；
    2. **末行早于目标日** → 追加一行。

【03 输入 / 输出】
  CLI：`python sync_kline_qt.py [YYYY-MM-DD] [--dry-run]`（无参取「今天且跳过周末」）。
  输出：`data/csv/a_daily_kline/{code}.csv` 原地改写 + 控制台统计。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **快照是「不复权」实时价**；对**最新交易日**而言前复权价与不复权价相同，
    因此可直接写入前复权 CSV —— **只对当日成立**，历史日不可用本路径；
  - **`IDX_TIME = fields[30]` 的 `YYYYMMDD` 前缀是「该股最后成交日」**：
    停牌股会返回旧日期，与目标日不符 → 判 `stale` 跳过（不写旧价）；
  - **`IDX_BAR = fields[35]`（`价/量/额`）第三段是**精确成交额（元）**，
    优先于 `fields[37]`（万元）取用；两者都取不到则 amount 留空（fail-closed）；
  - **`fields[36]` 是成交量「手」**，CSV `volume` 存「股」→ `×100` 换算；
  - **`fields[38]` 是换手率（百分数）**，与 `MAX_TURNOVER_PCT=15.0` 同口径；
  - **三重交叉校验（fail-closed）**：
    - 末行已是目标日：快照收盘 vs CSV 收盘 偏差 > `CLOSE_TOL` → 判 `conflict` 跳过；
    - 末行早于目标日：快照昨收 vs CSV 末行收盘 偏差 > `PREV_TOL` → 判 `gap` 跳过
      （说明中间还缺交易日，或期间发生除权，直接追加会造成价格口径断裂）；
    - `|涨跌幅| > MAX_ABS_PCT`（A 股上限 20%）→ 判 `pct` 跳过；
  - **`tx_prefix` 只覆盖沪深**（`6/9→sh`、`0/2/3→sz`）；北交所与其它前缀返回 None
    → 计 `bse_skip`，由通达信封路径负责（腾讯快照无 `bj` 口径）。

【05 限制与已知缺陷】
  - **只补「当日」一根**：无历史日能力（快照无历史），历史缺口仍须
    `sync_kline_tdx.py` / `backfill_kline_history.py`；
  - **`qt.gtimg.cn` 同样可能被限流**：无重试与退避升级，仅批间 `MIN_INTERVAL` 间隔；
  - **`fields` 序号硬编码**：接口列序变更即静默错值（本项目多处同源缺陷）；
  - **停牌股当日无行**：`stale` 跳过即「该股当日无 K 线」，下游按缺失处理（不做填充）。

【06 维护指引】
  - 新增字段（如振幅、量比）→ 在 `IDX_*` 常量区补位并在 `build_row` 内落列；
  - 若腾讯快照列序变更 → 先用 `_probe_qt` 类脚本打印全字段核对，再改 `IDX_*`。
"""

from __future__ import annotations

import csv as csvmod
import re
import ssl
import sys
import time
import urllib.request
from datetime import date, timedelta

from stockx.m1_data.config import CSV_DIR

KLINE_DIR = CSV_DIR / "a_daily_kline"
SNAPSHOT_URL = "https://qt.gtimg.cn/q={codes}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

BATCH_SIZE = 50
MIN_INTERVAL = 0.12
TIMEOUT = 8
FETCH_RETRY = 3
CLOSE_TOL = 0.005
PREV_TOL = 0.01
MAX_ABS_PCT = 21.0
TAIL_BYTES = 600

FIELDS = ["code", "date", "open", "high", "low", "close", "volume", "amount",
          "turn", "pe_ttm", "pb_mrq", "ps_ttm", "pct_chg"]

IDX_LAST = 3
IDX_PREV = 4
IDX_OPEN = 5
IDX_TIME = 30
IDX_PCT = 32
IDX_HIGH = 33
IDX_LOW = 34
IDX_BAR = 35
IDX_VOL = 36
IDX_AMT = 37
IDX_TURN = 38
MIN_FIELDS = 39


def resolve_target(argv: list[str]) -> str:
    for arg in argv[1:]:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", arg):
            return arg
    d = date.today()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def tx_prefix(code: str) -> str | None:
    if code[0] in "69":
        return "sh"
    if code[0] in "023":
        return "sz"
    return None


def _num(v: float | None, nd: int = 4) -> str:
    if v is None:
        return ""
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def _f(parts: list[str], idx: int) -> float | None:
    try:
        return float(parts[idx])
    except (IndexError, ValueError):
        return None


def fetch_snapshot(codes: list[str]) -> dict[str, list[str]]:
    tx_codes = [f"{tx_prefix(c)}{c}" for c in codes if tx_prefix(c)]
    if not tx_codes:
        return {}
    url = SNAPSHOT_URL.format(codes=",".join(tx_codes))
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=TIMEOUT) as resp:
        body = resp.read().decode("gbk", errors="replace")
    out: dict[str, list[str]] = {}
    for m in re.finditer(r'v_([a-z]+)(\d+)="([^"]*)"', body):
        parts = m.group(3).split("~")
        if len(parts) >= MIN_FIELDS:
            out[m.group(2)] = parts
    return out


def build_row(code: str, target: str, parts: list[str]) -> tuple[dict | None, str]:
    ts = parts[IDX_TIME]
    if len(ts) < 8 or ts[:8] != target.replace("-", ""):
        return None, "stale"

    last = _f(parts, IDX_LAST)
    prev = _f(parts, IDX_PREV)
    open_ = _f(parts, IDX_OPEN)
    high = _f(parts, IDX_HIGH)
    low = _f(parts, IDX_LOW)
    pct = _f(parts, IDX_PCT)
    if last is None or prev is None or open_ is None or high is None or low is None:
        return None, "bad"
    if last <= 0 or prev <= 0:
        return None, "bad"
    if pct is not None and abs(pct) > MAX_ABS_PCT:
        return None, "pct"

    amount = None
    bar = parts[IDX_BAR].split("/")
    if len(bar) >= 3:
        try:
            amount = float(bar[2])
        except ValueError:
            amount = None
    if not amount:
        amt_wan = _f(parts, IDX_AMT)
        amount = amt_wan * 1e4 if amt_wan else None

    vol_lots = _f(parts, IDX_VOL)
    turn = _f(parts, IDX_TURN)
    if not vol_lots or vol_lots <= 0 or open_ <= 0 or high <= 0 or low <= 0:
        return None, "stale"

    row = {
        "code": code, "date": target,
        "open": _num(open_), "high": _num(high), "low": _num(low), "close": _num(last),
        "volume": str(int(vol_lots * 100)) if vol_lots else "",
        "amount": _num(amount, 2), "turn": _num(turn),
        "pe_ttm": "", "pb_mrq": "", "ps_ttm": "",
        "pct_chg": _num(pct),
    }
    return row, ""


def tail_row(path) -> tuple[str, float | None]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            tail = fh.read().decode("utf-8-sig", errors="ignore")
        for line in reversed(tail.strip().splitlines()):
            parts = line.split(",")
            if len(parts) >= 6 and len(parts[1].strip()) == 10:
                try:
                    close = float(parts[5])
                except ValueError:
                    close = None
                return parts[1].strip(), close
    except Exception:
        pass
    return "", None


def replace_last_row(path, target: str, row: dict) -> bool:
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        lines = fh.read().splitlines()
    for i in range(len(lines) - 1, -1, -1):
        parts = lines[i].split(",")
        if len(parts) >= 2 and parts[1].strip() == target:
            lines[i] = ",".join(row[f] for f in FIELDS)
            with open(path, "w", encoding="utf-8-sig", newline="") as fh2:
                fh2.write("\n".join(lines) + "\n")
            return True
    return False


def append_row(path, row: dict) -> None:
    with open(path, "a", encoding="utf-8-sig", newline="") as fh:
        csvmod.DictWriter(fh, fieldnames=FIELDS).writerow(row)


def main() -> None:
    target = resolve_target(sys.argv)
    dry_run = "--dry-run" in sys.argv
    print(f"== 腾讯快照补日K {target}{' (dry-run)' if dry_run else ''} ==")

    files = sorted(KLINE_DIR.glob("*.csv"))
    codes = [f.stem for f in files if f.stem.isdigit() and len(f.stem) == 6]
    paths = {f.stem: f for f in files}

    updated = appended = stale = conflict = gap = pct_bad = bad = bse = failed = 0
    total_batches = (len(codes) + BATCH_SIZE - 1) // BATCH_SIZE

    for bi in range(0, len(codes), BATCH_SIZE):
        chunk = codes[bi:bi + BATCH_SIZE]
        if not any(tx_prefix(c) for c in chunk):
            bse += len(chunk)
            continue
        snaps = {}
        for attempt in range(FETCH_RETRY):
            try:
                snaps = fetch_snapshot(chunk)
                break
            except Exception as exc:
                print(f"  批次 {bi // BATCH_SIZE + 1}/{total_batches} 第 {attempt + 1} 次请求失败: {exc}")
                time.sleep(MIN_INTERVAL * 8 * (attempt + 1))
        if not snaps:
            print(f"  批次 {bi // BATCH_SIZE + 1}/{total_batches} 放弃，{len(chunk)} 只未处理")
            failed += len(chunk)
            continue

        for code in chunk:
            if tx_prefix(code) is None:
                bse += 1
                continue
            parts = snaps.get(code)
            if not parts:
                bad += 1
                continue
            row, reason = build_row(code, target, parts)
            if row is None:
                if reason == "stale":
                    stale += 1
                elif reason == "pct":
                    pct_bad += 1
                else:
                    bad += 1
                continue

            path = paths[code]
            last_date, last_close = tail_row(path)
            if last_date == target:
                if last_close and abs(float(row["close"]) / last_close - 1) > CLOSE_TOL:
                    conflict += 1
                    continue
                if not dry_run and replace_last_row(path, target, row):
                    updated += 1
                continue
            if last_date and last_date > target:
                conflict += 1
                continue
            prev = _f(parts, IDX_PREV)
            if last_close and prev and abs(prev / last_close - 1) > PREV_TOL:
                gap += 1
                continue
            if not dry_run:
                append_row(path, row)
            appended += 1

        if (bi // BATCH_SIZE + 1) % 20 == 0:
            print(f"  [{bi + len(chunk)}/{len(codes)}] 更新={updated} 追加={appended} "
                  f"停牌={stale} 冲突={conflict} 断档={gap}")
        time.sleep(MIN_INTERVAL)

    print(f"完成: 更新 {updated} | 追加 {appended} | 停牌 {stale} | 收盘冲突 {conflict} | "
          f"断档 {gap} | 涨跌幅异常 {pct_bad} | 无报价 {bad} | 北交所跳过 {bse} | 请求放弃 {failed}")


if __name__ == "__main__":
    main()