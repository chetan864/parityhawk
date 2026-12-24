"""The comparison engine.

Steps:
 1. connect read-only to both sides
 2. read column names and a small sample to learn each column's kind
 3. Level 1: totals (row counts, NULL counts, sums) computed inside each database
 4. Level 2: find the rows that differ
      small tables  -> pull rows and compare directly
      big tables    -> each database returns one fingerprint per group of keys;
                       only groups that differ are drilled into
 5. explain every difference and decide the verdict
"""

import concurrent.futures as _cf
import datetime as _dt
import hashlib
import re
import secrets
import time
from decimal import Decimal, localcontext

from . import __version__
from .dialects import NULL_TOKEN, for_type
from .explain import PATTERNS, classify, is_explained

CHUNK = 900     # Oracle allows at most 1000 values in one IN (...)
BATCH = 20_000  # values per query (several IN lists joined with OR)


class CompareError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _kind_of(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, (float, Decimal)):
        return "num"
    if isinstance(v, _dt.datetime):
        return "tstz" if v.tzinfo is not None else "ts"
    if isinstance(v, _dt.date):
        return "date"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "binary"
    if isinstance(v, (dict, list, tuple)):
        return "complex"
    return "text"


PG_OIDS = {20: "int", 21: "int", 23: "int", 700: "num", 701: "num", 1700: "num", 1082: "date",
           1114: "ts", 1184: "tstz", 16: "bool", 17: "binary", 114: "complex", 3802: "complex",
           25: "text", 1042: "text", 1043: "text"}


def kind_from_type(code):
    """Best guess of a column's kind from the driver's type code (used when sample rows are empty)."""
    if code is None:
        return "unknown"
    if isinstance(code, int) and code in PG_OIDS:
        return PG_OIDS[code]
    t = str(code).upper()
    if any(x in t for x in ("[]", "JSON", "STRUCT", "MAP(", "LIST", "VARIANT", "ARRAY", "OBJECT")):
        return "complex"
    if any(x in t for x in ("BLOB", "BYTEA", "BINARY", "RAW")):
        return "binary"
    if "TIME ZONE" in t or "TIMESTAMPTZ" in t or "TIMESTAMP_TZ" in t or "TIMESTAMP_LTZ" in t:
        return "tstz"
    if "TIMESTAMP" in t or "DATETIME" in t:
        return "ts"
    if "DATE" in t:
        return "date"
    if "BOOL" in t:
        return "bool"
    if "INT" in t:
        return "int"
    if any(x in t for x in ("DEC", "NUMERIC", "NUMBER", "DOUBLE", "FLOAT", "REAL")):
        return "num"
    if any(x in t for x in ("CHAR", "TEXT", "STRING")):
        return "text"
    return "unknown"


def _merge_kinds(kinds):
    kinds = {k for k in kinds if k}
    if not kinds:
        return "unknown"
    if len(kinds) == 1:
        return kinds.pop()
    for odd in ("complex", "binary"):
        if odd in kinds:
            return odd
    if kinds <= {"ts", "tstz", "date"} and "tstz" in kinds:
        return "tstz"
    if kinds <= {"int", "num"}:
        return "num"
    if kinds <= {"int", "bool"}:
        return "int"
    if kinds <= {"date", "ts"}:
        return "ts"
    return "text"


def joint_kind(a, b):
    """How a column is compared, given its kind on each side."""
    if a == "unknown":
        a = b
    if b == "unknown":
        b = a
    if a == "unknown":
        return "text"
    if "complex" in (a, b) or "binary" in (a, b):
        return "skip"
    if {a, b} <= {"date", "ts", "tstz"}:
        return "date" if a == b == "date" else "ts"
    return _merge_kinds({a, b})


def _int(v):
    return 0 if v is None else int(v)


_DATEISH = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")


def mask_text(s):
    if _DATEISH.match(s.strip()):
        return s.replace(" ", "·")
    out = []
    for i, ch in enumerate(s):
        if ch == " ":
            out.append("·")
        elif i == 0 or not ch.isalnum():
            out.append(ch)
        else:
            out.append("*")
    return "".join(out)


def show(v, mask):
    if v is None:
        return "NULL"
    if isinstance(v, str):
        return "'" + (mask_text(v) if mask else v.replace(" ", "·")) + "'"
    if isinstance(v, _dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, (bytes, bytearray)):
        return "<binary>"
    return str(v)


