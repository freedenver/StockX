"""sync_valuation_tx.py — 用腾讯报价接口补齐 `valuation` 表（PE/PB/市值/换手/振幅）

【01 模块定位】
  层归属：M1 数据层的**估值补数**脚本（写 DuckDB `valuation` + SQLite 镜像）。
  上游依赖：腾讯 `qt.gtimg.cn` 批量报价（`v_sh600519="..."` 文本行）、
           DuckDB `valuation` / `securities`、`stockx.sqlite_mirror.mirror_dataframe`。
  下游引用：估值因子、SSM 05 的 C1/C4（PE/PB 有效性、历史分位）。

【02 作用与目的】
  以**纯 HTTP/urllib** 的方式从腾讯报价接口取全市场估值快照，
  **不依赖东财**（东财 push2 在 IP 风控下会整批失败，腾讯相对稳定）。

  相比 `sync_valuation_em.py`（东财逐只请求）的核心差异：
    - 一次请求 50 只（`BATCH_SIZE`），全市场 ~115 个请求，快两个数量级；
    - 字段更全：除 PE/PB/PS/PCF 外，还补 `total_mv` / `circ_mv` /
      `turnover_rate` / `pct_chg` / `amplitude`（东财脚本无这些列）。

  写入策略：`INSERT OR REPLACE`，同一 `(symbol, date)` 重跑会覆盖（幂等）。

【03 输入 / 输出】
  CLI：`python sync_valuation_tx.py [YYYY-MM-DD]`（位置参数，非 flag 形式）。
  输出：DuckDB `valuation` 写入 + SQLite `valuation` 镜像 + 控制台进度。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **`TARGET` 在模块导入时即解析**（`_resolve_target(sys.argv)`）：
    无参时取「昨天，且跳过周末」→ **T-1 工作日**，**不查交易日历**
    （遇节假日会指向非交易日，抓到空数据）；
  - **`ensure_columns()` 自动补列**：`total_mv` / `circ_mv` / `turnover_rate` /
    `pct_chg` / `amplitude` 若不存在则 `ALTER TABLE ADD COLUMN`
    —— **schema 自愈**，但只补不删；
  - **腾讯字段序号硬编码**：`fields[39]=PE_TTM`、`fields[46]=PB_MRQ`、
    `fields[45]=总市值`、`fields[44]=流通市值`、`fields[38]=换手率`、
    `fields[32]=涨跌幅`、`fields[43]=振幅` —— **接口列序变更即静默错值**；
  - **`len(fields) < 47` 的行直接丢弃**：字段不足视为该只无有效报价
    （比按序号取越界更安全）；
  - **`_f()` 把 `""` 与 `"-"` 都转 `None`**：腾讯用 `-` 表示停牌/无数据，
    **不填 0**（fail-closed，避免 0 值污染分位计算）；
  - **`if pe_ttm or pb_mrq or total_mv` 才收录**：三个都为 0/None 的行丢弃
    —— 注意 `0.0` 为假值，故 **PE=0 且 PB=0 且市值=0 的行被丢**（合理）；
  - **`tx_prefix`**：`6/9→sh`、`0/2/3→sz`、**其余一律 sh**（含北交所 8/9 开头，
    会拼成 `sh83xxxx` 这类错误代码 → 抓不到 → 静默跳过）；
  - **`_flush_rows` 用 DataFrame + register + 单条 INSERT**：
    逐行 INSERT 在 DuckDB 下会退化为「每次事务 + 检查点」，5700 只要十几分钟；
  - **`CAST(date AS DATE)`**：DataFrame 的 `date` 是字符串，入库前显式转 DATE；
  - **`MIN_INTERVAL = 0.15`**：批间退避（限流保护）。

【05 限制与已知缺陷】
  - **`fetch_quotes` 的 `except Exception: continue`**：单只字段解析异常静默跳过，
    表现为「该只无估值」，**与接口未返回不可区分**；
  - **`_f()` 的 `except ValueError: return None`**：字符串异常值静默转 None
    （合理，但无计数）；
  - **`tx_prefix` 对北交所返回 `sh`**：`8xxxxx` / `9xxxxx` 会拼成非法代码，
    请求成功但无返回，**静默漏掉北交所**（本脚本无 `market` 过滤，靠代码前缀）；
  - **`TARGET` 是「T-1 工作日」而非「最近交易日」**：节假日会指向非交易日，
    抓到空结果后仍然走完流程并打印 0 条（**不报错、退出码仍 0**）；
  - **`TARGET` 在导入期求值**：作为库被 import 时会意外解析 `sys.argv`（副作用）；
  - **`ensure_columns` 不做类型/语义校验**：若列已存在但类型不同（如 VARCHAR），
    不会修正，后续 `INSERT` 可能隐式转换失败；
  - **`mirror_dataframe` 在每次 flush 时调用**：SQLite 镜像与 DuckDB 写入**非原子**，
    镜像失败不影响 DuckDB，但两库会不一致（无告警）；
  - **无交易日校验、无行数校验**：写入 0 行也返回 0，无法从退出码判断成败；
  - **`BATCH_SIZE=50` 一次拼 50 个 symbol**：URL 长度约 500 字符，安全；
    但接口若对批量上限有变更无兜底。

【06 维护指引】
  - **必修**：`TARGET` 默认值改为「最近交易日」（取 `bars_1d` 的 `MAX(date)`），
    并在写入 0 行时返回非零退出码（PRM 20-30 / 30-10）。
  - **必修**：腾讯字段序号提为模块顶部常量表（当前散落在 `fetch_quotes` 内，
    违反 PRM 20-40）。
  - **建议**：`tx_prefix` 增加北交所分支（`8/9 → bj`，或直接按 `securities.market` 取）。
  - **建议**：`_resolve_target` 移入 `main()`，避免导入副作用。
"""
import sys, time, urllib.request, ssl, re
from datetime import date, timedelta, datetime

