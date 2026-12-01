# StockX 选股规则手册（SSM）

> 体例：飞机维修手册（AMM）。规则按章节编号，条目号唯一，可直接引用（如 `SSM 20-10`）。
> 生效性：本项目全部会话自动加载。工程侧规则见 [project_rules.md](project_rules.md)（PRM）。
> **限值唯一来源**：所有数值常量写在 `stockx/hard_constraints.py` 顶部常量区。本手册只登记**条目与常量名**，`禁止` 在此复制数值副本（避免代码与文档两处漂移）。

---

## 00 手册说明

**00-10 适用范围**
约束「什么样的标的可以进候选池、可以进最终组合」。不含因子合成、组合优化、回测验证（那些见 `docs/architecture.md` 的 M3–M7）。

**00-20 三态判定**
每个标的在闸门处只有三种结局：`通过` / `淘汰（记录违反项）` / `淘汰（记录缺失项）`。`禁止` 出现「存疑放行」第四种状态。

**00-30 与评分的关系**
硬约束是**入场券**，不是加分项。未过闸的标的 `禁止` 参与任何维度排名、`禁止` 获得跨维次数奖金或涨停奖金、`禁止` 进入最终组合。

---

## 05 硬约束限值表（C1–C7）

| 编号 | 名称 | 判定条件（指针式，数值见常量） | 常量 | 经济学依据 |
|---|---|---|---|---|
| C1 | 估值有效性 | `PE_TTM > 0` 且 `PB_MRQ > 0` | — | 亏损与负净资产无法用估值锚定，任何"便宜"都是伪便宜 |
| C2 | 交易不过热 | 换手率 `< MAX_TURNOVER_PCT` | `MAX_TURNOVER_PCT` | 单日换手超阈值即情绪过热，次日回落概率高 |
| C3 | 规模流动性 | 总市值 `> MIN_TOTAL_MV_YI` | `MIN_TOTAL_MV_YI` | 微盘壳资源缺乏机构承接，价格由散户情绪定价 |
| C4 | 估值不处历史高位 | PE 5 年分位 `< MAX_PE_QUANTILE_PCT` **且** `PB_MRQ < MAX_PB_MRQ`；豁免：分位 `< DEEP_VALUE_PE_QUANTILE` 且 `PB < DEEP_VALUE_PB` | `MAX_PE_QUANTILE_PCT` / `MAX_PB_MRQ` / `PE_QUANTILE_YEARS` / `MIN_PE_SAMPLES` / `DEEP_VALUE_PE_QUANTILE` / `DEEP_VALUE_PB` | Shiller CAPE 分位均值回归：高分位已透支远期回报；深度价值豁免避免系统性错杀银行/地产/资源 |
| C5 | 趋势非下跌期 | 不在 Weinstein Stage 4（收盘价 `< MA_LONG` 且 `MA_LONG` 下行超 `MA200_SLOPE_EPS`） | `TREND_WINDOW_DAYS` / `MA_SHORT` / `MA_LONG` / `MA_SLOPE_LOOKBACK` / `MA200_SLOPE_EPS` | 跌破长期均线且均线下行 = 机构派发完成后的下跌段，便宜也是下跌中继 |
| C6 | 量能结构不过热 | `禁止` 换手 `>= TURNOVER_HOT_PCT` 且量比 `>= VOL_RATIO_HOT` 同时成立 | `TURNOVER_HOT_PCT` / `VOL_RATIO_HOT` / `VOL_RATIO_EXTREME` / `VOL_BASE_DAYS` | 大换手 + 大放量同时出现是高位派发或游资对倒的典型签名 |
| C7 | 中小盘流动性 | 市值落在 `MIN_TOTAL_MV_YI ~ SMALL_CAP_BAND_YI` 区间时，`AMOUNT_WINDOW_DAYS` 日均成交额 `> MIN_AVG_AMOUNT_YI` | `SMALL_CAP_BAND_YI` / `MIN_AVG_AMOUNT_YI` / `AMOUNT_WINDOW_DAYS` | 刚过规模门槛但成交清淡的"流动性断层区"，冲击成本高，机构进出困难 |

**05-10 已固化条款**
C1–C3 于 2026-11-03 固化，`禁止` 放宽。放宽必须走 SSM 50 章变更程序。

**05-20 新增条款的最小充分性**
新增约束 `必须` 同时满足：① 有明确经济学或实证依据；② 有本地数据可计算（或同轮补齐数据同步）；③ 在 2026-11-03 全市场池上有可量化淘汰率；④ 有边界单元测试。缺一项即 `禁止` 落地。

---

## 10 fail-closed 原则（最高优先）

**10-10 缺失即不通过**
任何约束字段缺失（含历史样本不足、均线样本不足、回退窗口内无数据）`必须` 判定为**不通过**，`禁止` 默认通过、`禁止` 插值、`禁止` 零填充。

**10-20 回退口径**
字段优先取 `trade_date` 当日；当日缺失 `必须` 回退最近可得交易日（`LOOKBACK_DAYS` 窗口内）。回退后仍缺失按 10-10 处理。

