"""find_hist_gap.py — 扫描「已上市于 2020 前但 K 线 CSV 起点晚于 2020」的历史缺口

【01 模块定位】
  层归属：运维诊断工具（离线扫描，只读 CSV + 只写一个待办清单）。
  上游依赖：`data/ipo_list.json`（由 fetch_ipo_list.py 生成）、
           `data/csv/a_daily_kline/*.csv`（K 线 CSV 层）。
  下游引用：`backfill_kline_history.py` / `backfill_bars_range.py`
           （读 `data/tmp/hist_gap_codes.json` 作为待回补清单）。

【02 作用与目的】
  找出「真实存在历史缺口」的标的，产出待回补代码清单：
    条件 = 上市日 <= FLOOR(2020-01-02) **且** CSV 首行日期 > FLOOR。
  为什么需要它：baostock 批量下载常因限流漏抓早期数据，
  CSV 起点晚于上市日就是缺口的确定性证据；不先定位就全量重下会浪费数小时。

  设计要点：
    - **只读 CSV 头两行**（`readline()` 取表头 + 首数据行），
      不 `read_csv` 全文件 —— 5000 个 CSV 全读会耗尽内存与时间；
    - **按 `type == "1"` 过滤股票**，指数 / 基金 CSV 不参与；
    - **结果同时打印（前 15 只）与落盘**，人可肉眼复核。

【03 输入 / 输出】
  输入：`data/ipo_list.json`、`data/csv/a_daily_kline/*.csv`。
  输出：`data/tmp/hist_gap_codes.json`（纯代码字符串数组），
       控制台打印缺口数量与前 15 只明细（code / ipo / csv_start）。

【04 关键口径】
  - **FLOOR = `2020-01-02`**：本脚本判定的历史起点基准，硬编码在模块顶部；
  - **IPO 未知（`ipo_date` 为空）直接跳过**：无上市日则无法判定缺口，
    按 fail-closed 不做猜测（SSM 10-10 精神）；
  - **IPO 晚于 FLOOR 直接跳过**：新股本就没有 2020 年数据，不是缺口；
  - **日期比较用字符串字典序**：`YYYY-MM-DD` 定长格式下等价于时间序；
  - **CSV 取「首个数据行」的 `date` 列（第 2 列）**：依赖 CSV 列序稳定
    （`code,date,open,...`，见 sync_to_v3 的写出顺序）。

【05 限制与已知缺陷】
  - **脚本是「裸顶层代码」**：无 `main()`、无 `if __name__ == "__main__"`，
    **import 即执行全量扫描**（无法作为模块复用，也无法被测试导入）。
  - **硬编码绝对路径 `d:\\Python\\StockX`**，且 `BASE` 未插入 `sys.path`
    （不依赖本项目模块，故暂不影响运行，但不可移植）。
  - **`json.load(open(...))` 未关闭文件句柄**（依赖 GC 回收）。
  - **CSV 只读首行**：若 CSV 中间缺段（起点正确但中间有洞），本脚本**发现不了**
    —— 它只查「起点」不查「连续性」。
  - **`r[4] == '1'` 依赖 ipo_list 的字段顺序**，若上游结构变化会静默误判。
  - **无异常处理**：任一 CSV 编码异常 / 目录不存在即整脚本崩溃。
  - **输出目录 `data/tmp` 属临时区**：清单文件跨轮可能被清理，
    下游脚本若依赖它需在同一轮内消费。

【06 维护指引】
  - 若需查「中间缺口」→ 另写连续段检测（比较相邻行日期差 > 自然日阈值）。
  - 建议把脚本体包进 `main()` 并加 `if __name__ == "__main__"`，
    便于被 pytest 导入（当前不可测）。
  - 新增缺口判定口径 → 同步 `backfill_bars_range.py` 的参数说明。
"""
import json
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
FLOOR = '2020-01-02'

ipo = {}
for r in json.load(open(BASE / 'data' / 'ipo_list.json', encoding='utf-8'))['rows']:
    code = r[0].split('.')[-1]
    if r[4] == '1':          # type=1 股票
        ipo[code] = r[2]

targets = []
for f in sorted(CSV_DIR.glob('*.csv')):
    code = f.stem
    if not code.isdigit() or len(code) != 6:
        continue
    with f.open('r', encoding='utf-8-sig') as fh:
        fh.readline()
        line = fh.readline()
    if not line:
        continue
    min_date = line.split(',')[1]
    ipo_date = ipo.get(code, '')
    if not ipo_date or ipo_date > FLOOR:
        continue             # 新股或未知，跳过
    if min_date > FLOOR:
        targets.append((code, ipo_date, min_date))

print(f'真实历史缺口（已上市于 2020 前，但 CSV 起点晚于 2020-01-02）: {len(targets)} 只')
for t in targets[:15]:
    print(f'  {t[0]}  ipo={t[1]}  csv_start={t[2]}')

OUT = BASE / 'data' / 'tmp' / 'hist_gap_codes.json'
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(
    json.dumps([t[0] for t in targets], ensure_ascii=False), encoding='utf-8')
print(f'已写入 {OUT}')