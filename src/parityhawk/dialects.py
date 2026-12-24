"""One small class per database.

Each dialect knows how to:
  * open a READ-ONLY connection,
  * turn a value into the same text on every database (normalise),
  * make an MD5 fingerprint and turn part of it into a number (row matching only),
  * make a salted SHA-256 fingerprint of a personal-data (pii) column, so the value never leaves
    the database.

The same row must give the same fingerprint on Oracle, Snowflake, Postgres,
DuckDB and SQLite. That is what lets ParityHawk compare totals per group
inside each database and only pull the few rows that differ.
"""

import hashlib
import os
import sqlite3

NULL_TOKEN = "~N~"
SEP = "|"


class MissingDriver(Exception):
    pass


def _need(module, extra):
    try:
        return __import__(module)
    except ImportError:
        raise MissingDriver(
            f"This source needs the '{module}' package. Install it with:  "
            f"pip install \"parityhawk[{extra}]\""
        )


class Dialect:
    name = "generic"
    varchar = "VARCHAR"
    preview = False  # True = written to spec but not yet tested on a live server

    def q(self, ident):
        return '"' + str(ident).replace('"', '""') + '"'

    def lit(self, text):
        return "'" + str(text).replace("'", "''") + "'"

    def limit(self, sql, n):
        return f"SELECT * FROM ({sql}) ph_l LIMIT {int(n)}"

    def md5(self, expr):
        return f"md5({expr})"

    def sha256(self, expr):
        """Lower-case hex SHA-256 of a text expression (used for personal-data columns)."""
        return f"sha256({expr})"

    def hex2int(self, expr):
        raise NotImplementedError

    def mod(self, expr, n):
        return f"({expr} % {int(n)})"

    def as_text(self, col):
        return f"CAST({col} AS {self.varchar})"

    def norm_int(self, col):
        return self.as_text(col)

    def norm_num(self, col, scale):
        raise NotImplementedError

    def norm_date(self, col):
        return f"to_char({col}, 'YYYY-MM-DD')"

    FRAC = {0: "", 3: ".MS", 6: ".US"}

    def norm_ts(self, col, prec=0, utc=False):
        base = f"({col} AT TIME ZONE 'UTC')" if utc else col
        return f"to_char({base}, 'YYYY-MM-DD HH24:MI:SS{self.FRAC[prec]}')"

    def norm_bool(self, col):
        return f"CASE WHEN {col} THEN '1' WHEN NOT {col} THEN '0' END"

    def norm(self, col, kind, scale, side_kind=None, ts_prec=0):
        if kind == "int":
            e = self.norm_int(col)
        elif kind == "num":
            e = self.norm_num(col, scale)
        elif kind == "date":
            e = self.norm_date(col)
        elif kind == "ts":
            e = self.norm_ts(col, ts_prec, utc=(side_kind == "tstz"))
        elif kind == "bool":
            e = self.norm_bool(col)
        else:
            e = self.as_text(col)
        return f"COALESCE({e}, {self.lit(NULL_TOKEN)})"

    def concat(self, parts):
        if len(parts) == 1:
            return parts[0]
        return f" || {self.lit(SEP)} || ".join(parts)

    def source(self, cfg):
        where = cfg.get("where")
        if cfg.get("query"):
            base = f"({cfg['query']})"
            return f"(SELECT * FROM {base} ph_q WHERE {where})" if where else base
        tbl = cfg["table"]
        return f"(SELECT * FROM {tbl} WHERE {where})" if where else f"(SELECT * FROM {tbl})"

    def connect(self, cfg):
        raise NotImplementedError

    def encrypted(self, conn):
        """True = encrypted network link (TLS), False = plain network link,
        None = no network involved (a local file) or it can't be told."""
        return None