**10-30 终检断言**
最终组合输出前 `必须` 跑 `assert_no_violation()`。一旦发现组合内存在违反硬约束的标的，`必须` 抛出 `HardConstraintViolation` 中断流程，`禁止` 降级为警告后继续输出。

---

## 20 评分侧调节规则

**20-10 资金流因子调节**
主力净流入打分 `禁止` 直接按绝对值给分，`必须` 受两个条件打折：
- 换手率 `< FLOW_MIN_TURNOVER_PCT` → 资金流无承接，按 `FLOW_DISCOUNT_LOW_TURNOVER` 打折
- PE 分位 `> FLOW_MAX_PE_QUANTILE` → 高位流入是接盘，按 `FLOW_DISCOUNT_HIGH_VALUATION` 打折

理由：资金流是"果"不是"因"。低换手的高流入多为大宗/协议转让，高分位的高流入多为派发对手盘。

**20-20 量能联合分档**
换手率与量比 `必须` 联合判定，`禁止` 单指标给分。分档由 `volume_regime_score()` 统一实现，阈值常量见 `TURNOVER_*` / `VOL_RATIO_*`。
判定语义：低换手低量比 = 死水；换手适中 + 量比温和放大 = 健康活跃；换手高 + 量比高 = 偏热；换手高 + 量比极高 = 派发。

**20-30 估值口径自动切换**
当净利率 `> HIGH_MARGIN_PCT` 或投资收益占营业利润 `> HIGH_INV_INCOME_PCT` 时，`必须` 自动切换为 PB + 股息率口径，`禁止` 继续用 PE。
理由：高净利率常来自非经常性损益，高投资收益占比使 PE 失真；此类标的的估值锚是资产与现金回报。

**20-40 口径一致性**
TOP10 与筛选器 `必须` 复用同一套口径函数（`load_valuation_mode()` / `dividend_yield_pct()`），`禁止` 各自实现一份。

---

## 25 策略层（趋势跟随 / 红利低估值）

**25-10 定位**
策略层 `禁止` 替代硬约束闸门。策略只在**已过闸**标的集合内做二次归类与加分（SSM 00-30：未过闸标的不参与策略加分），`禁止` 用策略命中把未过闸标的拉回候选池。

**25-20 趋势跟随（Stage-2 突破跟随）**
| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 多头排列 | 收盘价 `> MA_LONG` 且 `MA_SHORT > MA_LONG` | `TREND_WINDOW_DAYS` / `TREND_MA_SHORT` / `TREND_MA_LONG` |
| 长期均线上行 | `MA_LONG` 近 `TREND_SLOPE_LOOKBACK` 日涨幅 `> TREND_MA_SLOPE_MIN_PCT` | `TREND_SLOPE_LOOKBACK` / `TREND_MA_SLOPE_MIN_PCT` |
| 动量与相对强度 | 60 日动量、120 日相对强度达标 | `TREND_MOMENTUM_DAYS` / `TREND_RS_DAYS` / `TREND_MIN_MOMENTUM_PCT` / `TREND_MIN_RS_PCT` |
| 不追高 | 距 120 日高点回撤不超过上限 | `TREND_MAX_DRAWDOWN_PCT` |
| 量能健康 | 量比落在健康区间 | `TREND_VOL_HEALTHY_LOW` / `TREND_VOL_HEALTHY_HIGH` / `TREND_VOL_BASE_WINDOW` |
| 流动性 | `TREND_AMOUNT_WINDOW` 日均成交额达标 | `TREND_AMOUNT_WINDOW` / `TREND_MIN_AVG_AMOUNT_YI` |

经济学依据：Weinstein 第二阶段 / CANSLIM —— 机构完成吸筹后推升，期望收益来自趋势延续；必须与价值因子独立打分，否则会被估值因子系统性压制。

**25-30 红利低估值（红利 + 低估值）**
| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 股息率 | 近 `DIV_WINDOW_DAYS` 现金分红 / 收盘价 `>= DIV_MIN_YIELD_PCT` | `DIV_WINDOW_DAYS` / `DIV_MIN_YIELD_PCT` / `DIV_YIELD_FULL_PCT` |
| 分红连续性 | 最近 `DIV_CONTINUITY_YEARS` 个完整年度每年都有现金分红 | `DIV_CONTINUITY_YEARS` |
| 估值分位 | PE 处 `DIV_PE_QUANTILE_YEARS` 年分位 `< DIV_MAX_PE_QUANTILE_PCT`，样本 `>= DIV_MIN_PE_SAMPLES` | `DIV_PE_QUANTILE_YEARS` / `DIV_MAX_PE_QUANTILE_PCT` / `DIV_MIN_PE_SAMPLES` |
| 利润含金量 | 最近年报 经营现金流 / 净利润 `>= DIV_MIN_OCF_TO_NP` | `DIV_MIN_OCF_TO_NP` / `DIV_OCF_FULL_RATIO` |
| ROE 稳定性 | 近 `DIV_ROE_YEARS` 年 ROE 标准差 `< DIV_MAX_ROE_STD_PCT`，年度样本 `>= DIV_MIN_ROE_SAMPLES` | `DIV_ROE_YEARS` / `DIV_MAX_ROE_STD_PCT` / `DIV_MIN_ROE_SAMPLES` |
| 杠杆可控 | 资产负债率 `< DIV_MAX_DEBT_RATIO_PCT`；`DIV_FINANCE_INDUSTRIES` 豁免 | `DIV_MAX_DEBT_RATIO_PCT` / `DIV_DEBT_FULL_PCT` / `DIV_FINANCE_INDUSTRIES` |
| 交易与估值有效性 | 换手 `< MAX_TURNOVER_PCT` 且 `0<PE`、`0<PB` | `MAX_TURNOVER_PCT` |

