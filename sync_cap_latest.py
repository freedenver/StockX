"""sync_cap_latest.py — 资金流向全量同步（CSV 层）：更新已有 + 补充缺失

【01 模块定位】
  层归属：CSV 层资金流同步脚本（**只写** `data/csv/a_capital_flow/`，不写库）。
  上游依赖：东财 `push2.eastmoney.com` 资金流接口（`fflow/daykline/get`）、
           `data/csv/a_daily_kline/`（以 K 线文件集合为分母）。
  下游引用：`sync_to_v3.py`（CSV → `capital_flow` 表）、
           `export_recommend_csv.py`（读 `main_net_inflow` 算动量分）。

【02 作用与目的】
  两阶段补齐资金流 CSV：
    - **Step 1 更新**：对**已有**资金流文件的股票，抓最近 **5 天**（`lmt=5`）
      增量追加（`save_cap_flow` 内部按 `date` 去重后 concat）；
    - **Step 2 补充**：对**有 K 线但无资金流文件**的股票，抓最近 **10 天**（`lmt=10`）
      建立新文件（多抓 5 天是为了新文件不至于只有 1~2 行）。

  为什么以「K 线文件」为分母而不是证券表：
    CSV 层的资金流只对**有行情的股票**有意义；无 K 线的代码（退市/失效）
    抓资金流是纯浪费请求。

  设计要点（三层限流，防东财封 IP）：
    1. **`lmt` 控制单次返回天数**（5 / 10）；
    2. **每只随机退避** `0.5 + (hash(code) % 100) / 200`（Step 1）
       / `1.0 + ...`（Step 2，新文件抓更多数据故更慢）；
    3. **单请求 10 秒超时 + 线程 join 12 秒**：`urllib` 的 timeout
       在 DNS 阻塞时不生效，故用**守护线程 + join 超时**兜底。

【03 输入 / 输出】
  输入：东财资金流接口。
  输出：`data/csv/a_capital_flow/{code}.csv`（`utf-8-sig`）
       + 日志 `data/cap_sync_full_log.txt`（**仓库根目录，非 data/tmp**）。
  退出码：恒 0；`__main__` 外层有 try/except 打印 FATAL 栈。

【04 关键口径】
  - **`mkt = "1" if code[0] == "6" else "0"`**：东财 `secid` 的市场前缀
    （沪 = 1，深 = 0）—— **北交所会落到 "0"**（本脚本未处理 BSE，依赖上游过滤）；
  - **`date` 格式转换**：东财返回 `YYYY-MM-DD`，CSV 存 `YYYYMMDD`
    （`parts[0].replace("-", "")`）—— **与 K 线 CSV 的 `YYYY-MM-DD` 不一致**，
    属跨表日期格式差异（下游 `sync_to_v3` 需归一化）；
  - **`"-"` 视为缺失**：接口用 `-` 表示无数据，转成空串而非 0；
  - **字段映射 8 列**：`main_net_inflow`（主力净流入）、`main_inflow` / `main_outflow`
    （主力流入/流出）、`small` / `mid` / `large` / `super_large_net_inflow`；
  - **`save_cap_flow` 的合并语义**：先按 `date` 集合过滤新数据，
    再 `sort_values("date")` + `drop_duplicates(subset=["date"], keep="last")`
    —— **幂等**，重跑不会重复；
  - **`ssl` 校验关闭**（`CERT_NONE` + `check_hostname=False`）：规避证书问题，
    但**牺牲传输安全**；
  - **`hash(code)` 作为随机源**：同一代码每次退避相同（非真随机，
    但足以打散请求时序）。

【05 限制与已知缺陷】
  - **`ssl` 校验被关闭（安全）**：`ctx.verify_mode = ssl.CERT_NONE`，
    使请求可被中间人劫持 —— 仅因证书问题而全局关闭是过度妥协。
  - **`fetch_cap_flow` 内 `except Exception: pass`**：网络错误、JSON 解析错误
    全部静默 → 返回 `None`，**与「该股无资金流数据」不可区分**；
  - **`save_cap_flow` 内 `except: pass`**：读旧 CSV 失败时 `existing` 保持空表，
    随后**覆盖写**该文件 —— **静默丢历史数据**（严重）；
  - **`err_update` / `err_missing` 只计数不落盘**：失败代码需人工重跑全量；
  - **`date` 格式 `YYYYMMDD` 与 K 线 CSV 的 `YYYY-MM-DD` 不一致**：
    跨表关联必须转换，易错；
  - **`final_cap = len(list(CAP_DIR.glob("*.csv")))` 含非法文件名**：
    与 `cap_codes` 的过滤口径（6 位数字）不一致，统计会偏高；
  - **Step 2 的 `eta` 用 `t0`（Step 1 起点）计算**：ETA 严重偏大（日志误导）；
  - **`time.sleep` 用 `hash(code)`**：Python 字符串 hash 有随机化种子，
    **跨进程不稳定**（不影响功能，但使退避不可复现）；
  - **日志写在仓库根目录 `cap_sync_full_log.txt`**：违反 PRM 10-30
    （临时/日志应在 `data/` 下）；
  - **无并发**：全串行，5000 只 × 0.5~1 秒 ≈ 1~1.5 小时；
  - **裸顶层执行 + 外层 `except` 只 print**：异常不改变退出码。

【06 维护指引】
  - **必修**：`save_cap_flow` 读旧文件失败时**必须**中止该股（不可覆盖写）。
  - **必修**：恢复 `ssl` 校验（或用项目统一的 session 封装）。
  - **建议**：`date` 格式统一为 `YYYY-MM-DD`（与 `bars_1d` 一致），
    在 `sync_to_v3` 侧就不必再做转换。
  - 若需并行 → 改为线程池 + 全局令牌桶限流（当前串行已满足限流要求）。
  - 日志路径 → 迁至 `data/tmp/`（PRM 10-30）。
"""
import time, sys, os, urllib.request, urllib.error, json, ssl, threading
from datetime import datetime
from pathlib import Path
import pandas as pd