class DuckDB(Dialect):
    name = "duckdb"

    def hex2int(self, expr):
        return f"CAST(('0x' || {expr}) AS BIGINT)"

    def norm_num(self, col, scale):
        # NaN, infinity and numbers too big for DECIMAL are compared as their own text
        return (f"COALESCE(CAST(CAST(ROUND(TRY_CAST({col} AS DECIMAL(38,10)), {scale}) * {10 ** scale} "
                f"AS DECIMAL(38,0)) AS VARCHAR), CAST({col} AS VARCHAR))")

    def norm_date(self, col):
        return f"strftime(CAST({col} AS DATE), '%Y-%m-%d')"

    def norm_ts(self, col, prec=0, utc=False):
        base = f"timezone('UTC', {col})" if utc else f"CAST({col} AS TIMESTAMP)"
        frac = {0: "", 3: ".%g", 6: ".%f"}[prec]
        return f"strftime({base}, '%Y-%m-%d %H:%M:%S{frac}')"

    def connect(self, cfg):
        duckdb = _need("duckdb", "duckdb")
        if cfg["type"] == "file":
            conn = duckdb.connect(":memory:")
            _duckdb_cloud(conn, cfg)
            return conn
        if not os.path.exists(cfg["path"]):
            raise FileNotFoundError(f"DuckDB file not found: {cfg['path']}")
        return duckdb.connect(cfg["path"], read_only=True)

    def source(self, cfg):
        if cfg["type"] != "file":
            return super().source(cfg)
        path = str(cfg["path"])
        fmt = str(cfg.get("format") or "").lower()
        remote = is_remote(path)
        if not remote and not _has_glob(path) and not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")
        if not fmt:
            low = path.lower().rstrip("/")
            if os.path.isdir(path) or low.endswith("/*") or low.endswith("/**"):
                fmt = "parquet"
            elif low.endswith((".parquet", ".parquet/*")) or ".parquet" in low.rsplit("/", 1)[-1]:
                fmt = "parquet"
            elif low.endswith((".json", ".jsonl", ".ndjson")):
                fmt = "json"
            else:
                fmt = "csv"
        if fmt not in ("parquet", "csv", "json", "delta", "iceberg"):
            raise ValueError(f"format must be parquet, csv, json, delta or iceberg (got '{fmt}').")
        target = path
        if fmt in ("parquet", "csv", "json") and os.path.isdir(path):
            ext = {"parquet": "parquet", "csv": "csv", "json": "json"}[fmt]
            target = os.path.join(path, "**", f"*.{ext}")  # a folder of files, partition folders too
        hive = ", hive_partitioning = true" if fmt in ("parquet", "csv", "json") and ("**" in target or "*" in target) else ""
        reader = {"parquet": f"read_parquet({self.lit(target)}{hive})",
                  "csv": f"read_csv_auto({self.lit(target)}{hive}{cfg.get('_csv', '')})",
                  "json": f"read_json_auto({self.lit(target)}{hive})",
                  "delta": f"delta_scan({self.lit(target)})",
                  "iceberg": f"iceberg_scan({self.lit(target)})"}[fmt]
        where = cfg.get("where")
        return f"(SELECT * FROM {reader} WHERE {where})" if where else f"(SELECT * FROM {reader})"


    def exact_decimals(self, conn, cfg, src):
        """DuckDB reads CSV decimals as floating point, which keeps about 15 digits: 900000000000000.01 and .02 become the
        same number. Columns that hold longer numbers are read again as exact decimals."""
        if cfg["type"] != "file" or "read_csv_auto(" not in src:
            return src
        cols = [r[0] for r in conn.execute(f"DESCRIBE SELECT * FROM {src} s").fetchall() if r[1] == "DOUBLE"]
        if not cols:
            return src

        def typed(names, t):
            return self.source(dict(cfg, _csv=cfg.get("_csv", "") + ", types = {" + ", ".join(f"{self.lit(c)}: '{t}'" for c in names) + "}"))
        digits = "length(regexp_replace(regexp_replace({c}, '[eE].*$', ''), '[^0-9]', '', 'g'))"
        tests = ", ".join(f"coalesce(max({digits.format(c=self.q(c))}), 0) > 15 AND "
                          f"bool_and({self.q(c)} IS NULL OR TRY_CAST({self.q(c)} AS DECIMAL(38,10)) IS NOT NULL)" for c in cols)
        plain = self.source({k: v for k, v in dict(cfg, _csv=cfg.get("_csv", "") + ", types = {" + ", ".join(
            f"{self.lit(c)}: 'VARCHAR'" for c in cols) + "}").items() if k != "where"})     # a where: may need them as numbers
        long = [c for c, yes in zip(cols, conn.execute(f"SELECT {tests} FROM {plain} s").fetchone()) if yes]
        return typed(long, "DECIMAL(38,10)") if long else src


_REMOTE = ("s3://", "s3a://", "gs://", "gcs://", "az://", "azure://", "abfss://", "https://", "http://", "r2://")


def is_remote(path):
    return str(path).lower().startswith(_REMOTE)


def _has_glob(path):
    return any(ch in str(path) for ch in "*?[")


