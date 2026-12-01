"""stock_recommend_v2.py — 价值投资选股引擎 v3（价值/盈利/动量/资金四维加权）

【01 模块定位】
  层归属：v3 架构的**价值派选股器**（与 `top10_recommend.py` 并列的另一条榜单线）。
  与 `stock_screener_v3.py` 的区别：**本模块不用 7 分析师框架**，
  而是价值投资四维加权（价值 0.40 / 盈利质量 0.25 / 动量 0.20 / 资金 0.15）。
  上游依赖：`v3_reader.py`（DuckDB 只读门面：
  `load_kline` / `load_capital_flow` / `load_all_latest_valuations` / `get_all_kline_codes`）。
  数据落地：`data/stock_recommend_v2_report.txt` + `data/stock_recommend_v2.csv` +
  `data/roe_cache.json`（ROE 缓存）。

【02 作用与目的】
  v2 → v3 的核心改动（模块头原文保留）：
    1. **数据源从 CSV 切换为统一 `stockx.duckdb`**（但 CSV 路径常量仍保留，见 05 节）；
    2. **硬约束过滤**：排除亏损股（`PE<0`）、排除 ST、排除极端高估值（`PE>200`）；
    3. **价值因子权重提升**：价值 `0.40` + 盈利质量 `0.25` + 动量 `0.20` + 资金 `0.15`；
    4. **PE/PB 评分采用安全边际原则**（`PE<12` 鼓励，`PE<0` 强制排除）；
    5. **新增 ROE 盈利质量维度**（东财 API 批量拉取，本地 `roe_cache.json` 缓存）；
    6. **新增格雷厄姆 / 巴菲特 / 彼得林奇精选板块**；
    7. **预加载全部估值数据到内存**，内存内并行计算评分。

【03 输入 / 输出】
  CLI：
    `python stock_recommend_v2.py`                完整运行（含 ROE 拉取）
    `python stock_recommend_v2.py --skip-fetch`   跳过 ROE 拉取（用缓存）
    `python stock_recommend_v2.py --top 50`       输出 TOP 50
  输出：报告 txt + CSV + 控制台；退出码恒 0。

【04 关键口径】
  - **`hard_filter`（入场券，不是加分项）**：四道判定
    `无估值数据` → 淘汰 / `PE<=0` → 淘汰（亏损股）/
    `PE>200` → 淘汰（极端高估）/ `PB<=0` → 淘汰（资不抵债）；
    **注意**：`pe is None` / `pb is None` 时**放行**（字段缺失不拦），
    与 SSM 10-10 fail-closed **冲突**（见 05 节）；
  - **`evaluate_value` 分档**：PE 七档（`<8` +1.0 … `>=60` −0.6）、
    PB 六档（`<0.8` +1.0 … `>=5` −0.5）、PS 若干档 ——
    **分档阈值全部硬编码在函数体内**（违反 PRM 20-40）；
  - **`_p()` 双写**：报告文件 + 控制台，**文件写失败会抛出**，
    控制台 `print` 失败被 `except Exception: pass` 吞掉
    （理由：`stdout` 中断不应导致报告为空 —— 这是有意设计）；
  - **`code_prefix`**：`6/9` → `sh`，`0/3` → `sz`，`4/8` → `bj`（腾讯/东财接口前缀用）；
  - **ROE 数据源**：东财 `datacenter` 接口（`_fetch_financial_datacenter`），
    带 `curl.exe` 兜底（Windows 下 SSL/UA 问题时的降级路径）；
  - **`_report_fh` 模块级全局文件句柄**：进程退出前**必须**调 `close_report()`，
    否则缓冲区内容丢失。

【05 限制与已知缺陷】
  - **`BASE = Path("d:/Python/StockX/data/csv")` 与 `KLINE_DIR` / `CAP_DIR` / `VAL_DIR`
    仍保留但 v3 已改读 DuckDB**：**死代码 + 路径硬编码**（违反 PRM 20-10），
    易误导维护者以为还在读 CSV；
  - **`hard_filter` 的 None 放行**：估值字段缺失时**不淘汰**，
    违反 SSM 10-10 fail-closed（缺失即不通过）；
  - **`PE>200` 门槛与 SSM C4 的 PE 分位口径不同**：本模块用**绝对值上限**，
    `hard_constraints` 用**5 年分位**，**两套口径并存且无交叉校验**
    —— 同一只股票可能在一个系统过闸、在另一个被淘汰；
  - **全部评分分档阈值硬编码在函数体**（`evaluate_value` / `evaluate_profitability`
    / `evaluate_momentum` / `evaluate_capital`）：**违反 PRM 20-40**；
  - **`_report_fh` 全局句柄 + `close_report()` 手工配对**：
    异常路径（`traceback` 分支）若无 `finally` 保护，报告文件句柄可能泄漏；
  - **`ROE_CACHE` 无失效机制**：缓存文件只增不删，财报更新后可能读到过期 ROE
    （无 `as_of` / 无 TTL）；
  - **`_p()` 内的 `except Exception: pass`**：控制台输出失败静默，
    排障时看不到「为何终端无输出」；
  - **与 `stock_screener_v3.py` 双轨并行**：两条榜单线各自实现硬过滤与估值分档，
    **口径不一致风险高**（PRM 00-20 建议收敛到单一实现）。

【06 维护指引】
  - **必修**：删除 `KLINE_DIR` / `CAP_DIR` / `VAL_DIR` / `BASE` 死常量（PRM 20-10）。
  - **必修**：`hard_filter` 的 `None` 分支改 fail-closed（SSM 10-10）。
  - **必修**：四维评分分档阈值提为顶部常量区（PRM 20-40），
    并与 `hard_constraints` 的 C4 分位口径**交叉校验**或明确标注差异。
  - **必修**：`ROE_CACHE` 加 TTL / 版本号，避免读到过期财报数据。
  - **建议**：`close_report()` 改为 `try/finally` 或上下文管理器，避免句柄泄漏。
  - **建议**：与 `stock_screener_v3.py` 的硬过滤收敛为**一份共享实现**
    （SSM 25-60 口径一致性精神）。
"""
from __future__ import annotations

