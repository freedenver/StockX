"""portfolio/active.py — 活跃推荐表维护（ActivePortfolio）

【01 模块定位】
  层归属：v3 架构「输出域」· 组合（Portfolio）子层的状态存储。
  上游依赖：`portfolio/models.Recommendation` / `ACTIVE_COLUMNS`、pandas。
  下游引用：`portfolio/manager.py`（`run_daily` 调用 `update`）。
  一句话原则：**活跃表是「当前仍在跟踪的推荐」的工作集**，
  超过 `EXPIRE_DAYS` 未被再次推荐即自动淘汰，避免跟踪列表无限膨胀。

【02 作用与目的】
  维护 `data/portfolio/active_recommendations.csv` 这一个 CSV 状态文件，
  以「股票代码」为主键做增量更新。

  四条核心规则（`update()` 的实现口径）：
    1. 运行前先 `remove_expired()` 删除超过 `EXPIRE_DAYS` 天未推荐的标的；
    2. 当天推荐的标的：
       - 已在表中 → 更新 `latest_recommend_date` + 价格 / 资金 / 估值 / 评分；
       - 不在表中 → 新增，`first_recommend_date = latest_recommend_date = 今天`；
    3. 不在当天推荐但仍在表中的标的 → **仅更新价格**（由外部调用
       `update_prices_only()` 完成，本模块的 `update()` **不做这件事**，见 05 节）；
    4. 首推后涨跌幅列：由外部算好 `change_pcts_map` 传入，本模块只负责落盘。

  设计要点：
    - **CSV 即状态**：无数据库、无内存缓存，每次操作都是「读全表 → 改 → 写全表」；
    - **全字段以字符串读入再转数值**：`pd.read_csv(dtype=str)` 后按列白名单
      `to_numeric`，避免 pandas 对日期列 / 代码列做隐式类型推断；
    - **列序稳定**：`save()` 按 `ACTIVE_COLUMNS` 顺序排在前，未登记的额外列排在后。

【03 输入 / 输出】
  `ActivePortfolio(path)`：构造即创建父目录（不创建文件）。
  `load() -> DataFrame`：文件不存在 / 读失败 → 返回空表（列 = `ACTIVE_COLUMNS`）。
  `save(df) -> None`：整表覆盖写，`utf-8-sig`（Excel 直开不乱码）。
  `remove_expired(today=None) -> DataFrame`：返回淘汰后的表（并落盘）。
  `update(recs, today=None, change_pcts_map=None) -> DataFrame`：返回更新后的表。
  `update_prices_only(code, ohlc...) -> bool`：命中并更新返回 True，未命中返回 False。

【04 关键口径】
  - **主键 = `code`**：`update()` 用 `df["code"] == rec.code` 做存在性判断，
    **若表内同一 code 出现多行，只更新第一行**（`existing.index[0]`）。
  - **过期判定是字符串比较**：`latest_recommend_date >= cutoff`，
    依赖日期格式严格 `YYYY-MM-DD`（`remove_expired` 内部用
    `strptime("%Y-%m-%d")` 计算 cutoff，格式不符会抛异常）。
  - **`EXPIRE_DAYS = 60` 是自然日**，非交易日（含周末与节假日）。
  - **更新时「None 不覆盖旧值」**：`if val is not None: df.loc[idx, col] = val`，
    即当日缺该字段时**保留上一日的值**（这是刻意的「最后已知值」语义，
    与 SSM 10-10 的 fail-closed 精神不同，属展示层口径，见 05 节）。
  - **新增行的列对齐**：`for col in ACTIVE_COLUMNS: if col not in row: row[col] = None`，
    保证新行不缺列（但新增行**不会**带出旧表中未登记的额外列）。
  - **`save` 的列序**：先 `ACTIVE_COLUMNS`（存在的），再追加未登记列。

【05 限制与已知缺陷】
  - **`update()` 里的第 3 条规则是死代码（严重）**：
    ```python
    non_recommended = df[~df["code"].isin(today_codes)]
    for idx in non_recommended.index:
        for rec in recommendations:
            pass
        pass
    ```
    双层 `pass` 循环**什么都不做**，「未推荐但仍在表内的标的仅更新价格」
    这条逻辑**完全未实现**，只能靠外部显式调 `update_prices_only()`。
    更糟的是它会空转 `len(non_recommended) × len(recommendations)` 次，
    纯浪费 CPU，且给人「已处理」的错觉。
  - **`load()` 吞掉所有异常（严重）**：CSV 损坏 / 编码错误 / 权限问题
    一律返回空表 → 后续 `update()` 会**把今天全部推荐当作「新增」**，
    `first_recommend_date` 全部重置为今天，**历史首推日永久丢失**。
  - **无并发保护 / 无原子写**：`to_csv` 直接覆盖原文件，
    写到一半崩溃会留下截断的 CSV（下次 `load()` 又吞异常 → 空表 → 首推日全丢）。
  - **同 code 多行只更新首行**：历史脏数据（重复 code）不会被清理，
    且后续读表的人会看到两行不同状态。
  - **`None` 不覆盖旧值**：当日字段缺失时沿用旧值，
    **无法区分「今日确认为 None」与「今日没有数据」**，
    展示层可能长期显示过期估值（与 SSM 10-10 口径不一致）。
  - **`change_pcts_map` 的新列会污染表头**：`if k not in df.columns: df[k] = None`
    会动态加列，`save()` 又允许额外列 → **CSV 表头随运行漂移**。
  - **`remove_expired` 会静默落盘**：调用方以为只是「算一下」，
    实际已经写了文件（副作用不透明）。
  - **`remove_expired` 的 `today` 格式错误会抛异常**（`strptime` 无兜底），
    且 `update()` 内先调它，异常会中断整个日更流程。
  - **`load()` 的数值列白名单与 `ACTIVE_COLUMNS` 双份维护**：新增数值列
    忘改白名单 → 读回来是字符串（下游算术静默出错）。
  - **`datetime` / `timedelta` 与 pandas 的日期类型混用**：全部用 str，
    比较依赖格式一致性，无统一解析层。

【06 维护指引】
  - **必修**：删掉 `update()` 里的双层 `pass` 死循环；若要实现「未推荐标的
    仅更新价格」，应显式调用 `update_prices_only()` 或传入价格映射。
  - **必修**：`load()` 失败时**抛异常或返回带告警标记**，
    禁止静默返回空表（会重置 `first_recommend_date`）。
  - **必修**：`save()` 改为「写临时文件 + `os.replace`」原子替换。
  - **必修**：`remove_expired` 改名或加参数明确「是否落盘」，去掉隐式副作用。
  - 建议：数值列白名单改为从 `ACTIVE_COLUMNS` 派生（单一来源，PRM 20-40）。
  - 建议：对同 code 多行做去重（保留 `latest_recommend_date` 最大的一行）。
  - 日期口径变更（自然日 → 交易日）→ 同步改 `docs/CHANGELOG.md` 并说明影响面。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from .models import ACTIVE_COLUMNS, Recommendation


# 过期窗口：自然日，非交易日（见模块 04 节）
EXPIRE_DAYS = 60


class ActivePortfolio:
    """活跃推荐表维护（四条规则与口径见模块 02 / 04 节）

    逻辑:
    1. 运行前先删除超过 `EXPIRE_DAYS` 天未推荐的股票
    2. 当天推荐的股票:
       - 已在表中 → 更新 latest_recommend_date, 更新价格/资金/估值
       - 不在表中 → 新增, first_recommend_date=latest_recommend_date=今天
    3. 不在当天推荐但仍在表中的股票 → 仅更新价格(open/close)
       **注意：本类未实现，需外部调用 `update_prices_only()`**（见模块 05 节）
    4. 首推后涨跌幅列: 从首推日到各天数的涨跌幅（由外部算好传入）
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        # 构造即建父目录，避免首次 save 时才因目录缺失失败
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> pd.DataFrame:
        """读整表：**任何异常都返回空表**（危险，见模块 05 节）。

        全列先按字符串读入，再对白名单数值列做 `to_numeric`，
        避免 pandas 把 `code`（如 `000001`）当成整数丢掉前导零。
        """
        if not self._path.exists():
            return pd.DataFrame(columns=ACTIVE_COLUMNS)
        try:
            df = pd.read_csv(self._path, dtype=str)
            # 数值列白名单（与 ACTIVE_COLUMNS 双份维护，见模块 05 节）
            for col in ("score", "confidence", "main_net_inflow", "main_inflow",
                        "main_outflow", "small_net_inflow", "large_net_inflow",
                        "pe_ttm", "pb_mrq", "ps_ttm",
                        "open_price", "close_price", "high_price", "low_price"):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            # 涨跌幅是动态列，按前缀统一转数值
            for col in (c for c in df.columns if c.startswith("change_pct_")):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            return df
        except Exception:
            # 静默降级为空表：会把今天全部推荐当作新增（见模块 05 节）
            return pd.DataFrame(columns=ACTIVE_COLUMNS)

    def save(self, df: pd.DataFrame):
        """整表覆盖写：先按 `ACTIVE_COLUMNS` 排序列，未登记列追加在后。"""
        cols = [c for c in ACTIVE_COLUMNS if c in df.columns] + \
               [c for c in df.columns if c not in ACTIVE_COLUMNS]
        df[cols].to_csv(self._path, index=False, encoding="utf-8-sig")

    def remove_expired(self, today: str | None = None) -> pd.DataFrame:
        """淘汰 `latest_recommend_date` 早于 `today - EXPIRE_DAYS` 的行。

        **有副作用**：一旦有行被淘汰就立即落盘（见模块 05 节）。
        日期比较为字符串比较，依赖 `YYYY-MM-DD` 格式。
        """
        df = self.load()
        if df.empty or "latest_recommend_date" not in df.columns:
            return df
        if today is None:
            today = datetime.now().strftime("%Y-%m-%d")
        today_dt = datetime.strptime(today, "%Y-%m-%d")
        cutoff = (today_dt - timedelta(days=EXPIRE_DAYS)).strftime("%Y-%m-%d")
        # 保留 latest >= cutoff 的行；缺失日期（NaN）比较结果为 False → 会被淘汰
        mask = df["latest_recommend_date"] >= cutoff
        expired = df[~mask]
        df = df[mask].reset_index(drop=True)
        if not expired.empty:
            self.save(df)
        return df

    def update(self, recommendations: list[Recommendation],
               today: str | None = None,
               change_pcts_map: dict[str, dict[str, float | None]] | None = None) -> pd.DataFrame:
        """按当天推荐增量更新活跃表，并整表落盘。

        已存在的 code → 更新（`None` 不覆盖旧值）；新 code → 新增一行。
        `change_pcts_map[code]` 是外部算好的涨跌幅映射，原样写入对应列。
        """
        if today is None:
            today = datetime.now().strftime("%Y-%m-%d")

        # 规则 1：先淘汰超期标的（会写盘）
        df = self.remove_expired(today)

        today_codes = set()
        for rec in recommendations:
            today_codes.add(rec.code)
            rec.latest_recommend_date = today

            existing = df[df["code"] == rec.code] if not df.empty else pd.DataFrame()

            if not existing.empty:
                # 规则 2a：已存在 → 只更新首行（重复 code 不清理，见模块 05 节）
                idx = existing.index[0]
                df.loc[idx, "latest_recommend_date"] = today
                for col in ("main_net_inflow", "main_inflow", "main_outflow",
                            "small_net_inflow", "large_net_inflow",
                            "pe_ttm", "pb_mrq", "ps_ttm",
                            "open_price", "close_price", "high_price", "low_price",
                            "score", "confidence", "reason", "capital_analysis"):
                    val = getattr(rec, col, None)
                    # None 不覆盖：当日缺字段时保留上一日值（见模块 04 节）
                    if val is not None:
                        df.loc[idx, col] = val
                for si in range(1, 6):
                    col = f"sector_{si}"
                    if si <= len(rec.sectors):
                        df.loc[idx, col] = rec.sectors[si - 1]
                if change_pcts_map and rec.code in change_pcts_map:
                    for k, v in change_pcts_map[rec.code].items():
                        if k not in df.columns:
                            # 动态加列 → 表头漂移（见模块 05 节）
                            df[k] = None
                        df.loc[idx, k] = v
            else:
                # 规则 2b：新增 → 首推日与最新推荐日都设为今天
                rec.first_recommend_date = today
                row = rec.to_active_row()
                # 补齐缺列，保证新行列集与 ACTIVE_COLUMNS 对齐
                for col in ACTIVE_COLUMNS:
                    if col not in row:
                        row[col] = None
                new_row = pd.DataFrame([row])
                df = pd.concat([df, new_row], ignore_index=True) if not df.empty else new_row

        # 规则 3 的占位代码：**实际未实现任何更新**（见模块 05 节）
        if not df.empty and "code" in df.columns:
            non_recommended = df[~df["code"].isin(today_codes)]
            for idx in non_recommended.index:
                for rec in recommendations:
                    pass
                pass

        self.save(df)
        return df

    def update_prices_only(self, code: str, open_price: float | None = None,
                           close_price: float | None = None,
                           high_price: float | None = None,
                           low_price: float | None = None) -> bool:
        """只更新某 code 的价格列（规则 3 的真正实现入口）。

        命中并写盘返回 True；表为空 / 无该 code 返回 False（不写盘）。
        传 `None` 的字段保持原值。
        """
        df = self.load()
        if df.empty or "code" not in df.columns:
            return False
        mask = df["code"] == code
        if not mask.any():
            return False
        idx = df[mask].index[0]
        if open_price is not None:
            df.loc[idx, "open_price"] = open_price
        if close_price is not None:
            df.loc[idx, "close_price"] = close_price
        if high_price is not None:
            df.loc[idx, "high_price"] = high_price
        if low_price is not None:
            df.loc[idx, "low_price"] = low_price
        self.save(df)
        return True