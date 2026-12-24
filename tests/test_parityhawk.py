import datetime as dt
import json
import os
import sqlite3
from decimal import Decimal

import duckdb
import pytest

from parityhawk import cli
from parityhawk.config import ConfigError, load
from parityhawk.demo import build
from parityhawk.engine import compare, mask_text
from parityhawk.explain import classify
from parityhawk.report import html_report


# ------------------------------------------------------------ helpers

def write_pair(folder, text):
    p = os.path.join(folder, "pair.yml")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def groups(res):
    return {(g["column"], g["pattern"]): g["rows"] for g in res["groups"]}


DEMO_EXPECTED = {
    ("amount", "rounding"): 44,
    ("region", "padding"): 40,
    ("cust_name", "case"): 10,
    ("note", "null_vs_empty"): 8,
    ("order_ts", "timezone_shift"): 7,
    ("product_code", "number_format"): 5,
    ("(row)", "missing_in_new"): 2,
    ("(row)", "extra_in_new"): 2,
    ("amount", "value"): 1,
}


@pytest.fixture()
def demo(tmp_path):
    return build(str(tmp_path / "demo"), 2000)


# ------------------------------------------------------------ demo / engine

def test_demo_finds_every_pattern(demo):
    res = compare(load(demo))
    assert res["verdict"] == "MISMATCH"
    assert res["method"] == "direct"
    assert groups(res) == DEMO_EXPECTED
    assert res["differences"]["missing_in_new"] == 2
    assert res["differences"]["extra_in_new"] == 2


def test_drill_down_finds_the_same_as_direct(demo):
    cfg = load(demo, {"direct_limit": 10})
    res = compare(cfg)
    assert res["method"] == "drill-down"
    assert groups(res) == DEMO_EXPECTED
    assert not res["drill"]["sampled"]


def test_drill_down_level2_path(demo):
    cfg = load(demo, {"direct_limit": 10, "buckets": 16, "fetch_limit": 50})
    res = compare(cfg)
    assert res["drill"].get("keys_different") is not None
    # fetch_limit 50 is smaller than the number of differing keys -> sample
    assert res["drill"]["sampled"] is True
    assert "sample" in res["verdict_text"]


def test_drill_down_bucket_sample_path(demo):
    cfg = load(demo, {"direct_limit": 10, "buckets": 4, "fetch_limit": 10, "level2_limit": 20})
    res = compare(cfg)
    assert res["drill"]["sampled"] is True
    assert res["groups"]


def test_accept_turns_explained_into_match(tmp_path):
    folder = tmp_path / "d"
    build(str(folder), 600)  # below 997: no missing rows; 777 not present either
    pair = os.path.join(folder, "pair.yml")
    text = open(pair).read()
    with open(pair, "w") as f:
        f.write(text.replace("# accept:\n#   - padding\n#   - rounding", "accept:\n  - padding\n  - rounding"))
    res = compare(load(pair))
    # extra rows (601, 602) are still unexplained
    assert res["verdict"] == "MISMATCH"
    g = {x["pattern"]: x for x in res["groups"]}
    assert g["padding"]["accepted"] and g["rounding"]["accepted"]
    assert not g["case"]["accepted"]


def make_identical(tmp_path):
    rows = [
        (1, "café au lait", Decimal("10.50"), 0.1, dt.date(2026, 1, 1), dt.datetime(2026, 1, 1, 10, 0, 0), None),
        (2, "  spaced ", Decimal("-3.333333"), 1e6, dt.date(2026, 2, 28), dt.datetime(2026, 2, 28, 23, 59, 59), "x"),
        (3, None, Decimal("0"), -0.5, None, None, ""),
        (4, "O'Brien | pipe", Decimal("123456789.12"), 2.25, dt.date(1999, 12, 31), dt.datetime(1999, 12, 31, 0, 0, 1), "y"),
    ]
    rows += [(i, f"name {i}", Decimal(i) / 7, i / 3, dt.date(2026, 3, 1), dt.datetime(2026, 3, 1, i % 24, 0, 0), None)
             for i in range(5, 400)]
    for r in rows:
        assert r[2] is None or abs(r[2]) < 10 ** 12
    # DuckDB
    dp = str(tmp_path / "x.duckdb")
    c = duckdb.connect(dp)
    c.execute("CREATE TABLE t (id BIGINT, name VARCHAR, amt DECIMAL(20,6), f DOUBLE, d DATE, ts TIMESTAMP, note VARCHAR)")
    c.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?)",
                  [(r[0], r[1], r[2].quantize(Decimal("0.000001")) if r[2] is not None else None, *r[3:]) for r in rows])
    c.execute(f"COPY t TO '{tmp_path / 'x.parquet'}' (FORMAT PARQUET)")
    c.close()
    # SQLite (dates as ISO text, numbers as REAL)
    sp = str(tmp_path / "x.db")
    s = sqlite3.connect(sp)
    s.execute("CREATE TABLE t (id INTEGER, name TEXT, amt REAL, f REAL, d TEXT, ts TEXT, note TEXT)")
    s.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?)",
                  [(r[0], r[1], float(r[2].quantize(Decimal("0.000001"))), r[3],
                    r[4].isoformat() if r[4] else None,
                    r[5].strftime("%Y-%m-%d %H:%M:%S") if r[5] else None, r[6]) for r in rows])
    s.commit()
    s.close()
    return dp, sp, rows