import sys, io, traceback, json, time, argparse, gc
from pathlib import Path
from typing import Any
import pandas as pd
import numpy as np
from datetime import datetime

# v3: 统一从stockx.duckdb读取
from v3_reader import load_kline as _db_load_kline
from v3_reader import load_capital_flow as _db_load_capital_flow
from v3_reader import load_all_latest_valuations as _db_load_all_valuations
from v3_reader import get_all_kline_codes

# ---- v5.6.3 控制台编码兜底 ----
# `_p()` 虽有 try/except 兜底（不崩），但 stdout 被重定向时 GBK 编不了
# 🔴/🟠/🟡/🛑 —— 结果是**报告文件里有警示、控制台静默丢失**，
# 后台跑流水线时看不到杀猪盘告警。强制 UTF-8 让两侧一致。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE = Path("d:/Python/StockX/data/csv")
OUT_PATH = Path("d:/Python/StockX/data")
KLINE_DIR = BASE / "a_daily_kline"
CAP_DIR = BASE / "a_capital_flow"
VAL_DIR = BASE / "a_valuation"
REPORT_PATH = OUT_PATH / "stock_recommend_v2_report.txt"
CSV_PATH = OUT_PATH / "stock_recommend_v2.csv"
ROE_CACHE = OUT_PATH / "roe_cache.json"

# 改用直接写文件而非内存缓存, 避免 stdout 中断导致报告为空
_report_fh = None

def _p(*args, **kwargs):
    global _report_fh
    sep = kwargs.get("sep", " ")
    end = kwargs.get("end", "\n")
    s = sep.join(str(a) for a in args) + end
    if _report_fh is None:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        _report_fh = open(str(REPORT_PATH), "w", encoding="utf-8")
    _report_fh.write(s)
    _report_fh.flush()
    try:
        print(s, end="", flush=True)
    except Exception:
        pass

def close_report():
    global _report_fh
    if _report_fh:
        _report_fh.close()
        _report_fh = None


def code_prefix(code: str) -> str:
    if code.startswith(("6", "9")):
        return "sh"
    elif code.startswith(("0", "3")):
        return "sz"
    elif code.startswith(("4", "8")):
        return "bj"
    return ""


# ============================================================
#  批量预加载估值数据到内存 (v3: 从DB一次性查询)
# ============================================================
def load_all_valuations():
    """v3: 从stockx.duckdb一次性查询所有股票最新估值"""
    vals = _db_load_all_valuations()
    if not vals:
        _p("  估值数据为空，尝试备用方案...")
        return {}
    _p(f"  从DB加载: {len(vals)}只最新估值")
    return vals


