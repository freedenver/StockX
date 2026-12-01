"""sync_kline_tx.py — 腾讯 API 日 K 线增量同步（CSV 层，前复权口径）

【01 模块定位】
  层归属：M1 数据层的 **CSV 层日 K 增量抓取**脚本（只写
           `data/csv/a_daily_kline/{code}.csv`，不入库）。
  上游依赖：腾讯日线接口 `fqkline/get`（**三域名**轮转）。
  下游引用：`sync_to_v3.py`（CSV → `bars_1d`）、全部技术因子
           （均线/动量/量比/换手均值都建立在 `bars_1d` 上）。

【02 作用与目的】
  按「CSV 末行日期 → 目标日」的缺口增量抓取日 K，**前复权口径**，
  与 CSV / DuckDB 存量保持一致（**混用不复权会污染均线与动量因子**）。

  五项设计要点：
    1. **跳过北交所**（`is_bse`）：腾讯不支持 `bj` 前缀，请求必然失败；
    2. **单只 socket 超时 5 秒**（`socket.setdefaulttimeout(5)` 全局设置）；
    3. **快速读 CSV 末行日期**（`get_csv_last_date_fast`）：
       从文件尾 `seek(-512)` 读最后 512 字节正则匹配日期，
       **不解析整个 CSV**（5700 只 × 数千行，全解析会慢一个数量级）；
    4. **三域名故障转移**：`ifzq.gtimg.cn` / `proxy.finance.qq.com` /
       `web.ifzq.gtimg.cn`，腾讯对高频请求返回 **501 人机校验页**，
       命中即把该域名**冷却 60 秒**（`_HOST_COOLDOWN`）并轮转到下一个；
    5. **`--refetch` 重抓当日**：先 `strip_date_from_csv` 删除 CSV 中该日行，
       再重新抓取（用于修正当日错值）。

  **v5.5.13 三层写入架构（拉取 / 暂存 / 提交分离）**：
    ```
    DuckDB bars_1d  ──权威起点──┐
    pending/*.csv   ──已下载未提交──┤→ 起点 = MAX(三者)
    永久 CSV 末行    ──兜底─────┘
                                    ↓
                          fetch（只补起点之后）
                                    ↓
                   写 data/pending_kline/{code}_{时间戳}.pending.csv
                                    ↓
              合并该 code 全部 pending → 一次落 永久CSV + DuckDB → 删 pending
    ```
    目的：**中断不丢已下载数据**。原实现 fetch 完直接追加永久 CSV，
    中断会把已拉到的整天数据连同进度一起丢掉；现在中断只留下 pending 文件，
    下次运行的起点自动包含 pending 末行，已拉部分不再重复请求。

【03 输入 / 输出】
  CLI：`python sync_kline_tx.py [YYYY-MM-DD] [--refetch] [--workers N] [--strict]`
  输入：`securities`（标的清单）、`bars_1d`（**权威起点**）、
       `data/pending_kline/*.pending.csv`（上轮中断遗留）。
  输出：`data/csv/a_daily_kline/{code}.csv`（**提交后**追加行）
       + DuckDB `bars_1d`（同批 UPSERT，`ON CONFLICT DO UPDATE` 只补不清）
       + 日志 `data/kline_sync_tx_v2.txt`（追加）。
       + **缺口清单** `data/kline_gap_{YYYY-MM-DD}.txt`（v5.5.11，仅在有缺口时生成）
  中间态：`data/pending_kline/{code}_{YYYYmmdd_HHMMSS}.pending.csv`
       —— 提交成功后删除；中断时保留，供下轮续跑（文件自带时间戳便于判新旧）。
  退出码：`0` 正常完成 / **`2` 存在缺口且传了 `--strict`**（v5.5.11）。

【04 关键口径】
  - **`LATEST_DATE` 在导入期解析**（`_resolve_target(sys.argv)`）：
    无参时取「昨天且跳过周末」→ **T-1 工作日**，**不查交易日历**
    （节假日会指向非交易日，抓不到数据 → 每只都空跑）；
  - **`tx_code`**：`6/9→sh`、`0/2/3→sz`、**其余默认 `sh`**
    （北交所已在 `is_bse` 前置过滤，故默认分支主要兜底异常代码）；
  - **`is_bse`**：首位 `4`/`8` 或前两位 `92` → 北交所，跳过；
  - **`500` 是接口单次返回上限**（URL 里 `...,500,qfq`）：
    首建 CSV 时最多拿 500 根（约 2 年），**更早历史需 `backfill_kline_history.py` 补**；
  - **`qfqday` 优先于 `day`**：`qfq` 参数下腾讯返回键名为 `qfqday`，
    取不到时回退 `day`（接口版本差异兼容）；
  - **`bars` 为空时的二次兜底**：取 `data` 下第一个 key 的 `qfqday`/`day`
    —— 腾讯偶尔把返回键名换成别的代码（如带市场前缀），此处兼容；
  - **`get_csv_last_date_fast` 只读尾部 512 字节**：单行长度约 60~100 字节，
    512 字节可覆盖最后 5~8 行，足以定位最后一条日期；
  - **`--refetch` 的 `strip_date_from_csv`**：删除该日旧行后重抓，
    避免「追加」造成同日两行（CSV 无主键约束，重复行不会被自动去重）；
  - **`BATCH_LOG = 200`**：每 200 只打一次进度（避免刷屏）。
  - **⚠️ 起点判定 = MAX(DuckDB 末行, pending 末行, CSV 末行兜底)**（v5.5.13）：
    - DuckDB `bars_1d` 的 `MAX(date)` 是**权威来源**（用户口径），
      由 `get_db_last_dates()` 一次 `GROUP BY` 批量查出（5,300 只逐只查要 5,300 次往返）；
    - pending 文件的末行代表「上一轮已下载但未提交」的增量，必须计入，否则重拉；
    - 永久 CSV 末行**只在 DB 与 pending 都查不到该股时**才用 —— CSV 是派生副本，
      末行可能滞后（例如 DB 已由 `sync_kline_qt.py` 补齐而 CSV 未追）。
  - **⚠️ pending 文件命名 `{code}_{YYYYmmdd_HHMMSS}.pending.csv`**：
    时间戳既供人工判断新旧，也用于**续跑排序**（按文件名排序而非 mtime ——
    文件被复制/恢复时 mtime 会变，文件名里的时间是「哪一轮拉的」的真实记录）。
  - **多 pending 文件合并规则**：按时间戳升序读，**同一日期后读（较新文件）覆盖先读**。
    同一 code 若连续几轮都在提交前中断，会累积多个 pending，合并后一次性提交，
    提交成功后**该 code 的全部 pending 一并删除**。
  - **提交顺序必须是 CSV 先、DuckDB 后**：CSV 是原始层、DB 是派生层；
    若先写 DB 再崩在写 CSV 之前，DB 有数据而 CSV 没有，且起点只看 DB →
    CSV 永远补不回来。反之 DB 写失败可随时重跑 `sync_to_v3` 补齐。
  - **⚠️ DuckDB 写入用 `ON CONFLICT DO UPDATE`，禁止用 `INSERT OR REPLACE`**：
    REPLACE 会删行再插，未提供的列变 NULL。本脚本 CSV 里 `amount` / `turn`
    恒为空（tx 接口不给），用 REPLACE 会把 `sync_kline_qt.py` 与
    `repair_bars_gap` 补进的 `amount` / `turnover_rate` **整列刷空**。
    正确写法：`amount = COALESCE(bars_1d.amount, excluded.amount)`（只补不清）。
  - **DuckDB 写连接由 `_COMMIT_LOCK` 串行化**：同进程内多线程各自开连接写同一库
    会互相锁库；每次提交用短连接，用完即关，不长期持有写句柄。
  - **⚠️ 两种 skip 严格区分（v5.5.11 新增，重要）**：原实现把下列两种情况
    都返回 `skip`，导致**腾讯 CDN 缓存落后被误报成「已最新」**——实测 473 只票
    停在上一交易日，而二次重跑报 `ok=0 / skip=5,218`，看起来全部最新，
    须用新浪日 K 交叉验证才能发现缺口：
      - `skip_already`：`last_date >= LATEST_DATE`，**真·已最新**；
      - `skip_no_data`：请求成功但 `new_bars` 为空，**源端没给目标日**
        （CDN 落后 / 停牌 / 非交易日）。
    `skip_no_data` 会汇总成缺口清单 `data/kline_gap_{date}.txt` 并打印醒目告警，
    交由 `sync_kline_qt.py`（报价快照域 `qt.gtimg.cn`，与 K 线域不同源、
    不受同一 CDN 影响）补齐。
  - **`--strict`**：缺口数 > 0 时以退出码 `2` 终止，供外部调度器感知；
    默认不传（返回 0），以免阻断 `sync_all.py` 后续的「K线缺口补齐」步骤。
  - **⚠️ CSV 行尾是混合的（存量事实，勿"修复"）**：历史导入（baostock / 通达信）
    写的行用 `\n`，本脚本追加的行用 `\r\n`（`csv.DictWriter` 默认）。
    `csv.reader` 与 `get_csv_last_date_fast` 的正则对两者都兼容，
    **不要**为了统一行尾去整文件重写 —— 那会把浮点格式与 BOM 一起改动，
    且 5,300 个文件的重写窗口足以让 `sync_to_v3` 读到半截文件。
  - **⚠️ CSV 写入必须原子（v5.5.12 修复）**：`append_csv` 不再 `open('a')` 直写，
    改为「原文 + 新行 → 写 `<code>.csv.tmp` → `fsync` → `os.replace`」：
      - **半行自愈**：原文不以换行结尾时，丢弃最后一个 `\n` 之后的残片
        （该日会由下次增量重抓），避免残行被拼到新行前面；
      - **原文按字节拼接**：不解码不重编码，BOM 与浮点格式零漂移；
      - **中断安全**：`os.replace` 同分区原子替换，任何时刻文件要么是旧内容
        要么是完整新内容，**不存在半截中间态**；异常只污染 `.tmp`（`finally` 清理）。
    代价：每次追加需读+写整个 CSV（单只 150~200 KB，5,300 只约 0.9 GB 读写，
    SSD 约 1~2 秒）。这是「中断不毁数据」的必要成本，**不得为提速改回 `open('a')`**。

【05 限制与已知缺陷】
  - **`log()` 的裸 `except: pass`**：日志写失败静默吞掉（排障时可能缺记录）；
  - **`LATEST_DATE` / `REFETCH` 在导入期求值**：作为库 import 时会意外解析 `sys.argv`；
  - **目标日为「T-1 工作日」而非「最近交易日」**：节假日空跑且不报错
    （与 PRM 20-30「90 日回退」口径不一致）；
  - **`tx_code` 对 `9` 开头返回 `sh`**：`9xxxxx` 是北交所（沪市 B 股也是 9 开头），
    但 `is_bse` 只判首位 `4`/`8` 与 `92`，**`90xxxx` 沪 B 股会被当 A 股抓**
    （抓不到 → 静默空跑）；
  - **`except Exception: continue`（`fetch_tx_kline` 内）**：解析异常静默跳过，
    单只失败无法与「无新数据」区分；
  - **`socket.setdefaulttimeout(5)` 是全局副作用**：影响进程内**所有** socket，
    包括其他并发模块（本脚本为独立进程运行，风险有限但应显式传 timeout）；
  - **`BASE` 路径硬编码**（违反 PRM 20-10）；
  - **整体读写的 I/O 成本**：原子追加需整文件读+写（见 04 节），
    全市场约 0.9 GB；单只大文件（>5 MB 的长历史股）耗时更明显；
  - **多进程写同一 code 会丢更新**：原子替换解决「半行」，但两个进程同时
    读旧文件再叠加时，后 `os.replace` 者会覆盖前者（当前按代码分派，
    单进程内不存在该竞争；**禁止**对同一 code 并发跑两个进程）；
  - **v5.5.13 新增限制**：
    - **pending 目录不参与版本控制之外的清理**：`data/pending_kline/` 是断点续传的
      唯一凭据，**不得**在任务间隙当作临时垃圾删掉 —— 删了等于丢弃已下载数据；
    - **pending 只对本脚本可见**：`sync_kline_qt.py` / `sync_to_v3` 都不读 pending，
      若在 pending 未提交时跑 `sync_to_v3`，DB 会缺这部分数据（但下轮提交后会补齐）；
    - **提交非事务**：CSV 与 DuckDB 是两个独立写入，中间崩溃会重跑（幂等，
      UPSERT + 原子追加保证不产生重复行），但**不是原子的**；
    - **pending 残留无自动过期**：长期失败（如退市股）会一直累积 pending，
      需人工排查后删；数量异常时看 `data/kline_sync_tx_v2.txt` 的 `PENDING LEFT`；
    - **单只 pending 提交时需读+写整个永久 CSV**，与 04 节的 I/O 成本叠加，
      首次补大批历史时更明显。
  - **无行数/连续性校验**：追加后不核对「新行数 == 应有交易日数」，
    缺一天与抓取失败不可区分；
  - **三域名冷却表为进程级**：多进程并行时各自维护，**共享冷却状态不可跨进程**。

【06 维护指引】
  - **必修**：`is_bse` 增加 `90xxxx`（沪 B）判定，或改为按 `securities.market` 过滤。
  - **必修**：`LATEST_DATE` 默认值改「最近交易日」（取 `bars_1d` 的 `MAX(date)`）。
  - **必修**：`BASE` 改取 `m1_data.config` 常量；`log` 的裸 except 至少记一行 stderr。
  - **v5.5.13 断点续传**：分层为「fetch → pending 暂存 → 合并提交 → 删 pending」，
    起点恒取 `MAX(DB末行, pending末行, CSV末行兜底)`。
    改动相关逻辑时必须守住三条不变量（回归门禁见
    `tests/test_sync_pipeline_guards.py::TestKlineTxPendingLayer`）：
      ① DuckDB 写入**只能**用 `ON CONFLICT DO UPDATE` + `COALESCE`，不得改回 `INSERT OR REPLACE`；
      ② 提交顺序**必须** CSV 先、DB 后；
      ③ pending **只在 CSV 与 DB 都写成功后**才删。
  - **新增 pending 相关逻辑时**：文件名必须保持 `{code}_{YYYYmmdd_HHMMSS}.pending.csv`
    格式（`_PENDING_RE` 依赖它解析排序键），否则续跑会漏掉该文件。
  - **已修（v5.5.12）**：`append_csv` 改为 `.tmp` + `os.replace` 原子替换；
    回归门禁见 `tests/test_sync_pipeline_guards.py::TestKlineTxAtomicCsv`，
    **不得改回 `open('a')`**（该断言会直接失败）。
  - 本脚本与 `sync_kline_v2.py` / `sync_kline_tdx.py` 是**同层三套取数源**，
    改动口径时必须同步检查三者（见 `docs/data_pipeline.md`）。
"""
import csv, io, json, os, re, ssl, socket, sys, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta, datetime
from pathlib import Path