def _jsonable(v):
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, (_dt.date, _dt.datetime)):
        return v.isoformat()
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return str(v)                       # NaN isn't valid JSON
    return v


_TLS_HINT = {
    "postgres": "add  sslmode: verify-full  (and sslrootcert:) under connect:",
    "oracle": "connect with a TCPS dsn, e.g. tcps://host:2484/service",
}


# ---------------------------------------------------------------- sides

class Side:
    def __init__(self, label, cfg, log):
        self.label = label
        self.cfg = cfg
        self.d = for_type(cfg["type"])
        self.log = log
        self.conn = None
        self.src = None
        self.cols = {}  # lower name -> (real name, kind)
        self.order = []
        self.redact = ""  # per-run PII salt, kept out of logs

    def describe(self):
        c = self.cfg
        if c["type"] == "file":
            what = c["path"]
        else:
            what = c.get("table") or "query"
        if c.get("where"):
            what += f"  (where {c['where']})"
        return f"{c['type']}: {what}"

    def open(self):
        self.conn = self.d.connect(self.cfg)
        self.src = self.d.source(self.cfg)
        if hasattr(self.d, "exact_decimals"):
            self.src = self.d.exact_decimals(self.conn, self.cfg, self.src)

    def run(self, sql, heavy=True):
        self.log.append((self.label, sql.replace(self.redact, "<salt>") if self.redact else sql))
        cur = self.conn.cursor()
        cur.execute(sql)
        rows = cur.fetchall()
        names = [c[0] for c in (cur.description or [])]
        try:
            cur.close()
        except Exception:
            pass
        return names, rows

    def learn_columns(self):
        sql = self.d.limit(f"SELECT * FROM {self.src} s", 200)
        self.log.append((self.label, sql))
        cur = self.conn.cursor()
        cur.execute(sql)
        rows = cur.fetchall()
        desc = list(cur.description or [])
        try:
            cur.close()
        except Exception:
            pass
        for i, dsc in enumerate(desc):
            n = dsc[0]
            if n.lower() in self.cols:
                raise CompareError(
                    f"{self.label} has two columns whose names differ only by upper/lower case: "
                    f"'{self.cols[n.lower()][0]}' and '{n}'. Use a query: with aliases to rename one.")
            kind = _merge_kinds({_kind_of(r[i]) for r in rows})
            dk = kind_from_type(dsc[1] if len(dsc) > 1 else None)
            if kind == "unknown" or (dk in ("complex", "binary", "tstz") and kind in ("text", "ts")):
                kind = dk
            self.cols[n.lower()] = (n, kind)
            self.order.append(n)

    def close(self):
        try:
            if self.conn is not None:
                self.conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------- plan

class Col:
    def __init__(self, label, old, new, kind, old_kind, new_kind, is_key, tol, pii=False):
        self.label, self.old, self.new = label, old, new
        self.kind, self.old_kind, self.new_kind = kind, old_kind, new_kind
        self.is_key, self.tol, self.pii = is_key, tol, pii


def build_plan(cfg, old, new):
    issues = {"missing_in_new": [], "extra_in_new": [], "kind_changes": [], "skipped": []}
    mapping = {str(k).lower(): str(v) for k, v in cfg["map"].items()}
    exclude = {c.lower() for c in cfg["exclude"]}
    keys = [k.lower() for k in cfg["key"]]
    tol = {str(k).lower(): v for k, v in cfg["tolerance"].items()}
    pii = {c.lower() for c in cfg.get("pii", [])}
    for c in sorted(pii):
        if c not in old.cols:
            raise CompareError(f"pii column '{c}' is not in old ({old.describe()}).")

    for what, names in (("exclude", exclude), ("tolerance", tol), ("map", mapping)):
        for c in names:
            if c not in old.cols and not (what == "exclude" and c in new.cols):
                issues.setdefault("not_there", []).append(f"{what}: '{c}' is not a column of old, so it does nothing. Check the spelling.")
    wanted = [c.lower() for c in cfg["columns"]] if cfg["columns"] else [n.lower() for n in old.order]
    for k in keys:
        if k not in wanted:
            wanted.insert(0, k)
    for w in wanted:
        if w not in old.cols:
            raise CompareError(f"Column '{w}' is not in old ({old.describe()}).")

    plan, used_new = [], set()
    for w in wanted:
        if w in exclude and w not in keys:
            continue
        oname, okind = old.cols[w]
        target = mapping.get(w, w).lower()
        if target not in new.cols:
            if w in keys:
                raise CompareError(f"Key column '{oname}' is not in new ({new.describe()}). "
                                   f"If it was renamed, add  map: {{{oname}: new_name}}")
            issues["missing_in_new"].append(oname)
            continue
        nname, nkind = new.cols[target]
        used_new.add(target)
        kind = joint_kind(okind, nkind)
        if kind == "skip":
            if w in keys:
                raise CompareError(f"Key column '{oname}' is JSON/array/binary; choose another key.")
            issues["skipped"].append(oname)
            continue
        if "unknown" not in (okind, nkind) and okind != nkind and {okind, nkind} != {"ts", "tstz"}:
            issues["kind_changes"].append({"column": oname, "old": okind, "new": nkind})
        plan.append(Col(oname, oname, nname, kind, okind, nkind, w in keys, tol.get(w), w in pii))

    if not cfg["columns"]:
        for low, (n, _) in new.cols.items():
            if low not in used_new and low not in exclude:
                issues["extra_in_new"].append(n)
    # keys first, in the order given
    plan.sort(key=lambda c: (not c.is_key, keys.index(c.label.lower()) if c.is_key else 0))
    return plan, issues


