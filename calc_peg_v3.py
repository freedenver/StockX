"""calc_peg_v3.py — PEG 计算 v4：JOIN daily_kline + daily_valuation，写入 peg_valuation

【01 模块定位】
  层归属：M3 因子层的「PEG 派生指标」计算脚本（读 DuckDB → 写 DuckDB + CSV）。
  上游依赖：`stockx.db.get_connection`（**唯一连接入口**，PRM 20-10）、
           `stockx.m1_data.views.ensure_views`（视图建好后才有 `daily_kline`
           / `daily_valuation` 这两个 SQLite 风格表名）、`stockx.sqlite_mirror`。
  下游引用：`sync_all.py` 第 8 步；`export_recommend_csv.py` /
           `stock_recommend_v2.py` 读 `peg_valuation` 的 `peg` / `eps_yoy`。

【02 作用与目的】
  给全市场算一个 **PEG = PE_TTM / 净利润增长率(%)**，写入：
    1. `data/csv/a_peg_valuation.csv`（`utf-8-sig`，人看 + 备份）；
    2. DuckDB `peg_valuation`（主键 `symbol + calc_date`，程序读）。

  **净利润增长率怎么估（本模块最关键的近似口径）**：
    没有真实的 EPS 同比数据源，故用 **PE 变化率**反推盈利增长：
      `盈利增长率 ≈ (PE_old - PE_now) / PE_now + 价格变化率`
    直觉：PE = 价格 / EPS，若 PE 下降而价格不变或上涨，说明 EPS 在增长。
    再乘经验权重：`pe_implied_earnings_growth * 100 + price_change * 50`，
    最后**截断到 [-50%, 200%]**（防止极端值污染 PEG）。

  **v4 (2026-10-29) 修复的 schema 漂移**：
    K 线（腾讯 API）不再含 `pe_ttm` / `pb_mrq`，改为
    **LEFT JOIN `daily_valuation`** 取值，匹配合并后的实际表结构。
    （v3 直接从 K 线表取 PE/PB，JOIN 前会取到全 NULL。）

【03 输入 / 输出】
  输入：`daily_kline`（`date/close`）、`daily_valuation`（`pe_ttm/pb_mrq`），
       取 `daily_valuation WHERE pe_ttm > 0` 的 DISTINCT 代码为计算集。
  输出：`a_peg_valuation.csv`（列 `code/pe_ttm/close/growth_rate/peg`）
       + `peg_valuation` 表（列 `symbol/calc_date/peg/eps_yoy/latest_eps`）
       + 控制台统计（均值/中位数/PEG 分档计数/最低 10 只）。
  退出码：恒 0（无返回值；异常被内部吞掉）。

【04 关键口径】
  - **样本量双闸门**：先要求 `len(df) >= 250`，剔除无效 PE/PB 后
    再要求 `len(df) >= 200` —— 不足即返回 `None`（**fail-closed**，SSM 10-10）；
  - **`df = df[(pe_ttm > 0) & (pb_mrq > 0)]`**：负 PE / 负 PB 直接剔除（SSM C1）；
  - **异常价格过滤**：`close` 落在 `[中位数 × 0.01, 中位数 × 100]` 之外即剔除
    （防拆股未复权产生的假价格）；
  - **「一年前」取 `len(df) - 200` 行**：按**有效样本行数**回退 200 行，
    不是按自然日回退 365 天 —— 停牌多的股票实际回退窗口会超过一年；
  - **`estimated_growth <= 1` 直接返回 None**：只保留正增长（≥1%）；
  - **`latest_eps = close / pe_ttm`**：由价格与 PE 反推 EPS（保留 4 位）；
  - **`calc_date` 取 `datetime.now()` 的日期**：**不是**行情基准日 ——
    非交易时段跑出的 `calc_date` 会与最新 K 线日不一致；
  - **`INSERT OR REPLACE`**：同 `symbol + calc_date` 覆盖，故重跑幂等；
  - **CSV 与 DB 双写**：先写 CSV 再写 DB，DB 失败时 CSV 已落盘（部分成功）。

【05 限制与已知缺陷】
  - **增长率是「PE 反推」的近似值，不是真实净利润同比（根本性局限）**：
    PE 同时受价格与 EPS 影响，`price_change * 50` 的 0.5 权重纯经验值，
    **无实证校准**；对分红送股、增发、并表等情形会给出失真增长率。
  - **`except Exception: return None` 吞掉所有错误**：SQL 失败、数据异常、
    除零全部变成「无数据」，**与「该股不该入选」不可区分**；
  - **`err` 计数器从未自增**（`ok/nodata/err` 中 `err` 恒 0，日志误导）；
  - **`calc_date` 用系统当前日**：周末/节假日跑批会把 `calc_date` 写成非交易日，
    下游若按日期 JOIN 会取不到；
  - **`pe_old` 取自 200 行前的 PE**：若该行 PE 恰好是极端值（如 300），
    增长率会被放大到截断上限 200%，PEG 失真；
  - **`latest_eps` 用 `peg_df["pe_ttm"]` 但 CSV 列名是 `pe_ttm`**，
    而 `growth_rate` 映射到 `eps_yoy` —— **列名与语义不一致**
    （`eps_yoy` 实际存的是「估算增长率%」，不是 EPS 同比）；
  - **`mirror_dataframe` 失败被同一个 `except` 捕获**：SQLite 镜像失败会
    连带吞掉「DuckDB 写入成功」的日志（日志只打异常）；
  - **无 `if __name__ == "__main__"` 保护**：文件末尾直接 `main()`；
  - **全市场逐只 `fetchdf`**：约 5000 次独立查询，无批量优化（耗时主要在此）；
  - **`PEG_FILE` 路径硬编码** `d:/Python/StockX/...`（违反 PRM 20-10 的路径约定）。

【06 维护指引】
  - **必修**：`calc_date` 改为取 `daily_kline` 的 `MAX(date)`（行情基准日），
    与 `export_recommend_csv.py` 的 `trade_date` 口径对齐。
  - **必修**：`err` 计数接上（区分「异常」与「无数据」）。
  - 若有真实 EPS 同比数据源（如 `financials_raw` 的 `eps_yoy`）→
    **应替换** PE 反推法，这是本模块最大的精度改进点。
  - 阈值 `[-50, 200]`、权重 `*100` / `*50`、样本下限 250/200
    → 按 PRM 20-40 **应**提为模块顶部常量。
  - 变更口径 → 记录 `docs/CHANGELOG.md`（PRM 10-10）。
"""
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
import numpy as np