# ---- v5.6.3 控制台编码兜底（修复 v5.6.2 暴露的流水线中断）----
# Windows 下 stdout 被**重定向**（后台 run / 日志落盘 / `sync_all.py` 起子进程）时，
# Python 取 ANSI 代码页（GBK / cp936），本文件第 880 行打印 "⚠" 会抛
# UnicodeEncodeError。该异常发生在「打印缺口告警」阶段 —— 此时 K 线已提交入库，
# 却让 `sync_all.py` 判定本步失败并中断后续 9 步（fail-closed 设计），
# 表现为「数据只写了一半、流水线报失败」，极难定位。
# 处置：与 `sync_cb_bond.py` / `sync_lhb_detail.py` 同款写法，强制 UTF-8；
# errors="replace" 保证任何编不了的字符降级为 "?"，打印永不中断取数。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

socket.setdefaulttimeout(5)

BASE = Path(r'd:\Python\StockX')
CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
LOG_PATH = BASE / 'data' / 'kline_sync_tx_v2.txt'

# v5.5.13 新增：未落盘的临时 K 线暂存区。
# 命名 `<code>_<YYYYmmdd_HHMMSS>.pending.csv` —— 时间戳便于判新旧、排续跑顺序；
# 同名多次中断会累积多个文件，commit 时全部合并后一并删除。
PENDING_DIR = BASE / 'data' / 'pending_kline'

