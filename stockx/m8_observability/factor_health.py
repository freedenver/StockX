"""stockx/m8_observability/factor_health.py — 因子健康监控（M8 可观测性 · 失效预警）

【01 模块定位】
  层归属：M8 可观测性层 · 因子健康（监测「因子是否在衰减 / 是否变得互相高度相关」）。
  上游依赖：因子 IC 历史序列（{因子名: pd.Series}）、因子面板（index=date, cols=symbol）、
        `contracts.Monitor` / `MonitorResult`。
  下游引用：`__init__` 导出；调度脚本定期巡检，结果经告警通道分发。
  一句话原则：**因子会失效、会衰减、会变得彼此过于相关 —— 这些变化必须被监测到。**

【02 作用与目的】
  两个监控器：
    FactorICMonitor —— 近期 IC 均值 / ICIR / IC 波动率是否显著恶化
    CorrelationStabilityMonitor —— 因子对相关性是否发生结构性断裂或出现新高相关对
  目的：因子失效是**渐进**的，若不监控，失效后仍会按旧权重持续打分。

  参考文献：
    Qian, Hua & Sorensen, Quantitative Equity Portfolio Management, Ch. 6
    Lopez de Prado, Machine Learning for Asset Managers, Ch. 5

【03 输入 / 输出】
  FactorICMonitor(ic_history, recent_window=60).check() → MonitorResult
  FactorICMonitor.decay_alert(factor_name, ic_series) → str | None（单因子快检）
  CorrelationStabilityMonitor(max_high_cor_threshold=0.8)
      .check_stability(factor_panel, recent_cutoff) → MonitorResult
  两个 check 的状态**只会是 ok / warning**，从不产生 error。

【04 关键口径】
  - FactorICMonitor 三项判定（`recent_window` 默认 60）：
      C1 衰减：`full_mean > 0` 且 `recent_mean < full_mean × 0.5`
      C2 ICIR 转负：`recent_icir < -1.0`
      C3 波动放大：`recent_std > full_std × 2`
    其中 ICIR = `mean / std`（**未年化、未乘 √252**，与 M3 ICIR 口径不同）。
  - `decay_alert` 是更严的单因子快检：要求样本 ≥ `recent_window × 2`，
    且 `full_mean > 0.01` 与 `recent_mean < full_mean × 0.3` 同时成立。
  - CorrelationStabilityMonitor：逐日截面 Pearson 再对日期取算术平均；
    结构性断裂 = `|recent - full| > 0.3` **且** 近期有效日 ≥ 10；
    高相关 = `|recent_cor| > max_high_cor_threshold`（默认 0.8）。
  - `recent_cutoff` 由调用方传入（本模块不自算），`common_dates < 30` 的因子对直接跳过。

【05 限制与已知缺陷】
  - **`or 1e-8` 保护在 pandas 上会失效**：`ic.std()` 返回 `np.float64`，为 0 时是
    falsy 才会走 1e-8；但若 std 为 NaN（样本含 NaN 已被 dropna 排除，风险较低），
    `bool(np.nan)` 为 True，`or` 不会生效 —— 保护不完整。
  - **阈值全是硬编码魔数**（0.5 / −1.0 / 2 / 0.01 / 0.3 / 0.8 / 30 / 10），
    分散在函数体内，违反 PRM 20-40；改阈值需逐处修改。
  - **ICIR 口径与 M3 不一致**：此处 `mean/std` 为原始 ICIR，M3 `compute_icir` 会年化；
    同一个因子在两处会得到数量级不同的 ICIR，判断结论可能互相矛盾。
  - `check()` 的 insufficient_data 分支只写 details **不记 issue**：
    数据不足时状态仍为 ok（消息「All N factors stable」），
    **违反 fail-closed**（SSM 10-10 精神）—— 数据不足应至少 warning。
  - 状态永远只有 ok / warning，**没有 error 级别**：IC 严重转负等致命情形
    与轻微波动同级，告警优先级无法区分。
  - 两个 check 都**没有检查 `factor_panel` 是否为空**：空 dict 会返回
    「All 0 factor pairs stable」，被误读为健康。
  - `CorrelationStabilityMonitor` 的 `recent_dates` 若为空（cutoff 晚于全部数据），
    `recent_cor = 0.0`（**默认值兜底**），会制造「相关性突然归零」的假信号
    或掩盖真实的断裂 —— 属静默降级。
  - `full_cor` / `recent_cor` 缺样本时同样回落 0.0，而非 NaN，语义失真。
  - 因子对计算为 O(n² × 日期数 × 截面) 双重循环，长历史下极慢。
  - `details[pair]` 用 `round()` 截断到 4 位，仅用于展示；判定用的是未 round 的原值
    （可接受，但展示与判定可能看起来不一致）。
  - 无「多因子联合失效」视图：单因子逐个报警，无法识别「整个维度（如动量族）集体失效」。
  - 未与 `FactorICMonitor` 共享截面相关实现（与 crossval.factor_correlation_matrix
    逻辑重复，三处各写一份）。

【06 维护指引】
  - 阈值收敛 → 提到类属性 / 模块常量区，并按 PRM 40-10 先做归因去重统计。
  - 补 error 级别 → 建议「ICIR < −1 且 IC 均值跌破 50%」同时成立时升为 error。
  - 修 fail-closed → insufficient_data 至少返回 warning 并在 issues 中记录。
  - 相关计算去重 → 建议复用 `crossval.factor_correlation_matrix`（注意其算术平均缺陷）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..contracts import Monitor, MonitorResult


class FactorICMonitor:
    """因子 IC 衰退监控。

    检查项：
    1. 近期 IC 均值是否跌破历史均值的 50%
    2. 近期 IC 标准差是否异常增大（IC 不稳定）
    3. ICIR 是否变负

    参考：Qian, Hua & Sorensen, Quantitative Equity Portfolio Management, Ch. 6
    """

    name = "factor_ic"

    def __init__(
        self,
        ic_history: dict[str, pd.Series],
        recent_window: int = 60,
    ):
        self._ic_history = ic_history
        self._recent_window = recent_window

    def check(self) -> MonitorResult:
        """逐因子检查 IC 衰减 / ICIR 转负 / IC 波动放大三项信号。

        数据不足的因子只写 details 不记 issue（状态仍为 ok，见模块 05 节）。
        """
        issues: list[str] = []
        details: dict[str, Any] = {}

        for factor_name, ic_series in self._ic_history.items():
            ic = ic_series.dropna()
            # 样本不足近期窗口：跳过判定（不记 issue，违反 fail-closed，见模块 05 节）
            if len(ic) < self._recent_window:
                details[factor_name] = {"status": "insufficient_data"}
                continue

            full_mean = ic.mean()
            # `or 1e-8` 仅对 0 有效，NaN 时保护失效（见模块 05 节）
            full_std = ic.std() or 1e-8
            # 近期窗口取序列尾部（假定 IC 序列按日期升序）
            recent = ic.tail(self._recent_window)
            recent_mean = recent.mean()
            recent_std = recent.std()
            # 未年化 ICIR（与 M3 口径不同，见模块 05 节）
            recent_icir = recent_mean / (recent_std or 1e-8)

            # Check 1: IC significantly decayed
            # 仅当历史 IC 为正时才判「衰减」；历史已为负则无衰减语义
            if full_mean > 0 and recent_mean < full_mean * 0.5:
                issues.append(
                    f"{factor_name}: IC decayed from {full_mean:.4f} to {recent_mean:.4f}"
                )

            # Check 2: ICIR went negative
            # 阈值 -1.0：不仅是负，且负得显著才报警
            if recent_icir < -1.0:
                issues.append(
                    f"{factor_name}: ICIR negative ({recent_icir:.2f})"
                )

            # Check 3: IC volatility spiked
            # 近期波动超过历史 2 倍：因子表现不稳定
            if recent_std > full_std * 2:
                issues.append(
                    f"{factor_name}: IC volatility spike ({full_std:.4f} → {recent_std:.4f})"
                )

            details[factor_name] = {
                "full_mean_ic": float(full_mean),
                "recent_mean_ic": float(recent_mean),
                "full_icir": float(full_mean / full_std),
                "recent_icir": float(recent_icir),
                "n_obs": len(ic),
            }

        # 状态只有 ok / warning 两级（无 error，见模块 05 节）
        if not issues:
            return MonitorResult(
                name="factor_ic",
                status="ok",
                message=f"All {len(self._ic_history)} factors stable",
                detail=details,
                checked_at=datetime.now().isoformat(),
            )
        else:
            return MonitorResult(
                name="factor_ic",
                status="warning",
                message=f"{len(issues)} factor IC issues: {'; '.join(issues)}",
                detail={"issues": issues, **details},
                checked_at=datetime.now().isoformat(),
            )

    def decay_alert(self, factor_name: str, ic_series: pd.Series) -> Optional[str]:
        """单因子快检：IC 严重衰减时返回告警文案，否则返回 None。

        判定比 check() 更严：样本需 ≥ 2 倍窗口，且历史 IC > 0.01、近期跌破 30%。
        """
        ic = ic_series.dropna()
        # 样本不足两个窗口：无法对比「历史 vs 近期」，不报警
        if len(ic) < self._recent_window * 2:
            return None

        full_mean = ic.mean()
        recent_mean = ic.tail(self._recent_window).mean()
        # 历史 IC 本身极弱（≤0.01）时不做「衰减」判定，避免噪声误报
        if full_mean > 0.01 and recent_mean < full_mean * 0.3:
            return f"{factor_name}: severe IC decay ({full_mean:.4f} → {recent_mean:.4f})"
        return None


class CorrelationStabilityMonitor:
    """因子相关性稳定性监控。

    检查：
    1. 近期因子对相关性 vs 历史均值是否有结构性断裂（|Δρ| > 0.3）
    2. 是否有新的高相关因子对（|ρ| > 0.8）

    参考：Lopez de Prado, Machine Learning for Asset Managers, Ch. 5
    """

    name = "factor_correlation"

    def __init__(self, max_high_cor_threshold: float = 0.8):
        self._max_high_cor_threshold = max_high_cor_threshold

    def check_stability(
        self,
        factor_panel: dict[str, pd.DataFrame],
        recent_cutoff: date,
    ) -> MonitorResult:
        """对比「全历史」与「近期」的因子对相关性，识别结构性断裂与新高相关。

        recent_cutoff 由调用方给定；公共日期 < 30 的因子对跳过。
        """
        issues: list[str] = []
        factor_names = list(factor_panel.keys())
        details: dict = {}

        for i, fa in enumerate(factor_names):
            df_a = factor_panel[fa]
            for j, fb in enumerate(factor_names):
                # 只算上三角，避免重复计算同一对因子
                if j <= i:
                    continue

                df_b = factor_panel[fb]
                common_dates = df_a.index.intersection(df_b.index)
                # 公共日期不足 30 天：相关性不可信，跳过该对
                if len(common_dates) < 30:
                    continue

                # Full history correlation
                # 全历史：逐日截面 Pearson 后取算术平均
                full_cors = []
                for dt in common_dates:
                    a = df_a.loc[dt].dropna()
                    b = df_b.loc[dt].dropna()
                    sym = a.index.intersection(b.index)
                    if len(sym) < 10:
                        continue
                    c = a[sym].corr(b[sym])
                    if not np.isnan(c):
                        full_cors.append(c)
                # 缺样本回落 0.0 而非 NaN（静默降级，见模块 05 节）
                full_cor = np.mean(full_cors) if full_cors else 0.0

                # Recent correlation
                # 近期：只保留 cutoff 之后的日期
                recent_dates = [d for d in common_dates if d >= recent_cutoff]
                recent_cors = []
                for dt in recent_dates:
                    a = df_a.loc[dt].dropna()
                    b = df_b.loc[dt].dropna()
                    sym = a.index.intersection(b.index)
                    if len(sym) < 10:
                        continue
                    c = a[sym].corr(b[sym])
                    if not np.isnan(c):
                        recent_cors.append(c)
                # 近期无样本时回落 0.0，会制造「相关性归零」假信号（见模块 05 节）
                recent_cor = np.mean(recent_cors) if recent_cors else 0.0

                pair = f"{fa}/{fb}"
                details[pair] = {
                    "full_correlation": round(full_cor, 4),
                    "recent_correlation": round(recent_cor, 4),
                    "delta": round(recent_cor - full_cor, 4),
                }

                # Structural break check
                # 断裂判定：变化幅度 > 0.3 且近期有效日 ≥ 10（样本不足不判）
                if abs(recent_cor - full_cor) > 0.3 and len(recent_cors) >= 10:
                    issues.append(
                        f"{pair}: correlation shift {full_cor:.3f} → {recent_cor:.3f}"
                    )

                # High correlation check
                # 高相关判定：近期绝对值超过阈值（0.8），冗余因子对
                if abs(recent_cor) > self._max_high_cor_threshold:
                    issues.append(
                        f"{pair}: high correlation ({recent_cor:.3f})"
                    )

        # 同样只有 ok / warning 两级
        if not issues:
            return MonitorResult(
                name="factor_correlation",
                status="ok",
                message=f"All {len(details)} factor pairs stable",
                detail=details,
                checked_at=datetime.now().isoformat(),
            )
        else:
            return MonitorResult(
                name="factor_correlation",
                status="warning",
                message=f"{len(issues)} correlation issues",
                detail={"issues": issues, **details},
                checked_at=datetime.now().isoformat(),
            )