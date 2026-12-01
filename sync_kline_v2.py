"""sync_kline_v2.py — 用 baostock 逐只补齐日 K 线（CSV 层，adjustflag=3 不复权）

【01 模块定位】
  层归属：M1 数据层的 **CSV 层日 K 补数**脚本（只写 `data/csv/a_daily_kline/*.csv`）。
  上游依赖：**baostock** 证券宝（免费历史行情 API，需 `bs.login()`）、
           已有 `a_valuation/*.csv`（作为**分母白名单**）。
  下游引用：`sync_to_v3.py`（CSV → `bars_1d`）、全部技术因子。
  同层替代关系：与 `sync_kline_tx.py`（腾讯）、`sync_kline_tdx.py`（通达信盘后包）
           并列的**第三套取数源**。

【02 作用与目的】
  对「**既有估值 CSV 又有 K 线 CSV**」的股票（`codes = kline ∩ valuation`），
  从 CSV 末行日期补到 `LATEST`，并写回 CSV。

  **本脚本与另两套取数源的关键差异（必须警惕）**：
    - `adjustflag="3"` = **不复权**（baostock 约定 1=后复权、2=前复权、3=不复权）；
      而 `sync_kline_tx.py` 是**前复权** —— **两套口径混写同一 CSV 会造成价格断裂**；
    - 字段更全：除 OHLCV 外还带 `preclose`（昨收，用于算 `pct_chg`）、
      `turn`（换手）、`peTTM/pbMRQ/psTTM/pcfNcfTTM`（估值四列，**但本脚本未写入 CSV**）；
    - 但写入 CSV 时**只取 8 列 + `code` + `pct_chg`**（`new_rows` 的列清单），
      估值四列被丢弃（`pe_ttm/pb_mrq/ps_ttm` 需靠估值 CSV 另路补）。

  合并语义：`concat` → `sort_values('date')` → `drop_duplicates(subset=['date'], keep='last')`
  —— 按日期去重且**保留新行**（幂等，重跑不会重复）。

【03 输入 / 输出】
  CLI：`python sync_kline_v2.py [--allow-unadjusted]`
       目标日恒取「系统当前日，且跳过周末」（无日期位置参数）。
  输出：`a_daily_kline/{code}.csv` 重写（整表覆盖）
       + 进度日志 `data/kline_sync_progress.txt`（**启动时清空**）。
  退出码：`0` 正常完成 / **`2` 复权口径冲突被拒绝**（v5.5.11 新增）；
       其余异常仍由各 `except` 吞掉后返回 0。

【04 关键口径】
  - **⚠️ 复权口径前置拦截（v5.5.11 新增，重要）**：本脚本写入`不复权`
    (`adjustflag="3"`)，而 CSV 存量由 `sync_kline_tx.py` 写成**前复权**。
    两者混写会让同一 CSV 内出现「前复权段 + 不复权段」，价格在除权日断裂，
    且**不可逆**（需重建 CSV）。因此新增闸门 `check_basis_or_exit()`：
      - `_probe_basis()` 取最多 `BASIS_SAMPLES`(8) 只样本，读 CSV 末行
        `(date, close)`，再用 baostock 分别以 `adjustflag=3`/`2` 取同一日收盘价：
        只与不复权吻合 → `unadjusted`；只与前复权吻合 → `front_adjusted`；
        两者同价（该股区间无除权）→ 换下一只样本；
      - 判定 `unadjusted` → 放行并记录证据三元组；
      - 判定 `front_adjusted` 或 `unknown` → **`sys.exit(2)` 拒绝运行**（fail-closed）；
      - 显式传 `--allow-unadjusted` → 跳过校验（混写风险自担，仅用于重建 CSV）。
  - **`LATEST` = 系统当前日（跳过周末）**：`while TODAY.weekday() >= 5: TODAY -= 1`
    —— **不查交易日历**，节假日会把非交易日当目标（baostock 返回空 → `skip`）；
  - **`adjustflag="3"` 是「不复权」**（baostock 文档：1=后复权 2=前复权 3=不复权）。
    该口径已提升为模块常量 `ADJUSTFLAG` / `ADJ_BASIS`，不再散落在调用处；
  - **`FIELDS` 13 列**：`date,code,open,high,low,close,preclose,volume,amount,turn,
    peTTM,pbMRQ,psTTM,pcfNcfTTM` —— 请求 13 列但**只落 10 列**；
  - **`bs_code`**：`6/9→sh.`、其余 `sz.` —— **北交所会拼成 `sz.8xxxxx`**（无效代码）；
  - **`codes = kline ∩ valuation`**：只补「有估值 CSV」的股票，
    无估值的股票即使有 K 线也不补（白名单语义，与 `sync_valuation_em.py` 对称）；
  - **`start_date=last`**（不是 `last+1`）：包含末行当日，靠后续
    `existing_dates` 过滤已存在的日期（多取一天但保证不漏）；
  - **`pct_chg` 用 `np.where((pre>0) & close.notna(), (close-pre)/pre*100, nan)`**：
    昨收为 0 或缺失时置 NaN（**不填 0**，fail-closed）；
  - **`last >= LATEST` → `skip`**：CSV 已到目标日则跳过，不做无谓请求。

【05 限制与已知缺陷】
  - **`adjustflag="3"`（不复权）与前复权 CSV 混写（最高优先风险）**：
    本脚本为**不复权口径**，写入的 CSV 却被`sync_kline_tx.py`按前复权维护；
    若直接运行会把不复权价追加到前复权序列尾部，**历史均价、动量、回撤全部失真，
    且无法从 CSV 自身察觉**。→ **v5.5.11 已加前置拦截（见 04 节）**，
    默认不再可能误写；`--allow-unadjusted` 仅用于「确认要整体重建为不复权 CSV」的场景。
  - **`bs_code` 对北交所返回 `sz.`**：`8xxxxx` / `9xxxxx` 拼成非法代码，
    baostock 返回错误码 → 计入 `fail`，**静默漏掉北交所**；
  - **目标日为系统当前日（跳周末）**：不查交易日历，节假日空跑；
  - **全部 `except Exception` 只 `fail += 1`**：错误原因（网络/代码非法/数据格式）
    **全部丢失**，排障时无法区分；
  - **`LOG_PATH.write_text("")` 在导入期清空日志**：作为库 import 会意外清空文件；
  - **裸顶层执行（无 `if __name__` 保护）**：import 本模块即触发全量同步
    —— 这是**最严重的结构问题**（不可作为库使用）；
  - **`bs.login()` 无对应 `logout()`**：进程结束才释放会话，异常退出会留下悬挂会话；
  - **CSV 整表重写无原子性**：`to_csv` 直接覆盖，中断即丢数据；
  - **`Path("d:/Python/StockX/...")` 硬编码三处**：违反 PRM 20-10；
  - **`new_rows["code"] = code` 但列序靠后**：CSV 列序与 `FIELDS` 不一致
    （`code` 落到倒数第二列），下游若按位置读会错列。

【06 维护指引】
  - **已完成（v5.5.11）**：`adjustflag` 口径已提为常量并**强制校验** ——
    `check_basis_or_exit()` 判定存量口径不一致时 `sys.exit(2)`。
    若日后 CSV 整体迁移为不复权口径，本脚本才可去掉闸门。
  - **必修**：加 `if __name__ == "__main__":` 保护（当前 import 即执行，风险最高）。
  - **必修**：`bs_code` 增加北交所分支或按 `securities.market` 过滤。
  - **必修**：`bs.login()` 配对 `bs.logout()`（`try/finally`）。
  - **建议**：`except` 分支记录异常类型到日志（当前只计数）。
  - **建议**：网关逻辑改为「CSV 存量口径未知时按 `ADJ_BASIS` 自动选 `adjustflag`」，
    彻底消除双口径问题（需先统一全库 CSV 口径）。
"""
import sys, os, time
from pathlib import Path
from datetime import date, timedelta
import pandas as pd
import numpy as np

