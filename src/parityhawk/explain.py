"""Turn a raw difference into a plain-English reason.

Each pattern has: a short title, what it looks like, the usual cause, and
whether it counts as *explained* (a known, usually harmless cause) or not.
Explained differences still need a person to accept them (see `accept:`).
"""

import datetime as _dt
import unicodedata
from decimal import Decimal, InvalidOperation

# name: (title, what you see, likely cause, explained?)
PATTERNS = {
    "within_tolerance": ("Within tolerance", "numbers differ by less than the tolerance you set",
                         "You told ParityHawk this much difference is OK.", True),
    "rounding": ("Rounding", "numbers differ by at most 0.01",
                 "The old and new systems round at different steps (for example per line vs on the total).", True),
    "float_drift": ("Floating-point drift", "numbers differ by a tiny fraction (less than 0.00001)",
                    "One side stores FLOAT/DOUBLE, the other DECIMAL, or the two databases round a "
                    "value that sits exactly half-way at the last compared decimal differently.", True),
    "padding": ("CHAR padding", "text differs only by trailing spaces",
                "The old column is CHAR(n), which pads with spaces; the new one is VARCHAR.", True),
    "whitespace": ("Extra spaces", "text differs only by spaces at the start or end",
                   "One side trims text and the other does not.", True),
    "unicode_form": ("Unicode form", "same text, but letters like é are stored differently (one character vs two)",
                     "Different systems or input tools encode accented letters differently (NFC vs NFD).", True),
    "case": ("Upper/lower case", "same text, different upper/lower case",
             "One side changes case (common in legacy ETL).", True),
    "null_vs_empty": ("NULL vs empty text", "one side is NULL, the other is an empty string",
                      "Oracle stores '' as NULL; most new platforms keep it as ''.", True),
    "number_format": ("Number written differently", "same number written differently, e.g. '007' vs '7'",
                      "Leading zeros or decimal places were lost when a column changed type.", True),
    "type_change": ("Data type change", "same value, but stored as text on one side and a number on the other",
                    "The column type changed during migration.", True),
    "timezone_shift": ("Time-zone shift", "timestamps differ by an exact number of hours",
                       "One side stores local time, the other UTC.", True),
    "date_truncated": ("Date cut-off", "same day, but one side lost the time of day",
                       "A TIMESTAMP became a DATE, or the time was cut off.", True),
    "null_vs_value": ("Missing value", "one side is NULL, the other has a value",
                      "A join, default value or mapping differs. Investigate.", False),
    "pii_value": ("Hidden value differs (PII)",
                  "values differ; they are not shown because the column is marked pii",
                  "Look up these rows inside the database, with access approved for this data.", False),
    "value": ("Different value", "values differ and no known pattern fits",
              "A logic difference. Investigate this one.", False),
    "missing_in_new": ("Row missing in new", "the row exists in old but not in new",
                       "A filter or join in the new pipeline drops these rows.", False),
    "extra_in_new": ("Extra row in new", "the row exists in new but not in old",
                     "The new pipeline adds rows (filter or join differs).", False),
    "duplicate_key": ("Duplicate key", "the same key appears more than once on one side",
                      "A join fans out rows, or de-duplication differs.", False),
    "null_key": ("NULL in key", "a key column is NULL, so the row cannot be matched reliably",
                 "Bad source rows, or the chosen key is not really the key.", False),
    "column_missing": ("Column missing in new", "a column in old has no match in new",
                       "Renamed or dropped. Use map: old_name: new_name if renamed.", False),
}


def _is_num(v):
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)


def _dec(v):
    try:
        return Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None


def _as_dt(v):
    if isinstance(v, _dt.datetime):
        if v.tzinfo is not None:
            v = v.astimezone(_dt.timezone.utc)
        return v.replace(tzinfo=None), True
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day), False
    if isinstance(v, str):
        s = v.strip()
        if len(s) < 8 or not s[:4].isdigit():
            return None, False
        try:
            d = _dt.datetime.fromisoformat(s.replace("T", " "))
            return d.replace(tzinfo=None), len(s) > 10
        except ValueError:
            return None, False
    return None, False


def _fmt_hours(sec):
    sign = "+" if sec > 0 else "-"
    sec = abs(int(sec))
    h, m = divmod(sec // 60, 60)
    return f"{sign}{h}:{m:02d}" if m else f"{sign}{h}h"


def classify(old, new, tolerance=None):
    """Return (pattern, detail) for two values that ParityHawk found different."""
    if old is None and new is None:
        return "value", ""
    if old is None or new is None:
        other = new if old is None else old
        if isinstance(other, str) and other.strip() == "":
            return "null_vs_empty", ""
        return "null_vs_value", ""

    # numbers
    if _is_num(old) and _is_num(new):
        a, b = _dec(old), _dec(new)
        if a is None or b is None or not (a.is_finite() and b.is_finite()):
            return "value", ""
        d = abs(a - b)
        if tolerance is not None and d <= Decimal(str(tolerance)):
            return "within_tolerance", f"diff {d.normalize():f}"
        if d < Decimal("0.00001"):
            return "float_drift", f"diff {d:.2E}"
        if d <= Decimal("0.01"):
            return "rounding", f"diff {d.normalize():f}"
        return "value", f"diff {d.normalize():f}"

    # number on one side, text on the other
    if _is_num(old) != _is_num(new) and (isinstance(old, str) or isinstance(new, str)):
        txt = old if isinstance(old, str) else new
        num = new if isinstance(old, str) else old
        dt = _dec(txt)
        if dt is not None and dt == _dec(num):
            return ("number_format" if str(txt).strip() != str(num) else "type_change"), ""
        return "value", ""

    # dates and timestamps (real types or ISO text)
    da, ta = _as_dt(old)
    db, tb = _as_dt(new)
    if da is not None and db is not None:
        if da.date() == db.date() and da != db and (da.time() == _dt.time() or db.time() == _dt.time()):
            return "date_truncated", ""
        sec = (db - da).total_seconds()
        if sec and sec % 1800 == 0 and abs(sec) <= 14 * 3600:
            return "timezone_shift", f"new is {_fmt_hours(sec)} vs old"
        if da == db:
            return "type_change", ""
        return "value", ""

    if isinstance(old, str) and isinstance(new, str):
        if old.rstrip() == new.rstrip():
            return "padding", ""
        if old.strip() == new.strip():
            return "whitespace", ""
        if unicodedata.normalize("NFC", old) == unicodedata.normalize("NFC", new):
            return "unicode_form", ""
        if old.strip().lower() == new.strip().lower():
            return "case", ""
        a, b = _dec(old), _dec(new)
        if a is not None and b is not None and a == b:
            return "number_format", ""
        return "value", ""

    if str(old) == str(new):
        return "type_change", ""
    return "value", ""


def is_explained(pattern):
    return PATTERNS.get(pattern, ("", "", "", False))[3]
