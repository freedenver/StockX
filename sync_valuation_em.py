"""sync_valuation_em.py — 用东财 push2 接口逐只补建估值 CSV（带限流防封）

【01 模块定位】
  层归属：M1 数据层的**估值 CSV 逐只补建**脚本（只写 `data/csv/a_valuation/`，不入库）。
  上游依赖：东财 `push2.eastmoney.com/api/qt/stock/get`（`f116`–`f125` 估值字段）、
           `data/csv/a_daily_kline/`（以 K 线文件集合为**分母**）。
  下游引用：`sync_to_v3.py`（估值 CSV → `valuation` 表）、估值分位（SSM C4）。

【02 作用与目的】
  以「**有 K 线但无估值 CSV**」的股票为补建目标（`missing = kline_codes - val_codes`），
  逐只抓 PE/PB/PS/PCF 并追加到该股的估值 CSV。

  与 `sync_valuation_dc.py`（datacenter 分页）的分工：
    - 本脚本**逐只**请求（5700 只 = 5700 个请求），慢且易触发 IP 风控；
    - 但**字段语义简单、可精确控制单只重试**，适合「只缺几十只」的小批量补建。
  两者共用同一批 CSV，写入口径一致（按 `date` 去重 + 升序）。

  三重限流防封（这是本模块名字里「带限流防封」的由来）：
    1. **守护线程 + `join(timeout=12)`**：`urllib` 的 timeout 在 DNS 阻塞时不生效，
       用线程兜底强制放弃（放弃后该只记 `err`）；
    2. **单请求 `timeout=10`**：常规网络超时；
    3. **逐只退避 `1.0 + (hash(code) % 100) / 500.0`**（1.0~1.2 秒，按代码打散）。

【03 输入 / 输出】
  CLI：无参数（**目标日恒取系统当前日**）。
  输出：`data/csv/a_valuation/{code}.csv`（`utf-8-sig`）
       + 日志 `data/val_sync_log.txt`（**覆盖写 `"w"`**，每次运行清空）。
  退出码：恒 0（`main()` 无返回值，异常由 Python 默认栈透出）。

【04 关键口径】
  - **目标日 = `datetime.now().strftime("%Y-%m-%d")`**：系统当前日，
    **不是**最近交易日 —— 周末/节假日运行会把非交易日写成 `date`（**口径污染**）；
  - **`f116/f117/f118/f119` = PE_TTM / PB_MRQ / PS_TTM / PCF_TTM**：
    `f120`–`f125` 也请求了但**未使用**（死字段，浪费带宽）；
  - **`mkt = "1" if code[0]=="6" else "0"`**：沪=1、深=0；
    **北交所（8/9 开头）会落到 "0"**，请求失败 → 静默 `nodata`；
  - **`save_valuation` 的合并语义**：先剔除同日旧行，再 `concat` + `sort_values`
    + `drop_duplicates(subset=['date'], keep='last')` —— **幂等**；
  - **`existing` 读失败时保持空表**（`except: pass`）：随后**覆盖写**该 CSV
    —— **静默丢历史**（严重，见 05 节）；
  - **`hdr` 常量定义了但从未使用**：实际表头由 DataFrame 列名生成（死代码）；
  - **`LOG_FILE` 以 `"w"` 打开**：每次运行清空日志，**历史排障信息丢失**；
  - **`ok` / `nodata` / `err` 三分统计**：`nodata` 表示接口返回无 `data` 字段，
    `err` 表示线程超时或解析异常 —— 二者语义不同，不可混为「失败」。

【05 限制与已知缺陷】
  - **`_do_fetch` 的 `except Exception as e: pass`**：网络/JSON 异常全部静默，
    调用方只能看到 `result` 为空 → 与「接口返回空」不可区分（`e` 未使用）；
  - **`save_valuation` 的裸 `except: pass`（严重）**：读旧 CSV 失败 → `existing` 空
    → 覆盖写 → **该股全部历史估值被抹掉，只留当日一行**；
  - **目标日为系统当前日**：非交易日会写入无意义的 `date`，污染 PE 分位序列
    （SSM C4 依赖 5 年分位，多一天非交易日不会致命，但口径不严谨）；
  - **`BASE` 路径硬编码 `d:/Python/StockX`**：违反 PRM 20-10；
  - **`ssl` 全局关闭**（`ctx.check_hostname=False` + `CERT_NONE`）：牺牲传输安全；
  - **日志 `"w"` 覆盖写**：跨次运行无留痕，违反「排障可复核」原则；
  - **逐只请求 5700 次**：即使有退避也要 30+ 分钟，且**必然触发东财风控**
    （这正是 `sync_valuation_dc.py` 存在的原因）；
  - **`LOG_FILE` 为模块级全局且需 `global` 声明**：进程异常退出时文件句柄不关闭，
    日志尾部可能丢失；
  - **无行数/覆盖率校验**：写入 N 只但不对比全市场应覆盖数，无法发现漏数。

【06 维护指引】
  - **必修**：`save_valuation` 读旧文件失败时**必须**中止该股（不可覆盖写）。
  - **必修**：目标日改为最近交易日（取 `bars_1d` 的 `MAX(date)`）。
  - **必修**：改经 `stockx.db`/`m1_data.config` 的路径常量，去掉硬编码 `BASE`。
  - **建议**：本脚本定位为「小批量补建」；全市场补建**统一走**
    `sync_valuation_dc.py`（分页接口），避免逐只请求触发风控。
  - 日志改 `"a"` 追加 + 轮转（PRM 10-30）。
"""
import time, urllib.request, urllib.error, json, ssl, threading
from datetime import datetime
from pathlib import Path
import pandas as pd

