"""Read and check a pair file (pair.yml).

Passwords never live in the file: write ${MY_VAR} and ParityHawk reads the
value from the environment variable MY_VAR when it runs.
"""

import difflib
import math
import os
import re

import yaml

SOURCE_TYPES = ("file", "duckdb", "sqlite", "postgres", "snowflake", "oracle",
                "spark", "databricks", "bigquery", "redshift")

DEFAULT_OPTIONS = {
    "numeric_scale": 6,       # decimals compared for numbers
    "direct_limit": 100_000,  # below this many rows, compare row by row directly
    "buckets": "auto",        # groups used for big tables (drill-down); auto grows with the table
    "fetch_limit": 100_000,   # most rows pulled to this computer for explaining
    "level2_limit": 2_000_000,
    "sample": 20,             # examples kept per difference type
    "mask": True,             # hide text values in reports
    "check_duplicates": True,
    "timestamp_precision": 0,  # 0 = seconds, 3 = milliseconds, 6 = microseconds
    "require_encryption": False,  # stop if a network connection is not encrypted (TLS)
    "allow_empty": False,     # True: two empty tables count as a match
    "parallel": True,         # run old and new queries at the same time
}

ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(Exception):
    pass


TOP = ("name", "old", "new", "key", "columns", "exclude", "pii", "map", "tolerance", "accept", "options", "owner")
SIDE = ("type", "path", "table", "query", "where", "connect", "format", "region")


def _known(names, allowed, what):
    """A typing mistake must not pass as if the setting worked."""
    for n in names:
        if n not in allowed:
            near = difflib.get_close_matches(str(n), allowed, 1)
            raise ConfigError(f"Unknown {what} '{n}'." + (f" Did you mean {near[0]}?" if near else f" Known: {', '.join(allowed)}."))


def _expand(value, path):
    if isinstance(value, str):
        def sub(m):
            name = m.group(1)
            if name not in os.environ:
                raise ConfigError(
                    f"{path}: environment variable {name} is not set. "
                    f"Set it before running, e.g.  set {name}=...  (Windows) "
                    f"or  export {name}=...  (Mac/Linux)."
                )
            return os.environ[name]
        return ENV.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v, f"{path}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, f"{path}[{i}]") for i, v in enumerate(value)]
    return value


def _check_side(side, cfg, base):
    if not isinstance(cfg, dict):
        raise ConfigError(f"'{side}' must be a section with type, table/query/path.")
    t = str(cfg.get("type", "")).lower()
    if t not in SOURCE_TYPES:
        raise ConfigError(f"{side}.type must be one of: {', '.join(SOURCE_TYPES)} (got '{t}').")
    cfg["type"] = t
    _known(cfg, SIDE, f"setting under {side}:")
    if t in ("file", "duckdb", "sqlite"):
        if not cfg.get("path"):
            raise ConfigError(f"{side}.path is needed for type '{t}'.")
        p = str(cfg["path"])
        if not os.path.isabs(p) and not re.match(r"^[a-z][a-z0-9+.-]*://", p, re.I):
            p = os.path.join(base, p)
        cfg["path"] = p
    if t == "spark" and cfg.get("path"):
        if cfg.get("table") or cfg.get("query"):
            raise ConfigError(f"{side}: give 'path' (with format:) or 'table'/'query', not both.")
    elif t != "file" and not (cfg.get("table") or cfg.get("query")):
        raise ConfigError(f"{side}: give either 'table' or 'query'.")
    if cfg.get("table") and cfg.get("query"):
        raise ConfigError(f"{side}: give 'table' or 'query', not both.")
    q = cfg.get("query")
    if q and not re.match(r"^\s*(select|with)\b", str(q), re.I):
        raise ConfigError(f"{side}.query must be a SELECT (ParityHawk only reads data).")
    if t in ("postgres", "snowflake", "oracle", "databricks", "redshift") and not isinstance(cfg.get("connect"), dict):
        raise ConfigError(f"{side}.connect is needed for type '{t}' (host/user/... settings).")
    return cfg


def _names(value, what):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return value
    raise ConfigError(f"'{what}' must be a column name or a list of names.")


def load(path, overrides=None):
    if not os.path.exists(path):
        raise ConfigError(f"File not found: {path}")
    with open(path, encoding="utf-8") as f:
        try:
            raw = yaml.safe_load(f) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f"{path} is not valid YAML: {e}")
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must contain settings like old:, new:, key:")
    _known(raw, TOP, "setting")
    raw = _expand(raw, os.path.basename(path))
    base = os.path.dirname(os.path.abspath(path))
    for side in ("old", "new"):
        if side not in raw:
            raise ConfigError(f"Missing '{side}:' section in {path}.")
    cfg = {
        "path": os.path.abspath(path),
        "name": str(raw.get("name") or os.path.splitext(os.path.basename(path))[0]),
        "old": _check_side("old", dict(raw["old"]), base),
        "new": _check_side("new", dict(raw["new"]), base),
        "key": _names(raw.get("key"), "key"),
        "columns": _names(raw.get("columns"), "columns"),
        "exclude": _names(raw.get("exclude"), "exclude"),
        "pii": _names(raw.get("pii"), "pii"),
        "map": raw.get("map") or {},
        "tolerance": raw.get("tolerance") or {},
        "accept": raw.get("accept") or [],
        "options": dict(DEFAULT_OPTIONS),
        "owner": str(raw.get("owner") or "").strip(),
    }
    if not cfg["key"]:
        raise ConfigError("'key' is needed: the column(s) that identify a row, e.g.  key: order_id")
    if not isinstance(cfg["map"], dict):
        raise ConfigError("'map' must be old_name: new_name pairs.")
    if not isinstance(cfg["tolerance"], dict):
        raise ConfigError("'tolerance' must be column: number pairs, e.g.  amount: 0.01")
    for col, tol in cfg["tolerance"].items():
        try:
            ok = not isinstance(tol, bool) and math.isfinite(float(tol)) and float(tol) >= 0
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ConfigError(f"tolerance for {col} must be a number of 0 or more.")
    acc = cfg["accept"]
    if not isinstance(acc, (list, dict)):
        raise ConfigError("'accept' must be a list of pattern names, or column: [patterns].")
    from .explain import PATTERNS
    for v in ([acc] if isinstance(acc, list) else acc.values()):
        _known([v] if isinstance(v, str) else v or [], list(PATTERNS), "pattern name under accept:")
    opts = raw.get("options") or {}
    unknown = set(opts) - set(DEFAULT_OPTIONS)
    if unknown:
        raise ConfigError(f"Unknown option(s): {', '.join(sorted(unknown))}")
    cfg["options"].update(opts)
    if overrides:
        cfg["options"].update({k: v for k, v in overrides.items() if v is not None})
    b = cfg["options"]["buckets"]
    if not (b == "auto" or (isinstance(b, int) and not isinstance(b, bool) and b > 0)):
        raise ConfigError("options.buckets must be auto or a whole number above 0.")
    if cfg["options"]["timestamp_precision"] not in (0, 3, 6):
        raise ConfigError("options.timestamp_precision must be 0, 3 or 6.")
    return cfg
