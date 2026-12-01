"""sync_all_boards.py — 全市场概念/行业板块归属同步（东财 push2 单票接口）

【01 模块定位】
  层归属：M1 数据层的**辅助数据同步脚本**（运维目录 `scripts/`）。
  上游依赖：`stockx.db.get_connection`、东财 `push2.eastmoney.com`
  （`/api/qt/slist/get`，板块列表接口）。
  落点：DuckDB `concept_blocks` 表（`symbol / concept_type / concept_name /
  change_pct / source / updated_at`）。

【02 作用与目的】
  为**每只股票**拉取其所属**概念板块**与**行业板块**，写入 `concept_blocks`。
  增量策略：先查库内已有板块的股票集合，**只补缺失的股票**（已同步的不重拉）。

  板块类型判定（东财字段 `f128`）：
    `"2"` → 概念板块（`concept_type='concept'`）
    `"1"` → 行业板块（`concept_type='industry'`）
  `change_pct` 一律写 `None`（本接口不返回板块涨跌幅）；
  `source` 固定 `'eastmoney'`，`updated_at` 取本次运行时刻。

【03 输入 / 输出】
  CLI：`python scripts/sync_all_boards.py`（无参数）。
  输入：`securities` 表的全部 `symbol`（**注意：表名是 `securities`，
  不是 v3 的 `stock_info`**）。
  输出：控制台进度（每 50 只打印一次）+ `concept_blocks` 表增量写入。
  退出码：恒 0（异常多为静默，见 05 节）。

【04 关键口径】
  - **限流 `em_get()`（PRM 20-20 强制）**：
    `EM_MIN_INTERVAL = 1.5` 秒最小间隔 + `random.uniform(0.1, 0.5)` 抖动
    —— **全市场 5000 只约需 2.2 小时**，串行不可加速；
  - **`get_prefix()` 的市场前缀判定**（与 `sync_all_snapshot.py` **完全重复实现**）：
    支持 `.SH/.SZ/.BJ` 后缀与 `sh/sz/bj` 前缀；
    **指数代码白名单 `SH_INDEX`**（`000300/000905/000016/000688/000852/000010`）
    → 判 `sh`（避免指数被当成深市 000xxx）；
    `92` 开头 → `bj`（北交所新代码段）；`5/6/9` → `sh`；`4/8` → `bj`；其余 → `sz`；
  - **`em_market_code()`**：`sh` → `1`，其余 → `0`（东财 `secid` 的市场位）；
  - **`INSERT OR REPLACE`**：以 `(symbol, concept_type, concept_name)` 为键覆盖写，
    **重复运行幂等**（板块名变更会更新 `updated_at`）；
  - **批量 `conn.register` + `INSERT ... SELECT`**：单票一次批量写，避免逐行 insert。

【05 限制与已知缺陷】
  - **顶层直接执行，无 `main()` / 无 `if __name__ == '__main__'`**：
    import 本脚本即**立刻发起全市场网络请求**（导入期副作用，无法复用函数）；
  - **`except Exception: return {"concept": [], "industry": []}`**：
    单票失败**静默返回空**，最终表现为「该股无板块」而非「同步失败」，
    **无法区分「真的没有板块」与「请求失败」**；
  - **`change_pct` 恒写 `None`**：字段存在但永不填充（表结构承诺与实际不符）；
  - **`fetch_concept_blocks` 内 `board_code` 取了但未使用**：
    返回 tuple 只用了 `board_name`，`board_code` 被丢弃（浪费字段）；
  - **`get_prefix()` 与 `sync_all_snapshot.py` 重复实现**（代码复制，两处需同步维护）；
  - **无断点续跑**：中断后重跑靠「已有板块的股票集合」跳过，
    但**部分成功的股票（只拿到概念没拿到行业）不会被补全**
    （判定粒度是「有无任何板块行」，非「是否完整」）；
  - **`UA` 硬编码 Mac UA**：与本机平台无关，仅用于绕风控；
  - **`sys.path.insert` 依赖「从仓库根或 scripts 内运行」**：
    用 `os.path.dirname(...)` 拼父目录，可运行但路径非集中管理（PRM 20-10 精神）。

【06 维护指引】
  - **必修**：全流程包进 `main()` + `if __name__ == '__main__':`，消除导入期副作用。
  - **必修**：失败分支**区分「无板块」与「请求失败」**（后者应记入失败清单并重试）。
  - **必修**：`get_prefix()` 抽到 `stockx/` 下的共享工具模块，
    与 `sync_all_snapshot.py` / 其它同步脚本复用（消除三处复制）。
  - **建议**：`change_pct` 字段要么真填（换用返回涨跌幅的接口），要么从表结构移除。
  - **建议**：完整性判定改为「概念 + 行业两类都齐」才算已同步。
"""
import time, random, requests, sys, os
from datetime import datetime

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stockx.db import get_connection

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

