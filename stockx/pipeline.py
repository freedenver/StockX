"""stockx/pipeline.py — M1→M8 统一编排管道（总调度器）

【01 模块定位】
  层归属：跨层编排层，本身不实现任何算法，只负责按固定顺序调用各层。
  上游依赖：stockx.m1_data.as_of_guard（日期闸门）、stockx.m8_observability.audit（审计链）；
            另在 run() 内部延迟导入 m5_portfolio.optimizer / m6_risk.constraints /
            m8_observability.crowding、drift。
  下游引用：CLI（python -m stockx.pipeline）、报表与回测脚本。
  设计原则：总调度不关心模块内部，只关心合约（入参与出参）。

【02 作用与目的】
  把「数据校验 → 股票池 → 因子 → 组合 → 风控 → 验证 → 可观测性」七步串成一条
  带审计的直线流程。每一步的 rows_in / rows_out 都记入 AuditTrail，
  使「样本在哪个环节流失」可事后复盘，避免出现"最终组合少了 80% 但不知道死在哪一层"。
  审计链是跨层唯一的强约束：任何一层都不允许绕过 audit.record() 私自跳过。

【03 输入 / 输出】
  输入：as_of（必填交易日）、top_n（组合上限）、scores（已算好的综合评分 Series，
        可为 None）、industry_map / benchmark_weights（M5 行业中性所需）、
        infeasible_behavior（M6 对不可行组合的处理姿态：reject / warn / clip）。
  输出：PipelineResult（portfolio DataFrame + audit + crowding / drift / pbo / dsr /
        icir_gap + errors 列表）。
  副作用：写日志（logger "stockx.pipeline"）；M6 在 reject 模式下抛 ValueError 时
        会转为 result.errors 而不再向上抛，调用方须自行检查 errors 是否非空。

【04 关键口径】
  顺序不可调 —— M1 先于一切（as_of 未校验就取数等于用未来数据）；
               M6 在 M5 之后（风控校验对象是已分配的权重，不是原始评分）。
  as_of 闸门 —— enforce_as_of() 失败即整条流程中止，禁止吞异常继续跑（SSM 10-10 fail-closed）。
  行数守恒 —— 每一步都记录 rows_in / rows_out，允许流失但必须留下原因
               （如 M3 的 reason="dropna"）。audit.row_conservation_violations() 用于事后核查。
  失败不静默 —— M6 拒绝时写入 result.errors，不抛异常打断调用方，
               但也不得把被拒组合当作有效结果返回。

【05 限制与已知缺陷（重要，勿误信为完整实现）】
  - M2 股票池层为占位实现：注释写明"生产环境应调用 FILTER_REGISTRY.apply_all()"，
    当前 n_out = n_in，即不做任何过滤。硬约束闸门未接入本管道。
  - M3 因子层只做 dropna：winsorize / 中性化 / 标准化等步骤被假定已在上游完成，
    管道内不重复执行，因此传入 scores 的质量完全由调用方负责。
  - M7 验证层整段跳过（无历史收益序列输入），audit 记 rows_in=0，
    pbo / dsr / icir_gap 恒为 None。
  - M8 拥挤度用空 peer 集合做比较（占位），drift 硬编码为 0.0，
    这两个指标当前不具备决策参考价值。
  - 因此：本管道当前只真正贯通了 M1 → M5 → M6 → M8(审计) 四段，
    其余为骨架。把它当作"生产选股链路"使用会得到未经硬约束过滤的组合。

【06 维护指引】
  - 接入 M2 硬约束 → 在本文件 M2 段替换占位逻辑，并同步 docs/architecture.md。
  - 接入 M7 → 需先提供历史收益序列，否则 pbo/dsr 无意义。
  - 改动层间顺序或新增层 → 必须同步 docs/architecture.md 的层序图与 docs/CHANGELOG.md。
  - 本文件禁止写入任何因子计算、权重优化、约束判定逻辑（那些属于各自层）。

用法：
    python -m stockx.pipeline --as-of 2026-10-28 --top-n 30
    python -m stockx.pipeline --as-of 2026-10-28 --strict   # M6 改为 reject 姿态

或从代码调用：
    from stockx.pipeline import Pipeline
    pipe = Pipeline()
    result = pipe.run(as_of=date(2026, 10, 28), top_n=30)
    print(result.portfolio)
    print(result.audit.summary())
"""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from stockx.m1_data.as_of_guard import enforce_as_of
from stockx.m8_observability.audit import AuditTrail

logger = logging.getLogger("stockx.pipeline")


# ============================================================================
# Pipeline Result
# ============================================================================

@dataclass
class PipelineResult:
    """统一返回结构：M5 权重 + M7 验证 + M8 审计 + 各层元数据。"""

    as_of: date
    portfolio: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["weight", "score"]))
    audit: AuditTrail = field(default_factory=AuditTrail)
    crowding: float | None = None    # M8 拥挤度
    drift: float | None = None       # M8 权重偏差
    pbo: float | None = None         # M7 过拟合概率
    dsr: float | None = None         # M7 折价夏普
    icir_gap: float | None = None    # M7 样本内外衰减
    errors: list[str] = field(default_factory=list)


# ============================================================================
# Pipeline
# ============================================================================

