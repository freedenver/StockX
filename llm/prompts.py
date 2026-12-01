"""LLM 分析 Prompt 模板

为不同分析场景提供结构化 prompt:
  - 个股深度分析
  - 板块热点分析
  - 每日市场综述
  - 风险提示
  - 投资建议综合

Skills 上下文自动注入:
  - 22维度评分体系 (UZI-Skill)
  - 51投资大师评判规则 (UZI-Skill)
  - 深度分析方法 (UZI-Skill)
  - 7大选股策略 (Sequoia-X)
  - 7 Analyst多角色投研框架 (TradingAgents-Astock)
  - A股交易规则与约束 (TradingAgents-Astock)
  - 经典量化工具库 (Awesome-Quant)
  - AlphaEar金融Agent技能集 (Awesome-Finance-Skills)
"""
from __future__ import annotations

from .skills import build_skills_context

SYSTEM_ANALYST = """你是一位专业的A股证券分析师,拥有20年投研经验。你的分析风格:
1. 数据驱动: 基于提供的量化指标和K线数据进行分析,不凭感觉
2. 多维度: 综合基本面、技术面、资金面、行业面
3. 客观中立: 给出看多/看空/中性的明确判断,附带置信度
4. 风险意识: 始终提示潜在风险,不盲目乐观
5. 简洁专业: 用专业术语但避免冗长,重点突出
6. 维度标注: 每条分析结论标注来源维度,如[估值面][技术面][资金面]; 多维度冲突时在conflicts字段中说明

输出格式: 按要求的JSON结构输出,不要添加额外内容。"""

SYSTEM_RISK_ANALYST = """你是一位专注风险控制的量化分析师。你的职责:
1. 识别个股和组合层面的主要风险
2. 评估风险等级(高/中/低)和发生概率
3. 提供风险对冲或规避建议
4. 关注: 估值风险、流动性风险、行业政策风险、财务风险、技术面风险

输出格式: 按要求的JSON结构输出。"""

SYSTEM_MARKET_STRATEGIST = """你是一位宏观策略分析师,擅长把握市场节奏和板块轮动。你的职责:
1. 判断当前市场整体环境(牛市/震荡/熊市)
2. 识别强势板块和弱势板块
3. 发现板块轮动信号
4. 给出仓位和配置建议

输出格式: 按要求的JSON结构输出。"""


def build_stock_analysis_prompt(
    code: str,
    name: str,
    score: float,
    signal: str,
    confidence: float,
    reasons: list[str],
    kline_summary: dict | None = None,
    valuation_summary: dict | None = None,
    capital_summary: dict | None = None,
    sectors: list[str] | None = None,
    include_skills: bool = True,
) -> str:
    parts = [f"请对以下A股进行深度分析:\n"]

    if include_skills:
        skills_ctx = build_skills_context()
        parts.append("---")
        parts.append(skills_ctx)
        parts.append("---\n")

    parts.append(f"## 基本信息")
    parts.append(f"- 代码: {code}")
    parts.append(f"- 名称: {name}")
    parts.append(f"- 所属板块: {', '.join(sectors) if sectors else '未知'}")

    parts.append(f"\n## 量化引擎评分")
    parts.append(f"- 综合得分: {score:.1f}/100")
    parts.append(f"- 信号: {signal}")
    parts.append(f"- 置信度: {confidence:.1%}")
    if reasons:
        parts.append(f"- 评分理由:")
        for r in reasons:
            parts.append(f"  - {r}")

    if kline_summary:
        parts.append(f"\n## K线技术面")
        for k, v in kline_summary.items():
            parts.append(f"- {k}: {v}")

    if valuation_summary:
        parts.append(f"\n## 估值基本面")
        for k, v in valuation_summary.items():
            parts.append(f"- {k}: {v}")

    if capital_summary:
        parts.append(f"\n## 资金流向")
        for k, v in capital_summary.items():
            parts.append(f"- {k}: {v}")

    parts.append(f"""
## 请输出以下JSON结构:
```json
{{
  "verdict": "bullish/bearish/neutral",
  "confidence": 0.0-1.0,
  "headline": "一句话核心观点(20字内)",
  "analysis": {{
    "technical": "[技术面] 技术面分析(50-100字,标注维度来源)",
    "fundamental": "[基本面] 基本面分析(50-100字,标注维度来源)",
    "capital": "[资金面] 资金面分析(50-100字,标注维度来源)",
    "industry": "[行业面] 行业面分析(50-100字,标注维度来源)"
  }},
  "conflicts": [
    {{
      "dimensions": ["维度A", "维度B"],
      "views": [
        {{"dimension": "维度A", "skill": "来源Skill", "verdict": "bullish/bearish", "reason": "该维度的判断理由"}},
        {{"dimension": "维度B", "skill": "来源Skill", "verdict": "bearish/bullish", "reason": "该维度的判断理由"}}
      ],
      "resolution": "维持分歧/倾向维度A因为.../短期偏X长期偏Y"
    }}
  ],
  "risks": ["风险1", "风险2"],
  "catalysts": ["催化剂1", "催化剂2"],
  "target_price": null,
  "stop_loss_price": null,
  "position_suggestion": "轻仓/标准/重仓/观望",
  "time_horizon": "短线/中线/长线"
}}
```

注意:
- analysis中每段分析必须以[维度]开头标注来源
- conflicts数组: 仅当多维度结论冲突时填写,无冲突则为空数组
- resolution: 说明如何处理该冲突(维持分歧/倾向某方/分期限对待)""")
    return "\n".join(parts)


