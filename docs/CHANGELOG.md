# StockX 变更记录

> 按版本倒序。每条只写「版本 / 日期 / 核心变更 / 影响范围」，架构原理见 [architecture.md](architecture.md)，命令见 [data_pipeline.md](data_pipeline.md)。

## v5.8.1 (2026-12-11) — 所有结果数据落盘 DuckDB（UZI 复核 / 多因子选股 / Dashboard 读库）

### 一、需求

- 推荐池、UZI 66 人评委复核、多因子全量选股三类结果此前只以 JSON / CSV 文件存在，无法用 SQL 复核、
  无法与推荐池按 `(symbol, rec_date)` 联查。要求「所有数据落盘 DuckDB」。

### 二、新增表（`stockx/m1_data/schemas.py`，均登记 `AUX_SCHEMAS`）

- `uzi_review`（主键 `symbol + rec_date`，57 列）：UZI 基本面分、66 人共识分、U / D 两套标记、
  方向票与动作票分布、DCF / 研究目标价，以及 `checks` / `school_scores` / `top_*` / `model_invalid_flags`
  等嵌套明细（JSON 文本入库，不降维）；
- `stock_recommend_v2`（主键 `symbol + rank_date`，20 列）：多因子五维分 + 综合分 + 信号 + 理由 + 估值指标，
  覆盖全市场评分截面；
- `AUX_SCHEMAS` 由 13 张增至 15 张；`stockx/db.py` 新增 `TABLE_UZI_REVIEW` / `TABLE_STOCK_RECOMMEND_V2` 常量。

### 三、新增落库模块（`stockx/result_store.py`）

- 纯翻译层：`uzi_rows_from_payload()`（JSON → 行，跳过 `error` 项）、`v2_rows_from_df()`（CSV → 行，代码统一补齐 6 位）；
- 写库：`ensure_table()` 幂等建表 + `write_uzi_rows()` / `write_v2_rows()` 主键 UPSERT，
  同 `(symbol, 日期)` 重跑覆盖不产生重复行；
- 查询：`query_uzi()` / `query_v2()` 缺省取表内最新日期，`list_uzi_dates()` / `latest_trade_date()` 辅助推断基准日；
- CLI：`python -m stockx.result_store [--uzi-json PATH] [--v2-csv PATH] [--date] [--apply]`，缺省 dry-run 只统计。

### 四、链路改造

- `_uzi_local_eval.py` 新增 `--apply`：评估并写 JSON 后，用同一份结果直接 UPSERT 进 `uzi_review`；
- `dashboard.py` 的 `/api/uzi` 改为 **DuckDB 优先**：`_uzi_rows_from_db()` 从 `uzi_review` 重建前端结构
  （JSON 列解码、票型拆分、`top_*` 截前 3），表缺失或该日无数据时**回退 JSON 产物**；
  两条路径都只搬运字段，不在服务端重算共识或标记；
- `stock_recommend_v2.py` 本身未改动，其 CSV 由 `result_store` 独立落库（CSV 无日期列，
  `rank_date` 取 `bars_1d` 最新交易日，可用 `--date` 覆盖）。

### 五、影响范围

- 表结构：新增 2 张辅助表，现有 24 张表零改动；
- 接口：`/api/uzi` 返回结构不变（新增 `meta.source = "duckdb.uzi_review"` 标记数据来源），前端零改动；
- 口径：`uzi_review`（评委共识）、`stock_recommend_v2`（多因子截面）、`recommend_pool`（三逻辑推荐池）
  三套体系分表存放，禁止加权合并。

### 六、验证

- `python -m py_compile` 六个改动文件 → OK；
- `python -m pytest tests/test_result_store.py -q` → **18 passed**（表结构 / 翻译层 / 幂等 / 真实库冒烟）；
- 全量 `python -m pytest tests/ -q` → **545 passed in 38.19s**；
- 专项自检（输出见 `data/logs/result_store_selfcheck.txt`）：`uzi_review` 18 行 / 18 只 / 1 个日期，
  `stock_recommend_v2` 3,267 行 / 3,267 只 / 1 个日期，`recommend_pool` 70 行 / 39 只 / 4 个日期；
  代码长度违规 0、主键重复 0、`school_scores` 空值 0、U 标记 2 只、D 标记 0 只、日期跨度 2026-12-10 单日；
- 落库实测：`uzi_review` 18 行（18 只，2026-12-10 一期，U 标记 2 只：宝丰能源 44.8 / 东鹏饮料 41.9，
  无 D 标记，18 只均 `model_invalid=true`）；`stock_recommend_v2` 3,267 行（3,267 只，代码全为 6 位）；
  重跑 `--apply` 后两表行数不变（幂等成立）；
- 接口实测：`dashboard.uzi_evaluations('2026-12-10')` → `available=true`、`source=duckdb.uzi_review`、
  18 行、首行宝丰能源共识 44.8 / U 标记 / 3 条 checks / 9 个学派；`2026-12-09` → `available=false`（无该期数据）。

## v5.8.0 (2026-12-09) — Dashboard 新增收藏夹（自定义文件夹 + 注释）

### 一、需求

- 喜爱的股票可加入收藏夹；收藏夹支持自定义文件夹；对已收藏股票可写注释。

### 二、后端（`dashboard.py`）

- 新增收藏夹存储 `data/favorites.json`：`{"version":1,"folders":[{"name","created_at","stocks":[{"code","name","note","added_at"}]}]}`；写入走「临时文件 + `os.replace`」原子替换，进程内 `_FAV_LOCK` 串行化；

- 新增 `GET /api/favorites`（全量状态：`folders` / `codes` / `total` / `default_folder`）与 `POST /api/favorites`（唯一写入口，动作分发）；

- 动作：`add_folder` / `rename_folder` / `delete_folder` / `add_stock` / `update_note` / `move_stock` / `remove_stock` / `unfavorite`；校验失败返回 400（重名文件夹、非 6 位代码、改名或删除默认收藏夹、文件夹或股票不存在），成功回传与 GET 同构状态；

- `默认收藏` 恒存在、不可改名/删除；同一股票可在多个文件夹各存一条注释；阈值集中常量区 `_FAV_FOLDER_MAX=20` / `_FAV_NOTE_MAX=200` / `_FAV_NAME_MAX=40`；

- 零新增依赖（仅标准库 `os` / `threading` / `datetime`），不写 DuckDB、不影响选股链路。

### 三、前端（`dashboard_web/index.html`）

- 顶部导航新增「★ 收藏夹」按钮（带数量角标）；主表格新增 ★ 列（已收藏高亮，点一次加入默认收藏、再点从全部文件夹移除）；

- 个股弹层新增「★ 收藏」按钮，点击打开收藏面板并预填代码/名称；

- 新增收藏面板 `#favModal`：文件夹页签、新建/重命名/删除文件夹、按文件夹添加股票与注释、行内「保存注释 / 移动到… / 移除」；

- 写操作统一 `favPost()`，成功后用后端回传的全量状态整体重绘；`Esc` 关闭面板。

### 四、影响范围

- 现有接口与表结构零改动；`tests/test_dashboard_ths_link.py` 23 项门禁不受影响；

- 新增用户数据文件 `data/favorites.json`（已登记 architecture 7.4），删除即丢失收藏与注释。

### 五、验证

- `python -m py_compile dashboard.py` → OK；前端脚本 `node --check` → OK（临时提取脚本已删）；

- `python -m pytest tests/test_dashboard_ths_link.py -q` → **23 passed**；全量 `python -m pytest tests/ -q` → **527 passed in 37.44s**（日志 `data/logs/pytest_favorites.log`）；

- 接口专项自检（重启后实测，输出见 `data/logs/favorites_selfcheck.txt`）：GET 返回 `默认收藏`；`add_folder` 建「测试组」成功、重名返回 400；`add_stock` / `update_note` / `move_stock` 均返回 200 且 `folders` 计数正确；非 6 位代码、删除默认收藏夹、未知动作均 400 并给出中文原因；`remove_stock` / `unfavorite` / `delete_folder` 后回到 `['默认收藏'] / codes=[] / total=0`，落盘文件为合法 JSON；

- 页面实测：`GET /` 返回 46848 字节，含 `favModal` / `btnFavs` / `class="star"`。

## v5.7.1 (2026-12-09) — Dashboard 新增「动作票」列（动作口径数据可视化）

### 一、问题

- v5.7.0 只加了「方向复核 D」列，页面上仍看不到 **动作口径的票数**（`vote_distribution`），
  用户无法在页面上核对 U 标记的「买入 vs 回避」到底是多少，观感上「页面没变化」。

### 二、后端（`dashboard.py`）

- `/api/uzi` 每行新增透传 `vote_distribution`（原样产物字段：`strongly_buy` / `buy` / `watch` /
  `wait` / `avoid` / `n_a` / `skip`），服务端不做求和、不改口径。

### 三、前端（`dashboard_web/index.html`）

- 复核表新增「动作票(买/避)」列（16 → 17 列），值 = `(strongly_buy + buy) / avoid`，与 U 标记第③条**同口径**；
  悬停 `title` 显示五档完整拆解（强买 / 买入 / 关注 / 观望 / 回避 / 跳过）。
- 原「多/中/空」列头改为「方向票(多/中/空)」，与新列并排，明确两套分布各自来源。
- 个股弹层新增「UZI 动作票」（买 X / 避 Y）与「UZI 动作五档」两项指标。
- 空表 / 失败行 colspan 同步 16 → 17、15 → 16；新增 `voteCell()` 渲染助手与 `.muted` 样式。
- 脚注补一行：方向票＝方向标签（多/中/空），动作票＝动作档位（买入/回避，含五档拆解）。

### 四、验证

- `python -m py_compile dashboard.py` → OK。
- `python -m pytest tests/ -q` → **527 passed in 37.39s**。
- 服务实测（重启后）：`/api/uzi?date=2026-12-08` 每行含 `vote_distribution`；
  600989 买 13 / 避 9、600415 买 10 / 避 7、605499 买 10 / 避 8、600285 买 12 / 避 14（与 U 标记一致）。
- 前端实测（Playwright，验证后脚本已删）：复核表 17 列 / 每行 17 格；动作票列前 5 行 `13/9`、`10/7`、`10/8`、`12/14`、`11/18`；
  首行悬停提示「强买 6 · 买入 7 · 关注 4 · 观望 10 · 回避 9 · 跳过 28」；弹层两项动作指标齐备；`U` 徽标仍 3 个、`D` 仍 0 个。

## v5.7.0 (2026-12-09) — 新增「方向复核」标记（D），与 U 标记并列

### 一、背景（为什么加，且为什么不改 U）

- Dashboard「多/中/空 10/9/17」与 U 标记所用的「10 买入 8 回避」不是同一套字段：
  前者是 `signal_distribution`（方向票：bullish/neutral/bearish），后者是 `vote_distribution`（动作档位：buy/avoid）。
- 两套口径会给出**完全不同**的结论（本次 16 只：动作口径 3 只通过，方向口径 0 只通过）。
- 决策：**保留 U 标记（动作口径）语义不变**，另立「方向复核」标记 `D`（方向口径），两套并列展示、互不覆盖。

### 二、判定层（`_uzi_local_eval.py`）

- 新增常量 `UZI_DIR_MIN_CONSENSUS = 40.0`（与 `UZI_MARK_MIN_CONSENSUS` 独立，**禁止互相引用**）。
- 新增 `judge_uzi_direction(panel) -> dict`，三条件同时满足才标记 `D`：
  ① `consensus_valid is True`；② `panel_consensus >= UZI_DIR_MIN_CONSENSUS`；③ `bullish > bearish`（方向票严格多于）。
- 与 `judge_uzi_pass` 只在第③条不同（`U` 比 `strongly_buy+buy > avoid`，`D` 比 `bullish > bearish`），**两函数互不调用**。
- 单票产物新增 `uzi_dir_mark`（`'D'` / `''`）、`uzi_dir_pass`、`uzi_dir_checks`；元数据新增 `dir_marked` / `dir_marked_codes` / `dir_rule`。
- 本次实跑（`--date 2026-12-08`）：`U` **3 只**（600989 / 600415 / 605499），`D` **0 只**——
  3 只 U 的第③条均为假（宝丰 13 vs 17、小商品城 10 vs 16、东鹏 10 vs 17），属「动作偏多、方向偏空」的典型分歧。

### 三、报告（`_uzi_report.py`）

- 横向对比主表新增「方向复核」列（12 → 13 列）；文末并列输出两套口径说明（`U` 与 `D` 各一段，明确「只差第③条」）。
- 文件头 02/04 段同步补充两套口径说明与「禁止合并成一个标记」的约束。

### 四、Dashboard 后端（`dashboard.py`）

- `/api/uzi` 每行新增透传 `uzi_dir_mark` / `uzi_dir_pass` / `uzi_dir_checks`；**服务端仍不复算，只读产物**。
- 文件头 04 段补充 `D` 口径说明（判定在评估层，本服务只透传）。

### 五、前端（`dashboard_web/index.html`）

- 「UZI 66 人评委复核」表新增「方向复核」列（15 → 16 列，位于「多/中/空」之后），失败行 colspan 同步 14 → 15。
- 新增 `dirMark()` 渲染助手与 `.dmark` 样式（青色 `D` / 未通过灰 `-`），与 `.umark` 视觉可区分。
- 复核表标题追加「方向复核 N 只」（读 `meta.dir_marked`）；个股弹层追加「UZI 方向复核」指标。
- 复核表脚注追加一行口径解释（U 比动作票、D 比方向票，并列互不覆盖）。

### 六、验证

- `python -m py_compile _uzi_local_eval.py _uzi_report.py dashboard.py` → OK。
- `python -m pytest tests/ -q` → **527 passed in 36.75s**。
- `python _uzi_report.py` → 主表「方向复核」列 16 行全为 `—`，文末两段口径说明并存；`U` 仍 3 只（与 v5.6.9 完全一致）。
- 服务实测（重启后）：`/api/uzi?date=2026-12-08` → `available=True`、`marked=3`、`dir_marked=0`；
  600989 的 `uzi_dir_checks` 第③条 `pass=False`（`13 vs 17`），确认 D 未误标。

## v5.6.9 (2026-12-09) — UZI 复核「U 标记」判定 + Dashboard U 列上线

### 一、U 标记判定（`_uzi_local_eval.py`）

- 新增模块顶部常量 `UZI_MARK_MIN_CONSENSUS = 40.0`（共识分下限，集中管理，PRM 20-40）。
- 新增 `judge_uzi_pass(panel) -> dict`：三条件同时满足才标记 `U`，**全部基于 UZI 原生字段，不自造指标**：
  ① `consensus_valid is True`（建模未失效）；
  ② `panel_consensus >= UZI_MARK_MIN_CONSENSUS`；
  ③ 买入票（`strongly_buy` + `buy`）严格多于回避票（`avoid`）。
- 单票产物新增 `uzi_mark`（`'U'` / `''`）、`uzi_pass`（bool）、`uzi_pass_checks`（三条件逐项 `name/pass/detail`）。
- 元数据新增 `marked`（数量）、`marked_codes`（代码清单）、`mark_rule`（阈值与口径快照）。
- 本次实跑（`--date 2026-12-08`）：16 只全部评估成功，标记 **3 只**——宝丰能源 600989（共识 44.8）/ 小商品城 600415（44.5）/ 东鹏饮料 605499（41.9）。

### 二、报告（`_uzi_report.py`）

- 横向对比主表新增「U标记」列；文末追加 U 标记口径说明与本次符合标的清单（从 `meta.marked_codes` 读取，不重算）。

### 三、Dashboard 后端（`dashboard.py`）

- `/api/uzi` 每行新增透传 `uzi_mark` / `uzi_pass` / `uzi_pass_checks`；**服务端不复算阈值，只读产物**。
- 文件头 04 段补充 U 标记口径说明（判定在评估层，本服务只透传）。

### 四、前端（`dashboard_web/index.html`）

- 主表格新增「U标记」列（19 → 20 列），行内渲染 `.umark` 徽标（`U` 高亮 / 未标记灰 `-`）。
- 「UZI 66 人评委复核」表新增「U标记」列（14 → 15 列），失败行 colspan 同步调整。
- 复核表标题行追加「U标记 N 只」（读 `meta.marked`）；个股弹层「估值财务」区追加「UZI 标记」指标。
- 新增 `uzMark()` 渲染助手与 `.umark` 样式；文件头 04 段明确「U 标记只渲染后端字段，前端禁止复算」。
- **按推荐日对齐修复**：新增 `uziFor(symbol, recDate)`，主表格与弹层改按行 `rec_date` 取 UZI 行，**禁止仅按代码匹配**。
  原因：`/api/uzi` 只覆盖 `meta.rec_date` 一期，而主表格默认「全部日期」会混排多期行，
  仅按代码匹配会把 2026-12-08 的 U 标记泄漏到 2026-11-27 的同代码行（实测 5 个 `U` 徽标 / 3 只真实标的）。
- 空表提示 colspan（19 → 20）与 `available:false` colspan（14 → 15）同步修正。

### 五、验证

- `python -m py_compile _uzi_report.py dashboard.py` → OK。
- `python -m pytest tests/ -q` → **527 passed in 39.35s**。
- `python _uzi_report.py` → 报告主表 U 列输出 3 个 `U`（600989 / 600415 / 605499）。
- 服务实测（重启后）：`/api/uzi?date=2026-12-08` → `available=True`、`marked=3`，`uzi_mark` 字段与报告一致。
- 前端实测（Playwright，`_smoke_uzi_mark.py`，验证后已删除）：主表格 20 列 / UZI 表 15 列；「全部日期」34 行中 `U` 徽标 3 个（600989 / 600415 / 605499）；
  切 2026-12-08 → 17 行 3 个 `U`；切 2026-11-27 → 17 行 0 个 `U` 且复核表提示「仅覆盖 2026-12-08」。
- 影响范围：UZI 评估层产物字段与 Dashboard 展示层；**不触碰选股阈值、闸门判定与价位方案**。

## v5.6.8 (2026-12-09) — 推荐池 UZI 复核落盘 + Dashboard `/api/uzi` 展示

### 一、UZI 适配层按日期参数化（`_uzi_local_eval.py`）

- 新增 CLI `--date` / `--codes` / `--limit`：缺省从 `recommend_pool` 取最新 `rec_date` 与当期标的清单，**不再硬编码某一期快照**；基准日 `TD` 随 `--date` 动态变化（原硬编码 `2026-11-03`）。
- 产物改为三件：`uzi_eval_{rec_date}.json`（按日归档）、`uzi_eval.json`（最新别名）、`uzi_eval_meta.json`（`rec_date` / `codes` / `n` / `evaluated` / `failed` / `generated_at`）。
- 本次实跑：2026-12-08 推荐池 16 只标的全部评估完成，失败 0。

### 二、报告脚本去除导入副作用（`_uzi_report.py`）

- 原 `from _uzi_local_eval import CODES` 改为读 `uzi_eval_meta.json['codes']`，不再在导入期拉起适配层重依赖。
- 报告标题日期改从 `meta.rec_date` 读取（原硬编码 `2026-11-03`），位次变化对比正常输出。

### 三、Dashboard 新增 `/api/uzi`（`dashboard.py`）

- 新增只读接口：读取 `data/_uzi_review/uzi_eval.json` 与 `uzi_eval_meta.json`，**不在服务端重算任何评委分数或共识**。
- 契约：产物缺失或 `date` ≠ meta `rec_date` 时返回 `available: false` + `reason`，**不返回错期数据**；单标的评估失败以 `error` 行保留，不隐藏。
- 每行透出：`uzi_fundamental_score` / `uzi_consensus` / `verdict` / `consensus_valid` / `signal_distribution` / 四派 `school_scores` / `top_bullish` / `top_bearish`（各限 3 人）/ `model_invalid` / `excluded_investors` / `dcf_intrinsic` / `target_price`；按共识分倒序。
- 新增常量 `UZI_TOP_INVESTORS = 3`（名单截断，集中管理）。

### 四、前端展示（`dashboard_web/index.html`）

- 主表格新增「UZI共识」列（19 列）；新增「UZI 66 人评委复核」表：基本面分 / 共识分 / 裁决 / 多中空分布 / 价值·技术·游资·科技四派共识 / 建模失效（含剔除票数）/ 最强多头空头。
- 弹层「估值财务」区追加 UZI 基本面、UZI 共识、UZI 裁决三项指标。
- UZI 表与主表**共用同一弹层下钻**；`available: false` 时复核表显示原因，主表 UZI 列留空。
- **口径铁律**：UZI 共识与推荐池 `score` 为两套独立体系，**只并列展示，禁止加权合并成单一总分**（页面底部已标注）。

### 五、验证

- `python -m py_compile dashboard.py _uzi_report.py _uzi_local_eval.py` → OK。
- `python -m pytest tests/ -q` → **527 passed**（同花顺外链门禁 23 项含在内）。
- 服务实测：`/api/health` → `{"ok": true}`；`/api/uzi?date=2026-12-08` → `available: true`、`rows: 16`、`rec_date: 2026-12-08`；`/api/recommendations?date=2026-12-08` → 17 条；`/` 返回 31,997 字节页面且含 `uziBody` / `/api/uzi`。
- 影响范围：Dashboard 展示层与 UZI 评估链路；**不触碰选股阈值、闸门判定与价位方案**。

## v5.6.7 (2026-12-04) — skill 全量装到全局目录：所有项目可调用

> 本轮**无业务代码改动**，只把 v5.6.6 已落地的 21 个上游仓库从项目内 `.trae/skills/` 扩到**用户级全局目录**，
> 使本机任意项目（不限 `d:\Python\StockX`）都能触发同一批 skill。

### 一、安装位置

