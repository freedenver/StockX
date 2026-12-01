r"""notifier/wecom.py — 企业微信 Webhook 机器人通知模块（WecomNotifier）

【01 模块定位】
  层归属：v3 架构「输出域」· 通知适配层（企业微信群机器人）。
  上游依赖：`requests`（HTTP 客户端）、标准库（argparse / re / base64 / dataclass）。
  下游引用：`notifier/__init__.py`（统一门面）、各同步脚本 / 报告生成后的推送环节。
  一句话原则：**通知是「尽力而为」的旁路动作** —— 失败绝不能影响主流程，
  因此所有发送失败都被封装成 `NotifyResult(ok=False)` 而非抛异常。

【02 作用与目的】
  封装企业微信群机器人 Webhook 的 6 种消息类型发送 + 内容合法性校验：
    - 发送前**本地校验**（长度 / 空值 / 危险标签 / base64 有效性 / URL 格式），
      避免把不合规内容发出去被企微拒绝（省一次往返、错误信息更准确）；
    - 发送后把企微返回的 `errcode` / `errmsg` 统一包装成 `NotifyResult`，
      调用方只需判 `r.ok`；
    - 提供三种使用入口：`notify()` 快捷函数、`WecomNotifier` 类实例、
      命令行 `python notifier/wecom.py -w <url> -c <content>`。

  能力清单：
    send_text / send_markdown / send_image / send_news / send_file / send_template_card

  消息类型与内容限制（常量见模块顶部）：
    text         纯文本，最长 `TEXT_MAX_LEN`(2048) 字符，支持 @人
    markdown     Markdown，最长 `MARKDOWN_MAX_LEN`(4096) 字符，不支持 @人
    image        图片，base64 解码后 ≤ `IMAGE_MAX_BYTES`(2MB)
    news         图文链接，`NEWS_MIN_COUNT`~`NEWS_MAX_COUNT`(1~8) 篇，
                 每篇描述 ≤ `NEWS_DESC_MAX_LEN`(512) 字符
    file         文件，需先通过上传接口获取 media_id
    template_card 模板卡片，结构由企微后台定义

  设计要点：
    - **结果对象化**：`NotifyResult` 是 dataclass，`__bool__` 委托 `ok`，
      所以 `if notify(...):` 与 `if r.ok:` 等价。
    - **校验可开关**：`WecomNotifier(validate=False)` 关闭校验（信任调用方）。
    - **纯函数校验器**：`validate_text` / `validate_markdown` / `validate_image` /
      `validate_news` 均不依赖实例，可单独使用；失败抛 `ContentValidationError`。
    - **`errcode` 语义**：`0` = 成功；`400` = 本地校验拒绝（**非企微返回**）；
      `-1` = 网络异常（`_post` 兜底）；其它 = 企微真实返回码。

【03 输入 / 输出】
  `notify(webhook_url, content, msg_type="text", ...) -> NotifyResult`
  `WecomNotifier(webhook_url, validate=True)` → `.send_*(...) -> NotifyResult`
  `validate_for_type(msg_type, content) -> NotifyResult`（只校验不发送）
  各 `validate_*(content) -> 原内容`（校验通过原样返回，失败抛异常）
  `NotifyResult`：`ok` / `errcode` / `error` / `msg_type` / `raw`

【04 关键口径】
  - **长度限制是「字符数」而非字节数**：`len(content)` 计中文字符为 1，
    企微实际按 UTF-8 字节计 2048 上限，**中文长文本可能本地通过但被企微拒绝**（见 05 节）。
  - **`msg_type` 白名单**：`validate_for_type` 只认 text / markdown / image / news，
    file / template_card 走各自的非空校验。
  - **危险标签正则**：`<script` / `javascript:` / `on\w+\s*=` 三条，
    命中任一即拒绝（见 05 节误杀风险）。
  - **HTTP 超时固定 10 秒**，无重试（通知不重试，避免重复打扰）。
  - **URL 必须含 `key=`**：构造时校验，防误传普通 URL。

【05 限制与已知缺陷】
  - **`notify()` 的 `**kwargs` 与 `send_markdown` 签名不兼容（严重）**：
    `notify(..., msg_type="markdown", foo=1)` 会把 `foo` 透传给
    `send_markdown(content, **kwargs)`，而该方法**不接受任何额外参数**，
    直接 `TypeError`。当前只有调用方不传 kwargs 才安全。
  - **`notify()` 丢弃 file / image / news / template_card**：快捷函数只支持
    text / markdown，其它 `msg_type` 会被静默当成 text 发送（走 `send_text`），
    **内容会被错误地包装成纯文本**。
  - **`_check_dangerous` 正则过宽（误杀）**：`on\w+\s*=` 会命中任何
    「on 开头的单词 + 等号」，如 `"on = 3"`、`"version=1"` 中的 `on=`；
    `<script` 会命中技术文档里的代码片段。**合法内容被拒，且错误信息只说
    「不安全标签」，调用方无法定位**。
  - **长度按字符计（口径偏差）**：企微 text 上限是 2048 **字节**，
    中文占 3 字节 → 实际只能发 ~682 个汉字，本地校验会放行超长中文。
  - **`_post` 吞掉所有异常**：`requests.post` 的 DNS 失败 / 超时 / 非 JSON 响应
    全部被转成 `{"errcode": -1}`，**与企微业务错误码 -1 混淆**；
    且 `resp.json()` 抛异常时（返回 HTML 错误页）也走同一兜底，丢失状态码。
  - **无 `errcode` 分级处理**：企微的 `45009`（接口调用超限）、
    `93000`（机器人被移出群）等需要不同处置，当前一律返回 `ok=False`。
  - **`send_image` 要求调用方自备 `md5`**：本模块不计算 md5，
    传错 md5 企微会拒收，且本地校验不检查 md5 合法性。
  - **`is_ok()` 是冗余包装**：等价于 `result.ok`，属历史遗留。
  - **`main()` 只支持 text / markdown**：命令行无法发图片 / 图文。
  - **`sys.exit(1)` 依赖全局 sys**：作为库被 import 时不会触发（有 `__main__` 保护，
    属正确），但 `main()` 内直接 exit 不利于被其它脚本复用。
  - **webhook_url 无脱敏**：错误日志 / 异常信息里若打印 url 会泄漏 `key=`
    （当前 `_post` 不打印 url，风险可控，但新增日志时需注意）。

【06 维护指引】
  - **必修**：`notify()` 删除 `**kwargs` 透传，或给 `send_markdown` 加 `**kwargs`。
  - **必修**：`notify()` 对非 text/markdown 的 `msg_type` 应**显式报错**
    而非静默按 text 发送。
  - **必修**：长度校验改为「UTF-8 字节数」`len(content.encode("utf-8"))`。
  - **必修**：`_check_dangerous` 的正则加词边界（`\bon\w+\s*=`），
    并放宽 `<script` 为 `<script[^>]*>`。
  - **必修**：`_post` 区分「网络异常」与「业务错误码」，建议用
    `errcode=-2` 表示网络层失败，避免与企微 -1 撞码。
  - 新增消息类型 → 加 `validate_*` + `send_*` + 在 `notifier/__init__.py` 的
    `__all__` 登记。
  - 常量（长度上限）集中在本模块顶部（PRM 20-40），改限制只改常量。

使用示例：
    # 方式1: 快捷函数
    from notifier import notify, NotifyResult
    r: NotifyResult = notify(webhook_url, "数据更新完成")
    if r.ok:
        print("发送成功")
    else:
        print(f"发送失败: {r.error}")

    # 方式2: 类实例 (支持所有消息类型)
    from notifier import WecomNotifier
    n = WecomNotifier(webhook_url)
    r = n.send_text("文本消息")
    r = n.send_markdown("## 标题\\n> 内容")
    r = n.send_news([{"title": "标题", "url": "https://..."}])

    # 方式3: 命令行
    python notifier/wecom.py -w "https://qyapi...key=xxx" -c "消息" -t text

    # 关闭内容校验 (信任调用方)
    n = WecomNotifier(webhook_url, validate=False)

    # 单独校验内容 (不发送)
    from notifier import validate_for_type
    r = validate_for_type("text", "要发送的内容")
    if not r.ok:
        print(f"内容不合法: {r.error}")
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import requests


# ---- 内容限制常量（唯一来源，改限制只改这里；见模块 04 / 06 节）----
TEXT_MAX_LEN = 2048
MARKDOWN_MAX_LEN = 4096
IMAGE_MAX_BYTES = 2 * 1024 * 1024
NEWS_MIN_COUNT = 1
NEWS_MAX_COUNT = 8
NEWS_DESC_MAX_LEN = 512

MSG_TYPE_LIMITS = {
    "text": TEXT_MAX_LEN,
    "markdown": MARKDOWN_MAX_LEN,
}

# 危险内容黑名单（正则过宽会误杀，见模块 05 节）
_INVALID_PATTERNS = [
    re.compile(r"<script", re.IGNORECASE),
    re.compile(r"javascript:", re.IGNORECASE),
    re.compile(r"on\w+\s*=", re.IGNORECASE),
]


@dataclass
class NotifyResult:
    """通知发送结果（`__bool__` 委托 `ok`，见模块 02 节）

    Attributes:
        ok:       是否成功 (errcode == 0)
        errcode:  错误码，0=成功，400=本地校验拒绝，-1=网络异常，其他=企微返回
        error:    错误描述，成功时为空字符串
        msg_type: 消息类型
        raw:      企微原始返回 dict
    """
    ok: bool
    errcode: int
    error: str
    msg_type: str
    raw: dict = field(default_factory=dict)

    @staticmethod
    def success(msg_type: str, raw: dict) -> NotifyResult:
        """构造成功结果（errcode 固定 0）。"""
        return NotifyResult(ok=True, errcode=0, error="", msg_type=msg_type, raw=raw)

    @staticmethod
    def fail(errcode: int, error: str, msg_type: str) -> NotifyResult:
        """构造失败结果（raw 置空，不携带服务端响应）。"""
        return NotifyResult(ok=False, errcode=errcode, error=error, msg_type=msg_type, raw={})

    def __bool__(self) -> bool:
        """布尔化：`if result:` 等价于 `if result.ok:`。"""
        return self.ok

    def __repr__(self) -> str:
        """便于日志打印：成功只显示类型，失败带 errcode + error。"""
        if self.ok:
            return f"NotifyResult(ok=True, msg_type={self.msg_type!r})"
        return f"NotifyResult(ok=False, errcode={self.errcode}, error={self.error!r})"


class ContentValidationError(ValueError):
    """内容校验失败（本地拒绝，对应 errcode=400）。"""
    pass


def validate_text(content: str) -> str:
    """校验 text 消息内容

    规则: 非空、≤`TEXT_MAX_LEN` 字符、无危险标签
    Raises:
        ContentValidationError: 内容不合法
    """
    if not content or not content.strip():
        raise ContentValidationError("文本内容不能为空")
    # 注意：按字符计，非 UTF-8 字节（口径偏差见模块 05 节）
    if len(content) > TEXT_MAX_LEN:
        raise ContentValidationError(
            f"text 消息内容超长: {len(content)} > {TEXT_MAX_LEN} 字符"
        )
    _check_dangerous(content)
    return content


def validate_markdown(content: str) -> str:
    """校验 markdown 消息内容

    规则: 非空、≤`MARKDOWN_MAX_LEN` 字符、无危险标签
    Raises:
        ContentValidationError: 内容不合法
    """
    if not content or not content.strip():
        raise ContentValidationError("Markdown 内容不能为空")
    if len(content) > MARKDOWN_MAX_LEN:
        raise ContentValidationError(
            f"markdown 消息内容超长: {len(content)} > {MARKDOWN_MAX_LEN} 字符"
        )
    _check_dangerous(content)
    return content


def validate_image(base64_data: str) -> str:
    """校验 image 消息内容

    规则: 非空、有效 base64、解码后 ≤`IMAGE_MAX_BYTES`
    Raises:
        ContentValidationError: 内容不合法
    """
    if not base64_data:
        raise ContentValidationError("图片 base64 数据不能为空")
    import base64
    try:
        # validate=True：非法字符直接抛错，不做宽松容错
        raw = base64.b64decode(base64_data, validate=True)
    except Exception:
        raise ContentValidationError("无效的 base64 编码")
    if len(raw) > IMAGE_MAX_BYTES:
        raise ContentValidationError(
            f"image 消息超限: {len(raw)} > {IMAGE_MAX_BYTES} 字节"
        )
    return base64_data


def validate_news(articles: list[dict]) -> list[dict]:
    """校验 news 图文消息内容

    规则: 文章数 `NEWS_MIN_COUNT`~`NEWS_MAX_COUNT`、标题非空、
          描述 ≤`NEWS_DESC_MAX_LEN`、URL 以 http(s) 开头
    Raises:
        ContentValidationError: 内容不合法
    """
    if not articles:
        raise ContentValidationError("图文消息文章列表不能为空")
    if len(articles) < NEWS_MIN_COUNT or len(articles) > NEWS_MAX_COUNT:
        raise ContentValidationError(
            f"news 消息文章数 {len(articles)} 不在 [{NEWS_MIN_COUNT}, {NEWS_MAX_COUNT}] 范围内"
        )
    for i, art in enumerate(articles):
        title = art.get("title", "")
        if not title or not title.strip():
            raise ContentValidationError(f"第 {i+1} 篇文章标题不能为空")
        desc = art.get("description", "")
        if len(desc) > NEWS_DESC_MAX_LEN:
            raise ContentValidationError(
                f"第 {i+1} 篇文章描述超长: {len(desc)} > {NEWS_DESC_MAX_LEN}"
            )
        url = art.get("url", "")
        # URL 允许为空（企微支持无链接图文），非空时必须 http(s)
        if url and not url.startswith(("http://", "https://")):
            raise ContentValidationError(f"第 {i+1} 篇文章 URL 格式无效")
    return articles


def validate_for_type(msg_type: str, content: Any) -> NotifyResult:
    """按消息类型校验内容，返回 NotifyResult (不发送)

    Args:
        msg_type: 消息类型 "text" / "markdown" / "image" / "news"
        content:  待校验内容 (text/markdown 为 str, image 为 base64 str, news 为 list[dict])

    Returns:
        NotifyResult: ok=True 表示校验通过，ok=False 表示不合法并附带 error 描述

    示例:
        r = validate_for_type("text", "hello")
        r = validate_for_type("markdown", "# title" * 1000)
        if not r.ok:
            print(r.error)
    """
    try:
        if msg_type == "text":
            validate_text(content)
        elif msg_type == "markdown":
            validate_markdown(content)
        elif msg_type == "image":
            validate_image(content)
        elif msg_type == "news":
            validate_news(content)
        else:
            return NotifyResult.fail(400, f"不支持的消息类型: {msg_type}", msg_type)
    except ContentValidationError as e:
        return NotifyResult.fail(400, str(e), msg_type)
    return NotifyResult.success(msg_type, {})


def _check_dangerous(content: str):
    """危险内容黑名单检查：命中任一正则即抛 `ContentValidationError`。

    当前三条正则过宽，可能误杀合法文本（见模块 05 节）。
    """
    for pat in _INVALID_PATTERNS:
        if pat.search(content):
            raise ContentValidationError("内容包含不安全标签，已拒绝")


class WecomNotifier:
    """企业微信 Webhook 机器人通知器

    Args:
        webhook_url: 企微群机器人 Webhook URL (需包含 key= 参数)
        validate:    是否开启内容校验 (默认 True)

    使用:
        n = WecomNotifier("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx")
        r = n.send_text("hello")       # r.ok, r.errcode, r.error
        r = n.send_markdown("## 标题")  # r: NotifyResult
    """

    def __init__(self, webhook_url: str, validate: bool = True):
        # 构造即校验 URL 形态：必须含 key=，否则后续每次请求都必然失败
        if not webhook_url or "key=" not in webhook_url:
            raise ValueError("无效的企业微信 Webhook URL，需包含 key= 参数")
        self.webhook_url = webhook_url
        self.validate = validate

    def _post(self, payload: dict) -> dict:
        """底层 HTTP POST：**吞掉所有异常**，统一返回 dict（见模块 05 节）。

        网络失败 / 非 JSON 响应都归为 `{"errcode": -1}`，与企微业务码 -1 撞码。
        """
        try:
            resp = requests.post(
                self.webhook_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=10,
            )
            return resp.json()
        except Exception as e:
            return {"errcode": -1, "errmsg": str(e)}

    def _dispatch(self, msg_type: str, payload: dict) -> NotifyResult:
        """统一出口：发送并把企微响应翻译成 `NotifyResult`。

        `errcode == 0` 视为成功，其余原样透出 errcode / errmsg。
        """
        raw = self._post(payload)
        if raw.get("errcode") == 0:
            return NotifyResult.success(msg_type, raw)
        return NotifyResult(
            ok=False,
            errcode=raw.get("errcode", -1),
            error=raw.get("errmsg", "unknown"),
            msg_type=msg_type,
            raw=raw,
        )

    def send_text(self, content: str, mentioned_list: list[str] | None = None,
                  mentioned_mobile_list: list[str] | None = None) -> NotifyResult:
        """发送 text 纯文本消息

        Args:
            content:               文本内容，最长 `TEXT_MAX_LEN` 字符
            mentioned_list:        @指定人 userid 列表，["@all"] 表示所有人
            mentioned_mobile_list: @指定手机号列表

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        if self.validate:
            try:
                content = validate_text(content)
            except ContentValidationError as e:
                # 本地拒绝：errcode=400 是自定义码，非企微返回
                return NotifyResult.fail(400, str(e), "text")
        payload = {"msgtype": "text", "text": {"content": content}}
        # @人字段仅在非空时挂载，避免空列表被企微误解析
        if mentioned_list:
            payload["text"]["mentioned_list"] = mentioned_list
        if mentioned_mobile_list:
            payload["text"]["mentioned_mobile_list"] = mentioned_mobile_list
        return self._dispatch("text", payload)

    def send_markdown(self, content: str) -> NotifyResult:
        """发送 markdown 消息

        Args:
            content: Markdown 内容，最长 `MARKDOWN_MAX_LEN` 字符，不支持 @人

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        if self.validate:
            try:
                content = validate_markdown(content)
            except ContentValidationError as e:
                return NotifyResult.fail(400, str(e), "markdown")
        payload = {"msgtype": "markdown", "markdown": {"content": content}}
        return self._dispatch("markdown", payload)

    def send_image(self, base64_data: str, md5: str) -> NotifyResult:
        """发送 image 图片消息

        Args:
            base64_data: 图片的 base64 编码，解码后 ≤ `IMAGE_MAX_BYTES`
            md5:         图片 MD5 哈希值（本模块不计算，由调用方保证正确）

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        if self.validate:
            try:
                base64_data = validate_image(base64_data)
            except ContentValidationError as e:
                return NotifyResult.fail(400, str(e), "image")
        payload = {"msgtype": "image", "image": {"base64": base64_data, "md5": md5}}
        return self._dispatch("image", payload)

    def send_news(self, articles: list[dict]) -> NotifyResult:
        """发送 news 图文链接消息

        Args:
            articles: 文章列表，1~8 篇，每篇含 title/url/description/picurl

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        if self.validate:
            try:
                articles = validate_news(articles)
            except ContentValidationError as e:
                return NotifyResult.fail(400, str(e), "news")
        payload = {"msgtype": "news", "news": {"articles": articles}}
        return self._dispatch("news", payload)

    def send_file(self, media_id: str) -> NotifyResult:
        """发送 file 文件消息

        Args:
            media_id: 通过文件上传接口获取的 media_id（本模块不含上传能力）

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        # 不走通用 validate_*，只做非空校验
        if not media_id or not media_id.strip():
            return NotifyResult.fail(400, "media_id 不能为空", "file")
        payload = {"msgtype": "file", "file": {"media_id": media_id}}
        return self._dispatch("file", payload)

    def send_template_card(self, card: dict) -> NotifyResult:
        """发送 template_card 模板卡片消息

        Args:
            card: 模板卡片内容，结构由企微后台定义（本模块不做结构校验）

        Returns:
            NotifyResult: ok=True 发送成功，ok=False 失败并附带 error
        """
        if not card:
            return NotifyResult.fail(400, "模板卡片内容不能为空", "template_card")
        payload = {"msgtype": "template_card", "template_card": card}
        return self._dispatch("template_card", payload)

    def is_ok(self, result: NotifyResult) -> bool:
        """判断发送结果是否成功（等价于 `result.ok`，历史遗留包装）。"""
        return result.ok


