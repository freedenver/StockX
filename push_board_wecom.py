"""push_board_wecom.py — 多维度推荐看板（MDR-1.1）企业微信推送出口

【01 模块定位】
  层归属：应用层 · 输出出口（把已落盘的看板报告推送到通知渠道）。
  上游依赖：`data/llm_reports/mdr_board_{date}.txt`（`stockx.multi_dim_recommend` 的交付副本）、
           `notifier`（`WecomNotifier` 发送与内容校验）。
  下游引用：人工执行 / 定时任务（看板生成后推送日报）。
  一句话原则：**本模块只做「报告 → 企微 Markdown」的裁剪与分段**，
  判定、排序、价位评估全部来自上游报告，此处不重算、不改写数值。

【02 作用与目的】
  把多维度看板的交付副本裁剪成企业微信群机器人可读的 Markdown 日报：
    - 保留：维度标题（持有期 + 锚）、闸门计数与淘汰归因、每只标的的头行
      「名称(代码) + 得分 + 标签」、**每只标的的完整价位评估行**、可转债独立榜、跨维度共振；
    - 裁剪：逐只「推荐原因」与「风险提示」（单只约 150 字，61 只会拆成十几条消息刷屏），
      这两项仍以本地报告为准；
    - 分段：按 UTF-8 字节数打包，**一只标的的「头行 + 价位行」不允许被拆到两条消息**。

【03 输入 / 输出】
  输入：`--date`（基准日，缺省取 `data/llm_reports/` 下最新 `mdr_board_*.txt`）、`--webhook`、`--dry-run`。
  输出：① 企微群消息（markdown，可能多条）；② 落盘副本
        `data/llm_reports/mdr_wecom_{YYYY-MM-DD}.md`（分段边界用 `<!-- 分条 -->` 标注）。

【04 关键口径】
  - **分段按 UTF-8 字节数，不按字符数**：企微 markdown 硬限 4096 **字节**，
    而 `notifier.wecom.MARKDOWN_MAX_LEN` 的本地校验按字符计（中文按 3 字节，
    本地会放行超长内容，见 `notifier/wecom.py` 05 节）。本模块用 `WECOM_MAX_BYTES` 预留余量。
  - **价位行与头行绑定成块**：`PRICE_PREFIX` 开头的行并入上一块，保证分段不割裂标的。
  - **不合并维度**：维度段落原样保留，不生成任何跨维度加权总分（SSM 25-80）。
  - **webhook 取值顺序**：`--webhook` → 环境变量 `WECHAT_WEBHOOK` →
    `reporter.wechat_push.WECHAT_WEBHOOK`（历史常量含明文 key，属既有缺陷；
    本模块不复制该 key，只引用，未清理原常量）。
  - **失败不中断**：某段失败只记入结果，继续发送后续段，末尾汇总并返回非 0 退出码。

【05 限制与已知缺陷】
  - **依赖上游报告文本**：报告若未生成（`mdr_board_{date}.txt` 缺失）直接报错退出，不自行构建看板
    （构建需读库，属 M2 职责，不在本模块重复）。
  - **不做 markdown 结构校验**：报告格式若变动（前缀改动），裁剪规则会失效，
    此时 `to_blocks` 会把「推荐原因」也发出去，表现为消息变长而非报错。
  - **无重试**：与 `notifier` 一致，通知不重试，避免重复打扰。
  - **接收端顺序不保证**：按序发送，但客户端阅读顺序不做保证。

【06 维护指引】
  - 报告格式变更 → 同步 `SKIP_PREFIXES` / `PRICE_PREFIX` 两处前缀常量。
  - 改分段上限 → 只改 `WECOM_MAX_BYTES`（PRM 20-40）。
  - 运行：先 `--dry-run` 核对分段与字节数，再正式发送。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from notifier import NotifyResult, WecomNotifier

WECOM_MAX_BYTES = 3900                 # 企微 markdown 硬限 4096 字节，留 196 字节余量
REPORT_DIR = Path("data/llm_reports")
DIGEST_DIR = Path("data/llm_reports")
REPORT_TEMPLATE = "mdr_board_{date}.txt"
DIGEST_TEMPLATE = "mdr_wecom_{date}.md"
SEGMENT_SEPARATOR = "<!-- 分条 -->"
WEBHOOK_ENV = "WECHAT_WEBHOOK"
SKIP_PREFIXES = ("      推荐原因：", "      风险提示：")
PRICE_PREFIX = "      价位评估："


def resolve_date(cli_date: str | None) -> str:
    """基准日：命令行优先，否则取报告目录下最新 `mdr_board_*.txt` 的日期。"""
    if cli_date:
        return cli_date
    candidates = sorted(REPORT_DIR.glob("mdr_board_*.txt"))
    if not candidates:
        raise SystemExit(f"未找到任何 {REPORT_DIR}/mdr_board_*.txt，请先运行看板")
    return candidates[-1].stem.replace("mdr_board_", "")


def to_blocks(lines: list[str]) -> list[list[str]]:
    """行 -> 块：价位行并入上一块，保证「标的头行 + 价位行」不被分段拆开。"""
    blocks: list[list[str]] = []
    for line in lines:
        if line.startswith(SKIP_PREFIXES):
            continue
        if line.startswith(PRICE_PREFIX) and blocks:
            blocks[-1].append(line)
        else:
            blocks.append([line])
    return blocks


def block_bytes(block: list[str]) -> int:
    """块打包后的字节数（含块内换行符）。"""
    return sum(len(x.encode("utf-8")) for x in block) + len(block)


def pack(blocks: list[list[str]], max_bytes: int = WECOM_MAX_BYTES) -> list[str]:
    """按 UTF-8 字节数打包成多条消息文本。

    Raises:
        ValueError: 单块自身超限（拒绝拆块，避免把标的与价位割裂到两条消息）
    """
    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for block in blocks:
        need = block_bytes(block)
        if need > max_bytes:
            raise ValueError(f"单块 {need} 字节超过上限 {max_bytes}：{block[0][:40]}")
        if buf and size + need > max_bytes:
            chunks.append("\n".join(buf))
            buf, size = [], 0
        buf.extend(block)
        size += need
    if buf:
        chunks.append("\n".join(buf))
    return chunks


def build_messages(lines: list[str], max_bytes: int = WECOM_MAX_BYTES) -> list[str]:
    """报告行 -> 待发送消息列表（多段时每段带「第 i/N 段」抬头）。"""
    chunks = pack(to_blocks(lines), max_bytes)
    if len(chunks) <= 1:
        return chunks
    total = len(chunks)
    return [f"> 第 {i}/{total} 段\n{c}" for i, c in enumerate(chunks, start=1)]


def resolve_webhook(cli_value: str | None) -> str:
    """webhook：命令行 -> 环境变量 -> 既有常量（不复制明文 key，只引用）。"""
    if cli_value:
        return cli_value.strip()
    env_value = os.environ.get(WEBHOOK_ENV, "").strip()
    if env_value:
        return env_value
    from reporter.wechat_push import WECHAT_WEBHOOK

    return WECHAT_WEBHOOK


def push_messages(messages: list[str], webhook: str) -> list[NotifyResult]:
    """逐段发送（失败不中断），返回每段结果。"""
    notifier = WecomNotifier(webhook)
    return [notifier.send_markdown(msg) for msg in messages]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="多维度推荐看板（MDR-1.1）企业微信推送")
    ap.add_argument("--date", default=None, help="基准日 YYYY-MM-DD，缺省取最新报告")
    ap.add_argument("--webhook", default=None, help="企微机器人 webhook（缺省读环境变量）")
    ap.add_argument("--dry-run", action="store_true", help="只渲染并落盘，不发送")
    args = ap.parse_args()

    trade_date = resolve_date(args.date)
    report = REPORT_DIR / REPORT_TEMPLATE.format(date=trade_date)
    if not report.exists():
        raise SystemExit(f"报告不存在：{report}")

    messages = build_messages(report.read_text(encoding="utf-8").splitlines())

    digest = DIGEST_DIR / DIGEST_TEMPLATE.format(date=trade_date)
    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_text(f"\n{SEGMENT_SEPARATOR}\n".join(messages), encoding="utf-8")
    print(f"基准日 {trade_date}｜分 {len(messages)} 段｜落盘 {digest}")

    if args.dry_run:
        for i, msg in enumerate(messages, start=1):
            print(f"\n=== 第 {i} 段（{len(msg.encode('utf-8'))} 字节）===\n{msg}")
        return

    results = push_messages(messages, resolve_webhook(args.webhook))
    ok = sum(1 for r in results if r.ok)
    for i, r in enumerate(results, start=1):
        status = "OK" if r.ok else f"FAIL errcode={r.errcode} {r.error}"
        print(f"  第 {i} 段：{status}")
    print(f"推送完成：成功 {ok} / {len(results)}")
    if ok != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()