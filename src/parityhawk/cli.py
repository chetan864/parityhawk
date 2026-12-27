"""Command line:  parityhawk compare pair.yml   (see  parityhawk --help)"""

import argparse
import glob
import html
import json
import os
import sys

from . import __version__
from . import feedback
from .config import ConfigError, load
from .dialects import MissingDriver
from .engine import CompareError, compare
from .explain import PATTERNS
from . import notify, plugins
from .report import EXIT, private_dir, private_open, text_summary, write

TEMPLATE = """\
# ParityHawk pair file: what to compare.
# Passwords: write ${ENV_VAR}, never the password itself.
name: sales_fact

old:                      # the legacy side
  type: oracle            # file | duckdb | sqlite | postgres | snowflake | oracle | spark | databricks | bigquery | redshift
  connect:
    user: ${ORACLE_USER}
    password: ${ORACLE_PASSWORD}
    dsn: legacy-host:1521/ORCL
  table: SALES.SALES_FACT
  where: business_date = DATE '2026-12-01'

new:                      # the migrated side
  type: snowflake
  connect:
    account: ${SNOWFLAKE_ACCOUNT}
    user: ${SNOWFLAKE_USER}
    password: ${SNOWFLAKE_PASSWORD}
    warehouse: COMPUTE_WH
    database: ANALYTICS
    schema: MARTS
  table: FCT_SALES
  where: business_date = '2026-12-01'

key: order_id             # column(s) that identify one row; a list for several

# Optional:
# columns: [order_id, amount, region]   # compare only these (default: all)
# exclude: [load_ts, etl_batch_id]      # skip these
# pii: [ssn, pan_no, email]             # fingerprint only: values never leave the database
# map:                                  # renamed columns, old: new
#   cust_nm: customer_name
# tolerance:                            # numbers allowed to differ this much
#   amount: 0.01
# accept: [padding, rounding]           # reviewed patterns to accept
# options:
#   sample: 20                          # examples kept per difference type
#   mask: true                          # hide text values in reports
#   require_encryption: true            # stop if a database connection is not TLS-encrypted
"""


def _out_dir(args, cfg_path):
    if args.out:
        return args.out
    base = os.path.dirname(os.path.abspath(cfg_path))
    return os.path.join(base, "parityhawk-report")


def cmd_compare(args):
    over = {"sample": args.sample}
    if args.no_mask:
        over["mask"] = False
    cfg = load(args.pair, over)
    res = compare(cfg, dry_run=args.dry_run)
    print(text_summary(res))
    if args.dry_run:
        return 0
    hp, jp = write(res, _out_dir(args, args.pair))
    print(f"\nReport: {hp}\nJSON:   {jp}")
    _record(res, hp)
    if args.show_sql:
        for side, q in res["queries"]:
            print(f"\n-- {side}\n{q}")
    _maybe_notify(args, res["verdict"], notify.for_result(res))
    return EXIT[res["verdict"]]


def _maybe_notify(args, verdict, payload):
    url = notify.url_from(getattr(args, "notify", None))
    if not url or not notify.should_send(verdict, getattr(args, "notify_on", "problems")):
        return
    err = notify.send(url, payload)
    print("Alert sent." if err is None else f"Note: alert could not be sent ({err}).")


def _record(res, report_path):
    p = plugins.pro()
    if p is None:
        return
    try:
        p.record(res, report_path)
    except Exception as e:
        print(f"Note: Pro history could not be saved ({e}).")


def _say(e):
    if isinstance(e, (ConfigError, CompareError, MissingDriver)):
        return str(e)
    return f"{e.strerror}: {e.filename}" if isinstance(e, OSError) and e.filename and e.strerror else f"{type(e).__name__}: {e}"


RANK = {"MATCH": 0, "EXPLAINED": 1, "MISMATCH": 2, "ERROR": 3}


