"""reporter/wechat_push.py — 企微推送格式化（WechatPusher）

【01 模块定位】
  层归属：v3 架构「输出域」· 报告（Reporter）子层的推送实现。
  上游依赖：`notifier.wecom`（`WecomNotifier` / `NotifyResult` 发送能力）、
           `portfolio.models.Recommendation`（数据契约）。
  下游引用：`reporter/__init__.py`（门面）、日更脚本。
  一句话原则：**本模块只负责「把 Recommendation 拼成 Markdown / 纯文本」**，
  真正的 HTTP 发送与内容校验全部委托 `notifier.wecom`，不重复实现。

【02 作用与目的】
  两种推送形态：
    - `push_recommendations()`：逐只股票渲染成企微 Markdown 后推送
      （标题 / 板块 / 评分估值 / 当日 OHLC / 资金分析 / 理由引用）；
    - `push_summary()`：推送一行式日报摘要
      （活跃数 / 新增数 / 更新数）。

  渲染口径（`_format_recommendation`）：
    1. 标题：`**序号. 名称(代码)**`
    2. 板块：最多前 3 个，`/` 连接
    3. 指标行：`评分x.x | PE=x.x | PB=x.xx`（各自非零才输出）
    4. 价格行：`开x.xx | 收x.xx | 高x.xx | 低x.xx`（各自非零才输出）
    5. 资金：`资金: <capital_analysis>`
    6. 理由：`> <reason>`（超 200 字截断加 `...`）

  设计要点：
    - **委托而非重写**：Markdown 长度校验、危险标签过滤、HTTP 发送全在 notifier，
      本模块只拼字符串；
    - **空推荐短路**：`push_recommendations([])` 直接返回
      `NotifyResult(ok=False, errcode=-1, error="no recommendations to push")`，
      **不发起 HTTP**；
    - **`datetime` 双用途**：日期标题 + 生成时间脚注，均取本机时间。

【03 输入 / 输出】
  `WechatPusher(webhook_url=None)`：None 时用模块常量 `WECHAT_WEBHOOK`。
  `format_markdown(recs, date=None) -> str`：纯渲染，不发送。
  `push_recommendations(recs, date=None) -> NotifyResult`
  `push_summary(active_count, new_count, updated_count, date=None) -> NotifyResult`

【04 关键口径】
  - **默认 webhook 硬编码在模块常量**（`WECHAT_WEBHOOK`），
    构造时不传参就用它（安全风险，见 05 节）；
  - **"非零才输出"的判定是 `if rec.score:`**：`0.0` 与 `None` 都**不输出**，
    所以「评分恰好为 0」的标的会**整行缺失评分信息**（口径缺陷，见 05 节）；
  - **价格同样按 `if rec.open_price:` 判定**：`0.00` 不输出（价格不会为 0，影响小）；
  - **理由截断阈值 200 字符**（硬编码在 `_format_recommendation`，
    非模块常量，见 05 节）；
  - **摘要用 text 而非 markdown**：`push_summary` 走 `send_text`，
    **不支持 Markdown 语法**，且受 `TEXT_MAX_LEN`(2048) 限制；
  - **空推荐的自造错误码**：`errcode=-1` + `msg_type="markdown"`，
    与 `notifier` 的网络异常码 `-1` **撞码**（无法区分「没东西可推」与「网络断了」）。

【05 限制与已知缺陷】
  - **硬编码 webhook 泄漏风险（严重）**：
    `WECHAT_WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=c1d0ed34-..."`，
    **真实 key 明文写在源码里**，会随 git 历史永久留存。
    任何人拿到仓库即可向该群发消息（骚扰 / 钓鱼）。
  - **`if rec.score:` 导致 0 分被吞**：评分 0.0 时整段「评分x.x」消失，
    报告上看不出「这只票评分很低」，反而像「没有评分数据」。
  - **`if rec.pe_ttm:` 同样问题**：`PE=0`（理论不可能，但负 PE 已由 C1 过滤）
    与 `None` 不可区分；`pb_mrq` / `ps_ttm` 同理。
  - **`push_recommendations` 无分批**：Markdown 上限 4096 字符，
    推荐数量多时**整条消息会被 notifier 本地拒绝（errcode=400）**，
    且没有任何分页 / 拆分逻辑，用户只看到「发送失败」。
  - **`push_recommendations` 无重试 / 无降级**：失败就失败，
    不会退化为「只发摘要」或「分批发」。
  - **空推荐返回 errcode=-1 与网络异常撞码**（见 04 节）。
  - **理由截断不智能**：`reason[:200]` 按字符硬切，可能切在词中间 / 半个 HTML 标签。
  - **`_format_recommendation` 的 `index` 从 1 开始由调用方传入**，
    但 `push_recommendations` 内 `enumerate(..., 1)` 才保证；
    直接调 `_format_recommendation(rec, 0)` 会渲染出「0.」。
  - **无 `date` 校验**：传 `"2026/11/07"` 会原样进标题，与其它模块的
    `YYYY-MM-DD` 口径不一致。
  - **`format_markdown` 的 emoji 硬编码**（`📊`），
    部分企微客户端 / 终端渲染异常时会显示为方框。
  - **`push_summary` 用 text 却带 emoji + 换行**：text 类型支持 `\n`，
    但不支持 Markdown 加粗，格式比 markdown 版单调。

【06 维护指引】
  - **必修**：`WECHAT_WEBHOOK` 改为从环境变量读取
    （如 `os.environ["WECHAT_WEBHOOK"]`），源码里**禁止**保留真实 key，
    并清理 git 历史（该 key 视为已泄漏，需在企微后台重置）。
  - **必修**：`if rec.score:` 改为 `if rec.score is not None:`，
    区分「0 分」与「无数据」。
  - **必修**：`push_recommendations` 增加分批（按 `MARKDOWN_MAX_LEN` 切分，
    或每 N 只一条），失败时降级为摘要推送。
  - **必修**：空推荐的错误码改为专用码（如 `errcode=-3`），不与网络异常撞码。
  - 建议：理由截断阈值提为模块常量（PRM 20-40）。
  - 新增渲染字段 → 同步 `notifier` 的长度校验口径
    （超长内容会被本地拒绝，需提前评估）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from notifier.wecom import WecomNotifier, NotifyResult
from portfolio.models import Recommendation

# 默认企微 Webhook（**真实 key 明文，属严重安全缺陷，见模块 05 节**）
WECHAT_WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=c1d0ed34-73c0-4bc5-b557-5791a83d0b12"


class WechatPusher:
    """企业微信推送格式化

    将当日推荐股票/基金信息及理由格式化为企微Markdown消息并推送

    使用示例:
        from reporter import WechatPusher
        from portfolio.models import Recommendation

        pusher = WechatPusher()
        result = pusher.push_recommendations(recommendations)
        if result.ok:
            print("推送成功")
    """

    def __init__(self, webhook_url: str | None = None):
        # 不传则回落到硬编码默认地址（安全风险见模块 05 节）
        self._url = webhook_url or WECHAT_WEBHOOK
        # 复用 notifier 的发送 + 校验能力，本模块不重写
        self._notifier = WecomNotifier(self._url)

    def _format_recommendation(self, rec: Recommendation, index: int) -> str:
        """把单条推荐渲染成 Markdown 片段（六段式，见模块 02 节）。

        注意：所有 `if <数值字段>:` 判定都会把 `0` 与 `None` 一并吞掉（见模块 05 节）。
        """
        lines = [f"**{index}. {rec.name}({rec.code})**"]

        # 板块：最多前 3 个，避免单行过长
        if rec.sectors:
            lines.append(f"板块: {'/'.join(rec.sectors[:3])}")

        info_parts = []
        if rec.score:
            info_parts.append(f"评分{rec.score:.1f}")
        if rec.pe_ttm:
            info_parts.append(f"PE={rec.pe_ttm:.1f}")
        if rec.pb_mrq:
            info_parts.append(f"PB={rec.pb_mrq:.2f}")
        if info_parts:
            lines.append(" | ".join(info_parts))

        price_parts = []
        if rec.open_price:
            price_parts.append(f"开{rec.open_price:.2f}")
        if rec.close_price:
            price_parts.append(f"收{rec.close_price:.2f}")
        if rec.high_price:
            price_parts.append(f"高{rec.high_price:.2f}")
        if rec.low_price:
            price_parts.append(f"低{rec.low_price:.2f}")
        if price_parts:
            lines.append(" | ".join(price_parts))

        if rec.capital_analysis:
            lines.append(f"资金: {rec.capital_analysis}")

        if rec.reason:
            # 硬编码 200 字符截断（阈值未提为常量，见模块 05 节）
            reason_text = rec.reason[:200] + "..." if len(rec.reason) > 200 else rec.reason
            lines.append(f"> {reason_text}")

        return "\n".join(lines)

    def format_markdown(self, recommendations: list[Recommendation],
                        date: str | None = None) -> str:
        """把整批推荐渲染成一份完整 Markdown（标题 + 逐条 + 时间脚注）。

        纯渲染，**不发送**；长度是否超限由 `notifier` 发送时校验。
        """
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")

        parts = [f"## 📊 每日推荐 {date}", ""]
        parts.append(f"今日共推荐 **{len(recommendations)}** 只股票/基金")
        parts.append("---")

        for i, rec in enumerate(recommendations, 1):
            parts.append(self._format_recommendation(rec, i))
            parts.append("")  # 每条之间空行，Markdown 才不会粘连

        parts.append("---")
        parts.append(f"*生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*")

        return "\n".join(parts)

    def push_recommendations(self, recommendations: list[Recommendation],
                             date: str | None = None) -> NotifyResult:
        """渲染并推送推荐列表；空列表直接返回失败，不发起 HTTP。

        **无分批**：条目多时整条消息可能被 notifier 本地拒绝（见模块 05 节）。
        """
        if not recommendations:
            # errcode=-1 与网络异常撞码（见模块 05 节）
            return NotifyResult(ok=False, errcode=-1, error="no recommendations to push",
                                msg_type="markdown")
        md = self.format_markdown(recommendations, date)
        return self._notifier.send_markdown(md)

    def push_summary(self, active_count: int, new_count: int,
                     updated_count: int, date: str | None = None) -> NotifyResult:
        """推送一行式日报摘要（text 类型，非 Markdown）。"""
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")
        text = (f"📊 推荐组合日报 {date}\n"
                f"活跃推荐: {active_count}只\n"
                f"今日新增: {new_count}只\n"
                f"今日更新: {updated_count}只")
        return self._notifier.send_text(text)