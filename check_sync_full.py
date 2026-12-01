"""check_sync_full.py — StockX 全量数据同步状态体检（CSV 层 + SQLite 层 + 检查点）

【01 模块定位】
  层归属：运维诊断工具（**纯打印**，不写任何数据）。
  上游依赖：`data/csv/` 各子目录、`data/db/stockx_v3.db`（SQLite）、
           `data/checkpoints/`、`data/sync_em_checkpoint.json`。
  下游引用：人工排障（同步跑完后判断「缺什么、该跑哪个脚本」）。

【02 作用与目的】
  一次打印六块信息，最后给出 `[Diagnosis]` 待办清单：
    1. `[CSV Files]`：K 线 / 估值 / 资金流 / 周线 四个目录的文件数；
    2. `[Missing]`：有 K 线但缺估值 / 缺资金流的只数（集合差）；
    3. `[Latest Dates]`：各目录抽样 20 个文件的最新日期区间（min ~ max）；
    4. `[PEG]`：PEG CSV 行数 / 是否缺失；
    5. `[SQLite Tables]`：所有表名 + 行数；
    6. `[Eastmoney Checkpoints]`：东财断点续传文件及任务数；
    7. `[Diagnosis]`：把上述差异翻译成「该跑哪个脚本」的结论。

  为什么用「抽样 20 个文件」取日期：
    5000 个 CSV 全读要几分钟；抽 20 个足以判断「最新日是否跟上」，
    代价是可接受的概率性结论（见 05 节）。

【03 输入 / 输出】
  输入：文件系统（目录 / 文件存在性）+ SQLite（只读）。
  输出：控制台（无日志文件、无落盘）。
  退出码：恒为 0（**无门禁语义**）。

【04 关键口径】
  - **`latest()` 取 `min` 与 `max` 两个日期**：`min` 反映「最落后」的标的，
    `max` 反映「最新日」，两者合起来才能看出「是否有标的落后」；
  - **`latest()` 只读 `nrows=3`**：取 `df["date"].iloc[-1]`（第 3 行），
    依赖 CSV **按日期升序**写出（`sync_to_v3` / CSV 层的既有约定）；
  - **`[Missing]` 用集合差 `kl_codes - val_codes`**：以 K 线为分母；
  - **诊断规则**：缺估值 → `sync_valuation_em.py`；缺资金流 → `sync_cap_latest.py`；
    `K线最新日 > 估值最新日` → 估值落后需补；无 PEG → `calc_peg_v3.py`。

【05 限制与已知缺陷】
  - **`except: pass` 遍布全文件**：读 CSV 失败 / 表 COUNT 失败 / JSON 解析失败
    全部静默吞掉，失败被渲染成 `N/A` 或 `ERR` —— 与「真的没有数据」不可区分。
  - **抽样 20 个文件的日期结论不可靠**：恰好抽到的 20 个都新，
    就会漏报「其余 4980 个里有落后的」。
  - **`nrows=3` + `iloc[-1]` 的隐含前提是升序**：若某 CSV 乱序，
    取到的不是最新日 —— **静默错误结论**。
  - **硬编码绝对路径**（`d:/Python/StockX/...`），且与 `stockx/db.py` 的
    常量重复定义（`DB_PATH` 双份，违反 PRM 20-10 / 20-40）。
  - **直接 `import sqlite3` 读 SQLite**：绕过 `stockx.db`（PRM 20-10）。
  - **`[Diagnosis]` 只做「有无」不做「多少」的量化**：无法判断严重程度。
  - **`f"SELECT COUNT(*) FROM [{t}]"` 字符串拼表名**：表名来自
    `sqlite_master`（可信），故无注入风险，但属坏习惯。
  - **无退出码语义**：有缺口也返回 0，无法接入自动化门禁。

【06 维护指引】
  - 若升级为门禁 → `issues` 非空时 `sys.exit(1)`，并接入 `sync_all.py` 汇总。
  - **必须**改用 `stockx.db` 的路径常量（去掉本地重复定义）。
  - 抽样数 `n=20` 若不够 → 提为 CLI 参数或改为「按 mtime 取最近 20 个」。
"""
from pathlib import Path
from datetime import date
import sqlite3, json, pandas as pd

CSV_DIR = Path("d:/Python/StockX/data/csv")
KLINE_DIR = CSV_DIR / "a_daily_kline"
VAL_DIR = CSV_DIR / "a_valuation"
CAP_DIR = CSV_DIR / "a_capital_flow"
WEEKLY_DIR = CSV_DIR / "a_weekly_kline"
DB_PATH = Path("d:/Python/StockX/data/db/stockx_v3.db")
PEG_FILE = CSV_DIR / "a_peg_valuation.csv"
CK_DIR = Path("d:/Python/StockX/data/checkpoints")
EM_CP = Path("d:/Python/StockX/data/sync_em_checkpoint.json")
TODAY = date.today().isoformat()

