"""run_after_backfill.py — 历史回补完成后的一键收尾流水线（编排器）

【01 模块定位】
  层归属：运维编排脚本（串行调度子进程，本身不碰数据）。
  上游依赖：`data/tmp/_backfill_kline_history.log`（回补进度日志，作为完成信号）；
           四个子脚本：`backfill_bars_range.py`、`sync_kline_tx.py`、
           `sync_all.py`、以及本文件尾部的 DuckDB 只读校验。
  下游引用：人工执行（回补完成后手工跑一次）。

【02 作用与目的】
  把「等待回补 → CSV 区间回填 → 当日 K 线 → 标准流水线 → 表状态校验」
  串成一条无人值守的链，全程日志落 `data/tmp/_run_after_backfill.log`。

  为什么需要它：
    `backfill_kline_history` 走 baostock 串行，约 30~60 分钟，**只改 CSV 不改 DB**。
    若靠人工盯屏再手动执行后续步骤，极易漏掉「区间回填」这一步，
    结果就是「CSV 有历史、DB 无历史」，而后续选股全部基于 DB → 结论失真。

  五个步骤（严格顺序，前一步失败仍继续下一步，见 05 节）：
    1. 轮询 `_backfill_kline_history.log`，出现「完成：回补」即放行（上限 90 分钟）
    2. `backfill_bars_range.py --start 2020-01-02 --end 2026-10-11
       --codes-file data/tmp/hist_gap_codes.json` —— 只回填缺口清单内的标的
    3. `sync_kline_tx.py 2026-11-03` —— 当日 K 线（**收盘后**才有完整数据）
    4. `sync_all.py` —— 估值 / 资金流 / CSV→DB / SQLite 镜像 / PEG
    5. DuckDB 只读校验：逐表打印最新日期与当日行数

【03 输入 / 输出】
  输入：回补日志（完成信号）、`data/tmp/hist_gap_codes.json`（缺口清单）。
  输出：`data/tmp/_run_after_backfill.log`（追加写）+ 控制台。
  退出码：0 正常；1 等待超时（90 分钟）。

【04 关键口径】
  - **完成信号只看日志最后 5 行**（`lines[-5:]` 倒序匹配「完成：回补」）：
    避免历史日志里的旧「完成」字样造成误判；
  - **轮询间隔 30 秒，每 5 分钟打一次进度**，上限 `5400` 秒（90 分钟）；
  - **子进程超时 7200 秒（2 小时）**，`subprocess.run(timeout=...)`；
  - **`PY` 硬编码为 `.venv/Scripts/python.exe`**：保证子脚本用项目虚拟环境，
    而非调用者当前解释器（避免依赖缺失）；
  - **区间回填终点固定 `2026-10-11`**：当日同步交给第 3 步，
    两者不重叠（回填区间右闭、当日单独抓），避免重复写。

【05 限制与已知缺陷】
  - **步骤失败不中断（严重）**：`run()` 的返回值被**丢弃**，
    任一子步骤失败仍继续执行后续步骤，最终日志里「全部跑过」但可能全失败 ——
    极易误判为成功。
  - **日期硬编码**（`2026-10-11` / `2026-11-03`）：换一天需改代码；
    且第 3 步的日期若已过时，抓的是旧日数据。
  - **完成信号依赖日志文本**：上游改一句措辞即让本脚本永久等待到超时。
  - **无并发保护**：与上游 `backfill_kline_history` 同时运行时，
    第 2 步读 CSV 可能读到写了一半的文件。
  - **校验段直接 `import duckdb` + 硬编码库路径**：违反 PRM 20-10
    （应走 `stockx.db.get_connection(read_only=True)`）。
  - **无结构化结果汇总**：只打印，不产出「哪步失败」的机器可读结论。

【06 维护指引】
  - **必修**：`run()` 结果改为累积到 `results` 字典，任一失败即 `return 1`
    （与 `sync_all.py` 的失败语义保持一致）。
  - **必修**：把日期提为 CLI 参数（`--backfill-end` / `--kline-date`）。
  - 若上游日志格式变化 → 同步改 `backfill_finished()` 的匹配关键字。
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
PY = str(BASE / '.venv' / 'Scripts' / 'python.exe')
BACKFILL_LOG = BASE / 'data' / 'tmp' / '_backfill_kline_history.log'
RUN_LOG = BASE / 'data' / 'tmp' / '_run_after_backfill.log'


def log(msg: str) -> None:
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    with RUN_LOG.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def backfill_finished() -> bool:
    if not BACKFILL_LOG.exists():
        return False
    lines = BACKFILL_LOG.read_text(encoding='utf-8', errors='ignore').strip().splitlines()
    for line in reversed(lines[-5:]):
        if '完成：回补' in line:
            return True
    return False


def run(name: str, args: list[str], timeout: int = 7200) -> bool:
    log(f'START {name}: {" ".join(args)}')
    t0 = time.time()
    rc = subprocess.run([PY] + args, cwd=str(BASE), timeout=timeout).returncode
    log(f'END   {name}: rc={rc} ({time.time() - t0:.0f}s)')
    return rc == 0


def main() -> int:
    log('等待历史回补完成…')
    waited = 0
    while not backfill_finished():
        if waited > 5400:
            log('等待超时（90 分钟），退出')
            return 1
        time.sleep(30)
        waited += 30
        if waited % 300 == 0:
            log(f'已等待 {waited // 60} 分钟')
    log('历史回补已完成，开始区间回填')

    run('bars_1d 区间回填', ['backfill_bars_range.py', '--start', '2020-01-02',
                          '--end', '2026-10-11',
                          '--codes-file', 'data/tmp/hist_gap_codes.json'])
    run('11-03 K线', ['sync_kline_tx.py', '2026-11-03'])
    run('标准流水线', ['sync_all.py'])

    import duckdb
    conn = duckdb.connect(str(BASE / 'data' / 'db' / 'stockx.duckdb'), read_only=True)
    for t, dc in [('bars_1d', 'date'), ('valuation', 'date'), ('capital_flow', 'date'),
                  ('fund_flow_daily', 'date'), ('margin', 'date'),
                  ('block_trade', 'trade_date'), ('hot_stocks', 'date')]:
        try:
            mx = conn.execute(f'SELECT MAX({dc}) FROM "{t}"').fetchone()[0]
            n = conn.execute(f'SELECT COUNT(*) FROM "{t}" WHERE {dc}=?', [mx]).fetchone()[0]
            log(f'{t:18s} max={mx} rows={n}')
        except Exception as e:
            log(f'{t} ERR {e}')
    conn.close()
    log('全部完成')
    return 0


if __name__ == '__main__':
    sys.exit(main())