import csv, os
base = r'd:\python\stockx\data\csv'
for f in ['a_peg_valuation.csv','a_stock_recommendations.csv']:
    p = os.path.join(base, f)
    with open(p, encoding='utf-8-sig') as fh:
        hdr = next(csv.reader(fh))
        print(f, '->', hdr)
    # print first data row too
    with open(p, encoding='utf-8-sig') as fh:
        r = csv.reader(fh); next(r); row = next(r)
        print('   first row:', row[:10])