import pandas as pd

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe


def _resolve_target(argv) -> date:
    """解析目标日期：显式传入 YYYY-MM-DD 时以其为准，否则取最近一个工作日（T-1）。"""
    if len(argv) > 1:
        return datetime.strptime(argv[1], "%Y-%m-%d").date()
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


TARGET = _resolve_target(sys.argv)
TARGET_STR = TARGET.strftime("%Y-%m-%d")

SSL_CTX = ssl.create_default_context()
HEADERS = {"User-Agent": "Mozilla/5.0"}
BATCH_SIZE = 50
MIN_INTERVAL = 0.15

def tx_prefix(code):
    if code[0] in "69": return "sh"
    if code[0] in "023": return "sz"
    return "sh"

def ensure_columns(conn):
    """Add missing columns to valuation."""
    existing = {
        r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'valuation'"
        ).fetchall()
    }
    needed = {
        "total_mv": "DOUBLE",
        "circ_mv": "DOUBLE",
        "turnover_rate": "DOUBLE",
        "pct_chg": "DOUBLE",
        "amplitude": "DOUBLE",
    }
    for col, col_type in needed.items():
        if col not in existing:
            print(f"  Adding column: {col}", flush=True)
            conn.execute(f"ALTER TABLE valuation ADD COLUMN {col} {col_type}")

def fetch_quotes(codes):
    symbols = [f"{tx_prefix(c)}{c}" for c in codes]
    url = f"https://qt.gtimg.cn/?q={','.join(symbols)}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=8) as resp:
        raw = resp.read()
    txt = raw.decode("gbk", errors="ignore")
    results = {}
    for line in txt.strip().split("\n"):
        m = re.search(r'v_(\w+)="([^"]*)"', line)
        if not m: continue
        sym = m.group(1)
        fields = m.group(2).split("~")
        if len(fields) < 47: continue
        try:
            code = sym[2:]
            pe_ttm = _f(fields[39])
            pb_mrq = _f(fields[46])
            total_mv = _f(fields[45])
            circ_mv = _f(fields[44])
            turnover = _f(fields[38])
            pct_chg = _f(fields[32])
            amplitude = _f(fields[43])
            if pe_ttm or pb_mrq or total_mv:
                results[code] = (pe_ttm, pb_mrq, total_mv, circ_mv, turnover, pct_chg, amplitude)
        except Exception:
            continue
    return results