def notify(webhook_url: str, content: str, msg_type: str = "text",
           mentioned_list: list[str] | None = None,
           mentioned_mobile_list: list[str] | None = None,
           validate: bool = True,
           **kwargs) -> NotifyResult:
    """快捷发送通知

    根据消息类型自动选择长度限制进行校验:
        - text:     ≤ `TEXT_MAX_LEN` 字符
        - markdown: ≤ `MARKDOWN_MAX_LEN` 字符

    **注意**：本函数只支持 text / markdown；传入其它 `msg_type`
    会被静默按 text 发送（见模块 05 节）。

    Args:
        webhook_url:            企微 Webhook URL
        content:                消息内容
        msg_type:               消息类型 "text" 或 "markdown"
        mentioned_list:         @指定人 (仅 text 类型有效)
        mentioned_mobile_list:  @指定手机号 (仅 text 类型有效)
        validate:               是否校验内容 (默认 True)

    Returns:
        NotifyResult: ok=True 成功，ok=False 失败并附带 error 描述

    示例:
        r = notify(webhook_url, "数据更新完成")
        if not r.ok:
            log.error(f"通知失败: {r.error}")
    """
    n = WecomNotifier(webhook_url, validate=validate)
    if msg_type == "markdown":
        # kwargs 透传给 send_markdown，而它不接受额外参数 → 传了就会 TypeError
        return n.send_markdown(content, **kwargs)
    # 非 markdown 一律按 text 发送（含非法 msg_type，见模块 05 节）
    return n.send_text(content, mentioned_list=mentioned_list,
                       mentioned_mobile_list=mentioned_mobile_list)


