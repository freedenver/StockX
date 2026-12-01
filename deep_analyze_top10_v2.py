"""deep_analyze_top10_v2.py — TOP10 逐只深度诊断报告（估值/技术/资金/风险）

【01 模块定位】
  层归属：v3 架构的**深度分析报告层**（榜单产出后的单票体检，非选股器）。
  上游依赖：`v3_reader.py`（`load_kline` / `load_valuation` / `load_capital_flow`），
           `pandas` / `numpy` 本地指标计算。
  下游：无（终端报告生产者，产物为 `data/deep_analyze_top10_v2_report.txt`）。
  与 `stock_screener_v3.py` 的关系：**只消费榜单结果，不参与评分**。

【02 作用与目的】
  对**硬编码的 10 只标的**（`TOP10_CODES`，当前为 2026-10-26 那期榜单）
  逐只输出五大诊断板块：
    1. **估值历史分位**（PE/PB/PS/PCF 的历史百分位 + 当前所处位置）；
    2. **技术面全指标**（MA/EMA/MACD/RSI/布林带/ATR，见 `compute_*` 系列）；
    3. **资金流向深度**（近 60 日主力资金趋势 + 净流入累计）；
    4. **风险体检**（回撤、波动率、量价背离等）；
    5. **综合诊断**（上述四维的结论汇总）。
  纯本地计算，**不调用任何外部接口**（无网络依赖，可离线复跑）。

【03 输入 / 输出】
  CLI：`python deep_analyze_top10_v2.py`（**无参数**，标的清单硬编码）。
  输入：`stockx.duckdb`（经 `v3_reader` 只读读取）。
  输出：`data/deep_analyze_top10_v2_report.txt`（UTF-8）+ 控制台同步打印。
  退出码：恒 0；单只分析异常被 `except Exception` 捕获并打印 ❌，**不中断其余标的**。

【04 关键口径】
  - **标的清单硬编码**（`TOP10_CODES` + `TOP10_NAMES`）：
    是**某一期榜单的快照**，换期必须手工改代码（见 05 节）；
  - **`load_kline(code, tail=250)`**：默认取近 **250 交易日**（约一年），
    供 MA200 / 年线分位计算；`dropna(subset=["close"])` 剔除无收盘价的行；
  - **`load_valuation(code)` 用 `days=9999`**：**取全部历史估值**，
    用于「5 年 PE 分位」计算（分位需要长样本，故不设窗口）；
  - **`percentile(vals, cur)`**：历史分位 = `小于当前值的样本占比 × 100`，
    **样本不足时不做插值、不填充**（SSM 10-10 fail-closed 精神）；
  - **`compute_*` 指标口径**（全部为标准技术指标定义，自实现无第三方依赖）：
    `MA(n)` 简单均线 / `EMA(n)` 指数均线 / `MACD(12,26,9)` 含 DIF/DEA/柱 /
    `RSI(14)` 相对强弱 / `BOLL(20,2)` 布林带 / `ATR(14)` 真实波幅；
  - **`draw_bar(val, scale=40)`**：控制台 ASCII 条形图（仅展示用，无业务含义）；
  - **`p()` 双写 `report_buf` + `print`**：报告先入内存列表，
    最后由 `main()` 一次性落盘 —— **进程崩溃则报告全丢**（见 05 节）。

【05 限制与已知缺陷】
  - **`TOP10_CODES` / `TOP10_NAMES` 硬编码**：榜单换期需改代码，
    且 `TOP10_NAMES` 与 `TOP10_CODES` **两处需手工保持同步**（漏改则名字错配）；
  - **`main()` 的横幅写死「分析日期: 2026-10-26」「数据源: 本地CSV」**：
    **两处均过期** —— 实际已改读 DuckDB，日期也是旧期，**报告口径说明会误导读者**；
  - **`OUT_DIR = Path("d:/Python/StockX/data")` 硬编码**（违反 PRM 20-10）；
  - **`report_buf` 全内存累积 + 末尾一次性写盘**：中途异常（如 Ctrl+C）
    会**丢失全部已生成内容**（应改流式追加写）；
  - **`except Exception as e` 只打印 `❌ 分析{code}出错`**：**不打印堆栈**，
    排障时无法定位（应 `traceback.format_exc()`）；
  - **`load_valuation(days=9999)` 的魔数**：`9999` 是「取全部」的哨兵值，
    **无命名常量**（违反 PRM 20-40）；
  - **无 `as_of` 参数**：`v3_reader` 取「最新」数据，
    **无法复现历史某日的诊断结论**（point-in-time 缺失）；
  - **`tail=250` 对 MA200 刚好够用但无余量**：停牌/缺数据的标的分位样本可能不足
    **250 根**，均线计算会静默使用更短样本。

【06 维护指引】
  - **必修**：`TOP10_CODES` / `TOP10_NAMES` 改为从 `top10_recommend.py` 的
    输出文件读取（消除硬编码与双份同步负担）。
  - **必修**：横幅里的「分析日期」与「数据源: 本地CSV」改为动态取值
    （当前是**过期文案**，直接误导读者）。
  - **必修**：`OUT_DIR` 改取 `m1_data.config` 常量（PRM 20-10）。
  - **必修**：`report_buf` 改流式写入（每段完成即 flush），避免崩溃丢报告。
  - **必修**：异常分支补 `traceback.format_exc()`。
  - **建议**：加 `--date` / `--codes` 参数，支持任意期榜单与任意标的。
"""
import pandas as pd
import numpy as np
from pathlib import Path
import sys, io, time, warnings
warnings.filterwarnings('ignore')