@pytest.mark.parametrize("old,new", [
    ("{type: duckdb, path: x.duckdb, table: t}", "{type: duckdb, path: x.duckdb, table: t}"),
    ("{type: duckdb, path: x.duckdb, table: t}", "{type: file, path: x.parquet}"),
    ("{type: sqlite, path: x.db, table: t}", "{type: sqlite, path: x.db, table: t}"),
    ("{type: duckdb, path: x.duckdb, table: t}", "{type: sqlite, path: x.db, table: t}"),
])
@pytest.mark.parametrize("direct", [100000, 5])
def test_identical_data_matches_across_databases(tmp_path, old, new, direct):
    make_identical(tmp_path)
    p = write_pair(str(tmp_path), f"old: {old}\nnew: {new}\nkey: id\n")
    res = compare(load(p, {"direct_limit": direct}))
    assert res["verdict"] == "MATCH", res["groups"]
    if direct == 5:
        assert res["drill"]["groups_different"] == 0


def _pg():
    try:
        import psycopg
        conn = psycopg.connect(host="localhost", user="ph", password="ph", dbname="phtest", connect_timeout=2)
        return conn
    except Exception:
        return None


@pytest.mark.skipif(_pg() is None, reason="no local Postgres")
@pytest.mark.parametrize("direct", [100000, 5])
def test_postgres_matches_duckdb(tmp_path, direct):
    dp, sp, rows = make_identical(tmp_path)
    conn = _pg()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS ph_t")
    cur.execute("CREATE TABLE ph_t (id BIGINT, name TEXT, amt NUMERIC(20,6), f DOUBLE PRECISION, d DATE, ts TIMESTAMP, note TEXT)")
    with cur.copy("COPY ph_t FROM STDIN") as cp:
        for r in rows:
            cp.write_row((r[0], r[1], r[2].quantize(Decimal("0.000001")), *r[3:]))
    conn.close()
    p = write_pair(str(tmp_path), """
old: {type: postgres, table: ph_t, connect: {host: localhost, user: ph, password: "${PH_PG_PW}", dbname: phtest}}
new: {type: duckdb, path: x.duckdb, table: t}
key: id
""")
    os.environ["PH_PG_PW"] = "ph"
    res = compare(load(p, {"direct_limit": direct}))
    assert res["verdict"] == "MATCH", res["groups"]
    # a real difference is found through Postgres too
    c = _pg()
    c.autocommit = True
    c.cursor().execute("UPDATE ph_t SET amt = amt + 0.01 WHERE id = 7")
    c.close()
    res = compare(load(p, {"direct_limit": direct}))
    assert groups(res) == {("amt", "rounding"): 1}


