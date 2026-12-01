"""stockx/m2_universe/filters/dalio_risk_tag.py — 达利欧全天候象限标签（M2 股票池 · 标签器 + 可选筛选器）

【01 模块定位】
  层归属：M2 股票池层 · 象限标签器（默认**不改变池大小**，只附加标签）。
  上游依赖：storage（read_securities，取 symbol + industry）、registries.FILTER_REGISTRY。
  下游引用：M6 风控层按标签分配风险预算；也可作为可选硬筛选器直接缩池。
  一句话原则：经济增长与通胀是资产价格的两个主驱动力，不同「增长×通胀」组合下
  资产表现完全不同 —— 本模块把这层宏观语义转成行业标签。

【02 作用与目的】
  把申万一级行业映射到全天候四象限：
              ┌──────────────────┬──────────────────┐
    通胀上升  │ 象限 2：抗通胀    │ 象限 1：滞涨防御  │
              │ 资源/能源/上游    │ 公用事业/必需消费 │
              ├──────────────────┼──────────────────┤
    通胀下降  │ 象限 3：繁荣扩张  │ 象限 4：通缩防御  │
              │ 科技/成长/可选    │ 债券敏感/金融    │
              └──────────────────┴──────────────────┘
               增长上升            增长下降
  提供三件套：
    - DalioRiskTagFilter：纯打标（eligible 返回全集，不缩池）+ tag_quadrant 映射；
    - DalioAllWeatherFilter：只保留指定象限的硬筛选器（宏观判断明确时使用）；
    - 工具函数 classify_quadrant / quadrant_distribution。

【03 输入 / 输出】
  classify_quadrant(industry) → Quadrant（1–4，未映射行业返回 DEFAULT_QUADRANT=3）
  DalioRiskTagFilter.eligible(as_of) → Set[str]（= 全部活跃证券，不做过滤）
  DalioRiskTagFilter.tag_quadrant(as_of) → Dict[symbol, Quadrant]
  DalioAllWeatherFilter.eligible(as_of) → Set[str]（仅 active_quadrant 内的标的）
  quadrant_distribution(as_of) → Dict[Quadrant, int]（各象限数量）

【04 关键口径】
  - 象限映射表 QUADRANT_INDUSTRY_MAP 为**静态字典**，不含时点信息：
    行业分类本身会变（申万调整、公司主业迁移），历史截面用当前映射会失真。
  - 未映射行业一律落象限 3（繁荣扩张），即「默认不排除」—— 这是有意的宽松默认。
  - 标签器（dalio_risk_tag）的 eligible 返回全集，与「筛选器」语义相反：
    调用方若把它当过滤条件会得到「无过滤」的效果。
  - 默认 active_quadrant=3，可通过 set_quadrant() 动态切换（有状态，注意并发复用）。

【05 限制与已知缺陷】
  - **行业名匹配靠字符串精确相等**：数据里的行业若为「银行Ⅱ」「电子元件」等
    二级/变体名，会全部落默认象限 3，导致标签失真且无任何告警。
  - 映射表把「美容护理」与「美容」拆成两条（分属象限 1 与 3），
    同一行业两种写法会得到不同象限，属映射表内部不一致。
  - 异常被 `except Exception: pass` 静默吞掉，读取失败表现为空标签 / 空池。
  - DalioAllWeatherFilter 持有可变状态 active_quadrant，若被多线程共享会互相干扰。
  - 无「象限权重」实现：本模块只产出标签，风险预算分配在 M6 侧，两边口径需人工对齐。

【06 维护指引】
  - 新增/调整行业映射 → 只改 QUADRANT_INDUSTRY_MAP，并在注释中标明申万版本。
  - 行业名变体 → 宜改为前缀/包含匹配或建立别名表，不要在多处硬编码变体名。
  - 禁止在此做估值/质量判定（那是其他筛选器与 hard_constraints 的职责）。
"""
from __future__ import annotations

from datetime import date
from typing import Set, Dict, Literal

from ...registries import FILTER_REGISTRY


# 全天候四象限行业映射（A 股申万一级行业）
QUADRANT_INDUSTRY_MAP: Dict[str, int] = {
    # ==============================
    # 象限 1：滞涨防御（增长↓ 通胀↑）
    # 公用事业 + 必需消费 + 高股息
    # ==============================
    "公用事业": 1,
    "电力": 1,
    "环保": 1,
    "水务": 1,
    "燃气": 1,
    "农林牧渔": 1,
    "食品饮料": 1,
    "医药生物": 1,
    "纺织服饰": 1,
    "美容护理": 1,

    # ==============================
    # 象限 2：抗通胀（增长↑ 通胀↑）
    # 资源类、能源、上游原材料
    # ==============================
    "有色金属": 2,
    "煤炭": 2,
    "石油石化": 2,
    "基础化工": 2,
    "钢铁": 2,
    "建筑材料": 2,
    "采掘": 2,

    # ==============================
    # 象限 3：繁荣扩张（增长↑ 通胀↓）
    # 科技、成长、可选消费
    # ==============================
    "电子": 3,
    "计算机": 3,
    "通信": 3,
    "传媒": 3,
    "国防军工": 3,
    "机械设备": 3,
    "电力设备": 3,
    "汽车": 3,
    "社会服务": 3,
    "商贸零售": 3,
    "轻工制造": 3,
    "美容": 3,
    "交通运输": 3,
    "综合": 3,

    # ==============================
    # 象限 4：通缩防御（增长↓ 通胀↓）
    # 债券敏感型、金融、利率下行受益者
    # ==============================
    "银行": 4,
    "非银金融": 4,
    "房地产": 4,
    "建筑装饰": 4,
    "基建": 4,
}