EM_SESSION = requests.Session()
EM_SESSION.headers.update({"User-Agent": UA})
EM_MIN_INTERVAL = 1.5
_em_last_call = [0.0]

def em_get(url, params=None, headers=None, timeout=15, **kwargs):
    wait = EM_MIN_INTERVAL - (time.time() - _em_last_call[0])
    if wait > 0:
        time.sleep(wait + random.uniform(0.1, 0.5))
    try:
        return EM_SESSION.get(url, params=params, headers=headers, timeout=timeout, **kwargs)
    finally:
        _em_last_call[0] = time.time()

def get_prefix(code):
    c = str(code).strip().upper()
    if '.' in c:
        c, sfx = c.split('.')
        if sfx in ('SH', 'XSHG'): return 'sh'
        if sfx in ('SZ', 'XSHE'): return 'sz'
        if sfx in ('BJ'): return 'bj'
    lo = c.lower()
    if lo.startswith('sh'): return 'sh'
    if lo.startswith('sz'): return 'sz'
    if lo.startswith('bj'): return 'bj'
    if c.startswith('92'): return 'bj'
    if c in ('000300','000905','000016','000688','000852','000010'): return 'sh'
    if c.startswith(('5','6','9')): return 'sh'
    if c.startswith(('4','8')): return 'bj'
    return 'sz'

def em_market_code(code):
    return 1 if get_prefix(code) == "sh" else 0

def fetch_concept_blocks(code):
    url = "https://push2.eastmoney.com/api/qt/slist/get"
    params = {
        "spt": "3", "fltt": "2", "invt": "2",
        "fields": "f12,f14,f3,f128,f140",
        "secid": f"{em_market_code(code)}.{code}",
    }
    headers = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
    try:
        r = em_get(url, params=params, headers=headers, timeout=15)
        d = r.json()
        boards = (d.get("data") or {}).get("diff") or []
    except Exception:
        return {"concept": [], "industry": []}
    
    concept_boards = []
    industry_boards = []
    for b in boards:
        board_code = b.get("f12", "")
        board_name = b.get("f14", "")
        board_type = b.get("f128", "")
        if board_type == "2":
            concept_boards.append((board_code, board_name))
        elif board_type == "1":
            industry_boards.append((board_code, board_name))
    return {"concept": concept_boards, "industry": industry_boards}

conn = get_connection()

codes = [r[0] for r in conn.execute(
    "SELECT symbol FROM securities ORDER BY symbol").fetchall()]
print(f"Total stocks: {len(codes)}")

stocks_with_boards = {
    r[0] for r in conn.execute(
        "SELECT DISTINCT symbol FROM concept_blocks").fetchall()
}
print(f"Existing: {len(stocks_with_boards)} stocks with boards")

missing = [c for c in codes if c not in stocks_with_boards]
print(f"Missing: {len(missing)} stocks")

NOW = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
total_rows = 0

for idx, code in enumerate(missing):
    if idx % 50 == 0:
        print(f"  [{idx}/{len(missing)}] rows={total_rows}")

    try:
        result = fetch_concept_blocks(code)
        rows = []
        for board_code, board_name in result["concept"]:
            rows.append((code, "concept", board_name, None, "eastmoney", NOW))
        for board_code, board_name in result["industry"]:
            rows.append((code, "industry", board_name, None, "eastmoney", NOW))

        if rows:
            import pandas as pd
            batch = pd.DataFrame(rows, columns=[
                'symbol', 'concept_type', 'concept_name', 'change_pct', 'source', 'updated_at'])
            conn.register('_board_batch', batch)
            conn.execute(
                "INSERT OR REPLACE INTO concept_blocks "
                "(symbol, concept_type, concept_name, change_pct, source, updated_at) "
                "SELECT symbol, concept_type, concept_name, change_pct, source, updated_at "
                "FROM _board_batch"
            )
            conn.unregister('_board_batch')
            total_rows += len(rows)
    except Exception as e:
        if idx < 3:
            print(f"  [ERR] code={code}: {e}")

print(f"\nDone! concept_blocks rows written: {total_rows}")

final = conn.execute("SELECT COUNT(*) FROM concept_blocks").fetchall()[0][0]
print(f"Final: concept_blocks={final}")
conn.close()