# v3: 统一从stockx_v3.db读取
from v3_reader import load_kline as _db_load_kline
from v3_reader import load_valuation as _db_load_valuation
from v3_reader import load_capital_flow as _db_load_capital_flow

OUT_DIR = Path("d:/Python/StockX/data")

TOP10_CODES = ["002966", "000685", "600018", "601668", "000030",
               "002352", "000928", "002034", "600064", "002582"]
TOP10_NAMES = {
    "002966": "苏州银行", "000685": "中山公用", "600018": "上港集团",
    "601668": "中国建筑", "000030": "富奥股份", "002352": "顺丰控股",
    "000928": "中钢国际", "002034": "旺能环境", "600064": "南京高科",
    "002582": "好想你",
}

report_buf = []

def p(*args, **kwargs):
    sep = kwargs.get("sep", " ")
    s = sep.join(str(a) for a in args)
    report_buf.append(s)
    print(s, flush=True)


def load_kline(code, tail=250):
    """v3: 从stockx_v3.db读取日K线"""
    df = _db_load_kline(code, days=tail)
    if df.empty:
        return pd.DataFrame()
    for c in ["open", "high", "low", "close", "volume", "amount", "turn", "pct_chg"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    return df


def load_valuation(code):
    """v3: 从stockx_v3.db读取估值数据"""
    df = _db_load_valuation(code, days=9999)
    if df.empty:
        return pd.DataFrame()
    for c in ["pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df.dropna(subset=["pe_ttm", "pb_mrq"], how="all").copy()


def load_capital_flow(code, tail=60):
    """v3: 从stockx_v3.db读取资金流向"""
    df = _db_load_capital_flow(code, days=tail)
    if df.empty:
        return pd.DataFrame()
    for c in ["main_net_inflow", "large_net_inflow", "small_net_inflow",
               "super_large_net_inflow"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df


def percentile(vals, cur):
    clean = [v for v in vals if v is not None and not np.isnan(v) and v > 0]
    if not clean or cur is None or np.isnan(cur) or cur <= 0:
        return None
    return round(sum(1 for v in clean if v <= cur) / len(clean) * 100, 1)


def compute_ma(close, period):
    s = close.dropna()
    if len(s) < period:
        return None
    return round(s.tail(period).mean(), 2)


def compute_ema(close, period):
    s = close.dropna()
    if len(s) < period:
        return None
    return round(s.ewm(span=period, adjust=False).mean().iloc[-1], 2)


def compute_macd_full(close):
    c = close.dropna()
    if len(c) < 35:
        return {}
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    bar = 2 * (dif - dea)
    result = {
        "dif": round(dif.iloc[-1], 4),
        "dea": round(dea.iloc[-1], 4),
        "bar": round(bar.iloc[-1], 4),
    }
    if len(dif) >= 3:
        result["dif_up"] = dif.iloc[-1] > dif.iloc[-2]
        result["golden_cross"] = dif.iloc[-1] > dea.iloc[-1] and dif.iloc[-2] <= dea.iloc[-2]
        result["death_cross"] = dif.iloc[-1] < dea.iloc[-1] and dif.iloc[-2] >= dea.iloc[-2]
        result["bullish"] = dif.iloc[-1] > dea.iloc[-1]
    return result


def compute_rsi(close, period=14):
    c = close.dropna()
    if len(c) < period + 1:
        return None
    delta = c.diff().dropna()
    gain = delta.where(delta > 0, 0).rolling(period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return round(rsi.iloc[-1], 1)


def compute_bollinger(close, period=20, std=2):
    c = close.dropna()
    if len(c) < period:
        return {}
    ma = c.rolling(period).mean()
    s = c.rolling(period).std()
    upper = ma + std * s
    lower = ma - std * s
    return {
        "mid": round(ma.iloc[-1], 2),
        "upper": round(upper.iloc[-1], 2),
        "lower": round(lower.iloc[-1], 2),
        "width": round((upper.iloc[-1] - lower.iloc[-1]) / ma.iloc[-1] * 100, 1),
    }


def compute_atr(df, period=14):
    df = df.copy()
    df["tr"] = np.maximum(
        df["high"] - df["low"],
        np.maximum(
            abs(df["high"] - df["close"].shift(1)),
            abs(df["low"] - df["close"].shift(1))
        )
    )
    atr = df["tr"].dropna().tail(period).mean()
    return round(atr, 2) if not np.isnan(atr) else None


def draw_bar(val, scale=40):
    filled = int(abs(val) / scale * 20)
    filled = min(filled, 20)
    if val >= 0:
        return "█" * filled + "░" * (20 - filled)
    else:
        return "░" * (20 - filled) + "█" * filled


def analyze_one(code, idx):
    name = TOP10_NAMES.get(code, code)
    p(f"\n{'='*90}")
    p(f"  【{idx}】{name} ({code})  深度分析报告")
    p(f"{'='*90}")

    # ====== 1. 数据加载 ======
    kdf = load_kline(code, 250)
    vdf = load_valuation(code)
    cdf = load_capital_flow(code, 60)

    if kdf.empty:
        p(f"\n  ❌ 无K线数据，跳过")
        return

    close = kdf["close"].dropna()
    volume = kdf["volume"].dropna()
    amount = kdf["amount"].dropna()
    turnover = kdf["turn"].dropna() if "turn" in kdf.columns else pd.Series(dtype=float)

    last_close = close.iloc[-1]
    last_date = kdf["date"].iloc[-1] if "date" in kdf.columns else "N/A"
    pct_chg_today = kdf["pct_chg"].iloc[-1] if "pct_chg" in kdf.columns and len(kdf) > 0 else 0

    # ====== 2. 估值深度分析 ======
    p(f"\n  {'─'*80}")
    p(f"  📊 一、估值深度分析 (最新收盘: {last_close:.2f}元 | {last_date})")
    p(f"  {'─'*80}")

    pe_now = None; pb_now = None; ps_now = None; pcf_now = None
    if not vdf.empty:
        last_v = vdf.iloc[-1]
        pe_now = last_v.get("pe_ttm") if pd.notna(last_v.get("pe_ttm")) else None
        pb_now = last_v.get("pb_mrq") if pd.notna(last_v.get("pb_mrq")) else None
        ps_now = last_v.get("ps_ttm") if pd.notna(last_v.get("ps_ttm")) else None
        pcf_now = last_v.get("pcf_ttm") if pd.notna(last_v.get("pcf_ttm")) else None

    # PE历史分位
    if not vdf.empty and "pe_ttm" in vdf.columns:
        pe_all = vdf["pe_ttm"].dropna().tolist()
        pe_pct = percentile(pe_all, pe_now)
        pe_min = min(pe_all) if pe_all else None
        pe_max = max(pe_all) if pe_all else None
        pe_median = np.median(pe_all) if pe_all else None
        p(f"  PE(TTM): {pe_now:.2f}" if pe_now else "  PE(TTM): N/A")
        if pe_pct is not None:
            bar = draw_bar(pe_pct, 100)
            p(f"    历史分位: {pe_pct}% {bar}")
            p(f"    历史区间: {pe_min:.1f} ~ {pe_max:.1f} | 中位数: {pe_median:.1f}")
            if pe_pct < 20:
                p(f"    🔴 深度低估区(分位<20%) - 估值处于历史底部")
            elif pe_pct < 40:
                p(f"    🟠 低估区(分位<40%) - 估值偏低")
            elif pe_pct < 60:
                p(f"    🟡 合理区(分位40-60%) - 估值中性")
            elif pe_pct < 80:
                p(f"    🟢 偏高区(分位>60%) - 估值偏高")
            else:
                p(f"    ⚠️ 高估区(分位>80%) - 估值处于历史高位")

        # PE最近趋势
        if len(pe_all) >= 20:
            pe_1m = pe_all[-20:]
            pe_trend = "↑上升" if pe_1m[-1] > pe_1m[0] * 1.05 else ("↓下降" if pe_1m[-1] < pe_1m[0] * 0.95 else "→走平")
            p(f"    近1月PE趋势: {pe_trend} ({pe_1m[0]:.1f}→{pe_1m[-1]:.1f})")

    # PB分析
    if pb_now is not None:
        p(f"\n  PB(MRQ): {pb_now:.2f}")
        if pb_now < 1.0:
            p(f"    🔴 破净(PB<1)! 折价{pb_now*100:.0f}%交易")
        if not vdf.empty and "pb_mrq" in vdf.columns:
            pb_all = vdf["pb_mrq"].dropna().tolist()
            pb_pct = percentile(pb_all, pb_now)
            if pb_pct is not None:
                p(f"    历史分位: {pb_pct}%")

    # PS / PCF
    metrics_line = []
    if ps_now is not None:
        metrics_line.append(f"PS={ps_now:.2f}")
        if ps_now < 0.5:
            metrics_line.append("(极低)")
    if pcf_now is not None and pcf_now > 0:
        metrics_line.append(f"PCF={pcf_now:.1f}")
    if metrics_line:
        p(f"\n  辅助估值: {' | '.join(metrics_line)}")

    # ====== 3. 技术面全维度分析 ======
    p(f"\n  {'─'*80}")
    p(f"  📈 二、技术面分析")
    p(f"  {'─'*80}")

    # 均线系统
    ma5 = compute_ma(close, 5)
    ma10 = compute_ma(close, 10)
    ma20 = compute_ma(close, 20)
    ma60 = compute_ma(close, 60)
    ma120 = compute_ma(close, 120)
    ma250 = compute_ma(close, 250)

    p(f"  均线系统:")
    ma_lines = []
    for tag, ma in [("MA5", ma5), ("MA10", ma10), ("MA20", ma20),
                     ("MA60", ma60), ("MA120", ma120), ("MA250", ma250)]:
        if ma is not None:
            pos = "线上✓" if last_close > ma else "线下✗"
            ma_lines.append(f"{tag}={ma:.2f}({pos})")
    p(f"    现价={last_close:.2f} | " + " | ".join(ma_lines[:3]))
    if len(ma_lines) > 3:
        p(f"              | " + " | ".join(ma_lines[3:]))

    # 均线排列
    mas = [(5, ma5), (10, ma10), (20, ma20), (60, ma60)]
    valid_mas = [(p, m) for p, m in mas if m is not None]
    if len(valid_mas) >= 3:
        values = [v for _, v in valid_mas]
        if all(values[i] > values[i+1] for i in range(len(values)-1)):
            p(f"    均线排列: 🟢 多头排列(短均>长均) - 趋势向好")
        elif all(values[i] < values[i+1] for i in range(len(values)-1)):
            p(f"    均线排列: 🔴 空头排列(短均<长均) - 趋势偏弱")
        else:
            p(f"    均线排列: 🟡 交织状态 - 方向不明")

    # MACD
    macd = compute_macd_full(close)
    if macd:
        bar_sign = "🔴负" if macd.get("bar", 0) < 0 else "🟢正"
        p(f"\n  MACD指标:")
        p(f"    DIF={macd['dif']:.4f} | DEA={macd['dea']:.4f} | BAR={macd.get('bar',0):.4f}({bar_sign})")
        if macd.get("golden_cross"):
            p(f"    🟢 金叉信号!(DIF上穿DEA) - 买入信号")
        elif macd.get("death_cross"):
            p(f"    🔴 死叉信号!(DIF下穿DEA) - 卖出信号")
        elif macd.get("bullish"):
            p(f"    🟢 DIF在DEA上方 - 多头格局")
        else:
            p(f"    🔴 DIF在DEA下方 - 空头格局")
        if macd.get("dif_up"):
            p(f"    DIF方向: ↑上行")
        else:
            p(f"    DIF方向: ↓下行")

    # RSI
    rsi_val = compute_rsi(close)
    if rsi_val is not None:
        p(f"\n  RSI(14): {rsi_val:.1f}")
        if rsi_val < 30:
            p(f"    🔴 超卖区(RSI<30) - 可能反弹")
        elif rsi_val < 40:
            p(f"    🟠 偏弱区(RSI 30-40)")
        elif rsi_val < 60:
            p(f"    🟡 中性区(RSI 40-60)")
        elif rsi_val < 70:
            p(f"    🟢 偏强区(RSI 60-70)")
        else:
            p(f"    ⚠️ 超买区(RSI>70) - 警惕回调")

    # 布林带
    boll = compute_bollinger(close)
    if boll:
        pos_in_band = (last_close - boll["lower"]) / (boll["upper"] - boll["lower"]) * 100 if boll["upper"] != boll["lower"] else 50
        p(f"\n  布林带(20,2):")
        p(f"    上轨={boll['upper']:.2f} | 中轨={boll['mid']:.2f} | 下轨={boll['lower']:.2f}")
        p(f"    带宽={boll['width']}% | 现价位置: 带内{pos_in_band:.0f}%")
        if last_close > boll["upper"]:
            p(f"    ⚠️ 突破上轨! 短期可能超买")
        elif last_close < boll["lower"]:
            p(f"    🔴 跌破下轨! 短期可能超卖")
        elif last_close > boll["mid"]:
            p(f"    🟢 中轨上方 - 偏强")
        else:
            p(f"    🔴 中轨下方 - 偏弱")

    # 成交量分析
    if len(volume) >= 5:
        vol5_avg = volume.tail(5).mean()
        vol20_avg = volume.tail(20).mean() if len(volume) >= 20 else vol5_avg
        vol60_avg = volume.tail(60).mean() if len(volume) >= 60 else vol20_avg
        vol_ratio_5 = vol5_avg / vol20_avg if vol20_avg > 0 else 1
        vol_ratio_60 = vol5_avg / vol60_avg if vol60_avg > 0 else 1
        p(f"\n  成交量分析:")
        p(f"    近5日均量 / 近20日均量 = {vol_ratio_5:.2f}x")
        p(f"    近5日均量 / 近60日均量 = {vol_ratio_60:.2f}x")
        if vol_ratio_5 > 1.5:
            p(f"    🔥 近期明显放量 - 资金关注度提升")
        elif vol_ratio_5 < 0.5:
            p(f"    📉 近期明显缩量 - 交投清淡")
        else:
            p(f"    → 量能正常")

    # ATR / 波动率
    atr = compute_atr(kdf)
    if atr and last_close > 0:
        atr_pct = atr / last_close * 100
        p(f"\n  波动率指标:")
        p(f"    ATR(14)={atr:.2f} | 日波动率={atr_pct:.1f}%")

    # 涨跌幅统计
    if "pct_chg" in kdf.columns:
        chg = kdf["pct_chg"].dropna()
        if len(chg) >= 5:
            p5d = (close.iloc[-1] / close.iloc[-6] - 1) * 100 if len(close) >= 6 else None
            p10d = (close.iloc[-1] / close.iloc[-11] - 1) * 100 if len(close) >= 11 else None
            p20d = (close.iloc[-1] / close.iloc[-21] - 1) * 100 if len(close) >= 21 else None
            p60d = (close.iloc[-1] / close.iloc[-61] - 1) * 100 if len(close) >= 61 else None
            p(f"\n  阶段涨跌幅:")
            parts = []
            if p5d is not None: parts.append(f"5日: {p5d:+.2f}%")
            if p10d is not None: parts.append(f"10日: {p10d:+.2f}%")
            if p20d is not None: parts.append(f"20日: {p20d:+.2f}%")
            if p60d is not None: parts.append(f"60日: {p60d:+.2f}%")
            p(f"    {' | '.join(parts)}")

            # 最大回撤
            if len(close) >= 60:
                peak = close.iloc[-60:].expanding().max()
                dd = (close.iloc[-60:] / peak - 1) * 100
                max_dd = dd.min()
                p(f"    近60日最大回撤: {max_dd:.2f}%")

    # 换手率
    if len(turnover) > 0 and turnover.iloc[-1] > 0:
        p(f"\n  换手率: {turnover.iloc[-1]:.2f}%")
        if turnover.iloc[-1] > 10:
            p(f"    ⚠️ 高换手(>10%) - 筹码交换激烈")
        elif turnover.iloc[-1] > 5:
            p(f"    🟠 中高换手(5-10%) - 交投活跃")
        elif turnover.iloc[-1] > 1:
            p(f"    → 正常换手(1-5%)")
        else:
            p(f"    📉 低换手(<1%) - 交投冷清")

    # ====== 4. 资金流向深度分析 ======
    p(f"\n  {'─'*80}")
    p(f"  💰 三、资金流向深度分析")
    p(f"  {'─'*80}")

    if not cdf.empty:
        main_col = None
        for col in ["main_net_inflow", "large_net_inflow"]:
            if col in cdf.columns:
                main_col = col
                break
        large_col = "large_net_inflow" if "large_net_inflow" in cdf.columns else None
        small_col = "small_net_inflow" if "small_net_inflow" in cdf.columns else None
        super_col = "super_large_net_inflow" if "super_large_net_inflow" in cdf.columns else None

        if main_col:
            flows = cdf[main_col].dropna().tail(20)
            if len(flows) > 0:
                # 当日
                today_flow = flows.iloc[-1] if len(flows) > 0 else 0
                p(f"  主力资金流向:")
                p(f"    当日: {today_flow/1e4:+.0f}万 {'🟢流入' if today_flow>0 else '🔴流出'}")

                # 近5/10/20日累计
                flow_5d = flows.tail(5).sum()
                flow_10d = flows.tail(10).sum() if len(flows) >= 10 else flow_5d
                flow_20d = flows.tail(20).sum() if len(flows) >= 20 else flow_5d
                p(f"    累计:")
                p(f"      近5日: {flow_5d/1e4:+.0f}万")
                p(f"      近10日: {flow_10d/1e4:+.0f}万")
                p(f"      近20日: {flow_20d/1e4:+.0f}万")

                # 持续流入/流出天数
                pos_days = (flows > 0).sum()
                neg_days = (flows < 0).sum()
                total_days = len(flows)
                p(f"    近20日流向统计: 流入{pos_days}天 / 流出{neg_days}天")
                if pos_days >= int(total_days * 0.7):
                    p(f"    🟢 主力持续流入占比高({pos_days/total_days*100:.0f}%)")
                elif neg_days >= int(total_days * 0.7):
                    p(f"    🔴 主力持续流出占比高({neg_days/total_days*100:.0f}%)")

                # 近期趋势
                if len(flows) >= 10:
                    recent5 = flows.tail(5).sum()
                    prev5 = flows.iloc[-10:-5].sum()
                    if recent5 > prev5 and recent5 > 0:
                        p(f"    🟢 近5日流入加速(vs前5日)")
                    elif recent5 < prev5 and recent5 < 0:
                        p(f"    🔴 近5日流出加速(vs前5日)")

                # 大单 vs 小单对比
                if large_col and small_col:
                    large_recent = cdf[large_col].dropna().tail(5).sum()
                    small_recent = cdf[small_col].dropna().tail(5).sum()
                    p(f"\n  大单vs小单(近5日):")
                    p(f"    大单累计: {large_recent/1e4:+.0f}万 | 小单累计: {small_recent/1e4:+.0f}万")
                    if large_recent > 0 and small_recent < 0:
                        p(f"    🟢 主力吸筹+散户出逃 - 标准建仓形态")
                    elif large_recent < 0 and small_recent > 0:
                        p(f"    🔴 主力出逃+散户接盘 - 出货信号!")
                    elif large_recent > 0 and small_recent > 0:
                        p(f"    🟢 主力散户一致做多")
                    elif large_recent < 0 and small_recent < 0:
                        p(f"    🔴 主力散户一致做空")

    else:
        p(f"  ⚠️ 暂无资金流向数据")

    # ====== 5. 风险体检 ======
    p(f"\n  {'─'*80}")
    p(f"  🛡️ 四、风险体检")
    p(f"  {'─'*80}")

    risk_count = 0
    risks = []

    # 1. PE风险
    if pe_now is not None:
        if pe_now > 100 and pe_now < 200:
            risk_count += 1
            risks.append(f"PE偏高({pe_now:.1f})")
        if pe_now <= 0:
            risk_count += 1
            risks.append("PE为负(亏损)")

    # 2. 短期急涨
    if len(close) >= 10:
        p10d_val = (close.iloc[-1] / close.iloc[-11] - 1) * 100 if len(close) >= 11 else None
        if p10d_val and p10d_val > 30:
            risk_count += 1
            risks.append(f"10日暴涨{p10d_val:.0f}% - 追高风险")

    # 3. 换手率异常
    if len(turnover) > 0:
        if turnover.iloc[-1] > 15:
            risk_count += 1
            risks.append(f"换手率{turnover.iloc[-1]:.1f}%过高")

    # 4. RSI超买
    if rsi_val and rsi_val > 80:
        risk_count += 1
        risks.append(f"RSI超买({rsi_val:.0f})")

    # 5. 破净
    if pb_now and pb_now < 0.5:
        risk_count += 1
        risks.append(f"PB极低({pb_now:.2f}) - 资产质量存疑")

    # 6. 资金持续流出
    if not cdf.empty and main_col:
        flows = cdf[main_col].dropna().tail(10)
        if len(flows) >= 10 and (flows < 0).sum() >= 8:
            risk_count += 1
            risks.append("主力资金持续流出10天以上")

    # 7. 60日回撤大
    if len(close) >= 60:
        peak60 = close.iloc[-60:].max()
        dd60 = (close.iloc[-1] / peak60 - 1) * 100
        if dd60 < -30:
            risk_count += 1
            risks.append(f"60日回撤{dd60:.0f}% - 深度套牢风险")

    if risk_count == 0:
        p(f"  ✅ 未检测到明显风险信号 — 安全")
    else:
        p(f"  ⚠️ 共检出 {risk_count} 项风险信号:")
        for i, r in enumerate(risks, 1):
            p(f"    {i}. {r}")

    # ====== 6. 综合诊断 ======
    p(f"\n  {'─'*80}")
    p(f"  🏷️ 五、综合诊断")
    p(f"  {'─'*80}")

    # 估值评级
    if pe_now and pe_now < 8:
        val_grade = "A+ 极深度价值"
    elif pe_now and pe_now < 12:
        val_grade = "A 深度价值"
    elif pe_now and pe_now < 15:
        val_grade = "B+ 价值低估"
    elif pe_now and pe_now < 20:
        val_grade = "B 合理低估"
    elif pe_now and pe_now < 35:
        val_grade = "C 估值合理"
    else:
        val_grade = "D 估值偏高"

    # 技术评级
    tech_signals = 0
    if ma5 and last_close > ma5: tech_signals += 1
    if ma20 and last_close > ma20: tech_signals += 1
    if macd and macd.get("bullish"): tech_signals += 1
    if rsi_val and 30 <= rsi_val <= 70: tech_signals += 1
    if macd and macd.get("golden_cross"): tech_signals += 2

    if tech_signals >= 5:
        tech_grade = "A 强势多头"
    elif tech_signals >= 3:
        tech_grade = "B 偏多"
    elif tech_signals >= 1:
        tech_grade = "C 震荡"
    else:
        tech_grade = "D 偏空"

    # 资金评级
    if not cdf.empty and main_col:
        flows = cdf[main_col].dropna().tail(10)
        if len(flows) >= 10:
            pos_ratio = (flows > 0).sum() / len(flows)
            flow_sum = flows.sum()
            if pos_ratio >= 0.7 and flow_sum > 0:
                fund_grade = "A 主力持续吸纳"
            elif pos_ratio >= 0.5:
                fund_grade = "B 资金中性偏多"
            elif pos_ratio >= 0.3:
                fund_grade = "C 资金分歧"
            else:
                fund_grade = "D 主力持续出逃"
        else:
            fund_grade = "N/A"
    else:
        fund_grade = "N/A(无数据)"

    p(f"  估值评级: {val_grade}")
    p(f"  技术评级: {tech_grade}")
    p(f"  资金评级: {fund_grade}")
    p(f"  风险评级: {'✅低风险' if risk_count == 0 else f'⚠️中等风险({risk_count}项)' if risk_count <= 2 else f'🔴较高风险({risk_count}项)'}")

    # 综合建议
    p(f"\n  📋 综合建议:")
    signals = []
    if pe_now and pe_now < 10 and pb_now and pb_now < 1:
        signals.append("深度价值标的，估值极具安全边际")
    if macd and macd.get("golden_cross"):
        signals.append("MACD金叉，技术上出现买入信号")
    if not cdf.empty and main_col:
        flows = cdf[main_col].dropna().tail(5)
        if len(flows) >= 3 and flows.sum() > 0:
            signals.append("主力近期持续净流入，资金面支撑")
    if rsi_val and rsi_val < 30:
        signals.append("RSI超卖，技术性反弹概率大")
    if pb_now and pb_now < 0.8:
        signals.append("深度破净，资产价值被市场严重低估")
    if len(close) >= 20:
        p20d_v = (close.iloc[-1] / close.iloc[-21] - 1) * 100
        if p20d_v < -15:
            signals.append(f"20日跌幅{p20d_v:.0f}%，中期超跌存在反弹需求")

    if not signals:
        signals.append("当前无显著多空信号，建议观望等待更明确入场时机")

    for i, s in enumerate(signals, 1):
        p(f"    {i}. {s}")

    # 关键支撑/压力位
    p(f"\n  关键技术位:")
    if ma20: p(f"    MA20支撑/压力: {ma20:.2f}")
    if ma60: p(f"    MA60支撑/压力: {ma60:.2f}")
    if ma120: p(f"    MA120支撑/压力: {ma120:.2f}")


def main():
    p("""
╔══════════════════════════════════════════════════════════╗
║    StockX TOP10 深度逐只分析报告 (v2)                    ║
║    分析日期: 2026-10-26                                 ║
║    数据源: 本地CSV (估值+K线+资金流向)                    ║
╚══════════════════════════════════════════════════════════╝
""")
    p("  TOP10 股票清单:")
    for i, code in enumerate(TOP10_CODES, 1):
        p(f"    {i:2d}. {code} {TOP10_NAMES[code]}")

    for i, code in enumerate(TOP10_CODES, 1):
        try:
            analyze_one(code, i)
        except Exception as e:
            p(f"\n  ❌ 分析{code}出错: {e}")

    # 保存报告
    report_text = "\n".join(report_buf)
    report_path = OUT_DIR / "deep_analyze_top10_v2_report.txt"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report_text)
    p(f"\n\n{'='*90}")
    p(f"  报告已保存: {report_path}")
    p(f"{'='*90}")


if __name__ == "__main__":
    main()