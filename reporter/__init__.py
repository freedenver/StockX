"""reporter/__init__.py — 报告输出包门面（CsvWriter / WechatPusher）

【01 模块定位】
  层归属：v3 架构「输出域」· 报告（Reporter）子层包入口（门面 / Facade）。
  上游依赖：`reporter/csv_writer.py`、`reporter/wechat_push.py`。
  下游引用：日更脚本、CLI 入口。

【02 作用与目的】
  对外暴露两种输出形态：
    - `CsvWriter`：把推荐结果落成 CSV（含涨跌幅的红绿标记符号）；
    - `WechatPusher`：把推荐结果格式化成企微 Markdown 并推送。
  **本文件不含逻辑**，只有 import + `__all__`。

【03 输入 / 输出】
  无输入。import 后暴露 2 个符号。

【04 关键口径】
  - **两个出口互相独立**：CSV 落盘与企微推送可分别调用，无先后依赖。
  - **`__all__` 是公开契约**：`from reporter import *` 只拿到这两个类。

【05 限制与已知缺陷】
  - **无 HTML / PDF 报告出口**：当前只有 CSV 与企微 Markdown 两种形态。
  - **`WechatPusher` 内嵌硬编码 webhook**（详见 `reporter/wechat_push.py` 05 节），
    导入本包不会触发网络，但一旦实例化就会用该默认地址。

【06 维护指引】
  - 新增输出形态（HTML / PDF / 邮件）→ 新增模块并在此重导出，
    保持「每形态一个模块 + 门面统一导出」的结构。
"""
from .csv_writer import CsvWriter
from .wechat_push import WechatPusher

__all__ = ["CsvWriter", "WechatPusher"]