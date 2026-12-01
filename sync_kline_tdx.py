"""sync_kline_tdx.py — 通达信官网盘后包同步当日日线（腾讯源被风控时的备用路径）

【01 模块定位】
  层归属：M1 数据层的 **CSV 层日 K 补写**脚本（只改 `data/csv/a_daily_kline/*.csv`）。
  上游依赖：通达信官网盘后包 `g4day/{yyyymmdd}.zip`（**一次 HTTP 拿全市场**）、
           新浪源（仅 `--repair` 修复分支使用）。
  下游引用：`sync_to_v3.py`（CSV → `bars_1d`）、全部技术因子。
  同层替代关系：与 `sync_kline_tx.py`（腾讯逐只）**并列**，
           本脚本是**腾讯 501 风控时的降级路径**。

【02 作用与目的】
  一次 HTTP 下载即可拿到沪深（京）全市场某交易日的日线，**含成交额与昨收**，
  不需要逐只股票请求，天然规避腾讯 501 人机校验。

  四条口径约束（这是本脚本区别于腾讯路径的核心价值）：
    1. **不复权 vs 前复权的兼容性**：盘后包是不复权价格；对「**最新交易日**」而言
       前复权与不复权收盘价相同，因此可直接追加到前复权 CSV 末尾
       —— **只对当日成立**，历史日不可用此路径（见 05 节）；
    2. **`pct_chg` 由包内昨收（`prev_close`）计算**，比腾讯路径更准确
       （腾讯日 K 不返回昨收，只能靠前一行推算）；
    3. **只补写「已有 CSV 历史、且末尾日期早于目标日期」的股票**：
       **不新建 CSV、不改历史行**（新股票需走腾讯/baostock 首建）；
    4. **三重交叉校验（fail-closed）**：
       - 包内昨收 vs CSV 上一交易日收盘，不一致 → 该只**跳过**（行情块错位）；
       - 涨跌幅超过 **21%** → 拒绝（A 股涨跌停上限 20%，超过必然有误）；
       - 各市场有价记录数低于 `MIN_PRICED` → 整包**判残缺**并 raise。

【03 输入 / 输出】
  CLI：`python sync_kline_tdx.py 2026-10-30`（目标日）/ `... --repair`（用新浪源修复当日异常行）
  输出：`a_daily_kline/{code}.csv` 追加行 + 控制台统计。
  退出码：恒 0（异常由 Python 默认栈透出）。

【04 关键口径】
  - **`resolve_target`**：无参时取「昨天且跳过周末」→ T-1 工作日，**不查交易日历**；
  - **盘后包结构**：每市场一对 `.cod`（代码表 **150 字节/条**）+
    `.md1`（行情块 **512 字节/块**），通过 `record[32:34]` 的 `seq` 关联；
    字段偏移：`[4:12]=昨收`、`[12:44]=开高低收(4×double)`、
    `[56:64]=成交量(uint64)`、`[72:80]=成交额(double)`；
  - **结构校验比 `sync_cb_bond.py` 更严**：额外检查「代码重复 / seq 重复」，
    以及「非有限数值」直接 raise（cb 版是 continue 跳过）；
  - **`TDX_BJ_FIRST_DAY = '20220506'`**：北交所纳入通达信封的起始日，
    早于该日且包内无 `bj*.cod` 时**跳过而不报错**（兼容历史包）；
  - **`MIN_PRICED = {'sh': 10000, 'sz': 3000, 'bj': 50}`**：分市场残缺下限
    —— 沪市 1 万条、深市 3000 条、北交所 50 条（各市场规模差异巨大，
    统一阈值会误判深市/北交所）；
  - **`FIELDS` 13 列**：`code,date,open,high,low,close,volume,amount,turn,
    pe_ttm,pb_mrq,ps_ttm,pct_chg` —— 估值三列（pe/pb/ps）**本路径不填**（留空）；
  - **`tail_last_row` 只读尾部 512 字节**：取最后一行 `(日期, 收盘)`，
    用于与包内昨收交叉校验；
  - **`_num(v, nd=4)`**：去尾零并处理 `-0` → `'0'`（避免写出 `-0.0000`）。

【05 限制与已知缺陷】
  - **「不复权 = 前复权」只对最新交易日成立**：若用本脚本补**历史日**，
    该日之后发生过除权（分红送股）的股票，其不复权价与前复权价**不同**，
    追加后会造成 **CSV 内价格口径断裂**（均线/动量因子被污染）——
    **本脚本无任何历史日拦截机制**，靠使用者自律（高风险）；
  - **`resolve_target` 不查交易日历**：节假日目标日会抓不到包（`PK` 校验失败 →
    raise），或抓到空包（`MIN_PRICED` 校验失败 → raise），**两种都是硬失败**；
  - **`BASE` 路径硬编码 `d:/Python/StockX`**（违反 PRM 20-10）；
  - **`parse_package` 的 `close <= 0` 用 `continue` 跳过**：
    停牌股静默跳过（合理），但与「数据错误」不可区分；
  - **`download_package` 无重试**：单次 90 秒超时后直接抛出（无退避重试）；
  - **`--repair` 分支依赖新浪源**：新浪接口字段口径与通达信不同，
    修复行的 `amount` / `turn` 可能带口径差异（未见显式校验）；
  - **`pe_ttm` / `pb_mrq` / `ps_ttm` 三列不填**：依赖估值 CSV 另路补齐，
    若当日估值缺失，`bars_1d` 该日估值三列为空（下游 C1/C4 会 fail-closed 淘汰）；
  - **CSV 重写无原子性**（`to_csv` 直接覆盖）；
  - **无「本日是否已写过」幂等标记**：重跑会按 `drop_duplicates` 去重（幂等），
    但 `pct_chg` 会被重算覆盖（值相同，无副作用）。

【06 维护指引】
  - **必修**：历史日调用**必须**被拦截 —— 加「目标日距今日 ≤ N 个交易日」守卫，
    否则不复权价会污染前复权序列（这是本模块最高优先的修复项）。
  - **必修**：`BASE` 改取 `m1_data.config` 常量。
  - **建议**：`download_package` 加 2~3 次重试（网络抖动下当前是硬失败）。
  - 本脚本与 `sync_kline_tx.py` / `sync_kline_v2.py` 是**同层三套取数源**，
    口径改动必须同步检查三者（见 `docs/data_pipeline.md`）。
"""
import io
import math
import struct
import sys
import time
import urllib.request
import zipfile
from datetime import date, timedelta, datetime
from pathlib import Path

