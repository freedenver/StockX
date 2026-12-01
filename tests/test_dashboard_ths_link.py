"""tests/test_dashboard_ths_link.py — 同花顺外链生成与前端兜底的回归测试

【01 模块定位】
  层归属：验证域 · 应用层展示出口 `dashboard.py` 的 `ths_url()` 与 `dashboard_web/index.html`。
  上游依赖：`pytest`、`dashboard`（根目录模块）、`stockx.db`（真实库冒烟）。
  下游引用：被 `pytest tests/` 收集；改动外链映射或前端按钮逻辑时以此文件为门禁。
  一句话原则：**沪 17 / 深 33 / 北交所走个股页，三条分支任何一条被改坏都必须在这里报错。**

【02 作用与目的】
  1. 分支层：沪市 → `marketId=17`、深市 → `marketId=33`、北交所 → `stockpage.10jqka.com.cn/{code}/`；
  2. 兜底层：`market` 缺失或未知（如 `NULL` / `'XX'`）时以代码 `6` 开头判沪市、其余判深市；
  3. 优先级：北交所代码前缀 `4/8/92` 优先于 `market` 字段（防上游把 BJ 错标成 SZ 时静默落死链）；
  4. 一致性：`stock_detail()` 返回体的 `ths_url` 必须与 `ths_url()` 同源，不允许前端再自算 `marketId`；
  5. 前端兜底：`index.html` 必须消费 `d.ths_url`，且 `window.open` 被拦截时有提示。

【03 输入 / 输出】
  输入：纯函数入参（代码 + market 字符串）；真实库 `data/db/stockx.duckdb`（不存在则 skip）。
  输出：断言结果。

【04 关键口径】
  - 北交所 `marketId` **无公开可靠取值**，故一律不猜数字，改走不依赖 `marketId` 的个股页；
  - 沪市 `688981`（科创板）属 SH，仍取 `17`，不因板块细分另开分支。

【05 限制与已知缺陷】
  - 只校验 URL 字符串形态，不发起网络请求（外链可达性需人工点击确认）；
  - 真实库冒烟只取 1 只沪市标的，避免拖慢全量回归。

【06 维护指引】
  - 改映射：先改 `dashboard.py` 顶部 `_THS_*` 常量区，再同步本文件 `CASES`；
  - 运行：`python -m pytest tests/test_dashboard_ths_link.py -q`。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from dashboard import stock_detail, ths_url
from stockx.db import DB_PATH, connect

_ROOT = Path(__file__).resolve().parent.parent
_INDEX = _ROOT / "dashboard_web" / "index.html"

ANALYSIS = "https://search.10jqka.com.cn/stock-analysis?stockCode={code}&marketId={mid}"
STOCKPAGE = "http://stockpage.10jqka.com.cn/{code}/"

CASES = [
    ("600600", "SH", ANALYSIS.format(code="600600", mid=17)),
    ("688981", "SH", ANALYSIS.format(code="688981", mid=17)),
    ("000001", "SZ", ANALYSIS.format(code="000001", mid=33)),
    ("300750", "SZ", ANALYSIS.format(code="300750", mid=33)),
    ("920001", "BJ", STOCKPAGE.format(code="920001")),
    ("833819", None, STOCKPAGE.format(code="833819")),
    ("430047", None, STOCKPAGE.format(code="430047")),
    ("600600", None, ANALYSIS.format(code="600600", mid=17)),
    ("000001", None, ANALYSIS.format(code="000001", mid=33)),
    ("600600", "XX", ANALYSIS.format(code="600600", mid=17)),
    ("000001", "XX", ANALYSIS.format(code="000001", mid=33)),
    ("600600", "", ANALYSIS.format(code="600600", mid=17)),
]


@pytest.mark.parametrize("code,market,expected", CASES)
def test_ths_url_branches(code, market, expected):
    assert ths_url(code, market) == expected


@pytest.mark.parametrize("code,market", [("833819", "SZ"), ("430047", "SH"), ("920001", "SZ")])
def test_bj_prefix_beats_market_field(code, market):
    assert ths_url(code, market) == STOCKPAGE.format(code=code)
    assert "marketId" not in ths_url(code, market)


@pytest.mark.parametrize("code", ["600600", "688981", "000001", "300750", "920001", "833819"])
def test_url_is_non_empty_and_code_embedded(code):
    url = ths_url(code, None)
    assert url.startswith("http")
    assert code in url


def test_frontend_uses_backend_url_and_has_popup_fallback():
    html = _INDEX.read_text(encoding="utf-8")
    assert "d.ths_url" in html, "前端必须消费后端返回的 ths_url"
    assert "window.open(ths" in html, "前端必须用 ths_url 打开外链"
    assert "拦截" in html, "window.open 被拦截时必须有提示"
    assert "marketId=" not in html, "前端不得再自算 marketId（映射唯一真相源在后端）"


@pytest.mark.skipif(not DB_PATH.exists(), reason="DuckDB 库不存在")
def test_stock_detail_payload_carries_ths_url():
    with connect(read_only=True) as conn:
        row = conn.execute(
            "SELECT symbol, market FROM securities WHERE market IN ('SH', 'BJ') "
            "ORDER BY CASE market WHEN 'SH' THEN 0 ELSE 1 END, symbol LIMIT 1"
        ).fetchone()
    if not row:
        pytest.skip("securities 表无沪深/北交所标的")
    symbol, market = str(row[0]), row[1]
    payload = stock_detail(symbol)
    assert payload["ths_url"] == ths_url(symbol, market)
    assert payload["basic"]["market"] == market