def _duckdb_cloud(conn, cfg):
    """Let DuckDB read s3://, gs:// and Azure paths with the machine's own cloud login
    (AWS profile or role, gcloud, az login). Nothing is stored by ParityHawk."""
    path = str(cfg.get("path", "")).lower()
    fmt = str(cfg.get("format") or "").lower()
    if fmt in ("delta", "iceberg"):
        conn.execute(f"INSTALL {fmt}; LOAD {fmt};")
    if not is_remote(path):
        return
    conn.execute("INSTALL httpfs; LOAD httpfs;")
    kind = ("s3" if path.startswith(("s3://", "s3a://", "r2://")) else
            "gcs" if path.startswith(("gs://", "gcs://")) else
            "azure" if path.startswith(("az://", "azure://", "abfss://")) else None)
    if kind is None:
        return
    if kind == "azure":
        conn.execute("INSTALL azure; LOAD azure;")
    region = cfg.get("region")
    extra = f", REGION {Dialect().lit(region)}" if region and kind == "s3" else ""
    try:
        if kind != "gcs":
            conn.execute("INSTALL aws; LOAD aws;") if kind == "s3" else None
        conn.execute(f"CREATE OR REPLACE SECRET ph_{kind} (TYPE {kind.upper()}, PROVIDER credential_chain{extra})")
    except Exception as e:
        raise RuntimeError(f"Could not use this machine's {kind.upper()} login for {cfg.get('path')}: {e}. "
                           f"Sign in with the cloud's own tool (aws configure / gcloud auth / az login) first.")


def _sqlite_hex2int(h):
    return None if h is None else int(h, 16)


def _sqlite_md5(s):
    return None if s is None else hashlib.md5(str(s).encode("utf-8")).hexdigest()


def _sqlite_sha256(s):
    return None if s is None else hashlib.sha256(str(s).encode("utf-8")).hexdigest()


class SQLite(Dialect):
    name = "sqlite"
    varchar = "TEXT"

    def hex2int(self, expr):
        return f"ph_hex2int({expr})"

    def md5(self, expr):
        return f"ph_md5({expr})"

    def sha256(self, expr):
        return f"ph_sha256({expr})"

    def norm_num(self, col, scale):
        return f"CAST(CAST(ROUND({col} * {10 ** scale}) AS INTEGER) AS TEXT)"

    def norm_date(self, col):
        return f"strftime('%Y-%m-%d', {col})"

    def norm_ts(self, col, prec=0, utc=False):
        if prec == 6:
            raise ValueError("SQLite keeps at most milliseconds: use timestamp_precision 0 or 3.")
        fmt = "%Y-%m-%d %H:%M:%f" if prec == 3 else "%Y-%m-%d %H:%M:%S"
        return f"strftime('{fmt}', {col})"

    def norm_bool(self, col):
        return self.as_text(col)

    def connect(self, cfg):
        path = cfg["path"]
        if not os.path.exists(path):
            raise FileNotFoundError(f"SQLite file not found: {path}")
        from urllib.parse import quote
        uri = "file:" + quote(path.replace("\\", "/"), safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)  # old and new run side by side
        conn.create_function("ph_md5", 1, _sqlite_md5, deterministic=True)
        conn.create_function("ph_sha256", 1, _sqlite_sha256, deterministic=True)
        conn.create_function("ph_hex2int", 1, _sqlite_hex2int, deterministic=True)
        return conn


class Postgres(Dialect):
    name = "postgres"

    def sha256(self, expr):  # PostgreSQL 11+
        return f"encode(sha256(convert_to({expr}, 'UTF8')), 'hex')"

    def hex2int(self, expr):
        return f"(('x' || {expr})::bit(28)::bigint)"

    def norm_num(self, col, scale):
        return (f"CAST(CAST(ROUND(CAST({col} AS NUMERIC), {scale}) * {10 ** scale} "
                f"AS NUMERIC(38,0)) AS VARCHAR)")

    def connect(self, cfg):
        psycopg = _need("psycopg", "postgres")
        conn = psycopg.connect(**cfg["connect"])
        conn.read_only = True
        return conn

    def encrypted(self, conn):
        host = conn.info.host or ""
        if host.startswith("/"):
            return None  # local Unix socket, no network
        return bool(conn.pgconn.ssl_in_use)