| 层 | 绝对路径 | 内容 | 规模 |
|---|---|---|---|
| 挂接层（skill 发现路径） | `C:\Users\Administrator\.trae\skills\` | **138 个 skill**：136 个 junction + 2 个既有实体目录（`a-stock-data`、`uzi`） | 目录项 138 |
| 实体层 | `C:\Users\Administrator\.trae\external\` | 21 个上游仓库完整内容（与项目 `external/` 互为独立副本） | 23,696 文件 / 679.2 MB |

- 实体层与挂接层**同在 `C:\Users\Administrator\.trae` 下（同盘符）**，junction 无需跨盘解析；`mklink /J` 实测 `returncode 0`、`readlink` 可解析、目标内文件可读。
- 全局目录此前已有 2 个实体 skill（`a-stock-data` / `uzi`），本次未覆盖，仅新增 136 个 junction。
- 项目侧 `.trae/skills/`（161 个）保持原样，不做删减。

### 二、安装器新增能力（`course-factory/scripts/install_skills.py`）

- **`--global`**：把 `EXTERNAL` / `SKILLS` 两个常量切换到 `~/.trae/external`、`~/.trae/skills`，其余逻辑（MANIFEST / 发现 / 挂接 / 报告）完全复用。
- **种子复制（默认开启）**：全局目标缺失而项目 `external/<dir>` 已存在时，直接本地 `shutil.copytree`，**不再走网络**。本机实测 679 MB 复制 + 136 个 junction 创建总耗时约 1 分钟；要强制重新下载用 `--no-seed`。
- 全局模式下 `no_link` 条目（`hyperframes-launches`）只落盘、不挂接，报告记 `SEED ... no_link`，不计入失败。

### 三、未纳入全局的 skill（有意保留在项目内）

| skill | 原因 |
|---|---|
| `crawl4ai` / `firecrawl` | 技能卡内固化 `d:\Python\StockX\.venv\Scripts\python.exe` 与 `crwl` CLI 绝对路径，依赖本项目 venv 里已装的 `crawl4ai 0.9.6` / `firecrawl-py 4.60.0`；复制到全局后在其他项目里**指令即失效**，故不复制 |
| `course-{outline,content,narration,video}` / `archify` / `apple-diagram` 等 | 与本项目 `course-factory/` 流水线、`docs/diagrams/` 产物路径强绑定，属项目专属 |

### 四、验证

- 全局 138 个 skill 逐个校验 `SKILL.md` 存在 + front-matter 含 `name` / `description`：**138/138 通过，问题 0**（首次用截断 1,200 字符读取误报 3 个，改全文读取后归零）。
- 抽查 6 个 junction 的 `Target` 与 `SKILL.md`：`diagram-design` → `external\diagram-design\skills\diagram-design`、`impeccable` → `external\impeccable\plugin\skills\impeccable`、`ui-ux-pro-max` → `external\ui-ux-pro-max-skill\.claude\skills\ui-ux-pro-max`、`company-valuation` → `external\finance-skills\plugins\market-analysis\skills\company-valuation`、`baoyu-infographic`、`humanizer-zh` 全部 `SKILL.md=True`。
- 全局与项目同名 skill **138 个**（全局新增的 136 个 + 既有 2 个），即全局集合是项目集合的子集，无「仅全局有」的孤儿项。
- `python -m pytest tests/ -q` → **527 passed**（见 `data/logs/pytest_after_global_skills.log`）。
- 安装报告：`data/course_reports/skills_install_global_2026-12-04.txt`（清单项 21｜成功 21｜失败 0）；执行日志 `data/logs/skills_install_global_2026-12-04.log`。

### 五、代价与后续建议

- **磁盘**：C 盘可用空间 7.90 GB → 7.14 GB（实体层 679.2 MB）。项目侧 `external/` 与全局 `external/` 各存一份，如需回收可删除项目侧副本（junction 会随之失效，用 `--global --apply --keep` 之外的路径重装即可恢复）。
- **重复可见（建议项，未执行）**：同一 skill 在项目 `.trae/skills/` 与全局 `~/.trae/skills/` 各挂一次，若 IDE 的 skill 列表出现同名重复条目，可只保留全局侧、删除项目侧对应 junction（`rmdir` 摘除不伤实体）。

## v5.6.6 (2026-12-03) — 外部 skill 扩至 161 个：6 个仓库入仓（设计 / 金融 / 内容生产三线）

> 本轮**无业务代码改动**，只扩工具链：把 GitHub 上 6 个 skill 仓库装进 `external/` 并以 junction 暴露到 `.trae/skills/`，
> 后续做界面设计、A 股与美股金融分析、长文转多平台内容时可直接触发对应 skill，不必再查上游文档。

### 一、新装仓库（6 个，`install_skills.py --apply --keep`）

| 仓库 | 落地目录 | 规模 | 挂接 skill | 许可证 |
|---|---|---|---|---|
| `cathrynlavery/diagram-design` | `external/diagram-design/` | 823 文件 / 33.5 MB | 1（`diagram-design`） | MIT |
| `op7418/Humanizer-zh` | `external/humanizer-zh/` | 9 文件 | 1（`humanizer-zh`） | MIT |
| `pbakaus/impeccable` | `external/impeccable/` | 5,206 文件 / 99.2 MB | 1（`impeccable`） | Apache-2.0 |
| `nextlevelbuilder/ui-ux-pro-max-skill` | `external/ui-ux-pro-max-skill/` | 778 文件 / 23.4 MB | 7 | MIT |
| `himself65/finance-skills` | `external/finance-skills/` | 180 文件 / 0.9 MB | 25 | MIT |
| `JimLiu/baoyu-skills` | `external/baoyu-skills/` | 938 文件 / 32.7 MB | 22 | MIT |

- **合计新增 57 个 skill**（1+1+1+7+25+22），`.trae/skills/` 目录总数由 104 增至 **161**；MANIFEST 由 15 条增至 **21 条**。
- 安装报告：`data/course_reports/skills_install_2026-12-03.txt`（清单项 21｜成功 4｜失败 0）；执行日志 `data/logs/skills_install_2026-12-03.log`。

### 二、按用途分组（后续按需触发）

| 分组 | skill | 用途 |
|---|---|---|
| 设计与文案 | `diagram-design` | 54 类编辑级图表，输出自包含 HTML + 内联 SVG |
| 设计与文案 | `humanizer-zh` | 中文去 AI 味润色（空话 / 重复 / 模板化表达） |
| 设计与文案 | `impeccable` | 设计品味与质量门禁：`shape`/`critique`/`audit`/`polish`/`distill`/`harden` 等 14 条命令，按 Persuade / Operate / Read / Experience 四种表面模式给口径 |
| 设计与文案 | `ui-ux-pro-max` 及 6 子技能（`banner-design`/`brand`/`design`/`design-system`/`slides`/`ui-styling`） | 本地可检索的设计库：80 风格（51 active）、194 产品配色、74 字体配对、141 UX 规范、105 图标、25 图表类型、23 技术栈；`scripts/search.py` 可离线检索 |
| 金融分析 | 25 个（`company-valuation`/`earnings-preview`/`earnings-recap`/`estimate-analysis`/`etf-premium`/`options-payoff`/`sepa-strategy`/`stock-correlation`/`stock-liquidity`/`yfinance-data`/`fintel-data`/`finance-sentiment`/`hormuz-strait`/`hyperliquid-reader`/`tradingview-mcp`/`tradingview-reader`/`discord-reader`/`linkedin-reader`/`opencli-reader`/`telegram-reader`/`twitter-reader`/`yc-reader`/`startup-analysis`/`saas-valuation-compression`/`generative-ui`） | 估值 / 财报 / 期权盈亏 / ETF 溢价 / 相关性 / 流动性 / 数据源与社媒读取；与本项目 `a-stock-data`、`uzi` 互补 |
| 内容生产 | 22 个 `baoyu-*` | 长文配图、知识漫画、封面、信息图、小红书图卡、幻灯片、翻译、Markdown→HTML、公众号 / 微博 / X 发布、播客与 YouTube 转录总结 |

### 三、安装器能力增强（`course-factory/scripts/install_skills.py`）

- **新增 `subtree` 通道**：整仓 tarball 大到不可接受时，可只取仓库内某子目录（trees API 列文件 + 逐文件下载），并自动补取根目录 `LICENSE` / `NOTICE.md` / `README.md` 以便追溯许可证。
- **新增 CDN 回退**：逐文件下载先走 jsDelivr，未命中再回落 `raw.githubusercontent.com`。
- **新增搜索根 `plugins`**：支持 `plugins/<plugin>/skills/<skill>` 布局（`himself65/finance-skills` 即此结构），无需逐个写死路径。
- **`--keep` 复核**：MANIFEST 21 条下，17 个既有仓库全部 `SKIP`，仅 4 个新仓库实际下载，未产生重复流量。

### 四、实测踩坑（已写进脚本注释，避免重复）

- **`subtree` 逐文件下载极慢**：`pbakaus/impeccable` 的 `plugin/skills/impeccable` 子目录约 2.3 MB / 63 文件，实测即便走 CDN 仍有约 **60 s/文件**（CDN 未命中回源），预估 30 分钟以上；中途只拉到 24 个文件即放弃，**改回整仓 tarball**（99.2 MB，约 2.5 分钟完成）。故 `subtree` 能力保留，但默认只在整仓真的大到不可接受时才用。
- **整仓大小以 trees API 的 blob 汇总为准**：`pbakaus/impeccable` 此前按仓库页描述误判为约 950 MB，实际 `?recursive=1` 汇总 5,206 个 blob 共 **99.2 MB**，tarball 通道完全可接受。
- **同名 skill 冲突**：`finance-skills` 内含 `skill-creator`，与本地既有同名 skill 冲突，MANIFEST 用 `pick` 显式排除，只挂其余 25 个。

### 五、验证

- `python -m pytest tests/ -q` → **527 passed**（79.35 s，日志 `data/logs/pytest_after_skills_install.log`），确认仅新增 `external/` 与 junction，未触碰业务链路。
- 逐 skill 校验 `SKILL.md` 存在且 front-matter 含 `name` / `description`：**57/57 通过**，问题项 0。
- `ui-ux-pro-max/scripts/search.py "saas dashboard" --domain style` 实跑命中 3 条（含 `data-dense-dashboard`），确认本地 CSV 检索链路可用。
- `impeccable/SKILL.md` 抽查：14 条命令表 + 四种表面模式齐全，无需联网即可用。

## v5.6.5 (2026-12-03) — 抓取能力入仓：`crawl4ai` + `firecrawl` 安装、浏览器就绪、双技能卡固化

> 本轮**无业务代码改动**，只扩工具链：把「网页抓成 Markdown / 结构化 JSON」的两条路径装进 `.venv` 并写成技能卡，后续抓取任务不必再查文档。

### 一、依赖安装（`.venv`，Python 3.12.10）

| 包 | 版本 | 备注 |
|---|---|---|
| `crawl4ai` | 0.9.6 | 本地无头浏览器抓取；`httpx` 被连带由 0.25.2 升至 0.29.0 |
| `firecrawl-py` | 4.60.0 | 云端爬虫 API 客户端 |

- 安装日志：`data/logs/pip_scrape_install.log`（末尾确认两包安装成功）、`data/logs/pip_scrape_install.err`（仅 `vibe-trading-ai` 对 `fastmcp` / `pandas` 的两条历史约束提示，与本次无关）。
- 已写入 `requirements.txt`（`crawl4ai>=0.9.6` / `firecrawl-py>=4.60.0`），环境重建不会丢失。
- `crawl4ai-setup.exe` 已执行：Playwright Chromium + Patchright（undetected）下载完成；`crawl4ai-doctor.exe` 输出 `✅ Crawling test passed!`（fetch 3.73 s / scrape 0.20 s）。

### 二、新增技能卡（`.trae/skills/`，本地自建，非 junction）

- `.trae/skills/crawl4ai/SKILL.md`：环境事实表（解释器 / `crwl` CLI / `~/.crawl4ai` 缓存）、单页·批量（`MemoryAdaptiveDispatcher`）·`CacheMode` 五种取值·反爬与 JS 渲染参数·`fit_markdown` 清洗·`JsonCssExtractionStrategy` 的可复制代码、`crwl crawl` CLI 用法、8 条已知坑。
- `.trae/skills/firecrawl/SKILL.md`：构造参数与六个接口签名、`Document` 字段清单、**免费层实测边界**、异常分流表、与 crawl4ai 的分工表。

### 三、实测结论（写进技能卡，避免重复踩坑）

- `crawl4ai`：`result.markdown` 为 `StringCompatibleMarkdown`（str 子类），`result.fit_markdown` **已废弃并移除**，须用 `result.markdown.fit_markdown`；未配 `content_filter` 时 `fit_markdown` 为空串（非抓取失败）。
- `firecrawl`：**无 API key 时 `scrape` / `search` 可用**（实测 example.com 1.1 s、httpbin 3597 字符、docs.crawl4ai.com 18028 字符），`crawl` / `map` / `batch_scrape` 抛 `UnauthorizedError`（"not supported by the keyless free tier"）。

### 四、验证

- `python -m pytest tests/ -q` → **527 passed**（84.34 s），确认 `httpx` 升级未破坏既有链路（日志 `data/logs/pytest_after_scrape_libs.log`）。
- `crawl4ai-doctor` 通过；`crwl crawl https://example.com -o md` 输出正常 Markdown。
- 临时探针 `_smoke_crawl4ai.py` / `_smoke_firecrawl.py`：按用户要求**保留在仓库根**（未按 PRM 10-30 清理），已在 architecture.md 第 7 章登记为调试探针。

## v5.6.4 (2026-12-02) — 图表嵌入能力固化：`apple-diagram` 技能卡扩至八种写法 + 新增 `embed-snippet.mjs`

> 本轮**无业务代码改动**，只改工具链与文档：把「archify 产出的 HTML/SVG 怎么嵌进 Markdown、怎么调大小、怎么保留交互」全部实测并固化。

### 一、`apple-diagram` 技能卡第六节重写

- 从「四种写法」扩为 **八种**：SVG 固定宽 / SVG 响应式 / 静态图+HTML 交互入口 / iframe 纯图（`?embed=1`）/ iframe 全功能（工具栏·缩放·换主题·导出）/ `<object>` / PNG 兜底 / Obsidian `![[x.svg|660]]`。
- 新增**选型表**（兼容性从高到低）与**兼容性矩阵**（GitHub·GitLab·VSCode·Typora·Obsidian·Notion·Word 逐项标注「实测 / 未实测」，未实测格子明确标注不当作结论）。
- 新增 iframe 精确高度公式 `height = round((width-16) * viewBox高 / viewBox宽 + 16)`，并用 3 张图 × 3 种宽度（470/660/900）**9 组实测验证，公式值与 `documentElement.scrollHeight` 偏差 0px**。
- 记入反例：`?embed=1` 下容器有 16px 横向内边距且 `body` 为 `overflow:hidden`，用 CSS `aspect-ratio` 会按 `16×(高/宽−1)` 产生偏差——竖长图多出空白、横宽图裁掉底部，故不推荐。

### 二、新增脚本

- `.trae/skills/apple-diagram/bin/embed-snippet.mjs`：读 SVG `viewBox`，一次性打印 5 段可直接粘贴的片段（含算好高度的 iframe），避免手算。

### 三、文档落地

- `D:\Backup\Documents\03-三层派发总纲.md`：三张图的点击链接由 `<slug>.svg` 改为 `<slug>.html`——内联仍是 SVG（保底），点开即进 archify 交互版（缩放/平移/换主题/按 `E` 导出）。

### 四、验证

- `python -m pytest tests/ -q` → **527 passed**（66.31 s）。
- `embed-snippet.mjs` 对 3 张成品 SVG 实跑，输出高度与实测值一致（2145 / 2113 / 1738）。
- 临时探针（`_probe_embed_height.mjs`、`.archify/`）已按 PRM 10-30 清理。

## v5.6.3 (2026-11-30) — 数据推进至 2026-11-27 + `securities.list_date` 回填 + `financials` 宽表全量派生

> 本轮**无业务代码改动**，是「数据同步 + 结构性回填 + 选股重跑」轮次。核心日频表推进到
> **2026-11-27**（周五收盘），并修复了两个与行情无关、但会让下游筛选器恒空的数据缺口。
> 收尾自检结论落在 `data/llm_reports/sync_update_2026-11-30.txt`。

### 一、数据推进结果（DuckDB 实测）

| 表 | 本轮前 | 本轮后 | 说明 |
|---|---|---|---|
| `bars_1d` | 11-19 | **11-27** | 7,133,178 行；11-17~11-27 每个交易日 **5,210~5,218** 只，amount / turnover_rate / pct_chg **逐日 100% 填充** |
| `valuation` | 11-19 | **11-27** | 7,802,346 行；11-17~11-26 各日 circ_mv / amplitude / turnover_rate 覆盖率 **99%+**，11-27 为 5,176/5,226 |
| `capital_flow` | 11-19 | **11-27** | 133,218 行（新浪源，5,579 只扫、失败 0） |
| `fund_flow_daily` | 11-19 | **11-27** | 134,592 行 |
| `etf_share_flow` | 11-19 | **11-27** | 11,451 行（深交所 2,040 条；上交所接口仍异常，属已知遗留） |
| `cb_bond_daily` | 11-19 | **11-30** | 620 行（11-30 快照 310 条） |
| `peg_valuation` | 11-19 | **11-30** | 31,238 行；有效 PEG 2,173 只、PEG<1 共 1,310 只 |
| `financials` | **0 行** | 45,083 行 / 5,577 只 | `scripts/build_financials_wide.py --apply` 全量派生；覆盖至 2026-09-30，`flow_basis` = TTM 27,652 / YTD 17,431 |
| `financials_raw` | 09-30 | 09-30 | 5,329,753 行，本轮未变 |

`sync_to_v3.py` 本轮增量：valuation +9,877、etf_share_flow +4,531、PEG 2,316 行、推荐 203 行，耗时 157.4 s。

### 二、两个结构性缺口修复

1. **`securities.list_date` 全表 NULL（5,715 行）** → 执行 `scripts/backfill_list_date.py --apply`，
   用 `data/ipo_list.json`（baostock 缓存）回填沪深 **5,226 只**，回填后沪深空值 **0**；
   北交所/三板 489 行按脚本口径不补。此前 `read_securities(as_of=...)` 因
   `list_date <= as_of` 恒不成立而返回空集，8 个哲学家筛选器全部空池；回填后
   `three_logic_screen.base_universe()` 在 2026-11-27 由 **0 只** 恢复到 **1,257 只**。
2. **`financials` 宽表 0 行** → 全量派生 45,083 行，3 条因宽表为空而失败的回归测试随之恢复；
   盈利维度（ROE/净利率/毛利）不再恒为 0。

### 三、缺口补齐过程（按「规避限速」处置）

- 腾讯日 K（`sync_kline_tx.py`）残留缺口：11-23~26 共 766 只标的缺失 → 腾讯源恢复后
  以 4 线程 + 每请求 0.25 s 节流补齐，**475 只补入 1,900 行 / 12 只无缺口 / 0 失败**；
  成交量按「手→股」×100 归一，合并后按前收盘重算 `pct_chg`，原子写（`.tmp` + `os.replace`）。
- 11-18 历史性空洞（CSV 5,214 行 / DB 3,945 行）→ 离线从 CSV 全量 upsert 修补，不依赖外部接口。
- 东财 `push2his` 在约 300 次请求后触发 IP 级限流（返回空）→ 立即停手不重试；
  东财 `datacenter` 短暂挂起约 40 min 后恢复，估值增量与历史日（11-18/23/24/25/26，
  共 26,100 行）随后补齐。
- 估值定向 upsert 只写 6 列曾把 `circ_mv/turnover_rate/pct_chg/amplitude` 刷空 →
  用 `bars_1d` 反推（`circ_mv = close*volume/(turnover_rate/100)/1e8`、
  `amplitude = (high-low)/前收*100`）整行 11 列回写 **41,711 行**（11-17~26），只填空值、保留已有 tx 值。

### 四、双库一致性与回归

- `sync_sqlite_mirror.py --since 2026-11-17` 补齐 **13.5 万行**；`--report-only` 复核
  **17 张表全部 OK**（行数 + 最新日期双匹配），不一致表：无。
- `pytest tests/ -q`：**525 passed / 2 skipped / 0 failed**（37.7 s）。
  `test_real_screen_invariants` 恢复通过——此前失败是因为 `base_universe()` 为空，
  根因即第二节的 `list_date` 全 NULL。

### 五、选股结果（基准日 2026-11-27）

`stock_recommend_v2.py` 重跑（隐含 ROE 3,817 只，缓存已过期自动回退，不依赖单一接口）：
产出 `data/stock_recommend_v2.csv` **3,250 条** + `data/stock_recommend_v2_report.txt`。
沪深300 收 3,584.6 < 20 日线 3,654.7，近 20 日 **−4.0%** → `regime_ok=False`，
短线逻辑按设计停手（不是数据缺陷）。

### 六、已知缺口（本轮未动，需另行授权）

| 表 | 最新 | 原因 |
|---|---|---|
| `financials` 2026Q3 | 2026-09-30 仅 **830 只** | 源层 `financials_raw` 同日也只有 830 只（95,097 行），Q3 披露期已于 10-31 截止，应有 ~5,226 只 → **缺约 4,396 只**，需重跑财报同步 |
| `bars_1w` | 2026-10-30 | 源层 `a_weekly_kline/*.csv` 停在 **2026-10-16**（legacy 目录，不在 `sync_all.STEPS`，无活跃更新器）；表覆盖 **4,754 只** vs 沪深在册 5,226（**缺 472 只标的**），落后日线 4 周。代码内暂无消费方（`v3_reader.load_weekly_kline` 未被调用） |
| `margin` | 2026-11-18 | 交易所 T+1 发布节奏；11-19 起尚未入库 |
| `hsgt_flow` / `block_trade` | 11-17 | 不在 `sync_all.STEPS`，需 `scripts/_repair_aux_tables.py` 全量重拉（block_trade 约 68 万行） |
| `holder_number` | 11-16 | 同上，发布节奏 T+1 |
| `hot_stocks` | 11-19 | 需 `scripts/_sync_hot_stocks.py --days N` 单独补 |
| `profit_forecast` | 10-29 | 卖方预期，非日频 |

### 七、临时文件

本轮 `data/tmp/` 下探针/补数/校验脚本与日志（11-29~11-30 生成）**经用户确认暂不清理**，
保留待复核；`data/tmp/` 另有 2026-11-12~11-20 的历史残留日志（建议项，未动）。

## v5.6.2 (2026-11-19) — 数据推进至 2026-11-19 + 当日推荐池（A×3 / B×6 / C 停手）

> 本轮**无代码改动**，是数据同步 + 选股运行轮次。核心表全部推进到 **2026-11-19**（收盘），
> `recommend_pool` 新增 9 行，交付看板落到 `data/llm_reports/three_logic_board_2026-11-19.md`。

### 一、数据推进结果（DuckDB 实测）

| 表 | 本轮前 | 本轮后 | 说明 |
|---|---|---|---|
| `bars_1d` | 11-17 | **11-19** | 7,101,393 行；11-18/11-19 各 **5,214** 只，amount/turnover **100% 填充** |
| `valuation` | 11-17 | **11-19** | 估值增量写入 5,220 只 |
| `fund_flow_daily` | 11-17 | **11-19** | 新浪源，5,577 只扫 |
| `capital_flow` | 11-17 | **11-19** | |
| `cb_bond_daily` | 11-17 | **11-19** | |
| `hot_stocks` | 11-17 | **11-19** | 本轮单独补，26 条 |
| `lhb_detail` | 11-17 | **11-19** | 本轮单独补，90 行 / 79 只 |
| `recommend_pool` | 11-17 | **11-19** | 9 行 |
| `margin` | 11-17 | **11-18** | SH 2,019 + SZ 2,119；**11-19 源端返回 0 行**（交易所 T+1 未发布） |
| `hsgt_flow` / `block_trade` | 11-17 | 11-17 | 不在 `sync_all` STEPS 内，需 `_repair_aux_tables.py` 全量重拉（68 万行），本轮未动 |
| `holder_number` / `etf_share_flow` | 11-16 | 11-16 | 源端 T+1 / 发布节奏 |
| `financials` / `profit_forecast` | 2026-09-30 / 10-29 | 同 | 三季报与卖方预期，非日频 |

`sync_all.py --date 2026-11-19 --with-recommend` 实测 **12 步全成功 / 12 总计**，耗时 **1,277 s（21.3 min）**。

### 二、过程中暴露的一个真实缺陷：GBK 控制台下崩溃

**现象**：首次运行时 `sync_kline_tx.py` 在 K 线**已抓取提交完成**之后抛出
`UnicodeEncodeError: 'gbk' codec can't encode character '\u26a0'`，退出码 1；
`sync_all.py` 随后在打印失败提示时**同样崩在 `\u2717`**（连"流水线停止"这行日志都没输出）。

**影响**：崩溃点在「打印缺口告警」，不在数据逻辑，因此
**数据已经写了一半、但流水线看起来是失败的** —— 且因为 fail-closed 设计，
后续 9 个步骤（估值/资金流/补齐/转库/选股）全部未执行。
本轮首次运行后 `bars_1d` 只有 11-19 的 **4,307** 只（漏 908 只）、
`valuation` 停在 11-17，即由此造成。

**处置**：运行时显式设置 `PYTHONIOENCODING=utf-8` 与 `PYTHONUTF8=1` 后重跑，
K 线缺口从 908 只降到 **1 只**（600567，疑似停牌），amount/turnover 100% 填充。

**建议项（未实施，按 PRM「不主动扩大改动范围」）**：
`sync_kline_tx.py` 第 880 行与 `sync_all.py` 第 240 行的 emoji 应改为 ASCII 标记
（如 `[WARN]` / `[FAIL]`），或在这两个脚本入口处 `sys.stdout.reconfigure(encoding='utf-8')`。
当前依赖「调用方记得设环境变量」，在新机器/计划任务里极易复现。

### 三、当日推荐（三条逻辑，基准日 2026-11-19）

**市场环境**：沪深300 收 3,585 < 20 日线 3,655，近 20 日 **−4.0%** → 跌破，短线暂停。
全市场特征 4,589 只 → 公共门槛后 1,220 只。

| 逻辑 | 命中 | 标的（按得分） |
|---|---|---|
| **A 深度价值** | 3 | 青岛啤酒（63.9）、南方传媒（61.3）、华润三九（60.4） |
| **B 质量成长** | 6 | 东鹏饮料（74.2）、吉比特（73.6）、兴齐眼药（70.8）、科沃斯（68.3）、焦点科技（66.9）、小商品城（65.9） |
| **C 短线突破** | **0** | 沪深300 跌破 20 日线，大盘闸门未过 → **当日停手，不凑数** |

**关键判读**：A 组 3 只中只有**青岛啤酒**现价仍在入场区内（上沿距现价 +1.0%）；
**南方传媒 −8.8%、华润三九 −2.9%** 的现价已高于建议入场区，按现价买属追高。
B 组 6 只现价全部落在入场区内（一律 +1.0%），是当日可直接建仓的集合。

**落库**：`python -m stockx.recommend_pool --date 2026-11-19 --apply --top 8` → 9 行。
**交付**：`data/llm_reports/three_logic_board_2026-11-19.md`（市场环境 / 逐只入选理由 / 退出条件 / 风控总则 / 口径与免责）。

### 四、验证

| 项 | 结果 |
|---|---|
| K 线缺口 | 11-18、11-19 均为 5,214 只（缺口 0 / 1） |
| 字段填充 | 11-19 `amount` / `turnover_rate` 非空 **5,214 / 5,214** |
| `recommend_pool` | 11-19 = 9 行（A 3 / B 6） |
| Dashboard 可见性 | `dashboard.dates()` 首行 2026-11-19 rows=9；`recommendations(date='2026-11-19')` 返回 9 行；`stock_detail('600600')` price=54.07 / K 线 5 行 / 外链 marketId=17 正确 |

> 本轮探针脚本（`data/tmp/_status.py` / `_diag_kline.py` / `_run_sync.py` / `_check_pool.py` / `_verify_dash.py`）
> 按 PRM 10-30 收尾即删。
## v5.6.1 (2026-11-19) — 新增 Dashboard 独立迁移包 `data/exports/stockx-dashboard-2026-11-19.zip`

> 本轮**不改动任何业务代码**：主仓 `dashboard.py` / `stockx/` 零改动，
> 仅新增一个自包含交付包（4.3 MB，压缩后 0.22 MB）用于在另一台机器上二次开发。

### 一、包内容与裁剪依据

从主仓裁出**真正被 `dashboard.py` 依赖**的最小闭包，路径与主仓逐一对齐（回迁即覆盖同名文件）：

| 纳入 | 说明 |
|---|---|
| `dashboard.py` + `dashboard_web/index.html` | 后端 519 行 / 前端 30 KB 单文件，**原样未改** |
| `stockx/{__init__,contracts,registries,db,units}.py` | 导入链必需（`import stockx.db` 会触发包入口） |
| `stockx/m1_data/{schemas,views}.py` | DDL 单一真相源 + 6 个兼容视图定义 |
| `tools/make_demo_db.py` | **新增**：从 `TableSchema` 生成 DDL + 确定性样本数据 |
| `tools/selfcheck.py` | **新增**：进程内起 HTTP 服务，9 项接口/数据断言 |
| `docs/{API_CONTRACT,SCHEMA,dashboard_rebuild_guide}.md` | 接口契约 + 表结构 + 上游重建手册 |
| `tests/test_dashboard_ths_link.py` + `conftest.py` | 23 项同花顺外链门禁，独立可跑 |
| `data/db/stockx.duckdb` | 演示库 3.85 MB（8 只 × 300 交易日 + 2 轮推荐池） |

**刻意排除**：数据同步（`sync_*.py`）、选股算法（`stock_recommend_v2.py` 等）、
写入栈（`storage/duckdb.py`、`migrate.py`）、LLM 分析、企微推送、SQLite 镜像。
这些不是遗漏 —— 迁移包只承担「读与展示」，数据来源由目标环境自行决定。

### 二、两个关键工程决策

1. **移除 `stockx/m1_data/__init__.py`**：该文件 `from .storage.duckdb import DuckDBStorage`
   会连带初始化 pandas + duckdb 全套写入栈。移除后 `m1_data` 变成 **namespace 子包**（PEP 420），
   `import stockx.m1_data.schemas` / `.views` 依然可用，但不再拉入写入栈。
   **回迁时不得把此删除动作带回主仓**（其它模块依赖 `DuckDBStorage`）。
2. **演示库从 `TableSchema` 生成而非手写 DDL**：24 张表的列名/类型/主键全部由代码生成，
   永远跟随上游 `schemas.py`；估值与财务由价格**反推**（PE=价/EPS、PB=价/BPS），
   避免出现「PE 分位 5% 但股价在历史高位」这类自相矛盾的演示数据。
   固定 seed，同参数下逐字节可复现。

### 三、过程中确认的一个隐藏依赖

`dashboard.py` 的 `/api/stock/<symbol>` 除了 7 张表外，还 `LEFT JOIN stock_info`。
**`stock_info` 是视图不是表**（`stockx/m1_data/views.py` 由 `securities` 派生，
`is_st` 靠名称含 `ST` 推断）。手工建库若只 `CREATE TABLE`，该接口会 500
报 `Table with name stock_info does not exist`。已在 `README.md` 第四节与
`MIGRATION.md` 常见故障表中列为「迁移第一大坑」，并给出补建命令。

### 四、验证记录

| 项 | 命令 | 结果 |
|---|---|---|
| 演示库生成 | `python tools/make_demo_db.py --force` | 3.85 MB / `bars_1d` 2400 行 / 6 个视图就绪 |
| 包内自检 | `python tools/selfcheck.py --verbose` | **通过 9 项，失败 0 项 → PASS** |
| 包内门禁 | `pytest tests/ -q` | **23 passed in 0.78s** |
| **解压即用** | 解压到全新目录 `C:\Windows\Temp\unz\stockx-dashboard` 后重跑 selfcheck | **9/9 PASS**（证明包自包含、无隐式依赖主仓） |

自检覆盖：模块加载 / 库文件存在 / 六张核心表非空 / `stock_info` 视图 /
`/api/health` `/api/dates` `/api/recommendations` `/api/stock/<symbol>` 四接口 200 +
字段齐全 / `ths_url` 沪 17 深 33 北交所个股页三路分流 / 非法代码返回 400。

**文档**：包内 `START_HERE.md`（5 分钟上手）、`README.md`（工作逻辑 / 数据依赖 /
六个关键口径 / 二次开发指引 / 回迁方式）、`MIGRATION.md`（迁移清单 + 7 项验收 + 故障表）、
`docs/API_CONTRACT.md`（4 接口字段与单位契约）。主仓 `docs/architecture.md` 7.4 已登记该产物。
## v5.6.0 (2026-11-19) — 新增「课程工厂」子系统（topic → 讲解视频）+ 100 个外部教学/视频 skill 落地

