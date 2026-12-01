"""sync_valuation_dc.py — 用东财 datacenter 分页接口按交易日补齐全市场估值 CSV

【01 模块定位】
  层归属：M1 数据层的**估值 CSV 补数**脚本（只写 `data/csv/a_valuation/`，不入库）。
  上游依赖：东财 `datacenter-web.eastmoney.com/api/data/v1/get`（`RPT_VALUEANALYSIS_DET`）、
           本地已有 `a_valuation/*.csv`（作为**写入白名单**）。
  下游引用：`sync_to_v3.py`（估值 CSV → `valuation` 表）、
           估值分位计算（SSM C4 依赖 5 年 PE 历史）。

【02 作用与目的】
  解决 `sync_valuation_em.py` 的**风控瓶颈**：
  后者走 `push2.eastmoney.com` **逐只请求**（5700 只 = 5700 个请求），
  IP 被风控时整批失败。datacenter 接口**按交易日分页**：
  `pageSize=500` 时全市场 5,500 只只需 **12 个请求**，快两个数量级，
  且几乎不触发限流。

  **写入范围严格受限**：只补「**CSV 已存在**且该交易日缺失」的股票
  （`upsert` 开头 `if not path.exists(): return False`）。
  这不是遗漏，而是**刻意的白名单语义** —— CSV 文件存在 = 该股已被纳入估值覆盖范围；
  不存在则说明该股不在本次补数范围内（如退市/北交所/停牌股）。

  已存在的日期**不覆盖**（`if (df['date'].astype(str) == date).any(): return False`），
  可反复执行（幂等）。

【03 输入 / 输出】
  CLI：`python sync_valuation_dc.py 2026-11-03`（**位置参数，必填**）。
  输出：原地改写 `a_valuation/{code}.csv`（追加一行 + 按日期排序去重）。
  退出码：`0` 成功 / `1` 该日无数据（未发布）/ `2` 缺参数。

【04 关键口径】
  - **`COLS = 'SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,PCF_OCF_TTM'`**：
    显式列裁剪，只取需要的 4 个估值字段（`PCF_OCF_TTM` → 本地列名 `pcf_ttm`）；
  - **`filter=(TRADE_DATE='{date}')`**：按交易日过滤，**服务端分页**，
    `pages` 由接口返回，客户端循环取完；
  - **`PAGE = 500`**：单页 500 条（接口上限附近，兼顾速度与稳定性）；
  - **`time.sleep(1.2)` 页间退避**：东财限流保护（PRM 20-20 的「内置限流」要求，
    此处为**内联实现**而非走统一封装）；
  - **代码过滤 `len(code)==6 and code.isdigit()`**：排除非 A 股代码（如债券/基金）；
  - **`upsert` 的三重守卫**：CSV 不存在 → 跳过；无 `date` 列 → 跳过；已有同日 → 跳过；
  - **`sort_values('date') + drop_duplicates(subset=['date'], keep='last')`**：
    保证 CSV 内日期唯一且升序（与 `sync_valuation_em.py` 同口径）；
  - **`utf-8-sig`**：带 BOM 写入，Excel 直接打开不乱码（项目 CSV 统一编码）；
  - **统计口径三分**：`written`（写入）/ `skipped`（已有同日）/
    `no_csv`（无 CSV 文件，不在补数范围）—— 三者之和应等于有效代码总数。

【05 限制与已知缺陷】
  - **`requests` 在函数体内 `import`**：非标准库依赖，延迟导入可避免未安装时整个模块不可用
    （但也掩盖了依赖缺失问题）；
  - **`fetch_page` 无重试、无异常捕获**：`r.json()` 失败或网络超时直接抛出，
    **整批中止**（已处理的前 N 页已落盘，属「部分成功」，但退出码非 0 之外无提示）；
  - **`upsert` 的 `except Exception: return False`**：读 CSV 失败静默当「跳过」，
    与「已有同日」**不可区分**（统计里会算进 `skipped`，掩盖文件损坏）；
  - **CSV 写回无原子性**：`to_csv` 直接覆盖，进程中断会留下截断文件；
  - **`BASE = Path(r'd:/Python/StockX')` 硬编码绝对路径**：违反路径集中约定
    （PRM 20-10 要求取 `m1_data/config.py` 的常量）；
  - **`sys.argv[1]` 未校验格式**：传 `20261103` 也能跑（接口可能接受），
    但传非法串会得到「无数据」而非「参数错误」，误导排障；
  - **`date` 变量遮蔽**：`date = sys.argv[1]` 覆盖了可能已导入的 `date` 类型名
    （本文件未导入，但属命名风险）；
  - **无「当日覆盖率」校验**：写入 N 只但不知道全市场有多少只，
    无法判断是否漏数（应对比 `a_daily_kline` 的当日文件数）。

【06 维护指引】
  - **必修**：`BASE` 改为 `stockx.m1_data.config` 的路径常量。
  - **建议**：`fetch_page` 加 3 次重试 + 页级异常捕获（单页失败重试后跳过并记录）。
  - **建议**：完成后打印「全市场应覆盖数 vs 实际写入数」，作为覆盖率自检
    （PRM 30-20 要求自检结论落到正式文件）。
  - 本工具是一次性补数，长期应被 datacenter 分页方案**替代** `sync_valuation_em.py`
    的逐只方案（见 `docs/data_pipeline.md` 的取数源优先级）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
VAL_DIR = BASE / 'data' / 'csv' / 'a_valuation'
URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0 Safari/537.36',
    'Referer': 'https://data.eastmoney.com/',
    'Accept': 'application/json, text/plain, */*',
}
COLS = ('SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,PCF_OCF_TTM')
PAGE = 500


def fetch_page(date: str, page: int) -> tuple[int, list]:
    import requests
    p = {
        'reportName': 'RPT_VALUEANALYSIS_DET',
        'columns': COLS,
        'filter': f"(TRADE_DATE='{date}')",
        'pageNumber': page,
        'pageSize': PAGE,
        'sortColumns': 'SECURITY_CODE',
        'sortTypes': 1,
        'source': 'WEB',
        'client': 'WEB',
    }
    r = requests.get(URL, params=p, headers=HEADERS, timeout=25)
    j = r.json()
    res = j.get('result') or {}
    return (res.get('pages') or 0), (res.get('data') or [])


def upsert(code: str, date: str, row: dict) -> bool:
    """把单只股票的估值行写入 CSV；已存在同日则跳过。返回是否写入。"""
    import pandas as pd
    path = VAL_DIR / f'{code}.csv'
    if not path.exists():
        return False
    try:
        df = pd.read_csv(path, encoding='utf-8-sig')
    except Exception:
        return False
    if 'date' not in df.columns:
        return False
    if (df['date'].astype(str) == date).any():
        return False
    new = pd.DataFrame([{
        'code': code,
        'date': date,
        'pe_ttm': row.get('PE_TTM'),
        'pb_mrq': row.get('PB_MRQ'),
        'ps_ttm': row.get('PS_TTM'),
        'pcf_ttm': row.get('PCF_OCF_TTM'),
    }])
    df = pd.concat([df, new], ignore_index=True)
    df = df.sort_values('date').drop_duplicates(subset=['date'], keep='last')
    df.to_csv(path, index=False, encoding='utf-8-sig')
    return True


def main() -> int:
    if len(sys.argv) < 2:
        print('用法: python sync_valuation_dc.py 2026-11-03')
        return 2
    date = sys.argv[1]

    pages, first = fetch_page(date, 1)
    if not first:
        print(f'{date} 无估值数据（可能尚未发布）')
        return 1
    print(f'{date} 共 {pages} 页 / 每页 {PAGE} 条')

    written = skipped = no_csv = 0
    batch = first
    page = 1
    while True:
        for r in batch:
            code = str(r.get('SECURITY_CODE') or '').strip()
            if not (len(code) == 6 and code.isdigit()):
                continue
            if upsert(code, date, r):
                written += 1
            else:
                if (VAL_DIR / f'{code}.csv').exists():
                    skipped += 1
                else:
                    no_csv += 1
        if page >= pages:
            break
        page += 1
        time.sleep(1.2)
        _, batch = fetch_page(date, page)
        print(f'  第 {page}/{pages} 页已处理（累计写入 {written:,}）')

    print(f'完成：写入 {written:,} 只 | 已存在同日 {skipped:,} | 无 CSV {no_csv:,}')
    return 0


if __name__ == '__main__':
    sys.exit(main())