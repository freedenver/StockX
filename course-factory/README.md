# course-factory — 技术培训视频全链路工厂

> 给定话题 → 大纲 → 内容 → 口播稿 → 时间轴 → 场景 HTML → 视频，**音画零漂移**。

## 一、这个目录解决什么问题

做技术培训视频最痛的不是内容，是**口播与画面不同步**。

常见错误做法：先做完动画 → 整段配音 → 用语音识别回对齐。
这条路必然漂移：ASR 时间戳本身有 ±200ms 误差，10 分钟视频累积成几秒，
而且每次渲染结果都不一样。

本目录的做法是 **先配音、后定轴**：

```
口播脚本按句切分（一句 = 一个场景）
      ↓
逐句 TTS 合成 → ffprobe 取每句精确时长
      ↓
累加时长 + 留白 → timeline.json      ← 时间轴是「算」出来的，不是「猜」的
      ↓
HTML 场景按 timeline 渲染 → MP4
      ↓
review_video.py 审计漂移 → 通过才发布
```

改一句话只需重合成那一句，后续场景时间轴自动重算，**零漂移**。

## 二、目录结构

```
course-factory/
├── README.md                          本文件
├── scripts/
│   ├── build_timeline.py              口播脚本 → timeline.json（含 ffprobe 实测/字数估算）
│   ├── validate_timeline.py           时间轴门禁：重叠/缝隙/id重复/字数/时长区间
│   ├── review_video.py                AI 审片回路：逐句漂移 + 累积漂移 + 素材完整性
│   └── install_skills.py              外部 skill 安装器：15 仓库 → .trae/skills 100 个 junction
├── templates/
│   ├── scene.slide.html               封面 / 要点 / 过渡
│   ├── scene.code.html                代码高亮演示
│   ├── scene.terminal.html            终端输入输出
│   └── scene.diagram.html             结构块横排
└── examples/
    └── python-list-comprehension/     端到端示例（10 场景：内容跨度 30.69s / 总时长 32.09s）
        ├── narration.json             口播脚本（含 visual 说明）
        ├── timeline.json              产物：带绝对时间轴
        ├── manifest.json              产物：媒体清单
        └── fixtures/bad-timeline.json 回归夹具：故意造错，用于验证校验器
```

目录之外的落地区（与本目录平级，不在 `course-factory/` 内）：

```
external/<owner>__<repo>/     第三方仓库原样落地（同名仓库用 owner__repo 区分）
.trae/skills/<skill>/         指向 external/ 的 junction 视图，共 100 个
data/course_reports/          安装报告 + 审片报告（唯一可追溯凭据，勿清理）
```

## 三、四个脚本的职责边界

| 脚本 | 输入 | 输出 | 退出码 |
|---|---|---|---|
| `build_timeline.py` | `narration.json` + 音频目录 | `timeline.json` | 0 / 1 |
| `validate_timeline.py` | `timeline.json` | 报告（+可选机器可读） | **0 通过 / 1 失败** |
| `review_video.py` | `timeline.json` + 音频 + 场景 + 成片 | markdown 审片报告 | **0 通过 / 2 阻断** |
| `install_skills.py` | `MANIFEST`（15 条上游仓库） | `external/` 实体 + `.trae/skills` junction | 0 / 1 |

前三个脚本**职责严格分离**：构建不校验、校验不审计、审计不构建。
这样每一环都能独立跑、独立测、独立替换。`install_skills.py` 属资产准备，
与流水线无数据依赖 —— 它只负责把上游 skill 摆到位，跑不跑不影响已有时间轴。

## 四、快速开始

```bash
# 1. 生成时间轴（还没有配音时走字数估算）
python course-factory/scripts/build_timeline.py \
  --narration course-factory/examples/python-list-comprehension/narration.json \
  --manifest course-factory/examples/python-list-comprehension/manifest.json

# 2. 门禁校验（必须 PASS 才能进渲染）
python course-factory/scripts/validate_timeline.py \
  --timeline course-factory/examples/python-list-comprehension/timeline.json --strict

# 3. 配音后重跑，强制要求实测音频
python course-factory/scripts/build_timeline.py \
  --narration <dir>/narration.json --audio-dir <dir>/audio --require-audio

# 4. 审片（渲染前后都可跑）
python course-factory/scripts/review_video.py \
  --timeline <dir>/timeline.json --audio-dir <dir>/audio --scenes-dir <dir>/scenes
```

## 五、四类场景模板的字段契约

模板用**字符串替换**填充占位符（不用模板引擎，避免引入依赖）：

| kind | 模板 | 必填字段 | 关键约束 |
|---|---|---|---|
| `slide` | `scene.slide.html` | `title`，可选 `subtitle` | 标题 ≤20 字 |
| `code` | `scene.code.html` | `language`、`code`、`highlightLines` | **必须给 highlightLines**；单块 ≤15 行 |
| `terminal` | `scene.terminal.html` | `lines` | `lines` **奇偶交替**：命令 / 输出 |
| `diagram` | `scene.diagram.html` | `title`、`blocks` | 块数 2~4，`label`≤6字 / `value`≤16字 |