BASE = Path(r'd:\Python\StockX')
CSV_DIR = BASE / 'data' / 'csv' / 'a_daily_kline'
PACKAGE_URL = 'https://www.tdx.com.cn/products/data/data/g4day/{ymd}.zip'
TDX_BJ_FIRST_DAY = '20220506'
MIN_PRICED = {'sh': 10000, 'sz': 3000, 'bj': 50}
FIELDS = ['code', 'date', 'open', 'high', 'low', 'close', 'volume', 'amount',
          'turn', 'pe_ttm', 'pb_mrq', 'ps_ttm', 'pct_chg']


def resolve_target(argv) -> str:
    if len(argv) > 1:
        return datetime.strptime(argv[1], '%Y-%m-%d').strftime('%Y-%m-%d')
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def download_package(ymd: str) -> bytes:
    url = PACKAGE_URL.format(ymd=ymd)
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=90) as resp:
        content = resp.read()
    if not content.startswith(b'PK'):
        raise RuntimeError('盘后包不是 zip 文件，可能是错误页')
    return content


def parse_package(content: bytes, ymd: str) -> list:
    """解析每日增量包：每市场一对 .cod（代码表 150B/条）+ .md1（行情块 512B/块）。"""
    archive = zipfile.ZipFile(io.BytesIO(content))
    names = set(archive.namelist())
    rows = []
    for market in ('sh', 'sz', 'bj'):
        cod_name, md1_name = f'{market}{ymd[2:]}.cod', f'{market}{ymd[2:]}.md1'
        if market == 'bj' and ymd < TDX_BJ_FIRST_DAY and cod_name not in names:
            continue
        if cod_name not in names or md1_name not in names:
            raise RuntimeError(f'盘后包缺少 {cod_name}/{md1_name}，格式可能已变')
        cod, md1 = archive.read(cod_name), archive.read(md1_name)
        if len(cod) % 150 or len(md1) % 512:
            raise RuntimeError(f'{market} 代码表或行情块长度不是整块，文件可能被截断')
        if len(cod) // 150 != len(md1) // 512:
            raise RuntimeError(f'{market} 代码表与行情块条数对不上')
        before = len(rows)
        seen_codes, seen_seqs = set(), set()
        for offset in range(0, len(cod), 150):
            record = cod[offset:offset + 150]
            code = record[0:6].rstrip(b'\x00 ').decode('ascii', 'replace')
            seq = struct.unpack('<H', record[32:34])[0]
            if not code.isdigit() or len(code) != 6:
                raise RuntimeError(f'{market} 代码表出现非法代码 {code!r}')
            if code in seen_codes or seq in seen_seqs:
                raise RuntimeError(f'{market} 代码表有重复的代码 / 行情块序号（{code!r}, seq={seq}）')
            seen_codes.add(code)
            seen_seqs.add(seq)
            block = md1[seq * 512:(seq + 1) * 512]
            if len(block) != 512:
                raise RuntimeError(f'{market}{code} 行情块越界')
            prev_close = struct.unpack('<d', block[4:12])[0]
            open_, high, low, close = struct.unpack('<4d', block[12:44])
            volume = struct.unpack('<Q', block[56:64])[0]
            amount = struct.unpack('<d', block[72:80])[0]
            if not all(math.isfinite(v) for v in (prev_close, open_, high, low, close, amount)):
                raise RuntimeError(f'{market}{code} 行情块出现非有限数值')
            if close <= 0:
                continue
            rows.append({
                'code': code, 'market': market,
                'prev_close': prev_close, 'open': open_, 'high': high,
                'low': low, 'close': close, 'volume': volume, 'amount': amount,
            })
        if len(rows) - before < MIN_PRICED[market]:
            raise RuntimeError(f'{market} 只有 {len(rows) - before} 条有价记录，文件可能残缺')
    return rows