经济学依据：股息率是唯一能被真实现金流验证的估值锚，但只取高股息会掉进「一次性大比例分红 / 借债分红 / 周期顶部高分红」陷阱；分红连续性、利润含金量、ROE 稳定性、杠杆可控四层交叉验证，加 PE 分位估值锚，才能过滤伪高股息。

**25-40 优先级加分口径**
策略命中折算为综合评分加分：`STRATEGY_PRIORITY_BASE` 定各策略基准分（红利低估值高于趋势跟随），`STRATEGY_PRIORITY_SCORE_WEIGHT` 定策略分折算权重，单条上限 `STRATEGY_PRIORITY_MAX`。`禁止` 让高优先级策略的加分区间与低优先级策略重叠。

**25-50 fail-closed**
策略层与硬约束同口径：任一关键字段缺失即不入选，`禁止` 插值、`禁止` 零填充（SSM 10-10）。

**25-60 口径一致性**
策略判定只允许在 `stockx/strategy_screens.py` 实现一份，`UniverseFilter` 适配层与推荐引擎 `禁止` 各自重写判定逻辑。

**25-70 可转债双低（独立成榜）**
定位：可转债与股票是两类资产（转债有债底、强赎条款、转股价值锚），`禁止` 与股票池混池打分、`禁止` 参与股票跨维奖金与涨停奖金。转债榜单独立输出、独立排序、独立基准日。

| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 价格不过高 | 转债价格 `<= CB_MAX_PRICE` | `CB_MAX_PRICE` |
| 溢价率可控 | 转股溢价率 `<= CB_MAX_PREMIUM_PCT` | `CB_MAX_PREMIUM_PCT` |
| 双低值 | `双低值 = 价格 + 溢价率百分点 <= CB_MAX_DOUBLE_LOW` | `CB_MAX_DOUBLE_LOW` |
| 规模流动性 | 剩余规模 `>= CB_MIN_SCALE_YI`（规模满分对应值 `CB_SCALE_FULL_YI`） | `CB_MIN_SCALE_YI` / `CB_SCALE_FULL_YI` |
| 信用下限 | 债项评级 `>= CB_MIN_RATING`（满分档 `CB_GOOD_RATING`） | `CB_RATING_ORDER` / `CB_MIN_RATING` / `CB_GOOD_RATING` |

经济学依据：双低值把「价格贵」与「转股贵」合成单一坐标 —— 低价保证债底保护（下行有底），低溢价保证股性不被透支（上行能跟），二者同时低才同时具备「跌不动 + 涨得动」。规模与评级两条附加闸门过滤流动性枯竭与信用尾部风险（低评级转债的双低值常由信用折价制造，不是真便宜）。

**25-71 数据口径**
输入表只允许 `cb_bond_daily`；转股溢价率 `必须` 由本地按「转债价格 / 转股价值 − 1」自算（同一时刻自洽），`禁止` 直接采用外部接口给出的溢价率字段。基准日 `必须` 单独取 `cb_bond_daily` 最新日，`禁止` 沿用股票基准日（两表交易日不必同日）。

历史日的转债价与正股价 `必须` 同取**不复权**收盘（前复权价与未复权转股价错配，会系统性扭曲转股价值与溢价率）。转股价 / 评级 / 剩余规模取东财元数据的当前快照，历史上若发生转股价调整（分红送股触发），该日转股价值与溢价率带偏差 —— 该偏差 `禁止` 以插值或反推修正，须在报告口径说明中标注。

**25-72 fail-closed 与独立输出**
价格、转股价值、评级、规模任一缺失即淘汰（SSM 10-10）；`screen_all()` `必须` 以 `include_cb=False` 排除转债，转债榜单由 `screen_cb_double_low()` 单独产出。

---

**25-73 价值投资轨道（质量价值 / 深度价值 / 均衡价值，独立成轨）**
定位：价值投资是与趋势跟随、红利低估值、可转债双低**并列的第四条轨道**，四条轨道各自独立选股、独立排序、结果并列展示，`禁止` 互相替代、`禁止` 混池统一打分。价值轨道回答「估值与盈利质量是否同时站得住」，`禁止` 用作择时或动量判断。

判定顺序固定为六层，前层不过即淘汰、不再计算后层（`stockx/value_screens.py::_evaluate()`）：