所有模板都带 `data-scene-id="{{SCENE_ID}}"` —— 渲染器靠它把 DOM 与 timeline 绑定，
**缺失时该场景会被静默跳过**（表现为「视频少一段」，比报错更难查）。

模板不加载任何网络资源：渲染环境常无网，网络字体缺失会渲染成方框。

## 六、关键阈值一览

阈值集中在各脚本顶部常量区（PRM 20-40），改这里即可，`docs/` 不复制数值。

| 常量 | 值 | 含义 |
|---|---|---|
| `MAX_TEXT_CHARS` | 25 | 单场景视觉字数上限（中文 1 字=1，英文词=1） |
| `MIN_SCENE_SEC` / `MAX_SCENE_SEC` | 1.0 / 45.0 | 单场景停留时间区间 |
| `GAP_EPS` | 0.001 | 缝隙容差（1ms），超过即黑帧 |
| `DRIFT_WARN_SEC` / `DRIFT_FAIL_SEC` | 0.15 / 0.50 | 单句音画漂移告警 / 阻断 |
| `CUM_DRIFT_FAIL_SEC` | 1.00 | 累积漂移阻断（代数和） |
| `SPEECH_RATE_CJK` | 4.5 字/秒 | 中文技术口播估算速率 |
| `SPEECH_RATE_LATIN` | 2.8 词/秒 | 英文/代码术语估算速率 |
| `SCENE_PAD_SEC` | 0.25 | 单场景前后留白 |

## 七、验证记录（2026-11-19 实测）

| 项 | 命令 | 结果 |
|---|---|---|
| 语法门禁 | `py_compile` × 4 脚本 | `EXIT=0` |
| 端到端构建 | `build_timeline.py --narration .../narration.json` | 10 场景 / **总时长 32.09s** / ffprobe 0 + 估算 10 |
| 正向校验 | `validate_timeline.py --timeline .../timeline.json` | **errors 0 / warnings 0 / PASS**；内容跨度 30.69s，与 `total_sec` 32.09s 相差 1.40s = `LEAD_IN 0.60 + TAIL 0.80` |
| 负向校验 | 同上，输入 `fixtures/bad-timeline.json` | **errors 6 / FAIL / EXIT=1**，6 类错误全捕获 |
| 审片 | `review_video.py --timeline ...` | **FAIL 0 / WARN 10（未配音）/ PASS** |
| skill 安装 | `install_skills.py --apply` | **15/15** 仓库下载成功 |
| skill 挂接 | `install_skills.py --link-only` | **14** 仓库挂接 → `.trae/skills` 共 **100** 个 |
| 幂等复挂 | `--link-only --only openmontage` 重复执行 | 仍 `skill=14`，junction 摘除未报错 |

`fixtures/bad-timeline.json` 故意造了 6 类错：id 重复、end<start、重叠 0.5s、
两处 2s 缝隙、`visual.kind` 不在白名单。校验器全部报出，可作回归用。

## 七附、install_skills.py 的三个模式

| 参数 | 行为 | 用途 |
|---|---|---|
| `--list` | 只打印清单，不下载不建链接 | 核对上游仓库还在不在 |
| `--apply` | 下载 tarball → 解到 `external/<dir>` → 挂 junction | 首次安装 / 加新仓库 |
| `--link-only` | **跳过下载**，只对已落地的目录重新解析并挂接 | 改了 `skill_paths` / `pick` 后重挂 |

配套开关：`--only <关键字>`（按 repo 串过滤）、`--keep`（已存在则跳过）、`--report <path>`（报告落盘）。

**skill 目录的三种解析模式**（`_skill_dirs()`，按优先级）：

1. `skill_paths` 非空 → 按显式相对路径取，最精确；
2. `pick` 非空 → 在仓库根一层 + `SEARCH_ROOTS` 各根下**按目录名白名单**查找
   （`rglob` 到任意深度，故 `tools/video/xxx`、`.claude/skills/xxx` 都能命中）；
3. 都为 `None` → 全自动发现：仓库根有 `SKILL.md` 则整仓算一个，
   否则取 `SEARCH_ROOTS` 中**第一个有命中**的根下的一层子目录。

`no_link: True` 的条目只下载不挂接（如 `hyperframes-launches`，它是 composition 样例而非 skill）。

## 八、已知限制

1. **本机没有 ffprobe**。实测 `shutil.which("ffprobe")` 返回 `None`，
   因此本轮所有时长走**字数估算**路径。估算值只能用于「先看结构」，
   **不可用于交付** —— 交付前必须装 ffmpeg 并用 `--require-audio` 重跑。
