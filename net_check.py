"""net_check.py — 网络连通性体检（DNS / TCP / TLS / HTTP 四层，带硬超时）

【01 模块定位】
  层归属：运维诊断工具（不依赖本项目任何模块，纯标准库 + requests）。
  上游依赖：`socket` / `ssl` / `threading`（标准库）、`requests`（HTTP 段）。
  下游引用：人工排障（数据同步大面积失败时先跑它，区分「网络问题」与「接口问题」）。

【02 作用与目的】
  四层递进定位网络故障：
    1. `[DNS]` 解析 `baidu` / 东财两个数据中心域名 —— 判断 DNS / hosts / 代理劫持；
    2. `[TCP]` 连 `223.5.5.5:443`（阿里 DNS）、`1.1.1.1:443`（境外）、
       `127.0.0.1:10808` / `7890`（本机代理端口）—— 判断直连与代理是否可用；
    3. `[TLS]` 对 baidu / 东财做 TLS 握手 —— 判断证书 / SNI / 中间人；
    4. `[HTTP]` 实际 GET 一次 —— 判断应用层可用性与响应体大小。

  为什么用线程超时而不是 socket timeout：
    `socket` 超时只覆盖单次读写，DNS 解析、TLS 握手、代理转发都可能各自挂住；
    本脚本用 `threading.Thread.join(seconds)` 给**每个动作整体**加硬上限，
    超时即放弃该动作继续下一个 —— 保证体检总耗时有界。

  每项输出三态：`OK <值> (耗时)` / `FAIL <异常> (耗时)` / `TIMEOUT >Ns`。

【03 输入 / 输出】
  输入：无（目标地址硬编码在 `main()` 内）。
  输出：`data/tmp/net_check.log`（**每次运行前 `unlink` 重建**）+ 控制台。

【04 关键口径】
  - **超时预算**：DNS 5s / TCP 6s / TLS 8s / HTTP 12s，逐层放宽；
  - **`run_with_timeout` 不杀线程**：超时只是「不再等」，`daemon=True`
    的线程仍在后台跑到自然结束（进程退出时被回收）；
  - **`dns()` 只取 `AF_INET` 第一个结果**：不关心 IPv6 / 多 IP 轮询；
  - **`tcp()` 超时 4s**（socket 层），外层再包 6s 线程超时；
  - **HTTP 带 `Referer: data.eastmoney.com`**：东财接口对无 Referer 请求更易拒绝。

【05 限制与已知缺陷】
  - **硬编码绝对路径 + 硬编码目标**：换环境需改代码；
  - **超时线程不中断**：`join` 返回后线程仍在跑，多轮快速调用会累积后台线程
    （本脚本只跑一轮，影响有限）；
  - **`box` 字典跨线程读写无锁**：依赖 CPython GIL 与「单写单读」时序，
    严格意义上不是线程安全写法；
  - **`dns()` 失败信息不区分**「域名不存在」与「DNS 服务器不可达」；
  - **代理端口探测只测 `127.0.0.1`**：不覆盖局域网代理；
  - **无退出码语义**：无论多少项失败都返回 0（无法做门禁）；
  - **`LOG.unlink(missing_ok=True)` 只在 `main()` 开头**：若中途崩溃，
    日志只保留到崩溃点（这符合预期，但需知悉）。

【06 维护指引】
  - 新增待测域名 → 直接加到 `main()` 对应分组的元组里，无需改结构；
  - 若升级为门禁 → 统计 FAIL/TIMEOUT 数量，`return 1`。
"""
from __future__ import annotations

import socket
import ssl
import sys
import threading
import time
import traceback
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
LOG = BASE / 'data' / 'tmp' / 'net_check.log'


def w(msg: str) -> None:
    print(msg, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(msg + '\n')


def run_with_timeout(fn, seconds: float, label: str):
    box = {'done': False, 'val': None, 'err': None}

    def target():
        try:
            box['val'] = fn()
        except Exception as e:
            box['err'] = f'{type(e).__name__}: {e}'
        finally:
            box['done'] = True

    t = threading.Thread(target=target, daemon=True)
    t0 = time.time()
    t.start()
    t.join(seconds)
    dt = time.time() - t0
    if not box['done']:
        w(f'{label:<28s} TIMEOUT >{seconds}s')
        return None
    if box['err']:
        w(f'{label:<28s} FAIL {box["err"]}  ({dt:.1f}s)')
        return None
    w(f'{label:<28s} OK {box["val"]}  ({dt:.1f}s)')
    return box['val']


def dns(host: str):
    return socket.getaddrinfo(host, 443, socket.AF_INET)[0][4][0]


def tcp(host: str, port: int):
    s = socket.create_connection((host, port), timeout=4)
    s.close()
    return 'connected'


def https(url_host: str):
    ctx = ssl.create_default_context()
    with socket.create_connection((url_host, 443), timeout=4) as raw:
        with ctx.wrap_socket(raw, server_hostname=url_host) as ss:
            return ss.version()


def main() -> int:
    LOG.unlink(missing_ok=True)
    w(f'--- net check @ {time.strftime("%Y-%m-%d %H:%M:%S")} ---')

    w('\n[DNS]')
    for h in ('www.baidu.com', 'datacenter-web.eastmoney.com', 'push2his.eastmoney.com'):
        run_with_timeout(lambda h=h: dns(h), 5, f'dns {h}')

    w('\n[TCP]')
    for h, p in (('223.5.5.5', 443), ('1.1.1.1', 443), ('127.0.0.1', 10808), ('127.0.0.1', 7890)):
        run_with_timeout(lambda h=h, p=p: tcp(h, p), 6, f'tcp {h}:{p}')

    w('\n[TLS]')
    for h in ('www.baidu.com', 'datacenter-web.eastmoney.com'):
        run_with_timeout(lambda h=h: https(h), 8, f'tls {h}')

    w('\n[HTTP]')
    def http_get(url: str):
        import requests
        r = requests.get(url, timeout=(4, 6),
                         headers={'User-Agent': 'Mozilla/5.0',
                                  'Referer': 'https://data.eastmoney.com/'})
        return f'HTTP {r.status_code} {len(r.content)}b'

    run_with_timeout(lambda: http_get('https://www.baidu.com'), 12, 'get baidu')
    run_with_timeout(lambda: http_get(
        'https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_VALUEANALYSIS_DET'
        '&columns=SECURITY_CODE,TRADE_DATE&filter=(SECURITY_CODE%3D%22000001%22)'
        '&pageNumber=1&pageSize=5&source=WEB&client=WEB'), 14, 'get datacenter')
    run_with_timeout(lambda: http_get(
        'https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?lmt=5&klt=101'
        '&secid=0.000001&fields1=f1,f2,f3,f7&fields2=f51,f52,f53'), 14, 'get push2his')

    w('\n[ENV]')
    w(f'  HTTPS_PROXY={__import__("os").environ.get("HTTPS_PROXY")}')
    w(f'  HTTP_PROXY={__import__("os").environ.get("HTTP_PROXY")}')
    w(f'  NO_PROXY={__import__("os").environ.get("NO_PROXY")}')
    w('\n--- done ---')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        w('CRASH ' + traceback.format_exc())
        sys.exit(1)