| 层 | 名称 | 判定条件（指针式） | 常量 |
|---|---|---|---|
| ① | SSM 闸门 | 必须先通过 C1–C7 全部硬约束 | 见 05 章 |
| ② | 估值闸门 | `0<PE_TTM<=VALUE_MAX_PE_TTM`；`0<PB_MRQ<=VALUE_MAX_PB`（金融企业 `<=VALUE_MAX_PB_FINANCE`）；总市值 `>=VALUE_MIN_MV_YI`；PE 5 年分位 `<VALUE_MAX_PE_QUANTILE_PCT` | `VALUE_MAX_PE_TTM` / `VALUE_MAX_PB` / `VALUE_MAX_PB_FINANCE` / `VALUE_MIN_MV_YI` / `VALUE_MAX_PE_QUANTILE_PCT` / `VALUE_FINANCE_INDUSTRIES` |
| ③ | 盈利质量 | ROE `>=VALUE_MIN_ROE_PCT`；两年 ROE 变动 `>= -VALUE_MAX_ROE_DROP_PCT`（大幅下滑否决） | `VALUE_MIN_ROE_PCT` / `VALUE_MAX_ROE_DROP_PCT` |
| ④ | 现金流 | 经营现金流/净利润 `>=VALUE_MIN_OCF_TO_NP`；近 `VALUE_MIN_OCF_YEARS` 个年报经营现金流连续为正；自由现金流 `>=VALUE_MIN_FCF_YI`；资产负债率 `<VALUE_MAX_DEBT_RATIO_PCT`（金融豁免） | `VALUE_MIN_OCF_TO_NP` / `VALUE_MIN_OCF_YEARS` / `VALUE_MIN_FCF_YI` / `VALUE_MAX_DEBT_RATIO_PCT` |
| ⑤ | 内在价值 | 安全边际 `>=DCF_MIN_MARGIN_OF_SAFETY_PCT`；内在价值 `<=0` 判 `invalid` 淘汰（SSM 30-10） | `DCF_FORECAST_YEARS` / `DCF_DISCOUNT_RATE_PCT` / `DCF_TERMINAL_GROWTH_PCT` / `DCF_GROWTH_CAP_PCT` / `DCF_GROWTH_FLOOR_PCT` / `DCF_MIN_MARGIN_OF_SAFETY_PCT` |
| ⑥ | 筹码结构 | 股东户数环比增幅 `<HOLDER_MAX_SURGE_PCT`（暴增否决）；缺失只记 0 分不淘汰 | `HOLDER_MAX_SURGE_PCT` / `HOLDER_SHRINK_FULL_PCT` |

**25-74 内在价值口径**
工商企业 `必须` 用两段式 FCF 折现：显式预测期 `DCF_FORECAST_YEARS` 年（增速取近两年营收增速并截断到 `DCF_GROWTH_FLOOR_PCT ~ DCF_GROWTH_CAP_PCT`），其后按 `DCF_TERMINAL_GROWTH_PCT` 永续折现，折现率固定 `DCF_DISCOUNT_RATE_PCT`；权益价值 = 企业价值 − 净债务（负债合计 − 货币资金），每股内在价值 = 权益价值 / 股本（股本 = 总市值 / 收盘价）。
`VALUE_FINANCE_INDUSTRIES` 内的行业 `必须` 改用戈登锚：合理 PB = ROE / (折现率 − 永续增速)，内在价值 = 收盘价 × 合理 PB / 当前 PB；`禁止` 对金融企业套用 DCF（存贷款变动使经营现金流与自由现金流完全失真），其现金流层与负债率层整体跳过、对应打分置 0。
经济学依据：DCF 是「未来可分配现金」的折现，适合资产可折旧、现金流可预测的工商企业；银行的现金流由资产负债规模驱动而非盈利质量，价值锚只能是「净资产 × 合理 PB」，而合理 PB 由可持续 ROE 决定（戈登增长模型）。

**25-75 财务与时间口径**
财务项 `必须` 只取年度报告（12-31），`禁止` 混用季报（季节性会让 ROE 与含金量失真）；ROE = 归母净利润 / 归母股东权益（期末摊薄），缺失时退回 净利润 / 所有者权益合计。
ROE 稳定性 `必须` 用「两年变动」而非红利策略的「5 年标准差」——库内年报仅两期全覆盖，强行算 5 年会把全市场判缺失（两轨道的差异属数据可得性约束，不是口径冲突）。
金额单位 `必须` 分开：`valuation.total_mv` 为亿元，`financials_raw.value` 为元，收盘价为元；派生字段统一带 `_yi` / `_pct` 后缀，`禁止` 混用。

**25-76 fail-closed 与有意偏离**
估值、ROE、经营现金流、自由现金流、营收历史、折现参数任一缺失 `必须` 淘汰（SSM 10-10），`禁止` 插值、`禁止` 零填充。
唯一例外：股东户数缺失**不淘汰、只记 0 分**（数据仅覆盖两期，一刀切会大面积误杀）；该例外已登记于 `value_screens.py` 04/05 节，`禁止` 扩大适用范围。

**25-77 分档与优先级**
命中标的分三档并列展示：`quality_value`（ROE `>=VALUE_QUALITY_ROE_PCT` 且未大幅下滑）、`deep_value`（PB `<=VALUE_DEEP_PB` 且 PE `<=VALUE_DEEP_PE` 且分位 `<=VALUE_DEEP_PE_QUANTILE_PCT`）、`balanced`（其余命中）。分档 `必须` 只影响分组展示，`禁止` 影响总分排序。
若接入推荐引擎，加分 `必须` 走 `value_priority_bonus()`：`VALUE_PRIORITY_BASE` 定各档基准分（质量价值 > 深度价值 > 均衡价值），`VALUE_PRIORITY_SCORE_WEIGHT` 定折算权重，单条上限 `VALUE_PRIORITY_MAX`；`禁止` 与策略轨道的加分区间重叠。

