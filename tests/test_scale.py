"""0.3.0: big warehouses and lakes. Spark/Databricks, BigQuery, Redshift; folders, wildcards and cloud
paths; old and new side by side; groups sized to the table; an estimate when very many rows differ."""
import os

import duckdb
import pytest

from parityhawk import dialects, engine
from parityhawk.config import ConfigError, load
from parityhawk.engine import buckets_for, compare


def write_pair(folder, text):
    p = os.path.join(folder, "pair.yml")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def make_parquet(path, n=2000, change_every=0, extra=""):
    con = duckdb.connect()
    amount = "round(i * 0.37, 2)"
    if change_every:
        amount = f"CASE WHEN i % {change_every} = 0 THEN round(i * 0.37, 2) + 1 ELSE round(i * 0.37, 2) END"
    con.execute(f"""COPY (SELECT i AS order_id, {amount}::DECIMAL(18,2) AS amount,
        'cust ' || (i % 97) AS cust, DATE '2026-01-01' + (i % 300)::INT AS d,
        TIMESTAMP '2026-12-01 10:00:00' + INTERVAL (i) SECOND AS ts, (i % 2 = 0) AS flag,
        CASE WHEN i % 11 = 0 THEN NULL ELSE i % 7 END AS maybe {extra}
        FROM range({n}) t(i)) TO '{path}' (FORMAT PARQUET)""")


def test_folder_and_wildcard_paths(tmp_path):
    for side in ("old", "new"):
        os.makedirs(tmp_path / side / "region=south")
        make_parquet(str(tmp_path / side / "region=south" / "part-0.parquet"), 600)
        os.makedirs(tmp_path / side / "region=north")
        make_parquet(str(tmp_path / side / "region=north" / "part-0.parquet"), 600,
                     change_every=50 if side == "new" else 0)
    p = write_pair(str(tmp_path), "name: lake\nold:\n  type: file\n  path: old\nnew:\n  type: file\n"
                                   "  path: new/*/*.parquet\nkey: [region, order_id]\n")
    res = compare(load(p))
    assert res["old"]["rows"] == res["new"]["rows"] == 1200
    assert res["differences"]["rows_different"] == 12  # 600 / 50 in north only
    assert res["verdict"] == "MISMATCH"


def test_cloud_paths_are_not_joined_to_the_pair_folder(tmp_path):
    p = write_pair(str(tmp_path), "old:\n  type: file\n  path: s3://bucket/sales/*.parquet\n"
                                   "new:\n  type: file\n  path: gs://bucket/sales/\nkey: id\n")
    cfg = load(p)
    assert cfg["old"]["path"] == "s3://bucket/sales/*.parquet" and cfg["new"]["path"] == "gs://bucket/sales/"


def test_bad_format_and_buckets(tmp_path):
    p = write_pair(str(tmp_path), "old:\n  type: file\n  path: a.parquet\nnew:\n  type: file\n  path: a.parquet\n"
                                   "key: id\noptions:\n  buckets: lots\n")
    with pytest.raises(ConfigError, match="buckets"):
        load(p)
    with pytest.raises(ValueError, match="format"):
        dialects.DuckDB().source({"type": "file", "path": "s3://x/y", "format": "avro"})


def test_buckets_grow_with_the_table():
    assert buckets_for({"buckets": "auto"}, 1_000) == 16384
    assert buckets_for({"buckets": "auto"}, 200_000_000) == 100_000
    assert buckets_for({"buckets": "auto"}, 10 ** 12) == 1_048_576
    assert buckets_for({"buckets": 500}, 10 ** 9) == 500


@pytest.mark.parametrize("parallel", [True, False])
def test_side_by_side_gives_the_same_result(tmp_path, parallel):
    make_parquet(str(tmp_path / "old.parquet"), 150_000)
    make_parquet(str(tmp_path / "new.parquet"), 150_000, change_every=1000)
    p = write_pair(str(tmp_path), f"old:\n  type: file\n  path: old.parquet\nnew:\n  type: file\n  path: new.parquet\n"
                                   f"key: order_id\noptions:\n  parallel: {str(parallel).lower()}\n")
    res = compare(load(p))
    assert res["method"] == "drill-down" and res["differences"]["rows_different"] == 150


