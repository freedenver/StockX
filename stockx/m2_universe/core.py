"""stockx/m2_universe/core.py — UniverseBuilder：统一股票池入口（M2 股票池层）

【01 模块定位】
  层归属：M2 股票池层 · 池构建器（编排者，不含筛选判定逻辑）。
  上游依赖：registries.FILTER_REGISTRY / get_filter / list_filters（筛选器注册表）。
  下游引用：M3 因子计算、M5 组合构建、以及 v3 的 UniverseFilter 适配层。
  一句话原则：按 universe_id 返回候选集 —— 内部由注册表中的哲学家筛选器独立执行，
  主程序不感知具体筛选逻辑（依赖倒置）。

【02 作用与目的】
  把「用哪些筛选器、以何种集合运算组合」这件事从筛选实现中剥离：
    - get_universe：单筛选器 → 候选集
    - get_combined_universe：多筛选器按 intersection / union / majority 合并
    - available_universes：枚举当前可用的池（供 CLI / 配置校验）
  新增一位「哲学家」只需在 m2_universe/filters/ 加一个实现并注册，
  本文件无需改动 —— 这是本模块存在的核心理由。

【03 输入 / 输出】
  get_universe(universe_id, as_of) → Set[str]（6 位股票代码集合）
  get_combined_universe(universe_ids, as_of, mode) → Set[str]
  available_universes() → list[str]（已注册池 id 列表）
  全部为 @staticmethod，无实例状态；未注册 universe_id 会抛 KeyError（来自 get_filter）。

【04 关键口径】
  - as_of 必须传入：所有筛选器都按该日截面取数（point-in-time），禁止隐式用「最新」。
  - 组合模式语义：intersection=全部通过（最严）、union=任一通过（最松）、
    majority=过半数通过（阈值 = n//2 + 1）。
  - 空 universe_ids 直接返回空集，不做异常 —— 调用方需自行判空。
  - 结果统一为 set，去重与交并语义天然正确，但**顺序丢失**（不可用于排名）。

【05 限制与已知缺陷】
  - 组合时对每个筛选器**独立全量执行**：N 个池 = N 次全市场扫描，无缓存、无剪枝，
    多池组合在大库上耗时线性叠加。
  - majority 模式对「参与筛选的股票数不同」的池不公平：某池只覆盖小盘股时，
    大盘股在该池缺席等同「未投票」，会被系统性压低票数。
  - 任一筛选器抛出异常会中断整个组合（fail-fast），不会跳过该池继续。
  - 无 as_of 合法性校验（未来日期、非交易日都不会报错，由筛选器自行处理）。
  - 返回 set 无法区分「不满足条件」与「数据缺失」，二者都表现为「不在集合里」；
    需要区分时必须查筛选器的明细输出（SSM 00-20 三态判定）。

【06 维护指引】
  - 新增筛选器 → 在 filters/ 写实现 + 注册，**不要**改本文件加分支。
  - 新增组合模式 → 在 get_combined_universe 内加一个 elif，并同步更新 mode 文档。
  - 禁止在此做因子计算或硬约束判定（硬约束是 M2 上游闸门，见 hard_constraints.py）。
"""
from __future__ import annotations

from datetime import date
from typing import Set

from ..registries import FILTER_REGISTRY, get_filter, list_filters
from ..contracts import UniverseFilter


class UniverseBuilder:
    """统一股票池构建器。

    通过配置选择启用哪些筛选器、以何种组合方式生成 candidate set。
    全部方法为静态方法：本类不持有状态，纯函数式编排（便于并发与复用）。
    """

    @staticmethod
    def get_universe(
        universe_id: str,
        as_of: date,
    ) -> Set[str]:
        """按 universe_id 返回指定交易日的候选代码集合。

        universe_id 取值示例：'graham'、'buffett_munger'、'lynch' 等，
        必须是已注册的筛选器 id；未注册时 get_filter 抛 KeyError（fail-closed）。
        """
        f = get_filter(universe_id)
        return f.eligible(as_of)

    @staticmethod
    def get_combined_universe(
        universe_ids: list[str],
        as_of: date,
        mode: str = "intersection",
    ) -> Set[str]:
        """合并多个哲学家筛选器的结果。

        mode 语义：
          - "intersection"：全部通过（最严格）
          - "union"：任一通过（最宽松）
          - "majority"：过半数通过（阈值 = n//2 + 1）

        注意：每个筛选器都独立全量执行，N 个池即 N 次全市场扫描，无缓存。
        """
        # 空入参直接返回空集：避免后续 index [0] 越界
        if not universe_ids:
            return set()

        # 先把每个池各自算出来缓存到本地，供三种组合模式复用
        all_result_sets: dict[str, Set[str]] = {}
        for uid in universe_ids:
            all_result_sets[uid] = UniverseBuilder.get_universe(uid, as_of)

        if mode == "intersection":
            # 以第一个池为起点逐个求交（&=），保持最严格语义
            result = all_result_sets[universe_ids[0]].copy()
            for uid in universe_ids[1:]:
                result &= all_result_sets[uid]
            return result

        elif mode == "union":
            # 逐个求并（|=），任一池命中即入选
            result = set()
            for uid in universe_ids:
                result |= all_result_sets[uid]
            return result

        elif mode == "majority":
            # 逐只股票计票，达到阈值（过半）即入选；缺席的池视为未投票
            threshold = len(universe_ids) // 2 + 1
            symbol_votes: dict[str, int] = {}
            for uid, symbols in all_result_sets.items():
                for s in symbols:
                    symbol_votes[s] = symbol_votes.get(s, 0) + 1
            return {s for s, count in symbol_votes.items() if count >= threshold}

        else:
            # 未知模式必须显式报错，禁止静默退化为某种默认组合
            raise ValueError(f"Unknown mode: {mode}")

    @staticmethod
    def available_universes() -> list[str]:
        """列出全部已注册的哲学家筛选器 id（供配置校验与 CLI 展示）。"""
        return list_filters()