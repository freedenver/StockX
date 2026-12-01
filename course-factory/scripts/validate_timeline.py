"""course-factory/scripts/validate_timeline.py — timeline.json 结构与时间轴校验器

【01 模块定位】
  层归属：course-factory 流水线的**质量门禁层**（第 ④ 段「出视频」的守门人）。
  上游依赖：`build_timeline.py` 产出的 `timeline.json`；无第三方依赖（纯标准库）。
  下游引用：`course-video` skill（渲染前必须先过本校验）、`review_video.py`（复用其解析）。
  一句话原则：**时间轴不合法就禁止渲染** —— 把错误挡在 ffmpeg 之前，而不是渲完 10 分钟
  才发现第 3 个场景和第 4 个场景重叠了 200ms。

【02 作用与目的】
  教学视频的时间轴有三个「沉默杀手」，出错时渲染不会报错、只会出废片：
    1. **重叠**：两个场景同时可见 → 画面文字打架，观众看不清；
    2. **缝隙**：前一个场景已结束、后一个还没开始 → 渲染出黑帧/白闪；
    3. **单场景过长**：一句话停留 30 秒 → 观众流失，而口播早已讲完。
  本模块把这三类问题以及结构性问题（缺字段、id 重复、类型错、字数超标）
  全部显式报出，并给出可机器判定的退出码。

【03 输入 / 输出】
  输入：`--timeline <path>`（必填），`--strict`（把 warning 也当 error）。
        `--max-chars N` 可覆盖单句字数上限（缺省取模块常量 MAX_TEXT_CHARS）。
  输出：stdout 人类可读报告（含每条错误的 scene id 与字段路径）；
        `--json-out <path>` 时额外落盘机器可读结论（供 CI / agent 消费）。
  退出码：`0` 通过（允许存在 warning）/ `1` 存在 error（禁止渲染）。

【04 关键口径】
  - **时间单位一律为秒（float）**，允许小数；禁止用毫秒，避免与 ffprobe 口径混淆。
  - **缝隙容差 `GAP_EPS = 0.001`**：浮点累加会引入 1e-9 级误差，但 1ms 是人为可感知的
    最小单位，故以 1ms 为界；超过即判「缝隙」。
  - **重叠容差 `OVERLAP_EPS = 0.0`**：重叠零容忍。哪怕 1ms 也不允许 —— 与缝隙不同，
    重叠不会因浮点误差自然产生（它的来源一定是逻辑错误）。
  - **字数口径按「视觉字符」计**：中文按 1 字、英文按 1 个单词、数字串按 1 个词，
    见 `_visual_len()`。这样「25 字」在纯中文与中英混排下体感一致。
  - **`visual.kind` 必须落在白名单内**：白名单与 `course-factory/templates/` 的场景模板
    一一对应，出现未知 kind 说明模板缺失，渲染必然失败。
  - **不校验语义**：本模块只保证「时间轴自洽」，不判断讲得好不好 —— 教学法由
    `course-outline` / `course-content` 两个 skill 负责。

【05 限制与已知缺陷】
  - **不校验音频是否存在**：那属于 `review_video.py` 的职责（本模块刻意保持零 I/O 依赖，
    只读一个 JSON，便于在任何环境跑）。
  - **不校验场景数上限**：一节 10 分钟的课切成 200 个场景本模块不会阻止；
    合理性由 `course-narration` skill 的「单场景讲一个概念」规则约束。
  - **`--strict` 会把「字数超标」升级为 error**：缺省它只是 warning，
    因为 26 字的句子并非不可用，只是不理想。
  - **不检测「同一场景内容重复」**：语义级去重需要模型判断，不在纯规则模块范围内。

【06 维护指引】
  - 新增 `visual.kind` → 同步改 `VISUAL_KINDS` 常量，在 `course-factory/templates/`
    补对应 HTML 模板，最后在 `course-video` skill 里登记映射。
  - 调整字数上限 → 只改 `MAX_TEXT_CHARS`，`docs/` 侧不复制该数值（PRM 20-40）。
  - 新增校验项 → 写成 `_check_*()` 函数并追加进 `CHECKS` 元组，保持「一函数一规则」。
  - 运行：`python course-factory/scripts/validate_timeline.py --timeline <path>`
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ============================================================================
# 常量区（PRM 20-40：数值集中在此，禁止散落函数体）
# ============================================================================

# 单场景口播文本的视觉字数上限。超过则观众在单场景停留过久、注意力流失。
MAX_TEXT_CHARS = 25

# 场景缝隙容差（秒）。超过即判「缝隙」，渲染会出现黑帧。
GAP_EPS = 0.001

# 场景重叠容差（秒）。零容忍：重叠不会由浮点误差自然产生。
OVERLAP_EPS = 0.0

# 单场景最短 / 最长停留时间（秒）。过短看不清，过长必流失。
MIN_SCENE_SEC = 1.0
MAX_SCENE_SEC = 45.0

# `visual.kind` 白名单。必须与 course-factory/templates/ 下的模板一一对应。
VISUAL_KINDS = ("terminal", "code", "diagram", "slide")

# 场景对象必须包含的字段及其期望类型。
REQUIRED_FIELDS = (("id", str), ("text", str), ("start", (int, float)), ("end", (int, float)))

_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_WORD = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?")


def _visual_len(text: str) -> int:
    """按「视觉字符」计长度：中文 1 字 = 1，英文单词 = 1，数字串 = 1。

    纯 `len()` 会把 "for i in range(10)" 算成 18 个字，而它在屏幕上占的视觉宽度
    远小于 18 个汉字；反过来纯中文句子用 `len()` 又是准的。故分开计。
    """
    return len(_CJK.findall(text)) + len(_WORD.findall(text))



def _load(path: Path) -> dict:
    """读并解析 timeline.json；解析失败直接抛 SystemExit(1)，不返回半成品。"""
    if not path.exists():
        print(f"[ERROR] 文件不存在：{path}", file=sys.stderr)
        raise SystemExit(1)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"[ERROR] JSON 解析失败：{path} 第 {e.lineno} 行第 {e.colno} 列：{e.msg}",
              file=sys.stderr)
        raise SystemExit(1)
    if not isinstance(data, dict):
        print(f"[ERROR] 顶层必须是 object，实际是 {type(data).__name__}", file=sys.stderr)
        raise SystemExit(1)
    return data


def _check_top(data: dict, errors: list, warnings: list) -> list:
    """校验顶层结构，返回 scenes 列表（结构非法时返回空列表让后续检查自然跳过）。"""
    scenes = data.get("scenes")
    if not isinstance(scenes, list):
        errors.append("顶层缺少 `scenes` 数组，或类型不是 array")
        return []
    if not scenes:
        errors.append("`scenes` 为空：至少需要一个场景")
        return []
    if "topic" not in data:
        warnings.append("顶层缺少 `topic` 字段（不影响渲染，但审片报告会缺标题）")
    return scenes


def _check_fields(scenes: list, errors: list, warnings: list) -> None:
    """逐场景校验必填字段的存在性与类型。"""
    for i, sc in enumerate(scenes):
        where = f"scenes[{i}]"
        if not isinstance(sc, dict):
            errors.append(f"{where} 不是 object")
            continue
        for name, typ in REQUIRED_FIELDS:
            if name not in sc:
                errors.append(f"{where} 缺少字段 `{name}`")
                continue
            if not isinstance(sc[name], typ) or isinstance(sc[name], bool):
                errors.append(f"{where}.{name} 类型应为 {typ}，实际 {type(sc[name]).__name__}")


def _check_unique_ids(scenes: list, errors: list, warnings: list) -> None:
    """id 必须全局唯一 —— 渲染器用它做场景索引与音频映射。"""
    seen: dict[str, int] = {}
    for i, sc in enumerate(scenes):
        sid = sc.get("id") if isinstance(sc, dict) else None
        if not isinstance(sid, str):
            continue
        if sid in seen:
            errors.append(f"scenes[{i}].id = {sid!r} 与 scenes[{seen[sid]}] 重复")
        else:
            seen[sid] = i


def _check_range(scenes: list, errors: list, warnings: list) -> None:
    """时间值必须非负、end > start，且停留时间落在 [MIN_SCENE_SEC, MAX_SCENE_SEC]。"""
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            continue
        s, e = sc.get("start"), sc.get("end")
        if not isinstance(s, (int, float)) or isinstance(s, bool):
            continue
        if not isinstance(e, (int, float)) or isinstance(e, bool):
            continue
        if s < 0:
            errors.append(f"scenes[{i}]({sc.get('id')}).start = {s} 为负数")
        if e <= s:
            errors.append(f"scenes[{i}]({sc.get('id')}) end({e}) 必须大于 start({s})")
            continue
        dur = e - s
        if dur < MIN_SCENE_SEC:
            errors.append(
                f"scenes[{i}]({sc.get('id')}) 停留 {dur:.3f}s 短于下限 {MIN_SCENE_SEC}s")
        elif dur > MAX_SCENE_SEC:
            errors.append(
                f"scenes[{i}]({sc.get('id')}) 停留 {dur:.3f}s 超过上限 {MAX_SCENE_SEC}s")



def _check_order_and_continuity(scenes: list, errors: list, warnings: list) -> None:
    """按 start 升序 + 无重叠 + 无缝隙。这是本模块最核心的两条规则。"""
    valid = [sc for sc in scenes
             if isinstance(sc, dict)
             and isinstance(sc.get("start"), (int, float))
             and isinstance(sc.get("end"), (int, float))
             and not isinstance(sc.get("start"), bool)
             and not isinstance(sc.get("end"), bool)]
    for i in range(1, len(valid)):
        prev, curr = valid[i - 1], valid[i]
        pid, cid = prev.get("id"), curr.get("id")
        if curr["start"] < prev["start"]:
            errors.append(
                f"场景顺序错误：{cid}({curr['start']}) 排在 {pid}({prev['start']}) 之后")
            continue
        gap = curr["start"] - prev["end"]
        if gap < -OVERLAP_EPS:
            errors.append(
                f"场景重叠：{pid} 结束于 {prev['end']:.3f}，但 {cid} 从 "
                f"{curr['start']:.3f} 开始（重叠 {-gap:.3f}s）")
        elif gap > GAP_EPS:
            errors.append(
                f"场景缝隙：{pid} 结束于 {prev['end']:.3f}，{cid} 从 "
                f"{curr['start']:.3f} 开始（空档 {gap:.3f}s，会渲染出黑帧）")


def _check_text(scenes: list, errors: list, warnings: list, max_chars: int) -> None:
    """口播文本非空且视觉字数不超标。"""
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            continue
        text = sc.get("text")
        if not isinstance(text, str):
            continue
        if not text.strip():
            errors.append(f"scenes[{i}]({sc.get('id')}).text 为空")
            continue
        n = _visual_len(text)
        if n > max_chars:
            warnings.append(
                f"scenes[{i}]({sc.get('id')}) 文本 {n} 字超过建议上限 {max_chars}："
                f"{text[:20]}…")


def _check_visual(scenes: list, errors: list, warnings: list) -> None:
    """visual.kind 必须在白名单内（否则渲染器找不到模板）。"""
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            continue
        vis = sc.get("visual")
        if vis is None:
            warnings.append(f"scenes[{i}]({sc.get('id')}) 无 `visual` 字段，将用默认模板")
            continue
        if not isinstance(vis, dict):
            errors.append(f"scenes[{i}]({sc.get('id')}).visual 不是 object")
            continue
        kind = vis.get("kind")
        if kind not in VISUAL_KINDS:
            errors.append(
                f"scenes[{i}]({sc.get('id')}).visual.kind = {kind!r} 不在白名单 "
                f"{list(VISUAL_KINDS)} 内")


# 校验器清单：一函数一规则，追加新规则只需改这里
CHECKS = (
    _check_fields,
    _check_unique_ids,
    _check_range,
    _check_order_and_continuity,
    _check_visual,
)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="校验教学视频 timeline.json")
    ap.add_argument("--timeline", required=True, help="timeline.json 路径")
    ap.add_argument("--max-chars", type=int, default=MAX_TEXT_CHARS,
                    help=f"单场景视觉字数上限（缺省 {MAX_TEXT_CHARS}）")
    ap.add_argument("--strict", action="store_true", help="把 warning 也视为 error")
    ap.add_argument("--json-out", default=None, help="机器可读结论落盘路径")
    args = ap.parse_args()

    path = Path(args.timeline)
    data = _load(path)

    errors: list[str] = []
    warnings: list[str] = []
    scenes = _check_top(data, errors, warnings)

    if scenes:
        for chk in CHECKS:
            chk(scenes, errors, warnings)
        _check_text(scenes, errors, warnings, args.max_chars)

    span = 0.0
    if scenes and isinstance(scenes[0], dict) and isinstance(scenes[-1], dict):
        s0, e1 = scenes[0].get("start"), scenes[-1].get("end")
        if isinstance(s0, (int, float)) and isinstance(e1, (int, float)):
            span = float(e1) - float(s0)

    ok = not errors and (not warnings or not args.strict)

    print(f"timeline : {path}")
    print(f"场景数   : {len(scenes)}")
    print(f"内容跨度 : {span:.2f}s   （首场景 start → 末场景 end，不含片头/片尾留白）")
    declared = data.get("total_sec")
    if isinstance(declared, (int, float)) and not isinstance(declared, bool):
        delta = float(declared) - span
        print(f"总时长   : {float(declared):.2f}s   （含 LEAD_IN + TAIL，声明值；"
              f"比内容跨度多 {delta:.2f}s）")
    else:
        print("总时长   : 未声明 `total_sec`（渲染器将由末场景 end + 自身片尾决定）")
    print(f"errors   : {len(errors)}")
    print(f"warnings : {len(warnings)}")
    for e in errors:
        print(f"  [ERROR] {e}")
    for w in warnings:
        print(f"  [WARN ] {w}")
    print("RESULT: " + ("PASS" if ok else "FAIL"))

    if args.json_out:
        Path(args.json_out).write_text(json.dumps({
            "timeline": str(path), "ok": ok, "scene_count": len(scenes),
            "total_sec": round(total, 3), "errors": errors, "warnings": warnings,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()

