"""stockx/m8_observability/freshness.py — 数据新鲜度监控（M8 可观测性 · 水位线巡检）

【01 模块定位】
  层归属：M8 可观测性层 · 数据新鲜度（回答「数据多久没更新、差了多少」）。
  上游依赖：`storage.read_watermarks()`（同步水位线存储，含每数据类型/标的的 last_date）。
  下游引用：`__init__` 统一导出；告警器（ConsoleAlert / FileAlert）消费 MonitorResult。
  一句话原则：**直观可见的当前状态** —— 哪个数据多久没更新、差了多少行。

【02 作用与目的】
  三项检查：
    1. 水位线 `last_date` 是否落后于最近交易日（默认容忍 2 天）
    2. 是否存在缺失水位线 / 日期格式非法
    3. 按问题条数分级：0 条 = ok，1–3 条 = warning，> 3 条 = error
  目的：数据断供是所有下游结论失真的**源头**，必须在进入因子计算前拦住。

【03 输入 / 输出】
  check() → MonitorResult(name="freshness", status ∈ {ok, warning, error}, message, detail)
  quick_status() → dict{data_type: {latest, lag_days, entries}}（一行式概览）

【04 关键口径】
  - **参考日 = 今天，但跳过周末**：`while weekday() >= 5: ref_date -= 1 day`。
    注意这是**纯日历回退**，不考虑法定节假日与停市 —— 长假期间会系统性误报。
  - `lag = (ref_date - last_date).days` 是**自然日差**，不是交易日差。
  - 容忍阈值 `max_staleness_days` 默认 2，构造时可覆盖。
  - 以下划线开头的水位线键（如 `_meta`）被**跳过**，视为内部元数据。
  - `quick_status` 取每个 data_type 下**所有标的 last_date 的最大值**作为「最新」，
    即「只要有一只更新了就算这类数据新鲜」。

【05 限制与已知缺陷】
  - **节假日盲区**：只跳周末不跳法定假日，春节 / 国庆期间会把正常数据判为 stale
    （长假 7 天 > 2 天阈值 → 必然 error）。正确做法应查交易日历表。
  - **自然日 vs 交易日混用**：`lag` 为自然日差，而阈值语义是「交易日」，
    周一的 lag 天然包含 2 天周末，等于把容忍度悄悄放大。
  - `quick_status` 用「最大 last_date」代表整类数据，会**掩盖个体滞后**：
    5000 只股票里只有 1 只更新到今天，也会显示「lag=0」。
  - `check()` 读取水位线失败时返回 `error`，但 `quick_status()` 同类失败只返回
    `{"error": "Cannot read watermarks"}` 字符串，**两者错误结构不一致**。
  - `except Exception as e` 捕获后仅拼进 message，无 traceback / 无日志落盘，
    线上排障只能看到一行字符串。
  - 状态分级阈值「≤ 3 条 = warning」是**硬编码魔数**，未参数化（PRM 20-40）。
  - 无「行数增量合理性」检查：模块 docstring 声称检查「每日增量行数是否在合理范围内」，
    实现中**完全没有这一项**（名不副实）。
  - 无「超过阈值未更新的数据类型」聚合视图（docstring 第 3 项同样未实现）。
  - `date.fromisoformat` 只接受 `YYYY-MM-DD`；若水位线存的是带时分秒的 ISO 串会抛
    ValueError，被记为 invalid（不崩溃但会误报）。
  - 无并发保护：巡检期间若有同步进程正在写水位线，可能读到半更新状态。

【06 维护指引】
  - 接入交易日历 → 把 `ref_date` 计算改为「最近可得交易日」（符合 PRM 20-30 90 日回退口径）。
  - 补充增量行数检查 → 需 storage 提供按日行数统计接口。
  - 阈值分级 → 建议提为类属性或模块常量区。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ..contracts import Monitor, MonitorResult


class FreshnessMonitor:
    """监控数据新鲜度：水位线 vs 交易日历。

    检查项：
    1. sync_watermark 是否落后于最近交易日
    2. 每日增量行数是否在合理范围内
    3. 是否有超过阈值未更新的数据类型
    """

    def __init__(self, storage, max_staleness_days: int = 2):
        self._storage = storage
        self._max_staleness_days = max_staleness_days

    def check(self) -> MonitorResult:
        """执行新鲜度巡检，返回 ok / warning / error 三态结果。

        读取水位线失败直接返回 error（不抛出），其余情况按问题条数分级。
        """
        issues: list[str] = []
        details: dict[str, Any] = {}

        try:
            watermarks = self._storage.read_watermarks()
        except Exception as e:
            # 只拼消息不回 traceback，线上排障信息不足（见模块 05 节）
            return MonitorResult(
                name="freshness",
                status="error",
                message=f"Failed to read watermarks: {e}",
                checked_at=datetime.now().isoformat(),
            )

        today = date.today()

        # Skip weekends
        # 只跳周末不跳法定节假日（节假日盲区，见模块 05 节）
        ref_date = today
        while ref_date.weekday() >= 5:
            ref_date -= timedelta(days=1)

        for data_type, entries in watermarks.items():
            # 下划线开头为内部元数据（如 _meta），不参与新鲜度判定
            if data_type.startswith("_"):
                continue

            for symbol, info in entries.items():
                last_date_str = info.get("last_date", "")
                # 缺失水位线：记为问题（fail-closed 思路，不默认新鲜）
                if not last_date_str:
                    issues.append(f"{data_type}/{symbol}: no watermark")
                    details[f"{data_type}/{symbol}"] = "missing watermark"
                    continue

                try:
                    last_date = date.fromisoformat(last_date_str)
                except ValueError:
                    # 日期格式非法（如带时分秒的 ISO 串）记为问题
                    issues.append(f"{data_type}/{symbol}: invalid date '{last_date_str}'")
                    continue

                # lag 为自然日差（非交易日差，见模块 05 节）
                lag = (ref_date - last_date).days
                if lag > self._max_staleness_days:
                    issues.append(
                        f"{data_type}/{symbol}: {lag}d stale "
                        f"(last={last_date_str})"
                    )
                    details[f"{data_type}/{symbol}"] = {
                        "lag_days": lag,
                        "last_date": last_date_str,
                        "source": info.get("source", ""),
                    }

        # 三态分级：0 条 ok；≤3 条 warning；>3 条 error（阈值硬编码，见模块 05 节）
        if not issues:
            return MonitorResult(
                name="freshness",
                status="ok",
                message=f"All {len(watermarks)} data types fresh (≤{self._max_staleness_days}d)",
                detail={"watermarks": watermarks},
                checked_at=datetime.now().isoformat(),
            )
        elif len(issues) <= 3:
            return MonitorResult(
                name="freshness",
                status="warning",
                message=f"{len(issues)} stale entries: {'; '.join(issues)}",
                detail=details,
                checked_at=datetime.now().isoformat(),
            )
        else:
            return MonitorResult(
                name="freshness",
                status="error",
                message=f"{len(issues)} stale entries detected",
                detail={"_issues": issues, **details},
                checked_at=datetime.now().isoformat(),
            )

    def quick_status(self) -> dict[str, Any]:
        """一行式概览：每类数据的最新日期与滞后天数（不判状态、不发告警）。

        失败时返回 {'error': str}，与 check() 的 MonitorResult 结构不同（见模块 05 节）。
        """
        try:
            watermarks = self._storage.read_watermarks()
        except Exception:
            return {"error": "Cannot read watermarks"}

        today = date.today()
        # 与 check() 相同的周末回退逻辑（节假日同样未处理）
        ref_date = today
        while ref_date.weekday() >= 5:
            ref_date -= timedelta(days=1)

        status = {}
        for data_type, entries in sorted(watermarks.items()):
            if data_type.startswith("_"):
                continue
            # 取该类数据中最大的 last_date（会掩盖个体滞后，见模块 05 节）
            max_date = None
            for info in entries.values():
                ld = info.get("last_date", "")
                if ld and (max_date is None or ld > max_date):
                    max_date = ld

            lag = None
            if max_date:
                try:
                    lag = (ref_date - date.fromisoformat(max_date)).days
                except ValueError:
                    # 非法日期：lag 保持 None，由调用方自行判断
                    pass

            status[data_type] = {
                "latest": max_date,
                "lag_days": lag,
                "entries": len(entries),
            }

        return status