LOG_PATH = Path("d:/Python/StockX/data/kline_sync_progress.txt")
VAL_DIR = Path("d:/Python/StockX/data/csv/a_valuation")
KLINE_DIR = Path("d:/Python/StockX/data/csv/a_daily_kline")

# ---- 复权口径（v5.5.11 前置拦截，见 04/05 节）----
ADJUSTFLAG = "3"          # baostock 约定：1=后复权 2=前复权 3=不复权
ADJ_BASIS = "unadjusted"  # 本脚本写入 CSV 的口径
ALLOW_MIX = "--allow-unadjusted" in sys.argv   # 显式放行（默认拒绝）
BASIS_SAMPLES = 8         # 判定存量口径时最多试几只样本
BASIS_TOL = 0.005         # 收盘价相对偏差阈值（0.5%）

TODAY = date.today()
while TODAY.weekday() >= 5:
    TODAY -= timedelta(days=1)
LATEST = TODAY.strftime("%Y-%m-%d")
FIELDS = "date,code,open,high,low,close,preclose,volume,amount,turn,peTTM,pbMRQ,psTTM,pcfNcfTTM"


def _probe_basis(bs, codes):
    """判定 CSV 存量的复权口径（v5.5.11 新增）。

    做法：取样本股 CSV 末行的 (date, close)，再用 baostock 以
    adjustflag=3（不复权）与 adjustflag=2（前复权）分别取同一交易日的收盘价，
    与 CSV 值比对：
      - 只与不复权吻合 → ('unadjusted', 命中样本, 日期, (csv, 不复权, 前复权))
      - 只与前复权吻合 → ('front_adjusted', ...)
      - 两者相同（该股区间内无除权，无法判别）→ 换下一只样本
    全部样本都无法判别时返回 ('unknown', None, None, None)。

    返回四元组供调用方打印证据，**不抛异常**（异常压成 unknown，由调用方 fail-closed）。
    """
    for code in codes[:BASIS_SAMPLES]:
        try:
            df = pd.read_csv(KLINE_DIR / f"{code}.csv", dtype={"code": str})
            if df.empty or "date" not in df.columns:
                continue
            df["date"] = pd.to_datetime(df["date"], errors="coerce")
            df = df.dropna(subset=["date"])
            if df.empty:
                continue
            last = df["date"].max()
            csv_close = float(df.loc[df["date"].idxmax(), "close"])
            if not np.isfinite(csv_close) or csv_close <= 0:
                continue
        except Exception:
            continue

        d = last.strftime("%Y-%m-%d")
        px = {}
        for flag in ("3", "2"):
            try:
                rs = bs.query_history_k_data_plus(
                    bs_code(code), "date,close",
                    start_date=d, end_date=d, frequency="d", adjustflag=flag)
                if rs is None or rs.error_code != "0":
                    px = {}
                    break
                rows = []
                while rs.next():
                    rows.append(rs.get_row_data())
                px[flag] = float(rows[0][1]) if rows and rows[0][1] else None
            except Exception:
                px = {}
                break
        if len(px) != 2 or not px.get("3") or not px.get("2"):
            continue

        raw, front = px["3"], px["2"]
        if abs(raw - front) / max(abs(raw), 1e-9) < 1e-6:
            continue  # 该样本无除权，两种口径同价，无法判别

        hit_raw = abs(csv_close - raw) / max(abs(raw), 1e-9) <= BASIS_TOL
        hit_front = abs(csv_close - front) / max(abs(front), 1e-9) <= BASIS_TOL
        if hit_raw and not hit_front:
            return ("unadjusted", code, d, (csv_close, raw, front))
        if hit_front and not hit_raw:
            return ("front_adjusted", code, d, (csv_close, raw, front))
        # 都不吻合：CSV 可能已损坏或含未来数据，继续换样本
    return ("unknown", None, None, None)


