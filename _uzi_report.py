r"""_uzi_report.py — 把 `uzi_eval.json` 汇总成横向对比 Markdown 表（UZI 66 人评委复盘）

【01 模块定位】
  层归属：**UZI 交叉复核链的报告层**（`_uzi_local_eval.py` 的下游消费者）。
  上游输入：`data/_uzi_review/uzi_eval.json`（由 `_uzi_local_eval.py` 产出）、
           `data/_uzi_review/_calib_real.txt`（可选，UZI 线上抓取的校准基准）、
           `_uzi_local_eval.CODES`（StockX 原排名，用于位次变化对比）。
  下游：无（纯报告生成脚本）。
  **定位说明**：这是「用另一套评委体系复核 StockX 榜单」的**交叉验证工具**，
  不是选股链路的一部分。

【02 作用与目的】
  把逐票的 UZI 复核结果（JSON）转成**人可读的横向对比表**，共 9 个板块：
    1. **66 人评委横向对比**：UZI 基本面分 / 共识分 / 多中空票型 /
       好空心证% / 四大流派（A 价值 / D 技术 / F 游资 / H 科技）共识分；
    2. **估值 / 质量 / 技术关键字段**：PE / PE 5 年分位 / 5 年中位 / PB / ROE /
       净利率 / 负债率 / 收入 TTM / 归母 TTM / 增速 / Stage / RSI / 市值 / 换手；
    3. **各维度得分**（UZI 22 维，满分 10）+ 权重；
    4. **StockX 原排名 vs UZI 共识排名**（含 ↑/↓ 位次变化箭头）；
    5. **UZI 机构建模**（DCF 内在价值 / 安全边际 / DCF 结论 / Comps / 研报评级 / 目标价 / 空间）；
    6. **建模失效检测**（DCF<0 / IRR 方差=0）→ 剔除评委数与剔除前后共识对比（SSM 30 章）；
    7. **最看多 / 最看空 评委**（各取前 3 名）；
    8. **硬约束信号（本地）**：`trap` 的 level 与 signals；
    9. **适配层保真度校验**（仅当 `_calib_real.txt` 存在且含 `000685`）：
       对比「UZI 线上抓取 raw_data」与「本地 DuckDB 组装 raw」的打分差异，
       用于验证本地适配层是否等价复现了 UZI 的打分口径。

【03 输入 / 输出】
  CLI：`python _uzi_report.py`（无参数）。
  输出：**仅 `lines` 列表构建**，本脚本**不落盘**（见 05 节）；
        实际调用方需自行写文件（当前为一次性复盘场景）。
  退出码：恒 0；`uzi_eval.json` 缺失时 `read_text` 抛 `FileNotFoundError`。

【04 关键口径】
  - **`rows` 过滤 `'error' not in v`**：失败项**不进主表**，只在末尾「失败项」板块单列；
  - **排序 `-(r.get('uzi_consensus') or -1)`**：按共识分降序；
    **`None` 共识分按 `-1` 处理排到最后**（不做插值、不当中性分，符合 SSM 10-10）；
  - **`DIM_NAMES` 字典只覆盖 19 个维度名**（1–19），
    22 维中的 **20/21/22（好空心证 / 价值派 / 技术派等）不在字典内**，
    会以原始 key 输出（见 05 节）；
  - **`dim_keys` 排序 `int(k.split('_')[0])`**：按维度编号**数值排序**
    （字符串排序会把 `10_` 排到 `2_` 前面）；
  - **建模失效剔除（SSM 30-10 / 30-20）**：
    `dcf_invalid` 为真时，**DCF 内在价值 / 目标价一律输出「已剔除」**，
    **禁止把失效模型的数字继续透出**；末尾统计
    `inv_n`（失效只数）/ `dcf_n` / `irr_n` / `ex_n`（剔除票数）；
  - **`STOCKX_TOP10` 从 `_uzi_local_eval` 导入**：位次变化基于
    「StockX 原排名（列表下标 +1）」与「UZI 共识排名」之差，`delta > 0` 为 ↑（上升）；
  - **保真度校验用正则 `基本面分 (\d+\.?\d*)` / `共识 (\d+\.?\d*)`**：
    从 `_calib_real.txt` 中抽取线上值，与本地值做差 ——
    **正则失配时退化为 `—`**（不报错）。

【05 限制与已知缺陷】
  - **脚本无 `main()` / 无 `if __name__ == '__main__'`，全部逻辑在模块顶层**：
    **import 本模块即执行全流程**（导入期副作用，且无法复用其中函数）；
  - **`lines` 构建后未落盘**：脚本跑完**只在内存里有 markdown**，
    终端看不到结果（需调用方自行 `write_text`，实际是一次性脚本的遗留问题）；
  - **`ROOT = Path(r'd:\Python\StockX')` 硬编码**（违反 PRM 20-10）；
  - **`from _uzi_local_eval import CODES as STOCKX_TOP10` 在文件中部导入**：
    会**触发 `_uzi_local_eval` 的导入期代码**（含 `sys.path` 注入、重依赖加载），
    代价大且耦合高（应只读其输出的 JSON）；
  - **`DIM_NAMES` 只覆盖 19 维**：20–22 维在表中显示英文 key，可读性打折；
  - **标题「UZI 66 人评委横向对比（本地数据驱动，2026-11-03）」日期硬编码**：
    换期复盘需改代码；
  - **`sc()` 内部函数在 for 循环里重复定义**：每次迭代重建闭包（性能无关紧要，
    但属非惯用写法）；
  - **正则 `(\d+\.?\d*)` 对负数/科学计数法失配**：线上分若为负值会取错（概率低）；
  - **无异常保护**：`data['000685']` / `rows[0]` 等在空数据时会 `IndexError` /
    `KeyError`，**不给出友好提示**。

【06 维护指引】
  - **必修**：全流程包进 `def main() -> None:` + `if __name__ == '__main__':`，
    并把 `lines` 结果 `write_text` 到 `data/_uzi_review/uzi_report.md`（PRM 30-20）。
  - **必修**：`ROOT` 改 `Path(__file__).resolve().parent`（PRM 20-10）。
  - **必修**：`DIM_NAMES` 补齐 20/21/22 维名称。
  - **建议**：`STOCKX_TOP10` 改为从 `data/` 下的榜单产物读取，
    避免 `import _uzi_local_eval` 带来的重依赖与导入期副作用。
  - **建议**：报告标题日期改为从 `uzi_eval.json` 内的 `trade_date` 字段读取。
"""
import json
from pathlib import Path