2. **不做 TTS**。合成交给外部 provider（edge-tts 免费 / MiniMax 中文最自然 /
   ElevenLabs 英文好 / GPT-SoVITS 可克隆音色）。硬编码 key 会让脚本只能在一台机器上跑。
3. **不做语法高亮**。`scene.code.html` 只区分「高亮行 / 普通行」；
   要 token 级着色需生成器侧打 `<span class="kw">` 标签。
4. **不做画面级审计**。`review_video.py --video` 目前只比对时长，
   不抽帧看画面是否空白、文字是否溢出。
5. **`diagram` 只支持一维横排**。不做节点连线图（需图引擎）。
6. **提交非事务**：三个脚本各自读写文件，中断后靠重跑幂等，不做跨文件事务。
7. **`ai-presenter-video` 这个 skill 不存在**。经逐项核对，`anthropics/skills` 的
   `skills/` 下 19 项（academy-guide / algorithmic-art / brand-guidelines / canvas-design /
   claude-api / discernment-nudge / doc-coauthoring / docx / frontend-design / internal-comms /
   mcp-builder / pdf / pptx / skill-creator / slack-gif-creator / theme-factory /
   web-artifacts-builder / webapp-testing / xlsx）**没有任何 presenter / video / slide 类目**。
   网上把它归到「官方 creative 类」的说法无法核实。数字人能力实际由
   `101-skills/superpowers` 的 `ai-avatar-video` / `p-video-avatar`（inference.sh CLI）与
   `openmontageinc/openmontage` 的 `avatar-video`（HeyGen v2）覆盖，两者都已挂接。
8. **`.trae/skills` 里的目录是 junction，不是实目录**。用 `git clone` 或 `robocopy`
   搬仓前要先摘链接（`rmdir`），否则会把 `external/` 的实体内容一起复制一遍。

## 九、与 skill 的关系

本目录是**工具层**，四个 skill 是**方法层**：

| skill | 职责 | 产出 |
|---|---|---|
| `.trae/skills/course-outline` | OBE 大纲（Bloom 层级、成果导向） | `outline.md` |
| `.trae/skills/course-content` | 五段式正文（场景切入、可运行示例、错误对照） | `sections/NN-*.md` |
| `.trae/skills/course-narration` | 口播改写 + 分句 + visual 说明 | `narration.json` → `timeline.json` |
| `.trae/skills/course-video` | 场景 HTML 生成 + HyperFrames/Remotion 渲染 + 闭环 | `scenes/*.html` → `video.mp4` |

工具层保证「时间轴自洽且可测」，方法层保证「讲得好」。
两者不可互相替代：脚本查不出教学法问题，skill 也验不了 1ms 的缝隙。

## 十、外部 skill 资产（100 个，按能力分层）

| 层 | 主要 skill | 来源仓库 |
|---|---|---|
| 视频渲染 | `hyperframes` / `hyperframes-cli` / `hyperframes-registry`（约 450 个 block）/ `video-spec-builder` / `remotion-production` / `remotion-to-hyperframes` | `heygen-com/hyperframes`、`heygen-com/hyperframes-community-skills`、`liangdabiao/hyperframes-fix`、`DojoCodingLabs/remotion-superpowers` |
| 剪辑工序 | `editing-videos`（内含 `recipes/narrated-screen-tutorial` 配方）/ `transcribe` / `add-captions` / `add-voiceover` / `add-music` / `add-transitions` / `media-use` / `slideshow` | `kmilo93sd/agent-video-editor`、`DojoCodingLabs/remotion-superpowers`、`heygen-com/hyperframes` |
| 脚本与分镜 | `film-breakdown` / `shot-prompt` / `reference-board` / `asset-passport` / `style-sampling` | `machina-exm/film-studio-skills` |
| 大纲与教材 | `curriculum-design`（OBE + Bloom）/ `edulab` / `infocard` / `course-generator` / `k12-lesson-plan-creation` 等 4 个 k12 / `ai-script-generation-skill` | `renky1025/agent-skills`、`vishalsachdev/claude-skills`、`learning-commons-org/agent-skills`、`FeiFei-AIDev/ai-script-generation-skill` |
| 数字人讲师 | `avatar-video`（HeyGen v2）/ `ai-avatar-video` / `p-video-avatar` / `infsh-cli` / `elevenlabs` / `create-video` | `openmontageinc/openmontage`、`101-skills/superpowers` |
| 官方通用 | `pptx` / `docx` / `pdf` / `xlsx` / `canvas-design` / `brand-guidelines` 等 19 个 | `anthropics/skills` |

> 完整来源映射以 `data/course_reports/skill_install_2026-11-18.md` 与
> `skill_link_2026-11-18.md` 为准（逐仓库逐 skill 列出）。本表只给分层概览，
> 因为它会在上游更新后漂移；报告是当时的快照。
