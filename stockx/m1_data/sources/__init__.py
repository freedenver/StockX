"""stockx/m1_data/sources/__init__.py — 数据源实现集合（包入口）

【01 模块定位】
  层归属：M1 数据层 · 数据源子包入口。
  下游引用：pipeline / sync 脚本按名取具体源实现。

【02 作用与目的】
  汇聚各数据源实现类，供上层按需选择。约定：一个源一个文件；
  新增源 = 新增一个文件 + 一次 register_data_source() 调用（在 registries.py 侧登记）。

【03 输入 / 输出】
  无函数。导出：PyTdxSource（通达信 TCP 主通道）、TencentSource（腾讯兜底通道）。

【04 关键口径】
  - 导入顺序即依赖：本文件会连带导入 pytdx 与 tencent 的全部依赖，属重导入。
  - 数据源优先级（PRM 20-20）：腾讯 / 交易所官方 > 新浪 > 东财，本包不承载该策略，
    优先级由调用方（pipeline / 回补脚本）决定。

【05 限制与已知缺陷】
  - 仅导出两个源；fund_flow / etf_flow 虽在同目录但未在此导出，需按完整路径引用。
  - 导入本包不触发任何网络请求，但也**不做连通性校验**，源可用性需调用方自检。

【06 维护指引】
  - 新增源 → 在此 import 并写入 __all__，同时在 registries.py 与 architecture.md 登记。
"""
from .pytdx import PyTdxSource
from .tencent import TencentSource

__all__ = ["PyTdxSource", "TencentSource"]