class Snowflake(Dialect):
    name = "snowflake"

    def sha256(self, expr):
        return f"SHA2({expr}, 256)"
    preview = True

    def hex2int(self, expr):
        return f"TO_NUMBER({expr}, 'XXXXXXX')"

    def mod(self, expr, n):
        return f"MOD({expr}, {int(n)})"

    def norm_num(self, col, scale):
        return (f"TO_VARCHAR(CAST(ROUND(CAST({col} AS NUMBER(38,10)), {scale}) * {10 ** scale} "
                f"AS NUMBER(38,0)))")

    def norm_date(self, col):
        return f"TO_CHAR(CAST({col} AS DATE), 'YYYY-MM-DD')"

    def norm_ts(self, col, prec=0, utc=False):
        base = f"CAST(CONVERT_TIMEZONE('UTC', {col}) AS TIMESTAMP_NTZ)" if utc else f"CAST({col} AS TIMESTAMP_NTZ)"
        frac = {0: "", 3: ".FF3", 6: ".FF6"}[prec]
        return f"TO_CHAR({base}, 'YYYY-MM-DD HH24:MI:SS{frac}')"

    def connect(self, cfg):
        _need("snowflake.connector", "snowflake")
        import snowflake.connector
        return snowflake.connector.connect(**cfg["connect"])

    def encrypted(self, conn):
        return True  # Snowflake only accepts HTTPS (TLS 1.2+)


class Oracle(Dialect):
    name = "oracle"
    varchar = "VARCHAR2(4000)"
    preview = True

    def limit(self, sql, n):
        return f"SELECT * FROM ({sql}) ph_l FETCH FIRST {int(n)} ROWS ONLY"

    def md5(self, expr):
        return f"LOWER(RAWTOHEX(STANDARD_HASH({expr}, 'MD5')))"

    def sha256(self, expr):  # Oracle 12c+
        return f"LOWER(RAWTOHEX(STANDARD_HASH({expr}, 'SHA256')))"

    def hex2int(self, expr):
        return f"TO_NUMBER({expr}, 'XXXXXXX')"

    def mod(self, expr, n):
        return f"MOD({expr}, {int(n)})"

    def norm_int(self, col):
        return f"TO_CHAR({col})"

    def norm_num(self, col, scale):
        return f"TO_CHAR(CAST(ROUND({col}, {scale}) * {10 ** scale} AS NUMBER(38,0)))"

    def norm_date(self, col):
        return f"TO_CHAR({col}, 'YYYY-MM-DD')"

    def norm_ts(self, col, prec=0, utc=False):
        base = f"SYS_EXTRACT_UTC({col})" if utc else f"CAST({col} AS TIMESTAMP)"
        frac = {0: "", 3: ".FF3", 6: ".FF6"}[prec]
        return f"TO_CHAR({base}, 'YYYY-MM-DD HH24:MI:SS{frac}')"

    def norm_bool(self, col):
        return self.as_text(col)

    def source(self, cfg):
        # Oracle does not allow AS for table aliases; the base class never uses AS.
        return super().source(cfg)

    def connect(self, cfg):
        oracledb = _need("oracledb", "oracle")
        conn = oracledb.connect(**cfg["connect"])
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        return conn

    def encrypted(self, conn):
        try:
            cur = conn.cursor()
            cur.execute("SELECT SYS_CONTEXT('USERENV', 'NETWORK_PROTOCOL') FROM dual")
            proto = (cur.fetchone()[0] or "").lower()
        except Exception:
            return None
        if proto in ("beq", "ipc", ""):
            return None
        return proto == "tcps"


class _SparkCursor:
    """A small DB-API style cursor over a SparkSession, so the engine runs the same SQL."""

    def __init__(self, spark):
        self.spark = spark
        self.description = None
        self._df = None

    def execute(self, sql):
        self._df = self.spark.sql(sql)
        self.description = [(f.name, f.dataType.simpleString()) for f in self._df.schema.fields]

    def fetchall(self):
        return [tuple(r) for r in self._df.collect()]

    def close(self):
        self._df = None


class _SparkConn:
    def __init__(self, spark, owned):
        self.spark, self.owned = spark, owned

    def cursor(self):
        return _SparkCursor(self.spark)

    def close(self):
        if self.owned:  # only stop a session ParityHawk started itself (local mode)
            self.spark.stop()