CAP_DIR = Path("d:/Python/StockX/data/csv/a_capital_flow")
KLINE_DIR = Path("d:/Python/StockX/data/csv/a_daily_kline")
LOG_PATH = Path("d:/Python/StockX/cap_sync_full_log.txt")
CAP_DIR.mkdir(parents=True, exist_ok=True)

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

def log(msg, file_handle=None):
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    print(line, flush=True)
    if file_handle:
        file_handle.write(line + "\n")
        file_handle.flush()

def fetch_cap_flow(code, lmt=10):
    """获取个股资金流向 - 返回最近N天数据"""
    mkt = "1" if code[0] == "6" else "0"
    secid = f"{mkt}.{code}"
    url = (
        f"https://push2.eastmoney.com/api/qt/stock/fflow/daykline/get"
        f"?secid={secid}"
        f"&lmt={lmt}"
        f"&fields1=f1,f2,f3,f7"
        f"&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
        f"&ut=b2884a393a59ad64002292a3e90d46a5"
    )
    result = []
    def _do_fetch():
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Referer": "https://quote.eastmoney.com/",
            })
            with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                result.append(json.loads(resp.read().decode("utf-8", errors="replace")))
        except Exception:
            pass
    t = threading.Thread(target=_do_fetch, daemon=True)
    t.start()
    t.join(timeout=12)
    if not result:
        return None
    try:
        data = result[0]
        klines = data.get("data", {}).get("klines", [])
        if not klines:
            return None
        
        rows = []
        for kl in klines:
            parts = kl.split(",")
            if len(parts) >= 9:
                rows.append({
                    "code": code,
                    "date": parts[0].replace("-", ""),
                    "main_net_inflow": parts[1] if parts[1] != "-" else "",
                    "main_inflow": parts[2] if parts[2] != "-" else "",
                    "main_outflow": parts[3] if parts[3] != "-" else "",
                    "small_net_inflow": parts[4] if parts[4] != "-" else "",
                    "mid_net_inflow": parts[5] if parts[5] != "-" else "",
                    "large_net_inflow": parts[6] if parts[6] != "-" else "",
                    "super_large_net_inflow": parts[7] if parts[7] != "-" else "",
                })
        return rows
    except Exception:
        return None