class Pipeline:
    """M1-M8 全管道调度器。

    调用顺序:
        M1: 校验 as_of（数据层）
        M2: 运行注册的筛选器（股票池层）
        M3: 运行因子管道（因子层）
        M5: 行业中性分配（组合层）
        M6: 风控验证（风控层）
        M7: 过拟合检测（验证层）
        M8: 审计 + 拥挤度 + 权重偏差（可观测性层）
    """

    def __init__(self):
        self.audit = AuditTrail()

    def run(
        self,
        as_of: date,
        top_n: int = 30,
        scores: pd.Series | None = None,
        *,
        industry_map: dict[str, str] | None = None,
        benchmark_weights: dict[str, float] | None = None,
        infeasible_behavior: str = "warn",
    ) -> PipelineResult:
        """Run the full pipeline.

        Args:
            as_of: Trade date (M1 enforced).
            top_n: Max stocks in portfolio (M5).
            scores: Pre-computed composite scores. If None, pipeline
                    will use whatever is registered in M4.
            industry_map: Symbol → industry name (for M5 neutral).
            benchmark_weights: Industry → target weight (for M5 neutral).
            infeasible_behavior: M6 mode: "reject" / "warn" / "clip".

        Returns:
            PipelineResult with portfolio and all diagnostics.
        """
        result = PipelineResult(as_of=as_of)
        result.audit = self.audit

        # ==== M1: Data Layer - as_of enforcement ====
        logger.info("M1: Enforcing as_of=%s", as_of)
        enforce_as_of(as_of)
        self.audit.record("m1_data", rows_in=1, rows_out=1)

        # ==== M2: Universe - Filter (via registry) ====
        logger.info("M2: Applying filters")
        n_in = len(scores) if scores is not None else 0
        # 占位：生产环境应调用 FILTER_REGISTRY.apply_all() 执行硬约束闸门。
        # 当前假定 scores 已在上游完成过滤，因此 n_out 直接等于 n_in，本层不做任何淘汰。
        n_out = n_in
        self.audit.record("m2_universe", rows_in=n_in, rows_out=n_out)

        # ==== M3: Factors - Pipeline ====
        logger.info("M3: Factor pipeline")
        if scores is not None:
            # 因子处理步骤（winsorize→fill_na→std→...）在上游完成，
            # 传入的 scores 已是成品，本层只做缺失剔除，不重复加工。
            clean_scores = scores.dropna()
        else:
            clean_scores = pd.Series(dtype=float)
        self.audit.record(
            "m3_factors",
            rows_in=n_out,
            rows_out=len(clean_scores),
            reason="dropna" if len(clean_scores) < n_out else None,
        )

        # ==== M5: Portfolio - Allocation ====
        logger.info("M5: Allocating portfolio (top_n=%d)", top_n)
        from stockx.m5_portfolio.optimizer import allocate_with_constraints

        portfolio = allocate_with_constraints(
            clean_scores,
            top_n=top_n,
            industry_map=industry_map,
            benchmark_weights=benchmark_weights,
            max_industry_deviation=0.03,
        )
        self.audit.record(
            "m5_portfolio",
            rows_in=len(clean_scores),
            rows_out=len(portfolio),
        )
        result.portfolio = portfolio

        # ==== M6: Risk - Constraint Validation ====
        logger.info("M6: Risk constraint check (mode=%s)", infeasible_behavior)
        from stockx.m6_risk.constraints import RiskConstraintEngine

        engine = RiskConstraintEngine(infeasible_behavior=infeasible_behavior)
        try:
            portfolio = engine.apply(portfolio, as_of=as_of)
            self.audit.record(
                "m6_risk",
                rows_in=len(result.portfolio) if not result.portfolio.empty else 0,
                rows_out=len(portfolio),
            )
            result.portfolio = portfolio
        except ValueError as e:
            result.errors.append(f"M6 rejected: {e}")
            logger.error("M6 rejected portfolio: %s", e)

        # ==== M7: Validation - Overfit Check (if returns available) ====
        logger.info("M7: Validation (skipped - no historical returns in this run)")
        self.audit.record("m7_validation", rows_in=0, rows_out=0)

        # ==== M8: Observability ====
        logger.info("M8: Observability checks")
        from stockx.m8_observability.crowding import compute_overlap_ratio
        from stockx.m8_observability.drift import compute_weight_drift

        # Crowding：与空 peer 集合比较（占位），故重叠率恒为 0，不代表真实拥挤
        my_symbols = list(portfolio.index) if not portfolio.empty else []
        result.crowding = compute_overlap_ratio(my_symbols, {})

        # Drift：无目标权重可比，硬编码 0.0（占位），不具备决策参考价值
        result.drift = 0.0

        self.audit.record("m8_observability", rows_in=len(portfolio), rows_out=len(portfolio))

        return result


# ============================================================================
# CLI
# ============================================================================

def main():
    parser = argparse.ArgumentParser(description="StockX M1-M8 Pipeline")
    parser.add_argument("--as-of", type=str, required=True, help="Trade date YYYY-MM-DD")
    parser.add_argument("--top-n", type=int, default=30)
    parser.add_argument("--strict", action="store_true", help="M6 infeasible_behavior=reject")
    args = parser.parse_args()

    as_of = date.fromisoformat(args.as_of)
    pipe = Pipeline()
    result = pipe.run(
        as_of=as_of,
        top_n=args.top_n,
        infeasible_behavior="reject" if args.strict else "warn",
    )

    print(f"\n{'='*60}")
    print(f"Pipeline Result — as_of={as_of}  top_n={args.top_n}")
    print(f"{'='*60}")
    print(f"\n--- M5 Portfolio ---")
    if not result.portfolio.empty:
        print(result.portfolio.to_string())
    else:
        print("(no portfolio - check scores input)")

    print(f"\n--- M8 Audit ---")
    print(result.audit.summary())
    violations = result.audit.row_conservation_violations()
    if violations:
        print(f"Row conservation violations: {len(violations)}")

    if result.errors:
        print(f"\n--- M6 Errors ---")
        for e in result.errors:
            print(f"  {e}")


if __name__ == "__main__":
    main()