def test_estimate_when_very_many_rows_differ(tmp_path):
    make_parquet(str(tmp_path / "old.parquet"), 150_000)
    make_parquet(str(tmp_path / "new.parquet"), 150_000, change_every=2)
    p = write_pair(str(tmp_path), "old:\n  type: file\n  path: old.parquet\nnew:\n  type: file\n  path: new.parquet\n"
                                   "key: order_id\noptions:\n  fetch_limit: 10000\n  level2_limit: 20000\n")
    res = compare(load(p))
    d = res["differences"]
    assert res["drill"]["sampled"] and d["rows_different"] < 75_000
    assert 60_000 <= d["rows_different_estimate"] <= 90_000  # 75,000 really differ
    assert "estimate" in res["verdict_text"]


def test_spark_sql_text_matches_other_databases():
    s = dialects.Spark()
    assert s.lit("it's a\\b") == "'it\\'s a\\\\b'"
    assert s.q("a`b") == "`a``b`"
    bq = dialects.BigQuery()
    assert bq.hex2int("x") == "CAST(CONCAT('0x', x) AS INT64)" and bq.preview
    assert dialects.Redshift().hex2int("x") == "STRTOL(x, 16)" and dialects.Redshift.preview
    assert dialects.Databricks.preview and not dialects.Spark.preview


pyspark = pytest.importorskip("pyspark", reason="Spark tests need pyspark and Java")


@pytest.fixture(scope="module")
def spark_session():
    from pyspark.sql import SparkSession
    spark = (SparkSession.builder.master("local[2]").config("spark.ui.enabled", "false")
             .config("spark.sql.shuffle.partitions", "4").getOrCreate())
    yield spark
    spark.stop()


SPARK = "  type: spark\n  connect:\n    master: local[2]\n"


@pytest.mark.parametrize("n", [3000, 120_000])  # direct and drill-down
def test_spark_matches_duckdb_on_identical_data(tmp_path, spark_session, n):
    make_parquet(str(tmp_path / "d.parquet"), n)
    p = write_pair(str(tmp_path), f"old:\n  type: file\n  path: d.parquet\nnew:\n{SPARK}  path: {tmp_path}/d.parquet\n"
                                   f"  format: parquet\nkey: order_id\n")
    res = compare(load(p))
    assert res["verdict"] == "MATCH", res["groups"]


def test_spark_finds_the_same_differences(tmp_path, spark_session):
    make_parquet(str(tmp_path / "old.parquet"), 120_000)
    make_parquet(str(tmp_path / "new.parquet"), 120_000, change_every=400)
    duck = write_pair(str(tmp_path), "old:\n  type: file\n  path: old.parquet\nnew:\n  type: file\n  path: new.parquet\n"
                                      "key: order_id\n")
    r1 = compare(load(duck))
    spark_spec = (f"old:\n{SPARK}  path: {tmp_path}/old.parquet\n"
                  f"new:\n{SPARK}  path: {tmp_path}/new.parquet\nkey: order_id\n")
    os.makedirs(tmp_path / "s")
    r2 = compare(load(write_pair(str(tmp_path / "s"), spark_spec)))
    g = lambda r: {(x["column"], x["pattern"]): x["rows"] for x in r["groups"]}
    assert g(r1) == g(r2) == {("amount", "value"): 300}


def test_spark_table_and_pii(tmp_path, spark_session):
    make_parquet(str(tmp_path / "d.parquet"), 2000)
    spark_session.read.parquet(str(tmp_path / "d.parquet")).createOrReplaceTempView("orders_v")
    p = write_pair(str(tmp_path), f"old:\n  type: file\n  path: d.parquet\nnew:\n{SPARK}  table: orders_v\n"
                                   f"key: order_id\npii: [cust]\n")
    res = compare(load(p))
    assert res["verdict"] == "MATCH" and res["pii"] == ["cust"]
