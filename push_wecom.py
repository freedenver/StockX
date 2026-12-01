"""push_wecom.py — 读取选股 CSV，渲染成 Markdown 并推送企业微信（v2 链路出口）

【01 模块定位】
  层归属：v3/v2 混合链路的「推送出口」（独立脚本，不经 `reporter` 门面）。
  上游依赖：`data/stock_recommend_v2.csv`（`stock_recommend_v2.py` 的产物）、
           `notifier`（`WecomNotifier` / `NotifyResult`）。
  下游引用：人工执行 / 定时任务（选股跑完后推送日报）。

【02 作用与目的】
  把 `stock_recommend_v2.py` 落盘的 CSV 转成一份「人看」的企微日报：
    - 头部：全量 3999 只 → 通过硬约束 N 只（**3999 为硬编码常量**）；
    - `TOP 10` 表格：`# | 股票 | PE | PB | ROE | 综合`；
    - `格雷厄姆深度价值`：`PE<12 & PB<1.0 & ROE>8%`，取前 5；
    - `巴菲特品质优选`：`ROE>15% & PE<20`，取前 5。

  为什么单独一个脚本而不复用 `reporter/wechat_push.py`：
    后者面向 `Recommendation` 数据类（v3 组合层契约）；
    本脚本面向「CSV 列式数据」（v2 选股链路），两者数据形态不同。
    这是**双架构并行的历史产物**，不是刻意设计的两个出口。

  设计要点：
    - **`load_data()` 统一数值化 10 个列**：`pd.to_numeric(errors="coerce")`，
      非数值变 `NaN` 而非抛异常（后续格式化 `:.1f` 遇 `NaN` 输出 `nan`）；
    - **`name_map()` 内置 30 只名称字典**：CSV 里没有中文名，只能靠查表；
      查不到则回落显示代码；
    - **`top15 = df.head(15)`**：表格只取前 10，另 5 只留给后续可能的分组复用。

【03 输入 / 输出】
  输入：`data/stock_recommend_v2.csv`（`utf-8-sig`）。
  输出：控制台进度 + 企微群消息（Markdown 类型）。

【04 关键口径】
  - **`name_map` 键格式是 `sz000685` / `sh600502`**（市场前缀 + 6 位代码），
    故取值用 `row["code_full"]`（带前缀），**不是** `code`；
  - **`code_full` 缺失时回落 `code`**：`row.get("code_full", row.get("code", ""))`
    —— 但 `Series.get` 在列存在且值为 `NaN` 时返回 `NaN`，不会回落，见 05 节；
  - **表格数值格式**：`PE {:.1f}` / `PB {:.2f}` / `ROE {:.1f}%` / `综合 {:.0f}`；
  - **筛选阈值硬编码**：`PE<12`、`PB<1.0`、`ROE>8`、`ROE>15`、`PE<20`；
  - **顶部「全量 3999」是硬编码**，不随数据变化（口径漂移风险，见 05 节）。

【05 限制与已知缺陷】
  - **硬编码 webhook（严重）**：`WEBHOOK` 明文写死真实 key，与
    `reporter/wechat_push.py` 的 `WECHAT_WEBHOOK` **是同一个 key**，
    两处重复泄漏，需一并清理并重置。
  - **`name_map` 只覆盖 30 只**：其余标的在报告中**只显示代码**，
    可读性差；且名单硬编码，新股 / 改名后失效。
  - **「全量 3999」硬编码**：市场标的数变化后该数字变成错误信息，
    属**报告内容失真**（比不写更糟）。
  - **`row.get("code_full", row.get("code",""))` 的回落不生效**：
    `pandas.Series.get` 的默认值只在**键不存在**时使用；列存在但值为 `NaN` 时
    返回 `NaN`，`str(NaN)` → `"nan"`，`name_map("nan")` 返回空串 → 报告显示空名。
  - **`NaN` 直出**：`load_data` 用 `coerce` 后若某列整列非数值，
    格式化 `{pe:.1f}` 会渲染成 `nan`，报告出现 `nan` 字样。
  - **裸顶层代码（除 `main()` 外）**：`name_map` / `format_markdown` 是函数，
    但脚本无 `if __name__ == "__main__"` 保护的完整流程需确认（见文件尾部）。
  - **无空表保护**：CSV 为空时 `df.head(10)` 得空表，仍推送「全量 3999 / 通过 0」
    的空报告。
  - **`format_markdown` 无长度校验**：超 4096 字符会被 notifier 本地拒绝。
  - **`import sys` 未使用**（死 import）。

【06 维护指引】
  - **必修**：`WEBHOOK` 改读环境变量，并清理 git 历史（key 已泄漏）。
  - **必修**：`name_map` 改为从 `securities` 表或 CSV 名称列读取，
    禁止维护硬编码名单。
  - **必修**：去掉「3999」硬编码，改由 CSV 行数或元数据得出。
  - 若 v2 链路废弃 → 本脚本随 `stock_recommend_v2.py` 一并下线。
"""
import sys
import pandas as pd
from datetime import datetime
from notifier import WecomNotifier, NotifyResult

WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=c1d0ed34-73c0-4bc5-b557-5791a83d0b12"

CSV_PATH = "data/stock_recommend_v2.csv"


def load_data() -> pd.DataFrame:
    df = pd.read_csv(CSV_PATH, encoding="utf-8-sig")
    for c in ["pe_ttm", "pb_mrq", "roe", "composite", "value_score", "profit_score",
              "momentum_score", "capital_score", "trap_risk", "close", "pct_chg"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def name_map(code: str) -> str:
    NAMES = {
        "sz000685": "中山公用", "sz002966": "苏州银行", "sh600502": "安徽建工",
        "sz000651": "格力电器", "sz000543": "皖能电力", "sz002001": "新和成",
        "sz002582": "北鼎股份", "sz000612": "焦作万方", "sz000807": "云铝股份",
        "sz002266": "浙富控股", "sz002731": "萃华珠宝", "sz000885": "城发环境",
        "sz000415": "渤海租赁", "sh601600": "中国铝业", "sz002142": "宁波银行",
        "sz000333": "美的集团", "sh600064": "南京高科", "sz300770": "新媒股份",
        "sz002452": "长高电新", "sz002911": "佛燃能源", "sz000166": "申万宏源",
        "sz002736": "国信证券", "sz002352": "顺丰控股", "sh601668": "中国建筑",
        "sz002668": "TCL智家", "sz000792": "盐湖股份", "sz000987": "越秀资本",
        "sz001256": "炜冈科技", "sz000498": "山东路桥", "sz002244": "滨江集团",
    }
    return NAMES.get(code, "")


def format_markdown(df: pd.DataFrame) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    total = len(df)
    top15 = df.head(15)

    lines = [f"## 价值投资选股日报  {now}", ""]

    lines.append(f"> 全量: **3999** 只 | 通过硬约束: **{total}** 只")
    lines.append("")

    lines.append("### TOP 10")
    lines.append("")
    lines.append("| # | 股票 | PE | PB | ROE | 综合 |")
    lines.append("|:--|:--|:--|:--|:--|:--|")

    for i, (_, row) in enumerate(top15.head(10).iterrows()):
        code = str(row.get("code_full", row.get("code", "")))
        name = name_map(code) or code
        pe = row.get("pe_ttm", 0)
        pb = row.get("pb_mrq", 0)
        roe = row.get("roe", 0)
        score = row.get("composite", 0)
        lines.append(f"| {i+1} | {name} | {pe:.1f} | {pb:.2f} | {roe:.1f}% | **{score:.0f}** |")

    lines.append("")

    # Graham精选: PE<12 + PB<1.0 + ROE>8%
    graham = df[(df["pe_ttm"] < 12) & (df["pb_mrq"] < 1.0) & (df["roe"] > 8)].head(5)
    if not graham.empty:
        lines.append("### 格雷厄姆深度价值 (PE<12 PB<1 ROE>8%)")
        lines.append("")
        for _, row in graham.iterrows():
            code = str(row.get("code_full", row.get("code", "")))
            name = name_map(code) or code
            lines.append(f"> **{name}** PE{row['pe_ttm']:.1f} PB{row['pb_mrq']:.2f} ROE{row['roe']:.1f}%")

    lines.append("")

    # Buffett精选: ROE>15% + PE<20
    buffett = df[(df["roe"] > 15) & (df["pe_ttm"] < 20)].head(5)
    if not buffett.empty:
        lines.append("### 巴菲特品质优选 (ROE>15% PE<20)")
        lines.append("")
        for _, row in buffett.iterrows():
            code = str(row.get("code_full", row.get("code", "")))
            name = name_map(code) or code
            lines.append(f"> **{name}** ROE{row['roe']:.1f}% PE{row['pe_ttm']:.1f}")

    lines.append("")
    lines.append("---")
    lines.append(f"*报告由 StockX 自动生成*")

    return "\n".join(lines)


def main():
    print("读取推荐数据...")
    df = load_data()
    print(f"  {len(df)} 条记录")

    md = format_markdown(df)
    print(f"  Markdown {len(md)} 字符")

    if len(md) > 4000:
        print("  !! 超长({})，截断...".format(len(md)))
        md = md[:3990] + "\n\n*...内容过长已截断*"

    print("推送到企业微信...")
    n = WecomNotifier(WEBHOOK)
    r = n.send_markdown(md)

    if r.ok:
        print("  推送成功!")
    else:
        print(f"  推送失败: errcode={r.errcode} {r.error}")
        sys.exit(1)


if __name__ == "__main__":
    main()