def _num(v, nd=4):
    s = f'{v:.{nd}f}'.rstrip('0').rstrip('.')
    return s if s not in ('', '-0') else '0'


def tail_last_row(path: Path) -> tuple:
    """读取 CSV 最后一行，返回 (日期, 收盘价)，用于与盘后包昨收交叉校验。"""
    try:
        with open(path, 'rb') as f:
            size = path.stat().st_size
            f.seek(max(0, size - 512))
            tail = f.read().decode('utf-8-sig', errors='ignore')
        for line in reversed(tail.strip().splitlines()):
            parts = line.split(',')
            if len(parts) >= 6 and len(parts[1].strip()) == 10:
                return parts[1].strip(), _sf(parts[5])
    except Exception:
        pass
    return '', None


def tail_last_date(path: Path) -> str:
    return tail_last_row(path)[0]


def _sf(v):
    try:
        return float(v)
    except Exception:
        return None


SINA_URL = ('https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData'
            '?symbol={sym}&scale=240&ma=no&datalen=10')


def sina_symbol(code: str) -> str:
    return ('sh' if code[0] in '69' else 'sz') + code


def sina_fetch(code: str, target: str) -> dict | None:
    """新浪日线（不复权，volume 单位股，无成交额）—— 盘后包行情块错位时的修复源。"""
    import json
    import urllib.request
    req = urllib.request.Request(SINA_URL.format(sym=sina_symbol(code)), headers={
        'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn/'})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
    except Exception:
        return None
    for row in data or []:
        if row.get('day') == target:
            return row
    return None