def cmd_run_all(args):
    files = sorted(f for f in glob.glob(os.path.join(args.folder, "*.yml")) + glob.glob(os.path.join(args.folder, "*.yaml"))
                   if not f.endswith((".approvals.yml", ".approvals.yaml")))
    if not files:
        print(f"No .yml files in {args.folder}")
        return 3
    out = args.out or os.path.join(os.path.abspath(args.folder), "parityhawk-reports")
    rows, worst = [], "MATCH"
    over = {"mask": False} if args.no_mask else None
    for f in files:
        stem = os.path.splitext(os.path.basename(f))[0]
        print(f"--- {stem}")
        owner = ""
        try:
            cfg = load(f, over)
            owner = cfg.get("owner", "")
            res = compare(cfg)
            hp, _ = write(res, os.path.join(out, stem))
            _record(res, hp)
            v = res["verdict"]
            row = {"pair": stem, "verdict": v, "old_rows": res["old"].get("rows"),
                   "new_rows": res["new"].get("rows"),
                   "rows_different": res["differences"]["rows_different"],
                   "seconds": res["seconds"], "report": f"{stem}/report.html"}
            print(f"    {v}  ({row['rows_different']:,} rows differ, {res['seconds']}s)")
        except Exception as e:  # noqa: BLE001  one odd table must not stop the others
            v = "ERROR"
            row = {"pair": stem, "verdict": v, "error": _say(e)}
            print(f"    ERROR  {row['error']}")
        if owner:
            row["owner"] = owner
        rows.append(row)
        if RANK[v] > RANK[worst]:
            worst = v
    counts = {k: sum(1 for r in rows if r["verdict"] == k) for k in RANK}
    private_dir(out)
    from . import progress
    snap = progress.snapshot(rows)
    change = progress.compare_runs(snap, progress.last(out))
    nxt = progress.fix_next(rows)
    progress.save(out, snap)
    with private_open(os.path.join(out, "summary.json")) as fh:
        json.dump({"tool": "parityhawk", "counts": counts, "pairs": rows,
                   "progress": dict(snap, **change, fix_next=[r["pair"] for r in nxt])}, fh, indent=2)
    with private_open(os.path.join(out, "summary.html")) as fh:
        fh.write(_summary_html(rows, counts))
    print(f"\n{len(rows)} pairs:  ✅ {counts['MATCH']} match   🟡 {counts['EXPLAINED']} explained   "
          f"❌ {counts['MISMATCH']} mismatch   ⚠ {counts['ERROR']} error")
    for ln in progress.lines(snap, change, nxt):
        print(ln)
    print(f"Summary: {os.path.join(out, 'summary.html')}")
    lines = [f"ParityHawk run-all: {len(rows)} pairs",
             f"match {counts['MATCH']}, explained {counts['EXPLAINED']}, "
             f"mismatch {counts['MISMATCH']}, error {counts['ERROR']}"]
    lines += [f"• {r['pair']}: {r['verdict']}" for r in rows if r["verdict"] != "MATCH"][:20]
    lines += progress.lines(snap, change, [])[:2]
    _maybe_notify(args, worst, notify.message(lines))
    return 3 if worst == "ERROR" else EXIT[worst]


def _summary_html(rows, counts):
    e = lambda x: html.escape(str(x))
    icon = {"MATCH": "✅", "EXPLAINED": "🟡", "MISMATCH": "❌", "ERROR": "⚠"}
    trs = []
    for r in rows:
        link = f"<a href='{e(r['report'])}'>report</a>" if r.get("report") else e(r.get("error", ""))
        trs.append(f"<tr><td>{e(r['pair'])}</td><td>{icon[r['verdict']]} {e(r['verdict'])}</td>"
                   f"<td>{e(r.get('rows_different', ''))}</td><td>{link}</td></tr>")
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><title>ParityHawk summary</title>"
            "<style>body{font:15px system-ui,sans-serif;margin:24px;color:#102236}table{border-collapse:collapse}"
            "td,th{border:1px solid #d3dce5;padding:6px 10px;text-align:left}</style></head><body>"
            f"<h1>ParityHawk summary</h1><p>{len(rows)} pairs: {counts['MATCH']} match, {counts['EXPLAINED']} "
            f"explained, {counts['MISMATCH']} mismatch, {counts['ERROR']} error.</p>"
            "<table><tr><th>Pair</th><th>Verdict</th><th>Rows with differences</th><th>Details</th></tr>"
            + "".join(trs) + "</table></body></html>")


def cmd_purge(args):
    from . import retention
    try:
        return retention.run(args.folder, args.older_than, args.yes)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 3


def cmd_init(args):
    path = args.file
    if os.path.exists(path) and not args.force:
        print(f"{path} already exists. Use --force to overwrite.")
        return 3
    with open(path, "w", encoding="utf-8") as f:
        f.write(TEMPLATE)
    print(f"Wrote {path}. Edit it, then run:  parityhawk compare {path}")
    return 0


def cmd_demo(args):
    from .demo import build
    folder = os.path.abspath(args.folder)
    print(f"Building demo tables in {folder} ({args.rows:,} rows) ...")
    pair = build(folder, args.rows)
    print(f"Running:  parityhawk compare {pair}\n")
    ns = argparse.Namespace(pair=pair, out=None, sample=None, no_mask=args.no_mask,
                            dry_run=False, show_sql=False, notify=None, notify_on="problems")
    code = cmd_compare(ns)
    print("\nTry next: open the report, then edit pair.yml in that folder "
          "(uncomment accept:) and run the compare again.")
    return code


