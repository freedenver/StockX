"""_check_constraints.py — 硬约束 C1–C7 专项自检（规则边界 + 实盘池闸门统计，HC-2.0）

【01 模块定位】
  层归属：**项目级专项自检脚本**（PRM 30-10 第 3 项「该改动对应的专项自检脚本」）。
  直接消费：`stockx.hard_constraints`（`CONSTRAINT_VERSION` / `HARD_CONSTRAINTS` /
  `StockSnapshot` / `evaluate` / `apply_hard_constraints` / `assert_no_violation` /
  `HardConstraintViolation` / `load_snapshot` / `volume_regime_score`）、
  `stockx.db.get_connection`。
  **本脚本是 SSM 40-20「变更步骤 1」的标准入口**
  （调阈值前必须先跑它记录变更前淘汰率与各约束边际贡献）。

【02 作用与目的】
  七个自检板块，逐层验证硬约束的**判定正确性**与**统计口径**：
    1. **规则边界自检**：13 个人造样本（合规 / 亏损PE / 负净资产 / 换手过热 /
       市值不足 / 边界15% / 边界50亿 / PE分位95% / 深度价值豁免 / PB过高 /
       Stage4下跌 / 高位派发 / 中小盘缩量 / 全缺失），逐个打印判定结果；
    2. **换手率 × 量比联合分档**：8 组组合验证 `volume_regime_score`（SSM 20-20）；
    3. **实盘池闸门统计**：`TD`（`2026-11-03`）全市场跑 `apply_hard_constraints`，
       打印 `gate.audit_lines()`；
    4. **新字段覆盖率**：`pe_quantile` / `avg_amount_yi` / `vol_ratio` / `stage`
       四字段的可得率（**覆盖率不足会导致大量 fail-closed 淘汰**）；
    5. **趋势阶段分布**：`stage` 字段的取值分布（Weinstein 四阶段）；
    6. **C4 命中原因拆解**：区分「分位>=90%」/「PB>=5.0」/「分位缺失」三类；
    7. **淘汰归因去重**：按 `reasons[0]` 的首个约束编号统计「唯一主因」，
       并单列 **C4 与 C1 的重叠数**（SSM 40-10 的核心：多约束叠加会重复计数）。
  末尾还有**终检正/反向用例**：合规样本必须通过、违约样本必须抛
  `HardConstraintViolation`（若反向用例未触发异常则 `return 1` 报警）。

【03 输入 / 输出】
  CLI：`python _check_constraints.py`（无参数）。
  输入：`stockx.duckdb` 的 `daily_kline` / `stock_info`（`TD = '2026-11-03'` 当日）。
  输出：仅控制台（**未落盘**，见 05 节）。
  退出码：`0` 全部自检通过；`1` 反向用例未触发异常（防线失效）。

【04 关键口径】
  - **`TD = '2026-11-03'` 硬编码**：**基准日写死**，脚本**不可复用于其它日期**
    （SSM 40-20 的「变更前后对比」需同一日期，这是有意固化，但需手工改）；
  - **`make()` 默认参数即「合规基准」**：`pe=20 / pb=2 / mv=100 / turn=3 /
    pq=50 / amt=5 / vr=1.2 / stage='Stage2-上升期'` ——
    **单变量扰动法**：每个用例只改一个字段，用于定位「是哪条约束拦下的」；
  - **`全缺失` 用例 `StockSnapshot('x', None, None, None, None)`**：
    验证 SSM 10-10 fail-closed（全缺失必须淘汰，不得放行）；
  - **候选池 SQL 口径与 `top10_recommend.py` / `stock_screener_v3.py` 一致**：
    `close` 在 `(0, 2000)`、`pct_chg` 非空、排除 ST、排除北交所（`4/8/92` 前缀）；
  - **「唯一主因」统计用 `reasons[0].split()[0]`**：取**首个违规项**的约束编号，
    这是 SSM 40-10 要求的去重口径（**首个**而非全部，避免叠加重复计数）；
  - **C4 三类归因**：`分位>=90%` / `PB>=5.0` / `分位缺失`
    ——「分位缺失」属 fail-closed 触发，**与 C1 高度重叠**
    （亏损股往往也无有效分位），故单列重叠数；
  - **`assert_no_violation(['002343', '000701'], ...)` 反向用例**：
    这两只是**已知违约标的**（历史实测被 C 系列拦下），用作防线回归。

【05 限制与已知缺陷】
  - **`BASE = Path(r'd:/Python/StockX')` 硬编码 + `sys.path.insert(0, ...)`**：
    依赖「从仓库根运行」，换目录运行会 import 失败（违反 PRM 20-10）；
  - **`sys.stdout.reconfigure` 在导入期执行**：作为模块 import 会改宿主编码；
  - **`TD` / 反向用例代码 `002343` / `000701` 硬编码**：
    基准日与违约样本均为**一次性快照**，数据库更新后可能失效
    （违约样本若被清洗成合规，反向用例会误报「防线失效」）；
  - **SQL 用 f-string 直接拼 `TD`（三引号 f-string）**：
    `TD` 若改为外部输入将引入注入面（当前是常量，风险为零）；
  - **全部结论只打印到控制台，未落盘**：**违反 PRM 30-20**
    （自检结论必须写入 `data/` 或 `docs/` 下的正式文件）；
  - **`C4 命中原因拆解` 靠字符串匹配 `'PB过高'` / `'分位缺失'`**：
    一旦 `hard_constraints` 的违规文案改动，**统计会静默归零**（无耦合保护）；
  - **无 `pytest` 形式的断言**：边界用例只 `print` 结果，
    **人工肉眼比对**，不能自动判定通过/失败（`tests/test_hard_constraints.py` 才是自动化门禁）；
  - **覆盖率统计口径 `got / max(n, 1) * 100`**：`n=0` 时显示 0.0%，无法区分
    「无数据」与「全缺失」。

【06 维护指引】
  - **必修**：把全部输出同时写入 `data/constraint_check_<TD>.txt`（PRM 30-20）。
  - **必修**：`BASE` 改 `Path(__file__).resolve().parent`（PRM 20-10）。
  - **必修**：`sys.stdout.reconfigure` 移入 `if __name__ == '__main__':` 内。
  - **必修**：`TD` 支持 `--date` 参数（默认仍为 `2026-11-03`，保留可复现性）。
  - **建议**：C4 归因改为**结构化违规码**（如 `C4_QUANTILE_HIGH` / `C4_PB_HIGH` /
    `C4_QUANTILE_MISSING`）而非字符串匹配，消除文案耦合。
  - **建议**：边界用例改为 `assert` 形式（预期淘汰项逐条断言），
    使脚本自身即可作 CI 门禁，与 `tests/test_hard_constraints.py` 互为补充。
  - 按 PRM 10-40，本文件为**已登记的 `_` 前缀长期工具**，保留原名，不新增同类命名。
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
sys.path.insert(0, str(BASE))

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from stockx.db import get_connection
from stockx.hard_constraints import (
    CONSTRAINT_VERSION, HARD_CONSTRAINTS, StockSnapshot, evaluate,
    apply_hard_constraints, assert_no_violation, HardConstraintViolation,
    load_snapshot, volume_regime_score,
)

TD = '2026-11-03'


def make(pe, pb, mv, turn, pq=50.0, amt=5.0, vr=1.2, stage='Stage2-上升期'):
    return StockSnapshot('x', pe, pb, mv, turn, pq, amt, vr, stage)


def main() -> int:
    print(f'版本: {CONSTRAINT_VERSION}  规则数: {len(HARD_CONSTRAINTS)}')

    cases = {
        '合规样本': make(20.0, 2.0, 100.0, 3.0),
        '亏损PE': make(-103.2, 4.27, 39.3, 44.2),
        '负净资产': make(7.7, -25.9, 41.2, 15.4),
        '换手过热': make(32.6, 1.06, 48.3, 18.9),
        '市值不足': make(30.0, 2.0, 45.0, 5.0),
        '边界15%': make(30.0, 2.0, 100.0, 15.0),
        '边界50亿': make(30.0, 2.0, 50.0, 5.0),
        'PE分位95%': make(30.0, 2.0, 100.0, 5.0, pq=95.0),
        '深度价值豁免': make(8.0, 1.2, 100.0, 5.0, pq=5.0),
        'PB过高': make(30.0, 5.2, 100.0, 5.0, pq=40.0),
        'Stage4下跌': make(30.0, 2.0, 100.0, 5.0, stage='Stage4-下跌期'),
        '高位派发': make(30.0, 2.0, 100.0, 11.0, vr=5.2),
        '中小盘缩量': make(30.0, 2.0, 65.0, 5.0, amt=0.8),
        '全缺失': StockSnapshot('x', None, None, None, None),
    }
    print('\n=== 规则边界自检 ===')
    for name, snap in cases.items():
        verdict = evaluate(snap) or ['通过']
        print(f'  {name:<10} -> {verdict}')

    print('\n=== 换手率 × 量比 联合分档 ===')
    for t, v in [(0.3, 1.0), (1.0, 1.2), (2.0, 1.1), (4.0, 1.0),
                 (7.0, 4.0), (7.0, 1.0), (12.0, 2.0), (12.0, 6.0)]:
        s, tag = volume_regime_score(t, v)
        print(f'  换手{t:>5.1f}% 量比{v:>4.1f} -> {s:>5.1f} 分 ({tag})')

    db = get_connection(read_only=True)
    codes = [r[0] for r in db.execute(f"""
        SELECT dk.code FROM daily_kline dk JOIN stock_info si ON dk.code=si.code
        WHERE dk.date=CAST('{TD}' AS DATE) AND dk.close>0 AND dk.close<2000
          AND dk.pct_chg IS NOT NULL
          AND si.name NOT LIKE '%ST%' AND si.name NOT LIKE '%*ST%'
          AND si.code NOT LIKE '4%' AND si.code NOT LIKE '8%' AND si.code NOT LIKE '92%'
    """).fetchall()]

    snaps = load_snapshot(db, TD, codes)
    gate = apply_hard_constraints(db, TD, codes, snapshot=snaps)
    print(f'\n=== {TD} 闸门统计 ===')
    for line in gate.audit_lines():
        print(line)

    print('\n=== 新字段覆盖率 ===')
    n = len(snaps)
    for field_name in ('pe_quantile', 'avg_amount_yi', 'vol_ratio', 'stage'):
        got = sum(1 for s in snaps.values() if getattr(s, field_name) is not None)
        print(f'  {field_name:<14} 可得 {got:,}/{n:,} ({got / max(n, 1) * 100:.1f}%)')

    print('\n=== 趋势阶段分布 ===')
    dist = {}
    for s in snaps.values():
        key = s.stage or '未判定'
        dist[key] = dist.get(key, 0) + 1
    for k, v in sorted(dist.items(), key=lambda x: -x[1]):
        print(f'  {k:<14} {v:>6,} ({v / max(len(snaps), 1) * 100:>5.1f}%)')

    print('\n=== C4 命中原因拆解 ===')
    c4 = {'分位>=90%': 0, 'PB>=5.0': 0, '分位缺失': 0}
    for reasons in gate.rejected.values():
        for r in reasons:
            if r.startswith('C4'):
                if '分位缺失' in r:
                    c4['分位缺失'] += 1
                elif 'PB过高' in r:
                    c4['PB>=5.0'] += 1
                else:
                    c4['分位>=90%'] += 1
    for k, v in c4.items():
        print(f'  {k:<10} {v:>6,}')

    print('\n=== 淘汰归因去重（各约束的唯一边际贡献）===')
    first_only = {}
    for code, reasons in gate.rejected.items():
        if reasons:
            first_only[reasons[0].split()[0]] = first_only.get(reasons[0].split()[0], 0) + 1
    for k in sorted(first_only, key=lambda x: -first_only[x]):
        print(f'  {k} 唯一主因淘汰 {first_only[k]:>6,} 只')

    dup_c1 = sum(1 for reasons in gate.rejected.values()
                 if any(r.startswith('C4') and '分位缺失' in r for r in reasons)
                 and any(r.startswith('C1') for r in reasons))
    print(f'  C4「分位缺失」与 C1 亏损/负净资产重叠 {dup_c1:,} 只 '
          f'（这些标的本就被 C1 剔除，属重复计数）')
    c4_unique = len([1 for reasons in gate.rejected.values()
                     if [r for r in reasons if r.startswith('C4')]
                     and not any(r.startswith('C1') for r in reasons)])
    print(f'  C4 真正独立淘汰（不含 C1 重叠）{c4_unique:,} 只')

    print('\n=== 终检自检（正/反向）===')
    sample = gate.passed[:3]
    assert_no_violation(sample, gate, '正向用例')
    print(f'  合规样本 {sample} 通过终检 ✅')

    try:
        assert_no_violation(['002343', '000701'], gate, '反向用例')
        print('  ❌ 反向用例未触发异常（防线失效）')
        return 1
    except HardConstraintViolation as e:
        print(f'  违约样本被拦截 ✅ → {e}')

    print('\n=== 淘汰样本抽样（前 8）===')
    for code, reasons in list(gate.rejected.items())[:8]:
        print(f'  {code}: {reasons}')

    db.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())