# ---------------------------------------------------------------- SQL

class Sql:
    def __init__(self, side, plan, which, scale, ts_prec=0, salt=""):
        d = side.d
        self.side, self.d = side, d
        names = [getattr(c, which) for c in plan]
        norms = [d.norm(d.q(getattr(c, which)), c.kind, scale, getattr(c, which + "_kind"), ts_prec)
                 for c in plan]
        # PII columns: only a salted fingerprint ever leaves the database, never the value.
        norms = [d.sha256(f"{d.lit(salt)} || {n}") if c.pii else n for n, c in zip(norms, plan)]
        self.cols = [norms[i] if c.pii else d.q(n) for i, (n, c) in enumerate(zip(names, plan))]
        self.norms = norms
        self.keystr = d.concat([n for n, c in zip(norms, plan) if c.is_key])
        self.rowstr = d.concat(norms)
        self.kh = d.hex2int(f"SUBSTR({d.md5(self.keystr)}, 1, 7)")

    def totals(self, plan, which, dup):
        d = self.d
        parts = ["COUNT(*) AS ph_n"]
        if dup:
            parts.append(f"COUNT(DISTINCT {self.keystr}) AS ph_nk")
        for i, c in enumerate(plan):
            col = d.q(getattr(c, which))
            parts.append(f"COUNT({col}) AS ph_c{i}")
            if c.kind in ("int", "num") and getattr(c, which + "_kind") in ("int", "num"):
                parts += [f"SUM({col}) AS ph_s{i}", f"MIN({col}) AS ph_mi{i}", f"MAX({col}) AS ph_ma{i}"]
        return f"SELECT {', '.join(parts)} FROM {self.side.src} s"

    def hashed(self):
        d = self.d
        inner = (f"SELECT {d.md5(self.keystr)} AS ph_kx, {d.md5(self.rowstr)} AS ph_rx "
                 f"FROM {self.side.src} s")
        return (f"SELECT {d.hex2int('SUBSTR(ph_kx, 1, 7)')} AS ph_kh, "
                f"{d.hex2int('SUBSTR(ph_rx, 1, 7)')} AS ph_r1, "
                f"{d.hex2int('SUBSTR(ph_rx, 8, 7)')} AS ph_r2 FROM ({inner}) ph_i")

    def level1(self, buckets):
        d = self.d
        return (f"SELECT ph_b, COUNT(*) AS ph_c, SUM(ph_r1) AS ph_s1, SUM(ph_r2) AS ph_s2 FROM "
                f"(SELECT {d.mod('ph_kh', buckets)} AS ph_b, ph_r1, ph_r2 FROM ({self.hashed()}) ph_t) ph_u "
                f"GROUP BY ph_b")

    def level2(self, buckets, blist):
        d = self.d
        return (f"SELECT ph_kh, COUNT(*) AS ph_c, SUM(ph_r1) AS ph_s1, SUM(ph_r2) AS ph_s2 "
                f"FROM ({self.hashed()}) ph_t WHERE {in_cond(d.mod('ph_kh', buckets), blist)} GROUP BY ph_kh")

    def fetch(self, cond=None):
        sel = [f"{self.kh} AS ph_kh"]
        sel += [f"{n} AS ph_n{i}" for i, n in enumerate(self.norms)]
        sel += [f"{c} AS ph_v{i}" for i, c in enumerate(self.cols)]
        base = f"SELECT {', '.join(sel)} FROM {self.side.src} s"
        if cond is None:
            return base
        return f"SELECT * FROM ({base}) ph_f WHERE {cond}"


