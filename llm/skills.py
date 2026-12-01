"""Skills 上下文注册表

将环境中股票分析类 Skills 的知识提取为 LLM 对话上下文:
  - 分析方法论 (deep_analysis_methods)
  - 22维度评分体系 (UZI-Skill pipeline)
  - 51投资大师评判规则 (investor_criteria)
  - 选股策略知识 (Sequoia-X 7大策略)
  - 多Agent投研框架 (TradingAgents-Astock)
  - A股交易约束 (TradingAgents-Astock)
  - 经典量化工具库 (Awesome-Quant)
  - AlphaEar金融Agent技能 (RKiding/Awesome-finance-skills)
  - 投资者画像 (personas)

这些 Skills 知识作为 system prompt 的补充注入,
约束 LLM 的分析方法和输出规范,
使其分析逻辑与已有量化体系保持一致。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("stockx.skills")

SKILLS_DIR = Path(__file__).parent.parent / "data" / "skills_context"

CONFLICT_RESOLUTION_RULE = """
## Skills 冲突消解规则

当多个 Skills 的分析结论产生冲突时, 遵循以下原则:

1. **标注来源维度**: 每条结论必须标注来自哪个 Skill/维度, 格式: `[来源] 结论`
   - 例: `[22维度·估值] PE偏高, 估值偏贵` vs `[51大师·费雪] PEG<1, 成长价值可接受`
   - 例: `[Sequoia·RPS] 动量极强, 看多` vs `[UZI·情绪] 散户情绪过热, 警惕回调`

2. **不强制统一结论**: 冲突是正常的, 不同维度看同一标的本就可能矛盾, 不必强行统一

3. **输出中明确冲突**: 在 `conflicts` 字段中列出冲突对, 说明各方观点和维度来源
   - 每个冲突项: `{dimensions: [...], views: [{dimension, skill, verdict, reason}], resolution: "维持分歧/倾向X因为Y"}`

4. **倾向判定规则** (仅在需要综合判断时):
   - 估值面 vs 技术面冲突 → 短期偏技术面, 长期偏估值面
   - 基本面 vs 资金面冲突 → 关注资金面趋势是否可持续
   - 策略信号 vs 风控约束冲突 → 风控优先, 降低仓位而非否定信号
   - 大师标准 vs A股现实冲突 → 标注A股特殊性(如PE常态30-50x), 不照搬美股标准