# CSV / DuckDB 共用的列序（`bars_1d` 的前 10 列与之对齐，见 stockx/m1_data/schemas.py）
FNAMES = ["code", "date", "open", "high", "low", "close", "volume", "amount",
          "turn", "pe_ttm", "pb_mrq", "ps_ttm", "pct_chg"]

def _resolve_target(argv) -> date:
    """解析目标日期：显式传入 YYYY-MM-DD 时以其为准，否则取最近一个工作日（T-1）。"""
    if len(argv) > 1:
        return datetime.strptime(argv[1], "%Y-%m-%d").date()
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


LATEST_DATE = _resolve_target(sys.argv).strftime("%Y-%m-%d")
REFETCH = "--refetch" in sys.argv
STRICT = "--strict" in sys.argv   # 存在缺口时以退出码 2 终止（v5.5.11）

API_HOSTS = (
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx},day,{s},{e},500,qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param={tx},day,{s},{e},500,qfq",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx},day,{s},{e},500,qfq",
)
SSL_CTX = ssl.create_default_context()
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
BATCH_LOG = 200

_HOST_COOLDOWN: dict[str, float] = {}
_HOST_LOCK = threading.Lock()


def _available_hosts() -> list:
    """返回当前未处于冷却期的可用域名（被 501 人机校验封禁的域名临时剔除）。"""
    now = time.time()
    with _HOST_LOCK:
        return [h for h in API_HOSTS if _HOST_COOLDOWN.get(h, 0.0) < now]