def save_cap_flow(code, rows):
    if not rows:
        return
    path = CAP_DIR / f"{code}.csv"
    
    existing = pd.DataFrame()
    if path.exists():
        try:
            existing = pd.read_csv(path, encoding="utf-8-sig")
        except:
            pass
    
    new_df = pd.DataFrame(rows)
    if not existing.empty:
        existing_dates = set(existing["date"].astype(str).tolist())
        new_df = new_df[~new_df["date"].astype(str).isin(existing_dates)]
        if not new_df.empty:
            df = pd.concat([existing, new_df], ignore_index=True)
        else:
            df = existing
    else:
        df = new_df
    
    df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    df.to_csv(path, index=False, encoding="utf-8-sig")

def main():
    log_file = open(LOG_PATH, "w", encoding="utf-8")
    log("=" * 60, log_file)
    log("资金流向全量同步", log_file)
    log("=" * 60, log_file)
    
    kline_codes = sorted(f.stem for f in KLINE_DIR.glob("*.csv") if len(f.stem) == 6 and f.stem.isdigit())
    cap_codes = set(f.stem for f in CAP_DIR.glob("*.csv") if len(f.stem) == 6 and f.stem.isdigit())
    missing = sorted(set(kline_codes) - cap_codes)
    
    log(f"\n[现状]", log_file)
    log(f"  K线: {len(kline_codes)}", log_file)
    log(f"  资金流向: {len(cap_codes)}", log_file)
    log(f"  缺失: {len(missing)}", log_file)
    
    # Step 1: 更新已有股票到最新
    log(f"\n[Step 1] 更新已有资金流向股票到最新 ({len(cap_codes)}只)...", log_file)
    ok_update = no_update = err_update = 0
    t0 = time.time()
    
    for i, code in enumerate(sorted(cap_codes)):
        try:
            rows = fetch_cap_flow(code, lmt=5)
            if rows:
                save_cap_flow(code, rows)
                ok_update += 1
            else:
                no_update += 1
        except Exception:
            err_update += 1
        
        time.sleep(0.5 + (hash(code) % 100) / 200.0)
        
        if (i + 1) % 500 == 0:
            elapsed = time.time() - t0
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            eta = (len(cap_codes) - i - 1) / speed if speed > 0 else 0
            log(f"  [{i+1}/{len(cap_codes)}] ok={ok_update} no={no_update} err={err_update} eta{eta:.0f}s", log_file)
    
    log(f"\n[更新完成]", log_file)
    log(f"  有更新: {ok_update} | 无更新: {no_update} | 错误: {err_update}", log_file)
    
    # Step 2: 补充缺失股票
    log(f"\n[Step 2] 补充缺失股票资金流向 ({len(missing)}只)...", log_file)
    ok_missing = nodata_missing = err_missing = 0
    
    for i, code in enumerate(missing):
        try:
            rows = fetch_cap_flow(code, lmt=10)
            if rows:
                save_cap_flow(code, rows)
                ok_missing += 1
                if ok_missing <= 3:
                    log(f"  OK {code}: {len(rows)}条记录", log_file)
            else:
                nodata_missing += 1
        except Exception:
            err_missing += 1
        
        time.sleep(1.0 + (hash(code) % 100) / 200.0)
        
        if (i + 1) % 100 == 0:
            elapsed = time.time() - t0
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            eta = (len(missing) - i - 1) / speed if speed > 0 else 0
            log(f"  [{i+1}/{len(missing)}] ok={ok_missing} nodata={nodata_missing} err={err_missing} eta{eta:.0f}s", log_file)
    
    final_cap = len(list(CAP_DIR.glob("*.csv")))
    log(f"\n[补充完成]", log_file)
    log(f"  新增: {ok_missing} | 无数据: {nodata_missing} | 错误: {err_missing}", log_file)
    log(f"  资金流向总数: {final_cap}", log_file)
    
    elapsed = time.time() - t0
    log(f"\n{'=' * 60}", log_file)
    log(f"全部完成 | 总耗时: {elapsed:.0f}s", log_file)
    log_file.close()

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FATAL: {e}", flush=True)
        import traceback
        traceback.print_exc()