def repair_rows(target: str) -> int:
    """扫描 CSV 当日行，凡与前一交易日收盘价偏离超过 21% 的（A股不可能出现）用新浪源重写。"""
    fixed = 0
    for path in sorted(CSV_DIR.glob('*.csv')):
        code = path.stem
        if not code.isdigit() or len(code) != 6:
            continue
        lines = path.read_text(encoding='utf-8-sig').splitlines()
        idx = None
        for i in range(len(lines) - 1, 0, -1):
            parts = lines[i].split(',')
            if len(parts) >= 6 and parts[1].strip() == target:
                idx = i
                break
        if idx is None or idx == 0:
            continue
        prev_parts = lines[idx - 1].split(',')
        prev_close = _sf(prev_parts[5]) if len(prev_parts) >= 6 else None
        parts = lines[idx].split(',')
        close = _sf(parts[5])
        if not prev_close or not close or prev_close <= 0:
            continue
        if abs(close / prev_close - 1) <= 0.21:
            continue
        row = sina_fetch(code, target)
        if not row:
            print(f'  修复失败（新浪无数据）{code}')
            continue
        o, h, l, c = (float(row[k]) for k in ('open', 'high', 'low', 'close'))
        pct = round((c - prev_close) / prev_close * 100, 4)
        while len(parts) < len(FIELDS):
            parts.append('')
        parts[2], parts[3], parts[4], parts[5] = _num(o, 2), _num(h, 2), _num(l, 2), _num(c, 2)
        parts[6] = str(int(float(row['volume'])))
        parts[7] = ''
        parts[12] = _num(pct)
        lines[idx] = ','.join(parts)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
        print(f'  已修复 {code}: {close} → {_num(c, 2)}')
        fixed += 1
        time.sleep(0.12)
    return fixed


def main():
    target = resolve_target(sys.argv)
    if '--repair' in sys.argv:
        print(f'== 修复 {target} 异常行（新浪源）==')
        n = repair_rows(target)
        print(f'修复 {n} 只')
        return
    ymd = target.replace('-', '')
    print(f'== 通达信盘后包同步 {target} ==')
    content = download_package(ymd)
    print(f'包大小 {len(content) / 1024 / 1024:.2f} MB')
    rows = parse_package(content, ymd)
    print(f'解析有价记录 {len(rows):,d} 条')

    appended = already = no_csv = no_prev = mismatch = 0
    for r in rows:
        path = CSV_DIR / f'{r["code"]}.csv'
        if not path.exists():
            no_csv += 1
            continue
        last_date, last_close = tail_last_row(path)
        if last_date >= target:
            already += 1
            continue
        prev = r['prev_close']
        if last_close and prev > 0 and abs(prev / last_close - 1) > 0.01:
            mismatch += 1
            print(f'  跳过 {r["code"]}: 包内昨收 {prev:.2f} 与 CSV {last_close} 不符（行情块错位）')
            continue
        pct = round((r['close'] - prev) / prev * 100, 4) if prev > 0 else None
        if pct is None:
            no_prev += 1
        if pct is not None and abs(pct) > 21:
            mismatch += 1
            print(f'  跳过 {r["code"]}: 涨跌幅 {pct:.2f}% 超出A股限制')
            continue
        line = ','.join([
            r['code'], target,
            _num(r['open']), _num(r['high']), _num(r['low']), _num(r['close']),
            str(int(r['volume'])), _num(r['amount'], 2),
            '', '', '', '',
            '' if pct is None else _num(pct),
        ])
        with open(path, 'a', encoding='utf-8-sig', newline='') as f:
            f.write(line + '\n')
        appended += 1

    print(f'追加 {appended:,d} 只 | 已有当日 {already:,d} | 无CSV {no_csv:,d} | 缺昨收 {no_prev:,d} | 校验跳过 {mismatch:,d}')


if __name__ == '__main__':
    main()