def _mark_host_blocked(tpl: str, seconds: int = 60) -> None:
    with _HOST_LOCK:
        _HOST_COOLDOWN[tpl] = time.time() + seconds

def log(msg):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
    except:
        pass

def tx_code(code: str) -> str:
    if code[0] in "69": return f"sh{code}"
    if code[0] in "023": return f"sz{code}"
    if code[0] == "3": return f"sz{code}"   # 300xxx / 301xxx 创业板
    return f"sh{code}"  # default fallback

def is_bse(code: str) -> bool:
    """BSE codes: 43/83/87/88xxxx 及 92xxxx。Tencent 不支持 bj 前缀。"""
    return code[0] in "48" or code[:2] == "92"

def fetch_tx_kline(tx_code: str, start: str, end: str, retries: int = 3) -> list:
    """多源降级拉取日K（前复权）。

    - 按域名轮转请求，单个域名返回 501（腾讯人机校验）时进入 60s 冷却
    - 全部域名冷却时短暂等待后重试，避免"整轮空跑"
    """
    for attempt in range(retries):
        hosts = _available_hosts()
        if not hosts:
            time.sleep(5)
            continue
        for tpl in hosts:
            url = tpl.format(tx=tx_code, s=start, e=end)
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, context=SSL_CTX, timeout=6) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                code_data = data.get("data", {}).get(tx_code, {})
                bars = code_data.get("qfqday", []) or code_data.get("day", [])
                if not bars and data.get("data"):
                    first_key = list(data["data"].keys())[0]
                    bars = data["data"][first_key].get("qfqday", []) or data["data"][first_key].get("day", [])
                if bars:
                    return bars
            except urllib.error.HTTPError as e:
                if e.code in (403, 501, 429):
                    _mark_host_blocked(tpl, 60)
                continue
            except Exception:
                continue
        time.sleep(0.3 * (attempt + 1))
    return []