# 默认象限（未映射行业）
DEFAULT_QUADRANT = 3

Quadrant = Literal[1, 2, 3, 4]

QUADRANT_NAMES: Dict[Quadrant, str] = {
    1: "stagflation_defense",
    2: "inflation_hedge",
    3: "prosperity_expansion",
    4: "deflation_defense",
}

QUADRANT_CN: Dict[Quadrant, str] = {
    1: "滞涨防御",
    2: "抗通胀",
    3: "繁荣扩张",
    4: "通缩防御",
}


def classify_quadrant(industry: str) -> Quadrant:
    """按申万一级行业返回全天候象限编号 1–4。

    未映射行业默认返回 3（繁荣扩张），避免被错误排除；
    注意这是**精确字符串匹配**，行业名变体会落到默认值（见模块 05 节）。
    """
    return QUADRANT_INDUSTRY_MAP.get(industry, DEFAULT_QUADRANT)


class DalioRiskTagFilter:
    """达利欧全天候象限标签器——给股票打象限标签，不做排除。

    使用：不改变股票池大小，只附加 `dalio_quadrant` 标签。
    M6 风控层根据标签分配风险预算，实现全天候风险平价。
    """

    name = "dalio_risk_tag"
    description = "达利欧全天候象限标签（增长×通胀四象限）"

    def __init__(self, storage=None):
        self._storage = storage

    def eligible(self, as_of: date) -> Set[str]:
        """标签器不是筛选器 —— 返回全部活跃证券。

        真正的过滤发生在 M6 风控层：按象限分配风险预算。
        调用方若期望「按象限缩池」，应改用 DalioAllWeatherFilter。
        """
        if self._storage is None:
            return set()

        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()
            return set(sec["symbol"].tolist())
        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            return set()

    def tag_quadrant(self, as_of: date) -> Dict[str, Quadrant]:
        """返回全部活跃证券的 {symbol: 象限} 映射（供 M6 消费）。"""
        if self._storage is None:
            return {}

        result: Dict[str, Quadrant] = {}
        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return result

            for _, row in sec.iterrows():
                sym = row["symbol"]
                # 行业缺失时给空串，classify_quadrant 会落默认象限 3
                industry = row.get("industry", "")
                result[sym] = classify_quadrant(industry)

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空标签
            pass

        return result

    def get_quadrant_symbols(self, quadrant: Quadrant, as_of: date) -> Set[str]:
        """返回属于指定象限的代码集合。"""
        tags = self.tag_quadrant(as_of)
        return {sym for sym, q in tags.items() if q == quadrant}

    def quadrant_distribution(self, as_of: date) -> Dict[Quadrant, int]:
        """返回各象限的标的数量（用于检查映射覆盖度是否合理）。"""
        tags = self.tag_quadrant(as_of)
        dist: Dict[Quadrant, int] = {1: 0, 2: 0, 3: 0, 4: 0}
        for q in tags.values():
            dist[q] = dist.get(q, 0) + 1
        return dist


class DalioAllWeatherFilter:
    """达利欧全天候"当前象限"硬筛选器。

    仅保留指定象限的股票。适用场景：宏观环境判断明确时（如明显滞涨），
    只留对应象限的股票。
    """

    name = "dalio_all_weather"
    description = "达利欧全天候当前象限筛选器（根据宏观环境切换象限）"

    def __init__(self, storage=None, active_quadrant: Quadrant = 3):
        self._storage = storage
        self.active_quadrant = active_quadrant

    def set_quadrant(self, quadrant: Quadrant) -> None:
        """动态切换当前象限（宏观环境判断变化时调用）。

        注意：本对象持有可变状态，多线程共享同一实例会互相干扰。
        """
        self.active_quadrant = quadrant

    def eligible(self, as_of: date) -> Set[str]:
        """只返回落在 active_quadrant 内的代码集合。"""
        if self._storage is None:
            return set()

        try:
            sec = self._storage.read_securities(as_of=as_of)
            if sec.empty:
                return set()

            result: Set[str] = set()
            for _, row in sec.iterrows():
                industry = row.get("industry", "")
                q = classify_quadrant(industry)
                if q == self.active_quadrant:
                    result.add(row["symbol"])

            return result

        except Exception:
            # 已知缺陷：异常静默吞掉，表现为空池
            return set()


# 模块级自注册：标签器 + 当前象限硬筛选器
dalio_tag = DalioRiskTagFilter()
dalio_weather = DalioAllWeatherFilter()
FILTER_REGISTRY[dalio_tag.name] = dalio_tag
FILTER_REGISTRY[dalio_weather.name] = dalio_weather