**25-78 口径一致性**
价值判定与打分只允许在 `stockx/value_screens.py` 实现一份，`禁止` 在推荐引擎、报告层或筛选器适配层重写判定；C1–C7 闸门只允许调用 `stockx/hard_constraints.py`，`禁止` 在本轨道内复制闸门逻辑。
阈值变更 `必须` 走 SSM 40 章程序，并同步 `tests/test_value_screens.py` 的边界用例。

---

**25-80 多维度并列推荐看板（MDR-1.1，独立成板、不合并打分）**
定位：看板回答「同一天里不同逻辑各自认为哪些标的突出、为什么」。它**不是第五条选股轨道**，而是把已过闸标的按七条股票维度（价值投资 / 红利低估值 / 质量成长 / 筹码集中 / 趋势跟随 / Sequoia-X 形态 / 资金动能）与一条独立资产维度（可转债双低）**并列输出**的汇总层。
`禁止` 把任一维度的分数加权求和成单一总分或单一排名。理由：① 资产类别不同（转债有债底与强赎条款，SSM 25-70）；② 持有期不同（价值/红利按年、筹码按季、趋势按周、资金按日）；③ 锚与量纲不可通约（DCF / 股息率 / PEG / 均线结构 / 主力净额 / 股东户数）；④ 合成会让「便宜但在下跌」与「昂贵但很强势」打平，恰好丢掉各自最有信息量的部分。
`禁止` 在本层重写任何轨道判定：价值只调 `value_screens._evaluate()`，红利/趋势/转债只调 `strategy_screens`，Sequoia-X 只调 `sequoia_screens.screen_sequoia()`，闸门只调 `hard_constraints.apply_hard_constraints()`（SSM 25-60 / 25-78 / 25-83 / 25-86）。实现只允许在 `stockx/multi_dim_recommend.py` 一份。

**25-81 维度登记与「不可合并」理由**
每条维度 `必须` 在 `DIMENSION_SPECS` 登记 label / horizon / anchor / signal / why_separate 五项，看板文末 `必须` 透出 why_separate。

| 维度 | 持有期 | 锚 | 信号来源 | 不可合并理由 |
|---|---|---|---|---|
| 价值投资 | 1–3 年 | 内在价值与安全边际 | 财务与估值 | 回报来自价格回归价值，与趋势/资金的时间尺度不可通约 |
| 红利低估值 | 1–3 年 | 股息率与分红可持续性 | 现金分红 + 估值分位 + 利润含金量 | 收益来自现金分派而非价格变化，口径与 DCF 轨道不共享 |
| 质量成长 | 1–2 年 | PEG | 年报营收/利润增速 + ROE + 经营现金流 | 价值轨道对 `PE>VALUE_MAX_PE_TTM` 一律否决，合并会让成长股被价值闸门系统性误杀 |
| 筹码集中 | 1–2 季度 | 股东户数环比 | 股东户数 + 户均持股市值 | 信号来自股东结构而非价格或财务，更新频率为季度 |
| 趋势跟随 | 2–8 周 | 均线结构（Stage-2） | 价格 / 均线 / 量比 | 收益来自趋势延续，与按年计的价值信号合成会互相抵消 |
| Sequoia-X 形态 | 1–6 周 | 形态与量价结构 | 日 K 形态 + 量能 + 横截面 RPS 分位 | 趋势维度要求「不追高、量比 ≤ 上限、回撤 ≤ 上限」，而涨停洗盘 / 上升趋势跌停 / 高旗形整理恰好发生在放量、回撤、涨停附近，两条轨道入场条件互相否决；并入趋势维度会把逆势形态全部筛掉 |
| 资金动能 | 1–4 周 | 主力净流入持续性与承接 | `fund_flow_daily` 主力净额 + 换手 + 涨幅 | 资金流是「果」不是「因」（SSM 20-10），并入价值总分等于把派发对手盘当利好 |
| 可转债双低 | 1–3 季度 | 双低值 | 转债价格 + 转股溢价率 | 独立资产类别，禁止与股票混池打分、禁止参与股票共振（SSM 25-70） |

**25-82 质量成长（GARP）条目**
在已过闸集合内判定，全部满足才命中：

| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 估值上限 | `PE_TTM <= GARP_MAX_PE` | `GARP_MAX_PE` |
| 营收增速 | 最近两个年报营收增速 `>= GARP_MIN_REV_GROWTH_PCT` | `GARP_MIN_REV_GROWTH_PCT` |
| 利润增速 | 归母净利润增速 `>= GARP_MIN_NP_GROWTH_PCT` | `GARP_MIN_NP_GROWTH_PCT` |
| 盈利质量 | ROE `>= GARP_MIN_ROE_PCT` 且最近年报经营现金流为正 | `GARP_MIN_ROE_PCT` |
| PEG | `PEG = PE_TTM / 归母净利增速 <= GARP_MAX_PEG`（打分满分 `GARP_PEG_FULL`） | `GARP_MAX_PEG` / `GARP_PEG_FULL` |
| 规模 | 总市值 `>= GARP_MIN_MV_YI` | `GARP_MIN_MV_YI` |
| 行业排除 | 金融（`GARP_FINANCE_KEYWORDS`）与强周期（`GARP_CYCLICAL_KEYWORDS`）不适用 PEG | — |