def test_composite_key_and_duplicates(tmp_path):
    c = duckdb.connect(str(tmp_path / "a.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1,'A',10), (1,'B',20), (2,'A',30)) v(acct, cur, bal)")
    c.close()
    c = duckdb.connect(str(tmp_path / "b.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1,'A',10), (1,'B',20), (1,'B',20), (2,'A',31)) v(acct, cur, bal)")
    c.close()
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: duckdb, path: b.duckdb, table: t}
key: [acct, cur]
""")
    res = compare(load(p))
    g = groups(res)
    assert g[("(row)", "duplicate_key")] == 1
    assert g[("bal", "value")] == 1
    assert res["new"]["distinct_keys"] == 3 and res["new"]["rows"] == 4


def test_map_tolerance_and_missing_column(tmp_path):
    c = duckdb.connect(str(tmp_path / "a.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'x', 1.000, 5), (2, 'y', 2.000, 6)) v(id, cust_nm, amt, legacy_flag)")
    c.close()
    c = duckdb.connect(str(tmp_path / "b.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'x', 1.004, 'n'), (2, 'y', 2.000, 'n')) v(id, customer_name, amt, audit)")
    c.close()
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: duckdb, path: b.duckdb, table: t}
key: id
map: {cust_nm: customer_name}
tolerance: {amt: 0.005}
""")
    res = compare(load(p))
    g = groups(res)
    assert g[("amt", "within_tolerance")] == 1
    assert g[("legacy_flag", "column_missing")] == 1
    assert res["verdict"] == "MISMATCH"
    assert any("audit" in w for w in res["warnings"])
    # exclude the dropped column -> MATCH (tolerance is always accepted)
    p = write_pair(str(tmp_path), open(p).read() + "exclude: [legacy_flag]\n")
    res = compare(load(p))
    assert res["verdict"] == "MATCH"


def test_where_filter_and_query(tmp_path):
    c = duckdb.connect(str(tmp_path / "a.duckdb"))
    c.execute("CREATE TABLE t AS SELECT i AS id, CASE WHEN i < 50 THEN DATE '2026-12-01' ELSE DATE '2026-12-02' END AS bd, i*2 AS v FROM range(100) r(i)")
    c.close()
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t, where: "bd = DATE '2026-12-01'"}
new: {type: duckdb, path: a.duckdb, query: "SELECT id, bd, v FROM t WHERE bd = DATE '2026-12-01'"}
key: id
""")
    res = compare(load(p))
    assert res["verdict"] == "MATCH" and res["old"]["rows"] == 50


def test_dry_run_prints_queries_and_runs_nothing_heavy(demo):
    res = compare(load(demo), dry_run=True)
    assert "dry_run" in res and "rows" not in res["old"]
    assert any("GROUP BY" in q for q in res["dry_run"]["old"])
    # only the small column-learning queries ran
    assert all("LIMIT" in q or "FETCH FIRST" in q for _, q in res["queries"])


# ------------------------------------------------------------ explain

@pytest.mark.parametrize("old,new,expected", [
    (Decimal("1.00"), Decimal("1.01"), "rounding"),
    (1.0, 1.000001, "float_drift"),
    (Decimal("5"), Decimal("7"), "value"),
    ("NY  ", "NY", "padding"),
    (" NY", "NY", "whitespace"),
    ("abc", "ABC", "case"),
    (None, "", "null_vs_empty"),
    (None, "x", "null_vs_value"),
    ("007", 7, "number_format"),
    ("7", 7, "type_change"),
    ("1.50", "1.5", "number_format"),
    (dt.datetime(2026, 1, 1, 10), dt.datetime(2026, 1, 1, 15, 30), "timezone_shift"),
    (dt.datetime(2026, 1, 1, 10, 5), dt.date(2026, 1, 1), "date_truncated"),
    ("2026-01-01 10:00:00", dt.datetime(2026, 1, 1, 9), "timezone_shift"),
    ("hello", "world", "value"),
])
def test_classify(old, new, expected):
    assert classify(old, new)[0] == expected


def test_tolerance():
    assert classify(Decimal("1.00"), Decimal("1.004"), 0.005)[0] == "within_tolerance"
    assert classify(Decimal("1.00"), Decimal("1.006"), 0.005)[0] == "rounding"


def test_mask():
    assert mask_text("Chetan K") == "C*****·*"
    assert mask_text("2026-01-01 10:00:00") == "2026-01-01·10:00:00"


# ------------------------------------------------------------ config

def test_env_var_needed(tmp_path):
    p = write_pair(str(tmp_path), """
