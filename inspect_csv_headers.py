import csv, os
base = r'd:\python\stockx\data\csv'
for d in ['a_valuation','a_capital_flow','a_fund_flow','a_etf_share_flow','a_weekly_kline','a_daily_kline']:
    p = os.path.join(base, d)
    fs = [f for f in os.listdir(p) if f.endswith('.csv')][:1]
    if fs:
        with open(os.path.join(p, fs[0]), encoding='utf-8-sig') as fh:
            hdr = next(csv.reader(fh))
            print(d, '->', fs[0], '->', hdr[:14])
    else:
        print(d, '-> (no csv files)')