def check_basis_or_exit(bs, codes):
    """口径校验闸门：存量是前复权（或无法判定）时拒绝运行。

    退出码 2 表示「口径冲突，已拒绝」。放行条件：
      - 判定为 'unadjusted'（与写入口径一致）；或
      - 显式传入 `--allow-unadjusted`（使用者自担混写风险）。
    """
    basis, code, d, prices = _probe_basis(bs, codes)
    if basis == "unadjusted":
        log(f"[口径校验] 通过：CSV 存量 = 不复权（样本 {code} {d} "
            f"csv={prices[0]:.4f} 不复权={prices[1]:.4f} 前复权={prices[2]:.4f}）")
        return True

    if basis == "front_adjusted":
        csv_c, raw, front = prices
        msg = (f"[口径校验] 拒绝运行：CSV 存量是**前复权**，本脚本写入**不复权**(adjustflag=3)。\n"
               f"  证据：样本 {code} {d} csv={csv_c:.4f} 不复权={raw:.4f} 前复权={front:.4f}\n"
               f"  混写会造成价格断裂且不可逆。请改用 `sync_kline_tx.py`（前复权口径）；\n"
               f"  确需强制混写请传 `--allow-unadjusted`（自担风险）。")
    else:
        msg = ("[口径校验] 拒绝运行：无法判定 CSV 存量口径（样本区间内均无除权，"
               "或样本不足/读取失败）。\n"
               "  按 fail-closed 原则不写库。请改用 `sync_kline_tx.py`（前复权口径）；\n"
               "  确需强制运行请传 `--allow-unadjusted`。")

    log(msg)
    print(msg, flush=True)
    return False


