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
        return (f"CAST(CAST(ROUND(CAST({col} AS DECIMAL(38,10)), {scale}) * {10 ** scale} "
                f"AS DECIMAL(38,0)) AS VARCHAR)")

    def norm_date(self, col):
        return f"strftime(CAST({col} AS DATE), '%Y-%m-%d')"

    def norm_ts(self, col, prec=0, utc=False):
        base = f"timezone('UTC', {col})" if utc else f"CAST({col} AS TIMESTAMP)"
        frac = {0: "", 3: ".%g", 6: ".%f"}[prec]
        return f"strftime({base}, '%Y-%m-%d %H:%M:%S{frac}')"

    def connect(self, cfg):
        duckdb = _need("duckdb", "duckdb")
        if cfg["type"] == "file":
            return duckdb.connect(":memory:")
        if not os.path.exists(cfg["path"]):
            raise FileNotFoundError(f"DuckDB file not found: {cfg['path']}")
        return duckdb.connect(cfg["path"], read_only=True)

    def source(self, cfg):
        if cfg["type"] != "file":
            return super().source(cfg)
        path = cfg["path"]
        if not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")
        low = path.lower()
        if low.endswith(".parquet"):
            reader = f"read_parquet({self.lit(path)})"
        elif low.endswith(".json") or low.endswith(".jsonl"):
            reader = f"read_json_auto({self.lit(path)})"
        else:
            reader = f"read_csv_auto({self.lit(path)})"
        where = cfg.get("where")
        return f"(SELECT * FROM {reader} WHERE {where})" if where else f"(SELECT * FROM {reader})"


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
        conn = sqlite3.connect(uri, uri=True)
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


DIALECTS = {
    "file": DuckDB,
    "duckdb": DuckDB,
    "sqlite": SQLite,
    "postgres": Postgres,
    "snowflake": Snowflake,
    "oracle": Oracle,
}


def for_type(t):
    return DIALECTS[t]()