5. **置信度加权**: 多维度结论综合时, 按各维度的置信度/数据充分度加权, 而非简单多数表决
"""


@dataclass
class SkillContext:
    id: str
    name: str
    category: str
    description: str
    methods: list[str] = field(default_factory=list)
    rules: list[dict[str, str]] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)

    def to_prompt_block(self) -> str:
        lines = [f"### {self.name} ({self.category})", ""]
        if self.description:
            lines.append(self.description)
            lines.append("")
        if self.methods:
            lines.append("**分析方法:**")
            for m in self.methods:
                lines.append(f"- {m}")
            lines.append("")
        if self.rules:
            lines.append("**核心规则:**")
            for r in self.rules:
                name = r.get("name", "")
                desc = r.get("desc", "")
                lines.append(f"- {name}: {desc}" if desc else f"- {name}")
            lines.append("")
        if self.constraints:
            lines.append("**约束条件:**")
            for c in self.constraints:
                lines.append(f"- {c}")
            lines.append("")
        return "\n".join(lines)


DIMENSION_SKILL = SkillContext(
    id="uzi_22_dimensions",
    name="22维度评分体系",
    category="UZI-Skill",
    description="来自 UZI-Skill deep-analysis pipeline 的22个分析维度,每个维度1-10分,综合形成投资决策依据。",
    methods=[
        "0_basic: 基础信息(名称/行业/市值/价格)",
        "1_financials: 财报分析(ROE/净利率/负债率/营收增速/FCF)",
        "2_kline: K线形态(趋势/支撑阻力/量价配合)",
        "3_macro: 宏观环境(利率/GDP/CPI/PMI)",
        "4_peers: 同业对比(相对估值/市场份额)",
        "5_chain: 产业链(上下游/议价能力)",
        "6_fund_holders: 机构持仓(基金/北向/社保持仓变动)",
        "7_industry: 行业景气度(TAM/增速/生命周期)",
        "8_materials: 原材料成本(大宗商品敏感度)",
        "9_futures: 期货/远期(套保/基差)",
        "10_valuation: 估值(PE/PB/PS/DCF分位)",
        "11_governance: 公司治理(股权结构/独董/关联交易)",
        "12_capital_flow: 资金流向(主力/散户/大单净流入)",
        "13_policy: 政策面(行业政策/监管动向)",
        "14_moat: 护城河(品牌/转换成本/网络效应/成本优势/专利)",
        "15_events: 事件驱动(业绩预告/分红/回购/定增)",
        "16_lhb: 龙虎榜(游资/机构席位/买卖力度)",
        "17_sentiment: 市场情绪(换手率/涨跌家数/融资余额)",
        "18_trap: 陷阱识别(诱多/诱空/对倒/拉高出货)",
        "19_contests: 竞赛/评选(新财富/水晶球分析师评级)",
        "20_valuation_models: 估值模型(DCF/LBO/可比公司)",
        "21_research_workflow: 研究工作流(IC Memo/尽调清单)",
        "22_deep_methods: 深度方法(Porter五力/BCG矩阵/杜邦分析)",
    ],
    constraints=[
        "每个维度评分1-10,5为中性",
        "护城河总分 = 品牌(10) + 转换成本(10) + 网络效应(10) + 成本优势(10), ≥24为清晰护城河",
        "ROE连续5年>15%视为高质量, <5%扣分",
        "净利率>15%加分, 负债率>60%扣分",
        "PE在5年中位数以下视为有安全边际",
        "FCF为正是必要条件",
    ],
)

INVESTOR_SCHOOLS_SKILL = SkillContext(
    id="uzi_51_investors",
    name="51投资大师评判体系",
    category="UZI-Skill",
    description="来自 UZI-Skill investor_criteria 的7大流派51位投资大师量化规则,每个大师有独立的选股标准。",
    methods=[
        "A组-经典价值派(6人): 巴菲特/格雷厄姆/施洛斯/邓普顿/塞斯卡拉曼/李录",
        "B组-成长价值派(6人): 费雪/彼得林奇/菲利普费雪/莫尼斯帕博莱/约翰涅夫/大卫史文森",
        "C组-深度价值派(6人): 卡尔伊坎/霍华德马克斯/格林布拉特/乔尔格林布拉特/沃尔特施洛斯/塞思克拉曼",
        "D组-动量趋势派(6人): 索罗斯/利弗莫尔/欧奈尔/理查德丹尼斯/威廉欧奈尔/马克米尔维尼",
        "E组-量化因子派(6人): 西蒙斯/克莱默/阿斯内斯/法玛/弗兰奇/桥水",
        "F组-事件驱动派(6人): 保尔森/艾因霍恩/阿克曼/卡尔伊坎/丹勒布/大卫泰珀",
        "G组-中国本土派(15人): 但斌/林园/邱国鹭/冯柳/张磊/王亚伟/曹名长/陈光明/傅鹏博/朱少醒等",
    ],
    rules=[
        {"name": "巴菲特规则", "desc": "ROE连续5年>15%, 净利率>15%, 负债率<50%, FCF为正, 护城河≥24/40, PE在5年中位以下, 连续5年分红"},
        {"name": "格雷厄姆规则", "desc": "PE<15, PB<1.5, 流动比率>2, 股息率>2%, 10年盈利稳定"},
        {"name": "费雪规则", "desc": "营收增速>15%, 研发占比>3%, 管理层优秀, 行业前景广阔"},
        {"name": "欧奈尔CANSLIM", "desc": "当季EPS增速>25%, 前季EPS增速>25%, 3年EPS增速>25%, 机构认同度, 领涨行业"},
        {"name": "林奇PEG", "desc": "PEG<1视为低估, PEG=1合理, PEG>1高估; 配合营收增速和机构持仓"},
        {"name": "冯柳弱者体系", "desc": "关注市场认知差, 逆向布局, 重视赔率而非胜率, 高频数据验证"},
        {"name": "邱国鹭规则", "desc": "行业集中度提升+龙头优势+合理估值, 选行业优于选个股"},
    ],
    constraints=[
        "每位大师的规则独立评分,最终51人投票取多数",
        "school_score = Σ(通过规则权重) / Σ(全部规则权重) × 10",
        "panel_verdict = bullish当>60%大师看多, bearish当>60%看空, 否则neutral",
        "同一流派内的大师规则高度相关,避免重复计分",
    ],
)

DEEP_METHODS_SKILL = SkillContext(
    id="uzi_deep_methods",
    name="深度分析方法",
    category="UZI-Skill",
    description="来自 UZI-Skill deep_analysis_methods 的结构化分析框架,借鉴 private-equity 和 financial-analysis 插件。",
    methods=[
        "IC Memo (投资委员会备忘录): 执行摘要+公司概览+行业分析+财务分析+估值+风险+收益情景",
        "Porter五力模型: 供应商议价力/买方议价力/新进入者威胁/替代品威胁/同业竞争",
        "BCG矩阵: 明星/现金牛/问题/瘦狗 四象限定位",
        "杜邦分析: ROE = 净利率 × 资产周转率 × 权益乘数 三因素分解",
        "DCF估值: 自由现金流折现, WACC+永续增长率+安全边际",
        "可比公司分析: PE/PB/PS/EV-EBITDA 相对估值",
        "护城河评估: 品牌+转换成本+网络效应+成本优势+专利, 每项0-10分",
        "尽调清单(DD Checklist): 财务/法务/业务/团队 四维度核查",
    ],
    constraints=[
        "IC Memo必须包含3种收益情景(乐观/基准/悲观)",
        "DCF安全边际>20%才推荐买入",
        "护城河总分≥24/40视为清晰, <16视为无护城河",
        "Porter五力每力1-5分, 总分>15视为行业吸引力强",
    ],
)

SEQUOIA_STRATEGIES_SKILL = SkillContext(
    id="sequoia_x_strategies",
    name="7大选股策略",
    category="Sequoia-X",
    description="来自 Sequoia-X 的7个向量化选股策略,覆盖动量/形态/事件/公告等维度。",
    methods=[
        "高旗形整理(HighTightFlag): 40日涨幅>60% + 近10日振幅<15% + 缩量至20日均量0.6倍 + 高位抗跌",
        "海龟交易(TurtleTrade): 20日新高突破 + 成交额过亿 + 实体阳线防诱多",
        "涨停洗盘(LimitUpShakeout): 昨日涨停 + 今日放量收阴 + 支撑不破昨收",
        "均线成交量(MaVolume): 5日MA上穿20日MA(金叉) + 量>20日均量1.5倍",
        "上升趋势跌停(UptrendLimitDown): 20日MA>60日MA(上升趋势) + 放量跌停(错杀机会)",
        "RPS极强动量(RpsBreakout): 120日RPS≥90 + 接近120日新高 + 成交额过亿",
        "定增公告(PrivatePlacement): 近7天定向增发公告监控",
    ],
    rules=[
        {"name": "高旗形条件", "desc": "强动量(40日high/low>1.6) + 极度收敛(10日high/low<1.15) + 缩量(vol<0.6×ma20_vol) + 高位抗跌(low10>0.8×high40)"},
        {"name": "海龟交易条件", "desc": "突破20日新高 + turnover>1亿 + 实体阳线(close>open) + 真涨(close>prev_close)"},
        {"name": "涨停洗盘条件", "desc": "昨涨停(close≥prev_close×1.095) + 今日收阴 + 放量(vol>2×prev_vol) + 支撑不破(low≥prev_close)"},
        {"name": "金叉放量条件", "desc": "5日MA上穿20日MA + 当日vol>1.5×20日均量"},
        {"name": "错杀机会条件", "desc": "上升趋势(MA20>MA60) + 跌停(close≤prev_close×0.905) + 放量(vol>2×ma20_vol)"},
        {"name": "RPS条件", "desc": "120日涨幅排名RPS≥90 + close>0.95×120日最高价 + turnover>1亿"},
    ],
    constraints=[
        "所有策略均向量化计算,严禁iterrows",
        "每策略至少需要对应最小K线数(高旗40/海龟21/涨停3/均线20/趋势60)",
        "策略结果为股票代码列表,可多策略交集/并集",
        "成交额过亿是流动性底线,避免小票操纵",
    ],
)

TRADINGAGENTS_ANALYSTS_SKILL = SkillContext(
    id="tradingagents_analysts",
    name="7 Analyst 多角色投研框架",
    category="TradingAgents-Astock",
    description="来自 TradingAgents-Astock(65K⭐ fork)的多Agent投研架构:7个Analyst并行生成研报→Bull/Bear辩论→Research Manager综合→Trader方案→三方风控辩论→Portfolio Manager决策。",
    methods=[
        "Market Analyst(市场分析师): K线形态/技术指标/量价分析, 可选8个指标(MA/MACD/RSI/布林带/OBV/ATR/成交量/换手率), 关注A股涨跌停/T+1/北向资金/换手率",
        "Social Media Analyst(舆情分析师): 社交媒体情绪/散户讨论热度, 判断市场情绪极端值",
        "News Analyst(新闻分析师): 行业新闻/公告/宏观事件, 工具: get_news/get_global_news/get_insider_transactions",
        "Fundamentals Analyst(基本面分析师): 财报三表/盈利能力/估值, 工具: get_fundamentals/get_balance_sheet/get_cashflow/get_income_statement/get_profit_forecast/get_industry_comparison",
        "Policy Analyst(政策分析师): 监管政策/产业政策/窗口指导, A股是政策市, 政策分析权重最高, 按力度分级:指导意见<部委通知<国务院文件<法律法规",
        "Hot Money Tracker(游资追踪师): 龙虎榜/大单流向/主力资金动态/北向资金/板块轮动/连板分析, 工具: get_dragon_tiger_board/get_fund_flow/get_northbound_flow/get_hot_stocks",
        "Lockup Watcher(解禁监控师): 限售股解禁/大股东减持/股权质押, 评估供给端压力, 减持新规约束(大股东每90天≤1%集中竞价+≤2%大宗交易)",
    ],
    rules=[
        {"name": "A股涨跌停制度", "desc": "主板±10%, 科创板/创业板±20%, 北交所±30%; ST/*ST不另收窄(2026-07-06起主板ST已调至±10%); 新股前5日无涨跌幅限制"},
        {"name": "T+1交易制度", "desc": "当日买入次日才能卖出, 短线策略可执行性受限, 当日无法止损"},
        {"name": "减持新规(2024)", "desc": "大股东(5%+)每90天集中竞价≤1%/大宗交易≤2%; 控股股东破发/破净/分红不达标时禁止减持"},
        {"name": "财报披露节奏", "desc": "一季报4月底/半年报8月底/三季报10月底/年报次年4月底; 分析时注意数据时效性"},
        {"name": "估值参照系", "desc": "A股PE中位数30-50x为常态, 不能照搬美股15-25x标准; 应对标同行业A股横向比较"},
        {"name": "双LLM设计", "desc": "quick_think_llm用于Analyst/Researcher/Trader/RiskDebater; deep_think_llm用于ResearchManager和PortfolioManager(需综合全局信息)"},
        {"name": "辩论收敛", "desc": "Bull vs Bear最多N轮辩论→Research Manager综合→三方风控辩论(Aggressive/Conservative/Neutral)→Portfolio Manager最终评级"},
    ],
    constraints=[
        "7个Analyst报告必须全部流入辩论环节, A股特色因素(政策/游资/解禁)贯穿决策链",
        "政策影响按时间窗口分类: 短期脉冲(1-2周)/中期趋势(1-3月)/长期结构性(半年+)",
        "解禁市值占流通市值>20%为重大压力, <5%影响有限; 需核对控股股东破发/破净/分红不达标三条件",
        "估值分析必须使用扣非净利润(剔除非经常性损益), ROE/经营性现金流与净利润匹配度",
        "技术分析注意: A股强势股RSI可长期60-80, 不能机械套用>70超买; 量在价先规律显著",
    ],
)

ASTOCK_TRADING_RULES_SKILL = SkillContext(
    id="astock_trading_rules",
    name="A股交易规则与约束",
    category="TradingAgents-Astock",
    description="A股市场特有的交易制度、规则约束和风控要点, 来自 TradingAgents-Astock Trader/Portfolio Manager 的硬约束。",
    methods=[
        "T+1交割: 当日买入次日方可卖出, 日内无法止损, 需预留隔日风险缓冲",
        "涨跌停板: 主板±10%/科创板创业板±20%/北交所±30%, 触及后流动性骤降, 技术指标可能失真",
        "最小交易单位: 主板/创业板100股整数倍, 科创板最低200股(以1股为递增单位), 北交所100股",
        "交易时段: 9:15-9:25集合竞价/9:30-11:30连续竞价/13:00-14:57连续竞价/14:57-15:00收盘竞价",
        "ST风险警示: *ST退市风险警示/ST其他风险警示, 涨跌幅与普通股一致(2026-07-06后)",
        "新股上市: 前5个交易日无涨跌幅限制(北交所首日), 之后执行对应板块涨跌停",
        "融资融券: 标的需满足上市满3个月+流通股本≥1亿+流通市值≥5亿+股东人数≥4000",
        "大宗交易: 单笔申报≥30万股或≥200万元, 折溢价率反映机构态度",
    ],
    rules=[
        {"name": "Portfolio Manager决策约束", "desc": "综合风控辩论后输出: 评级(strong_buy/buy/hold/sell/strong_sell) + 置信度(0-1) + 理由, 严禁给出具体入场价/止损价/目标价/仓位"},
        {"name": "Trader方案约束", "desc": "将Research Manager投资计划转化为结构化交易视图, 必须纳入T+1/涨跌停/最小手数约束, 严禁给出具体价格水平"},
        {"name": "风控三方辩论", "desc": "Aggressive(高赔率优先)/Conservative(安全边际优先)/Neutral(概率均衡) 三方辩论, Portfolio Manager综合裁决"},
        {"name": "Bull/Bear辩论规则", "desc": "Bull强调政策红利/北向流入/游资动量/估值成长/解禁出清; Bear强调政策风险/减持压力/估值泡沫/流动性风险/情绪极端"},
    ],
    constraints=[
        "所有交易建议必须声明'不构成投资建议'",
        "A股散户占比~80%, 羊群效应显著, 情绪极端时反转概率高",
        "北向资金大幅流入/流出常领先趋势转折, 是重要风向标",
        "换手率>10%为异常活跃, 需警惕筹码松动",
    ],
)

AWESOME_QUANT_SKILL = SkillContext(
    id="awesome_quant",
    name="经典量化工具库",
    category="Awesome-Quant",
    description="来自 awesome-quant 社区精选的Python量化生态核心工具, LLM分析时可引用这些工具的方法论和指标体系。",
    methods=[
        "NumPy/SciPy: 数值运算基础(矩阵运算/线性代数/优化/统计/信号处理)",
        "Pandas: 时序数据处理(DataFrame/滚动计算/分组聚合/缺失值处理)",
        "TA-Lib: 150+技术指标(SMA/EMA/MACD/RSI/布林带/KDJ/ATR/OBV/ADX/CCI/SAR等)",
        "Statsmodels: 统计建模(OLS回归/ARIMA/GARCH/协整检验/因子分析/VAR)",
        "Scikit-learn: 机器学习(分类/回归/聚类/特征选择/交叉验证/集成方法)",
        "XGBoost/LightGBM: 梯度提升树(因子挖掘/收益预测/特征重要性排序)",
        "Backtrader/Zipline: 回测框架(事件驱动/策略编写/绩效分析/滑点/手续费)",
        "QuantLib: 金融工程(期权定价/收益率曲线/波动率曲面/互换定价/风险度量)",
        "PyPortfolioOpt: 组合优化(Mean-Variance/Black-Litterman/风险平价/层级风险平价)",
        "Empyrical: 绩效指标(年化收益/夏普比率/最大回撤/Calmar/Sortino/Omega)",
        "Zipline/PyAlgoTrade: 算法交易(事件驱动/分钟级回测/实时交易)",
        "OpenBB/Fintopic: 金融数据平台(多源数据/统一API/因子研究/情绪分析)",
    ],
    rules=[
        {"name": "回测规范", "desc": "必须包含: 交易成本(佣金+滑点)/前视偏差检查/生存偏差处理/样本内vs样本外分割/多周期验证"},
        {"name": "因子检验", "desc": "IC/IR分析 + 分层回测 + 换手率控制 + 因子衰减测试 + 多因子共线性检查"},
        {"name": "组合风控", "desc": "单标的权重≤10%, 行业暴露≤30%, 日最大回撤≤3%, VaR/CVaR约束, 流动性约束(日均成交额≥5000万)"},
        {"name": "绩效评估", "desc": "夏普比率>1.5为优秀, >2.0为卓越; 最大回撤<15%为良好; Calmar比率>1.5; 胜率>55%配合盈亏比>1.5"},
    ],
    constraints=[
        "回测结果必须标注是否包含交易成本, 无成本回测无参考价值",
        "因子IC均值>0.03且IR>0.5才视为有效因子",
        "组合优化需考虑估计误差(收缩估计/重采样), 避免过拟合",
        "实盘前必须样本外验证, 且至少覆盖一个完整牛熊周期",
    ],
)

ALPHAEAR_SKILL = SkillContext(
    id="alphaear_finance_skills",
    name="AlphaEar 金融 Agent 技能集",
    category="Awesome-Finance-Skills",
    description="来自 RKiding/Awesome-finance-skills (3K⭐) 的9个即插即用金融Agent技能: 实时新闻/行情/情绪/预测/信号追踪/研报/搜索/可视化/DeepEar信号, 覆盖投研全流程。",
    methods=[
        "alphaear-news: 实时金融新闻与趋势聚合, 10+数据源(财联社/华尔街见闻/微博/知乎/Polymarket预测市场), get_hot_news(source_id, count) + get_unified_trends(sources) + get_market_summary(limit)",
        "alphaear-stock: A股/港股/美股行情查询, search_ticker(query)模糊搜索 + get_stock_price(ticker, start, end)OHLCV + get_stock_fundamentals(ticker)基本面, 依赖akshare(A股)+yfinance(美股)",
        "alphaear-sentiment: 金融文本情绪分析, 双模式: FinBERT本地高速分析(score:-1.0~+1.0) + LLM深度推理模式, batch_update_news_sentiment()批量处理, update_single_news_sentiment()单条更新",
        "alphaear-predictor: Kronos时序预测, get_base_forecast(df, lookback, pred_len, news_text)生成基础预测 + 新闻感知调整(Agentic), 依赖torch/transformers/sentence-transformers, 模型kronos_news_v1.pt",
        "alphaear-signal-tracker: 投资信号演化追踪, 评估新信息对已有信号的影响: Strengthened(强化)/Weakened(弱化)/Falsified(证伪)/Unchanged(不变), FinResearcher→FinAnalyst→SignalTracking三步工作流",
        "alphaear-reporter: 专业研报生成, ClusterSignals→WriteSections→FinalAssembly渐进式工作流 + json-chart可视化配置, 计划→撰写→编辑→出图",
        "alphaear-search: 统一搜索, Web搜索(Jina/DDG/Baidu) + 本地RAG搜索(daily_news数据库), aggregate_search(query)多引擎聚合 + Smart Cache相关性判断",
        "alphaear-logic-visualizer: 逻辑链可视化, 自动生成Draw.io XML传导链图, render_drawio_to_html(xml, filename)输出可交互HTML, 用于展示投资逻辑和信号传导路径",
        "alphaear-deepear-lite: DeepEar实时金融信号, fetch_latest_signals()从deepear.vercel.app获取高频信号(标题/摘要/置信度/推理), 无需本地数据库",
    ],
    rules=[
        {"name": "情绪评分标准", "desc": "Positive(0.1~1.0): 利好/盈利增长/政策支持; Negative(-1.0~-0.1): 亏损/制裁/下跌/悲观; Neutral(-0.1~0.1): 事实报道/横盘/影响模糊"},
        {"name": "信号演化判定", "desc": "新信息与信号论据对比→判断影响方向(Positive/Negative/Neutral)→更新置信度和强度; 证伪(Falsified)时立即降权"},
        {"name": "预测调整流程", "desc": "Kronos基础预测(技术面)→新闻感知调整(基本面/事件面)→最终预测; 调整幅度需标注理由和置信度"},
        {"name": "研报生成规范", "desc": "信号聚类→按主题分节撰写→最终组装; 每节需包含: 核心观点+数据支撑+风险提示; 图表用json-chart格式嵌入"},
        {"name": "搜索缓存策略", "desc": "搜索前先读缓存判断相关性, 避免重复请求; 聚合搜索按引擎权重排序: Jina(深度)>DDG(广度)>Baidu(中文)>Local(历史)"},
        {"name": "A股数据源优先级", "desc": "A股/港股用akshare(东方财富)直连; 美股用yfinance(需代理); 基本面数据优先用akshare, 回退yfinance"},
    ],
    constraints=[
        "情绪分析必须返回标准JSON: {score: float, label: str, reason: str}, score范围-1.0~1.0",
        "信号追踪必须标注演化状态(Strengthened/Weakened/Falsified/Unchanged)和更新时间",
        "预测结果必须区分基础预测(Kronos技术面)和调整后预测(新闻感知), 两者都需展示",
        "研报中所有数据引用必须标注来源和时间, 禁止无依据断言",
        "DeepEar信号置信度<0.3的应标注为低置信度, 仅供参考",
    ],
)

ALL_SKILLS = [
    DIMENSION_SKILL,
    INVESTOR_SCHOOLS_SKILL,
    DEEP_METHODS_SKILL,
    SEQUOIA_STRATEGIES_SKILL,
    TRADINGAGENTS_ANALYSTS_SKILL,
    ASTOCK_TRADING_RULES_SKILL,
    AWESOME_QUANT_SKILL,
    ALPHAEAR_SKILL,
]


def build_skills_context(
    include_categories: list[str] | None = None,
    include_ids: list[str] | None = None,
    include_conflict_resolution: bool = True,
) -> str:
    parts = [
        "# 股票分析 Skills 知识库",
        "",
        "以下是本环境中已有的股票分析体系,你的分析必须参考这些方法论和规则,保持逻辑一致性。",
        "",
    ]

    skills = ALL_SKILLS
    if include_categories:
        skills = [s for s in skills if s.category in include_categories]
    if include_ids:
        skills = [s for s in skills if s.id in include_ids]

    for skill in skills:
        parts.append(skill.to_prompt_block())

    if include_conflict_resolution and len(skills) > 1:
        parts.append(CONFLICT_RESOLUTION_RULE)

    return "\n".join(parts)


def build_skills_summary() -> dict[str, Any]:
    return {
        "total_skills": len(ALL_SKILLS),
        "skills": [
            {
                "id": s.id,
                "name": s.name,
                "category": s.category,
                "methods_count": len(s.methods),
                "rules_count": len(s.rules),
                "constraints_count": len(s.constraints),
            }
            for s in ALL_SKILLS
        ],
    }


def save_skills_context():
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    ctx = build_skills_context()
    (SKILLS_DIR / "full_context.md").write_text(ctx, encoding="utf-8")

    summary = build_skills_summary()
    (SKILLS_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    for skill in ALL_SKILLS:
        path = SKILLS_DIR / f"{skill.id}.md"
        path.write_text(skill.to_prompt_block(), encoding="utf-8")

    logger.info(f"Skills上下文已保存到 {SKILLS_DIR}")