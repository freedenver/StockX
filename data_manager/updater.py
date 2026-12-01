"""data_manager/updater.py — v3 数据层更新水位记录器（UpdateTracker）

【01 模块定位】
  层归属：v3 架构「数据域」状态层 —— 记录「每类数据、每只标的，同步到哪一天了」。
  上游依赖：`config.UPDATE_META_PATH`（JSON 文件路径）、`schemas.DataType`。
  下游引用：`data_manager/core.py`（每次同步成功后 `track`，下次同步前 `get_last_date`）。
  一句话原则：**水位是增量的唯一依据 —— 水位错一天，同步就漏一天或多拉一天。**

【02 作用与目的】
  用单个 JSON 文件持久化「更新元数据」，结构为三层字典：
    `{data_type_value: {code_or_"all": {last_date, source, records, updated_at}}}`
  提供六个操作：
    `track`（写入水位）/ `get_last_update`（取整条记录）/ `get_last_date`（只取日期）
    / `get_status`（按类型或全量查询）/ `get_codes`（该类型已同步过的标的）
    / `remove`（删除某标的记录）。

  设计取舍：JSON 而非数据库，原因是「体量小（几千条）、需人眼可读、
  需跨进程共享」；代价是每次写入都全量重写文件（见 05 节）。

【03 输入 / 输出】
  `track(data_type, code, last_date, source, records=0)` → 写盘（无返回值）
  `get_last_update(data_type, code) -> dict | None`
  `get_last_date(data_type, code) -> str | None`（日期形如 "YYYY-MM-DD"）
  `get_status(data_type=None) -> dict`
  `get_codes(data_type) -> list[str]`
  `remove(data_type, code)` → 写盘（无返回值）

【04 关键口径】
  - **`code="_all"`** 表示全市场级数据（非逐股类型）的水位键。
  - `last_date` 为空串时**仍会写入记录**（表示「同步过但本次无数据」），
    此时 `get_last_date` 返回 `""`，`core.py` 的 `if last:` 判空后会退回默认起始日
    → 即「空水位等价于从未同步」（见 05 节）。
  - `updated_at` 截断到秒（`isoformat()[:19]`），不含时区信息。
  - `_load` 遇到 JSON 损坏 / IO 异常时**静默清空为 `{}`**，不抛异常、不备份。

【05 限制与已知缺陷】
  - **`_load` 静默丢弃损坏文件**：JSON 解析失败即把内存数据置空，
    下一次 `track` 会把空数据**覆盖写回原文件** → 全部历史水位永久丢失，
    且无备份、无日志（最高优先风险）。
  - **每次写入全量重写**：`_save` 每次都 `json.dump` 整个 `_data`，
    几千条标的时单次写盘为 O(n)，逐股同步（每只一次 track）会产生大量重复 IO。
  - **无并发保护**：两个进程同时 `track` 会互相覆盖（后写者赢），
    多进程并行同步时水位会错乱；文件也无锁、无原子替换（非 `os.replace`）。
  - **写盘失败向上冒泡**：`_save` 未包 try，磁盘满 / 权限问题时异常直接抛给
    `core.py` 的同步循环，导致「数据已入库但水位没记」，下次重复拉取。
  - **`last_date` 空串语义模糊**：无法区分「同步了但无数据」与「从未同步」，
    两者都表现为「下次从默认起始日全量拉」。
  - **`updated_at` 无时区**：跨时区 / 夏令时环境下排序与比对不可靠。
  - **`get_status` 返回浅拷贝**：`dict(self._data)` 只复制第一层，
    嵌套 dict 仍与内部共享引用，调用方修改会污染水位数据。
  - **无 schema 版本号**：结构变更（如新增字段）时旧文件无法识别与迁移。
  - **`remove` 不清理空父节点**：删掉某类型下最后一个标的时，
    该类型仍留一个空 dict，`get_status` 会显示「有该类型但无标的」。

【06 维护指引】
  - **必修**：`_load` 失败时应先备份为 `*.corrupt` 再清空，并打 warning 日志，
    避免「一次解析失败即抹掉全部水位」。
  - **必修**：`_save` 改为「写临时文件 + `os.replace` 原子替换」，
    并加 `try/except` 把写盘失败降级为 warning（水位丢失不应中断同步）。
  - 减少 IO → 在 `DataManager` 内做写盘节流（每 N 次 track 或每 T 秒落一次盘），
    退出时强制 flush。
  - 多进程场景 → 需要文件锁（如 `msvcrt.locking` / `portalocker`）或改用 SQLite。
  - 结构升级 → 在文件顶层加 `"__schema_version__"`，`_load` 时按版本迁移。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import UPDATE_META_PATH
from .schemas import DataType


class UpdateTracker:
    """更新水位记录器（JSON 持久化，非线程 / 进程安全）。

    构造即加载既有水位文件；所有写操作立即落盘。
    """

    def __init__(self, path: Path | None = None):
        """初始化记录器。

        Args:
            path: 水位文件路径，缺省取 `config.UPDATE_META_PATH`。
        """
        self._path = path or UPDATE_META_PATH
        # 三层结构：{data_type: {code: {last_date, source, records, updated_at}}}
        self._data: dict[str, dict[str, dict]] = {}
        self._load()

    def _load(self):
        """从磁盘加载水位；**解析失败即静默清空**（见模块 05 节）。"""
        if self._path.exists():
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
            except (json.JSONDecodeError, IOError):
                # 无备份、无日志：下一次 _save 会用空数据覆盖原文件
                self._data = {}

    def _save(self):
        """全量写盘（非原子、无异常兜底，见模块 05 节）。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)

    def track(self, data_type: DataType, code: str,
              last_date: str, source: str, records: int = 0):
        """写入 / 覆盖某标的的水位记录并立即落盘。

        Args:
            data_type: 数据类型。
            code: 标的代码；全市场级数据统一用 "_all"。
            last_date: 本次同步到的最大日期（空串表示本次无数据）。
            source: 实际成功的数据源名（用于事后归因「某天数据来自哪个源」）。
            records: 本次写入行数（仅统计用）。
        """
        dt_key = data_type.value
        if dt_key not in self._data:
            self._data[dt_key] = {}
        self._data[dt_key][code] = {
            "last_date": last_date,
            "source": source,
            "records": records,
            # 截断到秒，不含时区（见模块 05 节）
            "updated_at": datetime.now().isoformat()[:19],
        }
        self._save()

    def get_last_update(self, data_type: DataType,
                        code: str) -> dict | None:
        """取某标的的完整水位记录；无记录返回 None。"""
        dt_key = data_type.value
        return self._data.get(dt_key, {}).get(code)

    def get_last_date(self, data_type: DataType,
                      code: str) -> str | None:
        """只取某标的的水位日期；无记录返回 None（有记录但空串则返回 ""）。"""
        info = self.get_last_update(data_type, code)
        return info.get("last_date") if info else None

    def get_status(self, data_type: DataType | None = None) -> dict:
        """查询水位状态：传 type 返回该类型；不传返回全部（浅拷贝，见 05 节）。"""
        if data_type:
            return {data_type.value: self._data.get(data_type.value, {})}
        return dict(self._data)

    def get_codes(self, data_type: DataType) -> list[str]:
        """返回该类型下所有已同步过的标的键（含 "_all"）。"""
        dt_key = data_type.value
        return list(self._data.get(dt_key, {}).keys())

    def remove(self, data_type: DataType, code: str):
        """删除某标的的水位记录并立即落盘；不存在时静默返回。"""
        dt_key = data_type.value
        if dt_key in self._data and code in self._data[dt_key]:
            del self._data[dt_key][code]
            self._save()