from stockx.db import get_connection
from stockx.sqlite_mirror import mirror_dataframe
from stockx.m1_data.views import ensure_views

PEG_FILE = Path("d:/Python/StockX/data/csv/a_peg_valuation.csv")

def _connect():
    return get_connection()

def log(msg):
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {msg}", flush=True)

def calc_peg_for_stock(code, conn=None):
    """计算PEG = PE_TTM / 净利润增长率
    
    净利润增长率估算方法：
    - 使用PE变化率来估算盈利增长
    - PE = 价格 / 每股收益，如果PE下降而价格不变或上升，说明盈利在增长
    - 结合PB变化来验证
    v4: JOIN daily_kline + daily_valuation 取值
    """
    own = conn is None
    try:
        if own:
            conn = _connect()
        df = conn.execute("""
            SELECT k.date, k."close", v.pe_ttm, v.pb_mrq
            FROM daily_kline k
            LEFT JOIN daily_valuation v ON k.code = v.code AND k.date = v.date
            WHERE k.code = ?
            ORDER BY k.date ASC
        """, [code]).fetchdf()
        if own:
            conn.close()

        if df.empty or len(df) < 250:
            return None

        # Drop rows without PE/PB data (valuation may not cover every date)
        df = df.dropna(subset=['pe_ttm', 'pb_mrq'])
        df = df[(df['pe_ttm'] > 0) & (df['pb_mrq'] > 0)]
        # Filter out obviously bad close prices (stock-split artifacts: >100x median)
        median_close = df['close'].median()
        if median_close > 0:
            df = df[(df['close'] > median_close * 0.01) & (df['close'] < median_close * 100)]

        if df.empty or len(df) < 200:
            return None

        # Get latest and one-year-ago (using last valid PE row)
        latest = df.iloc[-1]
        old_idx = max(0, len(df) - 200)
        old = df.iloc[old_idx]
        
        pe_now = latest.get("pe_ttm")
        pb_now = latest.get("pb_mrq")
        close_now = latest.get("close")
        
        pe_old = old.get("pe_ttm")
        pb_old = old.get("pb_mrq")
        close_old = old.get("close")
        
        # 检查数据有效性
        if (pd.isna(pe_now) or pd.isna(pb_now) or pd.isna(close_now) or
            pd.isna(pe_old) or pd.isna(pb_old) or pd.isna(close_old)):
            return None
        
        if pe_now <= 0 or pe_old <= 0 or close_old <= 0:
            return None
        
        # 计算价格变化率
        price_change = (close_now - close_old) / close_old if close_old > 0 else 0
        
        # PE变化率反映盈利增长
        # 如果PE从20降到15，说明盈利增长了约33%
        # 公式：盈利增长率 = (PE_old - PE_now) / PE_now + 价格变化率
        pe_implied_earnings_growth = (pe_old - pe_now) / pe_now if pe_now > 0 else 0
        
        # 综合估算净利润增长率（年化）
        # PE变化反映的盈利增长 + 价格变化反映的市场预期
        estimated_growth = pe_implied_earnings_growth * 100 + price_change * 50
        
        # 限制在合理范围内（-50%到200%）
        estimated_growth = max(-50, min(200, estimated_growth))
        
        # 只保留正增长的股票
        if estimated_growth <= 1:  # 至少1%的增长率
            return None
        
        # 计算PEG
        peg = pe_now / estimated_growth
        
        return {
            "code": code,
            "pe_ttm": round(float(pe_now), 2),
            "close": round(float(close_now), 2),
            "growth_rate": round(float(estimated_growth), 2),
            "peg": round(float(peg), 2),
        }
    except Exception as e:
        return None

