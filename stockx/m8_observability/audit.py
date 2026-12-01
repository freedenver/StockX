"""stockx/m8_observability/audit.py — 审计追踪与行数守恒（M8 可观测性 · 数据守恒）

【01 模块定位】
  层归属：M8 可观测性层 · 审计追踪（记录每层「进多少行、出多少行、差多少、为什么」）。
  上游依赖：无（纯内存记录器，不访问数据库 / 不写文件）。
  下游引用：管道流程在每个模块前后调用 `record()`，收尾时取 `violations` / `summary`。
  一句话原则：**每一层处理前后的行数必须可审计 —— 少了一行就必须有人解释。**

  需求原文：
    「行数守恒：每层传入传出必须相等，不等则必须记录原因。」
    「所有模块必须产生 [timestamp, module, rows_in, rows_out] 审计记录。」

【02 作用与目的】
  提供行数守恒的最小审计闭环：
    record()                       —— 追加一条审计记录（含 delta 与 reason）
    row_conservation_violations()  —— 找出所有 rows_in != rows_out 的记录
    summary()                      —— 汇总模块数与进出总行数
  目的：行数异常是**静默数据损坏**最直接的信号，必须逐层可回溯。

【03 输入 / 输出】
  AuditTrail() → 实例（records 初始为空列表）
  record(module, rows_in, rows_out, reason=None) → None（追加到 records）
  row_conservation_violations() → list[dict]（过滤 delta != 0 的记录）
  summary() → dict{modules, total_rows_in, total_rows_out}

  每条记录的字段：
    timestamp (datetime, UTC) / module (str) / rows_in / rows_out / delta / reason

【04 关键口径】
  - `delta = rows_out − rows_in`；**负值表示过滤 / 淘汰，正值表示扩增**（如因子展开）。
  - timestamp 使用 `datetime.now(timezone.utc)`（**带时区**，与其它模块的
    naive 本地时间不同，见 05 节）。
  - 记录**只追加不修改**：无更新 / 无删除接口。
  - `row_conservation_violations` 用 `rows_in != rows_out` 判断，等价于 delta != 0。

【05 限制与已知缺陷】
  - **`reason` 不强制**：`reason=None` 是默认值，行数变化时**不校验是否填了原因**，
    与需求「不等则必须记录原因」直接冲突 —— 违规记录可静默通过。
  - **审计记录只存内存**：进程退出即丢失，无持久化（不写 DuckDB / 不写 JSONL），
    跨进程与事后审计都做不到；需求中的「审计记录」实际未落盘。
  - **时区口径不一致**：本模块用 `timezone.utc`，而 alerts / freshness 用
    `datetime.now()`（本地 naive）；跨模块拼接日志时时间轴会错位（东八区差 8 小时）。
  - `summary()` 的 `total_rows_in/out` 是**跨模块简单累加**，语义无意义：
    同一批标的经过 M2→M3→M4 会被重复计入三次，总和不能代表「全流程行数」。
  - `summary()` 不返回违规数 / 违规模块名，需要调用方再调一次 violations 才知道。
  - 无 `rows_in` / `rows_out` 的非负校验：负数也能写入。
  - 无模块名唯一性约束：同一 module 可被 record 多次（滚动窗口下属正常，
    但 summary 的 `modules` 计数会重复计数）。
  - 无记录上限 / 无环形缓冲：长时间运行 records 列表无限增长。
  - 无「期望行数」或「合法区间」校验：只知道变了，不知道变得是否合理。

【06 维护指引】
  - 若要强制原因 → 在 record 内对 delta != 0 且 reason 为空的情况抛异常或记 warning。
  - 若要持久化 → 增加 `to_jsonl(path)` 或写 DuckDB 审计表（需同步 SCHEMA.md）。
  - 统一时区 → 建议全项目统一用 UTC 或统一用本地时间（当前不一致）。
  - summary 语义 → 建议改为「按 module 分组统计」，而非简单累加。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


class AuditTrail:
    """Audit trail for row conservation across pipeline modules."""

    def __init__(self):
        self.records: list[dict[str, Any]] = []

    def record(
        self,
        module: str,
        rows_in: int,
        rows_out: int,
        reason: str | None = None,
    ):
        """Record a module's row transformation.

        Args:
            module: Module name (e.g., "m2_universe").
            rows_in: Number of rows entering the module.
            rows_out: Number of rows exiting the module.
            reason: Explanation for row count change.
        """
        # 追加式记录：不校验 reason 是否填写（与需求冲突，见模块 05 节）
        self.records.append({
            # 带时区 UTC（与其它模块的本地 naive 时间不一致，见模块 05 节）
            "timestamp": datetime.now(timezone.utc),
            "module": module,
            "rows_in": rows_in,
            "rows_out": rows_out,
            # delta 负值 = 淘汰/过滤；正值 = 扩增
            "delta": rows_out - rows_in,
            "reason": reason,
        })

    def row_conservation_violations(self) -> list[dict[str, Any]]:
        """返回所有行数不守恒的记录（rows_in != rows_out）。"""
        return [r for r in self.records if r["rows_in"] != r["rows_out"]]

    def summary(self) -> dict[str, Any]:
        """返回审计汇总（模块数 + 进出总行数）。

        注意：total_rows_in/out 是跨模块简单累加，同一批标的会被重复计入
        （见模块 05 节），不能代表全流程真实行数。
        """
        # 空审计：返回全零，避免调用方除零 / KeyError
        if not self.records:
            return {"modules": 0, "total_rows_in": 0, "total_rows_out": 0}

        return {
            "modules": len(self.records),
            "total_rows_in": sum(r["rows_in"] for r in self.records),
            "total_rows_out": sum(r["rows_out"] for r in self.records),
        }