经济学依据：林奇 PEG —— 成长必须被价格补偿，`PEG<=1` 为吸引区间；营收与利润双增长 + 经营现金流为正两道闸门用于排除「只降本不增收」与「纸面利润」的伪成长。

**25-83 筹码集中条目**

| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 户数下降 | 股东户数环比降幅 `>= HOLDER_MIN_SHRINK_PCT`（打分满分 `HOLDER_SHRINK_FULL_PCT`） | `HOLDER_MIN_SHRINK_PCT` / `HOLDER_SHRINK_FULL_PCT` |
| 户数下限 | 股东户数 `>= HOLDER_MIN_COUNT` | `HOLDER_MIN_COUNT` |
| 户均市值 | 户均持股市值（打分满分 `HOLDER_AVG_MV_FULL_WAN`） | `HOLDER_AVG_MV_FULL_WAN` |

经济学依据：户数下降 = 散户离场、筹码向大户集中，是吸筹阶段的股东结构证据。`HOLDER_MIN_COUNT` 用于排除户数过少的微盘壳资源（其户数变化不具统计意义）。
口径说明：本维度是专门的筹码维度，户数缺失**即淘汰**；与价值轨道「户数缺失只记 0 分」的例外（SSM 25-76）口径不同，两者 `禁止` 混用。

**25-84 资金动能条目**

| 条目 | 判定条件（指针式） | 常量 |
|---|---|---|
| 主力净额 | 近 `FLOW_WINDOW_DAYS` 日累计主力净流入 `>= FLOW_MIN_NET_YI`（满分 `FLOW_NET_FULL_YI`），有效天数 `>= FLOW_MIN_DAYS` | `FLOW_WINDOW_DAYS` / `FLOW_MIN_DAYS` / `FLOW_MIN_NET_YI` / `FLOW_NET_FULL_YI` |
| 连续性 | 窗口内净流入天数 `>= FLOW_MIN_INFLOW_DAYS` | `FLOW_MIN_INFLOW_DAYS` |
| 换手健康 | `TURNOVER_DEAD <= 换手 < TURNOVER_HOT_PCT` | `TURNOVER_DEAD` / `TURNOVER_HOT_PCT` |
| 不追高 | 近 `FLOW_RETURN_WINDOW` 日涨幅 `<= FLOW_MAX_20D_PCT` | `FLOW_RETURN_WINDOW` / `FLOW_MAX_20D_PCT` |
| 流动性 | 近 `FLOW_AMOUNT_WINDOW` 日日均成交额 `>= FLOW_MIN_AMOUNT_YI`（满分 `FLOW_AMOUNT_FULL_YI`） | `FLOW_AMOUNT_WINDOW` / `FLOW_MIN_AMOUNT_YI` / `FLOW_AMOUNT_FULL_YI` |
| 打折 | 打分 `必须` 按 SSM 20-10 打折：换手 `< FLOW_MIN_TURNOVER_PCT` × `FLOW_DISCOUNT_LOW_TURNOVER`；PE 分位 `> FLOW_MAX_PE_QUANTILE` × `FLOW_DISCOUNT_HIGH_VALUATION` | 同名常量（唯一来源 `hard_constraints.py`） |

数据口径：主力净额只取 `fund_flow_daily.main_amount`（元），`禁止` 使用 `main_pct`（库内该列存在量纲污染）；单标的窗口累计净流入超过 `FLOW_MAX_ABS_NET_YI` 视为量纲异常并按缺失处理。
经济学依据：净流入的**连续性**比单日暴量更能区分「持续吸筹」与「一日游对倒」；配合不追高与换手健康区间，避免在派发段接盘。

**25-85 共振、fail-closed 与口径一致性**
- 共振：同一标的在 `RESONANCE_MIN_DIMS` 条以上**股票维度**同日命中即单列提示；`禁止` 让可转债维度参与共振统计。共振只是提示，`禁止` 把共振次数当作胜率或概率使用（共振可能来自同一驱动因素被多维度重复计到）。
- 闸门：全部股票维度 `必须` 共用同一次 C1–C7 闸门结果，未过闸标的 `禁止` 进入任何维度（SSM 00-30）。
- fail-closed：各维度关键字段缺失即淘汰（SSM 10-10）。唯一例外 —— PE 5 年分位、量比、Weinstein 阶段只用于风险提示与打折，缺失不淘汰；该例外 `禁止` 扩大到估值、财务、户数、资金流字段。
- 口径一致性：判定实现只允许在 `value_screens.py` / `strategy_screens.py` / `sequoia_screens.py`，看板只允许在 `multi_dim_recommend.py` 做编排；阈值变更 `必须` 走 SSM 40 章程序并同步 `tests/test_multi_dim_recommend.py` / `tests/test_sequoia_screens.py` 边界用例。