def main():
    t0 = time.time()
    log("=" * 60)
    log("PEG计算 v4 — JOIN daily_kline + daily_valuation")
    log("=" * 60)
    
    # v3: 从数据库获取所有有K线数据的股票代码
    ensure_views()
    conn = _connect()
    rows = conn.execute(
        "SELECT DISTINCT code FROM daily_valuation WHERE pe_ttm > 0 ORDER BY code"
    ).fetchall()
    kline_codes = [r[0] for r in rows]

    log(f"\n[现状]")
    log(f"  有PE数据股票数: {len(kline_codes)}")
    
    # 计算PEG
    log(f"\n[开始计算PEG] ({len(kline_codes)}只)...")
    peg_results = []
    ok = nodata = err = 0
    
    for i, code in enumerate(kline_codes):
        peg = calc_peg_for_stock(code, conn)
        if peg:
            peg_results.append(peg)
            ok += 1
        else:
            nodata += 1
        
        if (i + 1) % 500 == 0:
            elapsed = time.time() - t0
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            eta = (len(kline_codes) - i - 1) / speed if speed > 0 else 0
            log(f"  [{i+1}/{len(kline_codes)}] ok={ok} nodata={nodata} err={err} eta={eta:.0f}s")
    
    if peg_results:
        peg_df = pd.DataFrame(peg_results)
        PEG_FILE.parent.mkdir(parents=True, exist_ok=True)
        peg_df.to_csv(PEG_FILE, index=False, encoding="utf-8-sig")
        
        # 写入 DuckDB 的 peg_valuation 实表（主键 symbol + calc_date）
        try:
            today = datetime.now().strftime('%Y-%m-%d')
            out_df = pd.DataFrame({
                "symbol": peg_df["code"],
                "calc_date": today,
                "peg": peg_df["peg"],
                "eps_yoy": peg_df["growth_rate"],
                "latest_eps": [
                    round(r["close"] / r["pe_ttm"], 4) if r.get("pe_ttm", 0) > 0 else None
                    for _, r in peg_df.iterrows()
                ],
            })
            out_df["calc_date"] = pd.to_datetime(out_df["calc_date"]).dt.date
            conn.register("_peg_batch", out_df)
            conn.execute(
                "INSERT OR REPLACE INTO peg_valuation "
                "(symbol, calc_date, peg, eps_yoy, latest_eps) "
                "SELECT symbol, calc_date, peg, eps_yoy, latest_eps FROM _peg_batch"
            )
            conn.unregister("_peg_batch")
            mirror_dataframe("peg_valuation", out_df)
            log(f"  写入 stockx.duckdb peg_valuation: {len(peg_results)}行")
        except Exception as e:
            log(f"  写入DB异常: {e}")
        
        log(f"\n[PEG计算完成]")
        log(f"  有效PEG: {len(peg_results)}")
        log(f"  保存至: {PEG_FILE}")
        log(f"\nPEG统计:")
        log(f"  平均PEG: {peg_df['peg'].mean():.2f}")
        log(f"  中位数PEG: {peg_df['peg'].median():.2f}")
        log(f"  PEG<1 (低估): {len(peg_df[peg_df['peg'] < 1])}")
        log(f"  1<=PEG<=2 (合理): {len(peg_df[(peg_df['peg'] >= 1) & (peg_df['peg'] <= 2)])}")
        log(f"  PEG>2 (高估): {len(peg_df[peg_df['peg'] > 2])}")
        
        # 显示前10低PEG股票
        log(f"\nPEG最低的10只股票:")
        top10 = peg_df.nsmallest(10, 'peg')
        for _, row in top10.iterrows():
            log(f"  {row['code']} PE={row['pe_ttm']:.1f} 增长率={row['growth_rate']:.1f}% PEG={row['peg']:.2f}")
    else:
        log("\n[PEG计算完成] 无有效数据")

    conn.close()
    elapsed = time.time() - t0
    log(f"\n{'=' * 60}")
    log(f"同步完成 | 总耗时: {elapsed:.0f}s")

if __name__ == "__main__":
    main()