def build_market_review_prompt(
    date: str,
    top_bullish: list[dict],
    top_bearish: list[dict],
    hot_sectors: list[dict] | None = None,
    market_index: dict | None = None,
    include_skills: bool = True,
) -> str:
    parts = [f"请对 {date} 的A股市场进行综述分析:\n"]

    if include_skills:
        skills_ctx = build_skills_context(
            include_categories=["UZI-Skill", "Sequoia-X", "TradingAgents-Astock", "Awesome-Finance-Skills"],
        )
        parts.append("---")
        parts.append(skills_ctx)
        parts.append("---\n")

    if market_index:
        parts.append(f"## 大盘指数")
        for k, v in market_index.items():
            parts.append(f"- {k}: {v}")

    if top_bullish:
        parts.append(f"\n## 今日看多TOP{len(top_bullish)}")
        for i, s in enumerate(top_bullish, 1):
            parts.append(f"{i}. {s.get('name',s.get('code','?'))} ({s.get('code','?')}) "
                         f"得分{s.get('score',0):.1f} - {s.get('headline','')}")

    if top_bearish:
        parts.append(f"\n## 今日看空TOP{len(top_bearish)}")
        for i, s in enumerate(top_bearish, 1):
            parts.append(f"{i}. {s.get('name',s.get('code','?'))} ({s.get('code','?')}) "
                         f"得分{s.get('score',0):.1f} - {s.get('headline','')}")

    if hot_sectors:
        parts.append(f"\n## 热门板块")
        for s in hot_sectors:
            parts.append(f"- {s.get('name','?')}: 涨幅{s.get('change_pct',0):.2f}%")

    parts.append(f"""
## 请输出以下JSON结构:
```json
{{
  "market_verdict": "bullish/bearish/neutral",
  "market_confidence": 0.0-1.0,
  "headline": "今日市场一句话总结(30字内)",
  "analysis": "[宏观面+资金面] 市场分析(100-200字,标注维度来源)",
  "sector_rotation": "[板块面] 板块轮动判断(50-100字)",
  "conflicts": [
    {{
      "dimensions": ["维度A", "维度B"],
      "views": [
        {{"dimension": "维度A", "skill": "来源Skill", "verdict": "bullish/bearish", "reason": "理由"}},
        {{"dimension": "维度B", "skill": "来源Skill", "verdict": "bearish/bullish", "reason": "理由"}}
      ],
      "resolution": "维持分歧/倾向X因为Y"
    }}
  ],
  "suggestion": "操作建议(50-100字)",
  "watch_sectors": ["关注板块1", "关注板块2"],
  "risk_alert": "风险提示(50字内)"
}}
```

注意: conflicts仅当多维度结论冲突时填写,无冲突则为空数组""")
    return "\n".join(parts)


def build_risk_alert_prompt(
    portfolio: list[dict],
    market_condition: str = "normal",
    include_skills: bool = True,
) -> str:
    parts = ["请对以下持仓/推荐组合进行风险评估:\n"]

    if include_skills:
        skills_ctx = build_skills_context(
            include_ids=["uzi_22_dimensions", "uzi_51_investors", "astock_trading_rules", "awesome_quant", "alphaear_finance_skills"],
        )
        parts.append("---")
        parts.append(skills_ctx)
        parts.append("---\n")

    parts.append(f"市场环境: {market_condition}")
    parts.append(f"\n## 持仓列表")
    for i, s in enumerate(portfolio, 1):
        parts.append(f"{i}. {s.get('name',s.get('code','?'))} ({s.get('code','?')}) "
                     f"得分{s.get('score',0):.1f} 信号{s.get('signal','?')}")

    parts.append(f"""
## 请输出以下JSON结构:
```json
{{
  "overall_risk": "high/medium/low",
  "risk_score": 0-100,
  "headline": "风险一句话总结",
  "risks": [
    {{"type": "估值/流动性/政策/财务/技术", "level": "high/medium/low", "desc": "[维度] 描述(标注来源)", "affected": ["受影响股票"]}}
  ],
  "conflicts": [
    {{
      "dimensions": ["维度A", "维度B"],
      "views": [
        {{"dimension": "维度A", "skill": "来源Skill", "verdict": "风险高/风险低", "reason": "理由"}},
        {{"dimension": "维度B", "skill": "来源Skill", "verdict": "风险低/风险高", "reason": "理由"}}
      ],
      "resolution": "维持分歧/倾向X因为Y"
    }}
  ],
  "suggestions": ["建议1", "建议2"]
}}
```

注意: risks中desc必须以[维度]标注来源; conflicts仅当多维度风险评估冲突时填写""")
    return "\n".join(parts)