**25-86 Sequoia-X 形态条目**
定位：七条「形态 + 量能」触发器，回答「哪只票今天出现了值得下手的结构」，`禁止` 用于回答「这只票值多少钱」。判定只允许在 `stockx/sequoia_screens.py` 实现一份，看板只调 `screen_sequoia()`。
七条策略中六条可实现、一条 fail-closed：

| 编号 | 策略 | 判定条件（指针式） | 常量 |
|---|---|---|---|
| 1 | 高旗形整理 | 旗杆 `SEQ_FLAG_RALLY_DAYS` 日涨幅 `>= SEQ_FLAG_RALLY_MIN_PCT`；旗面 `SEQ_FLAG_TIGHT_DAYS` 日振幅 `<= SEQ_FLAG_TIGHT_MAX_PCT`；旗面量能 `<= SEQ_MA_SLOW` 日均量 × `SEQ_FLAG_VOL_SHRINK_RATIO`；旗面低点 `>= 旗杆高点 × SEQ_FLAG_HOLD_MIN_RATIO` | `SEQ_FLAG_RALLY_DAYS` / `SEQ_FLAG_RALLY_MIN_PCT` / `SEQ_FLAG_TIGHT_DAYS` / `SEQ_FLAG_TIGHT_MAX_PCT` / `SEQ_FLAG_VOL_SHRINK_RATIO` / `SEQ_FLAG_HOLD_MIN_RATIO` |
| 2 | 海龟突破 | 收盘 `> SEQ_TURTLE_LOOKBACK` 日高点（不含当日）且 `> 开盘` 且 `> 前收`；量比 `>= 1`；成交额 `>= SEQ_TURTLE_MIN_AMOUNT_YI` | `SEQ_TURTLE_LOOKBACK` / `SEQ_TURTLE_MIN_AMOUNT_YI` |
| 3 | 涨停洗盘 | 昨日涨幅 `>= SEQ_LIMIT_MOVE_PCT`；今日收阴（`收盘 < 开盘`）；最低价 `>= 昨收`；量能 `>= 前一日 × SEQ_SHAKEOUT_VOL_MULT` | `SEQ_LIMIT_MOVE_PCT` / `SEQ_SHAKEOUT_VOL_MULT` / `SEQ_SHAKEOUT_MAX_DAYS` |
| 4 | 均线量能金叉 | `MA_FAST > MA_SLOW` 且昨日 `MA_FAST <= MA_SLOW`（金叉首日）；量能 `>= SEQ_MA_SLOW` 日均量 × `SEQ_MA_VOL_MULT` | `SEQ_MA_FAST` / `SEQ_MA_SLOW` / `SEQ_MA_VOL_MULT` |
| 5 | 上升趋势跌停 | `SEQ_UPTREND_MA_SHORT > SEQ_UPTREND_MA_LONG`（中期多头）；当日涨幅 `<= -SEQ_LIMIT_MOVE_PCT`；量能 `>= SEQ_MA_SLOW` 日均量 × `SEQ_LIMITDOWN_VOL_MULT` | `SEQ_UPTREND_MA_SHORT` / `SEQ_UPTREND_MA_LONG` / `SEQ_LIMIT_MOVE_PCT` / `SEQ_LIMITDOWN_VOL_MULT` |
| 6 | RPS 极强动量 | `RPS120 >= SEQ_RPS_MIN`；距 `SEQ_MAX_RPS_BARS` 日高点回撤 `<= SEQ_NEAR_HIGH_MAX_PCT`；样本 `>= SEQ_MAX_RPS_BARS`；成交额 `>= SEQ_RPS_MIN_AMOUNT_YI` | `SEQ_MAX_RPS_BARS` / `SEQ_RPS_MIN` / `SEQ_NEAR_HIGH_MAX_PCT` / `SEQ_RPS_MIN_AMOUNT_YI` |
| 7 | 定增公告 | **未实现**：本地库无 `announcements` 表，`禁止` 用其他字段替代；须在口径说明中明示缺失（`SEQUOIA_UNAVAILABLE_PATTERNS`） | `SEQ_PLACEMENT_LOOKBACK_DAYS` |

**25-87 RPS 与涨跌停口径**
RPS `必须` 按**全市场横截面**的 120 日涨幅分位计算（0–100，口径为「不超过该涨幅的样本占比」）；样本不足 `SEQ_MAX_RPS_BARS` 或基准价缺失的标的不参与排名、不获得 RPS。`禁止` 用固定涨幅阈值替代 —— 固定阈值在不同市况下含义漂移。
涨停/跌停 `必须` 以收盘相对前收 ±`SEQ_LIMIT_MOVE_PCT` 判定，不区分 10%/20%/30% 板块（创业板/科创板/北交所不会被漏判）；该口径偏宽属已知偏离，`禁止` 因此放宽其他维度的阈值。

**25-88 分值口径**
单条策略分值固定（`SEQUOIA_PATTERN_SCORES`），同一标的命中多条**累加后封顶** `SEQUOIA_SCORE_CAP`，`禁止` 加权求和。多条命中只代表形态共振，`禁止` 解读为期望收益更高。

