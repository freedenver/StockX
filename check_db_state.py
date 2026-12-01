import duckdb
from pathlib import Path
db = Path(r'd:\python\stockx\data\db\stockx.duckdb')
print('DB exists:', db.exists(), 'size MB:', round(db.stat().st_size/1e6,1) if db.exists() else 0)
c = duckdb.connect(str(db), read_only=True)
tabs = [r[0] for r in c.execute('SHOW TABLES').fetchall()]
print('TABLES:', tabs)
for t in tabs:
    try:
        n = c.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        print(f'  {t}: {n:,} rows')
    except Exception as e:
        print(f'  {t}: ERR {e}')
c.close()