VAL_DIR = Path("d:/Python/StockX/data/csv/a_valuation")
VAL_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH = Path("d:/Python/StockX/data/val_sync_log.txt")

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

LOG_FILE = None

def log(msg):
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    print(line, flush=True)
    if LOG_FILE:
        LOG_FILE.write(line + "\n")
        LOG_FILE.flush()

def _do_fetch(url, result):
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://quote.eastmoney.com/",
        })
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            result.append(json.loads(resp.read().decode("utf-8", errors="replace")))
    except Exception as e:
        pass

def fetch_valuation(code):
    """获取个股估值数据 - PE/PB/PS/PCF"""
    mkt = "1" if code[0] == "6" else "0"
    secid = f"{mkt}.{code}"
    url = (
        f"https://push2.eastmoney.com/api/qt/stock/get"
        f"?secid={secid}"
        f"&fields=f116,f117,f118,f119,f120,f121,f122,f123,f124,f125"
        f"&ut=b2884a393a59ad64002292a3e90d46a5"
    )
    result = []
    t = threading.Thread(target=_do_fetch, args=(url, result), daemon=True)
    t.start()
    t.join(timeout=12)
    if not result:
        return None
    try:
        data = result[0]
        d = data.get("data")
        if not d:
            return None
        
        today = datetime.now().strftime("%Y-%m-%d")
        return {
            "code": code,
            "date": today,
            "pe_ttm": d.get("f116"),
            "pb_mrq": d.get("f117"),
            "ps_ttm": d.get("f118"),
            "pcf_ttm": d.get("f119"),
        }
    except Exception:
        return None

def save_valuation(code, data):
    path = VAL_DIR / f"{code}.csv"
    hdr = "code,date,pe_ttm,pb_mrq,ps_ttm,pcf_ttm"
    
    existing = []
    if path.exists():
        try:
            df = pd.read_csv(path, encoding="utf-8-sig")
            existing = df
        except:
            pass
    
    new_row = pd.DataFrame([{
        "code": code,
        "date": data["date"],
        "pe_ttm": data["pe_ttm"],
        "pb_mrq": data["pb_mrq"],
        "ps_ttm": data["ps_ttm"],
        "pcf_ttm": data["pcf_ttm"],
    }])
    
    if not existing.empty:
        existing = existing[existing["date"] != data["date"]]
        df = pd.concat([existing, new_row], ignore_index=True)
    else:
        df = new_row
    
    df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    df.to_csv(path, index=False, encoding="utf-8-sig")

def main():
    global LOG_FILE
    LOG_FILE = open(LOG_PATH, "w", encoding="utf-8")
    log("=== 估值数据同步 (东财接口) ===")
    
    KLINE_DIR = Path("d:/Python/StockX/data/csv/a_daily_kline")
    kline_codes = sorted(f.stem for f in KLINE_DIR.glob("*.csv") if len(f.stem) == 6 and f.stem.isdigit())
    val_codes = set(f.stem for f in VAL_DIR.glob("*.csv") if len(f.stem) == 6 and f.stem.isdigit())
    missing = sorted(set(kline_codes) - val_codes)
    
    log(f"K线: {len(kline_codes)} | 估值: {len(val_codes)} | 缺失: {len(missing)}")
    if not missing:
        log("无缺失，退出")
        LOG_FILE.close()
        return
    
    ok = nodata = err = 0
    t0 = time.time()
    log(f"开始同步 ({len(missing)}只)...")
    
    for i, code in enumerate(missing):
        try:
            data = fetch_valuation(code)
            if data and data["pe_ttm"] is not None:
                save_valuation(code, data)
                ok += 1
                if ok <= 5:
                    log(f"  OK {code}: PE={data['pe_ttm']}, PB={data['pb_mrq']}")
            else:
                nodata += 1
        except Exception as e:
            err += 1
            if err <= 3:
                log(f"  ERR {code}: {type(e).__name__}")
        
        # 限流防封 - 1.0s + 随机抖动
        time.sleep(1.0 + (hash(code) % 100) / 500.0)
        
        if (i + 1) % 50 == 0 or i == 0:
            elapsed = time.time() - t0
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            eta = (len(missing) - i - 1) / speed if speed > 0 else 0
            log(f"  [{i+1}/{len(missing)}] ok={ok} nodata={nodata} err={err} {elapsed:.0f}s eta{eta:.0f}s")
    
    elapsed = time.time() - t0
    final_val = len(list(VAL_DIR.glob("*.csv")))
    log(f"\n=== 完成! ===")
    log(f"  新增: {ok} | 无数据: {nodata} | 错误: {err}")
    log(f"  估值总数: {final_val}")
    log(f"  耗时: {elapsed:.0f}s")
    LOG_FILE.close()

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FATAL: {e}", flush=True)
        import traceback
        traceback.print_exc()