old: {type: postgres, table: t, connect: {password: "${PH_NOT_SET_XYZ}"}}
new: {type: duckdb, path: x.duckdb, table: t}
key: id
""")
    os.environ.pop("PH_NOT_SET_XYZ", None)
    with pytest.raises(ConfigError, match="PH_NOT_SET_XYZ"):
        load(p)


@pytest.mark.parametrize("text,msg", [
    ("old: {type: duckdb, path: a, table: t}\nnew: {type: duckdb, path: a, table: t}\n", "key"),
    ("old: {type: mysql, table: t}\nnew: {type: duckdb, path: a, table: t}\nkey: id\n", "type"),
    ("old: {type: duckdb, path: a, query: 'DELETE FROM t'}\nnew: {type: duckdb, path: a, table: t}\nkey: id\n", "SELECT"),
    ("old: {type: duckdb, path: a, table: t}\nkey: id\n", "new"),
    ("old: {type: duckdb, path: a, table: t}\nnew: {type: duckdb, path: a, table: t}\nkey: id\noptions: {speed: 9}\n", "Unknown option"),
])
def test_config_errors(tmp_path, text, msg):
    p = write_pair(str(tmp_path), text)
    with pytest.raises(ConfigError, match=msg):
        load(p)


# ------------------------------------------------------------ outputs & CLI

def test_report_is_safe_and_offline(demo):
    res = compare(load(demo))
    res["name"] = "<script>alert(1)</script>"
    h = html_report(res)
    assert "<script>" not in h
    assert "Content-Security-Policy" in h
    assert "http://" not in h and "https://" not in h


def test_masked_by_default_and_no_mask(demo):
    res = compare(load(demo))
    case = next(g for g in res["groups"] if g["pattern"] == "case")
    assert "*" in case["examples"][0]["old"]
    res = compare(load(demo, {"mask": False}))
    case = next(g for g in res["groups"] if g["pattern"] == "case")
    assert "customer" in case["examples"][0]["old"]


def test_cli_exit_codes_and_files(tmp_path, capsys):
    code = cli.main(["demo", str(tmp_path / "d")])
    assert code == 1
    out = tmp_path / "d" / "parityhawk-report"
    data = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert data["verdict"] == "MISMATCH" and data["exit_code"] == 1
    assert (out / "report.html").exists()
    # identical -> 0
    make_identical(tmp_path)
    p = write_pair(str(tmp_path), "old: {type: duckdb, path: x.duckdb, table: t}\nnew: {type: file, path: x.parquet}\nkey: id\n")
    assert cli.main(["compare", p]) == 0
    # errors -> 3
    assert cli.main(["compare", str(tmp_path / "nope.yml")]) == 3
    assert cli.main(["init", str(tmp_path / "new.yml")]) == 0
    assert cli.main(["patterns"]) == 0
    assert cli.main(["compare", p, "--dry-run"]) == 0


def test_explained_exit_code(tmp_path):
    c = duckdb.connect(str(tmp_path / "a.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'NY  '), (2, 'CA')) v(id, r)")
    c.close()
    c = duckdb.connect(str(tmp_path / "b.duckdb"))
    c.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'NY'), (2, 'CA')) v(id, r)")
    c.close()
    base = "old: {type: duckdb, path: a.duckdb, table: t}\nnew: {type: duckdb, path: b.duckdb, table: t}\nkey: id\n"
    p = write_pair(str(tmp_path), base)
    assert cli.main(["compare", p]) == 2
    p = write_pair(str(tmp_path), base + "accept: {r: [padding]}\n")
    assert cli.main(["compare", p]) == 0


def test_read_only(tmp_path):
    make_identical(tmp_path)
    p = write_pair(str(tmp_path), "old: {type: duckdb, path: x.duckdb, table: t}\nnew: {type: sqlite, path: x.db, table: t}\nkey: id\n")
    from parityhawk.engine import Side
    for side in ("old", "new"):
        s = Side(side, load(p)[side], [])
        s.open()
        with pytest.raises(Exception):
            s.conn.cursor().execute("DELETE FROM t")
        s.close()


# ------------------------------------------------------------ edge cases (0.1.0 hardening)

def _two(tmp_path, sql_old, sql_new, extra=""):
    for name, sql in (("a", sql_old), ("b", sql_new)):
        c = duckdb.connect(str(tmp_path / f"{name}.duckdb"))
        c.execute("SET TimeZone='UTC'")
        c.execute(sql)
        c.close()
    return write_pair(str(tmp_path), "old: {type: duckdb, path: a.duckdb, table: t}\n"
                      "new: {type: duckdb, path: b.duckdb, table: t}\nkey: id\n" + extra)


def test_timestamptz_compared_in_utc(tmp_path):
    p = _two(tmp_path,
             "CREATE TABLE t AS SELECT 1 AS id, TIMESTAMPTZ '2026-01-01 10:00:00+05:30' AS ts",
             "CREATE TABLE t AS SELECT 1 AS id, TIMESTAMP '2026-01-01 04:30:00' AS ts")
    assert compare(load(p))["verdict"] == "MATCH"


def test_timestamp_precision(tmp_path):
    p = _two(tmp_path,
             "CREATE TABLE t AS SELECT 1 AS id, TIMESTAMP '2026-01-01 10:00:00.120' AS ts",
             "CREATE TABLE t AS SELECT 1 AS id, TIMESTAMP '2026-01-01 10:00:00.450' AS ts")
    assert compare(load(p))["verdict"] == "MATCH"            # seconds only (default)
    res = compare(load(p, {"timestamp_precision": 3}))
    assert res["verdict"] == "MISMATCH"


def test_unicode_form(tmp_path):
    import unicodedata
    nfd = unicodedata.normalize("NFD", "café")
    p = _two(tmp_path, "CREATE TABLE t AS SELECT 1 AS id, 'café' AS name",
             f"CREATE TABLE t AS SELECT 1 AS id, '{nfd}' AS name")
    assert groups(compare(load(p))) == {("name", "unicode_form"): 1}


def test_null_key(tmp_path):
    p = _two(tmp_path, "CREATE TABLE t AS SELECT * FROM (VALUES (1, 10), (NULL, 20)) v(id, x)",
             "CREATE TABLE t AS SELECT * FROM (VALUES (1, 10), (NULL, 21)) v(id, x)")
    res = compare(load(p))
    assert groups(res) == {("(row)", "null_key"): 1}
    assert any("NULL in key column" in w for w in res["warnings"])


@pytest.mark.skipif(_pg() is None, reason="no local Postgres")
def test_case_duplicate_columns_error(tmp_path):
    c = _pg()
    c.autocommit = True
    cur = c.cursor()
    cur.execute('DROP TABLE IF EXISTS ph_dup')
    cur.execute('CREATE TABLE ph_dup (id int, "Amt" int, amt int)')
    cur.execute("INSERT INTO ph_dup VALUES (1, 1, 2)")
    c.close()
    os.environ["PH_PG_PW"] = "ph"
    p = write_pair(str(tmp_path), """