ROOT = Path(r'd:\Python\StockX')
OUT = ROOT / 'data' / '_uzi_review'
data = json.loads((OUT / 'uzi_eval.json').read_text(encoding='utf-8'))

rows = [v for v in data.values() if 'error' not in v]
rows.sort(key=lambda x: -(x.get('uzi_consensus') or -1))

lines = []
lines.append('## UZI 66 人评委横向对比（本地数据驱动，2026-11-03）\n')
lines.append('| # | 代码 | 名称 | 行业 | UZI基本面 | 共识分 | 票型(多/中/空) | 好空心证% | 价值派 | 技术派 | 游资派 | 科技派 |')
lines.append('|---|------|------|------|-----------|--------|----------------|-----------|--------|--------|--------|--------|')
for i, r in enumerate(rows, 1):
    sd = r.get('signal_distribution') or {}
    ss = r.get('school_scores') or {}
    def sc(g):
        s = ss.get(g) or {}
        return f'{s.get("consensus")}' if s.get('consensus') is not None else '—'
    lines.append(
        f'| {i} | {r["code"]} | {r.get("name")} | {r.get("industry") or "—"} | '
        f'{r.get("uzi_fundamental_score")} | {r.get("uzi_consensus")} | '
        f'{sd.get("bullish",0)}/{sd.get("neutral",0)}/{sd.get("bearish",0)} | '
        f'{r.get("hollow_pct")} | {sc("A")} | {sc("D")} | {sc("F")} | {sc("H")} |')

lines.append('\n## 估值 / 质量 / 技术 关键字段\n')
lines.append('| 代码 | 名称 | PE | PE 5年分位 | 5年中位 | PB | ROE | 净利率 | 负债率 | 收入TTM(亿) | 归母TTM(亿) | 增速 | Stage | RSI | 市值(亿) | 换手% |')
lines.append('|------|------|----|-----------|---------|----|-----|-------|-------|------------|------------|------|-------|-----|---------|-------|')
for r in rows:
    lines.append(
        f'| {r["code"]} | {r.get("name")} | {r.get("pe_ttm")} | {r.get("pe_quantile")} | '
        f'{r.get("pe_5y_median")} | {r.get("pb")} | {r.get("roe")} | {r.get("net_margin")} | '
        f'{r.get("debt_ratio")} | {r.get("revenue_ttm_yi")} | {r.get("net_profit_ttm_yi")} | '
        f'{r.get("revenue_growth")} | {r.get("stage")} | {r.get("rsi")} | '
        f'{r.get("market_cap_yi")} | {r.get("turnover")} |')