> 本轮**不触碰选股主链路**：无 DuckDB / CSV / `data/` 行情产物改动，`tests/test_sync_pipeline_guards.py` 62 项与全量 527 项不受影响。
> 新增的是与主链路**完全隔离**的 `course-factory/` 目录与 `.trae/skills` 下的技能层。

### 一、`course-factory/` 五段流水线

```
topic → outline.json → content/*.md → narration.json → timeline.json → scenes/*.html → *.mp4
        course-outline  course-content  course-narration  build_timeline   course-video
```

- **4 个 skill**：`.trae/skills/course-{outline,content,narration,video}/SKILL.md`（front-matter + Trigger / Instructions / Rules），每段可单独触发、单独重跑；
- **4 个场景模板**：`course-factory/templates/scene.{slide,code,terminal,diagram}.html`，全部带 `data-scene-id`、纯本地字体栈、**零网络资源**（离线可渲染）；
- **3 个脚本**：
  - `validate_timeline.py` — 5 类校验（非空 / `scene_id` 唯一 / 时长区间 / `GAP_EPS` 不重叠 / `cum` 单调一致），阈值集中为模块常量；`fixtures/bad-timeline.json` 的 6 类错误**全部命中**，退出码 0/1 语义确定。输出区分**内容跨度**（首场景 `start` → 末场景 `end`）与**总时长**（声明的 `total_sec`，含 `LEAD_IN + TAIL`）并打印两者差值 —— 这两个数此前混用同一个「总时长」标签，30.69 与 32.09 并存会被误读为数据不一致；
  - `build_timeline.py` — 逐句 TTS → 逐片 `ffprobe` 取真实时长 → 累加 `start/end/cum` 再叠 `SCENE_PAD`；
  - `review_video.py` — 漂移审核（单场景 `DRIFT_WARN/FAIL`、累计 `CUM_DRIFT_FAIL`）+ 无配音场景 WARN + 容器流信息，渲染 Markdown 报告。

**关键设计**：时间轴**只算不推**——`ffprobe` 量每段真实时长再累加，拒绝「ASR 回对齐」方案（后者每句 ±200 ms 会随句数线性累积漂移）。
`--require-audio` 在缺音频时**直接失败**而非静默降级；只有显式允许估算时才按 `SPEECH_RATE_CJK=4.5` / `LATIN=2.8` 字/秒回退，并在 `manifest.json` 标注 `estimated=true`。

### 二、`install_skills.py`：15 个上游仓库 → 100 个 skill

- 本机 `git clone` 被网络重置，改用 `codeload.github.com/.../tar.gz` + `tarfile` 解包；
- Windows 建链接需管理员权限，改用 **junction**（`mklink /J` 语义，Python 侧 `os.rmdir` 可摘除，不影响 `external/` 实体）；
- 修掉两个真实缺陷：
  1. **同名仓库互相覆盖** —— `renky1025/agent-skills` 与 `learning-commons-org/agent-skills` 同解到 `external/agent-skills`，第二个静默覆盖第一个。现改为清单显式 `dir` 优先、冲突时退化为 `owner__repo`；
  2. **skill 自动发现深度不足** —— 原实现只看仓库根 `SKILL.md` 与 `skills/*/SKILL.md`，导致 6 个仓库挂出 0 个 skill（skill 实际嵌在 `skill/…`、`.claude/skills/…`、`tools/…`，或**直接放在仓库根下一层**如 `renky1025/agent-skills/curriculum-design`）。现引入 `SEARCH_ROOTS` + 三种解析模式（`skill_paths` 精确路径 / `pick` 按名查找 / 全自动发现），并新增 `--link-only` 支持「改清单后只重挂、不重下」。
- 最终：**14 个仓库挂接成功、共 100 个 skill**；唯一 `skill=0` 的是 `heygen-com/hyperframes-launches`（`no_link: True`，它是要学的 composition 样例而非 skill）。

### 三、需要用户知道的两处「预期落空」

1. **`ffprobe` 本机不存在** → 当前 `timeline.json` 的时长**全部是字/秒估算值**，`review_video.py` 的结果是 `FAIL 0 / WARN 10`（10 场景全判「无配音」）。装上 ffmpeg 后重跑 `build_timeline.py --require-audio` + `review_video.py` 才能得到真实时长的 PASS。**在此之前的视频不算交付物**。
2. **`ai-presenter-video` 不存在于 `anthropics/skills`** —— 该仓 `skills/` 下 19 项已逐条核对，无 presenter / video / slide 类目。数字人能力改由 `101-skills/superpowers` 的 `ai-avatar-video` / `p-video-avatar` 与 `openmontageinc/openmontage` 的 `avatar-video` 覆盖，二者均已安装挂接。

### 四、落盘与验证

| 项 | 结果 |
|---|---|
| `validate_timeline.py` | 好时间轴 PASS；`bad-timeline.json` 6/6 错误类命中，`RESULT: FAIL` exit 1 |
| `build_timeline.py` | 10 场景 / 总时长 32.09s（内容跨度 30.69s + `LEAD_IN 0.60` + `TAIL 0.80`；时长全为估算，见下），`manifest.json` 已生成 |
| `review_video.py` | FAIL 0 / WARN 10（全为「无配音」），报告已落盘 |
| `install_skills.py --apply` | 15/15 仓库下载成功 → `data/course_reports/skill_install_2026-11-18.md` |
| `install_skills.py --link-only` | 14 仓库挂接，100 skill → `data/course_reports/skill_link_2026-11-18.md` |
| 点名 skill 核对 | `hyperframes-cli` / `hyperframes-registry` / `media-use` / `slideshow` ✅；`narrated-screen-tutorial` 为 `editing-videos/recipes/` 子目录（随 `editing-videos` 覆盖）✅；`ai-presenter-video` ❌ 源端不存在（见上） |

**文档**：`docs/architecture.md` 新增 7.8「课程工厂」整节（脚本职责 / 已知限制 / 外部 skill 落地区约定），7.4 补登 `data/course_reports/` 三类报告；`course-factory/README.md` 记录结构、阈值表与验证日志。
## v5.5.16 (2026-11-18) — 数据状态核验（全表推进至 2026-11-17）+ `_repair_aux_tables` 日志归档

> 本轮**无取数代码改动**：数据由 11-18 08:23–08:36 的一次 `scripts/_repair_aux_tables.py` 运行推进，
> 本条记录的是**事后核验结论**与该次运行留痕的归档处置。

### 一、数据状态核验（DuckDB 实测，15 张表）

| 表 | 最新 | 行数 | 说明 |
|---|---|---|---|
| `bars_1d` | **2026-11-17** | 7,090,965 | 较 v5.5.13 验证时的 11-16 已再推进一日 |
| `valuation` | **2026-11-17** | 7,760,575 | |
| `fund_flow_daily` | **2026-11-17** | 117,875 | |
| `capital_flow` | **2026-11-17** | 116,501 | |
| `cb_bond_daily` | **2026-11-17** | 3,740 | |
| `hot_stocks` | **2026-11-17** | 2,028 | |
| `margin` | **2026-11-17** | 193,260 | 已从 v5.5.10 记录的 11-13 补齐 |
| `lhb_detail` | **2026-11-17** | 3,274 | v5.5.11 新建的 `sync_lhb_detail.py` 在持续工作 |
| `block_trade` | **2026-11-17** | 685,558 | 与本次修复日志的 API count 完全一致 |
| `hsgt_flow` | **2026-11-17** | 2,791 | |
| `holder_number` | 2026-11-16 | 11,228 | 源端发布节奏（`report_date` 口径） |
| `etf_share_flow` | 2026-11-16 | 7,713 | 沪深交易所份额 **T+1** 发布 |
| `lockup_expiry` | 2035-10-29 | 31,805 | 未来解禁计划表，最大值是未来日期属正常 |
| `financials_raw` | 2026-09-30 | 5,896,579 | 三季报，下一期 2026-12-31 |
| `profit_forecast` | 2026-10-29 | 2,048 | 卖方预期，1~2 周更新 |

**结论**：选股主链路所需表（`bars_1d` / `valuation` / `fund_flow_daily` / `capital_flow` /
`adj_factors` / `financials` / `financials_raw` / `profit_forecast` / `lockup_expiry` / `securities`）
**全部就位至 11-17**，可直接以 11-17 为基准日重跑 `three_logic_screen.py`。
两张滞后表均属源端发布节奏，非同步失败。

### 二、`_repair_aux_tables.log` 归档处置

**发现**：`data/tmp/_repair_aux_tables.log`（2,459 字节，11-18 08:36 写入）是本轮清理扫描时唯一命中的
`data/tmp/` 下 `_` 前缀文件。核查后确认三点：

1. 它是 `scripts/_repair_aux_tables.py` 的**累积日志**（脚本第 163 行 `open(LOG_PATH, 'a')`），
   直接删除会丢失全部历史运行记录；
2. 该脚本 **05 节已自述**此为已知缺陷：「`BT_RAW_DIR` / `LOG_PATH` 落在 `data/tmp/`：
   `tmp` 目录按 PRM 10-30 属临时区」；
3. 它是 11-17 数据如何补齐的**唯一来源凭据**，删掉则无法追溯。

**处置**（同时满足 PRM 10-30 清理要求与 PRM 30-20 留痕要求）：

- **归档** → `data/llm_reports/sync_repair_2026-11-18.txt`（字节级复制，2,459 = 2,459 校验通过）；
- **删除原文件** `data/tmp/_repair_aux_tables.log`；
- **架构文档**：`docs/architecture.md` 7.3.1 该脚本条目补「运行结束后须归档并删除原日志」的工作流约束；
  7.4 新增 `data/llm_reports/sync_repair_{YYYY-MM-DD}.txt` 产物登记。

### 三、本次运行的实测明细（归档内容摘要）

```
hsgt_flow      : 库内 11-16 → 补 1 行 11-17，表内 2,791 行（新浪 sh000001，60 个交易日区间）
holder_number  : API count=5,581 → 去重 5,581，表内 11,228 行（avg_shares 非空 5,249/5,581）
lockup_expiry  : API count=31,868 → 去重 31,805 → 整表替换，31,805 行
block_trade    : API count=685,558 → 138 页 → 685,558 行（主键重复 0），SQLite 镜像 685,558 行
```

`block_trade` 的 685,558 与库内实测**完全一致**，交叉验证通过；`lockup_expiry` 去重差 63 行
（31,868 → 31,805）属同一标的同日多解禁类型的正常合并。

### 四、未做 / 说明

- **未改动 `scripts/_repair_aux_tables.py`**：其 `LOG_PATH` 落在临时区、`_save_bt_state` 非原子写
  都属该脚本 05 节已登记缺陷，按 PRM 00-30 不擅自扩大改动范围；本轮只在文档层固化「归档后删原文件」的工作流
- **未重跑选股**：数据已就位，但用户本轮只要求核验与收尾；需要时执行
  `python three_logic_screen.py --date 2026-11-17 --top 5`
- `holder_number` / `etf_share_flow` 停在 11-16 属源端 T+1 / 发布节奏，明日同步时自动补齐

## v5.5.15 (2026-11-18) — 修复 SQLite 双写补齐对 4 张表必然失败

> 现象：`sync_all.py` 第 10 步（`sync_sqlite_mirror.py`）对 `stock_snapshot` / `lockup_expiry` /
> `profit_forecast` / `holder_number` 四表报 `Binder Error: Referenced column "date" not found`，
> 四表 SQLite 镜像长期缺补且**无任何告警**（异常被 `catch_up` 内部 `except` 吞掉，工具仍打印成功、返回 0）。

### 一、根因

`stockx/sqlite_mirror.py` 的 `DATE_COLUMN_MAP` 给这四张表硬编码了 `'date'`，但它们的真实列名分别是：

| 表 | 真实日期列 | 说明 |
|---|---|---|
| `lockup_expiry` | `unlock_date` | 解禁日（未来日期，故 `MAX` 为 2035-10-29） |
| `profit_forecast` | `retrieved_date` | 抓取日 |
| `holder_number` | `report_date` | 报告期 |
| `stock_snapshot` | **无** | 最新快照语义：每行一只票、不含日期 |

`catch_up` 直接拼 `WHERE "date" >= DATE '...'`，DuckDB 找不到列即抛错，被 `except Exception` 捕获后
`continue` —— 表被静默跳过。

### 二、改了什么

- **`stockx/sqlite_mirror.py`**
  - `DATE_COLUMN_MAP` 四表改为真实列名（见上表）
  - 新增 `FULL_REPLAY_TABLES = {'stock_snapshot'}`：无日期列的全量快照表整表重放（`INSERT OR REPLACE` 幂等），`--since` 对其无效
  - 新增 `_resolve_date_col()`：**先 `DESCRIBE` 验列、再拼 SQL**；登记列不存在时显式打印告警并降级整表重放（fail-loud，不再静默）
  - `parity_report()` 返回项新增 `compare` 字段（`'date'` 比最新日期 / `'rows'` 比行数），无日期列的表不再因取不到 `MAX(date)` 而被跳过
  - `catch_up()` 同步按 `_resolve_date_col` 分流
  - `DATE_COLUMNS` 补入 `unlock_date` / `retrieved_date`，保证写入 SQLite（TEXT 列）前做 `[:10]` 截断
  - 模块头 02/03/04/05/06 六段注释同步更新（05 节标记「已修复 2026-11-18」）
- **`sync_sqlite_mirror.py`**
  - 新增 `_same(r)`：按 `compare` 字段判定一致（`rows` 比行数、`date` 比最新日期），报告与补齐后复查共用同一判据
  - `get_connection()` 改为 `get_connection(read_only=True)`：本工具只读 DuckDB、只写 SQLite，只读模式避免与写进程争抢独占锁（PRM 20-10）
- **`docs/architecture.md`**：7.3 表补登 `scripts/_repair_aux_tables.py`（四张辅助表修复）与 `scripts/_sync_hot_stocks.py`（涨停池同步）——两者此前是未登记的长期文件，违反 PRM 10-20；7.4 表补登 `data/_sync_hot_stocks.log`
- **`docs/data_pipeline.md`**：3 节新增「一致性判据按表分三类」表（有日期列 / 日期列名非 `date` / 无日期列）与「登记列名必须与真实列名一致」硬约束

### 三、验证

- `python -m py_compile stockx/sqlite_mirror.py sync_sqlite_mirror.py` → 通过（exit=0）
- `python -m py_compile stockx/sqlite_mirror.py sync_sqlite_mirror.py scripts/_repair_aux_tables.py scripts/_sync_hot_stocks.py` → 通过（exit=0，修复后复验）
- `python -m pytest tests/ -q` → **527 passed in 60.71s**（0 failed，与 v5.5.14 持平）；`block_trade` 全量重拉完成后再跑一次 → **527 passed in 53.02s**（0 failed，stderr 空）
- `python sync_sqlite_mirror.py`（全表 17 张）实测：
  - 报告：17 张全部 OK（含修复前的 4 张，`stock_snapshot` 显示 5,579/5,579 比行数）
  - 补齐：`stock_snapshot +5,579`、`profit_forecast +2,033`、`lockup_expiry +1`、`holder_number +1`（四表首次真正补齐）
  - 复查：**仍不一致: 无**
- 未做：`financials_raw` 行数差（DuckDB 5,896,579 / SQLite 5,329,753）仍存在。该表判据是 `MAX(report_date)`（两库均为 2026-09-30，故报 OK），行数差异源于 SQLite 侧历史截断，属既有缺陷（`catch_up` 只补起点之后，见 `stockx/sqlite_mirror.py` 05 节），**不在本次修复范围**。

### 四、影响范围

- 仅影响 SQLite 镜像层（`stockx_v3.db`），DuckDB 主库零改动、零重写
- 修复后第 10 步会真正写入这四表；`stock_snapshot` 每轮整表重放 5,579 行，增量耗时约 +2s
- 后续新增镜像表时：**日期列名必须与 DuckDB 真实列名一致**；无日期列的表登记到 `FULL_REPLAY_TABLES`，**禁止**再硬编 `'date'`

### 五、同日运维记录（2026-11-17 数据补齐，非代码改动）