def log(msg):
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def bs_code(c):
    return ("sh." + c) if c[0] in "69" else ("sz." + c)

LOG_PATH.write_text("", encoding="utf-8")
log(f"=== K线同步启动 ===")
log(f"目标日期: {LATEST}")

val_set = set(f.stem for f in VAL_DIR.glob("*.csv"))
kline_list = sorted(f.stem for f in KLINE_DIR.glob("*.csv"))
codes = [c for c in kline_list if c in val_set and len(c) == 6 and c.isdigit()]
log(f"估值: {len(val_set)} | K线: {len(kline_list)} | 有效交集: {len(codes)}")

import baostock as bs
bs.login()
log("baostock 登录成功")

# ---- v5.5.11 口径前置拦截：存量与写入口径不一致时拒绝运行 ----
if not ALLOW_MIX:
    if not check_basis_or_exit(bs, codes):
        bs.logout()
        sys.exit(2)
else:
    log("[口径校验] 已显式传入 --allow-unadjusted，跳过口径校验（混写风险自担）")

t0 = time.time()
ok = fail = skip = 0
for i, code in enumerate(codes):
    bsc = bs_code(code)
    
    try:
        df = pd.read_csv(KLINE_DIR / f"{code}.csv", dtype={"code": str})
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        last = df["date"].max().strftime("%Y-%m-%d")
    except Exception:
        fail += 1
        continue
    
    if last >= LATEST:
        skip += 1
        if (i+1) % 500 == 0:
            log(f"进度 {i+1}/{len(codes)} ok={ok} fail={fail} skip={skip} {time.time()-t0:.0f}s")
        continue
    
    try:
        rs = bs.query_history_k_data_plus(bsc, FIELDS,
            start_date=last, end_date=LATEST, frequency="d", adjustflag=ADJUSTFLAG)
    except Exception as e:
        fail += 1
        continue
    
    if rs is None:
        fail += 1
        continue
    try:
        err = rs.error_code
    except Exception:
        fail += 1
        continue
    if err != "0":
        fail += 1
        continue
    
    rows = []
    try:
        while rs.next():
            rows.append(rs.get_row_data())
    except Exception:
        fail += 1
        continue
    
    if not rows:
        skip += 1
        continue
    
    try:
        cols = FIELDS.split(",")
        ndf = pd.DataFrame(rows, columns=cols)
        ndf["date"] = pd.to_datetime(ndf["date"], errors="coerce")
        for c in ["open","high","low","close","preclose","volume","amount","turn","peTTM","pbMRQ","psTTM","pcfNcfTTM"]:
            if c in ndf.columns:
                ndf[c] = pd.to_numeric(ndf[c], errors="coerce")
        
        new_rows = ndf[["date","open","high","low","close","volume","amount","turn"]].copy()
        new_rows["code"] = code
        pre = ndf["preclose"]
        new_rows["pct_chg"] = np.where(
            (pre > 0) & ndf["close"].notna(),
            ((ndf["close"] - pre) / pre * 100).round(2),
            np.nan
        )
        
        existing_dates = set(df["date"].dt.strftime("%Y-%m-%d"))
        new_mask = ~new_rows["date"].dt.strftime("%Y-%m-%d").isin(existing_dates)
        if not new_mask.any():
            skip += 1
            continue
        
        result = pd.concat([df, new_rows[new_mask]], ignore_index=True)
        result = result.sort_values("date").drop_duplicates(subset=["date"], keep="last")
        result.to_csv(KLINE_DIR / f"{code}.csv", index=False, encoding="utf-8-sig")
        ok += 1
    except Exception:
        fail += 1
        continue
    
    if (i+1) % 500 == 0:
        log(f"进度 {i+1}/{len(codes)} ok={ok} fail={fail} skip={skip} {time.time()-t0:.0f}s")

elapsed = time.time() - t0
log(f"=== 完成! {len(codes)}只 | 新增{ok} | 跳过{skip} | 失败{fail} | {elapsed:.0f}s ===")
bs.logout()
log("baostock 已登出")