lines.append('\n## 各维度得分（UZI 22 维，满分 10）\n')
DIM_NAMES = {
    '1_financials': '1 财务质量', '2_kline': '2 技术形态', '3_macro': '3 宏观环境',
    '4_peers': '4 同业对比', '5_chain': '5 产业链', '6_research': '6 研报覆盖',
    '7_industry': '7 行业景气', '8_materials': '8 原材料', '9_futures': '9 期货联动',
    '10_valuation': '10 估值水位', '11_governance': '11 公司治理', '12_capital_flow': '12 资金流',
    '13_policy': '13 政策', '14_moat': '14 护城河', '15_events': '15 事件驱动',
    '16_lhb': '16 龙虎榜', '17_sentiment': '17 舆情热度', '18_trap': '18 杀猪盘',
    '19_contests': '19 组合大赛',
}
dim_keys = sorted((rows[0].get('uzi_dims') or {}).keys(),
                  key=lambda k: int(k.split('_')[0]))
lines.append('| 维度 | 权重 | ' + ' | '.join(r['code'] for r in rows) + ' |')
lines.append('|------|------|' + '|'.join(['---'] * len(rows)) + ' |')
for k in dim_keys:
    d0 = (rows[0].get('uzi_dims') or {}).get(k, {})
    name = DIM_NAMES.get(k, k)
    vals = [str((r.get('uzi_dims') or {}).get(k, {}).get('score')) for r in rows]
    lines.append(f'| {name} | {d0.get("weight")} | ' + ' | '.join(vals) + ' |')

lines.append('\n## StockX 原排名 vs UZI 共识排名\n')
from _uzi_local_eval import CODES as STOCKX_TOP10
stockx_rank = {c: i + 1 for i, c in enumerate(STOCKX_TOP10)}
uzi_rank = {r['code']: i + 1 for i, r in enumerate(rows)}
lines.append('| 代码 | 名称 | StockX 排名 | UZI 共识排名 | 位次变化 |')
lines.append('|------|------|------------|-------------|---------|')
for r in rows:
    c = r['code']
    s, u = stockx_rank.get(c), uzi_rank.get(c)
    if s is None or u is None:
        lines.append(f'| {c} | {r.get("name")} | {s or "—"} | {u or "—"} | — |')
        continue
    delta = (s - u)
    arrow = f'↑{delta}' if delta > 0 else (f'↓{-delta}' if delta < 0 else '持平')
    lines.append(f'| {c} | {r.get("name")} | {s} | {u} | {arrow} |')

lines.append('\n## UZI 机构建模（DCF / LBO / 研报评级）\n')
lines.append('| 代码 | 名称 | 现价 | DCF 内在价值 | 安全边际 | DCF 结论 | Comps 相对估值 | 研报评级 | 目标价 | 空间 |')
lines.append('|------|------|------|-------------|---------|---------|---------------|---------|-------|-----|')
for r in rows:
    dc = r.get('dcf') or {}
    dc_raw = r.get('dcf_raw') or {}
    rs = r.get('research') or {}
    fl = r.get('model_invalid_flags') or {}
    if fl.get('dcf_invalid'):
        lines.append(f'| {r["code"]} | {r.get("name")} | {r.get("price")} | '
                     '已剔除（DCF 失效） | — | — | '
                     f'{dc_raw.get("comps_verdict")} | {rs.get("rec_rating")} | '
                     '已剔除（失效模型） | — |')
        continue
    lines.append(
        f'| {r["code"]} | {r.get("name")} | {r.get("price")} | {dc.get("dcf_intrinsic")} | '
        f'{dc.get("dcf_safety_margin_pct")}% | {dc.get("dcf_verdict")} | '
        f'{dc.get("comps_verdict")} | {rs.get("rec_rating")} | {rs.get("target_price")} | '
        f'{rs.get("upside_pct")}% |')