| 动作 | 结果 |
|---|---|
| `python -m stockx.recommend_pool --date 2026-11-17 --apply` | 写入 **10 行**（`recommend_pool` 补到 2026-11-17，Dashboard 可见当日推荐） |
| `python sync_lhb_detail.py 2026-11-17 --apply` | 接口 93 行 / 75 只，库内 `lhb_detail` 3,274 行，最新 **2026-11-17** |
| `python scripts/_sync_hot_stocks.py --date 2026-11-17` | 涨停池 **36 条**，`hot_stocks` 最新 2026-11-17 |
| `python sync_margin_official.py --dates 20261116,20261117` | 11-16 SH=2,019/SZ=2,119；11-17 SH=2,019/**SZ=0**（深交所尚未发布）；`margin` 193,260 行，最新 **2026-11-17** |
| `python scripts/_repair_aux_tables.py hsgt-flow` | 补 1 行（2026-11-17），`hsgt_flow` 2,791 行 |
| `python scripts/_repair_aux_tables.py holder-number` | 抓取 5,581 行整表替换，`holder_number` 11,228 行 |
| `python scripts/_repair_aux_tables.py lockup-expiry` | 31,868 行 → 去重 31,805 行整表替换，耗时 75s |
| `python scripts/_repair_aux_tables.py block-trade` | 全量重拉（`EM_PAGE_SIZE=5000`，138 页，total_count 685,558，耗时 310s），DuckDB 685,558 行、SQLite 镜像 685,558 行，日期跨度 2000-08-29 ~ **2026-11-17**，主键重复 0；当日 2026-11-17 两库均 92 行 |
| `python sync_sqlite_mirror.py --report-only` | 17 张镜像表全量复查：**不一致表：无**（`block_trade` 685,558/685,558、`stock_snapshot` 5,579/5,579 比行数、四表日期列均对齐） |

## v5.5.14 (2026-11-17) — 新增推荐股票池 `recommend_pool` + Web Dashboard

> 需求：在 DuckDB 中落一张可追溯的推荐股票池（推荐日 / 选股逻辑 / 价位方案 / 估值质量 18 个字段），支持按日期查、按股票查，并提供 Web 界面查看推荐池与个股 K 线 / 大资金流向 / 价格预判。

### 一、改了什么

- **表结构**：`stockx/m1_data/schemas.py` 新增 `TABLE_RECOMMEND_POOL`（21 列，主键 `(symbol, rec_date, logic_code)`），登记进 `AUX_SCHEMAS`（不参与 M1 核心建表流程）；`stockx/db.py` 新增表名常量 `TABLE_RECOMMEND_POOL`
- **推荐池模块** `stockx/recommend_pool.py`：
  - `build_rows(dt, top)` —— 复用 `three_logic_screen` 的 `build_features` / `screen_a/b/c` / `price_plan_a/b/c` 生成行，**不复制任何选股阈值**；补齐 `eps`（缺失时 `收盘价/pe_ttm` 反推）、`total_shares`（`total_mv/收盘价`，亿股）、`pe_pct`（0~1 小数 ×100 转百分数）
  - `write_rows` —— `ON CONFLICT (symbol, rec_date, logic_code) DO UPDATE`，同键重跑覆盖当日结论
  - 查询 `list_dates` / `query_by_date` / `query_by_symbol` / `recent_trade_dates`
  - CLI `python -m stockx.recommend_pool [--date] [--days N] [--top N] [--apply]`，缺省 dry-run
- **Web Dashboard**：
  - `dashboard.py` —— 标准库 `http.server` 本地只读服务（**零新增依赖**），四个接口：`/api/dates`、`/api/recommendations?date=&symbol=&q=&limit=`、`/api/stock/<symbol>?days=&flow_days=`、`/api/health`；个股接口组装基础信息 / 估值财务 / K 线 / 资金流 / 技术位预判 / 推荐历史，**不重算选股判定**
  - `dashboard_web/index.html` —— 推荐池表格（日期 / 关键词 / 逻辑三维筛选）+ 个股弹层（ECharts K 线含 MA5/20/60 与支撑压力虚线、成交量副图；大资金流向柱线（主力 / 超大单 / 大单 + 累计主力）；价格预判卡片与支撑压力明细表；推荐历史表）
- **测试** `tests/test_recommend_pool.py` 12 项：表结构登记、主键三元组、18 个业务字段齐全、建表幂等、同键覆盖、同标的同日双逻辑并存、查询口径、真实库价格不变式冒烟

### 二、为什么（三条口径约束）

| 约束 | 理由 |
|---|---|
| 选股阈值与价位算法**只**在 `three_logic_screen.py` | 两处实现必然漂移；推荐池一旦自带一套阈值，Dashboard 显示与选股结论就会互相矛盾（PRM 20-40 数值集中） |
| 主键含 `logic_code` | 同一标的同一天可能同时被 A 与 B 命中，若只用 `(symbol, rec_date)` 会静默丢一条 |
| Dashboard 只读、只组装 | 展示层重算会引入第二份真相；且写库需独占连接，Web 服务长驻写入必然与同步任务冲突（PRM 20-10 只读并发） |

### 三、验证

- `python -m py_compile dashboard.py stockx/recommend_pool.py stockx/m1_data/schemas.py stockx/db.py` → 通过
- `python -m pytest tests/test_recommend_pool.py -q` → **12 passed**
- `python -m pytest tests/ -q` → **504 passed in 63.87s**（0 failed，较上版 492 增 12）
- 真实端到端（`--days 10 --top 8 --apply`）：写入 **84 行 / 8 个推荐日 / 21 只标的**（A 22 行、B 61 行、C 1 行；另 2 个交易日三逻辑均无命中，属正常空仓）
- Dashboard 接口实测：`/api/health` → `ok`；`/api/dates` → 8 条；`/api/recommendations?date=2026-11-16` → 10 行；`/api/stock/600600` → K 线 250 根、资金流 20 日、推荐历史 7 条、`pe_pct=13.93`、`total_shares=13.642` 亿股、目标1 54.18 / 目标2 64.278

### 四、影响范围与注意事项

- **新增两张永久文件**：`dashboard.py`、`dashboard_web/index.html`（已在 `docs/architecture.md` 7.6.1 登记）；`stockx/recommend_pool.py` 同表登记
- **`recommend_pool` 是应用派生表**：可由 `--days N` 重放重建，不属于不可再生数据；但它记录的是「当日结论快照」，重跑会用最新数据覆盖历史结论，**不建议随意回补历史日**
- **价格预判是技术位推演**：均线 / 近端高低点 / ATR / 主力资金四项，不含公告与跳空冲击，页面已带免责声明；目标价不构成收益承诺
- **Dashboard 无鉴权**：默认只绑 `127.0.0.1`，请勿改成 `0.0.0.0` 暴露到公网
- 文档同步：`SCHEMA.md` 新增第 26 节 + 统计行，`docs/duckdb_guide.md` 新增 4.7 应用派生表，`docs/architecture.md` 新增 7.6.1 与测试表 527 项，`docs/data_pipeline.md` 第 7 节补命令

### 五、后续修订（同版本内）

**5.1 同花顺外链北交所分支修正（前端）**

- 原实现 `b.market === 'SH' ? 17 : 33` 只区分沪深，北交所标的（`securities.market = 'BJ'`）会落到 `marketId=33` 的死链。改为：`market === 'BJ'` 或代码以 `4/8/92` 开头时走 `stockpage.10jqka.com.cn/{code}/`（按代码直达，不需要 `marketId`）；其余仍走 `stock-analysis`。
- **未采用「查北交所 marketId」方案**：公开资料无可靠取值，凭空填数字只会把死链换个形式，故改用不依赖 `marketId` 的个股页路径。

**5.2 外链映射上移后端 + 前端弹窗兜底 + 回归门禁（本次）**

- **映射唯一真相源改为后端**：`dashboard.py` 顶部新增常量区 `_THS_ANALYSIS_URL` / `_THS_STOCKPAGE_URL` / `_THS_MARKET_ID = {"SH": 17, "SZ": 33}` / `_THS_BJ_CODE_PREFIXES = ("4", "8", "92")`，新增纯函数 `ths_url(symbol, market)`（PRM 20-40：数值与模板集中在常量区）；`stock_detail()` 返回体新增 `ths_url` 字段。**理由**：本项目测试栈只有 pytest，映射放前端则只能靠 Node 或「跳过式」测试，拿不到真实门禁；上移后端后可用纯 pytest 直接断言真代码，且消掉了 HTML 里的重复口径。
- **`market` 缺失/未知的兜底统一化**：`NULL` / `''` / 未知值（如 `'XX'`）一律以代码 `6` 开头判沪市、其余判深市；北交所前缀优先于 `market` 字段，防上游把 BJ 错标成 SZ 时静默落死链。
- **前端消费后端字段 + 弹窗兜底**：`index.html` 改为 `const ths = d.ths_url`，`window.open` 返回 `null`（被浏览器拦截）时提示「请允许本页弹窗后重试」并附可手动打开的 URL；`ths_url` 为空时提示「该标的暂无同花顺外链」。前端**不再出现 `marketId=`**（由测试断言强制）。
- **新增测试** `tests/test_dashboard_ths_link.py`（23 项）：12 条分支用例参数化（沪 / 深 / 北 / 缺失 / 未知 / 空串）+ BJ 前缀优先 3 项 + URL 形态 6 项 + 前端源码断言 1 项 + 真实库 `stock_detail()` 同源校验 1 项。
- **验证**：`python -m py_compile dashboard.py tests/test_dashboard_ths_link.py` → OK；`python -m pytest tests/test_dashboard_ths_link.py -q` → **23 passed in 0.75s**（无 skip，真实库用例已执行）；重启后端后 `/api/stock/600600` 返回 `ths_url=https://search.10jqka.com.cn/stock-analysis?stockCode=600600&marketId=17`、`market=SH`；全量 `python -m pytest tests/ -q` → **527 passed**（504 + 23）。
- **行为变化提示**：前端现在依赖后端返回的 `ths_url`，**改完 `dashboard.py` 必须重启服务**（HTML 每次请求读盘、Python 代码不是）。

**5.3 代码注释补全 + 参数文档注册（本次）**

- **`dashboard.py` 模块头 03 段补全参数说明**：`--host`（默认 `127.0.0.1`，**禁止** `0.0.0.0`，服务无鉴权）/ `--port`（默认 `8765`，占用时换端口，前端同源无需改）；四个接口逐个补查询参数与默认值（`limit=500`、`days=250`、`flow_days=60`），并说明 `<symbol>` 非 6 位数字直接 400。
- **`dashboard.py` 05/06 段改写**：05 段补「改本文件必须重启进程，改 HTML 刷新即可」；06 段原写的「在 `API_ROUTES` 注册」与实现不符（实际是 `Handler.do_GET` 的 `path` 分支），已改正，并补「新增 CLI 参数 → 同步 `argparse` 与文档」「改映射只动 `_THS_*` 常量区，门禁为 `test_dashboard_ths_link.py`」。
- **数值默认值集中到常量区**（PRM 20-40）：新增 `API_LIMIT_DEFAULT = 500`、`API_KLINE_DAYS_DEFAULT = 250`、`API_FLOW_DAYS_DEFAULT = 60`，替换 `do_GET` 里散落的 `["500"]` / `["250"]` / `["60"]` 字面量。
- **`argparse` 补 `help` / `epilog`**：`--host` / `--port` 的 help 直接写明默认值与「禁止 0.0.0.0」，`python dashboard.py --help` 即可自解释。
- **口径修正（重要）**：原 04 段写「`fund_flow_daily.main_amount` 接口输出统一换算为亿元」与实现不符——`/api/stock` 的 `fund_flow` 数组是**原样透出元**，由前端 `renderFlow` 除 `1e8` 显示；只有 `forecast.fund.main_5d_yi` / `main_20d_yi` 在后端已是亿元。已改为如实描述并标注「两处口径不同，勿混用」。
- **`dashboard_web/index.html` 补文件头注释块**（01~06 六段：模块定位 / 数据来源 / 交互结构 / 关键口径 / 限制 / 维护指引），关键函数补单行注释：`state` / `charts` 生命周期、`maArray` 不足样本返回 `'-'` 不插值、`renderDetail` 的外链来源与拦截兜底、`renderKline` / `renderFlow` / `renderForecast` / `renderHistory` / `switchPane`（隐藏 pane 必须 resize）。同时修正文件头里「资金流后端已换算」的错误说法。
- **文档注册**：`docs/architecture.md` 新增 **7.6.2 Dashboard 运行方式与参数**（启动命令、CLI 参数表、HTTP 接口参数表、四条运行约束）；`docs/data_pipeline.md` 7.1 补 `--host` 写法、参数说明与指向 7.6.2 的链接。
- **验证**：`python -m py_compile dashboard.py` → OK；`python -m pytest tests/test_dashboard_ths_link.py -q` → 23 passed；全量 `python -m pytest tests/ -q` → 527 passed；重启后端后 `/api/health` 返回 `{"ok": true}`、`GET /` 页面 25490 字节且含 `d.ths_url`、不含 `marketId=`。

**5.4 新增 `docs/dashboard_rebuild_guide.md`（Dashboard 复刻手册，DBG-1.0）（本次）**

- **新增永久文件** `docs/dashboard_rebuild_guide.md`：把本日全部改动（映射上移后端、接口顶层透出 `ths_url`、前端弹窗兜底、API 默认值集中、模块头六段注释、23 项回归门禁、文档登记）汇总优化为一篇**可直接投喂给其他模型复刻同样功能**的手册。十章结构 —— 00 结论先行（功能表 F-1~F-6 + 五件套 + 三条铁律）/ 10 需求与验收口径 / 20 环境与文件清单 / 30 后端实现（常量区、纯函数与判定矩阵、接口字段、`do_GET` 路由、CLI 与参数表、六段注释）/ 40 前端实现（文件头、状态、外链按钮三态、其余渲染函数）/ 50 测试实现（五组 23 项，含完整测试文件骨架）/ 60 **全部实测输出**（门禁、全量回归、页面与接口逐键解读、常量与收尾）/ 70 文档留痕与登记 / 80 故障隔离表（9 条症状）/ 90 迁移模板 / 95 限制与边界 / 99 修订记录。
- **取代并删除 `docs/ths_link_spec.md`**：该文件为 5.4 前一版（THS-LINK-1.0，仅覆盖外链映射）。为避免两篇重叠文档同时维护，其内容已并入本手册 00 / 30 / 40 / 50 / 80 / 90 各章，原文件已删除；`docs/architecture.md` 7.1 登记行与 7.6.2 交叉引用同步改为本手册。**理由**：用户要求「汇总成一篇」，两篇并存会形成第二真相源。
- **与 PRM 20-40 的处理（部分偏离，已标注）**：正文与判定矩阵**不复写** `_THS_MARKET_ID` 等取值，改为「优先级 + 条件 + 输出形态」描述并给核验命令 `python -c "import dashboard as d; print(d._THS_MARKET_ID, d._THS_BJ_CODE_PREFIXES)"`；仅 30-10 常量区代码块保留取值，性质等同「可照抄的实现代码」（与测试 `CASES` 表同类），非调参用数值副本。偏离范围限定为「一个代码块 + 一条核验命令」，已在手册 DBG-95-40 条目内说明理由。
- **验证**：纯文档改动，未触及 `.py` / `.html`；核验命令实测输出 `{'SH': 17, 'SZ': 33} ('4', '8', '92')`；登记后 `docs/architecture.md` 7.1 表内本手册有且仅有一行，全库已无 `ths_link_spec` 残留引用（除本 CHANGELOG 历史条目）。

## v5.5.13 (2026-11-17) — `sync_kline_tx.py` 改为「暂存 → 提交」三层写入，起点以 DuckDB 为准

> 需求：追加 CSV 先落**日期+时间命名**的临时文件；数据确认完整后**一次性**追加到永久 CSV 并同步 DuckDB，然后删除临时文件；每次下载**以 DuckDB 信息判断起点**；意外中断留下临时文件，下次**先查临时文件、接着其进度续跑**；多个临时文件在落盘后**一并删除**。

### 一、改了什么

- **新增常量**：`PENDING_DIR = data/pending_kline`、`FNAMES`（把原先散在 `append_csv` 里的列名提为模块级，CSV 与 DuckDB 共用）
- **新增 pending 暂存层**（5 个函数）：
  - `_pending_paths(code)` —— 列出该 code 全部 pending，按**文件名时间戳**升序（不用 mtime：文件被复制/恢复时 mtime 会变）
  - `_read_pending_rows(path)` —— 读一个 pending，**坏行/半行/日期格式错一律丢弃**，不抛异常
  - `_merge_pending(code)` —— 合并全部 pending：按日期去重、升序；**同一日期以较新文件为准**
  - `_write_pending(code, rows)` —— 落 `{code}_{YYYYmmdd_HHMMSS}.pending.csv`，同样走 `.tmp` + `fsync` + `os.replace`
  - `_cleanup_pending(paths)` —— 提交成功后删除，返回删除数；缺失文件不抛错
- **新增提交层**（3 个函数）：
  - `_upsert_bars_db(code, rows)` —— **`ON CONFLICT (symbol,date) DO UPDATE`**，`amount`/`turnover_rate` 用 `COALESCE(bars_1d.x, excluded.x)` 只补不清；`_COMMIT_LOCK` 串行化 DuckDB 写
  - `commit_pending(code, rows, paths)` —— **CSV（去重后）→ DuckDB（全量）→ 删 pending** 三步定序
  - `get_db_last_dates(codes)` —— 一次 `GROUP BY` 批量取起点（5,300 只逐只查要 5,300 次往返）
- **重写 `process_one(code, db_last)`**：起点 = `MAX(db_last, pending末行, CSV末行兜底)`；拉到的行先写 pending，再合并全量一次性提交；新增 `pending` 状态（已暂存未提交）
- **`main` 改造**：启动时 `get_db_last_dates(codes)` 一次取全市场起点；统计并打印 `PENDING LEFT` 收尾核对
- **抽出 `_bars_to_rows(new_bars, prev_close)`**，供 `append_csv` 与 `process_one` 共用（原逻辑内联在 `append_csv`）

### 二、为什么（三条不变量）

| 不变量 | 后果（若不遵守） |
|---|---|
| DuckDB 只能用 `ON CONFLICT DO UPDATE` + `COALESCE` | `INSERT OR REPLACE` 是「删行再插」，会把 `sync_kline_qt.py` / `repair_bars_gap` 补的 `amount` / `turnover_rate` **整列刷空** —— 与 `sync_to_v3` 的估值补列坑同源 |
| 提交顺序必须 **CSV 先、DB 后** | 若先写 DB 再崩在写 CSV 之前，DB 有数据而 CSV 没有，且起点只看 DB → **CSV 永远补不回来**；反之 DB 失败可重跑 `sync_to_v3` |
| pending **只在两边都写成功后**才删 | 提前删 = 丢弃「已下载但未落盘」的数据，中断后必须重新拉取 |

### 三、发现并修掉的一个衍生缺陷

**CSV 重复追加**：若崩在「DB 已写、pending 未删」之间，下次运行 `pend_last >= LATEST_DATE` 会**再提交一次**，把同一日期重复追加进永久 CSV（CSV 无主键，重复行不会被自动去重）。
→ `commit_pending` 增加过滤：**CSV 只追加 `date > 永久CSV末行` 的行**；DB 仍按全量写（UPSERT 天然幂等，且能补齐缺列）。回归用例 `test_commit_is_idempotent_on_rerun` 断言二次提交后 CSV 恰好 3 行（表头+2）。

### 四、验证

- **单测**：`tests/test_sync_pipeline_guards.py` **44 → 62 项**（新增 18）：
  - `TestKlineTxPendingInvariants` 7 项（源码不变量）
  - `TestKlineTxPendingBehavior` 8 项（pending 层真实行为，`ast` 提取 + 注入临时 `PENDING_DIR`）
  - `TestKlineTxCommitIntegration` 3 项（临时 DuckDB + `monkeypatch` 连接；**核心是 `amount` 不被刷 NULL**）
- **全量回归**：`python -m pytest tests/ -q` → **492 passed in 36.33s**（0 failed）
- **真实端到端**（基准日 2026-11-16，`--workers 12`）：
  ```
  DONE: ok=0 fail=8 skip_already=5214 skip_no_data=4 pending=0 updated_rows=0 4s
  PENDING LEFT: 0（全部已提交并清理）
  ```
  **`skip_already=5214` 是改造生效的直接证据**：DB 已到 11-16，全市场仅 12 只异常（8 只长期停牌 + 4 只 CDN 缺口），耗时 **4 秒**；改造前按 CSV 末行判定会让 147 只停牌股反复重试。`fail=8` 的 `last=` 均为 11-09/11-10/11-13，属停牌股正常跳过。

### 五、影响范围与注意事项

- **`data/pending_kline/` 不是垃圾目录**：断点续传的唯一凭据，PRM 10-30 的临时文件清理规则**不适用**；残留说明该 code 本轮失败/中断，查日志 `PENDING LEFT` 行
- **pending 只对本脚本可见**：`sync_kline_qt.py` / `sync_to_v3` 不读 pending；若在 pending 未提交时跑 `sync_to_v3`，DB 会缺这部分（下轮提交后补齐）
- **提交非事务**：CSV 与 DuckDB 是两次独立写入，中间崩溃靠「重跑幂等」而非原子事务
- **同一秒内两次 `_write_pending` 会覆盖**：生产中同一 code 一轮只写一次，且后写内容必然包含前写（起点递增），语义安全；已在脚本 05 节记录
- 文档同步：`docs/data_pipeline.md` 第 2 节新增「三层写入」说明块、脚本表补 pending 目录；`docs/architecture.md` 7.3.1 与 7.4 登记 `data/pending_kline/`、测试表 44→62、总数 474→492
- **事后修正（2026-11-18）**：`STEPS` 在后续版本插入 `repair_bars_gap.py`（第 7 步）与 `估值补列`（第 9 步），实际已达 **12 步**，但 `docs/data_pipeline.md` 脚本表、`docs/architecture.md` 7.3.1 的 `sync_all.py` 行、`sync_all.py` 05 节仍写「10 步 / 11 步」。已全部改为 12 步，并补全 `sync_all.py` 行内的完整步骤链，与实际 `len(STEPS) == 12` 一致。

## v5.5.12 (2026-11-16) — `sync_kline_tx.py` CSV 追加改为原子写（`.tmp` + `os.replace`）

> 修复清单第 8 项（v5.5.11 遗留的建议项）：既有缺陷，非本轮引入。

### 一、改了什么

- **新增 `_serialize_rows(rows, fnames) -> bytes`**：用 `csv.DictWriter` 写进 `StringIO` 后编码为 UTF-8 字节（不含表头；行尾 `\r\n` 与存量追加行一致）
- **新增 `_atomic_append_csv(csv_path, rows, fnames) -> int`**：
  1. **原文按字节拼接**（`read_bytes`）——不解码不重编码，BOM 与浮点格式零漂移；
  2. **半行自愈**：原文不以换行结尾（上次崩在中途）时，定位最后一个 `\n` 并丢弃其后的残片，该日由下次增量重抓；
  3. **`flush()` + `os.fsync()` 后 `os.replace(tmp, csv_path)`** —— 同分区原子替换，任何时刻文件要么是旧内容、要么是完整新内容；
  4. **异常只污染 `.tmp`**，`finally` 清理残留，原文件保持完整
- **`append_csv` 改为调用它**（原 `open(csv_path, "a")` 直写与 `open(csv_path, "w")` 建文件的两条分支合并为一条）
- `import` 补 `io`

### 二、为什么必须修

原实现 `open(path, 'a')` 直写，进程被中断（Ctrl-C / 线程池超时 / 断电）会在文件尾留下**半行**。后果有两条，都不可逆：

1. `get_csv_last_date_fast` 的正则匹配不到日期 → 返回 `""` → 该股被当成「CSV 为空」而**重新拉 500 根历史**，把 5,000+ 行覆盖成 2 年；
2. 半行被 `sync_to_v3` 解析成缺列记录写入 `bars_1d`。

### 三、顺带查明的两个存量事实（已写入脚本 04 节，勿"修复"）

- **CSV 行尾是混合的**：历史导入（baostock / 通达信）写 `\n`，本脚本追加写 `\r\n`。`csv.reader` 与 `get_csv_last_date_fast` 对两者都兼容。**不要**为统一行尾去整文件重写 —— 那会连带改动浮点格式与 BOM，且 5,300 个文件的重写窗口足以让 `sync_to_v3` 读到半截文件
- **当前 CSV 层是干净的**：抽检 1,200 个文件，中途多余 BOM **0** 个、末尾缺换行 **0** 个、末行字段数≠13 **0** 个。即该缺陷此前**尚未造成数据损坏**，属纯预防性修复

### 四、代价与取舍

每次追加需读 + 写整个 CSV（单只 150~200 KB，5,300 只合计约 0.9 GB 读写，SSD 约 1~2 秒）。这是「中断不毁数据」的必要成本，**不得为提速改回 `open('a')`** —— 该约束由源码断言直接拦截。

### 五、回归门禁（PRM 30-10）

- `tests/test_sync_pipeline_guards.py` **36 → 44 项**，新增 `TestKlineTxAtomicCsv` 8 项。由于 `sync_kline_tx.py` 是「顶层直接执行」结构（import 会跑全量同步），测试用 **`ast` 提取 `_serialize_rows` / `_atomic_append_csv` 两个 `FunctionDef` 后 `exec`**，只注入 `csv` / `io` / `os` / `Path`，既测到真实实现又不触发同步：
  - 源码断言：不得对 `csv_path` 用 `"a"` 直写；必须含 `.tmp` / `os.replace(tmp, csv_path)` / `os.fsync`
  - 行为断言：建文件**单 BOM + 表头**；两次追加**无二次 BOM、无重复表头**；**半行自愈**（预置截断行 → 追加后残片消失且全行 13 列）；原文非规范浮点（`8.50` / `10.00`）**零漂移**；无 `.tmp` 残留；**写失败时原文件逐字节不变**
- `python -m pytest tests/ -q` → **474 passed in 38.10s**（0 failed）
- **真实 CSV 副本验证**（`000001.csv` / `600519.csv`，各 1,664 行）：追加 1 行后 `1664 → 1665`、**原文逐字节为前缀**、全行 13 列、BOM 数 = 1、无 `.tmp` 残留

### 六、文档

- `sync_kline_tx.py`：04 节新增「CSV 行尾混合」与「写入必须原子」两条口径；05 节把原「CSV 追加无原子性」缺陷替换为「整体读写 I/O 成本」与「多进程写同一 code 会丢更新」；06 节「建议」改为「已修（v5.5.12）」并指向回归门禁
- `docs/architecture.md`：测试表 `test_sync_pipeline_guards.py` 36→44、总数 466→474

---

## v5.5.11 (2026-11-16) — 修复同步链路 7 项缺陷（含 1 项本轮新引入的市值/换手回归）

> 本轮把「同步过程中出的 7 个问题」全部落到代码里，使 `python sync_all.py` 一键执行即可复现本轮结果。**关键点：修复前所有绕行只存在于人工操作，敲 `sync_all.py` 会真的污染数据。**

### 一、取数源替换（消除不可逆污染与卡死）

- **`sync_kline_v2.py`（baostock 不复权）** → `sync_kline_tx.py`（腾讯前复权）。原脚本 `adjustflag="3"` 会把不复权价混写进前复权 CSV，**不可逆**。本轮**已加前置口径拦截**：新增 `_probe_basis()` + `check_basis_or_exit()`，样本股 CSV 末行与 baostock 前复权/不复权价三方比对，冲突或无法判定 → `sys.exit(2)`；`--allow-unadjusted` + `ALLOW_MIX` 可显式放行；`adjustflag` 提为 `ADJUSTFLAG` 常量
- **`sync_valuation_em.py`（逐只 5,700 请求）** → `sync_valuation_dc.py`（按交易日分页 12 请求）。前者风控下整批失败并因守护线程 `join` 无上限**卡死进程**（v5.5.6 记载的阻塞源）
- **`sync_fund_flow_v2.py`** → `sync_fund_flow_sina.py`（10 线程）。前者实测 **0.7 只/秒、ETA 7,167 秒**，且 500+ 请求后东财返回 501 会**连累紧随的 v3 首屏 abort**
- **`sync_kline_tx.py` 的 skip 语义拆分**：`skip` 拆为 `skip_already` / `skip_no_data`，后者落缺口清单 `data/kline_gap_<date>.txt` 并告警，`--strict` 时退出码 2。原实现两种状态同码，导致「CDN 缓存缺口 473 只」被误报为「已最新」，二次重跑 `ok=0 / skip=5,218` 完全无法自发现
- **`scripts/sync_all_eastmoney.py` 检查点归一化**：新增 `CP_ALIASES`（`margin_trading→margin` 等）+ `normalize_done()`，`save_checkpoint()` 改原子写（`os.replace`），检查点损坏先备份再续跑。原实现旧任务名与 `TASKS` 键不匹配，**既跳不过也续不上**，在 margin 任务卡死 8 分钟
- **新增 `sync_lhb_detail.py`**（六段式注释齐全）：东财 `RPT_DAILYBILLBOARD_DETAILSNEW` 按 `TRADE_DATE` 服务端分页，`seq` 按 `(reason, explain, net_buy_amt)` 确定性编号保证幂等，分页不足即抛错（fail-closed）。实跑 **2,830 → 3,181 行，最新 11-09 → 11-16**，补齐全库唯一「有表无写入方」的表

### 二、`sync_all.py` 编排修正

- `STEPS` 由 10 步改为 **12 步**：新增「K线成交额换手补齐」（第 7 步）与「估值补列」（第 9 步）
- 新增 `RANGE_STEPS`（`--start/--end` 区间参数，区别于 `DATE_STEPS` 的位置参数）；新增 `DB_DIRECT_STEPS` 替代 `--csv-only` 的硬编码名字匹配
- `--kline-only` 修正为含**两步**（原只跑「K线增量」，缺口补齐被漏掉）
- `run_step` 脚本缺失由返回 `True`（误报「无需执行」）改为 `False`

### 三、本轮新发现并修复的两处口径陷阱（都是我自己引入的回归）

- **陷阱一：`bars_1d.amount / turnover_rate` 全表 NULL**。`sync_kline_tx.append_csv` 对新行写 `"amount": "", "turn": ""`（腾讯日 K 接口不返回成交额与换手率），而 C2/C6（换手率）、C7（20 日均成交额）取自 **`bars_1d`** 而非 `valuation`。实测 11-16 仅有 469 只有值、**4,745 只为 NULL**，闸门 `rule_hits` 显示 `C2 换手率缺失 4,750 只 / C6 换手率缺失 4,750 只`，候选池从 694 崩到 **82**。
  **修法**：把 `repair_bars_gap.py` 接入流水线第 7 步（**必须排在 `sync_to_v3` 之前**，否则 CSV 的空值仍会被写进 DB）。补齐后 `bars_1d` 11-16 的 `amount` / `turnover_rate` 均 **5,214/5,214**，闸门恢复
- **陷阱二：`valuation` 市值五列被 REPLACE 刷 NULL**。`sync_to_v3._flush` 用 `INSERT OR REPLACE INTO valuation (显式列清单)`，DuckDB 的 REPLACE 是「删行再插」，未列出的 `total_mv/circ_mv/turnover_rate/pct_chg/amplitude` 被置 NULL。`sync_valuation_dc.py` 只写 `pe_ttm/pb_mrq/ps_ttm/pcf_ttm` 四列，故必须在 `sync_to_v3` **之后**用腾讯快照补列（第 9 步）
- 两处陷阱的**顺序都不可调**，已由 `tests/test_sync_pipeline_guards.py::TestSteps` 的 `test_repair_step_before_csv_to_db` / `test_valuation_fill_after_csv_to_db` 锁定

### 四、数据补齐（2026-11-16）

- `valuation` 市值五列：0 → **5,226 全量**（腾讯快照，`new=4,024`，`fail=489` 多为停牌/BJ）
- `bars_1d` `amount`/`turnover_rate`：469 → **5,214 全量**（`repair_bars_gap --start 2026-11-16 --end 2026-11-16`，补 4,745 行）
- `lhb_detail`：最新 11-09 → **11-16**
- 校验：`total_mv` 全表 **7,755,349 行 dtype 均为 DOUBLE**（无字符串脏值）；`turnover_rate` 11-16 分布 `>15` 仅 84 只、中位 1.72，与 11-13（113 只 / 1.73）一致

### 五、回归门禁（PRM 30-10 / 30-20）

- `python -m pytest tests/ -q` → **466 passed in 51.31s**（0 failed）
- `tests/test_sync_pipeline_guards.py` **31 → 36 项**（新增 `RANGE_STEPS`/`DB_DIRECT_STEPS` 子集、两条顺序守卫、`repair_bars_gap` 归属 `DB_DIRECT_STEPS`）
- 修复前这 4 项失败、修复后全绿，是本次验证的直接证据：`test_hard_constraints::test_pool_not_empty_after_gate`（池 82→恢复）、`test_multi_dim_recommend::test_board_runs_and_dimensions_complete`、`test_three_logic_screen::test_real_screen_invariants`、`test_value_screens::test_screen_runs_and_gate_passed_positive`

### 六、文档

- `docs/data_pipeline.md`：执行顺序改 12 步，新增两条「顺序不可调」的说明与实测后果
- `docs/architecture.md`：7.3.1 `repair_bars_gap.py` 条目补「进入 STEPS 第 7 步及原因」；测试表 `test_sync_pipeline_guards.py` 31→36、总数 461→466

---

## v5.5.10 (2026-11-16) — 全量数据同步至 2026-11-16 收盘（选股主链路全部到位）

> 本轮无代码改动，只做数据同步与留痕。执行方式按 CHANGELOG v5.5.6 记载的「分步手动执行」策略（`sync_all.py` 一键流水线仍有阻塞缺陷）。

- **同步结果（主链路，全部到 2026-11-16）**
  - `bars_1d` 当日 **5,214** 行 / 累计 7,085,751（+5,214）
  - `valuation` 当日 **5,220** 行 / 累计 7,755,343（+5,220）
  - `fund_flow_daily` 当日 **5,573** 行 / 累计 112,302（+5,573）
  - `capital_flow` 当日 **5,573** 行 / 累计 110,928（+5,573）
  - `cb_bond_daily` 当日 **311** 行 / 累计 3,429（在市 312 只，1 只无报价）
  - `hot_stocks` 当日 **33** 行 / 累计 1,992
  - `peg_valuation` 当日 **2,137** 条 / 累计 22,171
  - `hsgt_flow` 当日 **1** 行 / 累计 2,790
- **三处 STEPS 偏离（均为规避已知缺陷，非随意替换）**
  - **Step1 改用 `sync_kline_tx.py 2026-11-16 --workers 12`，未用 STEPS 里的 `sync_kline_v2.py`**：后者走 baostock `adjustflag=3`（**不复权**），与 CSV 现有前复权口径冲突，其 05 节自述为「最高优先风险」。首轮 ok=3,485 / skip=1,733 / fail=8 / 151s。
  - **Step2 改用 `sync_valuation_dc.py 2026-11-16`，未用 `sync_valuation_em.py`**：后者只补「有K线无估值CSV」的股票、目标日取系统当前日、逐只 5,700 请求必触发风控（即 v5.5.6 记载的阻塞源）。dc 通道服务端分页 12 页一次写全市场，结果写入 5,220 只 / 已存在同日 0 / 无 CSV 359。
  - **Step3 改用 `sync_fund_flow_sina.py --workers 10`，中途停用 `sync_fund_flow_v2.py`**：v2 实测 **0.7/s、ETA 7,167s**，且 500+ 请求后东财 push2 返回 501，连带 `sync_fund_flow_v3.py` 第 1 页即 abort（3 次重试）。新浪通道 ok=5,577 / no_data=0 / fail=0 / csv_new=5,573 / 133s。
- **腾讯 K 线 CDN 缓存缺口（本轮最有价值的排障）**：首轮同步后仍有 **473 只** CSV 末行停在 11-13，且二次重跑 `ok=0 / skip=5,218`（被误判为「已最新」）。用**新浪日 K 交叉验证**确认这些票 11-16 均有成交（如 000001 收 12.300、002415 收 35.300），**排除停牌**，定位为腾讯 K 线域名 CDN 缓存不一致。改用专为此场景设计的 `sync_kline_qt.py 2026-11-16`（报价快照 + 三重交叉校验 + 停牌股 `stale` 跳过）补齐 **469** 只 → 11-16 覆盖 **4,745 → 5,214（97.2%）**；余 148 只为长期停牌股（末行 2026-10 及更早）。
- **辅助表处置**
  - `holder_number` 由 11-11 推进至 **11-13**（`scripts/_repair_aux_tables.py holder-number`，5,580 条，累计 11,138，+159）
  - `hsgt_flow` 由 11-13 推进至 **11-16**（`_repair_aux_tables.py hsgt-flow`，新浪指数源，+1）
  - `block_trade` 全量重拉 685,264 行（138 页）后确认 **源端最新即 2026-11-11**（API count 与库内一致），非同步失败
  - `etf_share_flow` 停在 **11-13**：沪深交易所 ETF 份额按 T+1 发布，本次深市返回 1,947 条（最新 11-13）、沪市 0 只
  - `margin` 停在 **11-13**：`sync_margin_official.py --dates 20261116` 返回 SH=0 / SZ=0，交易所两融明细 T+1 晚间发布
  - `lhb_detail` 停在 **11-09**：**仓库内无该表的独立同步脚本**（仅 `data_manager/sources/akshare_src.py` 适配层提及）。已实测东财 `RPT_DAILYBILLBOARD_DETAILSNEW` 可返回 2026-11-16 数据，缺的是写入方
  - `scripts/sync_all_eastmoney.py` **已终止**：卡在 margin 任务 8 分钟无进展；其 checkpoint（`data/sync_em_checkpoint.json`）内为旧名 `margin_trading`，与 TASKS 的 `margin` 不匹配，导致既无法跳过也无法续跑。其余任务改由 `_repair_aux_tables.py` 逐表完成
- **SQLite 双写镜像**：`sync_sqlite_mirror.py` 13 张表逐表比对 **全部 OK，补齐后仍不一致 = 无**；本次补齐 bars_1d +5,214 / valuation +5,220 / capital_flow +5,573 / fund_flow_daily +5,573 / peg_valuation +2,137 / hot_stocks +33 / hsgt_flow +1 / etf_share_flow +415 / margin +2,019 / block_trade +112。已知缺陷未修：catch-up 分支对 4 张表硬编码按 `date` 列过滤（实际列名为「无日期列 / `unlock_date` / `retrieved_date` / `report_date`」），报 BinderError 后跳过
- **留痕（PRM 30-20）**：新增 `data/llm_reports/sync_verify_2026-11-16.txt`（七节：主库逐表状态 / 源端止于前一日的原因 / 未完成辅助表 / SQLite 镜像 / 执行路径与偏离 / 结论 / 建议项）
- **临时文件清理（PRM 10-30）**：删除 `data/tmp/` 下 `_` 前缀临时文件 **156 个**（含本轮诊断脚本与历史遗留），复查 `_` 前缀 **0 个**；保留 `raw_margin/` / `fund_flow_sina/` / `repair_block_trade/` 三个 7.3.1 登记的落盘目录
- **未做 / 建议项（未获授权，本轮不动代码）**
  1. `sync_all.py` 的 STEPS 三项应替换：① `sync_kline_v2.py` → `sync_kline_tx.py`（不复权混写前复权 CSV 属数据完整性风险）；② `sync_valuation_em.py` → `sync_valuation_dc.py`；③ `sync_fund_flow_v2.py` → `sync_fund_flow_sina.py` 或 v3
  2. `sync_all_eastmoney.py` 的 checkpoint 任务名与 TASKS 不一致（`margin_trading` vs `margin`），需统一
  3. 新增 `scripts/sync_lhb.py`：东财龙虎榜接口已验证可用，仅缺写入方，补齐后 `lhb_detail` 可纳入日常同步
  4. `sync_sqlite_mirror.py` catch-up 分支应按表映射日期列
  5. `sync_kline_tx.py` 的 `LATEST_DATE` 默认取「T-1 工作日」，日常同步必须显式传日期；建议改为取 `bars_1d` 的 `MAX(date)`
  6. 次日（11-17）需重跑补数：`sync_etf_flow.py --date 2026-11-17`（补 11-16 ETF 份额）、`sync_margin_official.py --dates 20261116,20261117`（补两融）

## v5.5.9 (2026-11-16) — 三逻辑选股实跑（基准日 2026-11-13）+ 产物落盘登记

> 本轮无代码逻辑改动，只做「用 v5.5.7 交付的选股器出结论 + 产物入库 + 临时文件清理」。三条逻辑的阈值与公式一字未改。

- **实跑基准日 2026-11-13**（最新交易日），公共门槛后可选池 **1,269** 只（非 ST / 市值≥80亿 / 20日均额≥1亿 / 上市≥3年 / 90天解禁≤3%）
- **市场环境判定（决定三条逻辑的使用姿势）**：沪深300 **3634 < 20 日线 3668**（近 20 日 -2.0%）；站上 250 日线个股比例 **13.2%**；距 250 日高点回撤中位 **-42.2%**；60 日涨幅中位 **-10.6%** → 深度调整市，A/B 可分批但总仓≤60%，**C 闸门关闭**
- **命中结果**
  - **A 深度价值严格命中 4 只**：603899 晨光股份（盈亏比 4.30 / PE 分位 11% / 股息 4.51% / 止损 -5.4%）、600600 青岛啤酒（3.13 / 13% / 4.48% / -8.4%）、000999 华润三九（2.54 / 16% / 3.95% / -10.6%）、601900 南方传媒（2.44 / 21% / 3.84%，**现价高于 120 日线 15% 故入场区挂 12.41~12.77 等回踩**）
  - **A 补位第 5 只（降级候选）**：002415 海康威视 —— PE 分位 **4%**、ROE 21.1%、股息 3.77%、盈亏比 2.13，但 **PB 3.75 破 2.5 门槛**。已明确标注为「破一条硬规则」，并给出「宁可只买 4 只」的推荐处置
  - **B 质量成长严格命中 6 只，取前 5**：603444 吉比特（盈亏比 4.31 / PE 分位 7% / ROE 37.2% / 毛利率 94.2%）、600415 小商品城（2.77 / 现金含量 2.50 全表最高 / 20日资金 +4.04亿，**止损 -17.2% 需 1/3 试仓**）、002170 芭田股份（5.59 / PEG 0.66）、002315 焦点科技（5.60 全表最高 / 增速 23.5%，**现价高于 60 日线 8.9% 需等回踩**）、603195 公牛集团（3.57 / **止损仅 -4.0%**）；第 6 名 002517 恺英网络盈亏比 5.90 为全表最优但得分 55.3 排末位，已注明可作替代
  - **C 短线突破严格命中 0 只**（大盘闸门关闭）。另列 5 只观察级候选（000596 古井贡酒 / 600977 中国电影 / 000766 通化金马 / 000700 模塑科技 / 000026 飞亚达），**全部标注「非信号、今日不建仓」**，并逐只说明降级原因（古井流通市值 457.6 亿贴近上限、中国电影涨停次日无法合理价买入、其余三只距突破仍为负值）
- **关键实证（本轮最重要的发现）**：**2026-11-11 是近一个月唯一开闸日**（沪深300 站上 20 日线），C 逻辑严格命中 1 只 **688322 奥比中光**，入场 120.28 / 止损 114.27 → **11-12 收盘 105.00（-12.70%，跳空破止损）**、11-13 收盘 106.35（-11.58%）
  - 推论一：**C 逻辑的单笔风险预算必须按 -12% 而非纸面 -5% 计算**。0.5% 账户风险对应仓位由 `0.5%÷5%=10%` 修正为 `0.5%÷12%≈4.2%`
  - 推论二：**财报披露前 3 天不持有短线仓位** —— 跳空面前止损单失效，只能按开盘价市价成交
  - 该结论已写入交付副本第 3.4 节，作为 C 逻辑的常态化风控前提
- **产物落盘（PRM 30-20）**
  - 新增 `data/llm_reports/three_logic_board_2026-11-13.md`：市场环境 + 三条逻辑的选股标准表 / 价格判断公式 / 命中清单 / 逐只入选理由 / 补充指标表 / 退出条件 / 风控总则（单笔风险预算 + 组合约束 + 账户熔断 + 四条禁止买入）/ 当日结论
  - 新增 `data/three_logic_screen_20261113.csv`：全字段导出（含 `logic` 列区分 A/B/C、价格方案 7 列、全部筛选指标），由 `data/tmp/` 归位到正式路径，命名对齐既有的 `a_stock_peg_screen_{YYYYMMDD}.csv`
  - `docs/architecture.md` **7.4 节补登记上述两条**
- **临时文件清理（PRM 10-30）**：删除本轮 `data/tmp/` 下诊断脚本与中间输出 **17 个**（`_ab_rank.{py,txt}` / `_abc_detail.{py,txt}` / `_abc_fill.{py,txt}` / `_c_final.{py,txt}` / `_c_plan.{py,txt}` / `_c_relax.{py,txt}` / `_gate_scan.{py,txt}` / `_regime_diag.{py,txt}` / `tls_20261113.txt`），复查无残留
- **口径验证顺带确认**：CSV 中 `revenue_growth` 实测值 晨光 3.94 / 青啤 -4.53 / 三九 1.37，**落在正常区间**，佐证 v5.5.7 的 YTD YoY 修复已在真实链路生效
- **未做 / 局限**
  - `data/tmp/` 下仍有大量**历史遗留**临时物（`_probe_*.py` / `_p5.txt` / `st1~st9.txt` 等约 100 余个，非本轮产生），未擅自清理；其中 `data/tmp/raw_margin/` 与 `data/tmp/fund_flow_sina/` 是 7.3.1 登记的同步落盘目录，**不可整目录删除**
  - C 逻辑的 5 只观察名单**不是信号**，需等沪深300 收复 20 日线 3668 后重新跑 `three_logic_screen.py --logic C` 才具备可执行性
  - A 逻辑第 5 只（海康威视）为**降级候选**，PB 3.75 破门槛属结构性原因（轻资产高 ROE），但本轮**未修改 PB 门槛**，因为「破规则就是破规则」，规则调整应单独论证

## v5.5.8 (2026-11-15) — 文件治理收口：临时文件清零 + 永久文件登记补全 + 注释合规校验

> 本轮无业务逻辑改动，只做 PRM 10 章（文件治理）的收口。代码行为与 v5.5.7 完全一致。

- **临时文件清零（PRM 10-30）**：根目录 `_` 前缀文件由 **176 个 → 3 个**，删除 **173 个**历史累积临时物
  - 删除构成（共 173 个 = 51 个 `.py` + 122 个输出/日志）：
    - 探针脚本 `_probe_*.py` **39 个**（`_probe_1110` / `_probe_163` / `_probe_api` / `_probe_bj` / `_probe_bjg` / `_probe_bse{,2}` / `_probe_csvq{,2}` / `_probe_csvstate{,2}` / `_probe_dbstate{,2}` / `_probe_dedupe` / `_probe_dim{,2,3}` / `_probe_em` / `_probe_fetch` / `_probe_flow` / `_probe_gate{,2,3}` / `_probe_hist` / `_probe_log` / `_probe_marker` / `_probe_mods` / `_probe_net` / `_probe_one` / `_probe_pytdx` / `_probe_qt{,2}` / `_probe_snap` / `_probe_src` / `_probe_tdx10` / `_probe_tdx_amt` / `_probe_tdxblk` / `_probe_tdxseq`）
    - 一次性修复 / 评估脚本 **12 个**：`_fix_1110.py` / `_fix_qt_suspended.py` / `_restore_index_row.py` / `_uzi_clear2.py` / `_uzi_detail.py` / `_uzi_fetch6.py` / `_uzi_full6.py` / `_uzi_probe1.py` / `_uzi_status.py` / `_uzi_stock_one.py` / `_uzi_tables.py` / `_uzi_web_fill.py`
    - 调试输出与日志 **122 个**：`_out_*.txt` / `_err_*.txt` / `_*.log` / `_*.out` / `_*.err` / 杂项 `_p1.*` / `_one.*` / `_st.out` / `_tables.out` / `_ps*.txt` / `_v2.txt` / `_detail.txt` / `_marker.txt` / `_dump_fetch_peers.txt` 等
  - 保留 3 个已登记工具（PRM 10-40 历史命名）：`_check_constraints.py` / `_uzi_local_eval.py` / `_uzi_report.py`
  - `.cache/` 清空：删除 `.cache/_quant/<代码>/api_cache/*.json` **447 个** API 响应 TTL 缓存（含 `_cached_at` / `_ttl`，可重建）；本轮开发期产生的诊断脚本与中间输出也全部落在 `.cache/` 并在收尾一并删除，未进仓库根目录
  - 收尾状态：根目录共 **54 个文件**，其中 `_` 前缀 **3 个**（全部已登记）、`.md` 仅 `README.md` + `SCHEMA.md`（均在 7.1 登记）
- **散落文档归位（PRM 10-20）**：根目录 `参数总表.md` → `docs/参数总表.md` 并在 7.1 登记（分析参数总表，长期可查）；`sync_fundflow_issues_and_fixes.md` 删除（2026-10-30 一次性排障记录，所记问题已修复且结论已在 CHANGELOG 留痕）
- **永久文件登记补全（PRM 10-20）**：`docs/architecture.md` 登记表此前只覆盖根目录 99 个 `.py` 中的 30 个，实测 **69 个未登记**（50 个 `_` 前缀临时脚本 + 19 个产品代码）。处置后**根目录 `.py` 未登记数 = 0**（50 个删除 + 21 个补登记）。另有 `sync_fund_flow_v2.py` 此前只被 `v3_reader.py` 的职责描述顺带提及、无独立说明，本轮一并补齐，故实际补登记 **21 条**
  - 7.1 新增：`docs/参数总表.md`
  - 7.3 标题由「运维工具」改为「运维工具与数据同步脚本」；新增 **7.3.1 数据同步链路脚本** 子表，补登记 20 个：`sync_all.py` / `sync_kline_tx.py` / `sync_kline_v2.py` / `sync_kline_tdx.py` / `sync_kline_qt.py` / `sync_valuation_tx.py` / `sync_valuation_em.py` / `sync_cap_latest.py` / `sync_fund_flow_sina.py` / `sync_fund_flow_v2.py` / `sync_fund_flow_v3.py` / `sync_etf_flow.py` / `sync_margin_official.py` / `sync_margin_szse.py` / `sync_margin_retry.py` / `sync_fundflow_to_db.py` / `sync_to_v3.py` / `sync_sqlite_mirror.py` / `calc_peg_v3.py` / `check_sync_full.py`
  - 7.5 新增：`three_logic_screen.py`（三逻辑选股器，v5.5.7 交付但当时漏登记）
  - 新增 **7.7 M1 数据层口径约定**：登记 `stockx/units.py`（单位口径唯一真相源，禁止再硬编码 `/10` `/1e8`）
  - 7.3 中 `scripts/build_financials_wide.py` 的说明同步升级：列清单加入 `revenue_growth_ttm` / `flow_basis`，并补 `--prune` 与「TTM 缺项一律 NULL」的口径
- **测试覆盖表对齐（第 6 章）**：项数 **385 → 430**，并补 3 个此前漏登记的文件
  - 新增 `test_units.py`（16）/ `test_build_financials_wide.py`（15）/ `test_three_logic_screen.py`（14，v5.5.7 交付时漏登记）
  - 补登记 `test_hard_constraints.py`（56）—— 长期存在但登记表遗漏，属既有治理欠账
  - 校验结论：登记 16 个文件、声明合计 **430 项 = 实际 collect 430 项**，无「未登记文件」、无「登记但不存在」
- **注释合规校验（六段式）**：按项目体例逐一验证本轮涉及的 7 个代码文件，全部「六段齐全且顺序正确」——`stockx/units.py` / `three_logic_screen.py` / `tests/test_units.py` / `tests/test_build_financials_wide.py` / `tests/test_three_logic_screen.py` / `scripts/build_financials_wide.py` / `stockx/m1_data/schemas.py`
- **回归门禁（PRM 30-10 / 30-20）**：`python -m py_compile` 对本轮 7 个代码文件全部通过（`COMPILE_EXIT=0`）；`python -m pytest tests/ -q` → **430 passed**（删除临时文件后再跑一次，确认无可导入依赖被误删）
- **未做 / 说明**：`data/v3_refactoring_summary.md`、`data/_uzi_review/*` 等 `data/` 下产物按 7.4「可复现重建的保留产物」处理，不在本轮清理范围；根目录 `sync_fundflow_issues_and_fixes.md` 删除前已确认其技术结论（占位符数量不匹配、列错位）均已修复并记录在 v3 重构期 CHANGELOG

## v5.5.7 (2026-11-15) — 修复 `financials.revenue_growth` 口径污染 + 单位常量收口

- **缺陷一（严重，口径污染）：`financials.revenue_growth` 全市场同比中位数被推到 354% / 117%**
  - **根因**：`scripts/build_financials_wide.py` 的 TTM 公式写作 `COALESCE(annual + ytd − same, ytd)`。当「上年同期」缺失时，`COALESCE` 把**累计值**静默留在 TTM 列（fail-open），而 `revenue_growth` 又拿这个值当分母 → 分母变成 Q1/H1 的累计数，分子却是滚 12 个月数
  - **触发条件**：库内 `financials_raw` 的 `2024-03-31` / `2024-06-30` 仅有 312 / 322 只标的（覆盖率 5.6%），导致 `2025-03-31` / `2025-06-30` 两期 5,500+ 行整列回退；再被 `2026-03-31` / `2026-06-30` 的同比当分母
  - **实测污染幅度**：`2026-03-31` 中位数 **354.48%**、`2026-06-30` **117.01%**、`2025-09-30` **40.97%**（真实值约 5%）
  - **修复**：① TTM 缺项一律 `NULL`（删掉所有 `COALESCE(..., ytd)` 回退）；② `revenue_growth` 改为**恒为累计同比 YTD YoY**（`YTD(t)/YTD(t−4Q)−1`，全期可算、时间轴口径统一）；③ 新增 `revenue_growth_ttm`（TTM 同比，仅双端可算时有值）；④ 新增 `flow_basis ∈ {'TTM','YTD'}` 显式标注本行流量口径
  - **修复后实测**：营收同比中位数 **5.30%（2026Q1）/ 5.43%（2026H1）/ 6.19%（2026Q3）**，回到正常区间；`flow_basis` 分布 TTM 31,788 / YTD 17,912
- **缺陷二（数据残留）：`financials` 4 行孤儿行**
  - 源端修正/删除原始科目后，宽表保留了旧版脚本写入的行（新列为 NULL）。新增 `--prune` 开关，以 `financials_raw` 反连接判定并清理，实跑清掉 **4 行**（49,704 → **49,700**）
- **新增 `stockx/units.py`（单位口径唯一真相源）**
  - `CASH_DIV_PER_SHARES = 10.0`：`adj_factors.cash_div` 是「每 10 股派现」，漏掉 ÷10 会把股息率放大 10 倍
  - `YI = 1e8`：`valuation.total_mv` / `circ_mv` 是亿元，与 `financials_raw.value`（元）混算差 1e8
  - 四个纯函数 `cash_div_to_per_share` / `dividend_yield_pct` / `mv_yi_to_yuan` / `yuan_to_yi`，入参 `None` 一律透传（不填 0，符合 PRM 20-30 fail-closed）
- **`three_logic_screen.py` 去硬编码**：3 处 `/1e8`（`bars_1d.amount`、`fund_flow_daily.main_amount`）与 1 处 `sum(cash_div)/10.0` 全部改为引用 `stockx.units` 常量；04 节口径说明同步改写（原「`financials.revenue_growth` 不可用」的表述已更新为「已修好，但本模块仍优先用分析师一致预期做前瞻增速」，并说明三条理由）
- **schema 标注（`stockx/m1_data/schemas.py`）**：`TABLE_FINANCIALS` 增加两列并把 description 改为说明 `flow_basis` 语义；`TABLE_ADJ_FACTORS` / `TABLE_VALUATION` 的 description 补上单位口径
- **新增测试 31 项**：`tests/test_units.py` 16 项（常量值、10 派 45 元、反 10 倍高估保护、None 透传、零/负股价防除零、亿元↔元往返与量级）；`tests/test_build_financials_wide.py` 15 项（列定义三处对齐、新列必须尾置、**源码层断言「TTM 块内不许出现 COALESCE 回退」**、TTM 公式手算对照、真实库 `flow_basis` 域与 NULL 清零、**全市场同比中位数必须落在 −10%~+15%**）
- **回归门禁（PRM 30-10 / 30-20）**：`python -m pytest tests/ -q` → **430 passed in 33.88s**（0 failed）；`three_logic_screen.py --top 3` 实跑输出与修复前完全一致（证明单位重构未改变数值）
- **未做 / 已知约束**：① `2025Q1/H1` 两期的 TTM **永久不可算**（库内缺 2024Q1/H1 原始数据，不能用年报反推否则引入前视），这两期 `flow_basis='YTD'`，`revenue_growth` 仅覆盖约 300 只；② 补全 2024Q1/H1 需重跑 `scripts/sync_financial_history.py` 回补历史报告期（未获授权，本轮不动）；③ `revenue_growth` 覆盖率由旧口径的 96% 降至 52.9%，下降全部集中在 2024Q3 之前的早期报告期（缺上年同期），最新三期覆盖 5,456 / 5,474 / 793

## v5.5.6 (2026-11-14) — 全量数据推进至 2026-11-13 收盘 + PEG 重算 + 新一轮多维度选股

- **任务口径**：把全部数据源推进到 2026-11-13（周五）收盘，落盘后以同一基准日跑新一轮选股。**只动数据不动逻辑**，本轮无代码改动
- **执行方式调整（重要）**：`sync_all.py` 一键流水线在第 2 步 `sync_valuation_em.py` 处**长时间阻塞**（单标的请求超时 + 守护线程 join 超时未触发重试，进程卡死），已终止主进程（原 PID 3656），改为按 `STEPS` 顺序**分步手动执行**各子脚本。`sync_all.py` 的阻塞缺陷本轮未改代码，列入建议项
- **主数据（表内实测最新日期全部 = 2026-11-13）**：`bars_1d` 7,080,537 行（11-13 当日 5,216 只）/ `valuation` 7,750,123 行（11-13 当日 5,126 只，覆盖率 98.1%，缺口集中在北交所 832xxx/83xxxx，东财接口返回空或异常，不影响沪深选股池）/ `fund_flow_daily` 106,729 行（当日 5,573）/ `capital_flow` 105,355 行（当日 5,573）/ `etf_share_flow` 7,302 行（当日 415，本次写入 +415）/ `cb_bond_daily` 3,118 行（当日 313，东财转债 1,067 条、在市 314 只）/ `hsgt_flow` 2,789 行（当日 1）/ `hot_stocks` 1,959 行（当日 38）
- **两融口径缺口（源端未发布，非同步失败）**：`margin` 187,103 行，11-13 当日 **2,019** 行（沪 1,681 + 北 338，**深市 0**）。深交所当日明细按 T+1 晚间发布，抓取时（16:43）官方 xlsx 仅 3,639 字节占位文件；深市最新仍为 2026-11-12，预计 11-14 20:00 后重跑 `sync_margin_official.py --dates 20261113` 可补
- **PEG 重算（`calc_peg_v3.py`）**：5,486 只有 PE 数据 → 有效 PEG **2,137** 条（PEG<1：1,229 / 1–2：340 / >2：568）；`peg_valuation` 20,034 行，`calc_date=2026-11-14`
- **CSV→DB 与 SQLite 双写**：`sync_to_v3.py` 耗时 62.3s，主表增量 `etf_share_flow +415`、`PEG 2,133`、`recommendations 203`，其余 `bars_1d` / `valuation` / `capital_flow` / `fund_flow_daily` / `bars_1w` 增量 **0**（CSV 层已最新）；`sync_sqlite_mirror.py` **12 张表逐表比对全部 OK**，补齐 `bars_1d +5,216` / `valuation +5,126` / `capital_flow +5,573` / `fund_flow_daily +5,573` / `etf_share_flow +415` / `peg_valuation +2,133` / `margin +2,019` / `hot_stocks +38` / `block_trade +112` / `hsgt_flow +1` / `financials_raw +95,097`
- **新一轮选股（基准日 2026-11-13，`stockx.multi_dim_recommend`）**：股票池 5,376 → 过 C1–C7 闸门 **694**；命中 价值投资 **20** / 红利低估值 **7** / 质量成长 **32** / 筹码集中 **228** / 趋势跟随 **26** / Sequoia-X 形态 **70** / 资金动能 **70**；可转债双低独立榜 313 → **7**（温氏转债 54.5 分居首）；**跨维度共振 6 只**：605599 菜百股份、603236 移远通信、601600 中国铝业、000001 平安银行、600236 桂冠电力、600377 宁沪高速
- **落盘**：看板 `data/llm_reports/mdr_board_2026-11-14.txt`（277 行，UTF-8 无 BOM）；同步自检结论 `data/llm_reports/sync_verify_2026-11-14.txt`
- **编码坑（已修正）**：首次以 PowerShell 重定向 `>` 生成看板时输出为 UTF-16LE，中文在 UTF-8 读取器下全乱；改为在进程内以 `encoding='utf-8'` 直接写文件（PRM 05-30）
- **回归门禁（PRM 30-10 / 30-20，结论落盘本文档）**：本轮无 `.py` 代码改动，`py_compile` 门禁无适用对象；`python -m pytest tests/ -q` → **385 passed in 33.48s**（0 failed）
- **未做 / 建议项（未获授权，本轮不动）**：① `sync_all.py` 第 2 步阻塞缺陷建议给 `sync_valuation_em.py` 的单标的请求加超时重试并移除无限 `join`；② 深市两融需按发布节奏重跑补 11-13；③ `sync_sqlite_mirror.py` catch-up 分支对 `stock_snapshot` / `lockup_expiry` / `profit_forecast` / `holder_number` 四表硬编码按 `date` 列过滤（实际列名分别为「无日期列 / `unlock_date` / `retrieved_date` / `report_date`），报 Binder Error 后跳过补齐，建议改为按表映射日期列

## v5.5.5 (2026-11-13) — 修复两条结构性数据缺口（`securities.list_date` 回填 + `financials` 宽表派生）+ 企微推送实跑

- **缺口一：`securities.list_date` 全表 NULL** → `read_securities(as_of=...)` 的历史截面分支要求 `list_date <= as_of`，全 NULL 导致**恒返回空集**。**新增脚本** `scripts/backfill_list_date.py`：以 `data/ipo_list.json`（baostock `query_stock_basic` 缓存，9,029 行）为源，只补 `list_date IS NULL` 的沪深标的，**不覆盖已有值、不改 `updated_at`、跳过北交所（BJ）与无效行**；默认 dry-run，`--apply` 落库。实跑结果：**5,226 只**回填成功，`read_securities(as_of=2026-11-13)` 由 0 只恢复为 **5,226 只**
- **缺口二：`financials` 宽表 0 行**（`docs/duckdb_guide.md` 已记载「已被 `financials_raw` 的 EAV 口径取代、无写入方」），导致依赖宽表的 M2 筛选器恒返回空池。**新增脚本** `scripts/build_financials_wide.py`：`financials_raw`(EAV) → `financials`(宽表)，利润表 / 现金流量表科目按**滚动 12 个月（TTM）**换算、资产负债类取时点值，推导 `roe / net_margin / gross_margin / revenue / net_profit / revenue_growth / eps / bps / debt_ratio / current_ratio` 十列，经 `write_financials` 按主键 upsert；默认 dry-run，`--apply` 落库。实跑结果：**49,704 行**写入，核心字段覆盖率 **96%–99%**
- **连带缺陷修复（两处）**：`stockx/m2_universe/filters/lynch_garp.py` 与 `fisher_growth.py` 请求了宽表中**不存在**的 `total_revenue` / `ocf` 列，`read_financials` 抛 `BinderError: Referenced column not found` 后被 `except Exception` 静默吞掉，表现为「空池而非报错」；已移除不存在列请求（`lynch_garp` 保留 `symbol/report_date/net_profit/revenue`，`fisher_growth` 保留 `symbol/report_date/roe/gross_margin/net_profit/revenue/debt_ratio`）
- **八个哲学家筛选器池复核（基准日 2026-11-13，`UniverseBuilder.get_universe`）**：`graham` **234** / `graham_ncav` **366** / `buffett_munger` **292** / `munger_anti_pattern` **4,787** / `lynch_garp` **81** / `fisher_growth` **69** / `dalio_risk_tag` **5,226** / `dalio_all_weather` **3,140**，**8/8 不再为空**
- **`trend_follower` / `dividend_low_vol` 口径澄清（非缺陷）**：两者 `eligible()` 自行 `connect(read_only=True)`，若调用方同进程已持有 DuckDB **写连接**，只读连接会冲突并被静默吞异常，表现为 0 只；不持有写连接时实跑 **48 只 / 39 只**，与独立策略函数结果一致
- **企微推送实跑（基准日 2026-11-13，`push_board_wecom.py`）**：`--dry-run` 分 **8 段**（均 ≤ 3900 字节），实发首轮 **7/8 OK**、第 8 段返回 `errcode=45009`（企微机器人频率限制），等待 65 秒后单独补发**成功**，最终 **8/8 全部送达**；留痕副本 `data/llm_reports/mdr_wecom_2026-11-13.md`（段间 `<!-- 分条 -->`）
- **回归门禁（PRM 30-10 / 30-20，结论落盘本文档）**：`python -m py_compile` 对 `scripts/backfill_list_date.py`、`scripts/build_financials_wide.py`、`lynch_garp.py`、`fisher_growth.py` 全部通过（exit=0）；`python -m pytest tests/ -q` → **385 passed in 61.60s**（全量单进程通过，0 failed）
- **未做 / 建议项（未获授权，本轮不动）**：① 筛选器把 `except Exception` 收得过宽，建议区分「列缺失 / 连接冲突」并至少记日志，避免再次出现「静默空池」；② `trend_follower` / `dividend_low_vol` 建议改为复用注入的 storage 只读句柄，避免与写连接冲突；③ `financials` 宽表的 TTM 口径由本脚本自算，尚未与 `financials_raw` 的入库口径做交叉校验用例

## v5.5.4 (2026-11-12) — 看板新增企业微信推送出口（`push_board_wecom.py`）

- **新增脚本（永久文件）**：`push_board_wecom.py`（应用层·输出出口）。读 `data/llm_reports/mdr_board_{date}.txt`，裁剪成企微群机器人 Markdown 日报并推送，**只做裁剪与分段，不重算任何判定**
- **裁剪口径**：丢弃逐只「推荐原因 / 风险提示」（单只约 150 字，61 只会拆成十几条消息刷屏）；保留维度标题、闸门计数与淘汰归因、每只标的头行（名称/代码/得分/标签）、**每只标的的完整价位评估行**、可转债独立榜、跨维度共振
- **分段按 UTF-8 字节数而非字符数**：企微 markdown 硬限 4096 **字节**，而 `notifier.wecom.MARKDOWN_MAX_LEN` 的本地校验按字符计（中文按 3 字节会放行超长内容，见 `notifier/wecom.py` 05 节）。脚本以 `WECOM_MAX_BYTES`（3900）按「块」打包，**价位行并入头行同块，禁止把同一标的拆到两条消息**；单块自身超限直接抛 `ValueError` 而非静默拆块
- **webhook 取值顺序**：`--webhook` → 环境变量 `WECHAT_WEBHOOK` → `reporter.wechat_push.WECHAT_WEBHOOK`（历史常量含明文 key，属既有缺陷；本脚本不复制该 key，只引用，未清理原常量）
- **留痕**：推送内容同时落盘 `data/llm_reports/mdr_wecom_{YYYY-MM-DD}.md`，段间以 `<!-- 分条 -->` 标注（PRM 30-20）
- **实跑结果（基准日 2026-11-12）**：`--dry-run` 分 **8 段**（字节数 3479 / 3891 / 3749 / 3775 / 3865 / 3613 / 3896 / 2078，均 ≤ 3900）；实发 **8/8 全部 OK**；留痕副本 28,664 字节 / 200 行，**价位评估行 61 条，与源报告 61 条一一对应无丢失**，`推荐原因` 残留 0 条
- **新增测试**：`tests/test_push_board_wecom.py` 11 项（裁剪三态、字节上限、头行与价位行必同段、超限抛错、多段抬头编号、基准日解析、真实报告价位行守恒），全量 pytest **385 项**
- **未做**：不推「推荐原因」全文（原因与风险提示仍以本地 `mdr_board_{YYYY-MM-DD}.txt` 为准）；未清理 `reporter/wechat_push.py` / `push_wecom.py` 的明文 webhook 常量（未获授权，PRM 00-30）

## v5.5.3 (2026-11-12) — Sequoia-X 六条形态策略接入看板（MDR-1.1）+ 价位评估改为三锚并列交叉校验

- **新增模块（永久文件）**：`stockx/sequoia_screens.py`（M2 策略筛选层）。把 `data/skills_context/sequoia_x_strategies.md` 的七大策略落成可运行判定：高旗形整理 / 海龟突破 / 涨停洗盘 / 均线量能金叉 / 上升趋势跌停 / RPS 极强动量 / 定增公告
- **可实现 6 条、1 条 fail-closed**：定增公告策略依赖公告表，本地库无 `announcements` 表，**本轮未实现**；已在看板口径行明示（`SEQUOIA_UNAVAILABLE_PATTERNS`），不静默跳过、不用其他字段替代
- **RPS 口径**：`RPS120` 按**全市场横截面**的 120 日涨幅分位计算（0–100，bisect 口径「不超过该涨幅的样本占比」），样本不足 `SEQ_MAX_RPS_BARS` 的标的不参与排名、不获得 RPS；`禁止` 用固定涨幅阈值替代（固定阈值在不同市况下含义漂移）
- **涨停/跌停口径**：以收盘相对前收 ±`SEQ_LIMIT_MOVE_PCT` 判定，不区分 10%/20%/30% 板块，创业板/科创板/北交所不会被漏判（口径偏宽，已在模块 07 节登记为已知偏离）
- **接入看板为独立第七维度（MDR-1.1）**：`DIMENSION_ORDER` 由 6 条扩为 7 条股票维度 + 转债独立榜。不可合并理由 —— 趋势维度要求「不追高、量比 ≤ 上限、回撤 ≤ 上限」，而涨停洗盘 / 上升趋势跌停 / 高旗形整理恰好发生在放量、回撤、涨停附近，两条轨道入场条件互相否决，合并会把逆势形态全部筛掉
- **分值口径**：单条策略固定分（`SEQUOIA_PATTERN_SCORES`），同标的多条累加后封顶 `SEQUOIA_SCORE_CAP`，`禁止` 加权求和；多条命中只代表形态共振，不代表期望收益更高
- **价位评估升级为三锚并列**：`value_screens.estimate_price_band` 由「三级回退、命中即返回」改为「三锚同时计算、主锚仍按 DCF → PB-ROE 戈登锚 → 5 年 PE 中位数回归选取」，其余可用锚作为**交叉校验**并列展示（新增 `PriceBand.anchors` / `PriceBand.cross_check`）；主锚与其余锚分歧达 `PRICE_BAND_ANCHOR_DIVERGENCE` 倍即明示「模型口径差异显著，需人工复核」。锚之间 `禁止` 加权，避免把不同量纲的模型混成一个数
- **基准日看板结果（落盘 `data/llm_reports/mdr_board_2026-11-12.txt`）**：股票池 5,376 → 过 C1–C7 闸门 **685**；价值投资 **17** / 红利低估值 **5** / 质量成长 **30** / 筹码集中 **223** / 趋势跟随 **21** / **Sequoia-X 形态 58** / 资金动能 **75**；可转债双低独立榜 313 → **9**。渲染 61 条推荐、61 条价位评估行，一一对应无缺失
- **自检入口缺陷修复**：`python -m stockx.sequoia_screens` 的口径行引用了不存在的 `SEQ_UNAVAILABLE_PATTERNS`（正确常量名为 `SEQUOIA_UNAVAILABLE_PATTERNS`），首跑即 `NameError` 中断；已修正并新增 `TestCliWiring` 两项用例（用 `dis` 静态校验 `_cli()` 的 `LOAD_GLOBAL` 全部可解析），使此类「常量改名漏改 CLI」问题在测试阶段即失败
- **回归门禁（PRM 30-10）**：`python -m pytest tests/ -q` → **374 passed in 31.87s**（单进程全量通过）；分项复核 `tests/ --ignore=tests/test_migration_parity.py` → 285 passed、`tests/test_migration_parity.py` → 87 passed、`tests/test_sequoia_screens.py` → 46 passed（新增边界用例：六条策略三态 + RPS 横截面分位 + 聚合封顶 + CLI 全局引用校验）；`python -m py_compile` 对四个改动文件全部通过；`python -m stockx.sequoia_screens` 自检入口实跑命中 159 只并正确透出定增公告缺失口径
- **未做 / 建议项（未获授权，本轮不动）**：① 定增公告策略需先建 `announcements` 表并接入巨潮公告源；② 涨停/跌停按板块自适应幅度（10%/20%/30%）需引入板块映射；③ 高旗形整理与海龟突破在当前截面命中极少（1 / 0 只），阈值是否偏严需按 SSM 40-20 回测后再定

## v5.5.2 (2026-11-12) — 全量数据推进至 2026-11-11 收盘 + 辅助表全量重拉 + SQLite 镜像缺口补齐

- **任务口径**：把全部数据源推进到「昨日收盘」（基准日 2026-11-11）。按 `docs/data_pipeline.md` 的链路执行，**只动数据不动逻辑**，无代码改动
- **主数据（DuckDB 表内实测最新日期全部 = 2026-11-11）**：`bars_1d` 7,070,105 行 / `valuation` 7,739,771 行（11-11 新增 **5,221 只**，东财 `RPT_VALUEANALYSIS_DET` 分页 12 次，无 CSV 源 359 只）/ `fund_flow_daily` 95,583 行（新浪 5 日资金流，**5,577 只全部成功**，no_data=0 fail=0，耗时 135s）/ `margin` 180,946 行（交易所官方 11-09 / 11-10 / 11-11 三日补入）/ `capital_flow` 94,209 行 / `hsgt_flow` 2,787 行（补 7 行 11-03 ~ 11-11，hs300 收 3,638.031）/ `hot_stocks` 1,921 行（涨停池 11-10、11-11）/ `cb_bond_daily` 2,492 行（可转债快照 11-10）/ `etf_share_flow` 6,478 行（11-11 写入 **2,892 条**，深市 2,892 / 沪市 0）/ `peg_valuation` 15,732 行（`calc_date=2026-11-12`，有效 PEG **2,112 条**，均值 6.33 / 中位 0.82）
- **辅助表全量重拉（`scripts/_repair_aux_tables.py`）**：`block_trade` **685,264 行**（东财全历史 138 页 × 5,000 行，日期 2000-08-29 ~ 2026-11-11，主键重复 0，行数与 API `count` 严格相等，整表替换后 SQLite 同步 685,264）；`holder_number` 10,693 行（最新快照 5,580 行，户均持股非空 5,248 / 环比非空 5,573）；`lockup_expiry` 31,779 行（API 31,834 去重后 31,779，解禁类型非空 31,775，整表替换）
- **SQLite 镜像缺口补齐（重要发现）**：`sync_sqlite_mirror.py` 原判据只比「最新日期」不比行数（该工具 05 节已记载此缺陷），故历次报告均显示 OK 但实际存在缺口。本次逐日对账定位并补齐：`fund_flow_daily` 2026-11-09 DuckDB 5,914 / SQLite 5,575（缺 **339**），`bars_1d` 2026-11-10 DuckDB 5,219 / SQLite 4,318（缺 **901**，系 v5.5.1 通达信重建后未回写镜像）。以 `--since 2026-11-09` 重放后 `fund_flow_daily` +11,495、`bars_1d` +15,660，两表 DuckDB / SQLite 行数**逐表相等**（95,583 / 7,070,105）
- **反向孤儿行清理**：`daily_valuation` 中 2026-10-29 的 `000016` 在 DuckDB 侧已不存在（CSV 层已删源），SQLite 残留 1 行，按「DuckDB 为权威」删除，删除后全表行数一致
- **口径说明（非缺陷，不补数）**：`bars_1w` 最新 2026-10-30 —— 周线由日线重采样生成、无独立抓取脚本，11-11 所在周未结束，故最后完整周为 10-30（抽样 OHLCV 与日线一致，行数 1,142,873 与日线覆盖匹配）；`lhb_detail` 最新 2026-11-09、`profit_forecast` 2026-10-29、`concept_blocks` 2026-10-28、`stock_recommendation` 2026-10-22 均为源端发布节奏，非同步失败；`financials_raw` 2026-09-30 为三季报口径
- **自检（PRM 30-10 / 30-20，结论落盘本文档）**：全表扫描 25 张表，主数据 12 张表 `MAX(date)=2026-11-11`；DuckDB ↔ SQLite 按同名 + 旧表名映射（`bars_1d→daily_kline` / `valuation→daily_valuation` / `margin→margin_trading` / `bars_1w→weekly_kline`）逐表行数对比，**全部一致，0 张 DIFF**
- **未做 / 建议项（未获授权，本轮不动）**：① `sync_watermark` 有 8 条水位线落后于表内实际最新日期（`valuation` 记 2026-11-03、`bars_1d` / `bars_1w` / `hot_stocks` / `etf_share_flow` / `adj_factors` / `concept_blocks` / `peg_valuation` 记 2026-10-30），说明对应同步脚本未统一写水位线；对增量同步只会「多抓一段」，不会漏数，但会让水位线失去参考价值，建议后续统一收口；② `scripts/_repair_aux_tables.py` 的 `cmd_block_trade_fetch` 中 `pages` 变量在循环内未随 `state` 刷新，末页之后会多请求一页并以 `RuntimeError: API code=9201 返回数据为空` 退出（exit=1），数据本身完整（138/138 页已落盘、行数校验通过），建议改为 `pages = total_pages`；③ `sync_sqlite_mirror.py` 建议按 06 节升级为行数门禁；④ 仓库根目录仍有上轮遗留的 `_probe_*` / `_uzi_*` 等一次性文件，本轮仅清理本轮产物，历史遗留未动

## v5.5.1 (2026-11-11) — 11-10 数据污染修复 + 20 日窗口成交额补全，闸门 C7 误杀归零

- **故障现象**：以 2026-11-11 为基准日运行 `python -m stockx.multi_dim_recommend`，过闸数明显低于基线，且 C7「日均成交额」单项淘汰 442 只。定位到 20 日窗口（2026-10-15 ~ 2026-11-11）内多个交易日的 `bars_1d.amount` 大面积为空
- **11-10 全市场 K 线残缺（根因）**：`sync_kline_v2.py`（baostock 通道）2026-11-10 批量写入时出现三类故障 —— 代码列丢失前导零（`000001` 变 `1`）、`amount` 整列未写、`turnover_rate` 全空。当日 `bars_1d` 仅 **4,318 行**（正常应为 5,2xx）
- **11-10 重建**：改用通达信 20261110 盘后包（每市场一对 `.cod` 150B/条 + `.md1` 512B/块）整行重写，`bars_1d` 11-10 由 **4,318 → 5,219 行**，`amount` 字段完整
- **通达信前缀白名单漏北交所新代码段（连带缺陷）**：解析器原白名单只有 `'bj': ('4', '8')`，2026-11 前后北交所标的整体迁移至 **92xxxx** 前缀，导致新段全部被丢弃。修正为 `'bj': ('4', '8', '92')`
- **11-10 换手率补全**：因 `turnover_rate` 是 C1（最大换手率）与 C6（量能结构）的硬依赖、缺失即淘汰，用相邻日 `volume / (turnover_rate/100)` 反推流通股本（11-09 与 11-11 双向校验，股本偏差 >1% 即跳过），补全 **4,866 只**，补全后要求换手率落在 (0,100) 区间否则保留空值；剩余 **349 只**因相邻日股本不一致保持空值。补全后 11-10 换手率中位 **1.488**，与 11-09 / 11-11 中位 1.72 同量级，无异常跳变
- **18 个交易日 CSV 层成交额补全**：2026-10-15 ~ 2026-11-09 共 18 日、CSV 层 `amount` 缺失行用通达信盘后包批量回填 **10,332 行**，收盘价与既有记录交叉校验 **0 条不符**
- **闸门效果**：C7「日均成交额缺失」淘汰由 **442 只 → 11 只**，且残余 11 只全部为无 K 线历史的 92xxxx 新标的；2026-11-11 过闸 **644 只 / 股票池 5,376 = 11.98%**，与 11-05（11.98%）、11-09（13.67%）基线同档。11-04 / 11-06 / 11-10 因数据污染过闸率为 0，修复后仅 11-10 恢复
- **基准日看板结果（落盘 `data/multi_dim_board_20261111.txt`）**：股票池 5,376 → 过 C1–C7 闸门 **644**；价值投资 **17** / 红利低估值 **5** / 质量成长 **29** / 筹码集中 **217** / 趋势跟随 **22** / 资金动能 **127**；可转债 314 → **10**；跨维度共振 **4 只**（`603236` 移远通信 筹码 98.4 / 资金 94.0、`605599` 菜百股份 成长 99.2 / 质量价值 80.0、`601600` 中国铝业 均衡价值 77.4 / 红利 56.5、`600236` 桂冠电力 成长 90.8 / 红利 41.2）。本次修复只动数据不动逻辑，命中数与补全前逐维度一致
- **迁移对账自检（PRM 30-10 / 30-20）**：`tests/test_migration_parity.py` 的 20 张表 × 结构 / 行数 / 主键 / 日期跨度 + 5 类专项，以独立脚本等价复跑共 **89 项断言全部 PASS、0 FAIL**。关键值：`bars_1d` 源 7,069,204 / 目标 7,070,105（superset）、`valuation` 7,739,587 双向相等、逐日行数「少于源 0 天 / 多出日期 0 个 / 超 2 倍 0 天」、代码合法性「非法 0 / 无 CSV 源 0 / 缺失 0」、5 组 OHLCV 抽样全部一致
- **回归门禁现状（未达成项，如实记录）**：`python -m pytest tests/ -q` 在本机 **无法跑完**，进程在 21% / 43% / 60% / 65% 处静默退出（exit 0、输出截断、无 traceback）。分文件运行 **241 项全部通过**（`test_as_of_guard` 7 + `test_config` 3 + `test_factor_pipeline` 22 + `test_hard_constraints` 56 + `test_multi_dim_recommend` 63 + `test_observability` / `test_pipeline` / `test_portfolio` / `test_validation` / `test_value_screens` 90）；`test_migration_parity` 的 87 项由上述 89 项断言等价覆盖。根因为多个测试文件各自持有 module-scope 的 DuckDB（1.5 GB 库）与 SQLite（2.9 GB 库）连接、连接存活到模块结束才关闭，叠加 DuckDB 默认内存池（物理内存 80%）在 16 GB 机上耗尽后被系统杀进程；同一批查询手工加 `SET memory_limit='2GB'` 即可稳定通过，证明与数据无关
- **未做 / 建议项（未获授权，本轮不动）**：① 北交所 92xxxx 新标的尚未接入 K 线源，354 只中 335 只市值 ≤50 亿本身被 C3 排除、8 只 >80 亿暂无 11-11 估值记录，故不影响存量 A 股闸门结果，但缺口需单独补数；② 修复脚本为一次性工具，已按 PRM 10-30 清理，未固化为常驻入口；若 baostock 通道后续再启用，`sync_kline_v2.py` 的「丢前导零 / 漏 amount / 空 turnover」三处写入缺陷需在源头修复（建议项）；③ `pytest` 全量崩溃建议后续把大库连接改为 function-scope 或在 `conftest.py` 统一设置 DuckDB `memory_limit`，需另行授权

## v5.5.0 (2026-11-11) — 新增多维度并列推荐看板 `stockx/multi_dim_recommend.py`（MDR-1.0）

- **新增模块（永久文件）**：`stockx/multi_dim_recommend.py`（MDR-1.0）。参考 GitHub `daily_stock_analysis`（多维度每日看板 + 可读理由 + 风险提示）与 `vibe-trading`（策略即代码、参数化、可独立运行）两条思路，回答「同一天里不同逻辑各自认为哪些标的突出、为什么」。**不修改任何现有轨道逻辑**：价值 / 红利 / 趋势 / 可转债四条轨道原样保留，本模块只做编排与并列展示。已在 `architecture.md` 第 5 章 M2 模块树与第 6 章测试覆盖登记，判定口径登记于 SSM 25-80～25-85（SSM-1.5）
- **分维度而不合成总分（核心设计约束）**：四条理由写入模块 02 节并透出到看板文末 —— ① 资产类别不同（转债有债底/强赎，禁止与股票混池，SSM 25-70）；② 持有期不同（价值/红利按年、筹码按季、趋势按周、资金按日）；③ 锚与量纲不可通约（DCF / 股息率 / PEG / 均线结构 / 主力净额 / 股东户数）；④ 合成会让「便宜但在下跌」与「昂贵但很强势」在总分上打平，恰好丢掉各自最有信息量的部分。**禁止把多维度分数加权求和成单一排名**
- **六条股票维度 + 一条独立资产维度**：价值投资（复用 `value_screens._evaluate`，17 只）/ 红利低估值（复用 `strategy_screens.screen_dividend`，7 只）/ **质量成长 GARP（新增，32 只）** / **筹码集中（新增，239 只）** / 趋势跟随（复用 `strategy_screens.screen_trend_following`，28 只）/ **资金动能（新增，85 只）**；可转债双低（复用 `strategy_screens.screen_cb_double_low`，313 → 9 只）**单列、不参与股票共振**
- **三条新维度的判定与「不可合并」理由**：① **质量成长** —— PE `<=GARP_MAX_PE`、营收增速 `>=GARP_MIN_REV_GROWTH_PCT`、归母净利增速 `>=GARP_MIN_NP_GROWTH_PCT`、ROE `>=GARP_MIN_ROE_PCT`、经营现金流为正、`PEG<=GARP_MAX_PEG`、市值 `>=GARP_MIN_MV_YI`，金融与强周期行业排除（PEG 对这两类失真）；不可合并的理由是价值轨道把 `PE>VALUE_MAX_PE_TTM` 一律否决，合并会让成长股被价值闸门系统性误杀；② **筹码集中** —— 股东户数环比降幅 `>=HOLDER_MIN_SHRINK_PCT`、户数 `>=HOLDER_MIN_COUNT`（过少属微盘壳资源）、户均持股市值打分；信号来源是股东结构而非价格或财务，更新频率为季度；③ **资金动能** —— 近 `FLOW_WINDOW_DAYS` 日主力净额（取 `fund_flow_daily.main_amount`，**不使用存在量纲污染的 `main_pct`**）、净流入天数 `>=FLOW_MIN_INFLOW_DAYS`（看连续性不看单日暴量）、换手不在死水/过热区、20 日涨幅 `<=FLOW_MAX_20D_PCT`（不追高）；**打分强制按 SSM 20-10 打折**（低换手 × `FLOW_DISCOUNT_LOW_TURNOVER`、PE 高分位 × `FLOW_DISCOUNT_HIGH_VALUATION`），打折系数唯一来源为 `hard_constraints.py`，本模块只导入不重定义（PRM 20-40）
- **闸门与 fail-closed**：全部股票维度**共用同一次** C1–C7 闸门结果（只调 `hard_constraints.apply_hard_constraints()`，不重写），未过闸标的不进入任何维度（SSM 00-30）；各维度自身关键字段缺失即淘汰，禁止插值（SSM 10-10）。例外已登记：PE 5 年分位 / 量比 / Weinstein 阶段只用于「风险提示」与「打折」，缺失不淘汰
- **跨维度共振（只提示不合并）**：同一标的在 `RESONANCE_MIN_DIMS` 条以上股票维度同日命中即单列提示（转债维度被显式排除）。明确禁止把共振次数当概率用 —— 共振也可能是同一驱动因素（如行业景气）被不同维度重复计到
- **选股结果（基准日 2026-11-09，落盘 `data/multi_dim_board_20261109.txt`）**：股票池 5,376 → C1–C7 闸门通过 **735**；价值投资 **17** / 红利低估值 **7** / 质量成长 **32** / 筹码集中 **239** / 趋势跟随 **28** / 资金动能 **85**；可转债 313 → **9**（基准日单独取 `cb_bond_daily` 最新日）；共振 **4 只** —— `300750` 宁德时代（质量成长 96.4 / 资金动能 88.0）、`605599` 菜百股份（质量成长 99.2 / 质量价值 79.6）、`601600` 中国铝业（均衡价值 77.0 / 红利低估值 55.2）、`600236` 桂冠电力（质量成长 90.8 / 红利低估值 40.4）
- **新维度淘汰归因（可重叠）**：质量成长 —— 营收增速不足 212 / 强周期行业 161 / PE 超成长上限 160 / 利润增速不足 61；筹码集中 —— 户数未明显下降 483 / 股东户数缺失 13；资金动能 —— 累计净流入不足 599 / 净流入不连续 33 / 换手过低 9 / 换手过热 4
- **接口**：`build_board(conn, trade_date=None, top_n=BOARD_DEFAULT_TOP_N, dimensions=None) -> MultiDimBoard`（含 `dimensions` 字典 / `cb_board` / `resonance`）、`format_board(board)` 生成可读文本、`python -m stockx.multi_dim_recommend` 为自检与日常运行入口
- **新增测试**：`tests/test_multi_dim_recommend.py` **63 项**，覆盖工具函数边界、三条新维度三态（通过 / 等于边界 / 缺失 fail-closed）、SSM 20-10 打折、共振口径（转债维度禁止参与、条数门槛、排序键）、看板文本结构、真实库冒烟（所有命中标的必须过 C1–C7）
- **验证**（PRM 30-10）：`python -m py_compile stockx/multi_dim_recommend.py tests/test_multi_dim_recommend.py` → 通过；`python -m pytest tests/test_multi_dim_recommend.py -q` → **63 passed in 5.52s**；`python -m pytest tests/ -q` → **328 passed in 33.88s**（原 265 项全绿 + 新增 63 项）
- **未做 / 建议项（未获授权，本轮不动）**：① 看板尚未接入 `top10_recommend.py` 与 M5 组合优化，当前只能函数 / CLI 调用；② 三条新维度打分是启发式，未做样本外验证，不应视为期望收益预测；③ 资金动能依赖 `fund_flow_daily` 最近十余个交易日，无法做长周期回测（vibe-trading 式回测在该维度不可行）；④ 筹码集中只有最近一次环比，看不到中长期趋势（库内仅两期）；⑤ 质量成长增速取最近两个年报，低基数年会放大增速，已用「营收与利润双增长 + 经营现金流为正」两道闸门缓解，未做三年平滑

## v5.4.0 (2026-11-11) — 新增价值投资独立轨道 `stockx/value_screens.py`（六层判定 + 三档并列）

- **新增模块（永久文件）**：`stockx/value_screens.py`（VS-1.0）。价值投资是与趋势跟随 / 红利低估值 / 可转债双低**并列的第四条轨道**，现有选股方法全部保留、互不替代；四条轨道各自独立选股与排序，结果并列展示。已在 `architecture.md` 第 5 章 M2 模块树登记，判定口径登记于 SSM 25-73～25-78（SSM-1.4）
- **六层判定（顺序固定，前层不过即淘汰）**：① SSM 闸门 —— 必须先过 C1–C7（直接调 `hard_constraints.apply_hard_constraints()`，不重写）→ ② 估值闸门（PE_TTM / PB_MRQ / 总市值 / PE 5 年分位）→ ③ 盈利质量（ROE 水平 + 两年 ROE 变动）→ ④ 现金流（经营现金流/净利润、近两年经营现金流连续为正、自由现金流下限、资产负债率）→ ⑤ 内在价值（安全边际 / invalid 淘汰）→ ⑥ 筹码结构（股东户数环比，暴增否决）
- **内在价值双口径**：工商企业走两段式 FCF 折现（显式 5 年 + 永续增速，增速取近两年营收增速并截断）；**金融企业（银行/非银金融/保险/证券/多元金融）改用戈登锚「合理 PB = ROE / (折现率 − 永续增速)」**，并整体跳过现金流层与负债率层 —— 存贷款变动主导银行经营现金流，DCF 对其系统性失真，该豁免是口径而非放宽（SSM 25-74）
- **三档并列展示**：`quality_value`（质量价值）/ `deep_value`（深度价值）/ `balanced`（均衡价值），分档只影响分组，不影响总分排序；`hits_by_track()` 直接给出分档字典，便于「各方面突出」的标的分别查看
- **fail-closed 与唯一例外**：估值、ROE、经营现金流、自由现金流、营收历史任一缺失即淘汰（SSM 10-10）；**股东户数缺失只记 0 分不淘汰**（库内仅两期覆盖，一刀切会大面积误杀），该偏离已在模块 04/05 节与 SSM 25-76 双处登记
- **口径约束**：财务项只取年报（12-31），避免季报季节性失真；ROE = 归母净利润 / 归母权益（期末摊薄），缺失退回 净利润 / 所有者权益合计；ROE 稳定性用「两年变动」而非红利轨道的 5 年标准差（库内年报仅两期全覆盖）；金额单位 `_yi` / `_pct` 后缀强制分离
- **选股结果（基准日 2026-11-09）**：股票池 5,376 → C1–C7 闸门通过 **735** → 价值六层通过 **17** 只 → 质量价值 **5** / 深度价值 **3** / 均衡价值 **9**。淘汰归因（可重叠）：PE 超上限 324 / ROE 不足 111 / PB 超上限 71 / PE 分位过高 69 / 市值不足 54 / 安全边际不足 24 / ROE 缺失 18 / 利润含金量不足 15 / 资产负债率过高 14 / 内在价值 invalid 8 / ROE 大幅下滑 5 / 自由现金流不足 4 / 经营现金流未连续为正 1
- **接口**：`screen_value_result(conn, trade_date, symbols=None, top_n=None) -> ValueScreenResult`（含闸门统计与淘汰归因）、`screen_value()` 返回命中列表、`value_priority_bonus()` 供推荐引擎折算加分（`VALUE_PRIORITY_BASE` 质量价值 > 深度价值 > 均衡价值，上限 `VALUE_PRIORITY_MAX`）、`python -m stockx.value_screens` 为自检入口
- **新增测试**：`tests/test_value_screens.py` **50 项**，覆盖 DCF 与 PB-ROE 纯函数边界、六层判定三态（通过 / 等于边界 / 缺失 fail-closed）、金融豁免分支、三档归类、加分上限，以及真实库冒烟（命中标的必须满足价值层估值上限）
- **验证**（PRM 30-10）：`python -m py_compile stockx/value_screens.py` → 通过；`python -m pytest tests/test_value_screens.py -q` → **50 passed in 1.69s**；`python -m pytest tests/ -q` → **265 passed in 34.31s**（原 215 项全绿 + 新增 50 项）
- **未做 / 建议项（未获授权，本轮不动）**：① 尚未接入 `top10_recommend.py` 与 `UniverseFilter` 筛选器注册表，当前只能通过函数 / CLI 调用，接入需另定加分权重；② DCF 折现率固定 10%、未按行业与资本结构逐股估算 WACC，对周期股与高杠杆企业系统性偏低（有意保守）；③ 财务数据以 `report_date` 为可用时点，未按公告披露日做 point-in-time 对齐，与 `strategy_screens.screen_dividend()` 既有口径一致；④ 股东户数仅两期，「筹码集中度」只能看最近一次环比

## v5.3.3 (2026-11-09) — 11-06 / 11-09 双日缺口补数（K线字段 / 估值 / 换手 / 资金流 / 两融）

- **11-06 K 线字段缺口**：`repair_bars_gap.py --start 2026-11-06 --end 2026-11-06` 三阶段跑完 —— 通达信 20261106 盘后包 **51,733 只** + 东财流通市值 **5,579 只**，可回填 amount 51,733 条 / turnover 5,573 条；CSV 层改动 **1,165 个文件 / 1,165 行**；DuckDB 回填 **amount 789 行 / turnover_rate 1,528 行**。`bars_1d` 11-06 由 `amount 4,426 / turn 3,687` 提升到 **amount 5,215 / turn 5,215（总行 5,217）**，残余各 2 行
- **11-09 缺失 99 只（301 开头次新股）定性**：先以 `bars_1d` 11-05 `EXCEPT` 11-09 定位 99 只，再用通达信 20261109 盘后包比对 —— **99 只全部在包内**（包内可用 27,195 只），证明不是停牌、不是退市，而是 CSV 层当日行缺失且 DB 增量水位跳过。改用盘后包整行重写 CSV（open/high/low/close/volume/amount/pct_chg）并 `INSERT OR REPLACE` 写库 **99 行**，`bars_1d` 11-09 达 **5,225** 行，**11-09 相对 11-05 缺失归零**
- **11-09 估值与换手率（同一批 99 只）**：估值从 `data/csv/a_valuation/{code}.csv` 末行读 11-09 行，经 `_is_valid_valuation(PE>0, PB>0)` 校验后写库 **99 只、脏行 0**，`valuation` 11-09 由 5,126 补齐到 **5,225**（与 `bars_1d` 完全对齐）；换手率因 CSV 层无源，按 `volume × close / 东财流通市值 × 100` 本地自算，东财 `RPT_VALUEANALYSIS_DET` 取到 **5,579 只**流通市值，回填 **99 只、仍缺 0 只**，`bars_1d.turnover_rate` 11-09 达 **5,225/5,225 全覆盖**
- **11-06 资金流双表**：`sync_hist_backfill.py capital-flow --start 2026-11-06 --end 2026-11-06 --workers 8` 跑 149 秒，东财 `push2his` `fflow/daykline` 逐只回补，`capital_flow` **+5,211 行**（跳过 5，失败 0）、`fund_flow_daily` **+5,211 行**（跳过 5，失败 0），两表 11-06 由 0 行提升到 **5,216 行**
- **11-05 两融**：`sync_margin_official.py --dates 20261105` 补 **SH 2,017 行 + SZ 2,119 行**，`margin` 最新日期稳在 **2026-11-06**、总行数 **168,535**
- **无法补齐项（数据源侧限制，非同步缺陷）**：① `etf_share_flow` 停在 11-06 —— 强制重跑 `sync_etf_flow.py --date 2026-11-09 --force` 得深市 2,198 只、沪市 0 只、**新写入 0 行**；直接探针 `ak.fund_scale_daily_szse(symbol="ETF", 20261030~20261109)` 实测返回 4,625 行，**日期分布仅到 2026-11-06**（10-30/11-02/11-03/11-04/11-05/11-06 各 770~772 行），官方份额数据尚未发布；② `margin` 11-09 无数据 —— 融资融券为交易所 T+1 披露，11-09 当日数据需 11-10 才能取
- **验证**（PRM 30-10）：本轮**未改动任何产品代码**，新增物全部为一次性补数/探针脚本（按 PRM 10-30 已全部删除），故无 `py_compile` 对象；`python -m pytest tests/ -q` → **215 passed in 24.31s**（与 v5.3.2 基线一致）。核验快照：`bars_1d` 11-09 5,225 行（amount / turnover_rate / pct_chg 三项填充率均 100%）、11-06 5,217 行（amount 5,215 / turn 5,215 / pct 5,217）；`valuation` 11-09 5,225 / 11-06 5,221；`fund_flow_daily` 11-09 5,914（main_amount 填充 5,575）/ 11-06 5,216；`capital_flow` 11-09 5,573（main_net_inflow 100% 填充）/ 11-06 5,216；`cb_bond_daily` 11-09 313 / 11-06 312；`margin` 11-06 4,136
- **`check_sync_full.py` 结论口径说明**：该脚本体检的是旧 v2/v3 链路（SQLite 31 张表 + `a_daily_kline` 旧 CSV 目录），其「Latest Dates: K-line 2020-01-03~2020-01-06」为目录口径错位所致，**与 DuckDB 主库无关**；其诊断「139 只无估值 / 68 只无资金流」属长期未建档标的，不影响 11-09 截面（`valuation` 与 `bars_1d` 11-09 行数已 1:1 对齐）
- **未做 / 建议项（未获授权，本轮不动）**：① `bars_1d` 11-06 残余 2 行 amount/turnover 仍空，对应标的在通达信包内无成交（疑似当日无成交或代码不在包内），未做插值（SSM 10-10 fail-closed）；② `etf_share_flow` 建议在 `sync_etf_flow.py` 加「目标日无数据则回退最近可得日并标注」逻辑，避免水位线在空跑后仍推进（本轮实测 `etf_flow.json` 水位线已到 20261109 而 CSV 无当日行，属水位线语义缺陷）

## v5.3.2 (2026-11-09) — 当日全市场数据同步 + 新增 `screen_peg_export.py`（PEG 优先选股导出）

- **数据同步（2026-11-09 基准日）**：`bars_1d` / `valuation` 各写入 **5,126 只**（腾讯批量报价快照，`qt.gtimg.cn` 50 只/批，字段 `[3]`现价 / `[39]`PE_TTM / `[45]`总市值 / `[46]`PB_MRQ）；`fund_flow_daily` 写入 **5,563 只**（`sync_fund_flow_v3.py` 东财 clist 分页 56 页 122 秒，CSV 落 `data/fund_flow_v3/` 后按末行 `20261109` 批量入 `fund_flow_daily`）；`peg_valuation` 由 `calc_peg_v3.py` 重算，`calc_date` 推进到 2026-11-09，覆盖 **2,097 只**。**未新增任何 CSV 层文件**：腾讯快照只补 DuckDB 当日截面，`bars_1d` 当日 3 个无 CSV 源文件的 symbol（`601198` / `688121` / `688496`）已随镜像补齐落到 SQLite，属「CSV 层首建缺口」既有问题，见下方建议项
- **SQLite 镜像补齐**：`sync_sqlite_mirror.py --tables bars_1d,valuation` 重放 **bars_1d +10,340 行 / valuation +10,352 行**，两表 `MAX(date)` 由 2026-11-05 推进到 2026-11-09，复查 `仍不一致: 无`
- **新增永久工具 `screen_peg_export.py`**（登记 `architecture.md` 7.3 / 7.4）：在 C1–C7 闸门通过集合内叠加六条附加闸门（机构覆盖 ≥ 3 / 近 5 日主力净流入 > 0 / 近 60 日龙虎榜 ≥ 1 次 / 未来 90 天解禁 < 3% / 两融余额 > 0 / 股东户数环比为负），按「PEG<1 → 消化年数<2 年 → 题材标签条数 → 沪深股通」四段排序，导出 13 列 CSV。阈值集中在文件顶部常量区（PRM 20-40），硬约束判定仍只调 `stockx/hard_constraints.py`（SSM 25-60），PEG 取库内 `peg_valuation` 不重算（SSM 20-40）
- **选股结果（2026-11-09）**：全市场 5,126 → 剔除 ST/停牌/僵尸报价/退市后 **4,921** → C1–C7 出池 **740**（淘汰 85.0%）→ 六条附加闸门后 **6 只**：`002245` 蔚蓝锂芯 / `002241` 歌尔股份 / `002292` 奥飞娱乐 / `002430` 杭氧股份 / `000975` 山金国际 / `002626` 金达威。产出 `data/a_stock_peg_screen_20261109.csv`
- **附加闸门归因（同一批 740 只内，可重叠）**：机构覆盖不足 **554** / 近 60 日无龙虎榜 **638** / 近 5 日主力净流出 **379** / 股东户数环比为增 **327** / 两融缺失 **61** / 未来 90 天解禁 ≥3% **16**。龙虎榜是绑定最紧的一条（638 只被单独排除）
- **修复（本轮新增脚本内）**：淘汰归因循环原写法把标签串（如 `"资金流"`）当作匹配关键字，导致该桶恒为 0；改为按关键字匹配后资金流桶由 0 修正为 **379**
- **验证**（PRM 30-10）：`python -m py_compile screen_peg_export.py` → 通过；`python -m pytest tests/ -q` → **215 passed in 24.92s**。过程中曾出现 `test_migration_parity.py` 3 项失败（`bars_1d` 出现源表没有的 2026-11-09、3 个无 CSV 源的 symbol、`valuation` 最新日超前），根因为「目标库增量补录而 SQLite 源快照仍停在 11-05」，与该测试 05 节登记的口径张力一致；跑镜像补齐后 `tests/test_migration_parity.py -q` → **87 passed**，全量复跑 215 passed
- **未做 / 建议项（未获授权，本轮不动）**：① `profit_forecast` 最新 `retrieved_date` 仍为 2026-10-29、`margin` 2026-11-02、`hot_stocks` 2026-11-03、`lockup_expiry` 无当日批次 —— 机构覆盖 / 两融 / 库内题材 / 解禁四个维度用最近可得日填充，未按 PRM 20-30 回退口径显式标注回退日期到 CSV 内；② `601198` / `688121` / `688496` 在 CSV 层无 `a_daily_kline` 源文件，需 `sync_kline_tx.py` 首建或 `sync_val_csv_backfill.py` 补建；③ 北向只以「是否沪深股通标的」代理，未接 `hsgt_flow` 当日净买入方向；④ 本轮清理了根目录与 `data/tmp/` 下全部 `_` 前缀临时物（保留 7.2 登记的 `_check_constraints.py` / `_uzi_local_eval.py` / `_uzi_report.py`），其中多个为本轮之前遗留的跨轮累积

## v5.3.1 (2026-11-09) — 根目录 4 个未登记文件分类处置 + `duckdb_guide` 表数口径订正

- **分类结论（4 个未登记文件逐一比对，非重复即注册）**：
  - `sync_csv_to_duckdb.py` → **重复项，删除**。其功能（估值 / 资金流 CSV 补入 DuckDB）与已登记的 `sync_to_v3.py` 完全重叠且更弱：`capital_flow` 的 `main_inflow` / `main_outflow` 恒写 NULL，而 `sync_to_v3.sync_capital_flow()` 从 `a_capital_flow/*.csv`（库内现存 5,648 个文件）全列写入；同时违反 PRM 20-10（裸 `import duckdb` + 硬编码 `d:\Python\StockX`）与 PRM 10-30（日志写根目录 `_out_aggregate.txt`，该文件已不存在）。脚本自带 06 节亦写明「一次性补数，完成后应删除或归档」。全仓检索确认无任何 import 引用
  - `sync_hist_backfill.py` → **未登记，注册**（`architecture.md` 7.3）。唯一能做「按交易日全市场 11 列估值回补 + 资金流历史回补」的工具：`sync_valuation_dc.py` 只写 6 列 CSV，`sync_fund_flow_v2.py` 只覆盖近 3 日，`sync_valuation_em.py` 建档只有当日 1 行
  - `sync_val_csv_backfill.py` → **未登记，注册**（`architecture.md` 7.3）。唯一能做「单只全历史（2020-01-01 起）估值 CSV 首次建档」的工具：`sync_valuation_dc.py` 有白名单语义（CSV 不存在即跳过），无法建档
  - `v3_reader.py` → **未登记，注册**（`architecture.md` 新增 7.5「应用层共享模块」）。非重复项：被 `stock_recommend_v2.py` / `deep_analyze_top10_v2.py` / `sync_fund_flow_v2.py` 直接 import，删除即断链
- **登记簿新增条目**（PRM 10-20）：7.3 增 `sync_hist_backfill.py`（运维·回补）、`sync_val_csv_backfill.py`（运维·回补）两行；新增 7.5 节登记 `v3_reader.py`（应用层·读取门面）。同步补一条口径尾注：`sync_hist_backfill.py` 直写 `valuation` / `capital_flow` 不落 CSV，是「CSV 为唯一事实来源」的唯一例外，仅限历史缺口回补
- **临时物清理**（PRM 10-30）：删除根目录 `_tmp_scan.txt`（21 B）、`._j1.xml`（1,087 B）、`._junit.xml`（8,472 B），均为 JUnit / 扫描残留、无业务引用；本轮探针 `_probe_tables.py` / `_probe_financials.py` 及输出 `data/tmp/_probe_tables.txt` / `data/tmp/_probe_fin2.txt` / `data/tmp/_pytest_v531.txt` 一并删除
- **`duckdb_guide.md` 表数口径订正（按实时核验，非照抄旧数）**：`information_schema.tables` 实查得 **23 张 `BASE TABLE` + 6 个 `VIEW`**。原 7.6 节「21 张表都有主键」已过期（4.6 节加入 `cb_bond_daily` 后应为 22），现改为「23 张表都有主键（22 张实表 + 1 张 0 行遗留表 `financials`）」；4 节总览补实时核验注：上表 22 张之外另有 1 张 **0 行遗留宽表 `financials`**（列 `symbol/report_date/roe/net_margin/gross_margin/revenue/net_profit/revenue_growth/eps/bps/debt_ratio/current_ratio`，主键 `(symbol, report_date)`，无写入方，已被 `financials_raw` 的 EAV 口径取代），不计入实表统计。6 个兼容视图与 §5 一致，无需改动
- **行数实测（同一次探针，2026-11-09）**：`bars_1d` 7,049,228 / `valuation` 7,718,923 / `financials_raw` 5,896,579 / `block_trade` 684,610 / `margin` 151,992 / `fund_flow_daily` 78,871 / `capital_flow` 77,846 / `cb_bond_daily` 1,241。与 §4 的 2026-11-03 快照差异源于 11-04～11-05 增量同步，属预期，未逐行改表内数字（避免用一次快照覆盖另一份快照）
- **验证**（PRM 30-10）：`python -m py_compile sync_hist_backfill.py sync_val_csv_backfill.py v3_reader.py` → 通过；`python -m pytest tests/ -q` → **215 passed in 52.50s**（与 v5.3.0 基线一致，删除 `sync_csv_to_duckdb.py` 未造成任何用例失败）
- **未做 / 建议项（未获授权，本轮不动）**：① `sync_val_csv_backfill.py` 的缺口清单 `TARGET_FILE = _target_val_backfill.txt` 落在仓库根目录且当前不存在，默认模式不可运行，仅 `--symbols` 可用 —— 违反 PRM 10-40 且属行为变更，需另行授权改到 `data/tmp/`；② 日常同步脚本（`sync_kline_tx.py` 等 20+ 个）仍只在 `data_pipeline.md` §4 登记、未进 `architecture.md` 7 章，属既有登记簿口径分裂；③ 库内 0 行遗留表 `financials` 建议 DROP（本轮只文档标注，不动 schema）

## v5.3.0 (2026-11-08) — 全仓 Python 代码注释体例统一为 AMM 6 段式（纯注释，零行为变更）

- **改动性质**：**只加注释与模块文档，不改一行逻辑、不改任何常量数值**。全部 169 个 Python 文件在改动前后 `pytest tests/` 均为 215 passed，`compileall -W error::SyntaxWarning` 零告警，可判定行为等价
- **统一体例**：每个文件模块头部固定 6 段 —— `【01 模块定位】`（层归属 / 上下游依赖 / 一句话原则）、`【02 作用与目的】`（对外契约逐条列举）、`【03 输入 / 输出】`（数据来源与落盘位置）、`【04 关键口径】`（单位、边界语义、容差、fail-closed 取值）、`【05 限制与已知缺陷】`（未覆盖分支、静默吞异常、口径张力）、`【06 维护指引】`（改哪里要同步改哪里 + 运行命令）
- **覆盖范围（169 文件，逐目录核验 `【01 模块定位】` 命中率 100%）**：`stockx/` 59（M1–M8 全分层）、`scripts/` 12、`data_manager/` 17、`analyzer/` 15、`portfolio/` 5、`reporter/` 3、`notifier/` 2、根目录 46、`tests/` 10
- **05 节重点登记的历史坑位**：各模块「`except Exception: pass` 静默吞异常」统一标注为已知缺陷；「判定逻辑唯一实现 + 薄壳适配」统一标注 SSM 25-60 口径一致性约束；`fill_na` 中位数填充与 SSM 10-10 fail-closed 的口径张力、`test_pipeline.py` 的 CLI 用例未调用真实 `main()`、`test_hard_constraints.py` 阈值断言与常量区双副本等，均在对应文件 05 节显式列出，避免后续排障重复踩坑
- **顺带修复**：`notifier/wecom.py` 模块头部含 `on\w+` 正则，Python 3.12 下触发 `SyntaxWarning: invalid escape sequence '\w'`；头部三引号加 `r` 前缀修复（不影响任何运行逻辑）
- **临时物清理**（PRM 10-30）：删除根目录未登记的历史日志 `_pytest_out.log`；`_check_constraints.py` / `_uzi_local_eval.py` / `_uzi_report.py` 为 `architecture.md` 7.3 已登记工具，按 PRM 10-40 保留原名
- **未做项**：`tests/` 目录无 `conftest.py`，重复夹具仍在各测试模块内各存一份（已在 `tests/__init__.py` 05 节登记，本轮不重构，避免超出授权范围）；M7 的 CPCV / `metrics.py`、M8 的 `factor_health` / `alerts` / `freshness` 仍无回归用例，属既有覆盖缺口，非本轮引入

## v5.2.9 (2026-11-06) — sync_cb_bond.py 新增历史日回补（`--date` / `--backfill`）

- **新增两种历史模式**（`sync_cb_bond.py`）：`--date YYYY-MM-DD` 单日回补；`--backfill` 自动扫描 `bars_1d` 交易日历中 `cb_bond_daily` 缺失的日子，从最早缺失日一路补到最新交易日，`--start` / `--end` 可指定区间、`--max-days` 可限单批次（分批后重跑即断点续跑，`INSERT OR REPLACE` 幂等无副作用）。三种模式互斥，`--apply` 才落库
- **历史日数据源切换为通达信盘后包**：`g4day/{yyyymmdd}.zip` 一次 HTTP 请求即含沪深全市场当日**不复权**收盘（`.cod` 代码表 150B/条 + `.md1` 行情块 512B/块），转债与正股同源同刻。相较原计划的腾讯日线逐只拉取（1,061 只 × 4 并发 + 域名冷却，实测跑不完且腾讯已触发 501 人机校验），单日耗时从分钟级降到秒级且完全规避风控
- **不复权是必要口径**：`bars_1d` 为前复权价，分红送股会把历史价折算，与未复权的转股价错配，导致转股价值与溢价率系统性偏差。盘后包为原始收盘，与转股价自洽；转股价值按 `100 / 转股价 × 当日正股收盘` 自算
- **降级链路**：盘后包下载失败或结构校验不通过（块长度不整除、代码表与行情块条数不对齐、有价记录过少）即判当日不可用，降级为「正股取 `bars_1d` + 转债取腾讯日线 `fqkline`（三域名轮转 + 501 冷却 60s）」，并在逐日输出中标注降级来源
- **缺失日扫描口径**：以 `bars_1d` 为交易日历、`cb_bond_daily` 已有日集合为已覆盖，取差集。起点默认取 `cb_bond_daily` 的 `MIN(date)`（转债数据自有覆盖起点），表为空时回退 `bars_1d` 最近 60 个交易日，避免一次性回溯十年
- **fail-closed**：未上市 / 已退市、无当日转债收盘、无转股价、无正股收盘，任一情形即跳过该只当日记录（不插值、不零填充），并在输出中按原因计数
- **实跑结果**：`--date 2026-11-03` dry-run 取到盘后包 52,099 条收盘价、有效 311 条；`--backfill --start 2026-10-27 --end 2026-11-05` dry-run 扫出 6 个缺失日（10-27/28/29/30、11-02、11-03），有效 1,857 条、**降级 0 天**（全部走盘后包）；`--apply` 写入 11-02（310 行）+ 11-03（311 行）共 621 行；同区间复跑输出「缺失交易日 0 天，无需回补」，行数不变（幂等验证通过）
- **库内现状**：`cb_bond_daily` 4 个交易日共 1,241 行（11-02 310 / 11-03 311 / 11-04 312 / 11-05 308），`conv_value` / `premium_pct` / `rating` 三列零空值
- **已知局限**：转股价 / 评级 / 剩余规模取东财元数据**当前**快照，历史上若发生转股价调整（分红送股触发），该日转股价值与溢价率会带偏差；属口径固有局限，不做伪造修正（SSM 25-71 已登记）
- **文档留痕**（PRM 10-10）：`docs/data_pipeline.md` 补三种模式命令块与脚本表；`docs/duckdb_guide.md` 数据流补一行、4.6 行数 312→1,241；`SCHEMA.md` 第 25 节补历史日口径段并同步统计行；`docs/architecture.md` 7.3 登记条目补历史模式；`.trae/rules/stock_screening.md` 25-71 补历史日口径（SSM-1.3）
- **验证**：`py_compile` 通过（`sync_cb_bond.py`）；幂等复跑与断点续跑均已实跑确认

## v5.2.8 (2026-11-06) — 行情数据补齐至 2026-11-05 收盘 + 估值同步列数缺陷修复

- **数据缺口回补**（本地库原有 2026-11-04 / 11-05 两日全量缺失）：
  - `bars_1d`：腾讯日 K 增量同步 5,362 只，`+10,429` 行（11-04 5,215 / 11-05 5,214，BSE 489 只按口径跳过）
  - `valuation`：11-05 由腾讯快照同步（5,226 行，PE/PB/总市值/流通市值/换手率/振幅全字段覆盖）；11-04 腾讯快照不可回溯，改由东财历史估值接口回补（5,221 行，仅 PE/PB/PS/PCF，市值类字段无历史源，按缺失处理不插值）
  - `fund_flow_daily`：11-05 东财 clist 全市场快照 5,563 行；11-04 由东财 `fflow/daykline` 逐股回补 5,229 行
  - `capital_flow`：11-04 5,229 行 / 11-05 5,235 行（由同日资金流明细映射，`main_inflow` / `main_outflow` 该源不提供，置空不补零）
  - `cb_bond_daily`：11-05 快照 308 行（在市 313 只中 5 只无当日转债日线，fail-closed 跳过）
- **bars_1d 成交额/换手率回补**（`repair_bars_gap.py --start 2026-11-04 --end 2026-11-05`）：腾讯日 K 不返回 `amount` 与 `turnover_rate`，导致两日该两列整列为空、C2/C6/C7 三条约束全市场 fail-closed（闸门通过数归零）。按既有口径回补：成交额取通达信盘后包（全市场精确值），换手率按 `volume × close / 流通市值 × 100` 由东财 `RPT_VALUEANALYSIS_DET` 流通市值自算；实测补 `amount` 10,429 行、`turnover_rate` 10,429 行，两日覆盖率 100%
- **估值同步脚本缺陷修复**（`sync_valuation_tx.py`）：`INSERT OR REPLACE INTO valuation` 未给显式列清单，而 `valuation` 实表 11 列（含 `ps_ttm` / `pcf_ttm`）、`SELECT` 只返回 9 列，DuckDB 报 `table "excluded" has 9 columns available but 11 columns specified` 直接失败。现补显式列清单（`symbol, date, pe_ttm, pb_mrq, total_mv, circ_mv, turnover_rate, pct_chg, amplitude`），未提供的两列由 DuckDB 默认填 NULL
- **估值转库脏行识别**（`sync_to_v3.py` 增量口径验证）：`a_valuation/*.csv` 有 12 只标的尾行把市值写进 `pe_ttm` / `pb_mrq`（如 `38.804531` 被当作日期解析失败），`_is_valid_valuation()` 已按「PE>1e5 且 PB>1e4」联合条件剔除，本轮实际 0 行漏网
- **验证结论**：`py_compile` 通过（`sync_valuation_tx.py` / `sync_kline_tx.py` / `sync_fund_flow_v3.py` / `sync_cb_bond.py` / `sync_to_v3.py`）；`python -m pytest tests/ -q` → **215 passed**（61.34s，含 `test_pool_not_empty_after_gate` 在 2026-11-05 基准日复跑通过）
- **闸门与榜单实跑**（基准日 2026-11-05）：硬约束入池 5,214 → 出池 696（淘汰 4,518）；规则表面命中 C1 1,659 / C2 128 / C3 2,550 / C4 2,765 / C5 3,064 / C6 5 / C7 379；可转债双低五条件全满足 8 只（温氏转债 48.5 / 国泰转债 47.0 / 上银转债 43.4 / 财通转债 41.3 / 兴业转债 35.2 / 牧原转债 33.5 / 新乳转债 33.4 / 长海转债 31.8）
- **未做项**：11-04 估值缺 `total_mv` / `circ_mv` / `turnover_rate` / `amplitude`（腾讯快照接口只给当日、东财历史估值接口不含市值字段），该日不可用于规模类约束 C3/C7 的横截面复算，需按 PRM 20-30 回退到 11-03 或改用其他日期基准

## v5.2.7 (2026-11-04) — 可转债双低策略落地（数据层 + 独立成榜）

- **新增同步脚本**（`sync_cb_bond.py`，登记 `architecture.md` 7.3）：东财 datacenter `RPT_BOND_CB_LIST` 取元数据（转债代码/简称/正股/转股价/转股价值/发行规模/评级/上市退市日）+ 腾讯 `qt.gtimg.cn` 批量取报价（价格 + 报价时间戳），合并写入 `cb_bond_daily`。默认 dry-run，`--apply` 落库，`--date` 指定快照日
- **东财接口坑位修复**：`RPT_BOND_CB_LIST` 若不带 `quoteColumns` 与 `quoteType="0"`，`TRANSFER_PRICE` / `TRANSFER_VALUE` / `TRANSFER_PREMIUM_RATIO` 三列全空、`CURRENT_BOND_PRICE` 为 `-`，无法用于双低计算。现按 `QUOTE_COLUMNS`（`f235` 转股价 / `f236` 转股价值 / `f2` 转债价格 / `f237` 溢价率）显式声明取列
- **快照日口径**：默认取腾讯报价时间戳的交易日，`禁止` 直接取 `datetime.today()` —— 否则盘中运行会把当日实时价标成上一交易日收盘。取不到时间戳时回退本地 `bars_1d` 最近交易日
- **溢价率本地自算**：`premium_pct = price / conv_value − 1`，`禁止` 直接采信外部溢价率字段（东财该字段在带 `quoteType` 前返回恒 100%，采信即全盘失真）。`double_low = price + premium_pct`
- **降级链路**：腾讯价格缺失 → 回退东财 `CURRENT_BOND_PRICE`；转股价值缺失 → 本地按「100 / 转股价 × 正股价」回算；两项仍缺即跳过该只（fail-closed）
- **表结构**（`stockx/m1_data/schemas.py` 的 `TABLE_CB_BOND_DAILY`，见 `SCHEMA.md` 第 25 节）：`symbol/date/name/stock_code/price/conv_price/conv_value/premium_pct/double_low/rating/remain_scale_yi`，主键 `(symbol, date)`
- **筛选实现**（`stockx/strategy_screens.py`）：新增 `screen_cb_double_low()` 与 `cb_table_exists()`；常量区新增 `CB_MAX_PRICE` / `CB_MAX_PREMIUM_PCT` / `CB_MAX_DOUBLE_LOW` / `CB_MIN_SCALE_YI` / `CB_SCALE_FULL_YI` / `CB_RATING_ORDER` / `CB_MIN_RATING` / `CB_GOOD_RATING`；评分权重 价格 35 / 溢价 40 / 规模 15 / 评级 10
- **独立成榜**（`stockx/strategy_screens.py` CLI）：股票基准日取 `bars_1d` 最新日、转债基准日单独取 `cb_bond_daily` 最新日（SSM 25-71，两表交易日不必同日）；`screen_all()` 以 `include_cb=False` 排除转债，转债榜单由 `screen_cb_double_low()` 单独产出（SSM 25-72），`禁止` 与股票池混池加分
- **日度编排接入**（`sync_all.py`）：`STEPS` 新增「可转债快照」步，固定以 `--apply` 执行（`sync_cb_bond.py` 默认 dry-run，若不传参流水线只会空跑）；`--csv-only` 时跳过该步（直写 DuckDB 与「不转 DB」语义冲突）
- **实跑结果**（`sync_cb_bond.py --apply`，快照日 2026-11-04）：东财转债元数据 1,066 条，其中在市 313 只；腾讯报价覆盖 312 / 313；有效记录 312 条（价格与转股价值齐全）；转债价格区间 70.99~588.42 元，溢价率 −0.1%~421.9%，双低值 90.2~634.4；价格≤120 元 86 条、双低值≤140 共 22 条；评级覆盖 312/312
- **榜单结果**（`screen_cb_double_low()`，五条件全满足 8 只，按得分排序）：国泰转债 127040（50.5）/ 温氏转债 123107（48.8）/ 上银转债 113042（47.5）/ 财通转债 113043（41.7）/ 兴业转债 113052（38.3）/ 牧原转债 127045（32.0）/ 新乳转债 128142（31.2）/ 长海转债 123091（27.4）
- **文档留痕**（PRM 10-10 / 10-20）：`SCHEMA.md` 新增第 25 节 `cb_bond_daily`（列定义 + 建表 SQL + 口径约束）并更新统计行；`docs/duckdb_guide.md` 新增 4.6 可转债表、数据流图补一行、实表数 21→22；`docs/data_pipeline.md` 补脚本清单 / 目标表映射 / 流水线顺序；`docs/architecture.md` 7.3 登记 `sync_cb_bond.py`；`.trae/rules/stock_screening.md` 新增 SSM 25-70～25-72
- **验证**：`py_compile` 通过（`sync_cb_bond.py` / `strategy_screens.py` / `m1_data/schemas.py` / `top10_recommend.py` / `sync_all.py`）；`python -m pytest tests/ -q` → **215 passed**（0 失败，23.16s / 二次复跑 23.71s）

## v5.2.6 (2026-11-04) — 新增趋势跟随 / 红利低估值两条高优先级策略 + 年报历史补齐

- **策略筛选层**（`stockx/strategy_screens.py`）：`screen_dividend()` 由原「高股息 + 派息率」口径重写为**红利低估值**七条件闸门（全满足才入选，任一关键字段缺失即淘汰，fail-closed 见 SSM 10-10）：① 股息率≥`DIV_MIN_YIELD_PCT`(4.0%)；② 最近 `DIV_CONTINUITY_YEARS`(3) 个完整年度连续现金分红；③ PE 处 `DIV_PE_QUANTILE_YEARS`(5) 年分位 <`DIV_MAX_PE_QUANTILE_PCT`(30%) 且样本≥`DIV_MIN_PE_SAMPLES`；④ 最近年报 经营现金流/净利润 ≥`DIV_MIN_OCF_TO_NP`(1.0)；⑤ 近 `DIV_ROE_YEARS`(5) 年 ROE 标准差 <`DIV_MAX_ROE_STD_PCT`(5pct) 且年度样本≥`DIV_MIN_ROE_SAMPLES`(5)；⑥ 资产负债率 <`DIV_MAX_DEBT_RATIO_PCT`(60%)，`DIV_FINANCE_INDUSTRIES` 豁免；⑦ 换手 <`MAX_TURNOVER_PCT` 且 0<PE、0<PB
- **策略标识重命名**：`dividend` → `dividend_low_valuation`（`STRATEGY_LABELS` / `screen_all()` / `hits_by_symbol()` 同步）；旧派息率口径常量（`DIV_MIN_YEARS_PAID` / `DIV_MAX_PE` / `DIV_MAX_PB` / `DIV_MAX_PAYOUT_PCT` / `DIV_YEARS_FULL` / `DIV_PAYOUT_GOOD_PCT`）删除，改由分位/现金流/ROE 口径替代
- **高优先级配置**：`STRATEGY_PRIORITY_BASE` = 红利低估值 12.0 / 趋势跟随 8.0，`STRATEGY_PRIORITY_SCORE_WEIGHT`=0.04，`STRATEGY_PRIORITY_MAX` 由 12.0 上调至 16.0（原上限会把红利低估值恒等于 12.0，策略分失去区分度；上调后区间为红利 12.0~16.0、趋势 8.0~12.0，保证红利始终优先）
- **推荐引擎接入**（`top10_recommend.py` v2.2）：硬约束闸门之后跑 `screen_all(symbols=candidates, include_cb=False)`，Part 4 总分追加 `strategy_bonus_for()`；新增 Part 4-B「策略命中明细」段（各策略命中数、策略分、加分、命中理由）；Part 4 理由列前置 `[红利低估值86]` / `[趋势跟随99]` 标记
- **筛选器适配**（`stockx/m2_universe/filters/dividend_low_vol.py`）：docstring 与 `description` 同步为七条件口径，判定仍统一委托 `screen_dividend()`（SSM 20-40 口径一致性）
- **数据维度补齐**（`scripts/sync_financial_history.py`，新增并登记 `architecture.md` 7.3）：原 `financials_raw` 仅约 8 个报告期（约 2 年），无法计算近 5 年 ROE 标准差。脚本以红利候选池（股息率≥4% + 近3年连续分红）为口径，按新浪财经 `num=24` 拉取 6 年三表，`INSERT OR IGNORE` 落库；支持 `--apply` / `--date` / `--limit`。**实跑结果**：候选池 305 只，全部补齐至 ≥5 个年度报告期，累计写入约 81.7 万行科目明细
- **对账口径调整**（`tests/test_migration_parity.py`）：`financials_raw` 标记 `superset=True` —— 迁移后由本脚本继续补录更早年度科目，目标行数必然多于冻结的 SQLite 快照（5,896,579 vs 5,296,469），docstring 同步补充说明
- **遗留数据缺陷修复**：`valuation` 表 1 行脏估值（symbol=000016、date=2026-10-29、pe_ttm=5.92e9、pb_mrq=3.93e9，市值被写入 PE/PB 列）已删除，`test_valuation_has_no_dirty_rows` 由长期失败转为通过
- **筛选结果实测**（2026-11-03 全市场）：趋势跟随命中 38 只（首位 601857 中国石油 策略分 99.8）；红利低估值命中 39 只（首位 600351 亚宝药业 策略分 86.1，股息率 7.87%、PE 分位 1.4%、ROE 5 年均 7.2%/标准差 2.8pct、经营现金流/净利润 1.91、负债率 15%）
- **端到端实跑**（`python top10_recommend.py`，基准日 2026-11-03）：候选池 5,020 → 硬约束出池 763（淘汰 4,257）；闸门后策略命中 趋势跟随 17 只 / 红利低估值 6 只（SSM 00-30：未过闸标的不参与策略加分，故少于全市场口径的 38/39）。最终 TOP10 中 **6 席来自策略加分**：中国中车（红利 47→总分 91.5，第 3）、东航物流（趋势 76→89.6，第 4）、中国铝业（红利 55→89.4，第 5）、越秀资本（红利 75→89.1，第 6）、益丰药房（趋势 92→87.2，第 9）、密尔克卫（趋势 95→87.2，第 10）；终检 `[硬约束] 终检通过: 10 只输出标的全部合规`
- **验证**：`py_compile` 通过（`strategy_screens.py` / `dividend_low_vol.py` / `trend_follower.py` / `sync_financial_history.py` / `top10_recommend.py` / `test_migration_parity.py`）；`python -m pytest tests/ -q` → **215 passed**（0 失败）

## v5.2.5 (2026-11-04) — 全市场重新推荐（HC-2.0 + UZI，数据基准 2026-11-03）

- **数据基准**：2026-11-04 本地库无数据（`bars_1d` / `valuation` / `capital_flow` 当日 0 行），按 PRM 20-30「90 日回退」取最近完整交易日 2026-11-03（5,215 只）
- **硬约束闸门（HC-2.0）**：入池 5,020 → 出池 763，淘汰 4,257 只（84.8%）；表面命中（多约束叠加未去重）C1 1,494 / C2 95 / C3 2,158 / C4 2,469 / C5 2,974 / C6 9 / C7 437，去重口径见 SSM 40-10
- **综合 TOP10（7 维加权 + 价值 + 跨维奖金）**：奥飞娱乐 92.8 / 大西洋 92.6 / 恩捷股份 88.6 / 中国石化 87.3 / 新北洋 87.0 / 九安医疗 85.8 / TCL科技 84.6 / 中国船舶 83.9 / 五洲新春 83.9 / 天华新能 83.6
- **UZI 66 人共识排名**：中国船舶 29.2 / TCL科技 20.5 / 九安医疗 15.9 / 中国石化 12.1 / 天华新能 11.5 / 新北洋 8.6 / 大西洋 8.4 / 奥飞娱乐 8.3 / 恩捷股份 8.0 / 五洲新春 7.3
- **建模失效**：10 只 LBO IRR 截面标准差 0.00pct（区间 21.6%~21.8%），整批判 `invalid` 剔除 LBO 结论；恩捷股份另剔除 2 张依赖失效模型的评委票
- **口径疑点（建议项，未改判定）**：HC-2.0 C5 的 MA200 斜率用「MA200 与第 201-300 日区块均值」对比（`MA_SLOPE_LOOKBACK=100`），对「价在 MA200 下方但过去一年涨幅大」的标的（如 002812 恩捷股份）判为 Stage1 放行，而 UZI 独立阶段判定为 Stage4，两者结论不一致；属既有 HC-2.0 设计，本次未改动，调整需走 SSM 40 变更程序
- **产出**：`data/_top10_report.txt`、`data/_uzi_review/uzi_eval.json`、`data/_uzi_review/uzi_eval_report.md`（均已在 `docs/architecture.md` 7.4 登记）
- **验证**：本次为数据/分析产出刷新，未改动任何产品代码，故不触发 py_compile / pytest 门禁；输出已落 `data/` 正式文件

## v5.2.4 (2026-11-04) — 新增 Markdown 源码围栏规则（项目级 + 全局级）

- **PRM 10-50 新增**（`.trae/rules/project_rules.md`）：用户要求「markdown 源码格式」输出时，外层围栏 `必须` 用四个及以上反引号、内层嵌套代码块保持三个；`禁止` 内外同长度围栏。理由：CommonMark 以「长度不小于开启围栏的反引号序列」为闭合条件，内外同为三个时内层第一个代码块会提前闭合外层，其后内容溢出到正文渲染
- **备用方案**：内层改用四空格缩进代码块（兼容性最好），同一篇文档禁止混用两种内层形态；仅含行内代码的普通答复不受约束
- **全局规则同步**（`C:\Users\Administrator\.trae\rules\project_rules.md`）：新增 `## Markdown Source Output (fence nesting)` 章节，内容与 PRM 10-50 一致，对所有项目生效；原 `Terminal Management` 章节保持不动
- **修订记录**：PRM 40 章追加 PRM-1.1 行
- **验证**：全局规则文件写入后回读确认 15 行、1,118 字节、无 BOM、章节顺序完整；项目规则 10-50 条目与 40 章修订行均已落盘

## v5.2.3 (2026-11-04) — 四标的专项 UZI 评估（中国船舶 / 九安医疗 / 柳工 / 爱尔眼科）

- **数据基准**：本地 DuckDB 最新交易日 2026-11-03（`bars_1d` / `valuation` / `capital_flow` 三表同源同日）；财务最新报告期 2026-09-30；`margin` 2026-11-02；`holder_number` 2026-10-31
- **闸门结果**（HC-2.0）：600150 通过、002432 通过、000528 违反 C5（Stage 4 下跌期）、300015 违反 C5（Stage 4 下跌期）
- **UZI 共识**：600150 29.2 / 300015 20.8 / 002432 15.9 / 000528 12.7；基本面分：002432 65.7 / 600150 62.8 / 300015 62.2 / 000528 61.6
- **建模失效**：4 只 LBO IRR 全部 21.7%、截面标准差 0.00pct，整批判 `invalid` 并剔除对应结论（SSM 30-10）；DCF 未触发失效，但 002432（净利来自公允价值变动、OCF −1.14 亿）与 000528（FCF −0.47 亿）的 DCF 安全边际经核验不可采信，已在报告中标注
- **口径修正（评估脚本侧）**：`build_basic` 由陈旧的 `stock_snapshot` 改为取 `bars_1d` / `valuation` 最新交易日；`build_financials` 的 `adj_factors.cash_div` 由「每 10 股派现」按 ÷10 折算为每股分红，修正原 10 倍高估
- **产出**：`data/_uzi_review/uzi_eval_4stocks.json`、`data/_uzi_review/uzi_eval_4stocks_report.md`，两者已补入 `docs/architecture.md` 7.4 正式产出表
- **清理（未执行）**：根目录 `_` 前缀临时文件删除动作再次经用户当场取消，保留原状；现存 178 个 = 175 个待清理 + 3 个已登记工具

## v5.2.2 (2026-11-04) — 运维脚本去 `_` 前缀并登记，根目录临时文件清零

- **12 个运维工具转正**（PRM 10-40：新长期文件禁用 `_` 前缀），全部登记进 `docs/architecture.md` 新增的 7.3「运维工具」表：
  - 回补：`backfill_bars_range.py`、`backfill_kline_history.py`、`fill_kline_gaps.py`、`repair_bars_gap.py`
  - 同步/口径：`sync_valuation_dc.py`（原 `_sync_val_dc.py`）、`fix_bse_scope.py`
  - 编排/监控：`run_after_backfill.py`、`monitor_sync.py`
  - 诊断/核对：`net_check.py`、`find_hist_gap.py`、`verify_val_backfill.py`
  - 数据源：`fetch_ipo_list.py`（由 `_probe_ipo.py` 转正，原脚本仅写根目录 `_ipo_list.json`）
- **引用同步**：脚本内 docstring / 用法示例 / `sys.argv` / `subprocess` 调用参数全部改为新文件名；`monitor_sync.py` 与 `run_after_backfill.py` 对彼此的引用一并更新
- **产物路径迁出根目录**（PRM 10-30）：`_ipo_list.json` → `data/ipo_list.json`（登记为数据缓存）；`_hist_gap_codes.json` → `data/tmp/hist_gap_codes.json`；`net_check.py` / `verify_val_backfill.py` 的输出从根目录 `_out_*.txt` 改为 `data/tmp/*.log`，并补父目录创建
- **清理（未执行）**：根目录 161 个历史临时文件（探针、一次性冒烟、调试输出、旧日志）删除动作经用户当场取消，本轮保留原状；根目录 `_` 前缀文件现存 164 个 = 161 待清理 + 3 个已登记工具（`_check_constraints.py` / `_uzi_local_eval.py` / `_uzi_report.py`，PRM 10-40 历史命名保留）
- **验证**：12 个运维工具 `py_compile` 全部通过（`COMPILE_EXIT=0`）；`python -m pytest tests/ -q` 结果为 `1 failed, 214 passed in 24.19s`，唯一失败项为 `test_migration_parity.py::test_valuation_has_no_dirty_rows`（`valuation` 表残留 1 行脏估值：symbol=000016、date=2026-10-29、pe_ttm=5.92e9、pb_mrq=3.93e9，即测试 docstring 早已标注的 10-29 CSV 脏数据），与本次文件治理无关，属遗留数据缺陷，待单独修复

## v5.2.1 (2026-11-04) — UZI 复核切换至 HC-2.0 新 TOP10

- **`_uzi_local_eval.py`**：`CODES` 由上一轮名单切换为 HC-2.0 闸门后的新 TOP10（002292/600558/002812/600028/002376/002432/000100/600150/603667/300390）
- **`_uzi_report.py`**：修复 `stockx_rank` 硬编码上一轮代码导致 `TypeError: unsupported operand type(s) for -: 'NoneType' and 'int'`；改为从 `_uzi_local_eval.CODES` 单一来源取排名顺序（符合 SSM 20-40 口径一致性），并对缺席标的降级为 `—`
- **建模失效检测首次整批触发**：10 只标的 LBO IRR 区间仅 21.6%~21.8%（截面标准差 0.05pct），判定 LBO 模型无区分度，10 只全部打 `invalid`；恩捷股份另有 DCF 内在价值 -5.95 单独失效；共剔除 2 张依赖失效模型的评委票（恩捷股份共识 9.0 → 8.0）
- **UZI 共识排名**：中国船舶 29.2 / TCL科技 20.5 / 九安医疗 15.9 / 中国石化 12.1 / 天华新能 11.5 / 新北洋 8.6 / 大西洋 8.4 / 奥飞娱乐 8.3 / 恩捷股份 8.0 / 五洲新春 7.3
- **结果**：`py_compile` 通过；`215 tests, 1 failure`（失败项为既有的 `test_valuation_has_no_dirty_rows`，与本次改动无关）

## v5.2.0 (2026-11-04) — 硬约束扩容 C1–C7 + 规则手册化

- **硬约束 HC-2.0**：`stockx/hard_constraints.py` 由 3 条扩至 7 条，新增 C4 估值分位（PE 5年分位 90% + PB 5.0，深度价值豁免）、C5 趋势阶段（Weinstein Stage 4 否决）、C6 量能结构（换手≥10% 且 量比≥5 禁入）、C7 中小盘流动性（50~80 亿区间要求 20 日均成交额>1 亿）；新增字段全部带默认值保持位置参数兼容
- **闸门实测**（2026-11-03 全市场）：入池 5,020 → 出池 763，淘汰 4,257 只（84.8%）；唯一主因归因 C1 1,494 / C3 1,216 / C5 796 / C4 639 / C7 56 / C2 54 / C6 2
- **评分侧调节**：`stock_screener_v3.py` 资金流因子新增「换手率下限 + 估值分位上限」双条件打折；换手率×量比改为联合分档 `volume_regime_score()`；净利率>40% 或投资收益占比>30% 自动切 PB+股息率口径（`load_valuation_mode()` / `dividend_yield_pct()`）
- **建模失效检测**：`_uzi_local_eval.py` 新增 DCF≤0 与 IRR 方差趋零双重判定，失效模型从评委裁决中剔除并重算共识；补截面方差检测（全样本 IRR 标准差 0.03pct → 整批 invalid）；剔除逻辑改为幂等累加
- **文档治理**：规则文件按 AMM 体例重写为两份手册 —— `.trae/rules/project_rules.md`（PRM 工程规则）+ `.trae/rules/stock_screening.md`（SSM 选股规则）；`docs/architecture.md` 新增第 7 章「永久文件登记簿」
- **结果**：`tests/test_hard_constraints.py` 56 项全绿；TOP10 端到端 10 只输出全部过终检

## v5.1.1 (2026-11-03) — 对账口径修正

- `tests/test_migration_parity.py` 的 `margin` 由精确相等改为 `superset=True`：迁移后该表由 `sync_margin_official.py` 继续补录，目标比冻结的 SQLite 快照多出后续交易日（2026-10-29 的 1,861 行）
- 结果：159/159 测试全通过（72 核心 + 87 对账）

## v5.1.0 (2026-10-31) — 资金流切新浪备用源

- **故障**：东财 `push2` / `push2his` / `push2delay` 全主机分片 IP 级封禁（`RemoteDisconnected`），clist 与 fflow 同时失效，`sync_fund_flow_v3.py` 链路中断
- **方案**：新增 `sync_fund_flow_sina.py`，走新浪 `MoneyFlow` 双端点（`ssi_ssfx_flzjztj` 当日四档买卖额 + `ssl_qsfx_zjlrqs` 日度历史），10 线程全市场 5,715 只 126 秒完成
- **落盘链路**：原始 JSON → `data/tmp/fund_flow_sina/<日期>/<code>.json` → 追加 CSV（`fund_flow_v3` / `a_capital_flow`）→ UPSERT `fund_flow_daily` + `capital_flow` → SQLite 镜像
- **结果**：5,574 只拿到 2026-10-30 数据、136 只无数据、0 失败；`fund_flow_daily` 600 → 11,006 行，`capital_flow` 3,261 → 8,840 行
- **文档**：`docs/fund_flow_sync_guide.md` 新增新浪字段映射与子域级封禁排查结论

## v5.0.0 (2026-10-30) — SQLite → DuckDB 全量迁移

- 主存储切换为 `data/db/stockx.duckdb`，`stockx/db.py` 成为全项目唯一数据库入口
- 表/列重命名：`daily_kline`→`bars_1d`、`daily_valuation`→`valuation`、`margin_trading`→`margin`、`stock_info`→`securities`、`financial_data`→`financials_raw`、`dividend_history`→`adj_factors`；列 `code`→`symbol`
- `stockx/m1_data/views.py` 提供 6 个旧表名兼容视图（`daily_kline` / `weekly_kline` / `daily_valuation` / `margin_trading` / `stock_info` / `ff_daily`），旧脚本查询无需修改
- 写入侧全量改造：`sync_to_v3.py`、`sync_kline_tx.py`、`sync_valuation_tx.py`、`sync_margin_szse.py`、`sync_margin_retry.py`、`scripts/` 全部同步脚本
- 批量写入改为 pandas `register()` + `INSERT OR IGNORE/REPLACE`，替代逐行 `executemany`
- 估值脏数据拦截：`sync_to_v3.py` 新增 `_is_valid_valuation()`
- `data_manager` 旧 SQL 存储层改用独立 `stockx_legacy.db`，`stockx_v3.db` 转为只读迁移参照
- 新增 `tests/test_migration_parity.py`（87 项）逐表对账

## v4.1.0 (2026-10-29) — PEG 修复 + 数据链路对齐

- PEG v4 修复 schema 漂移，JOIN `daily_kline` + `daily_valuation` 双表取数
- 清理 10-27 指数数据污染，CSV 层重新同步
- `turn IS NOT NULL` 约束放宽为仅要求 `pct_chg IS NOT NULL`（兼容腾讯 API 换手率缺失）
- 链路全通：K线(10-29) → 估值(10-28) → PEG(10-29) → 热点(10-29)
- 测试 72/72 通过

## v4.0.0 (2026-10-29) — M1-M8 金字塔架构重构

- 完整 TDD 红→绿→重构：72 测试、7 层模块
- as_of 全链路强制守卫（look-ahead bias 防护）
- YAML 声明式配置 + 注册表驱动
- 行业中性组合优化 + M5/M6 边界分离
- PBO / DSR / CPCV 过拟合检测
- 可观测性五件套（拥挤度 / 行数守恒 / 权重偏差 / 因子健康 / 数据新鲜度）
- Protocol 契约驱动，模块间零隐式依赖

## v3.3.0 (2026-10-29) — L1 数据层架构重构

- pytdx TCP 直连为主通道，多源降级
- 本地复权因子维护
- 存活偏差在数据层处理（`list_status` 字段）

## v3.2.0 (2026-10-28) — 数据源升级

- 日K线切换腾讯财经 API（无 IP 限流）
- 融资融券切换 AKShare SSE/SZSE
- 新增 `hsgt_flow` 沪深港通北向资金表

## v3.1.0 (2026-10-26) — 全自动流水线

- `sync_all.py` 一键全量同步
- `sync_to_v3.py` 按日期增量
- `stockx.db` 退役

## v3.0.0 (2026-10-26) — 统一数据架构

- `stockx_v3.db`（30 表 / ~14M 行 / 3NF）
- `v3_reader.py` 统一读取层