old: {type: postgres, table: ph_dup, connect: {host: localhost, user: ph, password: "${PH_PG_PW}", dbname: phtest}}
new: {type: postgres, table: ph_dup, connect: {host: localhost, user: ph, password: "${PH_PG_PW}", dbname: phtest}}
key: id
""")
    from parityhawk.engine import CompareError
    with pytest.raises(CompareError, match="upper/lower case"):
        compare(load(p))


def test_json_and_blob_columns_skipped(tmp_path):
    p = _two(tmp_path, "CREATE TABLE t AS SELECT 1 AS id, [1,2] AS arr, 'ab'::BLOB AS b, 5 AS v",
             "CREATE TABLE t AS SELECT 1 AS id, [1,3] AS arr, 'cd'::BLOB AS b, 5 AS v")
    res = compare(load(p))
    assert res["verdict"] == "MATCH"
    assert any("arr" in w and "b" in w for w in res["warnings"] if w.startswith("Not compared"))


def test_empty_tables_use_declared_types(tmp_path):
    p = _two(tmp_path, "CREATE TABLE t (id INTEGER, amt DECIMAL(10,2), d DATE)",
             "CREATE TABLE t (id BIGINT, amt DOUBLE, d DATE)")
    res = compare(load(p, {"allow_empty": True}))         # two empty tables are a match only when you say so
    assert res["verdict"] == "MATCH" and res["old"]["rows"] == 0
    kinds = {c["name"]: c["kind"] for c in res["columns"]}
    assert kinds == {"id": "int", "amt": "num", "d": "date"}


def test_bad_timestamp_precision(tmp_path):
    p = _two(tmp_path, "CREATE TABLE t AS SELECT 1 AS id", "CREATE TABLE t AS SELECT 1 AS id",
             "options: {timestamp_precision: 2}\n")
    with pytest.raises(ConfigError, match="timestamp_precision"):
        load(p)


# ------------------------------------------------------------ automations

def test_run_all_and_webhook(tmp_path):
    import http.server
    import threading
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/hook"

    build(str(tmp_path / "d"), 300)
    pairs = tmp_path / "pairs"
    pairs.mkdir()
    (pairs / "demo.yml").write_text(open(tmp_path / "d" / "pair.yml").read()
                                    .replace("legacy.db", "../d/legacy.db").replace("modern.duckdb", "../d/modern.duckdb"))
    (pairs / "same.yml").write_text("old: {type: duckdb, path: ../d/modern.duckdb, table: fct_sales}\n"
                                    "new: {type: duckdb, path: ../d/modern.duckdb, table: fct_sales}\nkey: order_id\n")
    code = cli.main(["run-all", str(pairs), "--notify", url])
    srv.shutdown()
    assert code == 1
    summary = json.loads((pairs / "parityhawk-reports" / "summary.json").read_text())
    assert summary["counts"]["MATCH"] == 1 and summary["counts"]["MISMATCH"] == 1
    assert (pairs / "parityhawk-reports" / "demo" / "report.html").exists()
    assert len(got) == 1 and "mismatch 1" in got[0]["text"]
    # the alert carries no row values
    assert "customer" not in got[0]["text"]


def test_no_alert_on_match(tmp_path):
    make_identical(tmp_path)
    p = write_pair(str(tmp_path), "old: {type: duckdb, path: x.duckdb, table: t}\nnew: {type: duckdb, path: x.duckdb, table: t}\nkey: id\n")
    # unreachable URL: must not be called for MATCH, and must never crash
    assert cli.main(["compare", p, "--notify", "http://127.0.0.1:9/x"]) == 0
    assert cli.main(["compare", p, "--notify", "http://127.0.0.1:9/x", "--notify-on", "always"]) == 0


# ------------------------------------------------------------ PII fingerprint-only mode

PII_OLD = [(1, '123-45-6789', 'asha@x.com', 100.5), (2, '987-65-4321', 'ravi@x.com', 200.0),
           (3, '555-55-5555', None, 300.0), (4, '111-22-3333', 'mina@x.com', 400.0)]
PII_NEW = [(1, '123-45-6789', 'asha@x.com', 100.5), (2, '987-65-0000', 'ravi@x.com', 200.0),
           (3, '555-55-5555', 'new@x.com', 300.0), (4, '111-22-3333', 'mina@x.com', 401.0)]


def _pii_tables(tmp_path):
    for name, rows in (("a", PII_OLD), ("b", PII_NEW)):
        c = duckdb.connect(str(tmp_path / f"{name}.duckdb"))
        c.execute("CREATE TABLE t (acct INTEGER, ssn VARCHAR, email VARCHAR, bal DOUBLE)")
        c.executemany("INSERT INTO t VALUES (?,?,?,?)", rows)
        c.close()
        s = sqlite3.connect(str(tmp_path / f"{name}.db"))
        s.execute("CREATE TABLE t (acct INTEGER, ssn TEXT, email TEXT, bal REAL)")
        s.executemany("INSERT INTO t VALUES (?,?,?,?)", rows)
        s.commit()
        s.close()


@pytest.mark.parametrize("new", ["{type: duckdb, path: b.duckdb, table: t}", "{type: sqlite, path: b.db, table: t}"])
@pytest.mark.parametrize("direct", [100000, 1])
def test_pii_values_never_leave_the_database(tmp_path, new, direct):
    _pii_tables(tmp_path)
    p = write_pair(str(tmp_path), f"""
