"""fetch_ipo_list.py — 刷新上市日期缓存 data/ipo_list.json（一次性 / 低频工具）

【01 模块定位】
  层归属：运维工具（离线元数据抓取），不参与日常流水线。
  上游依赖：`baostock`（免费历史行情 SDK，`query_stock_basic` 接口）。
  下游引用：`find_hist_gap.py`（判断「上市日早于 FLOOR 但 CSV 起点晚于 FLOOR」
            的历史缺口）；`backfill_kline_history.py` 亦可复用该缓存。

【02 作用与目的】
  用 baostock `query_stock_basic()` 拉取全市场证券基础信息，
  原样落盘成 JSON 缓存 `data/ipo_list.json`：
      {"fields": [...], "rows": [[code, code_name, ipoDate, outDate, type, status], ...]}
  约 580 KB、全市场 5000+ 行。

  为什么单独缓存而不是每次现查：
    上市日期是**静态事实**，只在「新股上市 / 退市 / 改名」时变化，
    历史缺口扫描（find_hist_gap）会逐只读 CSV，若同时现查接口，
    5000 次网络往返既慢又易被限流。缓存一次、本地复用是唯一可行做法。

  运行时机：
    新股密集上市期（每季度一次）；或 `find_hist_gap.py` 结果明显偏离常识时。

【03 输入 / 输出】
  输入：无（baostock 登录后直接查全市场）。
  输出：`data/ipo_list.json`（覆盖写），控制台打印 login/query 状态码与行数。
  退出码：恒为 0（**接口失败也不改退出码**，见 05 节）。

【04 关键口径】
  - **字段顺序依赖 baostock 返回顺序**：下游按 `r[0]`=code、`r[2]`=ipoDate、
    `r[4]`=type 取列（见 find_hist_gap），**禁止**改本文件的写出结构；
  - **`type == "1"` 表示股票**，其余（指数 / 基金）由下游过滤；
  - **`code` 形如 `sh.600000` / `sz.000001`**，下游用 `split('.')[-1]` 取 6 位数字；
  - **`outDate` 为空串表示在市**；
  - 写出编码 `utf-8`（**非 utf-8-sig**），JSON 无 BOM。

【05 限制与已知缺陷】
  - **`bs.login()` / `query_stock_basic()` 失败不中断**：
    仅 `print` 状态码，随后照常 `while rs.next()` 与写文件 ——
    接口失败时会**用空 rows 覆盖掉原本有效的缓存**（静默数据毁坏）。
  - **无重试 / 无超时**：baostock 网络抖动时可能长时间挂住。
  - **硬编码绝对路径 `d:\\Python\\StockX`**：违反可移植性，
    换机器 / 换盘符即失效（本文件与多数运维脚本同病）。
  - **无文件锁 / 无原子写**：`write_text` 直接覆盖，
    与并发读取（find_hist_gap）同时发生时可能读到半个文件。
  - **无 `bs.logout()` 的异常保护**：`query` 抛异常时不会登出，连接泄漏。
  - **不校验行数与上次缓存差异**：无法发现「本次只拿到 3 行」这类截断。

【06 维护指引】
  - 若改为定时任务，**必须**加「rows 数量下限校验」（如 < 3000 视为失败、
    不覆盖旧缓存）与原子写（临时文件 + `os.replace`）。
  - baostock 若下线该接口 → 改用东财 / 交易所官方基础信息（PRM 20-20 优先级）。
  - 本文件属 PRM 10-20 应登记的运维工具，新增同类脚本请同步登记。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

import baostock as bs

OUT = BASE / 'data' / 'ipo_list.json'


def main() -> int:
    lg = bs.login()
    print(f'login: {lg.error_code} {lg.error_msg}', flush=True)
    rs = bs.query_stock_basic()
    print(f'query: {rs.error_code} {rs.error_msg}', flush=True)

    rows = []
    while rs.next():
        rows.append(rs.get_row_data())
    bs.logout()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({'fields': rs.fields, 'rows': rows},
                              ensure_ascii=False), encoding='utf-8')
    print(f'WROTE {OUT} rows={len(rows)}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())