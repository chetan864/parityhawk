"""Build a small 'legacy vs modern' example with every kind of difference.

Old = SQLite file (plays the legacy warehouse).
New = DuckDB file (plays the new cloud warehouse).
"""

import csv
import datetime as dt
import os
import sqlite3
import tempfile

PAIR = """\
# ParityHawk demo: legacy (SQLite) vs modern (DuckDB)
name: sales_fact demo

old:
  type: sqlite
  path: legacy.db
  table: sales_fact

new:
  type: duckdb
  path: modern.duckdb
  table: fct_sales

key: order_id

# Columns renamed during migration: old name -> new name
map:
  cust_name: customer_name

# Uncomment to accept differences you have reviewed:
# accept:
#   - padding
#   - rounding
"""


def rows(n):
    base = dt.datetime(2026, 12, 1)
    old, new = [], []
    for i in range(1, n + 1):
        region = "NY" if i % 50 == 0 else ["EAST", "WEST", "NRTH", "STH."][i % 4]
        amount = round((i * 37 % 10000) / 100 + 5, 2)
        name = f"customer {i % 500}"
        note_old = "gift" if i % 10 == 1 else None
        ts = base + dt.timedelta(minutes=i)
        code = str((i % 900) + 100)

        o = [i, name, region.ljust(4), amount, ts.strftime("%Y-%m-%d %H:%M:%S"), note_old,
             ("0" + code) if i % 400 == 9 else code]
        nw = [i, name, region, amount, ts, note_old, int(code)]
        if i % 45 == 0:
            nw[3] = round(amount + 0.01, 2)          # rounding
        if i == 777:
            nw[3] = round(amount + 25, 2)            # real logic difference
        if i % 200 == 3:
            nw[1] = name.upper()                     # case
        if i % 250 == 7:
            nw[5] = ""                               # NULL in old, '' in new
        if i % 300 == 11:
            nw[4] = ts + dt.timedelta(hours=5, minutes=30)  # time-zone shift
        old.append(o)
        if i % 997 == 0:
            continue                                 # dropped by the new pipeline
        new.append(nw)
    for j in (n + 1, n + 2):                         # extra rows in new
        new.append([j, "customer x", "EAST", 10.0, base, None, 100])
    return old, new


def build(folder, n=2000):
    os.makedirs(folder, exist_ok=True)
    old, new = rows(n)
    lp = os.path.join(folder, "legacy.db")
    mp = os.path.join(folder, "modern.duckdb")
    for p in (lp, mp):
        if os.path.exists(p):
            os.remove(p)

    con = sqlite3.connect(lp)
    con.execute("CREATE TABLE sales_fact (order_id INTEGER, cust_name TEXT, region TEXT, "
                "amount REAL, order_ts TEXT, note TEXT, product_code TEXT)")
    con.executemany("INSERT INTO sales_fact VALUES (?,?,?,?,?,?,?)", old)
    con.commit()
    con.close()

    import duckdb
    fd, tmp = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for r in new:
                w.writerow([r[0], r[1], r[2], f"{r[3]:.2f}", r[4].strftime("%Y-%m-%d %H:%M:%S"),
                            "\\N" if r[5] is None else r[5], r[6]])
        con = duckdb.connect(mp)
        con.execute(
            "CREATE TABLE fct_sales AS SELECT * FROM read_csv(?, header=false, nullstr='\\N', "
            "columns={'order_id':'BIGINT','customer_name':'VARCHAR','region':'VARCHAR',"
            "'amount':'DECIMAL(12,2)','order_ts':'TIMESTAMP','note':'VARCHAR','product_code':'INTEGER'})",
            [tmp])
        con.close()
    finally:
        os.remove(tmp)

    pp = os.path.join(folder, "pair.yml")
    with open(pp, "w", encoding="utf-8") as f:
        f.write(PAIR)
    return pp
