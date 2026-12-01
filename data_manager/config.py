"""data_manager/config.py — v3 数据层全局配置（路径 / 批处理 / 限流 / 网络）

【01 模块定位】
  层归属：v3 架构「数据域」配置中心（data_manager 子系统的唯一配置源）。
  上游依赖：无（仅标准库 pathlib）。
  下游引用：`data_manager/core.py`、`data_manager/updater.py`、
            `data_manager/sources/*`、`data_manager/storage/*`。
  一句话原则：**本文件只放常量，不含任何逻辑、不产生任何副作用。**

【02 作用与目的】
  集中三类配置，避免散落魔数（PRM 20-40）：
    1. 路径：项目根、数据目录、CSV 目录、旧版 SQLite 路径、更新元数据文件。
    2. 批处理与重试：默认起始日、批大小、请求间隔、重试次数与退避。
    3. 限流与网络：各数据源最小请求间隔、akshare 分页间隔、tushare 频率上限、
             SSL 校验与环境代理开关。

【03 输入 / 输出】
  无输入；输出模块级常量（全部大写），被下游以 `from .config import X` 直接引用。

【04 关键口径】
  - `BASE_DIR` = 本文件上两级（即项目根），**所有路径由它派生**，
    禁止在下游硬编码路径（PRM 20-10 的同源要求）。
  - `DB_PATH` 指向 `data/db/stockx_legacy.db`（**旧版 SQLite**），
    与 M1 层的 DuckDB（`data/db/stockx.duckdb`）是**两套库**，不可混用。
  - `SOURCE_MIN_INTERVALS` 是「每源最小调用间隔（秒）」，
    数值越低越激进，越低越易触发反爬（PRM 20-20 源优先级配套约束）。
  - `TUSHARE_MAX_PER_MINUTE_FREE` / `_2000` 对应免费 / 2000 积分两档配额。
  - `VERIFY_SSL=True`、`TRUST_ENV=False`：默认严格校验、忽略环境代理变量。

【05 限制与已知缺陷】
  - **双库并存未收敛**：本文件的 `DB_PATH`（legacy SQLite）与 M1 的 DuckDB
    指向不同文件，容易误连（排障时须先确认读的是哪个库）。
  - **限流参数是静态常量**：无自适应退避，被限流后只能靠上层重试，
    无法根据响应码动态降速。
  - **`REQUEST_DELAY` / `RETRY_*` 与 `SOURCE_MIN_INTERVALS` 语义重叠**：
    前者是通用兜底，后者是分源精细控制，实际生效值取决于调用方用哪个，
    无统一「取更严者」的合并逻辑。
  - **`STORAGE_FORMATS` 只声明可选值**，不做合法性校验，
    传错值会在存储层才报错。
  - **无环境区分**（dev / prod）：路径与限流不能按环境覆盖，只能改源码。

【06 维护指引】
  - 新增数据源 → 必须同时在 `SOURCE_MIN_INTERVALS` 登记最小间隔，
    并在 `schemas.py` 的 `source_preference` 中给出优先级位置。
  - 调限流 → 只改本文件常量，禁止在 `sources/*` 内写死 `time.sleep(n)`。
  - 若后续统一到 DuckDB → 应删除本文件 `DB_PATH` 并全量改引用，
    避免「同一概念两个常量名」的长期混淆。
"""
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径区：全部由 BASE_DIR 派生（禁止下游硬编码）
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CSV_DIR = DATA_DIR / "csv"
DB_DIR = DATA_DIR / "db"
# 旧版 SQLite 库（与 M1 层 DuckDB 不同源，见模块 05 节）
DB_PATH = DB_DIR / "stockx_legacy.db"
UPDATE_META_PATH = DATA_DIR / "update_meta.json"

# ---------------------------------------------------------------------------
# 批处理与重试区
# ---------------------------------------------------------------------------
DEFAULT_START_DATE = "2020-01-01"
BATCH_SIZE = 50
REQUEST_DELAY = 0.3
RETRY_ATTEMPTS = 3
RETRY_DELAY = 1.0

# 可选存储后端（仅声明，不做校验）
STORAGE_FORMATS = ["csv", "sql"]

# ============================================================================
# Rate Limiting (per-source, per the multi-source analysis)
# 每源最小调用间隔（秒）：数值越小越激进、越易触发反爬
# ============================================================================
SOURCE_MIN_INTERVALS = {
    "akshare": 1.0,
    "tushare": 0.6,
    "baostock": 0.5,
    "eastmoney": 0.3,
    "easy_tdx": 0.1,
    "yfinance": 0.5,
}

AKSHARE_PAGE_INTERVAL = 1.0

# tushare 配额两档：免费 / 2000 积分
TUSHARE_MAX_PER_MINUTE_FREE = 50
TUSHARE_MAX_PER_MINUTE_2000 = 200

# ============================================================================
# Network resilience
# VERIFY_SSL=True 严格校验；TRUST_ENV=False 忽略环境代理变量
# ============================================================================
TRUST_ENV = False
VERIFY_SSL = True