old: {{type: duckdb, path: a.duckdb, table: t}}
new: {new}
key: acct
pii: [ssn, email, bal]
""")
    res = compare(load(p, {"direct_limit": direct, "mask": False}))
    g = groups(res)
    assert g[("ssn", "pii_value")] == 1
    assert g[("email", "null_vs_value")] == 1
    assert g[("bal", "pii_value")] == 1
    assert res["pii"] == ["ssn", "email", "bal"]
    dump = json.dumps(res, default=str) + html_report(res)
    for secret in ("987-65", "123-45", "new@x.com", "asha", "401", "100.5"):
        assert secret not in dump, secret
    assert all(not str(q).count("x.com") for _, q in res["queries"])
    for t in res["totals"]:
        if t["column"] == "bal" and t["measure"] in ("sum", "min", "max"):
            assert t["old"] == "(hidden: pii)"


def test_pii_identical_matches_and_key_hidden(tmp_path):
    _pii_tables(tmp_path)
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: sqlite, path: a.db, table: t}
key: ssn
pii: [ssn, email]
""")
    assert compare(load(p))["verdict"] == "MATCH"
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: duckdb, path: b.duckdb, table: t}
key: ssn
pii: [ssn]
""")
    res = compare(load(p, {"mask": False}))
    keys = [e["key"] for g in res["groups"] for e in g["examples"]]
    assert keys and all(k == "(hidden: pii)" for k in keys)
    assert "987-65" not in json.dumps(res, default=str)


def test_pii_unknown_column_is_an_error(tmp_path):
    _pii_tables(tmp_path)
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: duckdb, path: b.duckdb, table: t}
key: acct
pii: [pan]
""")
    with pytest.raises(Exception, match="pii column 'pan'"):
        compare(load(p))