def main():
    """命令行入口：解析参数 → 调用 `notify()` → 失败时 `sys.exit(1)`。

    只支持 text / markdown（见模块 05 节）。
    """
    parser = argparse.ArgumentParser(description="企业微信机器人通知")
    parser.add_argument("--webhook", "-w", required=True,
                        help="企业微信 Webhook URL")
    parser.add_argument("--content", "-c", required=True,
                        help="消息内容")
    parser.add_argument("--type", "-t", choices=["text", "markdown"],
                        default="text", help="消息类型 (默认: text)")
    parser.add_argument("--mention", "-m", nargs="*", default=None,
                        help="@指定人 (userid 或 @all)")
    parser.add_argument("--mention-mobile", nargs="*", default=None,
                        help="@指定手机号")
    parser.add_argument("--no-validate", action="store_true",
                        help="跳过内容校验")
    args = parser.parse_args()

    r = notify(
        webhook_url=args.webhook,
        content=args.content,
        msg_type=args.type,
        mentioned_list=args.mention,
        mentioned_mobile_list=args.mention_mobile,
        validate=not args.no_validate,
    )

    if r.ok:
        print(f"发送成功")
    else:
        print(f"发送失败: errcode={r.errcode} error={r.error}")
        sys.exit(1)


if __name__ == "__main__":
    main()