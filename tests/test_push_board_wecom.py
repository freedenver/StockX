"""tests/test_push_board_wecom.py — 看板企微推送出口回归测试

【01 模块定位】
  层归属：验证域 · 应用层输出出口（`push_board_wecom.py`）。
  上游依赖：`pytest`、`push_board_wecom`（纯函数 `to_blocks` / `pack` / `build_messages` / `resolve_date`）、
            `data/llm_reports/mdr_board_*.txt`（真实报告，存在才跑集成断言）。
  下游引用：被 `pytest tests/` 收集；改裁剪前缀或分段上限时以此文件为门禁。
  一句话原则：推送只做「裁剪 + 分段」，**不重算任何判定**，因此本文件只锁定
  「裁掉什么、保留什么、分段不割裂标的、字节上限不被突破」四件事。

【02 作用与目的】
  分三层锁定：
    1. **裁剪口径**：`推荐原因` / `风险提示` 必须被丢弃，`价位评估` 必须被保留并与头行同块；
    2. **分段口径**：按 UTF-8 字节数打包，任一段 ≤ `WECOM_MAX_BYTES`，
       且任一标的头行与其价位行必须落在同一段（禁止割裂）；
    3. **真实报告集成**：读最新 `mdr_board_*.txt`，断言价位行条数与原报告一致（无丢失）。

【03 输入 / 输出】
  输入：合成行列表 + 真实报告文件（缺失则 `pytest.skip`）。
  输出：断言结果。

【04 关键口径】
  - **字节数而非字符数**：中文按 UTF-8 3 字节计，`pack` 的上限比较必须用字节，
    否则中文长文会被企微拒绝（见 `notifier/wecom.py` 05 节）。
  - **块不可拆**：`价位评估` 行并入上一块；单块自身超限时 `pack` 必须抛 `ValueError`，禁止静默拆块。
  - **多段抬头**：段数 > 1 时每段首行是「> 第 i/N 段」，段数为 1 时不加抬头。

【05 限制与已知缺陷】
  - 集成用例依赖报告格式（`      推荐原因：` 等前缀带 6 空格缩进），
    报告格式变更需同步改本文件与 `push_board_wecom.SKIP_PREFIXES`。
  - 不覆盖 `resolve_webhook` 的常量回落分支（会 import 含明文 key 的历史常量，不在测试中触发）。
  - 不发真实 HTTP：`push_messages` 未覆盖，避免测试污染群消息。

【06 维护指引】
  - 改裁剪前缀 → 同步 `SKIP_PREFIXES` / `PRICE_PREFIX` 与本文件断言。
  - 改分段上限 → 只改 `WECOM_MAX_BYTES`，本文件用常量而非硬编码数值。
  - 运行：`python -m pytest tests/test_push_board_wecom.py -q`（改推送必跑）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from push_board_wecom import (
    PRICE_PREFIX,
    REPORT_DIR,
    SKIP_PREFIXES,
    WECOM_MAX_BYTES,
    build_messages,
    pack,
    resolve_date,
    to_blocks,
)

HIT_HEAD_MARKER = "得分 "


def _synthetic_lines() -> list[str]:
    """合成报告行：一只标的四行（头行 / 原因 / 价位 / 风险）+ 维度标题。"""
    return [
        "【维度 1｜价值投资】持有期 1–3 年 · 锚：内在价值",
        "  候选 685 只 → 命中 1 只",
        "   1. 605599 菜百股份(纺织服饰) 得分 80.2 ［质量价值］",
        "      推荐原因：PE11.1/PB2.46/市值111亿",
        "      价位评估：现价 14.26｜内在价值 66.89｜安全边际 +369.0%（低估）",
        "      风险提示：负债率偏高",
    ]


def _interleaved_hits(count: int, price_line: str) -> list[str]:
    """合成 count 只标的，按真实报告的「头行 → 价位行」相邻顺序排列。"""
    lines: list[str] = []
    for i in range(count):
        lines.append(f"   1. {i:06d} 测试股 得分 90.0")
        lines.append(price_line)
    return lines


class TestToBlocks:
    """裁剪：丢弃原因与风险，价位行并入头行所在块。"""

    def test_skip_reason_and_risk(self):
        blocks = to_blocks(_synthetic_lines())
        flat = "\n".join(line for block in blocks for line in block)
        for prefix in SKIP_PREFIXES:
            assert prefix not in flat

    def test_price_line_bound_to_previous_block(self):
        blocks = to_blocks(_synthetic_lines())
        hit_blocks = [b for b in blocks if any(HIT_HEAD_MARKER in line for line in b)]
        assert len(hit_blocks) == 1
        assert len(hit_blocks[0]) == 2
        assert hit_blocks[0][1].startswith(PRICE_PREFIX)

    def test_price_line_without_previous_block_starts_own_block(self):
        blocks = to_blocks([PRICE_PREFIX + "现价 1.00"])
        assert blocks == [[PRICE_PREFIX + "现价 1.00"]]


class TestPack:
    """分段：字节上限 + 不割裂标的。"""

    def test_each_chunk_within_byte_limit(self):
        lines = _interleaved_hits(200, PRICE_PREFIX + "现价 10.00｜内在价值 12.00")
        chunks = pack(to_blocks(lines))
        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk.encode("utf-8")) <= WECOM_MAX_BYTES

    def test_hit_and_price_never_split(self):
        blocks = to_blocks(_interleaved_hits(120, PRICE_PREFIX + "现价 10.00｜内在价值 12.00"))
        chunks = pack(blocks)
        for block in blocks:
            if any(HIT_HEAD_MARKER in line for line in block):
                owners = [i for i, c in enumerate(chunks) if block[0] in c]
                assert len(owners) == 1
                assert block[-1] in chunks[owners[0]]

    def test_oversize_block_raises(self):
        oversized = [PRICE_PREFIX + "现价 1.00｜" + "长" * (WECOM_MAX_BYTES // 3 + 50)]
        with pytest.raises(ValueError):
            pack([[HIT_HEAD_MARKER + "90.0"], oversized])


class TestBuildMessages:
    """多段抬头：段数 > 1 才加「第 i/N 段」。"""

    def test_single_segment_has_no_header(self):
        messages = build_messages(_synthetic_lines())
        assert len(messages) == 1
        assert "第 1/" not in messages[0]

    def test_multi_segment_header_numbering(self):
        messages = build_messages(
            _interleaved_hits(200, PRICE_PREFIX + "现价 10.00")
        )
        assert len(messages) > 1
        total = len(messages)
        for i, msg in enumerate(messages, start=1):
            assert msg.startswith(f"> 第 {i}/{total} 段")


class TestResolveDate:
    """基准日解析：命令行优先，否则取报告目录最新日期。"""

    def test_cli_date_wins(self):
        assert resolve_date("2026-01-01") == "2026-01-01"

    def test_latest_report_date(self):
        candidates = sorted(REPORT_DIR.glob("mdr_board_*.txt"))
        if not candidates:
            pytest.skip("无 mdr_board_*.txt 报告")
        expected = candidates[-1].stem.replace("mdr_board_", "")
        assert resolve_date(None) == expected


class TestRealReport:
    """真实报告集成：价位行不丢失、不割裂。"""

    def test_price_lines_preserved(self):
        candidates = sorted(REPORT_DIR.glob("mdr_board_*.txt"))
        if not candidates:
            pytest.skip("无 mdr_board_*.txt 报告")
        path: Path = candidates[-1]
        lines = path.read_text(encoding="utf-8").splitlines()
        src_price = sum(1 for line in lines if line.startswith(PRICE_PREFIX))
        if src_price == 0:
            pytest.skip("报告内无价位评估行")
        messages = build_messages(lines)
        sent_price = sum(msg.count(PRICE_PREFIX) for msg in messages)
        assert sent_price == src_price
        for msg in messages:
            assert len(msg.encode("utf-8")) <= WECOM_MAX_BYTES