@pytest.mark.skipif(_pg() is None, reason="no local Postgres")
def test_pii_postgres_vs_duckdb(tmp_path):
    _pii_tables(tmp_path)
    conn = _pg()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS ph_pii")
    cur.execute("CREATE TABLE ph_pii (acct INT, ssn TEXT, email TEXT, bal DOUBLE PRECISION)")
    cur.executemany("INSERT INTO ph_pii VALUES (%s,%s,%s,%s)", PII_OLD)
    conn.close()
    os.environ["PH_PG_PW"] = "ph"
    p = write_pair(str(tmp_path), """
old: {type: postgres, table: ph_pii, connect: {host: localhost, user: ph, password: "${PH_PG_PW}", dbname: phtest}}
new: {type: duckdb, path: b.duckdb, table: t}
key: acct
pii: [ssn, email]
""")
    g = groups(compare(load(p)))
    assert g[("ssn", "pii_value")] == 1 and g[("email", "null_vs_value")] == 1
    assert g[("bal", "value")] == 1


# ------------------------------------------------------------ encryption

def _pg_pair(tmp_path, sslmode, extra=""):
    conn = _pg()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS ph_enc")
    cur.execute("CREATE TABLE ph_enc AS SELECT 1 AS id, 'x' AS v")
    conn.close()
    os.environ["PH_PG_PW"] = "ph"
    return write_pair(str(tmp_path), f"""
old: {{type: postgres, table: ph_enc, connect: {{host: localhost, user: ph, password: "${{PH_PG_PW}}", dbname: phtest, sslmode: {sslmode}}}}}
new: {{type: postgres, table: ph_enc, connect: {{host: localhost, user: ph, password: "${{PH_PG_PW}}", dbname: phtest, sslmode: {sslmode}}}}}
key: id
{extra}""")


@pytest.mark.skipif(_pg() is None, reason="no local Postgres")
def test_plain_connection_warns_and_require_stops(tmp_path):
    res = compare(load(_pg_pair(tmp_path, "disable")))
    assert res["old"]["encrypted"] is False
    assert any("not encrypted" in w for w in res["warnings"])
    p = _pg_pair(tmp_path, "disable", "options: {require_encryption: true}")
    with pytest.raises(Exception, match="not encrypted"):
        compare(load(p))


@pytest.mark.skipif(_pg() is None or not _pg().pgconn.ssl_in_use, reason="no local Postgres with TLS")
def test_tls_connection_passes_require(tmp_path):
    res = compare(load(_pg_pair(tmp_path, "require", "options: {require_encryption: true}")))
    assert res["old"]["encrypted"] is True and res["verdict"] == "MATCH"
    assert not any("not encrypted" in w for w in res["warnings"])


def test_local_files_need_no_tls_and_outputs_are_private(demo, tmp_path):
    res = compare(load(demo, {"require_encryption": True}))
    assert res["old"]["encrypted"] is None
    from parityhawk.report import write
    hp, jp = write(res, str(tmp_path / "out"))
    if os.name == "posix":
        assert oct(os.stat(hp).st_mode & 0o777) == "0o600"
        assert oct(os.stat(jp).st_mode & 0o777) == "0o600"
        assert oct(os.stat(str(tmp_path / "out")).st_mode & 0o777) == "0o700"


def test_pii_fingerprint_is_salted_sha256(tmp_path):
    _pii_tables(tmp_path)
    p = write_pair(str(tmp_path), """
old: {type: duckdb, path: a.duckdb, table: t}
new: {type: sqlite, path: b.db, table: t}
key: acct
pii: [ssn]
""")
    res = compare(load(p, {"mask": False}))
    sql = " ".join(str(q) for _, q in res["queries"])
    assert "sha256(" in sql and "<salt>" in sql
    assert "md5('<salt>'" not in sql and "md5(<salt>" not in sql
    from parityhawk import dialects
    assert dialects._sqlite_sha256("x") == __import__("hashlib").sha256(b"x").hexdigest()
