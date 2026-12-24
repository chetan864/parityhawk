"""`parityhawk api`: run table comparisons from your scheduler or migration tool, over an HTTP API you run yourself.

Callers can only name a pair file in the folder you choose, or send rows. They can't send a database address or SQL."""

import json
import os
import tempfile

from . import __version__
from .apihost import ApiError, Route, add_arguments, need, rows, serve
from .config import ConfigError, load
from .dialects import MissingDriver
from .engine import CompareError, compare
from .explain import PATTERNS

END = (".yml", ".yaml")


def _pairs(folder):
    if not folder:
        return {}
    return {os.path.splitext(f)[0]: os.path.join(folder, f) for f in sorted(os.listdir(folder))
            if f.endswith(END) and not f.endswith((".approvals.yml", ".approvals.yaml"))}


def _result(cfg):
    res = compare(cfg)
    out = {k: v for k, v in res.items() if k not in ("queries", "pair_file")}      # no SQL and no server folders
    return json.loads(json.dumps(out, default=str))


def compare_rows(body, q):
    old, new = rows(body, "old", 50000), rows(body, "new", 50000)
    raw = {"name": str(body.get("name") or "api"), "key": need(body, "key", (str, list), "the column or columns that identify a row")}
    for k in ("exclude", "tolerance", "map", "accept"):
        if body.get(k):
            raw[k] = body[k]
    with tempfile.TemporaryDirectory(prefix="parityhawk-api-") as d:
        for side, data in (("old", old), ("new", new)):
            with open(os.path.join(d, side + ".jsonl"), "w", encoding="utf-8") as f:
                f.writelines(json.dumps(r) + "\n" for r in data)
            raw[side] = {"type": "file", "path": side + ".jsonl"}
        path = os.path.join(d, "pair.yml")
        if "${" in json.dumps({k: v for k, v in raw.items() if k not in ("old", "new")}):
            raise ApiError(400, "environment variables aren't allowed here")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)                       # JSON is valid YAML
        try:
            out = _result(load(path))
        except (ConfigError, CompareError, MissingDriver) as e:         # the server's own folder means nothing to the caller
            raise ApiError(400, str(e).replace(d + os.sep, "").replace("old (file: old.jsonl)", "old").replace("new (file: new.jsonl)", "new")) from None
    for side in ("old", "new"):                     # the temporary file's address means nothing to the caller
        if isinstance(out.get(side), dict):
            out[side] = {k: v for k, v in out[side].items() if os.path.basename(d) not in json.dumps(v)}
    return out


def routes(folder=None):
    def pairs(body, q):
        return {"pairs": list(_pairs(folder))}

    def run(body, q):
        name = need(body, "pair", str, "a name from GET /v1/pairs")
        path = _pairs(folder).get(name)
        if path is None:
            raise ApiError(404, "no pair called %r. GET /v1/pairs lists them" % name)
        return _result(load(path))

    def patterns(body, q):
        return {"patterns": [{"id": k, "title": t, "meaning": m, "usual_cause": c, "explained": bool(x)}
                             for k, (t, m, c, x) in PATTERNS.items()]}

    return [
        Route("POST", "/v1/compare-rows", "Compare two small sets of rows you send", compare_rows,
              {"key": "id", "old": [{"id": 1, "amount": 10.00}, {"id": 2, "amount": 5.55}], "new": [{"id": 1, "amount": 10.00}, {"id": 2, "amount": 5.56}]}),
        Route("GET", "/v1/pairs", "The pair files the owner put in the --pairs folder", pairs),
        Route("POST", "/v1/compare", "Run one of those pair files and get the verdict", run, {"pair": "sales_fact"}),
        Route("GET", "/v1/patterns", "Every difference ParityHawk can explain", patterns),
    ]


def _run(a):
    if a.pairs and not os.path.isdir(a.pairs):
        raise ConfigError("--pairs must be an existing folder, got %s" % a.pairs)
    return serve("parityhawk", __version__, routes(a.pairs), a, (ConfigError, CompareError, MissingDriver))


def setup(sub):
    p = sub.add_parser("api", help="run an HTTP API on this computer, so your own systems can use ParityHawk")
    p.add_argument("--pairs", metavar="FOLDER", help="folder of pair files that callers may run by name")
    add_arguments(p, 8703)
    p.set_defaults(func=_run)