def cnt(d):
    return len(list(d.glob("*.csv"))) if d.exists() else 0

def latest(d, n=20):
    if not d.exists(): return "N/A", "N/A"
    fns = list(d.glob("*.csv"))
    if not fns: return "N/A", "N/A"
    dates = []
    for f in fns[:min(n, len(fns))]:
        try:
            df = pd.read_csv(f, encoding="utf-8-sig", nrows=3)
            if "date" in df.columns and len(df) > 0:
                dates.append(str(df["date"].iloc[-1]))
        except: pass
    return (min(dates) if dates else "N/A", max(dates) if dates else "N/A")

print("=" * 70)
print(f"StockX Sync Status Check - {TODAY}")
print("=" * 70)

n_kl = cnt(KLINE_DIR); n_val = cnt(VAL_DIR); n_cap = cnt(CAP_DIR); n_wk = cnt(WEEKLY_DIR)
print(f"\n[CSV Files]")
print(f"  K-line:      {n_kl:>6d}")
print(f"  Valuation:   {n_val:>6d}")
print(f"  Cap Flow:    {n_cap:>6d}")
print(f"  Weekly K:    {n_wk:>6d}")

kl_codes = set(f.stem for f in KLINE_DIR.glob("*.csv")) if KLINE_DIR.exists() else set()
val_codes = set(f.stem for f in VAL_DIR.glob("*.csv")) if VAL_DIR.exists() else set()
cap_codes = set(f.stem for f in CAP_DIR.glob("*.csv")) if CAP_DIR.exists() else set()
print(f"\n[Missing]")
print(f"  No valuation: {len(kl_codes - val_codes)}")
print(f"  No cap flow:  {len(kl_codes - cap_codes)}")

kl_o, kl_n = latest(KLINE_DIR); vl_o, vl_n = latest(VAL_DIR)
cp_o, cp_n = latest(CAP_DIR); wk_o, wk_n = latest(WEEKLY_DIR)
print(f"\n[Latest Dates]")
print(f"  K-line:     {kl_o} ~ {kl_n}")
print(f"  Valuation:  {vl_o} ~ {vl_n}")
print(f"  Cap Flow:   {cp_o} ~ {cp_n}")
print(f"  Weekly:     {wk_o} ~ {wk_n}")

if PEG_FILE.exists():
    print(f"\n[PEG] {len(pd.read_csv(PEG_FILE, dtype={'code': str}))} rows")
else:
    print(f"\n[PEG] Missing!")

if DB_PATH.exists():
    conn = sqlite3.connect(str(DB_PATH))
    tables = sorted(r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"))
    print(f"\n[SQLite Tables] ({len(tables)} tables)")
    for t in tables:
        try:
            c = conn.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
            print(f"  {t:<25s} {c:>10,d}")
        except: print(f"  {t:<25s} {'ERR':>10s}")
    conn.close()
else:
    print("\n[SQLite] No DB found!")

if CK_DIR.exists():
    cks = sorted(CK_DIR.glob("*.json"))
    print(f"\n[Eastmoney Checkpoints] ({len(cks)} files)")
    for ck in cks:
        try:
            d = json.load(open(ck))
            print(f"  {ck.name}  tasks={len(d)}")
        except: print(f"  {ck.name}")

if EM_CP.exists():
    cp = json.load(open(EM_CP))
    print(f"\n[sync_all_eastmoney.py CP] done={cp.get('done_tasks', [])}")

print(f"\n{'=' * 70}")
print("[Diagnosis]")
issues = []
mv = kl_codes - val_codes; mc = kl_codes - cap_codes
if mv: issues.append(f"Missing valuation: {len(mv)} stocks -> sync_valuation_em.py")
if mc: issues.append(f"Missing cap flow: {len(mc)} stocks -> sync_cap_latest.py")
if kl_n > vl_n: issues.append(
    f"K-line({kl_n}) newer than val({vl_n}) -> sync_valuation_em.py")
if not PEG_FILE.exists(): issues.append("No PEG data -> calc_peg_v3.py")
if issues:
    for i, s in enumerate(issues, 1): print(f"  {i}. {s}")
else:
    print("  All clear! No gaps detected.")
print(f"\n[Recommended Run Order]")
print(f"  1. python sync_kline_v2.py")
print(f"  2. python sync_valuation_em.py")
print(f"  3. python sync_cap_latest.py")
print(f"  4. python calc_peg_v3.py")
print(f"  5. python scripts/_sync_em_single.py")
print(f"  6. python stock_recommend_v2.py")