def get_csv_last_date_fast(code: str) -> str:
    csv_path = CSV_DIR / f"{code}.csv"
    if not csv_path.exists():
        return ""
    try:
        with open(csv_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size < 10: return ""
            f.seek(max(0, size - 512))
            tail = f.read().decode("utf-8-sig", errors="ignore")
            lines = tail.strip().split("\n")
            if not lines: return ""
            last_line = lines[-1]
            parts = last_line.split(",")
            for i in range(min(2, len(parts))):
                v = parts[i].strip()
                if re.match(r"\d{4}-\d{2}-\d{2}$", v):
                    return v
        return ""
    except:
        return ""

def _serialize_rows(rows: list, fnames: list) -> bytes:
    """把行序列化成 CSV 字节（不含表头；行分隔符与存量一致，为 `\\r\\n`）。"""
    buf = io.StringIO(newline="")
    csv.DictWriter(buf, fieldnames=fnames).writerows(rows)
    return buf.getvalue().encode("utf-8")


def _atomic_append_csv(csv_path: Path, rows: list, fnames: list) -> int:
    """原子追加 CSV：原文 + 新行 → 写 `.tmp` → `os.replace`（v5.5.12）。

    【为什么必须原子】原实现 `open(path, 'a')` 直写，进程被中断（Ctrl-C /
    线程池超时 / 断电）会在文件尾留下**半行**：下一次 `get_csv_last_date_fast`
    的正则匹配不到日期会返回 `""`，于是该股被当成「CSV 为空」而**重新拉 500 根
    历史**，或者半行被 `sync_to_v3` 解析成缺列记录 —— 两种都不可逆。

    【实现要点】
      1. **原文按字节拼接**：不重新解码/编码，避免中文 BOM 与浮点格式漂移；
      2. **半行自愈**：若原文不以换行结尾（上次崩在中途），定位最后一个
         `\\n` 并丢弃其后的残片 —— 该日数据会由下一次增量重新抓取；
      3. **`fsync` 后 `os.replace`**：`os.replace` 在同一分区上是原子替换，
         任何时刻文件要么是旧内容、要么是完整新内容，不存在「半截」中间态；
      4. **失败只污染 `.tmp`**：`finally` 清理残留，原文件保持完整。

    【代价】每次追加需读+写整个 CSV（单只约 150~200 KB，5,300 只合计
    约 0.9 GB 读写），SSD 上约 1~2 秒；换来的是「中断不毁数据」。
    """
    payload = _serialize_rows(rows, fnames)
    orig = csv_path.read_bytes() if csv_path.exists() else b""

    if orig:
        if not orig.endswith(b"\n"):
            cut = orig.rfind(b"\n")          # 丢弃上次中断留下的残行
            orig = orig[: cut + 1] if cut >= 0 else b""
        head = orig
    else:
        head = ("\ufeff" + ",".join(fnames) + "\r\n").encode("utf-8")

    tmp = csv_path.with_name(csv_path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(head)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())             # 落盘后再替换，防「替换成功但内容未持久」
        os.replace(tmp, csv_path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return len(rows)


def _bars_to_rows(new_bars: list, prev_close: float = None) -> list[dict]:
    """把腾讯 K 线元组转成 CSV 行字典（字段与 `FNAMES` 一致）。

    `prev_close` 传入上一交易日收盘价，用于正确计算首日 `pct_chg`；
    缺省时退化为「(收-开)/开」，精度略差但不会留空。

    注意：返回行的 `code` 字段为 `None`，由调用方填（`append_csv` 填数字串，
    `process_one` 也填原始 `code`，两者必须一致 —— pending 续跑时按 code 分文件）。
    """
    rows = []
    for bar in new_bars:
        if len(bar) < 6:
            continue
        d = bar[0]
        o = _sf(bar[1]); c = _sf(bar[2]); h = _sf(bar[3]); l = _sf(bar[4])
        v_lots = _sf(bar[5])
        v_shares = int(v_lots * 100) if v_lots else 0
        pct = None
        if prev_close and prev_close > 0 and c:
            pct = round((c - prev_close) / prev_close * 100, 4)
        elif h and l and l > 0 and o and o > 0:
            pct = round((c - o) / o * 100, 4)
        rows.append({
            "code": None, "date": d,
            "open": _fmt(o), "high": _fmt(h), "low": _fmt(l),
            "close": _fmt(c), "volume": str(v_shares) if v_shares else "",
            "amount": "", "turn": "",
            "pe_ttm": "", "pb_mrq": "", "ps_ttm": "",
            "pct_chg": _fmt(pct),
        })
        prev_close = c
    return rows


def append_csv(code: str, new_bars: list, prev_close: float = None):
    """追加新K线到 CSV（兼容旧调用方；新代码请用 `commit_pending`）。

    写入走 `_atomic_append_csv`（`.tmp` + `os.replace`），中断不会留下半行。
    """
    csv_path = CSV_DIR / f"{code}.csv"
    if not new_bars:
        return 0

    code_int = int(code) if code.isdigit() else code
    rows = _bars_to_rows(new_bars, prev_close)
    if not rows:
        return 0
    for r in rows:
        r["code"] = str(code_int)

    return _atomic_append_csv(csv_path, rows, FNAMES)


# ============================================================================
# v5.5.13 断点续传：pending 临时层 + DuckDB 权威起点 + 一次性落盘
# ============================================================================
#
# 【为什么要这一层】
#   原实现把「拉取」与「落盘」合在一步（fetch → 直接追加永久 CSV），产生两个问题：
#     1. 起点来自永久 CSV 的末行 —— 一旦 CSV 末行是半行或滞后，起点就错，
#        且无法知道「上一轮到底拉到哪」；
#     2. 中断时已拉到的若干日数据全部丢失（要么写了一半、要么还没写）。
#   新分层：**先暂存、后提交**
#     fetch → 写 `<code>_<时间戳>.pending.csv` → 确认完整 → 合并落永久 CSV + 写 DuckDB
#     → 删除该 code 的全部 pending 文件。
#   中断只会留下 pending 文件，下次运行从「DB 起点 ∪ pending 末行」继续，
#   已拉到的部分不再重复请求。
#
# 【起点判定优先级】
#   起点 = MAX(DuckDB bars_1d 的 MAX(date), 该 code 所有 pending 文件的最大 date)
#   —— DuckDB 是权威（用户口径），pending 是「已下载但未提交」的增量。
#   二者取大，保证既不重复拉取，也不漏掉 pending 里已抓到的数据。

_COMMIT_LOCK = threading.Lock()      # DuckDB 写连接串行化（同进程多线程会互相锁库）
_PENDING_RE = re.compile(r"^(\d{6})_(\d{8})_(\d{6})\.pending\.csv$")


def _pending_paths(code: str) -> list[Path]:
    """列出该 code 的全部 pending 文件，按**时间戳**升序（旧 → 新）。

    按文件名里的 `YYYYmmdd_HHMMSS` 排序而非 mtime：文件被复制/恢复时 mtime 会变，
    文件名里的时间戳才是「哪一轮拉的」的真实记录。
    """
    if not PENDING_DIR.exists():
        return []
    out = []
    for p in PENDING_DIR.glob(f"{code}_*.pending.csv"):
        m = _PENDING_RE.match(p.name)
        if m:
            out.append((m.group(2) + m.group(3), p))
    out.sort(key=lambda t: t[0])
    return [p for _, p in out]


def _read_pending_rows(path: Path) -> list[dict]:
    """读一个 pending 文件的数据行（跳过表头；坏行丢弃，不抛异常）。

    pending 文件是本脚本自己写的，理论上不会坏；但若写入过程中断电，
    末行可能是半行 —— 这里按「能解析出 code+date 才保留」过滤。
    """
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rd = csv.DictReader(f)
            rows = []
            for r in rd:
                if not r.get("code") or not r.get("date"):
                    continue
                d = (r["date"] or "").strip()
                if not re.match(r"\d{4}-\d{2}-\d{2}$", d):
                    continue
                rows.append({k: (r.get(k) or "") for k in FNAMES})
            return rows
    except Exception:
        return []


def _merge_pending(code: str) -> tuple[list[dict], str, list[Path]]:
    """合并该 code 的全部 pending 文件。

    Returns:
        (rows, last_date, paths)
        rows      —— 按日期去重并升序排列；**同一日期以较新文件为准**（后写覆盖先写）
        last_date —— 合并后的最大日期（无 pending 时为 ""）
        paths     —— 已合并的文件清单，供提交成功后删除

    多文件场景：同一 code 连续几轮都在 commit 前中断，就会累积多个 pending 文件。
    按时间戳升序读、后读覆盖先读，保证「后一轮拉到的修正值」优先。
    """
    paths = _pending_paths(code)
    if not paths:
        return [], "", []

    by_date: dict[str, dict] = {}
    for p in paths:
        for r in _read_pending_rows(p):
            by_date[r["date"]] = r          # 后读（较新文件）覆盖先读

    rows = [by_date[d] for d in sorted(by_date)]
    return rows, (rows[-1]["date"] if rows else ""), paths


def _write_pending(code: str, rows: list[dict]) -> Path:
    """把本次拉到的行写入新的 pending 文件，返回路径。

    文件名带 `YYYYmmdd_HHMMSS` 时间戳：便于人工判断新旧、也用于续跑排序。
    写入同样走 `.tmp` + `os.replace`，避免 pending 自己留下半行。
    """
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = PENDING_DIR / f"{code}_{stamp}.pending.csv"

    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=FNAMES)
    w.writeheader()
    w.writerows(rows)
    payload = ("\ufeff" + buf.getvalue()).encode("utf-8")

    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def _cleanup_pending(paths: list[Path]) -> int:
    """删除已成功提交的 pending 文件，返回实际删除数。"""
    n = 0
    for p in paths:
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def _upsert_bars_db(code: str, rows: list[dict]) -> int:
    """把行 UPSERT 进 DuckDB `bars_1d`，返回写入行数。

    【为什么用 ON CONFLICT DO UPDATE 而不是 INSERT OR REPLACE】
      `INSERT OR REPLACE` 会**删行再插**，未提供的列直接变 NULL。本脚本的 CSV 里
      `amount` / `turn` 恒为空（tx 接口不给），若用 REPLACE，会把
      `sync_kline_qt.py` 与 `repair_bars_gap` 补进来的 `amount` /
      `turnover_rate` **整列刷空** —— 与 `sync_to_v3` 那个坑同源（见 sync_all.py 04 节）。
      改用 `DO UPDATE SET ... amount = COALESCE(bars_1d.amount, excluded.amount)`：
      旧值非空则保留，旧值为空才用新值填，天然「只补不清」。

    【并发】同一进程内多个线程写 DuckDB 会互相锁库，故由 `_COMMIT_LOCK` 串行化；
    每次 commit 用短连接、用完即关，不长期持有写句柄。
    """
    if not rows:
        return 0

    payload = [
        (
            code, r["date"],
            _sf(r.get("open")), _sf(r.get("high")), _sf(r.get("low")),
            _sf(r.get("close")), _sf(r.get("volume")),
            _sf(r.get("amount")), _sf(r.get("turn")), _sf(r.get("pct_chg")),
        )
        for r in rows
    ]

    sql = """
        INSERT INTO bars_1d (symbol, date, open, high, low, close,
                             volume, amount, turnover_rate, pct_chg)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (symbol, date) DO UPDATE SET
            open          = excluded.open,
            high          = excluded.high,
            low           = excluded.low,
            close         = excluded.close,
            volume        = excluded.volume,
            pct_chg       = excluded.pct_chg,
            amount        = COALESCE(bars_1d.amount, excluded.amount),
            turnover_rate = COALESCE(bars_1d.turnover_rate, excluded.turnover_rate)
    """
    sys.path.insert(0, str(BASE))
    from stockx.db import get_connection

    with _COMMIT_LOCK:
        conn = get_connection()
        try:
            conn.executemany(sql, payload)
        finally:
            conn.close()
    return len(payload)


def commit_pending(code: str, rows: list[dict], paths: list[Path]) -> tuple[int, int]:
    """一次性提交：合并后的行 → 永久 CSV（原子）→ DuckDB（UPSERT）→ 删 pending。

    Returns:
        (n_csv, n_db)；`n_csv == 0` 表示无新行、未做任何写入。

    顺序刻意是 **CSV 先、DB 后**：
      1. CSV 是原始数据层，DB 是派生层 —— 先固化原始层，DB 写失败可重跑 `sync_to_v3` 补；
      2. 若先写 DB 再写 CSV 时崩溃，DB 有数据但 CSV 没有，下次续跑会从 DB 起点重新判断，
         CSV 永远补不回来（因为起点只看 DB 与 pending，而 pending 已被删）；
      3. pending 只在两者都成功后才删 —— 任一失败则保留，下次重试自动幂等。

    【CSV 去重（v5.5.13）】只追加 `date > 永久CSV末行` 的行。原因：若崩在
    「DB 已写、pending 未删」之间，下次运行 `pend_last >= LATEST_DATE` 会**再提交一次**，
    若无此过滤，CSV 会重复追加同一日期（CSV 无主键，重复行不会被自动去重）。
    DB 侧不受影响 —— UPSERT 天然幂等，故 DB 仍按全量 rows 写，保证缺列能被补齐。
    """
    if not rows:
        return 0, 0

    csv_path = CSV_DIR / f"{code}.csv"
    csv_last = get_csv_last_date_fast(code)
    fresh = [r for r in rows if not csv_last or r["date"] > csv_last]

    n_csv = _atomic_append_csv(csv_path, fresh, FNAMES) if fresh else 0
    n_db = _upsert_bars_db(code, rows)
    _cleanup_pending(paths)
    return n_csv, n_db


def get_db_last_dates(codes: list[str]) -> dict[str, str]:
    """批量取各标的在 DuckDB `bars_1d` 中的最新日期，返回 {symbol: 'YYYY-MM-DD'}。

    一次 GROUP BY 查完（而非逐只查）：5,300 只逐只查需 5,300 次往返，
    批量查 1 次即可，差两个数量级。查不到（新上市/未入库）的不出现在结果里。

    **这是「追加起点」的权威来源**（用户口径），永久 CSV 的末行只作为兜底参考。
    """
    if not codes:
        return {}
    sys.path.insert(0, str(BASE))
    from stockx.db import get_connection

    out: dict[str, str] = {}
    with _COMMIT_LOCK:                       # 与写连接互斥，避免读时被 DDL/DML 阻塞
        conn = get_connection(read_only=True)
        try:
            rows = conn.execute(
                "SELECT symbol, MAX(date) FROM bars_1d WHERE symbol IN "
                f"({','.join('?' * len(codes))}) GROUP BY symbol", codes
            ).fetchall()
        finally:
            conn.close()
    for sym, d in rows:
        if d is not None:
            out[str(sym)] = str(d)
    return out



def _fmt(v):
    if v is None: return ""
    if isinstance(v, float) and v == int(v): return str(int(v))
    return str(v)

def _sf(x):
    if x is None or x == "" or x == "-": return None
    try: return float(x)
    except: return None

def _resolve_workers(argv) -> int:
    """解析并发数：python sync_kline_tx.py <date> [workers]，默认 8。"""
    for i, a in enumerate(argv):
        if a == "--workers" and i + 1 < len(argv):
            try: return max(1, int(argv[i + 1]))
            except ValueError: pass
    if len(argv) > 2 and argv[2].isdigit():
        return max(1, int(argv[2]))
    return 8


def strip_date_from_csv(code: str, d: str) -> str:
    """删除CSV中指定日期的行（用于重抓当日数据），返回删除后的最后日期。"""
    csv_path = CSV_DIR / f"{code}.csv"
    if not csv_path.exists():
        return ""
    try:
        lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
        kept = [ln for ln in lines if d not in ln]
        if len(kept) == len(lines):
            return get_csv_last_date_fast(code)
        csv_path.write_text("\n".join(kept) + "\n", encoding="utf-8-sig")
    except Exception:
        return get_csv_last_date_fast(code)
    return get_csv_last_date_fast(code)


def process_one(code: str, db_last: str = ""):
    """同步单只股票，返回 (status, n_rows, detail)。

    【v5.5.13 起点与提交口径】
      起点 `start` 取三者的最大值：
        1. `db_last` —— DuckDB `bars_1d` 的 MAX(date)，**权威来源**；
        2. 该 code 全部 pending 文件的最大日期 —— 上一轮「已下载但未提交」的部分；
        3. 永久 CSV 的末行日期 —— 仅在 DB 里查不到该股（新上市/未入库）时兜底。
      拉取到的新行先写 pending（不直接改永久 CSV），确认后再 `commit_pending`
      一次性落 永久 CSV + DuckDB，并删除该 code 的全部 pending 文件。
      中断只会留下 pending，下次运行从上面的 max 继续，已拉到的部分不重复请求。

    Returns:
        ("ok", n, detail)             —— 已提交，n 为落盘行数
        ("skip_already", 0, d)        —— 起点已达目标日
        ("skip_no_data", 0, d)        —— 请求成功但源端未给目标日（缺口）
        ("pending", n, detail)        —— 已写入 pending 但本轮未提交（见 detail 原因）
        ("fail", 0, detail) / ("except", 0, msg)
    """
    try:
        # ---- 1. 判定起点：DB 权威 ∪ pending 末行 ∪ CSV 兜底 ----
        pend_rows, pend_last, pend_paths = _merge_pending(code)

        cand = [d for d in (db_last, pend_last) if d]
        if not cand:                       # DB 与 pending 都没有 → 才看 CSV
            cand = [d for d in (get_csv_last_date_fast(code),) if d]
        last_date = max(cand) if cand else ""

        if REFETCH and last_date == LATEST_DATE:
            # 重抓当日：仅清永久 CSV 的该日（pending 由 commit 覆盖，无需单独清）
            last_date = strip_date_from_csv(code, LATEST_DATE)

        if last_date >= LATEST_DATE:
            # pending 里已有目标日但尚未提交 → 本轮直接提交，不再请求网络
            if pend_last >= LATEST_DATE:
                n_csv, n_db = commit_pending(code, pend_rows, pend_paths)
                return ("ok", n_csv, f"resume: committed {n_csv} rows from pending")
            return ("skip_already", 0, last_date)

        # ---- 2. 拉取（只补 last_date 之后的部分）----
        txc = tx_code(code)
        start = last_date if last_date else LATEST_DATE  # 新代码：只取目标日
        time.sleep(0.25)
        bars = fetch_tx_kline(txc, start, LATEST_DATE)
        if not bars:
            return ("fail", 0, f"{txc} no bars (last={last_date})")

        prev_close = None
        for b in bars:
            if b[0] <= last_date:
                prev_close = _sf(b[2])
        new_bars = [b for b in bars if b[0] > last_date]
        if not new_bars:
            # 起点已含目标日（pending 未提交时可能如此）→ 先提交再说
            if pend_last >= LATEST_DATE:
                n_csv, n_db = commit_pending(code, pend_rows, pend_paths)
                return ("ok", n_csv, f"resume: committed {n_csv} rows from pending")
            # 请求成功但源端未返回目标日 → 疑似 CDN 落后 / 停牌 / 非交易日
            return ("skip_no_data", 0, last_date)

        # ---- 3. 先写 pending（断点在这里留下痕迹）----
        rows = _bars_to_rows(new_bars, prev_close)
        if not rows:
            return ("fail", 0, "serialize produced 0 rows")
        for r in rows:
            r["code"] = code                  # pending 按 code 分文件，必须与文件名一致
        new_path = _write_pending(code, rows)

        # ---- 4. 合并旧 pending + 本次 → 一次性提交 ----
        # 重新合并：本轮新文件与历史遗留文件按时间戳自然排在最后，后写覆盖先写
        merged, merged_last, merged_paths = _merge_pending(code)
        n_csv, n_db = commit_pending(code, merged, merged_paths)

        if n_csv > 0:
            extra = f" (merged {len(merged_paths)} pending)" if len(merged_paths) > 1 else ""
            return ("ok", n_csv, f"+{n_csv} rows (last was {last_date}){extra}")
        return ("pending", len(rows), f"staged {new_path.name} but commit produced 0")
    except Exception as e:
        return ("except", 0, str(e))



def main():
    LOG_PATH.write_text("", encoding="utf-8")
    log(f"=== Tencent K-line Sync v3 ===")
    log(f"Target: {LATEST_DATE} | Dir: {CSV_DIR}")

    # Read codes from DB securities instead of CSV directory for full coverage
    sys.path.insert(0, str(BASE))
    from stockx.db import get_connection
    db = get_connection()
    codes_db = [r[0] for r in db.execute(
        "SELECT symbol FROM securities WHERE LENGTH(symbol)=6 AND symbol GLOB '[0-9]*'"
    ).fetchall()]
    db.close()

    bse_codes = [c for c in codes_db if is_bse(c)]
    codes = [c for c in codes_db if not is_bse(c)]
    workers = _resolve_workers(sys.argv)

    log(f"Total codes (from DB): {len(codes_db)} (main: {len(codes)}, BSE: {len(bse_codes)} [skipped])")
    log(f"Workers: {workers} | Refetch: {REFETCH}")

    # ---- v5.5.13：批量取 DuckDB 起点（一次 GROUP BY，避免逐只查）----
    db_last_map = get_db_last_dates(codes)
    log(f"DB 起点已加载：{len(db_last_map)}/{len(codes)} 只在 bars_1d 有记录")

    # pending 遗留统计（上一轮中断留下的临时文件，本轮会自动续跑）
    pend_left = len(list(PENDING_DIR.glob("*.pending.csv"))) if PENDING_DIR.exists() else 0
    if pend_left:
        log(f"发现 pending 遗留文件 {pend_left} 个 → 本轮续跑并合并提交")

    t0 = time.time()
    ok = fail = skip_already = skip_no_data = bse_skip = updated = pending_staged = 0
    gaps = []   # 源端未返回目标日的标的（缺口清单，v5.5.11）

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(process_one, c, db_last_map.get(c, "")): c for c in codes}
        for i, fut in enumerate(as_completed(futures)):
            code = futures[fut]
            try:
                status, n, detail = fut.result()
            except Exception as e:
                status, n, detail = "except", 0, str(e)

            if status == "ok":
                ok += 1
                updated += n
                if ok <= 15:
                    log(f"  OK   [{code}] {detail}")
            elif status == "fail":
                fail += 1
                if fail <= 15:
                    log(f"  FAIL [{code}] {detail}")
            elif status == "except":
                fail += 1
                if fail <= 15:
                    log(f"  EXCEPT [{code}]: {detail}")
            elif status == "skip_no_data":
                skip_no_data += 1
                gaps.append((code, detail))
            elif status == "pending":
                # v5.5.13：已写入 pending 但未提交 —— 数据在盘上，下轮自动续跑
                pending_staged += 1
                if pending_staged <= 15:
                    log(f"  PEND [{code}] {detail}")
            else:  # skip_already
                skip_already += 1

            if (i + 1) % BATCH_LOG == 0:
                elapsed = time.time() - t0
                rate = (i + 1) / max(elapsed, 1)
                log(f"[{i+1}/{len(codes)}] ok={ok} fail={fail} "
                    f"skip_already={skip_already} skip_nodata={skip_no_data} "
                    f"pend={pending_staged} upd={updated} {rate:.0f}/s {elapsed:.0f}s")

    elapsed = time.time() - t0
    log(f"DONE: ok={ok} fail={fail} skip_already={skip_already} "
        f"skip_no_data={skip_no_data} pending={pending_staged} "
        f"updated_rows={updated} {elapsed:.0f}s")
    log(f"BSE skipped: {len(bse_codes)} codes (Tencent API does not support bj prefix)")

    # ---- v5.5.13：收尾核对 pending 是否清空 ----
    # 正常情况下每个 code 提交成功后都会删掉自己的 pending；仍有残留说明
    # 该 code 本轮失败/中断，数据安全留在盘上，下轮继续。
    pend_final = sorted(PENDING_DIR.glob("*.pending.csv")) if PENDING_DIR.exists() else []
    if pend_final:
        log(f"PENDING LEFT: {len(pend_final)} 个（下轮自动续跑）")
        print(f"  [K线] pending 残留 {len(pend_final)} 个（数据已暂存，下轮续跑）", flush=True)
    else:
        log("PENDING LEFT: 0（全部已提交并清理）")

    # ---- 缺口清单落盘 + 醒目告警（v5.5.11）----
    # 「请求成功但源端没给目标日」几乎总是腾讯 CDN 缓存落后，必须交给
    # sync_kline_qt.py（报价快照域，不同源）补齐，否则当日 K 线静默缺失。
    if gaps:
        gap_path = BASE / "data" / f"kline_gap_{LATEST_DATE}.txt"
        gap_path.parent.mkdir(parents=True, exist_ok=True)
        gap_path.write_text(
            f"# target={LATEST_DATE} count={len(gaps)}\n" + "\n".join(
                f"{c}\t{d}" for c, d in sorted(gaps)) + "\n",
            encoding="utf-8")
        log(f"GAP LIST: {len(gaps)} codes -> {gap_path}")
        print(f"\n{'!'*60}", flush=True)
        print(f"  ⚠ 缺口告警：{len(gaps)} 只标的源端未返回 {LATEST_DATE}", flush=True)
        print(f"    清单已落盘：{gap_path}", flush=True)
        print(f"    处置：python sync_kline_qt.py {LATEST_DATE}  （换报价快照域补齐）", flush=True)
        print(f"{'!'*60}\n", flush=True)
        if STRICT:
            sys.exit(2)
    else:
        print(f"  [K线] 无缺口：全部标的均已到 {LATEST_DATE}", flush=True)

if __name__ == "__main__":
    main()