# ---------------------------------------------------------------- compare

def _fp(rows):
    return {int(r[0]): (_int(r[1]), _int(r[2]), _int(r[3])) for r in rows}


def in_cond(expr, values):
    parts = []
    for ch in _chunks(values, CHUNK):
        parts.append(f"{expr} IN ({', '.join(str(int(v)) for v in ch)})")
    return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"


def _chunks(seq, n=CHUNK):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _cap(items, counts, limit):
    out, total = [], 0
    for it in items:
        c = counts(it)
        if out and total + c > limit:
            break
        out.append(it)
        total += c
    return out, total


class Result(dict):
    pass


def _both(opts, run_old, run_new):
    """Run the old and the new side's query at the same time (each on its own connection)."""
    if not opts.get("parallel", True):
        return run_old(), run_new()
    with _cf.ThreadPoolExecutor(max_workers=2) as ex:
        fo, fn = ex.submit(run_old), ex.submit(run_new)
        return fo.result(), fn.result()


def buckets_for(opts, rows):
    """Groups for the drill-down: about 2,000 rows a group on big tables, 16,384 at least."""
    b = opts.get("buckets", "auto")
    if b != "auto":
        return int(b)
    return max(16384, min(1_048_576, int(rows) // 2000))


def compare(cfg, dry_run=False):
    try:
        return _compare(cfg, dry_run)
    except Exception as e:
        # DuckDB guesses a CSV column's type from the first rows. If a later row doesn't fit, read the whole file to decide.
        sides = [s for s in ("old", "new") if cfg[s]["type"] == "file" and not cfg[s].get("_csv")]
        if not sides or "CSV" not in str(e) or "onver" not in str(e):
            raise
        return _compare(dict(cfg, **{s: dict(cfg[s], _csv=", sample_size = -1") for s in sides}), dry_run)


def _same_total(a, b, scale):
    if a is None or b is None:
        return a is None and b is None
    a, b = Decimal(str(a)), Decimal(str(b))
    if not (a.is_finite() and b.is_finite()):
        return str(a) == str(b)
    with localcontext() as c:
        c.prec = 80                        # a sum of long numbers has more digits than Python keeps by default
        return round(a, scale) == round(b, scale)


def _compare(cfg, dry_run=False):
    t0 = time.monotonic()
    opts = cfg["options"]
    scale, mask = int(opts["numeric_scale"]), bool(opts["mask"])
    log = []
    old, new = Side("old", cfg["old"], log), Side("new", cfg["new"], log)
    res = Result(tool="parityhawk", version=__version__, name=cfg["name"], pair_file=cfg.get("path"),
                 started=_dt.datetime.now().isoformat(timespec="seconds"),
                 old={"source": old.describe()}, new={"source": new.describe()},
                 key=cfg["key"], warnings=[], options={k: opts[k] for k in sorted(opts)})
    try:
        for s in (old, new):
            try:
                s.open()
            except Exception as e:
                raise CompareError(f"Could not connect to {s.label} ({s.describe()}): {e}")
            if s.d.preview:
                res["warnings"].append(
                    f"{s.d.name} support is in preview: written to spec, not yet tested on a live "
                    f"{s.d.name} server. Please report any SQL errors.")
            enc = s.d.encrypted(s.conn)
            res[s.label]["encrypted"] = enc
            if enc is False:
                msg = (f"The connection to {s.label} ({s.d.name}) is not encrypted, so data crosses the "
                       f"network in plain text. Turn on TLS: {_TLS_HINT.get(s.d.name, 'see the guide')}.")
                if opts.get("require_encryption"):
                    raise CompareError(msg + " (require_encryption is on, so ParityHawk stopped.)")
                res["warnings"].append(msg)
            elif enc is None and opts.get("require_encryption") and s.d.name in ("postgres", "oracle"):
                raise CompareError(f"Could not confirm that the connection to {s.label} is encrypted, "
                                   f"and require_encryption is on.")
            try:
                s.learn_columns()
            except Exception as e:
                raise CompareError(f"Could not read {s.label} ({s.describe()}): {e}")
        plan, issues = build_plan(cfg, old, new)
        res["schema"] = issues
        res["columns"] = [{"name": c.label, "new_name": c.new, "kind": c.kind, "key": c.is_key}
                          for c in plan]
        tp = int(opts["timestamp_precision"])
        salt = secrets.token_hex(16) if any(c.pii for c in plan) else ""
        if salt:
            old.redact = new.redact = salt
            cfg = dict(cfg, _pii_null=hashlib.sha256((salt + NULL_TOKEN).encode()).hexdigest())
            res["pii"] = [c.label for c in plan if c.pii]
        try:
            so, sn = Sql(old, plan, "old", scale, tp, salt), Sql(new, plan, "new", scale, tp, salt)
        except ValueError as e:
            raise CompareError(str(e))

        if dry_run:
            hide = (lambda q: q.replace(salt, "<salt>")) if salt else (lambda q: q)
            res["dry_run"] = {
                "old": [hide(so.totals(plan, "old", opts["check_duplicates"])), hide(so.level1(buckets_for(opts, 0)))],
                "new": [hide(sn.totals(plan, "new", opts["check_duplicates"])), hide(sn.level1(buckets_for(opts, 0)))],
            }
            res["seconds"] = round(time.monotonic() - t0, 2)
            res["queries"] = log
            return res

        # ---- Level 1: totals
        tot = {}
        ro, rn = _both(opts, lambda: old.run(so.totals(plan, "old", opts["check_duplicates"])),
                       lambda: new.run(sn.totals(plan, "new", opts["check_duplicates"])))
        for which, (names, rows) in (("old", ro), ("new", rn)):
            tot[which] = {n.lower(): v for n, v in zip(names, rows[0])}
        n_old, n_new = _int(tot["old"]["ph_n"]), _int(tot["new"]["ph_n"])
        res["old"]["rows"], res["new"]["rows"] = n_old, n_new
        if opts["check_duplicates"]:
            res["old"]["distinct_keys"] = _int(tot["old"]["ph_nk"])
            res["new"]["distinct_keys"] = _int(tot["new"]["ph_nk"])
        totals = [{"column": "(all)", "measure": "rows", "old": n_old, "new": n_new,
                   "equal": n_old == n_new}]
        for i, c in enumerate(plan):
            o, n = tot["old"].get(f"ph_c{i}"), tot["new"].get(f"ph_c{i}")
            totals.append({"column": c.label, "measure": "non-NULL values", "old": _int(o),
                           "new": _int(n), "equal": _int(o) == _int(n)})
            for m, label in (("s", "sum"), ("mi", "min"), ("ma", "max")):
                ko = f"ph_{m}{i}"
                if ko in tot["old"] and ko in tot["new"]:
                    vo, vn = tot["old"][ko], tot["new"][ko]
                    eq = _same_total(vo, vn, scale)
                    big = max((abs(v) for v in (vo, vn) if isinstance(v, float) and v == v), default=0)
                    if m != "s" and big >= 1e13 and any(s.cfg["type"] == "file" for s in (old, new)):
                        note = (f"Column {c.label} holds numbers with more digits than this file format keeps exactly, so a difference "
                                "in the last digits can go unseen. Use CSV or a Parquet DECIMAL column to compare them exactly.")
                        if note not in res["warnings"]:
                            res["warnings"].append(note)
                    if c.pii:
                        vo = vn = "(hidden: pii)"
                    totals.append({"column": c.label, "measure": label, "old": _jsonable(vo),
                                   "new": _jsonable(vn), "equal": eq})
        res["totals"] = totals
        for t in totals:
            if t["measure"] == "non-NULL values" and t["column"].lower() in [k.lower() for k in cfg["key"]]:
                for side in ("old", "new"):
                    rows_side = n_old if side == "old" else n_new
                    if t[side] < rows_side:
                        res["warnings"].append(
                            f"{rows_side - t[side]:,} row(s) in {side} have NULL in key column "
                            f"{t['column']}. These rows cannot be matched reliably.")

        # ---- Level 2: find differing rows
        sampled, method = False, "direct"
        base_old, base_new = [], []
        buckets = buckets_for(opts, max(n_old, n_new))
        estimate = None
        if max(n_old, n_new) <= int(opts["direct_limit"]):
            (_, rows_old), (_, rows_new) = _both(opts, lambda: old.run(so.fetch()), lambda: new.run(sn.fetch()))
            res["drill"] = {"method": "direct", "rows_fetched": len(rows_old) + len(rows_new)}
        else:
            method = "drill-down"
            (_, l1o), (_, l1n) = _both(opts, lambda: old.run(so.level1(buckets)), lambda: new.run(sn.level1(buckets)))
            fo, fn = _fp(l1o), _fp(l1n)
            diff_b = sorted(b for b in set(fo) | set(fn) if fo.get(b) != fn.get(b))
            size = lambda b: max(fo.get(b, (0,))[0], fn.get(b, (0,))[0])
            rows_in = sum(size(b) for b in diff_b)
            drill = {"method": "drill-down", "groups": buckets, "groups_different": len(diff_b),
                     "rows_in_different_groups": rows_in}
            rows_old, rows_new = [], []
            if diff_b:
                fetch_limit = int(opts["fetch_limit"])
                if rows_in <= fetch_limit:
                    targets = [("b", ch) for ch in _chunks(diff_b, BATCH)]
                elif rows_in <= int(opts["level2_limit"]):
                    ko, kn = {}, {}
                    for ch in _chunks(diff_b, BATCH):
                        (_, a), (_, b) = _both(opts, lambda: old.run(so.level2(buckets, ch)),
                                               lambda: new.run(sn.level2(buckets, ch)))
                        ko.update(_fp(a))
                        kn.update(_fp(b))
                    diff_k = sorted(k for k in set(ko) | set(kn) if ko.get(k) != kn.get(k))
                    ksize = lambda k: max(ko.get(k, (0,))[0], kn.get(k, (0,))[0])
                    drill["keys_different"] = len(diff_k)
                    chosen, _ = _cap(diff_k, ksize, fetch_limit)
                    sampled = len(chosen) < len(diff_k)
                    if sampled:  # every differing key group was found; only the explaining is sampled
                        estimate = ("keys", len(diff_k), sum(ksize(k) for k in diff_k))
                    targets = [("k", ch) for ch in _chunks(chosen, BATCH)]
                else:
                    chosen, covered = _cap(diff_b, size, fetch_limit)
                    sampled = True
                    estimate = ("rows", covered, rows_in)
                    targets = [("b", ch) for ch in _chunks(chosen, BATCH)]

                def fetch_side(s, sq, kind, ch):
                    expr = s.d.mod("ph_kh", buckets) if kind == "b" else "ph_kh"
                    return s.run(sq.fetch(in_cond(expr, ch)))[1]

                for kind, ch in targets:
                    a, b = _both(opts, lambda: fetch_side(old, so, kind, ch), lambda: fetch_side(new, sn, kind, ch))
                    rows_old.extend(a)
                    rows_new.extend(b)
            drill["rows_fetched"] = len(rows_old) + len(rows_new)
            drill["sampled"] = sampled
            res["drill"] = drill
            # Pro root-cause hints compare differing rows with ordinary rows: pull a small
            # sample of rows from groups that MATCH, so "ordinary" is not just the differing rows.
            from .plugins import pro
            if pro() is not None and diff_b:
                same = [b for b in sorted(set(fo) & set(fn)) if fo[b] == fn[b]]
                pick, _ = _cap(same, lambda b: fo[b][0], 2000)
                if pick:
                    base_old, base_new = _both(
                        opts, lambda: old.run(so.fetch(in_cond(old.d.mod("ph_kh", buckets), pick)))[1],
                        lambda: new.run(sn.fetch(in_cond(new.d.mod("ph_kh", buckets), pick)))[1])

        _diff(res, cfg, plan, issues, rows_old, rows_new, mask, sampled, (base_old, base_new))
        if estimate is not None:
            _add_estimate(res, estimate)
        res["method"] = method
    finally:
        old.close()
        new.close()
    res["seconds"] = round(time.monotonic() - t0, 2)
    res["queries"] = log
    return res


def _add_estimate(res, estimate):
    """When very many rows differ, say about how many in all, not only how many were explained."""
    d = res["differences"]
    found = d["rows_different"]
    how, a, b = estimate
    if how == "keys":
        est, basis = a, "one fingerprint per key, compared inside both databases"
    else:
        # share of differing rows in the groups pulled, applied to all rows in differing groups
        est = round(found / a * b) if a else found
        basis = f"the share of differing rows in {a:,} rows pulled, applied to {b:,} rows in groups that differ"
    est = max(est, found)
    d["rows_different_estimate"] = est
    d["estimate_basis"] = basis
    res["verdict_text"] = res["verdict_text"].replace(
        " Based on a sample of the differing rows (very many rows differ).",
        f" About {est:,} rows differ in all (estimate); the {found:,} explained here are a sample.")


def _approval(approvals, col, pattern):
    for a in approvals or []:
        if a.get("pattern") == pattern and str(a.get("column", "*")).lower() in ("*", col.lower()):
            return a
    return None


def _accepted(cfg, col, pattern):
    if pattern == "within_tolerance":
        return True
    acc = cfg["accept"]
    if isinstance(acc, list):
        return pattern in acc
    for k, v in acc.items():
        if k in ("*", "all") or str(k).lower() == col.lower():
            vals = [v] if isinstance(v, str) else (v or [])
            if pattern in vals:
                return True
    return False


def _diff(res, cfg, plan, issues, rows_old, rows_new, mask, sampled, base=([], [])):
    n = len(plan)
    key_idx = [i for i, c in enumerate(plan) if c.is_key]
    sample = int(cfg["options"]["sample"])
    pii_null = cfg.get("_pii_null")

    def isnull(i, v):
        return v == (pii_null if plan[i].pii else NULL_TOKEN)

    def index(rows):
        out = {}
        for r in rows:
            norms = r[1:1 + n]
            raws = r[1 + n:1 + 2 * n]
            k = "|".join(str(norms[i]) for i in key_idx)
            out.setdefault(k, []).append((norms, raws))
        return out

    io, inew = index(rows_old), index(rows_new)
    groups = {}

    def add(col, pattern, key, o, nv, detail="", nk=None, raw=None):
        g = groups.setdefault((col, pattern), {"rows": 0, "examples": [], "details": {}, "keys": [], "raw": []})
        g["rows"] += 1
        if nk is not None:
            g["keys"].append(nk)
        if raw is not None:
            g["raw"].append(raw)
        if detail:
            g["details"][detail] = g["details"].get(detail, 0) + 1
        if len(g["examples"]) < sample:
            g["examples"].append({"key": key, "old": o, "new": nv, "note": detail})

    def keyshow(raws):
        return ", ".join("(hidden: pii)" if plan[i].pii else show(raws[i], mask and isinstance(raws[i], str))
                         for i in key_idx)

    rows_diff = missing = extra = dups = nullk = 0
    for k in sorted(set(io) | set(inew), key=lambda x: (len(x), x)):
        a, b = io.get(k, []), inew.get(k, [])
        first = (a or b)[0]
        if any(isnull(i, first[0][i]) for i in key_idx):
            if sorted(tuple(r[0]) for r in a) != sorted(tuple(r[0]) for r in b):
                nullk += 1
                rows_diff += 1
                add("(row)", "null_key", keyshow(first[1]), f"{len(a)} row(s)", f"{len(b)} row(s)", nk=k)
            continue
        if len(a) > 1 or len(b) > 1:
            dups += 1
            rows_diff += 1
            raws = (a or b)[0][1]
            add("(row)", "duplicate_key", keyshow(raws), f"{len(a)} row(s)", f"{len(b)} row(s)", nk=k)
            continue
        if not b:
            missing += 1
            rows_diff += 1
            add("(row)", "missing_in_new", keyshow(a[0][1]), "present", "missing", nk=k)
            continue
        if not a:
            extra += 1
            rows_diff += 1
            add("(row)", "extra_in_new", keyshow(b[0][1]), "missing", "present", nk=k)
            continue
        (no, ro), (nn, rn) = a[0], b[0]
        changed = False
        for i, c in enumerate(plan):
            if no[i] != nn[i] and c.pii:
                changed = True
                o_null, n_null = isnull(i, no[i]), isnull(i, nn[i])
                pattern = "null_vs_value" if o_null != n_null else "pii_value"
                add(c.label, pattern, keyshow(ro), "NULL" if o_null else "(hidden)",
                    "NULL" if n_null else "(hidden)", nk=k)
            elif no[i] != nn[i]:
                changed = True
                vo = None if no[i] == NULL_TOKEN else ro[i]
                vn = None if nn[i] == NULL_TOKEN else rn[i]
                pattern, detail = classify(vo, vn, c.tol)
                add(c.label, pattern, keyshow(ro), show(vo, mask), show(vn, mask), detail, nk=k, raw=(vo, vn))
        if changed:
            rows_diff += 1

    for col in issues["missing_in_new"]:
        add(col, "column_missing", "(whole column)", "present", "missing")

    from .plugins import pro
    p = pro()
    approvals = []
    if p is not None and hasattr(p, "approvals"):
        try:
            approvals = p.approvals(cfg) or []
        except Exception as e:
            res["warnings"].append(f"Approvals could not be read: {e}")

    out, unexplained, open_items = [], False, False
    for (col, pattern), g in sorted(groups.items(), key=lambda x: -x[1]["rows"]):
        title, meaning, cause, explained = PATTERNS[pattern]
        acc = _accepted(cfg, col, pattern)
        appr = None if acc else _approval(approvals, col, pattern)
        if appr:
            acc = True
        if not acc:
            open_items = True
            if not explained:
                unexplained = True
        detail = ""
        if g["details"] and pattern in ("timezone_shift",):
            detail = max(g["details"], key=g["details"].get)
        item = {"column": col, "pattern": pattern, "title": title, "meaning": meaning,
                "cause": cause, "explained": explained, "accepted": acc, "rows": g["rows"],
                "detail": detail, "examples": g["examples"]}
        if appr:
            item["approval"] = {k: appr.get(k) for k in ("by", "at", "reason", "ticket")}
        out.append(item)

    res["differences"] = {"rows_different": rows_diff, "missing_in_new": missing,
                          "extra_in_new": extra, "duplicate_keys": dups, "null_keys": nullk}
    res["groups"] = out
    if issues["extra_in_new"]:
        res["warnings"].append("Columns only in new (not compared): " + ", ".join(issues["extra_in_new"]))
    if issues["skipped"]:
        res["warnings"].append("Not compared (JSON, array or binary columns): " + ", ".join(issues["skipped"]))
    res["warnings"] += issues.get("not_there", [])
    for kc in issues["kind_changes"]:
        res["warnings"].append(f"Column {kc['column']} changed kind: {kc['old']} in old, {kc['new']} in new.")
    if res.get("pii"):
        res["warnings"].append("PII columns compared by fingerprint only; their values never left the "
                               "database and are not in this report: " + ", ".join(res["pii"]))
    if mask:
        res["warnings"].append("Text values are masked in this report. Use --no-mask to show them.")

    if unexplained:
        v, txt = "MISMATCH", "Some differences have no known cause. Investigate before sign-off."
    elif open_items:
        v, txt = "EXPLAINED", "Differences found, and every one has a known cause. Review them, then accept them in pair.yml."
    else:
        accepted = sum(g["rows"] for g in out)
        v = "MATCH"
        txt = "Old and new give the same answers."
        if accepted:
            txt = f"Old and new give the same answers ({accepted} accepted difference(s))."
    left = issues["skipped"] + issues["extra_in_new"]
    compared = sum(1 for c in plan if not c.is_key)
    res["columns_compared"], res["columns_not_compared"] = compared, left
    if v == "MATCH" and res["old"]["rows"] == 0 and res["new"]["rows"] == 0 and not cfg["options"].get("allow_empty"):
        v, txt = "EXPLAINED", ("NOTHING COMPARED: both sides returned 0 rows. Check where: and the date in it. If empty tables are "
                               "right here, set allow_empty: true under options:.")
    elif v == "MATCH" and not compared and (left or cfg["exclude"]):
        v, txt = "EXPLAINED", "ONLY THE KEY WAS COMPARED: every other column was left out" + (f" ({', '.join(left)})." if left else ".")
    elif left:
        txt += f" This covers {compared} of {compared + len(left)} columns besides the key; not compared: {', '.join(left[:10])}."
    if sampled:
        txt += " Based on a sample of the differing rows (very many rows differ)."
    res["verdict"], res["verdict_text"] = v, txt

    if p is not None:
        try:
            res["hints"] = p.hints(res, plan, io, inew, groups, mask, index(base[0]), index(base[1]))
        except Exception as e:  # a Pro problem must never break the comparison
            res["warnings"].append(f"Pro root-cause hints failed: {e}")