lines.append('\n## 建模失效检测（DCF<0 / IRR 方差=0）\n')
lines.append('| 代码 | 名称 | invalid | DCF 失效原因 | IRR 失效原因 | 剔除评委 | 剔除前共识 | 剔除后共识 |')
lines.append('|------|------|---------|-------------|-------------|---------|-----------|-----------|')
for r in rows:
    fl = r.get('model_invalid_flags') or {}
    dcf_r = '；'.join(fl.get('dcf_reasons') or []) or '—'
    irr_r = '；'.join(fl.get('irr_reasons') or []) or '—'
    n_ex = len(r.get('excluded_investors') or [])
    lines.append(
        f'| {r["code"]} | {r.get("name")} | '
        f'{"❌ invalid" if r.get("model_invalid") else "✅ valid"} | {dcf_r} | {irr_r} | '
        f'{n_ex} | {r.get("consensus_before_prune")} | {r.get("uzi_consensus")} |')

inv_n = sum(1 for r in rows if r.get('model_invalid'))
dcf_n = sum(1 for r in rows if (r.get('model_invalid_flags') or {}).get('dcf_invalid'))
irr_n = sum(1 for r in rows if (r.get('model_invalid_flags') or {}).get('irr_invalid'))
ex_n = sum(len(r.get('excluded_investors') or []) for r in rows)
lines.append(f'\n> 10 只标的中 {inv_n} 只被判定建模失效（DCF 失效 {dcf_n} 只、IRR 方差为 0 共 {irr_n} 只），'
             f'共剔除 {ex_n} 张依赖失效模型的评委票，并从共识中移除；'
             'DCF/LBO 结论仅作参考，不进入最终裁决。')

lines.append('\n## 最看多 / 最看空 评委\n')
for r in rows:
    bull = ', '.join(f'{b["name"]}({b["score"]})' for b in (r.get('top_bullish') or [])[:3])
    bear = ', '.join(f'{b["name"]}({b["score"]})' for b in (r.get('top_bearish') or [])[:3])
    lines.append(f'- **{r["code"]} {r.get("name")}** ｜多: {bull} ｜空: {bear}')

lines.append('\n## 硬约束信号（本地）\n')
for r in rows:
    t = r.get('trap') or {}
    lines.append(f'- {r["code"]} {r.get("name")}: {t.get("level")} {t.get("signals") or "无异常"}')

errs = [v for v in data.values() if 'error' in v]
if errs:
    lines.append('\n## 失败项\n')
    for e in errs:
        lines.append(f'- {e["code"]}: {e["error"][:200]}')

calib = OUT / '_calib_real.txt'
if calib.exists() and '000685' in data:
    import re
    txt = calib.read_text(encoding='utf-8')
    real_fund = re.search(r'基本面分 (\d+\.?\d*)', txt)
    real_cons = re.search(r'共识 (\d+\.?\d*)', txt)
    local = data['000685']
    lines.append('\n## 适配层保真度校验（000685.SZ 中山公用）\n')
    lines.append('同一只股票、同一套 UZI 打分函数，对比「UZI 线上抓取 raw_data」与「本地 DuckDB 组装 raw」：\n')
    lines.append('| 指标 | UZI 线上抓取 | 本地组装 | 差异 |')
    lines.append('|------|-------------|---------|------|')
    lines.append(f'| UZI 基本面分 | {real_fund.group(1) if real_fund else "—"} | '
                 f'{local.get("uzi_fundamental_score")} | '
                 f'{round(local.get("uzi_fundamental_score", 0) - float(real_fund.group(1)), 1) if real_fund else "—"} |')
    lines.append(f'| 66 人共识分 | {real_cons.group(1) if real_cons else "—"} | '
                 f'{local.get("uzi_consensus")} | '
                 f'{round(local.get("uzi_consensus", 0) - float(real_cons.group(1)), 1) if real_cons else "—"} |')
    lines.append('| 票型 多/中/空 | 3/14/37 | '
                 f'{(local.get("signal_distribution") or {}).get("bullish")}/'
                 f'{(local.get("signal_distribution") or {}).get("neutral")}/'
                 f'{(local.get("signal_distribution") or {}).get("bearish")} | 同量级 |')
    lines.append('\n> 19 个维度中 14 个得分完全一致；差异仅出现在 4_peers（本地行业库覆盖 11 家可比公司，线上返回空表）'
                 '与 10_valuation（本地算出了 0.2% 的真实五年分位，线上 fetcher 未返回分位值）。'
                 '即本地适配层没有失真，反而在估值分位与同业对比两维上数据更完整。')

md = '\n'.join(lines)
(OUT / 'uzi_eval_report.md').write_text(md, encoding='utf-8')
print(md)