class Spark(Dialect):
    """Spark SQL: Databricks clusters and notebooks, EMR, Synapse Spark, Dataproc or a local Spark.
    The totals and fingerprints run as Spark jobs across the cluster; only one row per group
    comes back to this machine."""
    name = "spark"
    varchar = "STRING"

    def q(self, ident):
        return "`" + str(ident).replace("`", "``") + "`"

    def lit(self, text):
        return "'" + str(text).replace("\\", "\\\\").replace("'", "\\'") + "'"

    def hex2int(self, expr):
        return f"CAST(conv({expr}, 16, 10) AS BIGINT)"

    def sha256(self, expr):
        return f"sha2({expr}, 256)"

    def mod(self, expr, n):
        return f"pmod({expr}, {int(n)})"

    def norm_num(self, col, scale):
        return (f"CAST(CAST(ROUND(CAST({col} AS DECIMAL(38,10)), {scale}) * {10 ** scale} "
                f"AS DECIMAL(38,0)) AS STRING)")

    def norm_date(self, col):
        return f"date_format(CAST({col} AS DATE), 'yyyy-MM-dd')"

    def norm_ts(self, col, prec=0, utc=False):
        # the session time zone is UTC (set on connect), so instants print in UTC
        frac = {0: "", 3: ".SSS", 6: ".SSSSSS"}[prec]
        return f"date_format(CAST({col} AS TIMESTAMP), 'yyyy-MM-dd HH:mm:ss{frac}')"

    def source(self, cfg):
        if cfg.get("path"):
            fmt = str(cfg.get("format") or "parquet").lower()
            if fmt not in ("parquet", "delta", "iceberg", "csv", "json", "orc"):
                raise ValueError(f"format must be parquet, delta, iceberg, csv, json or orc (got '{fmt}').")
            tbl = f"{fmt}.{self.q(cfg['path'])}"
            where = cfg.get("where")
            return f"(SELECT * FROM {tbl} WHERE {where})" if where else f"(SELECT * FROM {tbl})"
        return super().source(cfg)

    def connect(self, cfg):
        _need("pyspark", "spark")
        from pyspark.sql import SparkSession
        c = dict(cfg.get("connect") or {})
        active = SparkSession.getActiveSession()
        if active is not None and not c.get("master"):
            spark, owned = active, False   # inside a Databricks/EMR job or notebook: use its session
        else:
            b = SparkSession.builder.appName("parityhawk")
            if c.get("master"):
                b = b.master(str(c["master"]))
            for k, v in (c.get("conf") or {}).items():
                b = b.config(str(k), str(v))
            spark = b.getOrCreate()
            owned = active is None and str(c.get("master", "")).startswith("local")
        spark.conf.set("spark.sql.session.timeZone", "UTC")
        return _SparkConn(spark, owned)


class Databricks(Spark):
    """A Databricks SQL warehouse (or cluster) over the Databricks SQL connector."""
    name = "databricks"
    preview = True

    def connect(self, cfg):
        _need("databricks.sql", "databricks")
        from databricks import sql as dbsql
        conn = dbsql.connect(**cfg["connect"])
        cur = conn.cursor()
        cur.execute("SET TIME ZONE 'UTC'")
        cur.close()
        return conn

    def encrypted(self, conn):
        return True  # Databricks only accepts HTTPS


class BigQuery(Dialect):
    name = "bigquery"
    varchar = "STRING"
    preview = True

    def q(self, ident):
        return "`" + str(ident).replace("`", "\\`") + "`"

    def lit(self, text):
        return "'" + str(text).replace("\\", "\\\\").replace("'", "\\'") + "'"

    def md5(self, expr):
        return f"TO_HEX(MD5({expr}))"

    def sha256(self, expr):
        return f"TO_HEX(SHA256({expr}))"

    def hex2int(self, expr):
        return f"CAST(CONCAT('0x', {expr}) AS INT64)"

    def mod(self, expr, n):
        return f"MOD({expr}, {int(n)})"

    def norm_num(self, col, scale):
        return f"CAST(ROUND(CAST({col} AS BIGNUMERIC), {scale}) * {10 ** scale} AS STRING)"

    def norm_date(self, col):
        return f"FORMAT_DATE('%Y-%m-%d', CAST({col} AS DATE))"

    def norm_ts(self, col, prec=0, utc=False):
        sec = {0: "%S", 3: "%E3S", 6: "%E6S"}[prec]
        return f"FORMAT_DATETIME('%Y-%m-%d %H:%M:{sec}', CAST({col} AS DATETIME))"

    def connect(self, cfg):
        _need("google.cloud.bigquery", "bigquery")
        from google.cloud import bigquery
        from google.cloud.bigquery import dbapi
        c = dict(cfg.get("connect") or {})
        return dbapi.connect(bigquery.Client(project=c.get("project"), location=c.get("location")))

    def encrypted(self, conn):
        return True  # BigQuery only accepts HTTPS


class Redshift(Postgres):
    name = "redshift"
    preview = True

    def sha256(self, expr):
        return f"SHA2({expr}, 256)"

    def hex2int(self, expr):
        return f"STRTOL({expr}, 16)"


DIALECTS = {
    "file": DuckDB,
    "duckdb": DuckDB,
    "sqlite": SQLite,
    "postgres": Postgres,
    "snowflake": Snowflake,
    "oracle": Oracle,
    "spark": Spark,
    "databricks": Databricks,
    "bigquery": BigQuery,
    "redshift": Redshift,
}


def for_type(t):
    return DIALECTS[t]()
