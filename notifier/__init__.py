"""notifier/__init__.py — 通知包门面（统一导出 wecom 的公开符号）

【01 模块定位】
  层归属：v3 架构「输出域」· 通知适配层包入口（门面 / Facade）。
  上游依赖：`notifier/wecom.py`（唯一实现所在）。
  下游引用：各同步脚本、报告生成流程，统一 `from notifier import notify`。

【02 作用与目的】
  把 `wecom.py` 的公开 API 集中重导出，让调用方不必关心实现文件位置：
  类（`WecomNotifier`）、结果对象（`NotifyResult`）、异常（`ContentValidationError`）、
  四个校验器、一个分发校验器、五个限制常量与一个限制表。
  **本文件不含任何逻辑**，只有 import + `__all__`。

【03 输入 / 输出】
  无输入。import 后向上暴露 15 个符号（见 `__all__`）。

【04 关键口径】
  - **`__all__` 是公开契约的唯一声明**：`from notifier import *` 只导出这 15 个。
  - **重导出的是「对象引用」**：修改 `wecom` 模块内的可变对象（如 `MSG_TYPE_LIMITS`
    这个 dict）会同时影响所有持有引用的调用方，**它不是拷贝**。
  - 新增公开符号 `必须` 同时改 import 与 `__all__` 两处，否则 `import *` 拿不到。

【05 限制与已知缺陷】
  - **`wecom.py` 里的常量被「冻结」在 import 时刻**：若运行期改
    `wecom.TEXT_MAX_LEN`，本模块已绑定的同名变量**不会跟着变**
    （Python 变量绑定语义），会造成两处值不一致的假象。
  - **未导出 `validate_for_type` 之外的分发能力**：`notify()` 对非 text/markdown
    静默按 text 发送（详见 `wecom.py` 05 节），本门面无法补救。
  - **`datetime` 在 `wecom.py` 中被 import 但未使用**（冗余依赖，不影响本文件）。

【06 维护指引】
  - 新增通知渠道（如钉钉 / 飞书）时，`宜` 保持「每渠道一个模块 + 在此重导出」的模式，
    避免把渠道差异泄漏到调用方。
  - 新增/删除公开符号 → 同步维护 import 与 `__all__` 两处。
"""
from .wecom import (
    WecomNotifier,
    NotifyResult,
    notify,
    ContentValidationError,
    validate_text,
    validate_markdown,
    validate_image,
    validate_news,
    validate_for_type,
    TEXT_MAX_LEN,
    MARKDOWN_MAX_LEN,
    IMAGE_MAX_BYTES,
    NEWS_MAX_COUNT,
    NEWS_DESC_MAX_LEN,
    MSG_TYPE_LIMITS,
)

__all__ = [
    "WecomNotifier",
    "NotifyResult",
    "notify",
    "ContentValidationError",
    "validate_text",
    "validate_markdown",
    "validate_image",
    "validate_news",
    "validate_for_type",
    "TEXT_MAX_LEN",
    "MARKDOWN_MAX_LEN",
    "IMAGE_MAX_BYTES",
    "NEWS_MAX_COUNT",
    "NEWS_DESC_MAX_LEN",
    "MSG_TYPE_LIMITS",
]