"""course-factory/scripts/review_video.py — AI 审片回路：音画对齐与素材完整性审计

【01 模块定位】
  层归属：course-factory 流水线的**交付前审计层**（渲染之后、发布之前的最后一关）。
  上游依赖：`timeline.json`、逐句音频、场景 HTML 文件、可选的成片视频（ffprobe）。
  下游引用：人工复核、`course-video` skill 的收尾步骤、CI。
  一句话原则：**音画不同步不是"感觉不对"，是可测量的数字** —— 本模块把它变成数字。

【02 作用与目的】
  教学视频最容易翻车的不是内容，是「口播说完了画面还没切」或「画面切了话还没说完」。
  人眼在这个粒度上不可靠（20ms 就察觉违和，但说不清差在哪）。本模块做四类审计：

    1. **逐句漂移（drift）**：`timeline` 声明的口播时长 vs 音频实际时长；
    2. **累积漂移**：逐句漂移的累加 —— 单句 100ms 不算事，20 句累积 2 秒就是灾难；
    3. **素材完整性**：音频文件、场景 HTML 是否都在，HTML 是否带 `data-scene-id` 钩子；
    4. **成片一致性**：若给了 `--video`，比对成片总时长与 `timeline.total_sec`。

  产出一份 markdown 报告（默认落 `data/course_reports/review_<topic>_<date>.md`），
  用退出码区分「可发布 / 需修复」。

【03 输入 / 输出】
  输入：`--timeline <path>`（必填）、`--audio-dir <dir>`、`--scenes-dir <dir>`、
        `--video <path>`（可选成片）、`--report <path>`。
  输出：stdout 摘要 + markdown 审计报告。
  退出码：`0` 通过 / `2` 存在阻断问题（禁止发布）。

【04 关键口径】
  - **漂移 = |声明口播时长 − 音频实测时长|**。声明值取 `speech_end - speech_start`
    （不含留白），因为留白不是语音，不该参与对齐比较。
  - **`DRIFT_WARN_SEC = 0.15`**：人耳对 150ms 以上的音画差开始有感知，
    低于此值可忽略（也是蓝牙耳机的典型延迟量级）。
  - **`DRIFT_FAIL_SEC = 0.50`**：半秒以上属于明显错位，必须重合成该句。
  - **`CUM_DRIFT_FAIL_SEC = 1.00`**：累积漂移超过 1 秒必然被观众察觉，阻断发布。
    注意累积漂移按**代数和**算（正漂移与负漂移会互相抵消），而非绝对值和 ——
    因为观众感知的是「当前画面相对当前语音」的偏移，抵消是真实的。
  - **`data-scene-id` 钩子是硬要求**：渲染器靠它把 DOM 场景与 timeline 条目绑定；
    缺失时该场景会被跳过（表现为「视频里少了一段」），比报错更难发现。
  - **不判断内容好坏**：本模块只做**技术审计**。教学法质量由
    `course-outline` / `course-content` / `course-narration` 三个 skill 负责。

【05 限制与已知缺陷】
  - **不做语音识别**：不判断「音频里念的是不是这段文字」。若 TTS 合成错了内容，
    本模块查不出来 —— 那属于 TTS provider 的正确性，需人工抽听。
  - **不做画面级检查**：不抽帧看画面是否空白、文字是否溢出。需要画面审计时接
    多模态模型，属后续扩展（`--video` 目前只比对时长）。
  - **`ffprobe` 缺失时无法审计音频与成片**：只做文件存在性检查，并在报告里注明
    「本次为弱审计」。
  - **累积漂移的抵消语义**：正负相消在「音画同步」上是对的，但在「渲染引擎时间基准
    漂移」上可能掩盖问题。若你怀疑渲染器有系统性偏移，看报告里的逐句表而非总账。

【06 维护指引】
  - 调整阈值 → 只改 `DRIFT_WARN_SEC` / `DRIFT_FAIL_SEC` / `CUM_DRIFT_FAIL_SEC`。
  - 新增审计项 → 写成 `_audit_*()` 返回 issue 列表，追加进 `main()` 的调用序列。
  - 报告落盘路径遵循 PRM 30-20：正式产出一律进 `data/course_reports/`，不进 `.cache`。
  - 运行：`python course-factory/scripts/review_video.py --timeline <path> --audio-dir <dir>`
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

# ============================================================================
# 常量区（PRM 20-40）
# ============================================================================

# 单句漂移告警 / 阻断阈值（秒）。150ms 起可感知，500ms 属明显错位。
DRIFT_WARN_SEC = 0.15
DRIFT_FAIL_SEC = 0.50

# 累积漂移阻断阈值（秒）。按代数和计算。
CUM_DRIFT_FAIL_SEC = 1.00

# 成片时长与 timeline 总时长的允许偏差（秒）。
VIDEO_LEN_TOLERANCE_SEC = 0.50

# 场景 HTML 必须包含的绑定钩子（渲染器靠它把 DOM 与 timeline 条目对上）。
SCENE_HOOK = "data-scene-id"

# 默认报告目录（PRM 30-20：正式产出进 data/，不进临时区）。
REPORT_DIR = Path("data") / "course_reports"

# issue 严重级
SEV_FAIL = "FAIL"
SEV_WARN = "WARN"
SEV_INFO = "INFO"



def _probe(path: Path) -> float | None:
    """ffprobe 取媒体时长（秒）；不可用/损坏返回 None。"""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=60, check=True,
        )
        v = float(out.stdout.strip())
        return v if v > 0 else None
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def _audit_drift(scenes: list, audio_dir: Path | None) -> tuple[list[dict], list[dict]]:
    """逐句比对「声明口播时长」与「音频实测时长」。

    Returns:
        (rows, issues) —— rows 是报告表格数据，issues 是问题清单。
    """
    rows: list[dict] = []
    issues: list[dict] = []
    cum = 0.0

    for sc in scenes:
        sid = sc.get("id")
        declared = None
        if isinstance(sc.get("speech_start"), (int, float)) and \
           isinstance(sc.get("speech_end"), (int, float)):
            declared = float(sc["speech_end"]) - float(sc["speech_start"])
        elif isinstance(sc.get("start"), (int, float)) and \
                isinstance(sc.get("end"), (int, float)):
            declared = float(sc["end"]) - float(sc["start"])

        actual = None
        audio_spec = sc.get("audio")
        if audio_spec:
            cand = None
            if audio_dir:
                c = audio_dir / Path(audio_spec).name
                if c.exists():
                    cand = c
            if cand is None:
                p = Path(audio_spec)
                cand = p if p.exists() else None
            if cand is not None:
                actual = _probe(cand)
                if actual is None:
                    issues.append({"sev": SEV_WARN, "scene": sid,
                                   "msg": f"音频存在但无法测时长（ffprobe 不可用或文件损坏）：{cand}"})
            else:
                issues.append({"sev": SEV_FAIL, "scene": sid,
                               "msg": f"音频文件缺失：{audio_spec}"})
        else:
            issues.append({"sev": SEV_WARN, "scene": sid,
                           "msg": "未声明 `audio`，该场景无法做音画对齐审计"})

        drift = None
        if declared is not None and actual is not None:
            drift = actual - declared
            cum += drift
            if abs(drift) >= DRIFT_FAIL_SEC:
                issues.append({"sev": SEV_FAIL, "scene": sid,
                               "msg": f"单句漂移 {drift:+.3f}s 超过阻断阈值 {DRIFT_FAIL_SEC}s"})
            elif abs(drift) >= DRIFT_WARN_SEC:
                issues.append({"sev": SEV_WARN, "scene": sid,
                               "msg": f"单句漂移 {drift:+.3f}s 超过告警阈值 {DRIFT_WARN_SEC}s"})

        rows.append({
            "id": sid, "declared": declared, "actual": actual, "drift": drift,
            "cum_drift": cum if drift is not None else None,
        })

    if abs(cum) >= CUM_DRIFT_FAIL_SEC:
        issues.append({"sev": SEV_FAIL, "scene": "—",
                       "msg": f"累积漂移 {cum:+.3f}s 超过阻断阈值 {CUM_DRIFT_FAIL_SEC}s，"
                              f"音画已明显错位"})
    return rows, issues


def _audit_scenes(scenes: list, scenes_dir: Path | None) -> list[dict]:
    """检查场景 HTML 存在性 + `data-scene-id` 钩子。"""
    issues: list[dict] = []
    if scenes_dir is None:
        issues.append({"sev": SEV_INFO, "scene": "—",
                       "msg": "未提供 --scenes-dir，跳过场景 HTML 审计"})
        return issues
    for sc in scenes:
        sid = str(sc.get("id"))
        cand = scenes_dir / f"{sid}.html"
        if not cand.exists():
            issues.append({"sev": SEV_FAIL, "scene": sid, "msg": f"场景 HTML 缺失：{cand}"})
            continue
        try:
            html = cand.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            issues.append({"sev": SEV_FAIL, "scene": sid, "msg": f"读不了场景 HTML：{e}"})
            continue
        if SCENE_HOOK not in html:
            issues.append({"sev": SEV_FAIL, "scene": sid,
                           "msg": f"场景 HTML 缺少 `{SCENE_HOOK}` 钩子（渲染器会跳过该场景）"})
        elif f'{SCENE_HOOK}="{sid}"' not in html and f"{SCENE_HOOK}='{sid}'" not in html:
            issues.append({"sev": SEV_WARN, "scene": sid,
                           "msg": f"`{SCENE_HOOK}` 的值与场景 id 不一致"})
    return issues


def _audit_video(timeline: dict, video: Path | None) -> list[dict]:
    """成片总时长 vs timeline 总时长。"""
    if video is None:
        return [{"sev": SEV_INFO, "scene": "—", "msg": "未提供 --video，跳过成片审计"}]
    if not video.exists():
        return [{"sev": SEV_FAIL, "scene": "—", "msg": f"成片不存在：{video}"}]
    dur = _probe(video)
    if dur is None:
        return [{"sev": SEV_WARN, "scene": "—",
                 "msg": "成片存在但无法测时长（ffprobe 不可用），本次为弱审计"}]
    want = float(timeline.get("total_sec") or 0.0)
    diff = abs(dur - want)
    if want and diff > VIDEO_LEN_TOLERANCE_SEC:
        return [{"sev": SEV_FAIL, "scene": "—",
                 "msg": f"成片时长 {dur:.2f}s 与 timeline {want:.2f}s 偏差 "
                        f"{diff:.2f}s 超过容差 {VIDEO_LEN_TOLERANCE_SEC}s"}]
    return [{"sev": SEV_INFO, "scene": "—",
             "msg": f"成片时长 {dur:.2f}s ≈ timeline {want:.2f}s（偏差 {diff:.2f}s）"}]


def _render_report(timeline: dict, rows: list[dict], issues: list[dict],
                   timeline_path: Path) -> str:
    """生成 markdown 审片报告（PRM 30-20：正式产出，可归档）。"""
    n_fail = sum(1 for i in issues if i["sev"] == SEV_FAIL)
    n_warn = sum(1 for i in issues if i["sev"] == SEV_WARN)
    verdict = "❌ 不可发布（存在阻断项）" if n_fail else (
        "⚠️ 可发布（有告警，建议修）" if n_warn else "✅ 通过")

    lines = [
        f"# 教学视频审片报告 — {timeline.get('topic') or '未命名'}",
        "",
        f"- 审计时间：{date.today().isoformat()}",
        f"- timeline：`{timeline_path}`",
        f"- 场景数：{timeline.get('scene_count', len(rows))}",
        f"- 总时长：{timeline.get('total_sec')}s",
        f"- 时长来源：ffprobe {timeline.get('audio_measured', '?')} / "
        f"估算 {timeline.get('audio_estimated', '?')}",
        f"- 结论：**{verdict}**",
        f"- 阻断 {n_fail} 项 / 告警 {n_warn} 项",
        "",
        "## 一、逐句音画对齐",
        "",
        "| 场景 | 声明口播(s) | 实测音频(s) | 单句漂移(s) | 累积漂移(s) |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        def fmt(v):
            return "—" if v is None else f"{v:.3f}"
        lines.append(
            f"| {r['id']} | {fmt(r['declared'])} | {fmt(r['actual'])} | "
            f"{fmt(r['drift'])} | {fmt(r['cum_drift'])} |")

    lines += ["", "## 二、问题清单", ""]
    if not issues:
        lines.append("无。")
    else:
        lines += ["| 级别 | 场景 | 说明 |", "|---|---|---|"]
        for i in sorted(issues, key=lambda x: {SEV_FAIL: 0, SEV_WARN: 1}.get(x["sev"], 2)):
            lines.append(f"| {i['sev']} | {i['scene']} | {i['msg']} |")

    lines += [
        "",
        "## 三、阈值说明",
        "",
        f"- 单句漂移告警 ≥ {DRIFT_WARN_SEC}s，阻断 ≥ {DRIFT_FAIL_SEC}s",
        f"- 累积漂移（代数和）阻断 ≥ {CUM_DRIFT_FAIL_SEC}s",
        f"- 成片时长容差 ±{VIDEO_LEN_TOLERANCE_SEC}s",
        "",
        "> 本报告只做技术审计（音画对齐 / 素材完整性 / 成片一致性），"
        "不评价教学内容质量。",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="教学视频审片：音画对齐 + 素材完整性")
    ap.add_argument("--timeline", required=True, help="timeline.json 路径")
    ap.add_argument("--audio-dir", default=None, help="逐句音频目录")
    ap.add_argument("--scenes-dir", default=None, help="场景 HTML 目录")
    ap.add_argument("--video", default=None, help="成片文件（可选）")
    ap.add_argument("--report", default=None,
                    help=f"报告落盘路径（缺省 {REPORT_DIR}/review_<topic>_<date>.md）")
    args = ap.parse_args()

    tl_path = Path(args.timeline)
    if not tl_path.exists():
        print(f"[ERROR] 文件不存在：{tl_path}", file=sys.stderr)
        sys.exit(2)
    timeline = json.loads(tl_path.read_text(encoding="utf-8"))
    scenes = timeline.get("scenes") or []

    rows, issues = _audit_drift(scenes, Path(args.audio_dir) if args.audio_dir else None)
    issues += _audit_scenes(scenes, Path(args.scenes_dir) if args.scenes_dir else None)
    issues += _audit_video(timeline, Path(args.video) if args.video else None)

    n_fail = sum(1 for i in issues if i["sev"] == SEV_FAIL)
    n_warn = sum(1 for i in issues if i["sev"] == SEV_WARN)

    print(f"timeline : {tl_path}")
    print(f"场景数   : {len(scenes)}")
    print(f"总时长   : {timeline.get('total_sec')}s")
    print(f"FAIL     : {n_fail}")
    print(f"WARN     : {n_warn}")
    for i in issues:
        if i["sev"] != SEV_INFO:
            print(f"  [{i['sev']}] {i['scene']}: {i['msg']}")
    print("RESULT: " + ("PASS" if n_fail == 0 else "BLOCKED"))

    report = _render_report(timeline, rows, issues, tl_path)
    if args.report:
        out = Path(args.report)
    else:
        topic = str(timeline.get("topic") or "untitled")
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in topic)[:40]
        out = REPORT_DIR / f"review_{safe}_{date.today().isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"报告     : {out}")

    if n_fail:
        sys.exit(2)


if __name__ == "__main__":
    main()