**25-89 fail-closed**
K 线样本不足 `SEQ_MIN_BARS`、收盘价缺失、量能基准缺失、成交额缺失，对应策略即判不命中（SSM 10-10）；`禁止` 插值、`禁止` 零填充、`禁止` 用其他字段替代。

---

## 30 建模失效检测

**30-10 失效判定**
机构建模结果出现以下任一情形 `必须` 打 `invalid` 标记：DCF 内在价值 `<= 0`；IRR 截面标准差趋近于 0（`IRR_CROSS_SECTION_SD_MAX` 以内）。

**30-20 剔除动作**
`invalid` 模型的结论 `必须` 从评委裁决中剔除并重算共识；目标价、内在价值等派生字段 `必须` 置空并标注原因，`禁止` 把失效模型的数字继续透出到报告。

**30-30 剔除必须幂等**
剔除逻辑 `必须` 在已有剔除清单上累加，`禁止` 每次从空列表重建 —— 否则多轮检测会互相覆盖。

---

## 40 阈值变更控制程序

**40-10 变更前置**
调整任何阈值前 `必须` 先看「唯一主因归因」去重统计。理由：多约束叠加会重复计数，表面命中数严重高估真实边际影响（2026-11-03 实测 C4 表面命中 2,469 次，扣除与 C1 重叠后独立淘汰仅 877 只）。

**40-20 变更步骤**
1. 跑 `python _check_constraints.py`，记录变更前淘汰率与各约束边际贡献
2. 只改 `hard_constraints.py` 顶部常量，`禁止` 改判定函数
3. 跑 `python -m pytest tests/test_hard_constraints.py -q`，边界用例必须仍全绿
4. 重跑闸门统计，对比变更前后淘汰率与覆盖率的差值
5. 结论写入 `docs/CHANGELOG.md`，本手册 05 表若条目变化同步更新

**40-30 变更禁止项**
`禁止` 为了让某只标的入池而单独放宽阈值。`禁止` 引入"白名单/黑名单"绕过硬约束。

---

## 50 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| SSM-1.0 | 2026-11-04 | 首版。C1–C7 限值表建立（指针式，数值留在代码常量区）；fail-closed、评分侧调节、建模失效检测、阈值变更控制程序成章 |
| SSM-1.1 | 2026-11-04 | 新增 25 章「策略层（趋势跟随 / 红利低估值）」：定位（不得替代闸门、仅对已过闸标的加分）、两条策略的条目—常量指针表与经济依据、优先级加分口径、fail-closed、口径一致性 |
| SSM-1.2 | 2026-11-04 | 新增 25-70～25-72「可转债双低（独立成榜）」：禁止与股票池混池打分；五条件条目—常量指针表（`CB_MAX_PRICE` / `CB_MAX_PREMIUM_PCT` / `CB_MAX_DOUBLE_LOW` / `CB_MIN_SCALE_YI` / `CB_MIN_RATING`）；溢价率本地自算、基准日单独取 `cb_bond_daily`；fail-closed 与独立输出 |
| SSM-1.3 | 2026-11-06 | 25-71 补充历史日口径：转债价与正股价必须同取不复权收盘（前复权与未复权转股价错配会系统性扭曲转股价值与溢价率）；转股价/评级/规模取当前快照带来的历史偏差禁止插值或反推修正，须在报告口径说明中标注 |
| SSM-1.4 | 2026-11-11 | 新增 25-73～25-78「价值投资轨道（独立成轨）」：六层判定条目—常量指针表（SSM 闸门 → 估值 → 盈利质量 → 现金流 → 内在价值 → 筹码结构）；DCF 与金融 PB-ROE 戈登锚双口径（禁止对金融套用 DCF）；年报单一口径与两年 ROE 变动；fail-closed 唯一例外（股东户数缺失只记 0 分）；三档并列展示与优先级加分；口径一致性（判定只在 `value_screens.py` 一份） |
| SSM-1.5 | 2026-11-11 | 新增 25-80～25-85「多维度并列推荐看板（MDR-1.0）」：看板为汇总层、非第五条轨道，禁止加权合并成单一总分（四条理由）；维度登记表（六条股票维度 + 转债独立榜，含各自「不可合并」理由）；质量成长 GARP、筹码集中、资金动能三条新维度的条目—常量指针表；资金动能强制按 SSM 20-10 打折且禁用 `main_pct`；共振只提示不合并、转债维度禁止参与；fail-closed 与口径一致性 |
| SSM-1.6 | 2026-11-12 | 看板升级为 MDR-1.1：维度登记表由六条扩为**七条**股票维度（新增「Sequoia-X 形态」），补其「不可合并」理由（与趋势维度入场条件互相否决）；新增 25-86～25-89「Sequoia-X 形态条目」：七条策略的条目—常量指针表（高旗形整理 / 海龟突破 / 涨停洗盘 / 均线量能金叉 / 上升趋势跌停 / RPS 极强动量 / 定增公告）；定增公告因本地无 `announcements` 表 fail-closed 并须明示；RPS 强制全市场横截面分位、禁止固定涨幅阈值替代；涨跌停统一 ±`SEQ_LIMIT_MOVE_PCT` 判定（板块统一口径属已知偏离）；分值固定分累加封顶、禁止加权 |