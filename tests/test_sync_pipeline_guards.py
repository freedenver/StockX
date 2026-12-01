"""tests/test_sync_pipeline_guards.py — 数据同步链路守卫回归测试

【01 模块定位】
  层归属：验证域 · 运维编排入口 `sync_all.py` 与三个同步脚本的口径守卫。
  上游依赖：`pytest`、`importlib`（加载根目录模块）、`stockx.m1_data.schemas`
            （校验 `lhb_detail` 落库列）。
  下游引用：被 `pytest tests/` 收集；改动同步链路取数源或守卫常量时以此文件为门禁。
  一句话原则：**流水线可以换源，但不能换回「会污染数据」的那三个脚本，
  也不能让「静默跳过」重新出现。**

【02 作用与目的】
  锁定 v5.5.11 的六项修复，防止被后续改动悄悄回退：
    1. `sync_all.py` 的 `STEPS` 不含三个已淘汰取数源，且含四个替换后的脚本；
    2. `DATE_STEPS` / `KLINE_STEPS` 必须是 `STEPS` 的子集（否则步骤永不被调度）；
    3. 脚本缺失必须判失败（fail-closed），不能误报「无需执行」；
    4. `sync_kline_v2.py` 必须有复权口径前置拦截且以退出码 2 拒绝；
    5. `sync_kline_tx.py` 必须区分 `skip_already` / `skip_no_data` 并落缺口清单；
    6. `sync_all_eastmoney.py` 必须做检查点任务名归一化与原子写；
    7. `sync_lhb_detail.py` 的 `seq` 必须确定性生成，落库列与 schema 一致。

【03 输入 / 输出】
  输入：仓库源码文本（**不 import 无 `__main__` 保护的脚本**，避免触发真实同步）、
        `sync_lhb_detail.build_rows()` 的纯函数调用。
  输出：断言结果。

    8. `sync_kline_tx.py` 的 CSV 追加必须是 `.tmp` + `os.replace` 原子写。

【04 关键口径】
  - **不用 import 加载** `sync_kline_v2.py` / `sync_kline_tx.py` /
    `scripts/sync_all_eastmoney.py` —— 三者均为「顶层直接执行」结构，
    import 会真的跑全量同步或清空日志。对它们只做**源码文本断言**；
  - **例外：原子写函数用 `ast` 提取后 `exec`**（`TestKlineTxAtomicCsv`）：
    只取 `_serialize_rows` / `_atomic_append_csv` 两个 `FunctionDef` 节点
    重新编译执行，所需全局只有 `csv` / `io` / `os` / `Path`，
    **完全不触碰模块顶层代码**，因此既能测到真实实现，又不触发同步；
  - `sync_all.py` 与 `sync_lhb_detail.py` 有 `if __name__ == "__main__"` 保护，
    可安全 import；
  - `seq` 确定性口径：同一批原始数据两次调用 `build_rows()` 必须字节级一致。

【05 限制与已知缺陷】
  - 源码文本断言的粒度是「关键语句存在」，不覆盖控制流分支是否正确执行；
  - 不测试真实网络请求（接口限流与字段变更由脚本 05 节人工核查）；
  - `resolve_target_date()` 依赖 `date.today()`，故只断言不变式
    （不晚于今天、且不是周末），不断言具体日期。

【06 维护指引】
  - 换取数源 → 先改 `sync_all.py::STEPS`，再同步本文件的 `ACTIVE_SOURCES`
    与 `RETIRED_SOURCES`；
  - 改 `_atomic_append_csv` 的签名 → 同步 `_load_atomic_helpers()` 的
    函数名白名单与 `_FNAMES`；
  - 运行：`python -m pytest tests/test_sync_pipeline_guards.py -q`。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

import sync_all
from stockx.m1_data.schemas import TABLE_LHB_DETAIL

ROOT = Path(__file__).resolve().parent.parent

# v5.5.11 起生效的取数源，以及被撤下的三个（见 sync_all.py 05 节）
ACTIVE_SOURCES = {
    "sync_kline_tx.py", "sync_kline_qt.py", "sync_valuation_dc.py",
    "sync_fund_flow_sina.py", "repair_bars_gap.py",
}
RETIRED_SOURCES = {
    "sync_kline_v2.py",        # baostock 不复权，与前复权 CSV 混写不可逆
    "sync_valuation_em.py",    # 逐只 5,700 请求，风控下卡死进程
    "sync_fund_flow_v2.py",    # 0.7 只/秒，且触发 501 连累 v3
}


def _src(name: str) -> str:
    """读取仓库内脚本源码文本（不做 import）。"""
    return (ROOT / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------------
# 1. STEPS 取数源
# ----------------------------------------------------------------------

class TestSteps:
    def test_active_sources_present(self):
        """四个替换后的脚本必须都在 STEPS 里，否则修复等于没落。"""
        scripts = {s for _, s in sync_all.STEPS}
        assert ACTIVE_SOURCES <= scripts, f"缺少: {ACTIVE_SOURCES - scripts}"

    def test_retired_sources_absent(self):
        """三个已淘汰脚本不得再被调度（这是本轮修复的核心）。"""
        scripts = {s for _, s in sync_all.STEPS}
        assert not (RETIRED_SOURCES & scripts), \
            f"已淘汰脚本仍在 STEPS: {RETIRED_SOURCES & scripts}"

    def test_no_duplicate_names(self):
        """步骤名是 --csv-only / DATE_STEPS 的匹配键，重名会导致重复执行。"""
        names = [n for n, _ in sync_all.STEPS]
        assert len(names) == len(set(names))

    def test_date_steps_subset_of_steps(self):
        """DATE_STEPS 里的名字必须真实存在于 STEPS。"""
        names = {n for n, _ in sync_all.STEPS}
        assert sync_all.DATE_STEPS <= names

    def test_kline_steps_subset_of_steps(self):
        names = {n for n, _ in sync_all.STEPS}
        assert sync_all.KLINE_STEPS <= names

    def test_kline_steps_include_gap_fill(self):
        """--kline-only 必须同时跑缺口补齐，否则 CDN 缺口无人补。"""
        assert "K线缺口补齐" in sync_all.KLINE_STEPS
        assert sync_all.KLINE_STEPS == {"K线增量", "K线缺口补齐"}

    def test_range_steps_subset_of_steps(self):
        """RANGE_STEPS 里的名字必须真实存在于 STEPS。"""
        names = {n for n, _ in sync_all.STEPS}
        assert sync_all.RANGE_STEPS <= names

    def test_db_direct_steps_subset_of_steps(self):
        names = {n for n, _ in sync_all.STEPS}
        assert sync_all.DB_DIRECT_STEPS <= names

    def test_repair_step_before_csv_to_db(self):
        """成交额/换手补齐必须在 CSV→DB 之前 —— 否则 NULL 被写进 bars_1d。"""
        names = [n for n, _ in sync_all.STEPS]
        assert names.index("K线成交额换手补齐") < names.index("CSV→DB转换")

    def test_valuation_fill_after_csv_to_db(self):
        """估值补列必须在 CSV→DB 之后 —— 否则市值五列被 REPLACE 刷成 NULL。"""
        names = [n for n, _ in sync_all.STEPS]
        assert names.index("估值补列") > names.index("CSV→DB转换")

    def test_repair_step_in_db_direct(self):
        """repair_bars_gap 无条件写 DuckDB，csv-only 模式必须排除。"""
        assert "K线成交额换手补齐" in sync_all.DB_DIRECT_STEPS


# ----------------------------------------------------------------------
# 2. 目标日期解析
# ----------------------------------------------------------------------

class TestResolveTargetDate:
    def test_explicit_passthrough(self):
        assert sync_all.resolve_target_date("2026-11-16") == "2026-11-16"

    def test_default_not_future(self):
        got = date.fromisoformat(sync_all.resolve_target_date(None))
        assert got < date.today()

    def test_default_skips_weekend(self):
        got = date.fromisoformat(sync_all.resolve_target_date(None))
        assert got.weekday() < 5, "缺省目标日不应落在周六/周日"


# ----------------------------------------------------------------------
# 3. run_step 的 fail-closed 语义
# ----------------------------------------------------------------------

class TestRunStep:
    def test_missing_script_returns_false(self):
        """缺脚本必须报失败：原实现返回 True，会把「没部署」误报成「无需执行」。"""
        assert sync_all.run_step("不存在的步骤", "__no_such_script__.py") is False

    def test_missing_script_reports_failed_not_skip(self, capsys):
        sync_all.run_step("不存在的步骤", "__no_such_script__.py")
        out = capsys.readouterr().out
        assert "FAILED" in out and "SKIP" not in out


# ----------------------------------------------------------------------
# 4. sync_kline_v2.py 复权口径拦截（源码文本断言，import 会触发真实同步）
# ----------------------------------------------------------------------

class TestKlineV2Gate:
    def setup_method(self):
        self.text = _src("sync_kline_v2.py")

    def test_has_probe_and_gate(self):
        assert "def _probe_basis(" in self.text
        assert "def check_basis_or_exit(" in self.text

    def test_has_allow_override(self):
        assert "--allow-unadjusted" in self.text
        assert "ALLOW_MIX" in self.text

    def test_exits_with_code_2(self):
        """拒绝运行必须是 exit(2)，不能只打印警告。"""
        assert "sys.exit(2)" in self.text

    def test_gate_called_before_main_loop(self):
        """闸门必须在使用 baostock 取数之前调用。"""
        i_gate = self.text.index("check_basis_or_exit(bs, codes)")
        i_loop = self.text.index("for i, code in enumerate(codes):")
        assert i_gate < i_loop

    def test_adjustflag_is_constant(self):
        """口径必须提为常量，不允许再散落硬编码。"""
        assert 'ADJUSTFLAG = "3"' in self.text
        assert 'adjustflag=ADJUSTFLAG' in self.text or 'adjustflag="3"' in self.text


# ----------------------------------------------------------------------
# 5. sync_kline_tx.py 两种 skip 与缺口清单
# ----------------------------------------------------------------------

class TestKlineTxSkips:
    def setup_method(self):
        self.text = _src("sync_kline_tx.py")

    def test_two_skip_states_exist(self):
        assert '"skip_already"' in self.text
        assert '"skip_no_data"' in self.text

    def test_no_bare_skip_state(self):
        """裸 `("skip", ...)` 会重新制造「已最新」与「无数据」的混淆。"""
        assert 'return ("skip", 0,' not in self.text

    def test_gap_list_written(self):
        assert "kline_gap_" in self.text

    def test_strict_flag(self):
        assert "STRICT" in self.text
        assert "--strict" in self.text


# ----------------------------------------------------------------------
# 6. sync_all_eastmoney.py 检查点归一化（源码文本断言，import 会跑全量同步）
# ----------------------------------------------------------------------

class TestEastmoneyCheckpoint:
    def setup_method(self):
        self.text = _src("scripts/sync_all_eastmoney.py")

    def test_alias_margin_trading_to_margin(self):
        """旧名 margin_trading 必须能映射到 TASKS 的键 margin。"""
        assert '"margin_trading": "margin"' in self.text.replace("'", '"')

    def test_has_normalize_helper(self):
        assert "def normalize_done(" in self.text

    def test_load_uses_normalize(self):
        assert "normalize_done(json.load(" in self.text

    def test_atomic_save(self):
        assert "def save_checkpoint(" in self.text
        assert "os.replace(tmp, CP)" in self.text

    def test_no_direct_json_dump_to_cp(self):
        """不得再直接覆写检查点（半截 JSON 会被静默当空集）。"""
        assert 'json.dump({"done_tasks": list(done_tasks)}, open(CP, "w"))' not in self.text
        assert 'json.dump({"done_tasks": list(done_tasks)}, open(CP, \'w\'))' not in self.text



# ----------------------------------------------------------------------
# 7. sync_lhb_detail.py 序号确定性与落库列
# ----------------------------------------------------------------------

class TestLhbDetail:
    """`build_rows()` 是纯函数，可安全直接调用。"""

    @staticmethod
    def _raw():
        return [
            {"SECURITY_CODE": "000156", "SECURITY_NAME_ABBR": "华数传媒",
             "TRADE_DATE": "2026-11-16 00:00:00", "EXPLAIN": "买一主买",
             "CLOSE_PRICE": 8.54, "CHANGE_RATE": 10.05, "TURNOVERRATE": 5.83,
             "BILLBOARD_NET_AMT": 118963375.42, "BILLBOARD_BUY_AMT": 233479943.18,
             "BILLBOARD_SELL_AMT": 114516567.76, "BILLBOARD_DEAL_AMT": 347996510.94,
             "EXPLANATION": "日涨幅偏离值达到7%的前5只证券", "MARKET": "SZ"},
            # 同股同日、不同上榜原因 → 必须分成 seq=1/2
            {"SECURITY_CODE": "000156", "SECURITY_NAME_ABBR": "华数传媒",
             "TRADE_DATE": "2026-11-16 00:00:00", "EXPLAIN": "主力做T",
             "CLOSE_PRICE": 8.54, "CHANGE_RATE": 10.05, "TURNOVERRATE": 5.83,
             "BILLBOARD_NET_AMT": 5000.0, "BILLBOARD_BUY_AMT": 9000.0,
             "BILLBOARD_SELL_AMT": 4000.0, "BILLBOARD_DEAL_AMT": 13000.0,
             "EXPLANATION": "日换手率达到20%的前5只证券", "MARKET": "SZ"},
        ]

    def test_seq_splits_by_reason(self):
        from sync_lhb_detail import build_rows
        rows = build_rows(self._raw())
        assert len(rows) == 2
        assert {r[2] for r in rows} == {1, 2}

    def test_seq_is_deterministic(self):
        """同一批数据两次调用必须完全一致，否则 REPLACE 不幂等。"""
        from sync_lhb_detail import build_rows
        a = build_rows(self._raw())
        b = build_rows(list(reversed(self._raw())))
        assert a == b

    def test_trade_date_trimmed(self):
        from sync_lhb_detail import build_rows
        rows = build_rows(self._raw())
        assert all(r[1] == "2026-11-16" for r in rows)

    def test_reason_and_explain_not_swapped(self):
        """`reason` 必须是上榜原因（EXPLANATION），`explain` 是席位解读。"""
        from sync_lhb_detail import build_rows, DB_COLS
        i_reason = DB_COLS.index("reason")
        i_explain = DB_COLS.index("explain")
        rows = build_rows(self._raw())
        reasons = {r[i_reason] for r in rows}
        explains = {r[i_explain] for r in rows}
        assert any("前5只证券" in x for x in reasons)
        assert "买一主买" in explains

    def test_db_cols_match_schema(self):
        """落库列必须与 `TABLE_LHB_DETAIL` 完全一致（顺序也一致）。"""
        from sync_lhb_detail import DB_COLS
        schema_cols = tuple(c for c, _ in TABLE_LHB_DETAIL.columns)
        assert tuple(DB_COLS) == schema_cols

    def test_source_constant(self):
        from sync_lhb_detail import build_rows, DB_COLS
        i = DB_COLS.index("source")
        assert all(r[i] == "eastmoney" for r in build_rows(self._raw()))



# ----------------------------------------------------------------------
# 8. sync_kline_tx.py 的 CSV 原子追加（v5.5.12）
# ----------------------------------------------------------------------

# CSV 列序（与 sync_kline_tx.append_csv 的 fnames 一致）
_FNAMES = ["code", "date", "open", "high", "low", "close", "volume",
           "amount", "turn", "pe_ttm", "pb_mrq", "ps_ttm", "pct_chg"]


def _load_atomic_helpers():
    """从源码提取 `_serialize_rows` / `_atomic_append_csv` 并 exec。

    `sync_kline_tx.py` 是「顶层直接执行」结构，**不能 import**（会跑全量同步）。
    这里只把两个 `FunctionDef` 节点重新编译，全局注入 `csv`/`io`/`os`/`Path`，
    因此测到的是**真实实现**，而不是另写一份逻辑。
    """
    import ast
    import csv as _csv
    import io as _io
    import os as _os
    from pathlib import Path as _Path

    tree = ast.parse(_src("sync_kline_tx.py"))
    wanted = {"_serialize_rows", "_atomic_append_csv"}
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert len(nodes) == len(wanted), \
        f"源码里未找到全部函数: 只匹配到 {[n.name for n in nodes]}"

    ns = {"csv": _csv, "io": _io, "os": _os, "Path": _Path}
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, "sync_kline_tx.py", "exec"), ns)  # noqa: S102
    return ns["_serialize_rows"], ns["_atomic_append_csv"]


def _row(date: str, close: str = "10") -> dict:
    return {"code": "000001", "date": date, "open": "9", "high": "11",
            "low": "8", "close": close, "volume": "1000",
            "amount": "", "turn": "", "pe_ttm": "", "pb_mrq": "",
            "ps_ttm": "", "pct_chg": "1.0"}


def _load_pending_helpers(pending_dir):
    """从源码提取 v5.5.13 的 pending 层函数并 exec（注入可变 `PENDING_DIR`）。

    与 `_load_atomic_helpers` 同一思路：不 import 整个脚本，只取需要的
    `FunctionDef`，避免触发全量同步。`PENDING_DIR` 指向调用方给的临时目录，
    使测试完全不碰真实的 `data/pending_kline/`。
    """
    import ast
    import csv as _csv
    import io as _io
    import os as _os
    import re as _re
    from datetime import datetime as _datetime
    from pathlib import Path as _Path

    tree = ast.parse(_src("sync_kline_tx.py"))
    wanted = {"_pending_paths", "_read_pending_rows", "_merge_pending",
              "_write_pending", "_cleanup_pending"}
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert len(nodes) == len(wanted), \
        f"源码里未找到全部 pending 函数: 只匹配到 {[n.name for n in nodes]}"

    ns = {
        "csv": _csv, "io": _io, "os": _os, "re": _re, "Path": _Path,
        "datetime": _datetime,
        "PENDING_DIR": pending_dir,
        "FNAMES": _FNAMES,
        "_PENDING_RE": _re.compile(r"^(\d{6})_(\d{8})_(\d{6})\.pending\.csv$"),
    }
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, "sync_kline_tx.py", "exec"), ns)  # noqa: S102
    return ns



class TestKlineTxAtomicCsv:
    """CSV 追加的原子性 —— 中断不得留下半行。"""

    def test_source_has_no_plain_append(self):
        """不得再出现对 csv_path 的 `open(..., "a")` 直写（回归的唯一入口）。"""
        text = _src("sync_kline_tx.py")
        assert 'open(csv_path, "a"' not in text
        assert "open(csv_path, 'a'" not in text
        # 只针对 CSV 路径；日志 append（open(LOG_PATH, "a")）是合理的，不在此约束
        assert 'csv_path, "a"' not in text

    def test_source_uses_tmp_and_replace(self):
        text = _src("sync_kline_tx.py")
        assert ".tmp" in text
        assert "os.replace(tmp, csv_path)" in text
        assert "os.fsync(f.fileno())" in text

    def test_creates_file_with_bom_and_header(self, tmp_path):
        _, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        append(p, [_row("2026-11-16")], _FNAMES)

        raw = p.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")            # 单次 BOM
        assert raw.count(b"\xef\xbb\xbf") == 1
        lines = raw.decode("utf-8-sig").strip().split("\r\n")
        assert lines[0] == ",".join(_FNAMES)              # 表头
        assert lines[1].startswith("000001,2026-11-16,")

    def test_appends_without_second_header_or_bom(self, tmp_path):
        _, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        append(p, [_row("2026-11-16")], _FNAMES)
        append(p, [_row("2026-11-17")], _FNAMES)

        raw = p.read_bytes()
        assert raw.count(b"\xef\xbb\xbf") == 1, "追加不得再写 BOM"
        body = raw.decode("utf-8-sig")
        assert body.count(",".join(_FNAMES)) == 1, "追加不得重复表头"
        assert body.count("2026-11-16") == 1
        assert body.count("2026-11-17") == 1

    def test_heals_trailing_partial_line(self, tmp_path):
        """预置「半行结尾」的文件（模拟上次中断）→ 残片必须被丢弃。"""
        _, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        head = ("\ufeff" + ",".join(_FNAMES) + "\r\n"
                + "000001,2026-11-14,9,11,8,10,1000,,,,,,1.0\r\n"
                + "000001,2026-11-15,9,11,8,1")            # ← 截断的半行
        p.write_bytes(head.encode("utf-8"))

        append(p, [_row("2026-11-16")], _FNAMES)

        body = p.read_bytes().decode("utf-8-sig")
        rows = [ln for ln in body.split("\r\n") if ln]
        assert len(rows) == 3            # 表头 + 11-14 + 11-16（半行被剔除）
        assert all(len(r.split(",")) == 13 for r in rows)
        assert "2026-11-15" not in body

    def test_preserves_original_bytes(self, tmp_path):
        """原文按字节保留：非规范浮点格式（如 8.50）不得被重编码改写。"""
        _, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        p.write_bytes(("\ufeff" + ",".join(_FNAMES) + "\r\n"
                       + "000001,2026-11-14,8.50,11,8,10.00,1000,,,,,,1.0\r\n"
                       ).encode("utf-8"))
        append(p, [_row("2026-11-16")], _FNAMES)

        body = p.read_bytes().decode("utf-8-sig")
        assert "8.50" in body and "10.00" in body

    def test_no_tmp_leftover(self, tmp_path):
        _, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        append(p, [_row("2026-11-16")], _FNAMES)
        append(p, [_row("2026-11-17")], _FNAMES)
        assert not (tmp_path / "000001.csv.tmp").exists()

    def test_original_intact_when_write_fails(self, tmp_path, monkeypatch):
        """写失败时原文件必须完好（原子性的核心承诺）。"""
        serialize, append = _load_atomic_helpers()
        p = tmp_path / "000001.csv"
        append(p, [_row("2026-11-16")], _FNAMES)
        before = p.read_bytes()

        def _boom(*a, **kw):
            raise OSError("disk full")

        monkeypatch.setitem(append.__globals__, "os", type("Os", (), {
            "replace": staticmethod(lambda *a, **k: _boom()),
            "fsync": staticmethod(lambda *a, **k: None),
        }))
        with pytest.raises(OSError):
            append(p, [_row("2026-11-17")], _FNAMES)

        assert p.read_bytes() == before, "失败后原文件被破坏"
        assert not (tmp_path / "000001.csv.tmp").exists()


# ----------------------------------------------------------------------
# v5.5.13：pending 暂存层 + DuckDB 权威起点 + 一次性提交
# ----------------------------------------------------------------------

class TestKlineTxPendingInvariants:
    """源码级不变量 —— 这三条被破坏会让「断点续传」或「只补不清」失效。"""

    def _src(self) -> str:
        return _src("sync_kline_tx.py")

    def test_no_insert_or_replace_on_bars(self):
        """DuckDB 写入禁止 `INSERT OR REPLACE`：会删行再插，把 amount/turnover_rate 刷 NULL。"""
        text = self._src()
        assert "INSERT OR REPLACE INTO bars_1d" not in text, \
            "不得对 bars_1d 用 INSERT OR REPLACE（未提供列会被置 NULL）"

    def test_upsert_uses_on_conflict_and_coalesce(self):
        """必须是 ON CONFLICT DO UPDATE + COALESCE 保护已有非空列。"""
        text = self._src()
        assert "ON CONFLICT (symbol, date) DO UPDATE" in text
        assert "COALESCE(bars_1d.amount, excluded.amount)" in text
        assert "COALESCE(bars_1d.turnover_rate, excluded.turnover_rate)" in text

    def test_commit_order_csv_before_db(self):
        """提交顺序必须 CSV 先、DB 后：先写 DB 崩在 CSV 之前会让 CSV 永远补不回。"""
        text = self._src()
        body = text[text.index("def commit_pending"):]
        body = body[:body.index("\ndef ")]
        i_csv = body.index("_atomic_append_csv(csv_path, fresh, FNAMES)")
        i_db = body.index("_upsert_bars_db(code, rows)")
        i_del = body.index("_cleanup_pending(paths)")
        assert i_csv < i_db < i_del, \
            f"顺序必须是 CSV({i_csv}) < DB({i_db}) < 删pending({i_del})"

    def test_pending_deleted_only_after_both_writes(self):
        """pending 只在 CSV 与 DB 都成功后才删 —— 任一失败必须保留以便重试。"""
        text = self._src()
        # _cleanup_pending 在 commit_pending 里必须出现在 upsert 之后
        body = text[text.index("def commit_pending"):]
        body = body[:body.index("\ndef ")]
        assert body.index("_upsert_bars_db") < body.index("_cleanup_pending")

    def test_pending_naming_has_timestamp(self):
        """pending 文件名必须带 `YYYYmmdd_HHMMSS`，续跑排序依赖它。"""
        text = self._src()
        assert 'strftime("%Y%m%d_%H%M%S")' in text
        assert '.pending.csv' in text

    def test_start_uses_db_before_csv(self):
        """起点必须优先 DB；CSV 末行只作兜底（原实现只看 CSV）。"""
        text = self._src()
        body = text[text.index("def process_one"):]
        body = body[:body.index("\ndef main")]
        assert "db_last" in body
        assert "_merge_pending(code)" in body
        # CSV 兜底只应出现在「DB 与 pending 都没有」的分支里
        assert "if not cand:" in body

    def test_db_last_dates_batched_not_per_code(self):
        """起点必须批量查（GROUP BY），逐只查 5,300 次会慢两个数量级。"""
        text = self._src()
        assert "def get_db_last_dates" in text
        body = text[text.index("def get_db_last_dates"):]
        body = body[:body.index("\ndef ") if "\ndef " in body else len(body)]
        assert "GROUP BY symbol" in body


class TestKlineTxPendingBehavior:
    """pending 层的真实行为（用 ast 提取实现，注入临时 PENDING_DIR）。"""

    def _mk(self, tmp_path, name: str, rows: list[dict]):
        """手写一个 pending 文件（模拟上一轮被中断的产物）。"""
        import csv as _csv
        p = tmp_path / name
        tmp_path.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=_FNAMES)
            w.writeheader()
            w.writerows(rows)
        return p

    def test_pending_paths_sorted_by_timestamp(self, tmp_path):
        """按文件名时间戳升序，而非 mtime（文件复制后 mtime 会变）。"""
        ns = _load_pending_helpers(tmp_path)
        for stamp in ("20261116_090000", "20261115_235959", "20261116_120000"):
            self._mk(tmp_path, f"000001_{stamp}.pending.csv", [_row("2026-11-16")])
        got = [p.name for p in ns["_pending_paths"]("000001")]
        assert got == [
            "000001_20261115_235959.pending.csv",
            "000001_20261116_090000.pending.csv",
            "000001_20261116_120000.pending.csv",
        ]

    def test_pending_paths_ignores_other_codes_and_badnames(self, tmp_path):
        """只认本 code 且符合命名规范的文件。"""
        ns = _load_pending_helpers(tmp_path)
        self._mk(tmp_path, "000001_20261116_090000.pending.csv", [_row("2026-11-16")])
        self._mk(tmp_path, "600519_20261116_090000.pending.csv", [_row("2026-11-16")])
        self._mk(tmp_path, "000001_backup.pending.csv", [_row("2026-11-16")])
        got = [p.name for p in ns["_pending_paths"]("000001")]
        assert got == ["000001_20261116_090000.pending.csv"]

    def test_merge_dedups_and_newer_wins(self, tmp_path):
        """同日多值 → 较新的文件覆盖较旧的（后一轮的修正值优先）。"""
        ns = _load_pending_helpers(tmp_path)
        self._mk(tmp_path, "000001_20261116_090000.pending.csv",
                 [_row("2026-11-16", close="10"), _row("2026-11-17", close="10.5")])
        self._mk(tmp_path, "000001_20261116_120000.pending.csv",
                 [_row("2026-11-16", close="10.9")])
        rows, last, paths = ns["_merge_pending"]("000001")

        assert last == "2026-11-17"
        assert len(rows) == 2, "11-16 应被去重，剩 11-16 + 11-17"
        assert [r["date"] for r in rows] == ["2026-11-16", "2026-11-17"]
        assert rows[0]["close"] == "10.9", "较新文件应覆盖同日旧值"
        assert rows[1]["close"] == "10.5"
        assert len(paths) == 2, "两个文件都要进待删清单"

    def test_merge_empty_returns_blank(self, tmp_path):
        ns = _load_pending_helpers(tmp_path)
        rows, last, paths = ns["_merge_pending"]("000001")
        assert (rows, last, paths) == ([], "", [])

    def test_read_rows_skips_bad_lines(self, tmp_path):
        """半行 / 缺 date / 日期格式错的行必须被丢弃，不能让它们进永久 CSV。"""
        ns = _load_pending_helpers(tmp_path)
        p = tmp_path / "000001_20261116_090000.pending.csv"
        p.write_text(
            ",".join(_FNAMES) + "\n"
            "000001,2026-11-16,9,11,8,10,1000,,,,,,1.0\n"
            "000001,,9,11,8,10,1000,,,,,,1.0\n"             # 缺 date
            "000001,2026/11/17,9,11,8,10,1000,,,,,,1.0\n"   # 日期格式错
            "000001,2026-11-18,9,11,8,10\n",                # 半行（列不足）
            encoding="utf-8")
        rows = ns["_read_pending_rows"](p)
        assert [r["date"] for r in rows] == ["2026-11-16", "2026-11-18"], \
            "只保留 date 合法、code 非空的行"

    def test_write_pending_roundtrip_and_name(self, tmp_path):
        """写入后可原样读回，文件名符合 `{code}_{时间戳}.pending.csv`。"""
        import re
        ns = _load_pending_helpers(tmp_path)
        p = ns["_write_pending"]("000001", [_row("2026-11-16"), _row("2026-11-17")])

        assert re.match(r"^000001_\d{8}_\d{6}\.pending\.csv$", p.name), p.name
        back = ns["_read_pending_rows"](p)
        assert [r["date"] for r in back] == ["2026-11-16", "2026-11-17"]
        assert p.read_bytes().startswith(b"\xef\xbb\xbf"), "应带 BOM 供 Excel/utf-8-sig 读取"
        assert not p.with_name(p.name + ".tmp").exists(), "临时文件必须清理"

    def test_cleanup_removes_and_counts(self, tmp_path):
        ns = _load_pending_helpers(tmp_path)
        ps = [self._mk(tmp_path, f"000001_2026111{i}_090000.pending.csv",
                      [_row("2026-11-16")]) for i in range(3)]
        assert ns["_cleanup_pending"](ps) == 3
        assert not any(p.exists() for p in ps)

    def test_cleanup_missing_file_does_not_raise(self, tmp_path):
        """已被别的进程删掉的 pending 不应让提交失败。"""
        ns = _load_pending_helpers(tmp_path)
        p = tmp_path / "000001_20261116_090000.pending.csv"
        assert ns["_cleanup_pending"]([p]) == 0


def _make_mini_db(path: Path) -> None:
    """建一个只含 bars_1d 的临时 DuckDB（schema 与 stockx/m1_data/schemas.py 一致）。"""
    import duckdb
    c = duckdb.connect(str(path))
    c.execute("""
        CREATE TABLE bars_1d (
            symbol VARCHAR NOT NULL, date DATE NOT NULL,
            open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
            volume DOUBLE, amount DOUBLE, turnover_rate DOUBLE, pct_chg DOUBLE,
            PRIMARY KEY (symbol, date))
    """)
    c.close()


def _load_commit_helpers(tmp_path, db_path, monkeypatch):
    """提取「提交层」函数并 exec，把 DuckDB 连接指向临时库。

    覆盖 `_upsert_bars_db` / `commit_pending` 两个真正的落盘函数；
    `_atomic_append_csv` 与 pending 层一并注入，使 `commit_pending` 可完整执行。
    """
    import ast
    import csv as _csv
    import io as _io
    import os as _os
    import re as _re
    import threading as _threading
    from datetime import datetime as _datetime
    from pathlib import Path as _Path

    import duckdb as _duckdb

    tree = ast.parse(_src("sync_kline_tx.py"))
    wanted = {"_serialize_rows", "_atomic_append_csv", "get_csv_last_date_fast",
              "_pending_paths", "_read_pending_rows", "_merge_pending",
              "_write_pending", "_cleanup_pending",
              "_upsert_bars_db", "commit_pending"}
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert len(nodes) == len(wanted), \
        f"未找到全部函数: 只匹配到 {[n.name for n in nodes]}"

    def _fake_get_connection(*, read_only: bool = False):
        return _duckdb.connect(str(db_path), read_only=read_only)

    # `_upsert_bars_db` 内部是 `from stockx.db import get_connection`（函数内 import），
    # 故直接替换 stockx.db 上的属性即可生效
    monkeypatch.setattr("stockx.db.get_connection", _fake_get_connection)

    ns = {
        "csv": _csv, "io": _io, "os": _os, "re": _re, "Path": _Path,
        "sys": __import__("sys"), "threading": _threading,
        "datetime": _datetime, "BASE": ROOT,
        "PENDING_DIR": tmp_path / "pending",
        "CSV_DIR": tmp_path / "csv",
        "FNAMES": _FNAMES,
        "_COMMIT_LOCK": _threading.Lock(),
        "_PENDING_RE": _re.compile(r"^(\d{6})_(\d{8})_(\d{6})\.pending\.csv$"),
    }
    # exec 需要 _sf 供 _upsert_bars_db 用
    sf_node = [n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "_sf"]
    module = ast.Module(body=nodes + sf_node, type_ignores=[])
    exec(compile(module, "sync_kline_tx.py", "exec"), ns)  # noqa: S102
    ns["CSV_DIR"].mkdir(parents=True, exist_ok=True)
    return ns


class TestKlineTxCommitIntegration:
    """端到端：pending → 永久 CSV → DuckDB → 删 pending（用临时库，不碰生产数据）。"""

    def test_upsert_preserves_existing_amount(self, tmp_path, monkeypatch):
        """⚠ 核心防回归：UPSERT 不得把已有的 amount / turnover_rate 刷成 NULL。

        tx 接口不给 amount / turn，CSV 里这两列恒空。若用 INSERT OR REPLACE，
        会把 sync_kline_qt.py / repair_bars_gap 补进去的成交额整列清空。
        """
        db = tmp_path / "mini.duckdb"
        _make_mini_db(db)
        ns = _load_commit_helpers(tmp_path, db, monkeypatch)

        import duckdb
        c = duckdb.connect(str(db))
        c.execute("INSERT INTO bars_1d VALUES "
                  "('000001','2026-11-16',9,11,8,10,1000,12345.0,1.5,1.0)")
        c.close()

        # 新行 amount / turn 为空（tx 的真实形态）
        ns["_upsert_bars_db"]("000001", [_row("2026-11-16", close="10.5")])

        c = duckdb.connect(str(db))
        row = c.execute("SELECT close, amount, turnover_rate FROM bars_1d "
                        "WHERE symbol='000001' AND date='2026-11-16'").fetchone()
        c.close()
        assert row[0] == 10.5, "收盘价应被更新"
        assert row[1] == 12345.0, f"amount 被刷掉了（得到 {row[1]}）"
        assert row[2] == 1.5, f"turnover_rate 被刷掉了（得到 {row[2]}）"

    def test_full_commit_writes_csv_db_and_clears_pending(self, tmp_path, monkeypatch):
        """一次提交：CSV 追加 + DB 写入 + 该 code 全部 pending 删除。"""
        db = tmp_path / "mini.duckdb"
        _make_mini_db(db)
        ns = _load_commit_helpers(tmp_path, db, monkeypatch)

        # 模拟「上一轮中断」留下的两个 pending（不同时间戳）
        (tmp_path / "pending").mkdir(parents=True, exist_ok=True)
        import csv as _csv
        for stamp, close in (("20261116_090000", "10"), ("20261116_120000", "10.9")):
            p = tmp_path / "pending" / f"000001_{stamp}.pending.csv"
            with open(p, "w", encoding="utf-8", newline="") as f:
                w = _csv.DictWriter(f, fieldnames=_FNAMES)
                w.writeheader()
                w.writerow(_row("2026-11-16", close=close))

        merged, last, paths = ns["_merge_pending"]("000001")
        assert len(paths) == 2 and last == "2026-11-16"

        n_csv, n_db = ns["commit_pending"]("000001", merged, paths)
        assert (n_csv, n_db) == (1, 1)

        # CSV：表头 + 1 行，且是较新 pending 的值
        csv_p = tmp_path / "csv" / "000001.csv"
        assert csv_p.exists()
        body = csv_p.read_bytes().decode("utf-8-sig").strip().split("\r\n")
        assert len(body) == 2 and body[1].split(",")[5] == "10.9"

        # DB：写入成功
        import duckdb
        c = duckdb.connect(str(db))
        got = c.execute("SELECT close FROM bars_1d WHERE symbol='000001'").fetchall()
        c.close()
        assert got == [(10.9,)]

        # pending：两个都删掉
        assert ns["_pending_paths"]("000001") == []

    def test_commit_is_idempotent_on_rerun(self, tmp_path, monkeypatch):
        """同一批数据重复提交不产生重复行（原子追加 + UPSERT）。"""
        db = tmp_path / "mini.duckdb"
        _make_mini_db(db)
        ns = _load_commit_helpers(tmp_path, db, monkeypatch)

        rows = [_row("2026-11-16"), _row("2026-11-17")]
        ns["commit_pending"]("000001", rows, [])
        ns["commit_pending"]("000001", rows, [])      # 再提交一次

        csv_p = tmp_path / "csv" / "000001.csv"
        body = csv_p.read_bytes().decode("utf-8-sig").strip().split("\r\n")
        # CSV 不得重复追加（v5.5.13 去重：只追加 date > 末行 的行）
        assert len(body) == 3, f"CSV 出现重复行: {body}"
        import duckdb
        c = duckdb.connect(str(db))
        n = c.execute("SELECT COUNT(*) FROM bars_1d").fetchone()[0]
        c.close()
        assert n == 2, f"DB 出现重复行: {n}"