def cmd_patterns(args):
    for name, (title, meaning, cause, explained) in PATTERNS.items():
        kind = "explained" if explained else "investigate"
        print(f"{name:<17} {title} [{kind}]\n{'':<17} {meaning}. Usual cause: {cause}\n")
    return 0


def _notify_args(p):
    p.add_argument("--notify", metavar="URL",
                   help=f"send an alert (verdict and counts only, no data) to a Slack/Teams webhook; "
                        f"or set {notify.ENV}")
    p.add_argument("--notify-on", choices=["problems", "mismatch", "always"], default="problems",
                   help="when to alert (default: problems = EXPLAINED or MISMATCH)")


def build_parser():
    p = argparse.ArgumentParser(
        prog="parityhawk",
        description="Prove a migrated table gives the same answers as the old one.")
    p.add_argument("--version", action="version", version=f"parityhawk {__version__}")
    sub = p.add_subparsers(dest="cmd")

    c = sub.add_parser("compare", help="compare old and new as described in a pair file")
    c.add_argument("pair", help="pair file, e.g. pair.yml")
    c.add_argument("--out", help="folder for report.html and result.json")
    c.add_argument("--no-mask", action="store_true", help="show text values in reports")
    c.add_argument("--sample", type=int, help="examples kept per difference type")
    c.add_argument("--dry-run", action="store_true",
                   help="read column names only and print the queries; run nothing heavy")
    c.add_argument("--show-sql", action="store_true", help="print every query that was run")
    _notify_args(c)
    c.set_defaults(func=cmd_compare)

    ra = sub.add_parser("run-all", help="compare every pair file in a folder and write a summary")
    ra.add_argument("folder", help="folder with .yml pair files")
    ra.add_argument("--out", help="folder for reports (default: <folder>/parityhawk-reports)")
    ra.add_argument("--no-mask", action="store_true", help="show text values in reports")
    _notify_args(ra)
    ra.set_defaults(func=cmd_run_all)

    pg = sub.add_parser("purge", help="delete old report folders (lists them unless you add --yes)")
    pg.add_argument("folder", help="folder that holds ParityHawk reports, e.g. /opt/parity/reports")
    pg.add_argument("--older-than", type=float, metavar="DAYS",
                    help="reports older than this many days (default: $PARITYHAWK_RETENTION_DAYS)")
    pg.add_argument("--yes", action="store_true", help="really delete (without it, nothing is deleted)")
    pg.set_defaults(func=cmd_purge)

    i = sub.add_parser("init", help="write a starter pair.yml")
    i.add_argument("file", nargs="?", default="pair.yml")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)

    d = sub.add_parser("demo", help="build example tables with every difference type and compare them")
    d.add_argument("folder", nargs="?", default="parityhawk-demo")
    d.add_argument("--rows", type=int, default=2000)
    d.add_argument("--no-mask", action="store_true")
    d.set_defaults(func=cmd_demo)

    from .server import setup as api_setup
    api_setup(sub)
    pt = sub.add_parser("patterns", help="list the differences ParityHawk can explain")
    pt.set_defaults(func=cmd_patterns)

    mod = plugins.installed()
    if mod is not None:
        mod.add_commands(sub)
    else:
        for name, what in PRO_COMMANDS.items():
            s = sub.add_parser(name, help=f"(Pro) {what}")
            s.add_argument("rest", nargs="*")
            s.set_defaults(func=_pro_only)
    return p


PRO_COMMANDS = {
    "dashboard": "offline progress dashboard with an Ask box",
    "progress": "how many tables are proven",
    "history": "past results of a table",
    "ask": "ask a question about your runs, e.g. \"which tables are still open?\"",
    "license": "activate a ParityHawk Pro licence key",
}


def _pro_only(args):
    print("This is a ParityHawk Pro feature (dashboard, progress, history, Ask box and "
          "root-cause hints).\nSee https://chetan864.github.io/parityhawk/#plans")
    return 3


def _main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except Exception as e:  # noqa: BLE001  3 = could not compare. A script must never read this as MISMATCH (1)
        if os.environ.get("PARITYHAWK_DEBUG"):
            raise
        print(f"Error: {_say(e)}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 3


def main(argv=None):
    code = _main(argv)
    feedback.after_run(argv, code)   # one feedback line for a person at a terminal; sends nothing
    return code