def _f(v):
    if v is None or v == "" or v == "-": return None
    try: return float(v)
    except ValueError: return None

def _flush_rows(conn, rows) -> int:
    """批量写入估值行。

    DuckDB 逐行 INSERT 会退化成每次事务 + 检查点，5700 只股票要跑十几分钟；
    这里改为 DataFrame → register → 单条 INSERT OR REPLACE。
    """
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=[
        'symbol', 'date', 'pe_ttm', 'pb_mrq', 'total_mv', 'circ_mv',
        'turnover_rate', 'pct_chg', 'amplitude',
    ])
    conn.register('_val_df', df)
    conn.execute("""INSERT OR REPLACE INTO valuation
        (symbol, date, pe_ttm, pb_mrq, total_mv, circ_mv,
         turnover_rate, pct_chg, amplitude)
        SELECT symbol, CAST(date AS DATE), pe_ttm, pb_mrq, total_mv, circ_mv,
               turnover_rate, pct_chg, amplitude
        FROM _val_df""")
    conn.unregister('_val_df')
    mirror_dataframe('valuation', df)
    return len(rows)


def main():
    print(f"=== Tencent Valuation Sync ===", flush=True)
    print(f"Target: {TARGET_STR}", flush=True)

    conn = get_connection()
    ensure_columns(conn)

    codes_all = [r[0] for r in conn.execute(
        "SELECT symbol FROM securities WHERE LENGTH(symbol)=6 AND symbol GLOB '[0-9]*'"
    ).fetchall()]

    existing_count = conn.execute(
        "SELECT COUNT(DISTINCT symbol) FROM valuation WHERE date = CAST(? AS DATE)",
        [TARGET_STR],
    ).fetchall()[0][0]
    print(f"Codes: {len(codes_all)}, existing: {existing_count}", flush=True)

    if existing_count >= len(codes_all) * 0.95:
        print("Already up to date, skip.", flush=True)
        conn.close()
        return

    t0 = time.time()
    total_new = 0
    total_fail = 0
    pending = []

    for i in range(0, len(codes_all), BATCH_SIZE):
        batch = codes_all[i:i + BATCH_SIZE]
        try:
            results = fetch_quotes(batch)
        except Exception as e:
            total_fail += len(batch)
            if total_fail <= 3 * BATCH_SIZE:
                print(f"  Batch {i//BATCH_SIZE+1}: ERROR {e}", flush=True)
            time.sleep(0.5)
            continue

        for code in batch:
            if code not in results:
                total_fail += 1
                continue
            pe_ttm, pb_mrq, total_mv, circ_mv, turnover, pct_chg, amplitude = results[code]
            pending.append((code, TARGET_STR, pe_ttm, pb_mrq, total_mv, circ_mv,
                            turnover, pct_chg, amplitude))

        if len(pending) >= 2000:
            total_new += _flush_rows(conn, pending)
            pending = []

        if (i + BATCH_SIZE) % 500 == 0 or (i + BATCH_SIZE) >= len(codes_all):
            elapsed = time.time() - t0
            progress = min(i + BATCH_SIZE, len(codes_all))
            print(f"  [{progress}/{len(codes_all)}] new={total_new} fail={total_fail} "
                  f"{progress/max(elapsed,1):.0f}/s {elapsed:.0f}s", flush=True)

        time.sleep(MIN_INTERVAL)

    total_new += _flush_rows(conn, pending)

    final_count = conn.execute(
        "SELECT COUNT(DISTINCT symbol) FROM valuation WHERE date = CAST(? AS DATE)",
        [TARGET_STR],
    ).fetchall()[0][0]
    elapsed = time.time() - t0
    print(f"DONE: {final_count} codes for {TARGET_STR} in {elapsed:.0f}s", flush=True)
    conn.close()

if __name__ == "__main__":
    main()