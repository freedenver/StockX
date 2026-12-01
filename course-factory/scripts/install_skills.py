"""course-factory/scripts/install_skills.py — 从 GitHub 安装外部 agent skill 到 .trae/skills

【01 模块定位】
  层归属：course-factory 的**外部依赖安装层**（运维工具）。
  上游依赖：本机网络、Python 标准库（urllib / tarfile / subprocess）。
  下游引用：`.trae/skills/` 下经 junction 暴露给 agent 的第三方 skill。
  一句话原则：**只下载 tarball，不用 git clone** —— 见 04 节「为什么不用 git」。

【02 作用与目的】
  把 GitHub 上的多文件 skill 仓库装进本地，并保留 `references/` / `scripts/` / `assets/`
  等子目录（很多 SKILL.md 会引用同级文件，只拷 SKILL.md 会缺依赖）。
  安装后通过**目录联接（junction）**把 skill 暴露到 `.trae/skills/<name>`，
  这样既保持「原仓库结构完整」，又符合本地 skill 的发现路径。

【03 输入 / 输出】
  输入：`--only <substr>`（只装匹配子集）、`--list`（只列清单不下载）、
        `--apply`（实际执行；缺省 dry-run）、`--keep`（已存在则跳过）。
  输出：`external/<repo>/`（完整仓库内容）+ `.trae/skills/<skill>`（junction）。
        `--report <path>` 时落盘安装报告。
  退出码：`0` 全部成功 / `1` 有失败项。

【04 关键口径】
  - **为什么不用 `git clone`**：本机实测 `git clone https://github.com/...` 报
    `fatal: unable to access ... Recv failure: Connection was reset`（git 的 smart-HTTP
    通道被重置），但同期 `codeload.github.com/.../tar.gz` 与 `raw.githubusercontent.com`
    均返回 200。故改用 tarball 下载 + `tarfile` 解包。
    这只解决「下载被重置」；若你的网络对 codeload 也不通，需自备代理。
  - **分支回退**：先试 `main`，404 再试 `master`。
  - **junction 而非 symlink**：Windows 下符号链接需管理员或开发者模式，而目录联接
    （`mklink /J`）普通权限即可。代价是 junction 不能跨盘符 ——
    本项目 `external/` 与 `.trae/` 同盘，满足条件。
  - **`external/<repo>` 目录名取仓库名**（不是 `user__repo`），与既有
    `external/Awesome-finance-skills` 惯例一致。
  - **幂等**：目标目录已存在时 `--apply` 先删后装；`--keep` 可跳过已存在的仓库。

【05 限制与已知缺陷】
  - **不校验许可证**：本模块只下载，不判断 license 是否允许你的用途。
    MANIFEST 里记了各仓库声明的 license，**商业课程发布前请自行核对**。
  - **无 sha256 校验**：tarball 随分支推进而变化，故不设哈希白名单；
    需可复现请自行记录 commit SHA 并改为按 SHA 下载。
  - **`skill_paths` 为空的仓库会把整仓解包**：仓内若有多个 skill 子目录，
    需人工确认后再单独挂 junction，本模块不自动猜测。
  - **仓库/路径写错只报 404**：MANIFEST 人工维护，写错由人修。

【06 维护指引】
  - 增删 skill → 只改 `MANIFEST` 常量。
  - `skill_paths` 为空 = 整仓即一个 skill（SKILL.md 在仓库根）。
  - 运行：`python course-factory/scripts/install_skills.py --list`
          `python course-factory/scripts/install_skills.py --apply`
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
EXTERNAL = BASE / "external"
SKILLS = BASE / ".trae" / "skills"

# GitHub tarball 通道（本机实测可用；git clone 通道被重置，见 04 节）
TARBALL = "https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}"

# 分支候选顺序：先 main 后 master
BRANCHES = ("main", "master")

# 下载超时（秒）
TIMEOUT = 120


# ---------------------------------------------------------------------------
# 安装清单：repo = "owner/name"
#   skill_paths: [] 表示整仓即一个 skill；否则为仓内 skill 子目录（相对仓库根）
# ---------------------------------------------------------------------------
MANIFEST = [
    # ===== 视频渲染层 =====
    {"repo": "heygen-com/hyperframes", "skill_paths": [], "license": "见仓库",
     "note": "HyperFrames 主仓：写 HTML 渲视频，官方 agent 友好", "group": "视频渲染"},
    {"repo": "heygen-com/hyperframes-community-skills", "skill_paths": [], "license": "见仓库",
     "note": "HyperFrames 官方社区 skill 集合", "group": "视频渲染"},
    {"repo": "heygen-com/hyperframes-launches", "skill_paths": None, "license": "见仓库",
     "note": "HeyGen 发布视频开源 composition（学场景编排，非 skill）",
     "group": "视频渲染", "no_link": True},
    {"repo": "kmilo93sd/agent-video-editor", "skill_paths": [], "license": "MIT",
     "note": "editing-videos：含 narrated-screen-tutorial 配方", "group": "视频渲染"},
    {"repo": "HaochenSHI66/claude-awesome-video-creation", "skill_paths": [], "license": "MIT",
     "note": "Remotion 路线，voice-driven timeline", "group": "视频渲染"},
    {"repo": "machina-exm/film-studio-skills", "skill_paths": [], "license": "见仓库",
     "note": "7 skills：script 到 locked shot prompts", "group": "视频渲染"},
    {"repo": "liangdabiao/hyperframes-fix", "skill_paths": ["skill/video-spec-builder"],
     "license": "见仓库", "note": "中文 TTS + 中文短视频样式优化", "group": "视频渲染"},
    {"repo": "DojoCodingLabs/remotion-superpowers", "skill_paths": [], "license": "MIT",
     "note": "15 skills + 5 MCP：voiceover/transcribe/captions/review 闭环", "group": "视频渲染"},
    # ===== 大纲与培训内容层 =====
    {"repo": "renky1025/agent-skills", "skill_paths": None, "license": "MIT",
     "note": "curriculum-design：OBE + Bloom，课程级大纲 + 课堂级教案",
     "group": "大纲内容", "dir": "renky-agent-skills",
     "pick": ["curriculum-design", "edulab", "infocard"]},
    {"repo": "vishalsachdev/claude-skills", "skill_paths": None, "license": "MIT",
     "note": "course-generator：大纲 → 教材（MicroSim / 测验 / 术语表）",
     "group": "大纲内容", "pick": ["course-generator", "canvas-course-audit"]},
    {"repo": "learning-commons-org/agent-skills", "skill_paths": [], "license": "Apache-2.0",
     "note": "k12-lesson-plan-creation（Anthropic 出品）", "group": "大纲内容"},
    {"repo": "FeiFei-AIDev/ai-script-generation-skill", "skill_paths": [], "license": "见仓库",
     "note": "短视频脚本框架 + hook", "group": "大纲内容"},
    # ===== 数字人 / 讲师层 =====
    {"repo": "anthropics/skills", "skill_paths": [], "license": "Apache-2.0 / 部分见仓库",
     "note": "官方 19 个 skill（pptx/docx/pdf/xlsx/canvas-design 等）；"
             "ai-presenter-video 不在此仓，见 MANIFEST 末尾说明",
     "group": "数字人讲师"},
    {"repo": "101-skills/superpowers", "skill_paths": None, "license": "见仓库",
     "note": "ai-avatar-video：inference.sh CLI，P-Video-Avatar / OmniHuman",
     "group": "数字人讲师", "pick": ["ai-avatar-video", "p-video-avatar", "infsh-cli"]},
    {"repo": "openmontageinc/openmontage", "skill_paths": None, "license": "见仓库",
     "note": "avatar-video：HeyGen v2 API 精确控制（仓内 200+ skill，按需挂）",
     "group": "数字人讲师",
     "pick": ["avatar-video", "heygen", "ffmpeg", "manim-composer",
              "manimce-best-practices", "elevenlabs", "create-video"]},
]

# skill 自动发现时的搜索根（相对仓库根），按顺序尝试，深度 = 根下 1 层子目录
SEARCH_ROOTS = ("skills", ".claude/skills", ".agents/skills", "skill",
                "tools/video", "tools", "ui", "sdk")

# 【关于 ai-presenter-video】
#   网上流传的「官方 creative 类 ai-presenter-video」经实测**不在 anthropics/skills**
#   （该仓 skills/ 下 19 项已全部核对，无 presenter/video/slide 类目）。
#   本清单因此未收录该 skill；若确认了真实来源仓库，在 MANIFEST 里加一条即可。
#   当前可用的等价能力：
#     - 101-skills/superpowers 的 `ai-avatar-video` / `p-video-avatar`（inference.sh CLI）
#     - openmontageinc/openmontage 的 `avatar-video`（HeyGen v2）
#   二者都已安装并挂接，能覆盖「一张讲师图 + 口播音轨 → 数字人视频」的需求。




def _download(repo: str) -> tuple[bytes | None, str, str]:
    """下载 tarball，返回 (bytes, branch, err)。按 BRANCHES 顺序尝试。"""
    last = ""
    for br in BRANCHES:
        url = TARBALL.format(repo=repo, branch=br)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "course-factory"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read(), br, ""
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} ({br})"
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = f"{type(e).__name__}: {e} ({br})"
            continue
    return None, "", last or "unknown"



def _extract(blob: bytes, dest: Path) -> int:
    """解包 tarball 到 dest（剥掉 GitHub 自动加的顶层目录），返回文件数。"""
    n = 0
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td) / "repo.tar.gz"
        tp.write_bytes(blob)
        with tarfile.open(tp, "r:gz") as tf:
            members = tf.getmembers()
            if not members:
                return 0
            # GitHub tarball 顶层是 `<repo>-<ref>/`，剥掉它
            top = members[0].name.split("/")[0] + "/"
            for m in members:
                if not m.name.startswith(top):
                    continue
                rel = m.name[len(top):]
                if not rel:
                    continue
                target = dest / rel
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(m)
                    if src is not None:
                        target.write_bytes(src.read())
                        n += 1
    return n


def _remove_link(link: Path) -> None:
    """移除已存在的链接/目录（含 Windows junction）。

    `shutil.rmtree` 对 junction 会抛 `Cannot call rmtree on a symbolic link`
    （reparse point 被识别为链接），因此按 unlink → rmdir → rmtree 顺序试：
    junction 用 `os.rmdir` 即可摘除（不会递归删目标内容）。
    """
    if link.is_file():
        link.unlink()
        return
    for fn in (link.unlink, link.rmdir):
        try:
            fn()
            return
        except (OSError, AttributeError):
            continue
    shutil.rmtree(link)


def _link(src: Path, name: str) -> tuple[bool, str]:
    """在 .trae/skills/<name> 建指向 src 的联接；已存在则先删。返回 (ok, msg)。"""
    link = SKILLS / name
    if link.exists() or link.is_symlink():
        try:
            _remove_link(link)
        except OSError as e:
            return False, f"无法移除旧链接：{e}"

    try:
        if sys.platform == "win32":
            # mklink /J 普通权限可用；symlink 需管理员或开发者模式
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(src)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip()[:120]
        else:
            link.symlink_to(src, target_is_directory=True)
        return True, "junction" if sys.platform == "win32" else "symlink"
    except OSError as e:
        return False, str(e)[:120]


def _scan_by_name(repo_dir: Path, names: list[str]) -> list[Path]:
    """按目录名查找含 SKILL.md 的 skill 目录。

    两种布局都支持：
      a. 仓库根下每个子目录一个 skill（如 renky1025/agent-skills）
      b. 约定子目录下（SEARCH_ROOTS）一个子目录一个 skill
    `names` 是精确白名单，所以扫仓库根不会误抓 README/docs 之类。
    """
    out: list[Path] = []
    # a. 仓库根一层
    for d in sorted(repo_dir.iterdir()):
        if d.is_dir() and d.name in names and (d / "SKILL.md").exists() and d not in out:
            out.append(d)
    # b. 约定根下（含更深层，如 tools/video/xxx）
    for root in SEARCH_ROOTS:
        base = repo_dir / root
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("SKILL.md")):
            sk = f.parent
            if sk.name in names and sk not in out:
                out.append(sk)
    return out



def _skill_dirs(repo_dir: Path, spec: dict) -> list[Path]:
    """确定该仓库里要挂到 .trae/skills 的目录列表。

    三种模式（按优先级）：
      1. `skill_paths` 非空 → 按显式相对路径取（最精确，手写清单用）
      2. `pick` 非空 → 在 SEARCH_ROOTS 各根下按目录名查找（大仓按需挑选）
      3. 两者都为空/None → 自动全发现：
           a. 仓库根有 SKILL.md → 整仓当一个 skill
           b. 否则对 SEARCH_ROOTS 逐根取「根下一层」含 SKILL.md 的子目录

    返回去重后的绝对路径列表；`no_link` 为真时由调用方跳过挂接。
    """
    if spec.get("no_link"):
        return []

    paths = spec.get("skill_paths")
    if paths:
        return [repo_dir / p for p in paths if (repo_dir / p / "SKILL.md").exists()]

    pick = spec.get("pick")
    if pick:
        return _scan_by_name(repo_dir, pick)

    if (repo_dir / "SKILL.md").exists():
        return [repo_dir]

    found: list[Path] = []
    for root in SEARCH_ROOTS:
        base = repo_dir / root
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if d.is_dir() and (d / "SKILL.md").exists() and d not in found:
                found.append(d)
        if found:                      # 第一个有命中的根即停，避免跨根重复
            break
    return found




def main() -> int:
    ap = argparse.ArgumentParser(description="安装外部 agent skill 到 .trae/skills")
    ap.add_argument("--apply", action="store_true", help="实际下载并安装（缺省 dry-run）")
    ap.add_argument("--list", action="store_true", help="只列清单，不下载")
    ap.add_argument("--only", default="", help="只处理 repo 含该子串的条目")
    ap.add_argument("--keep", action="store_true", help="external/ 已存在则跳过")
    ap.add_argument("--link-only", action="store_true",
                    help="跳过下载，只对已下载目录重新做 skill 挂接（改 skill_paths/pick 后用它）")
    ap.add_argument("--report", default="", help="安装报告落盘路径")
    args = ap.parse_args()

    items = [m for m in MANIFEST if not args.only or args.only in m["repo"]]
    if not items:
        print(f"没有匹配 --only={args.only!r} 的条目")
        return 1

    if args.list:
        print(f"清单共 {len(items)} 项：")
        cur = ""
        for m in items:
            if m["group"] != cur:
                cur = m["group"]
                print(f"\n[{cur}]")
            print(f"  {m['repo']:48s} {m['license']:26s} {m['note']}")
        return 0

    EXTERNAL.mkdir(parents=True, exist_ok=True)
    SKILLS.mkdir(parents=True, exist_ok=True)

    lines, ok_n, fail_n = [], 0, 0
    used_dirs: set[str] = set()          # 已占用的 external/ 目录名（防同名仓库互覆盖）
    for m in items:
        repo = m["repo"]
        owner, name = repo.split("/")
        # 目录名：manifest 显式 `dir` > 仓库名；重名时退化为 `owner__name`
        dirname = m.get("dir") or name
        if dirname in used_dirs:
            dirname = f"{owner}__{name}"
        used_dirs.add(dirname)
        repo_dir = EXTERNAL / dirname
        head = f"{repo:46s}"

        if repo_dir.exists() and args.keep:
            print(f"{head} SKIP  已存在")
            lines.append(f"SKIP  {repo}  已存在")
            continue

        if args.link_only:
            if not repo_dir.exists():
                print(f"{head} SKIP  未下载，--link-only 跳过")
                lines.append(f"SKIP  {repo}  未下载")
                continue
            dirs = _skill_dirs(repo_dir, m)
            linked, bad = [], []
            for d in dirs:
                nm = d.name if d != repo_dir else repo_dir.name
                ok, msg = _link(d, nm)
                (linked if ok else bad).append(nm if ok else f"{nm}({msg})")
            print(f"{head} LINK  skill={len(linked)} {','.join(linked[:4])}"
                  + (f"  ! {len(bad)} 失败" if bad else ""))
            lines.append(f"LINK  {repo} dir={dirname} skills={linked} fail={bad}")
            ok_n += 1 if linked else 0
            fail_n += 0 if linked else 1
            continue

        if not args.apply:
            print(f"{head} DRY   {m['note']}")
            lines.append(f"DRY   {repo}")
            continue

        blob, br, err = _download(repo)
        if blob is None:
            print(f"{head} FAIL  {err}")
            lines.append(f"FAIL  {repo}  {err}")
            fail_n += 1
            continue

        if repo_dir.exists():
            shutil.rmtree(repo_dir, ignore_errors=True)
        repo_dir.mkdir(parents=True, exist_ok=True)
        nfiles = _extract(blob, repo_dir)
        if nfiles == 0:
            print(f"{head} FAIL  解包 0 文件")
            lines.append(f"FAIL  {repo}  解包 0 文件")
            fail_n += 1
            continue

        dirs = _skill_dirs(repo_dir, m)
        linked = []
        for d in dirs:
            name = d.name if d != repo_dir else repo_dir.name
            ok, msg = _link(d, name)
            if ok:
                linked.append(name)
            else:
                print(f"  ! link {name}: {msg}")

        size_mb = sum(f.stat().st_size for f in repo_dir.rglob("*") if f.is_file()) / 1e6
        print(f"{head} OK    {br:6s} {nfiles:4d}文件 {size_mb:6.1f}MB skill={len(linked)}")
        lines.append(f"OK    {repo}  branch={br} files={nfiles} "
                     f"size={size_mb:.1f}MB skills={linked}")
        ok_n += 1

    print(f"\n合计：成功 {ok_n}｜失败 {fail_n}")
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(
            "# 外部 skill 安装报告\n\n"
            f"清单项 {len(items)}｜成功 {ok_n}｜失败 {fail_n}"
            f"｜模式 {'apply' if args.apply else 'dry-run'}\n\n"
            + "\n".join(lines) + "\n",
            encoding="utf-8")
        print(f"报告已落盘：{rp}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