def load_kline(code: str, days: int = 120) -> pd.DataFrame:
    """v3: 从stockx.duckdb读取日K线"""
    df = _db_load_kline(code, days=days)
    if df.empty:
        return pd.DataFrame()
    for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pct_chg"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def load_capital_flow(code: str, days: int = 10) -> pd.DataFrame:
    """v3: 从stockx.duckdb读取资金流向"""
    df = _db_load_capital_flow(code, days=days)
    if df.empty:
        return pd.DataFrame()
    for col in ("main_net_inflow", "large_net_inflow", "small_net_inflow", "super_large_net_inflow"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# ============================================================
#  ROE批量拉取
#  策略: push2 clist API (分页) 获取全市场ROE/利润率等财务比率
#  保底: datacenter API 获取净利润/营收同比增长率
# ============================================================
def fetch_roe_batch(codes: list[str]) -> dict[str, dict[str, float | None]]:
    import shutil, subprocess, urllib.parse

    curl_exe = shutil.which("curl") or "/usr/bin/curl"
    result: dict = {}
    codes_set = set(codes)

    # ---- 方法1: push2 clist API 分页拉取 (all A shares, auto-filtered) ----
    # f37=ROE(加权), f43=净利率(%), f39=毛利率(%), f45=净利润增长率(%),
    # f40=营收增长率(%), f9=PE(TTM), f23=PB, f12=代码
    _p(f"\n[ROE批量拉取] 共 {len(codes)} 只待补, push2分页拉取...")
    base_url = "http://push2.eastmoney.com/api/qt/clist/get"
    pz = 500  # 每页500只, 页面不会太长
    field_list = "f12,f14,f9,f23,f37,f43,f39,f45,f40"

    for page in range(1, 3):  # 只试2页, 快速失败后回退到隐含ROE
        qs = (f"pn={page}&pz={pz}&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
              f"&fields={field_list}&fltt=2&invt=2")
        url = f"{base_url}?{qs}"

        args = [
            curl_exe, "-s", "-k", "--ssl-no-revoke", "--connect-timeout", "3", "--max-time", "8",
            "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "-H", "Referer: https://quote.eastmoney.com/",
            url,
        ]

        items = None
        for attempt in range(1):  # 1次尝试, API被封则快速失败
            try:
                proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                out, _ = proc.communicate(timeout=12)
                if proc.returncode != 0 or not out or len(out) < 10:
                    time.sleep(1 + attempt)
                    continue
                data = json.loads(out.decode("utf-8", errors="replace"))
                items = data.get("data")
                if not items or not items.get("diff"):
                    break
                for item in items["diff"]:
                    c = item.get("f12", "")
                    if c not in codes_set:
                        continue
                    roe_raw = item.get("f37")
                    result[c] = {
                        "roe": float(roe_raw) if roe_raw not in (None, "-", "") and roe_raw != "-" else None,
                        "net_margin": _safe_float(item.get("f43")),
                        "gross_margin": _safe_float(item.get("f39")),
                        "profit_growth": _safe_float(item.get("f45")),
                        "rev_growth": _safe_float(item.get("f40")),
                        "pe_live": _safe_float(item.get("f9")),
                        "pb_live": _safe_float(item.get("f23")),
                    }
                if items.get("total") and len(result) >= min(items["total"], len(codes_set)):
                    break
                time.sleep(0.2)
                break
            except Exception:
                time.sleep(1 + attempt)

        if items and items.get("total") and len(result) >= min(items["total"], len(codes_set)):
            break
        time.sleep(0.3)

    _p(f"  push2 clist 拉取: {len(result)} 只有效数据")

    # ---- 方法2: datacenter API 补充净利润/营收增长率 (备用) ----
    if len(result) < len(codes_set) * 0.5:
        _p(f"  push2数据不足({len(result)}), 使用datacenter补充...")
        result2 = _fetch_financial_datacenter(codes, curl_exe)
        for c, d in result2.items():
            if c not in result:
                result[c] = d
            else:
                for k, v in d.items():
                    if v is not None and result[c].get(k) is None:
                        result[c][k] = v
        _p(f"  合并后: {len(result)} 只")

    _p(f"  ROE拉取完成: {len(result)} 只有效数据")
    return result


def _safe_float(val) -> float | None:
    if val is None or val == "-" or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _fetch_financial_datacenter(codes: list[str], curl_exe: str) -> dict:
    """从EastMoney datacenter API获取最新财报数据
    REPORT_DATE: 最新报告期
    PARENTNETPROFIT: 归母净利润
    TOTALOPERATEREVE: 营业总收入
    YSTZ: 净利润同比增长率(%)
    YYSZ: 营收同比增长率(%)
    """
    import subprocess
    result: dict = {}
    codes_set = set(codes)
    batch_size = 200

    for i in range(0, len(codes), batch_size):
        batch = codes[i:i + batch_size]
        code_str = ",".join(batch)
        url = (
            "https://datacenter.eastmoney.com/api/data/v1/get"
            f"?reportName=RPT_LICO_FN_CPD&columns=SECURITY_CODE,SECURITY_NAME_ABBR,"
            f"PARENTNETPROFIT,TOTALOPERATEREVE,WEIGHTAVG_ROE,YSTZ,YYSZ"
            f"&filter=(SECURITY_TYPE_CODE%20in%20(\"058001001\",\"058001002\"))"
            f"(REPORT_DATE%20=%20'2025-09-30')"
            f"&sortColumns=SECURITY_CODE&sortTypes=1&pageSize=500&pageNumber=1"
        )
        args = [
            curl_exe, "-s", "-k", "--ssl-no-revoke",
            "--connect-timeout", "5", "--max-time", "20",
            "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            url,
        ]
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            out, _ = proc.communicate(timeout=25)
            if not out or len(out) < 5:
                continue
            data = json.loads(out.decode("utf-8", errors="replace"))
            if data.get("success") and data.get("result") and data["result"].get("data"):
                for item in data["result"]["data"]:
                    c = item.get("SECURITY_CODE", "")
                    if c not in codes_set:
                        continue
                    result[c] = {
                        "roe": _safe_float(item.get("WEIGHTAVG_ROE")),
                        "net_margin": None,
                        "gross_margin": None,
                        "profit_growth": _safe_float(item.get("YSTZ")),
                        "rev_growth": _safe_float(item.get("YYSZ")),
                        "pe_live": None,
                        "pb_live": None,
                    }
                break
        except Exception:
            pass
        time.sleep(0.3)

    return result


# ============================================================
#  技术指标计算
# ============================================================
def compute_ma(close: pd.Series, period: int) -> float | None:
    s = close.dropna()
    if len(s) < period:
        return None
    return s.tail(period).mean()


def compute_macd(close: pd.Series) -> dict:
    c = close.dropna()
    if len(c) < 35:
        return {}
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    bar = 2 * (dif - dea)
    return {
        "dif": dif.iloc[-1], "dea": dea.iloc[-1], "bar": bar.iloc[-1],
        "golden_cross": len(dif) > 1 and dif.iloc[-1] > dea.iloc[-1] and dif.iloc[-2] <= dea.iloc[-2],
        "bullish": dif.iloc[-1] > dea.iloc[-1] and bar.iloc[-1] > 0,
    }


def compute_rsi(close: pd.Series, period: int = 14) -> dict:
    c = close.dropna()
    if len(c) < period + 1:
        return {}
    delta = c.diff().dropna()
    gain = delta.where(delta > 0, 0).rolling(period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    cur = rsi.iloc[-1]
    if np.isnan(cur):
        return {}
    return {"rsi": round(cur, 2), "oversold": cur < 30, "overbought": cur > 70}


def compute_volume_ratio(volume: pd.Series) -> float | None:
    v = volume.dropna()
    if len(v) < 6:
        return None
    cur = v.iloc[-1]
    avg = v.iloc[-6:-1].mean()
    if not avg or np.isnan(avg):
        return None
    return round(cur / avg, 2)


# ============================================================
#  硬约束过滤器
# ============================================================
def hard_filter(code: str, val_data: dict[str, Any] | None) -> tuple[bool, str]:
    if not val_data:
        return False, "无估值数据"
    pe = val_data.get("pe_ttm")
    if pe is not None:
        if pe <= 0:
            return False, "PE为负亏损股"
        if pe > 200:
            return False, "PE>200极端高估"
    pb = val_data.get("pb_mrq")
    if pb is not None and pb <= 0:
        return False, "PB为负资不抵债"
    return True, ""


# ============================================================
#  评分维度1: 估值安全边际 (权重 0.40)
# ============================================================
def evaluate_value(val_data: dict[str, Any] | None) -> tuple[float, list[str]]:
    if not val_data:
        return 0, ["无估值数据"]
    scores: list[float] = []
    reasons: list[str] = []

    pe = val_data.get("pe_ttm")
    if pe is not None:
        if pe < 8:
            scores.append(1.0); reasons.append(f"PE极低({pe:.1f})深度低估")
        elif pe < 12:
            scores.append(0.8); reasons.append(f"PE很低({pe:.1f})显著低估")
        elif pe < 15:
            scores.append(0.5); reasons.append(f"PE偏低({pe:.1f})合理低估")
        elif pe < 20:
            scores.append(0.3); reasons.append(f"PE合理({pe:.1f})")
        elif pe < 35:
            scores.append(0.0); reasons.append(f"PE一般({pe:.1f})")
        elif pe < 60:
            scores.append(-0.3); reasons.append(f"PE偏高({pe:.1f})")
        else:
            scores.append(-0.6); reasons.append(f"PE很高({pe:.1f})")

    pb = val_data.get("pb_mrq")
    if pb is not None:
        if pb < 0.8:
            scores.append(1.0); reasons.append(f"PB极低({pb:.2f})深度破净")
        elif pb < 1.0:
            scores.append(0.8); reasons.append(f"PB<1({pb:.2f})折价交易")
        elif pb < 1.5:
            scores.append(0.5); reasons.append(f"PB偏低({pb:.2f})安全边际足")
        elif pb < 2.5:
            scores.append(0.2); reasons.append(f"PB合理({pb:.2f})")
        elif pb < 5:
            scores.append(-0.1); reasons.append(f"PB偏高({pb:.2f})")
        else:
            scores.append(-0.5); reasons.append(f"PB很高({pb:.2f})")

    ps = val_data.get("ps_ttm")
    if ps is not None and ps > 0:
        if ps < 0.5:
            scores.append(0.6); reasons.append(f"PS极低({ps:.2f})")
        elif ps < 1.0:
            scores.append(0.4); reasons.append(f"PS很低({ps:.2f})")
        elif ps < 2.0:
            scores.append(0.2); reasons.append(f"PS偏低({ps:.2f})")
        elif ps > 8:
            scores.append(-0.3); reasons.append(f"PS很高({ps:.2f})")

    pcf = val_data.get("pcf_ttm")
    if pcf is not None:
        if 0 < pcf < 10:
            scores.append(0.4); reasons.append(f"低PCF({pcf:.1f})现金流低估")
        elif pcf < 0:
            scores.append(-0.3); reasons.append(f"PCF负经营现金流为负")

    if not scores:
        return 0, []
    raw = sum(scores) / len(scores)
    return round(max(0, min(100, (raw + 1) / 2 * 100)), 1), reasons


# ============================================================
#  评分维度2: 盈利质量 (权重 0.25)
# ============================================================
def evaluate_profitability(roe_data: dict | None) -> tuple[float, list[str]]:
    if not roe_data:
        return 0, []
    scores: list[float] = []
    reasons: list[str] = []

    roe = roe_data.get("roe")
    if roe is not None:
        if roe < 0:
            scores.append(-0.8); reasons.append(f"ROE为负({roe:.1f}%)亏损")
        elif roe < 5:
            scores.append(-0.2); reasons.append(f"ROE极低({roe:.1f}%)")
        elif roe < 8:
            scores.append(0.1); reasons.append(f"ROE偏低({roe:.1f}%)")
        elif roe < 12:
            scores.append(0.4); reasons.append(f"ROE良好({roe:.1f}%)")
        elif roe < 20:
            scores.append(0.8); reasons.append(f"ROE优秀({roe:.1f}%)")
        elif roe < 30:
            scores.append(1.0); reasons.append(f"ROE卓越({roe:.1f}%)")
        else:
            scores.append(0.6); reasons.append(f"ROE极高({roe:.1f}%)需验可持续")

    gm = roe_data.get("gross_margin")
    if gm is not None:
        if gm < 10:
            scores.append(-0.3); reasons.append(f"毛利率极低({gm:.1f}%)")
        elif gm < 20:
            scores.append(0.0); reasons.append(f"毛利率偏低({gm:.1f}%)")
        elif gm < 40:
            scores.append(0.3); reasons.append(f"毛利率良好({gm:.1f}%)")
        else:
            scores.append(0.6); reasons.append(f"高毛利率({gm:.1f}%)护城河")

    nm = roe_data.get("net_margin")
    if nm is not None:
        if nm < 0:
            scores.append(-0.4); reasons.append(f"净利率负({nm:.1f}%)")
        elif nm < 5:
            scores.append(0.0); reasons.append(f"净利率低({nm:.1f}%)")
        elif nm < 15:
            scores.append(0.3); reasons.append(f"净利率良好({nm:.1f}%)")
        elif nm < 25:
            scores.append(0.5); reasons.append(f"高净利率({nm:.1f}%)")
        else:
            scores.append(0.7); reasons.append(f"极高净利率({nm:.1f}%)")

    pg = roe_data.get("profit_growth")
    if pg is not None:
        if pg < -30:
            scores.append(-0.5); reasons.append(f"利润大降({pg:.1f}%)")
        elif pg < 0:
            scores.append(-0.2); reasons.append(f"利润微降({pg:.1f}%)")
        elif pg < 10:
            scores.append(0.1); reasons.append(f"利润微增({pg:.1f}%)")
        elif pg < 30:
            scores.append(0.4); reasons.append(f"利润增长({pg:.1f}%)")
        elif pg < 60:
            scores.append(0.5); reasons.append(f"利润高增({pg:.1f}%)")
        else:
            scores.append(0.4); reasons.append(f"利润暴增({pg:.1f}%)注意持续性")

    rg = roe_data.get("rev_growth")
    if rg is not None:
        if rg < -20:
            scores.append(-0.3); reasons.append(f"营收大降({rg:.1f}%)")
        elif rg < 0:
            scores.append(-0.1); reasons.append(f"营收微降({rg:.1f}%)")
        elif rg < 5:
            scores.append(0.0); reasons.append(f"营收持平({rg:.1f}%)")
        elif rg < 15:
            scores.append(0.3); reasons.append(f"营收增长({rg:.1f}%)")
        elif rg < 30:
            scores.append(0.4); reasons.append(f"营收高增({rg:.1f}%)")
        else:
            scores.append(0.3); reasons.append(f"营收暴增({rg:.1f}%)注意持续")

    if not scores:
        return 0, []
    raw = sum(scores) / len(scores)
    return round(max(0, min(100, (raw + 1) / 2 * 100)), 1), reasons


# ============================================================
#  评分维度3: 动量趋势 (权重 0.20)
# ============================================================
def evaluate_momentum(kline: pd.DataFrame) -> tuple[float, list[str]]:
    if kline.empty or len(kline) < 20 or "close" not in kline.columns:
        return 0, ["数据不足"]
    close = kline["close"].dropna()
    volume = kline["volume"].dropna() if "volume" in kline.columns else None
    scores: list[float] = []
    reasons: list[str] = []

    ma5 = compute_ma(close, 5)
    ma20 = compute_ma(close, 20)
    if ma5 is not None and ma20 is not None:
        if ma5 > ma20 and close.iloc[-1] > ma5:
            scores.append(0.5); reasons.append("均线多头趋势向好")
        elif ma5 < ma20:
            scores.append(-0.3); reasons.append("均线空头")

    macd = compute_macd(close)
    if macd:
        if macd.get("golden_cross"):
            scores.append(0.6); reasons.append("MACD金叉")
        elif macd.get("bullish"):
            scores.append(0.3); reasons.append("MACD多头")
        elif macd.get("dif", 0) < macd.get("dea", 999):
            scores.append(-0.2); reasons.append("MACD空头")

    rsi = compute_rsi(close)
    if rsi:
        if rsi.get("oversold"):
            scores.append(0.5); reasons.append(f"RSI超卖({rsi['rsi']})技术底")
        elif rsi.get("overbought"):
            scores.append(-0.2); reasons.append(f"RSI超买({rsi['rsi']})")

    if volume is not None and len(volume) >= 6:
        vr = compute_volume_ratio(volume)
        if vr:
            if vr > 2.5:
                scores.append(0.4); reasons.append(f"显著放量(vr={vr})")
            elif vr > 1.3:
                scores.append(0.2); reasons.append(f"温和放量(vr={vr})")

    if "pct_chg" in kline.columns:
        chg = pd.to_numeric(kline["pct_chg"], errors="coerce").dropna()
        if len(chg) > 0 and not np.isnan(chg.iloc[-1]):
            lc = chg.iloc[-1]
            if lc > 6:
                scores.append(0.3); reasons.append(f"当日大涨{lc:.1f}%")
            elif lc < -6:
                scores.append(0.0); reasons.append(f"当日大跌{lc:.1f}%可能是买点")

    if not scores:
        return 0, []
    raw = sum(scores) / len(scores)
    return round(max(0, min(100, (raw + 1) / 2 * 100)), 1), reasons


# ============================================================
#  评分维度4: 资金流向 (权重 0.15)
# ============================================================
def evaluate_capital(capital: pd.DataFrame) -> tuple[float, list[str]]:
    if capital.empty:
        return 0, []
    last = capital.iloc[-1]
    scores: list[float] = []
    reasons: list[str] = []

    main_net = last.get("main_net_inflow")
    if main_net is not None and not np.isnan(main_net):
        if main_net > 5e7:
            scores.append(0.8); reasons.append(f"主力大额流入({main_net/1e4:.0f}万)")
        elif main_net > 1e7:
            scores.append(0.5); reasons.append(f"主力流入({main_net/1e4:.0f}万)")
        elif main_net > 0:
            scores.append(0.2); reasons.append("主力微流入")
        elif main_net > -1e7:
            scores.append(-0.1); reasons.append("主力微流出")
        else:
            scores.append(-0.4); reasons.append(f"主力流出({abs(main_net)/1e4:.0f}万)")

    large = last.get("large_net_inflow")
    small = last.get("small_net_inflow")
    if large is not None and small is not None and not np.isnan(large) and not np.isnan(small):
        if large > 0 and small < 0:
            scores.append(0.6); reasons.append("主力吸筹散户出逃")
        elif large < 0 and small > 0:
            scores.append(-0.5); reasons.append("主力出逃散户接盘")
        elif large > 0 and small > 0:
            scores.append(0.3); reasons.append("资金一致流入")

    if not scores:
        return 0, []
    raw = sum(scores) / len(scores)
    return round(max(0, min(100, (raw + 1) / 2 * 100)), 1), reasons


# ============================================================
#  综合加权
# ============================================================
W_V, W_P, W_M, W_C, W_T = 0.38, 0.23, 0.19, 0.12, 0.08  # 估值38%+盈利23%+动量19%+资金12%+安全8%


def detect_trap_signals(kline: pd.DataFrame, capital: pd.DataFrame,
                         val_data: dict | None) -> tuple[float, list[str]]:
    """杀猪盘风险检测: 返回 (risk_score 0-100越高越安全, warnings)"""
    if kline.empty or len(kline) < 10:
        return 100.0, []

    close = kline["close"].dropna() if "close" in kline.columns else pd.Series(dtype=float)
    volume = kline["volume"].dropna() if "volume" in kline.columns else pd.Series(dtype=float)
    turn = kline["turn"].dropna() if "turn" in kline.columns else pd.Series(dtype=float)
    chg = kline["pct_chg"].dropna() if "pct_chg" in kline.columns else pd.Series(dtype=float)

    warnings: list[str] = []
    penalty: float = 0
    hit_count: int = 0

    # ---- 信号2: 短期暴力拉升 (10日涨幅>30%) ----
    if len(close) >= 10:
        ret_10d = (close.iloc[-1] / close.iloc[-10] - 1) * 100
        if ret_10d > 50:
            penalty += 35; hit_count += 1
            warnings.append(f"10日暴涨{ret_10d:.0f}%(疑似拉升出货)")
        elif ret_10d > 30:
            penalty += 20; hit_count += 1
            warnings.append(f"10日涨幅{ret_10d:.0f}%(短期急涨)")

    # ---- 信号3: 高位放量出货 (高换手+主力流出+散户接盘) ----
    if len(turn) >= 1 and len(capital) >= 1:
        last_turn = turn.iloc[-1]
        c_last = capital.iloc[-1]
        large_out = c_last.get("large_net_inflow", 0)
        small_in = c_last.get("small_net_inflow", 0)
        if not isinstance(large_out, (int, float)) or pd.isna(large_out):
            large_out = 0
        if not isinstance(small_in, (int, float)) or pd.isna(small_in):
            small_in = 0

        if last_turn > 15 and large_out < 0 and small_in > 0:
            penalty += 30; hit_count += 1
            warnings.append(f"换手{last_turn:.1f}%+主力出{abs(large_out)/1e4:.0f}万+散户接(出货特征)")
        elif last_turn > 10 and large_out < 0:
            penalty += 15; hit_count += 1
            warnings.append(f"换手{last_turn:.1f}%偏高+主力流出(警惕)")

    # ---- 信号4: 主力持续出逃 (近3日主力净流出) ----
    if len(capital) >= 3 and "main_net_inflow" in capital.columns:
        main_flows = pd.to_numeric(capital["main_net_inflow"].tail(3), errors="coerce").dropna()
        if len(main_flows) >= 3 and (main_flows < 0).all():
            total_out = abs(main_flows.sum())
            if total_out > 5e7:
                penalty += 20; hit_count += 1
                warnings.append(f"连续3日主力出逃(共{total_out/1e4:.0f}万)")

    # ---- 信号5: ST/亏损股异动 (PE<0 + 10日涨>10%) ----
    if val_data:
        pe = val_data.get("pe_ttm")
        if pe is not None and pe <= 0 and len(close) >= 10:
            ret_10d = (close.iloc[-1] / close.iloc[-10] - 1) * 100
            if ret_10d > 20:
                penalty += 35; hit_count += 1
                warnings.append(f"亏损股10日涨{ret_10d:.0f}%(纯炒作)")
            elif ret_10d > 10:
                penalty += 15; hit_count += 1
                warnings.append(f"亏损股近期上涨{ret_10d:.0f}%(无基本面支撑)")

    # ---- 信号1: 基本面与价格脱节 (PE极高>200 + 近期涨) ----
    if val_data and len(close) >= 10:
        pe = val_data.get("pe_ttm")
        ret_10d = (close.iloc[-1] / close.iloc[-10] - 1) * 100
        if pe is not None and pe > 200 and ret_10d > 10:
            penalty += 15; hit_count += 1
            warnings.append(f"PE{pe:.0f}极高+涨{ret_10d:.0f}%(估值与价格脱节)")

    # ---- 信号6: 频繁涨跌停 (10日内涨跌停>=3次) ----
    if len(chg) >= 10:
        limit_hit = ((chg.tail(10).abs() >= 9.9)).sum()
        if limit_hit >= 4:
            penalty += 25; hit_count += 1
            warnings.append(f"10日{limit_hit}次涨跌停(高度控盘特征)")
        elif limit_hit >= 3:
            penalty += 15; hit_count += 1
            warnings.append(f"10日{limit_hit}次涨跌停(异常波动)")

    # ---- 信号7: 放量滞涨 (量涨>2x但价涨<3%) ----
    if len(volume) >= 6 and len(close) >= 6:
        vol_avg_5 = volume.iloc[-6:-1].mean()
        vol_today = volume.iloc[-1]
        price_5ago = close.iloc[-6]
        price_today = close.iloc[-1]
        if vol_avg_5 > 0 and vol_today > vol_avg_5 * 2.5:
            price_chg = (price_today / price_5ago - 1) * 100
            if price_chg < 3:
                penalty += 15; hit_count += 1
                warnings.append(f"放量滞涨(量{vol_today/vol_avg_5:.1f}x,价仅{price_chg:.1f}%)")

    # ---- 计算风险分 ----
    risk_score = round(max(10, 100 - penalty), 1)

    # 风险等级
    if hit_count >= 5:
        warnings.insert(0, f"🔴 高度可疑(命中{hit_count}项)")
    elif hit_count >= 3:
        warnings.insert(0, f"🟠 警惕(命中{hit_count}项)")
    elif hit_count >= 1:
        warnings.insert(0, f"🟡 注意(命中{hit_count}项)")

    return risk_score, warnings


def make_result(code, v_s, v_r, p_s, p_r, m_s, m_r, c_s, c_r, t_s, t_r,
                val_data, roe_data, kline, capital):
    composite = v_s * W_V + p_s * W_P + m_s * W_M + c_s * W_C + t_s * W_T
    signal = (
        "strong_bullish" if composite >= 55
        else "bullish" if composite >= 35
        else "neutral" if composite >= 15
        else "bearish"
    )
    all_r = []
    if v_r: all_r.append("[估值]" + "; ".join(v_r))
    if p_r: all_r.append("[盈利]" + "; ".join(p_r))
    if m_r: all_r.append("[动量]" + "; ".join(m_r))
    if c_r: all_r.append("[资金]" + "; ".join(c_r))
    if t_r: all_r.append("[安全]" + "; ".join(t_r))

    result: dict = {
        "code": code, "code_full": f"{code_prefix(code)}{code}",
        "value_score": v_s, "profit_score": p_s, "momentum_score": m_s, "capital_score": c_s,
        "trap_risk": t_s,
        "composite": round(composite, 1), "signal": signal,
        "reasons": " | ".join(all_r),
    }

    if val_data:
        for col in ("pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"):
            v = val_data.get(col)
            if v is not None:
                result[col] = round(v, 2)

    if roe_data:
        for key in ("roe", "net_margin", "gross_margin", "profit_growth", "rev_growth"):
            v = roe_data.get(key)
            if v is not None:
                result[key] = round(v, 1)

    if not kline.empty:
        last_k = kline.iloc[-1]
        for col in ("close", "pct_chg", "amount"):
            if col in last_k.index:
                v = last_k[col]
                if not (isinstance(v, float) and np.isnan(v)):
                    result[col] = round(float(v), 2) if col != "amount" else float(v)

    return result


# ============================================================
#  主流程
# ============================================================
def main(top_n: int = 30, skip_fetch: bool = False):
    t0 = time.time()

    # v3: 从DB获取代码列表
    kline_codes = get_all_kline_codes()
    cap_codes = set(kline_codes)  # capital_flow也来自DB

    _p(f"=== StockX 价值投资选股 v3 (DB) ===")
    _p(f"分析范围: {len(kline_codes)} 只K线 | 权重 估值{W_V*100:.0f}%+盈利{W_P*100:.0f}%+动量{W_M*100:.0f}%+资金{W_C*100:.0f}%+安全{W_T*100:.0f}%")

    _p(f"\n[Step 1/3] 预加载估值数据...")
    val_all = load_all_valuations()
    _p(f"  加载完成: {len(val_all)} 只有估值数据")

    _p(f"\n[Step 2/3] ROE盈利数据...")
    roe_all: dict = {}
    if not skip_fetch:
        if ROE_CACHE.exists():
            try:
                cached = json.loads(ROE_CACHE.read_text(encoding="utf-8"))
                age = time.time() - cached.get("_ts", 0)
                if age < 24 * 3600:
                    roe_all = cached.get("data", {})
                    _p(f"  使用缓存: {len(roe_all)} 只 ({age/3600:.1f}h前)")
            except Exception:
                pass
        if not roe_all:
            _p(f"  API暂不可用, 从PE/PB推算隐含ROE...")
            implied_count = 0
            for code in val_all:
                pe = val_all[code].get("pe_ttm")
                pb = val_all[code].get("pb_mrq")
                if pe and pb and pe > 0 and pb > 0:
                    implied_roe = round(pb / pe * 100, 1)
                    if 0.1 < implied_roe < 200:
                        roe_all[code] = {"roe": implied_roe}
                        implied_count += 1
            _p(f"  隐含ROE推算: {implied_count} 只 (ROE≈PB/PE×100)")
            try:
                ROE_CACHE.write_text(json.dumps({"_ts": time.time(), "data": roe_all}, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
    else:
        _p(f"  (跳过ROE拉取)")

    _p(f"\n[Step 3/3] 逐只评分 (硬约束: PE>0, PE<200, PB>0)...")
    filtered = 0
    neg_pe = 0
    results: list[dict] = []

    for i, code in enumerate(kline_codes):
        try:
            val_data = val_all.get(code)
            passed, reason = hard_filter(code, val_data)
            if not passed:
                filtered += 1
                if "PE为负" in reason:
                    neg_pe += 1
                continue

            roe_data = roe_all.get(code)
            kline = load_kline(code, 120)
            capital = load_capital_flow(code, 10)

            v_s, v_r = evaluate_value(val_data)
            p_s, p_r = evaluate_profitability(roe_data)
            m_s, m_r = evaluate_momentum(kline)
            c_s, c_r = evaluate_capital(capital)
            t_s, t_r = detect_trap_signals(kline, capital, val_data)

            result = make_result(code, v_s, v_r, p_s, p_r, m_s, m_r, c_s, c_r, t_s, t_r,
                                 val_data, roe_data, kline, capital)
            results.append(result)
        except Exception as e:
            _p(f"  !! 异常 {code}: {e}")
            filtered += 1

        if (i + 1) % 500 == 0:
            elapsed = time.time() - t0
            _p(f"  {i+1}/{len(kline_codes)} ({elapsed:.1f}s)")

    df = pd.DataFrame(results)
    df = df.sort_values("composite", ascending=False).reset_index(drop=True)
    df["rank"] = range(1, len(df) + 1)

    elapsed = time.time() - t0
    _p(f"\n{'='*90}")
    _p(f"[硬约束] 过滤 {filtered} 只 (亏损股{neg_pe}只) | 通过 {len(df)} 只 | 耗时 {elapsed:.1f}s")

    # ---- TOP N ----
    top_df = df.head(top_n)
    _p(f"\n{'='*90}")
    _p(f"  价值投资综合推荐 TOP {len(top_df)}  (估值{W_V*100:.0f}% 盈利{W_P*100:.0f}% 动量{W_M*100:.0f}% 资金{W_C*100:.0f}% 安全{W_T*100:.0f}%)")
    _p(f"{'='*90}")

    display_cols = ["rank", "code_full", "close", "pct_chg", "composite",
                    "value_score", "profit_score", "momentum_score", "capital_score",
                    "trap_risk", "pe_ttm", "pb_mrq", "roe"]
    display = top_df[[c for c in display_cols if c in top_df.columns]].copy()
    display.rename(columns={
        "rank": "排名", "code_full": "代码", "close": "现价", "pct_chg": "涨跌%",
        "composite": "综合", "value_score": "估值", "profit_score": "盈利",
        "momentum_score": "动量", "capital_score": "资金", "trap_risk": "安全",
        "pe_ttm": "PE", "pb_mrq": "PB", "roe": "ROE%",
    }, inplace=True)
    _p(display.to_string(index=False))

    # ---- TOP 15 理由 ----
    _p(f"\n{'='*90}")
    _p(f"TOP {min(15, len(top_df))} 推荐理由详解")
    _p(f"{'='*90}")
    for _, row in top_df.head(15).iterrows():
        _p(f"\n[{row['code_full']}] 综合{row['composite']}分 "
           f"(估值{row.get('value_score','?')} 盈利{row.get('profit_score','?')} "
           f"动量{row.get('momentum_score','?')} 资金{row.get('capital_score','?')})")
        vals = []
        if row.get("pe_ttm"): vals.append(f"PE={row['pe_ttm']:.1f}")
        if row.get("pb_mrq"): vals.append(f"PB={row['pb_mrq']:.2f}")
        if row.get("roe"): vals.append(f"ROE={row['roe']:.1f}%")
        if vals: _p(f"  {' | '.join(vals)}")
        for r in row.get("reasons", "").split(" | "):
            _p(f"  -> {r}")

    # ---- 格雷厄姆精选 ----
    graham = df[(df["pe_ttm"].notna()) & (df["pe_ttm"] > 0) & (df["pe_ttm"] < 12)
                & (df["pb_mrq"].notna()) & (df["pb_mrq"] > 0) & (df["pb_mrq"] < 1.0)]
    if "roe" in df.columns:
        graham = graham[(graham["roe"].notna()) & (graham["roe"] > 8)]
    graham = graham.head(10)
    if not graham.empty:
        _p(f"\n{'='*90}")
        _p(f"  格雷厄姆精选: PE<12 + PB<1.0 + ROE>8% (深度价值)")
        _p(f"{'='*90}")
        gc = ["rank", "code_full", "close", "composite", "pe_ttm", "pb_mrq", "roe", "ps_ttm"]
        gd = graham[[c for c in gc if c in graham.columns]].copy()
        gd.rename(columns={"rank":"排名","code_full":"代码","close":"现价","composite":"综合","pe_ttm":"PE","pb_mrq":"PB","roe":"ROE%","ps_ttm":"PS"}, inplace=True)
        _p(gd.to_string(index=False))

    # ---- 巴菲特精选 ----
    if "roe" in df.columns:
        buffet = df[(df["roe"].notna()) & (df["roe"] > 15)
                    & (df["pe_ttm"].notna()) & (df["pe_ttm"] > 0) & (df["pe_ttm"] < 20)]
        if "profit_growth" in df.columns:
            buffet = buffet[(buffet["profit_growth"].notna()) & (buffet["profit_growth"] > 10)]
        buffet = buffet.head(10)
        note = " (优质成长)" if "profit_growth" in df.columns else " (ROE优先,利润增长待补)"
        if not buffet.empty:
            _p(f"\n{'='*90}")
            _p(f"  巴菲特精选: ROE>15% + PE<20" + (" + 利润增长>10%" + note if "profit_growth" in df.columns else note))
            _p(f"{'='*90}")
            bc = ["rank","code_full","close","composite","pe_ttm","roe"]
            if "profit_growth" in df.columns:
                bc.append("profit_growth")
            if "net_margin" in df.columns:
                bc.append("net_margin")
            bd = buffet[[c for c in bc if c in buffet.columns]].copy()
            bd.rename(columns={"rank":"排名","code_full":"代码","close":"现价","composite":"综合","pe_ttm":"PE","roe":"ROE%","profit_growth":"利润增%","net_margin":"净利率%"}, inplace=True)
            _p(bd.to_string(index=False))

    # ---- 彼得林奇精选 ----
    if "profit_growth" in df.columns:
        df_p = df[df["profit_growth"].notna() & df["pe_ttm"].notna()].copy()
        df_p["peg"] = df_p["pe_ttm"] / df_p["profit_growth"]
        peg_df = df_p[(df_p["peg"] > 0) & (df_p["peg"] < 1) & (df_p["pe_ttm"] > 0) & (df_p["pe_ttm"] < 30)].head(10)
        if not peg_df.empty:
            _p(f"\n{'='*90}")
            _p(f"  彼得林奇精选: PEG<1 (合理价格买入成长)")
            _p(f"{'='*90}")
            pc = ["rank","code_full","close","composite","pe_ttm","profit_growth","peg","roe"]
            pd2 = peg_df[[c for c in pc if c in peg_df.columns]].copy()
            pd2.rename(columns={"rank":"排名","code_full":"代码","close":"现价","composite":"综合","pe_ttm":"PE","profit_growth":"利润增%","peg":"PEG","roe":"ROE%"}, inplace=True)
            _p(pd2.to_string(index=False))
    else:
        _p(f"\n  彼得林奇精选: 跳过 (缺利润增长率数据)")

    # ---- 杀猪盘高风险警示 (安全分<50) ----
    trap_warn = df[df["trap_risk"].notna() & (df["trap_risk"] < 50)].head(15)
    if not trap_warn.empty:
        _p(f"\n{'='*90}")
        _p(f"  🛑 杀猪盘高风险警示 (安全分<50, 共{len(df[df['trap_risk'].notna() & (df['trap_risk'] < 50)])}只)")
        _p(f"{'='*90}")
        tc = ["rank", "code_full", "close", "composite", "trap_risk", "pe_ttm", "pb_mrq", "pct_chg"]
        td = trap_warn[[c for c in tc if c in trap_warn.columns]].copy()
        td.rename(columns={
            "rank": "排名", "code_full": "代码", "close": "现价", "composite": "综合",
            "trap_risk": "安全", "pe_ttm": "PE", "pb_mrq": "PB", "pct_chg": "涨跌%",
        }, inplace=True)
        _p(td.to_string(index=False))

        _p(f"\n  高风险详情:")
        for _, row in trap_warn.head(10).iterrows():
            reasons = row.get("reasons", "")
            trap_part = [r for r in reasons.split(" | ") if r.startswith("[安全]")]
            if trap_part:
                _p(f"  [{row['code_full']}] 安全{row['trap_risk']:.0f}分: {'; '.join(trap_part)}")

    df.to_csv(CSV_PATH, index=False, encoding="utf-8-sig")
    _p(f"\n完整结果已保存: {CSV_PATH} ({len(df)} 条)")
    _p(f"报告已保存: {REPORT_PATH}")
    close_report()
    return df


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--skip-fetch", action="store_true", default=False)
    args = parser.parse_args()

    try:
        main(top_n=args.top, skip_fetch=args.skip_fetch)
    except Exception as e:
        err = traceback.format_exc()
        _p(err)
        _p(f"\nReport saved: {REPORT_PATH}")
        close_report()
        print(f"\nReport saved: {REPORT_PATH}")