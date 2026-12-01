"""stockx/m8_observability/alerts.py — 告警通道（M8 可观测性 · 分发层）

【01 模块定位】
  层归属：M8 可观测性层 · 告警**分发**（把 MonitorResult 送到人眼前）。
  上游依赖：`contracts.AlertChannel`（Protocol 接口契约）。
  下游引用：`__init__` 导出；调度脚本在巡检后调用 `send()`。
  一句话原则：**告警通道只负责分发 —— 不做判断。判断逻辑属于 Monitor。**

【02 作用与目的】
  两个最小可用实现：
    ConsoleAlert —— 控制台打印（带级别前缀与时间戳），适合交互调试。
    FileAlert    —— 追加写入日志文件，适合无人值守的定时任务留痕。
  扩展方式：实现 `AlertChannel` Protocol 并在 `ALERT_CHANNEL_REGISTRY` 注册
  （企业微信 / 邮件 / 短信等），无需改动调用方。

【03 输入 / 输出】
  send(message: str, level: str = "warning") → bool（True 表示送达成功）
  FileAlert(log_path: Path | str = "") → 实例；空值回落到 `data/logs/alerts.log`

【04 关键口径】
  - `level` 取 `error` / `warning` / `info`；**其它值一律降级为 warning**（不报错）。
  - ConsoleAlert 时间戳只到**时分秒**（`%H:%M:%S`），无日期。
  - FileAlert 时间戳到**秒**（`isoformat()[:19]`），无时区信息（本地时间）。
  - FileAlert 写入格式：`[LEVEL] 2026-11-07T10:00:00 message\n`（UTF-8 追加）。
  - FileAlert 构造时即 `mkdir(parents=True, exist_ok=True)`，**导入即建目录**。

【05 限制与已知缺陷】
  - **`FileAlert` 构造有副作用**：实例化就创建目录；若默认路径不可写，
    会在构造阶段抛异常（早于 send），且异常类型不是 send 的 False 语义。
  - `send` 的 `except Exception: return False` **完全吞掉异常**：磁盘满 / 权限不足 /
    路径被占用等真实故障都表现为「返回 False」，无日志、无原因，运维无法定位。
  - ConsoleAlert 恒返回 True：`print` 失败（如 stdout 关闭、编码异常）**不会被捕获**，
    可能直接抛异常打断巡检流程。
  - 无「发送失败重试」、无「限流去重」：同一问题每分钟刷屏时控制台/文件会被淹没。
  - 无告警级别过滤：`info` 级别同样落盘，长期运行会累积大量噪声日志。
  - 无轮转（rotation）：`data/logs/alerts.log` 单文件无限增长。
  - FileAlert 每次 send 都 `open()` 一次，无文件句柄复用（高频告警时开销明显）。
  - 未校验 `message` 长度：超长消息（如把整个 issues 列表拼进去）无截断。
  - ConsoleAlert 的 `flush=True` 是对的（避免缓冲丢失），但无编码兜底：
    Windows 控制台若为非 UTF-8 代码页，中文前缀/消息可能乱码（参见 PRM 05-30）。
  - 两实现均**不返回投递凭证**（仅 bool），无法做送达确认与审计闭环。

【06 维护指引】
  - 新增通道 → 实现 `AlertChannel` Protocol 的 `send`，并在注册表登记。
  - 修复静默失败 → 至少在 `except` 中写 stderr 或回落到 ConsoleAlert。
  - 若需日志轮转 → 改用 `logging.handlers.RotatingFileHandler`（属行为变更）。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..contracts import AlertChannel


class ConsoleAlert:
    """控制台告警通道（最简实现，仅打印，恒返回 True）。

    更复杂的通道（企业微信、邮件、日志文件）只需实现 AlertChannel Protocol，
    然后在 ALERT_CHANNEL_REGISTRY 中注册即可。
    """

    name = "console"

    def send(self, message: str, level: str = "warning") -> bool:
        """打印告警到控制台（前缀 + 时分秒时间戳）。

        未知 level 降级为 warning 前缀；print 异常不捕获（见模块 05 节）。
        """
        # 级别 → 前缀映射；未登记级别统一按 WARN 处理
        prefix = {"error": "[ERROR]", "warning": "[WARN]", "info": "[INFO]"}.get(
            level, "[WARN]"
        )
        ts = datetime.now().strftime("%H:%M:%S")
        # flush=True：确保即时可见，避免缓冲区导致告警延迟
        print(f"{prefix} {ts} {message}", flush=True)
        return True


class FileAlert:
    """文件告警通道：追加写入日志文件（UTF-8，无轮转）。"""

    name = "file"

    def __init__(self, log_path: Path | str = ""):
        # 空路径回落到默认日志位置；构造即建目录（有副作用，见模块 05 节）
        self._log_path = Path(log_path) if log_path else Path("data/logs/alerts.log")
        self._log_path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, message: str, level: str = "warning") -> bool:
        """追加一行告警到日志文件；任何异常都被吞掉并返回 False。"""
        try:
            # 时间戳截断到秒（isoformat()[:19] → YYYY-MM-DDTHH:MM:SS）
            ts = datetime.now().isoformat()[:19]
            with open(self._log_path, "a", encoding="utf-8") as f:
                f.write(f"[{level.upper()}] {ts} {message}\n")
            return True
        except Exception:
            # 静默失败：磁盘满 / 权限不足等真实原因不可见（见模块 05 节）
            return False