"""course-factory/scripts/build_timeline.py — 口播脚本 → timeline.json（时间轴对齐的根）

【01 模块定位】
  层归属：course-factory 流水线的**时间轴构建层**（第 ③ 段「口播脚本」到第 ④ 段的桥梁）。
  上游依赖：`narration.json`（由 `course-narration` skill 产出）、可选的逐句音频文件、
            `ffprobe`（仅在有音频时需要，缺失时自动降级为估算）。
  下游引用：`validate_timeline.py`（校验）、`review_video.py`（审片）、`course-video` skill。
  一句话原则：**先配音、后定轴** —— 绝不先做动画再用 ASR 反推时间戳。

【02 作用与目的】
  解决「口播与画面不同步」这个教学视频的头号问题。
  错误做法：先做完动画，整段配音，再用语音识别回对齐 —— ASR 时间戳本身有 ±200ms 误差，
  10 分钟视频累积下来是几秒漂移，而且每次都不同。
  正确做法（本模块）：
    1. 口播脚本**按句切分**（一句 = 一个场景）；
    2. **逐句**合成音频，用 `ffprobe` 取每句的精确时长；
    3. 累加时长 + 留白 → 生成 `timeline.json`。
  这样时间轴是**算出来的**而非**猜出来的**，零漂移。改一句话只需重合成那一句，
  后续场景时间轴自动重算。

【03 输入 / 输出】
  输入：`--narration <path>`（必填，narration.json）；
        `--audio-dir <dir>`（可选，逐句音频所在目录，文件名取 `scene.audio` 的 basename）；
        `--out <path>`（缺省 `<narration 同目录>/timeline.json`）。
  输出：`timeline.json`（含每个场景的 start/end/duration）；
        `--manifest <path>` 时额外落盘媒体清单（供 HyperFrames/Remotion 消费）。
  退出码：`0` 成功 / `1` 输入非法。

【04 关键口径】
  - **时间单位秒（float）**，保留 3 位小数（毫秒级足够，且避免浮点尾数）。
  - **时长来源优先级**：`ffprobe` 实测 > 字数估算。
    实测可用却不给音频时 `--require-audio` 会直接失败，防止「以为对齐了其实是估的」。
  - **估算速率**（`SPEECH_RATE_CJK` / `SPEECH_RATE_LATIN`）是**中文技术口播的经验值**，
    不是通用语速：技术讲解比日常对话慢，且要留思考时间。用错了会整体偏移，
    故 `--audio-dir` 是推荐路径，估算仅用于「还没配音时先看结构」。
  - **留白**：每个场景前后各加 `SCENE_PAD_SEC`，全局首帧前加 `LEAD_IN_SEC`，
    片尾加 `TAIL_SEC`。教学视频必须有停顿，否则听感像赶火车。
  - **场景必须按 id 顺序拼接**：本模块**不重排**场景，`narration.json` 里的顺序即播放顺序。
    乱序是上游的错，但重排会掩盖它，故宁可让 `timeline` 如实反映并交给校验器报「顺序错误」。

【05 限制与已知缺陷】
  - **不做 TTS**：合成音频交给外部 provider（ElevenLabs / MiniMax / edge-tts / 本地 GPT-SoVITS
    等）。本模块只消费已合成的音频 —— 因为 TTS 服务的 key、配额、音色选择属于部署问题，
    硬编码进脚本会让它只能在你自己的机器上跑。
  - **不切分长句**：`narration.json` 里一句过长时本模块只警告不自动断句 ——
    断句涉及语义（"如果 A，那么 B"不能拦腰切），必须由上游 skill 或人决定。
  - **`ffprobe` 缺失时静默降级**：只在 stderr 提示一次，不中断。若你需要「必须实测」，
    传 `--require-audio`。
  - **不校验时间轴合法性**：重叠/缝隙检查由 `validate_timeline.py` 负责（单一职责）。

【06 维护指引】
  - 换 TTS provider → 不用改本模块，只需让 provider 输出「每句一个文件」到 `--audio-dir`。
  - 调整语速经验值 → 只改 `SPEECH_RATE_CJK` / `SPEECH_RATE_LATIN` 常量。
  - 新增留白策略 → 改 `SCENE_PAD_SEC` / `LEAD_IN_SEC` / `TAIL_SEC`，不散落函数体（PRM 20-40）。
  - 运行：`python course-factory/scripts/build_timeline.py --narration <path> --audio-dir <dir>`
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# ============================================================================
# 常量区（PRM 20-40）
# ============================================================================

# 中文技术口播速率（字/秒）。技术讲解比日常对话慢，且要留思考时间。
SPEECH_RATE_CJK = 4.5

# 英文/代码术语速率（词/秒）。代码符号逐个念出来比中文更快。
SPEECH_RATE_LATIN = 2.8

# 估算时长下限（秒）：再短的句子也要给一个可见的停留时间。
MIN_EST_SEC = 1.2

# 单场景前后留白（秒）。教学视频必须有停顿，否则听感像赶火车。
SCENE_PAD_SEC = 0.25

# 全局首帧前留白 / 片尾留白（秒）。
LEAD_IN_SEC = 0.60
TAIL_SEC = 0.80

# 时间精度（小数位）。毫秒级足够，且避免浮点尾数。
TIME_NDIGITS = 3

# 单句视觉字数上限，仅用于警告（真正的门禁在 validate_timeline.py）。
MAX_TEXT_CHARS_WARN = 25


_CJK_RE = None
_WORD_RE = None


def _count_units(text: str) -> tuple[int, int]:
    """返回 (中文字符数, 英文/数字词数)，用于估算时长。"""
    global _CJK_RE, _WORD_RE
    if _CJK_RE is None:
        import re
        _CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
        _WORD_RE = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?")
    return len(_CJK_RE.findall(text)), len(_WORD_RE.findall(text))


def estimate_duration(text: str) -> float:
    """按字数估算口播时长（秒）。仅用于「还没配音时先看结构」。"""
    cjk, words = _count_units(text)
    sec = cjk / SPEECH_RATE_CJK + words / SPEECH_RATE_LATIN
    return max(MIN_EST_SEC, sec)


def probe_duration(audio: Path) -> float | None:
    """用 ffprobe 取音频真实时长（秒）；ffprobe 不可用或文件损坏时返回 None。"""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(audio)],
            capture_output=True, text=True, timeout=30, check=True,
        )
        val = float(out.stdout.strip())
        return val if val > 0 else None
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def _load_narration(path: Path) -> dict:
    """读 narration.json 并做最小结构校验；不合法直接 SystemExit(1)。"""
    if not path.exists():
        print(f"[ERROR] 文件不存在：{path}", file=sys.stderr)
        raise SystemExit(1)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"[ERROR] JSON 解析失败：第 {e.lineno} 行：{e.msg}", file=sys.stderr)
        raise SystemExit(1)
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        print("[ERROR] narration.json 缺少非空的 `scenes` 数组", file=sys.stderr)
        raise SystemExit(1)
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict) or "id" not in sc or "text" not in sc:
            print(f"[ERROR] scenes[{i}] 必须含 `id` 与 `text`", file=sys.stderr)
            raise SystemExit(1)
    return data


def _resolve_audio(audio_dir: Path | None, spec: str | None) -> Path | None:
    """把 scene.audio 解析成实际路径：优先 audio_dir/<basename>，其次原相对路径。"""
    if not spec:
        return None
    if audio_dir is not None:
        cand = audio_dir / Path(spec).name
        if cand.exists():
            return cand
    p = Path(spec)
    return p if p.exists() else None


def build(data: dict, audio_dir: Path | None, require_audio: bool) -> tuple[dict, list[str]]:
    """核心：把 narration.scenes 转成带绝对时间轴的 scenes。

    Returns:
        (timeline_dict, warnings)
    """
    warnings: list[str] = []
    scenes_out: list[dict] = []
    cursor = LEAD_IN_SEC
    n_measured = n_estimated = 0

    for sc in data["scenes"]:
        sid = str(sc["id"])
        text = str(sc.get("text", ""))

        audio_path = _resolve_audio(audio_dir, sc.get("audio"))
        measured = probe_duration(audio_path) if audio_path else None

        if measured is not None:
            body = measured
            n_measured += 1
            source = "ffprobe"
        else:
            if require_audio:
                print(f"[ERROR] 场景 {sid} 要求实测音频，但未找到或无法解析：{sc.get('audio')!r}",
                      file=sys.stderr)
                raise SystemExit(1)
            body = estimate_duration(text)
            n_estimated += 1
            source = "estimate"

        # 该场景在时间轴上占据 = 前置留白 + 口播时长 + 后置留白
        start = round(cursor, TIME_NDIGITS)
        speech_end = round(start + SCENE_PAD_SEC + body, TIME_NDIGITS)
        end = round(speech_end + SCENE_PAD_SEC, TIME_NDIGITS)

        cjk, words = _count_units(text)
        if cjk + words > MAX_TEXT_CHARS_WARN:
            warnings.append(f"场景 {sid} 文本 {cjk + words} 字超过建议上限 {MAX_TEXT_CHARS_WARN}")

        item = {
            "id": sid,
            "text": text,
            "start": start,
            "end": end,
            "duration": round(end - start, TIME_NDIGITS),
            "speech_start": round(start + SCENE_PAD_SEC, TIME_NDIGITS),
            "speech_end": speech_end,
            "duration_source": source,
        }
        if audio_path:
            item["audio"] = str(audio_path)
        if "visual" in sc:
            item["visual"] = sc["visual"]
        scenes_out.append(item)

        cursor = end

    total = round(cursor + TAIL_SEC, TIME_NDIGITS)

    timeline = {
        "topic": data.get("topic", ""),
        "total_sec": total,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "generator": "course-factory/scripts/build_timeline.py",
        "scene_count": len(scenes_out),
        "audio_measured": n_measured,
        "audio_estimated": n_estimated,
        "speech_rate": {"cjk_per_sec": SPEECH_RATE_CJK, "latin_per_sec": SPEECH_RATE_LATIN},
        "scenes": scenes_out,
    }
    if n_estimated:
        warnings.append(
            f"{n_estimated} 个场景时长是**估算**的（未测到音频）—— 渲染可跑，"
            f"但音画可能不同步；配音后用 --audio-dir 重跑即可精确对齐")
    return timeline, warnings


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="口播脚本 → timeline.json")
    ap.add_argument("--narration", required=True, help="narration.json 路径")
    ap.add_argument("--audio-dir", default=None, help="逐句音频目录（推荐）")
    ap.add_argument("--out", default=None, help="输出 timeline.json（缺省与 narration 同目录）")
    ap.add_argument("--manifest", default=None, help="额外输出媒体清单 JSON")
    ap.add_argument("--require-audio", action="store_true",
                    help="必须实测音频，缺失即失败（防止拿估算值当真）")
    args = ap.parse_args()

    narr_path = Path(args.narration)
    data = _load_narration(narr_path)
    audio_dir = Path(args.audio_dir) if args.audio_dir else None

    timeline, warnings = build(data, audio_dir, args.require_audio)

    out_path = Path(args.out) if args.out else narr_path.with_name("timeline.json")
    out_path.write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"narration : {narr_path}")
    print(f"场景数    : {timeline['scene_count']}")
    print(f"总时长    : {timeline['total_sec']}s")
    print(f"时长来源  : ffprobe {timeline['audio_measured']} / 估算 {timeline['audio_estimated']}")
    print(f"输出      : {out_path}")
    for w in warnings:
        print(f"  [WARN] {w}")

    if args.manifest:
        manifest = {
            "topic": timeline["topic"],
            "total_sec": timeline["total_sec"],
            "audio": [s["audio"] for s in timeline["scenes"] if "audio" in s],
            "visuals": [{"id": s["id"], "kind": (s.get("visual") or {}).get("kind", "slide")}
                        for s in timeline["scenes"]],
        }
        Path(args.manifest).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"manifest  : {args.manifest}")


if __name__ == "__main__":
    main()

