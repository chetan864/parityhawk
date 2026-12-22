"""Outputs: screen summary, report.html (offline, no scripts) and result.json."""

import html
import json
import os

ICON = {"MATCH": "✅", "EXPLAINED": "🟡", "MISMATCH": "❌"}
EXIT = {"MATCH": 0, "MISMATCH": 1, "EXPLAINED": 2}


def _n(v):
    return f"{v:,}" if isinstance(v, int) else str(v)


def _rows(n):
    return f"{_n(n)} row" + ("" if n == 1 else "s")


def text_summary(res):
    out = []
    out.append(f"ParityHawk {res['version']}  ·  {res['name']}")
    out.append(f"  old  {res['old']['source']}")
    out.append(f"  new  {res['new']['source']}")
    if "dry_run" in res:
        out.append("")
        out.append("DRY RUN: nothing heavy was run. These are the queries ParityHawk would run:")
        for side in ("old", "new"):
            for q in res["dry_run"][side]:
                out.append(f"\n-- {side}\n{q}")
        return "\n".join(out)
    o, n = res["old"].get("rows", 0), res["new"].get("rows", 0)
    out.append("")
    out.append(f"Rows: {_n(o)} vs {_n(n)}  {'✅' if o == n else '❌'}")
    bad = [t for t in res.get("totals", []) if not t["equal"] and t["measure"] != "rows"]
    if bad:
        out.append("Totals that differ:")
        for t in bad[:10]:
            out.append(f"  • {t['column']} {t['measure']}: {t['old']} vs {t['new']}")
    d = res["differences"]
    if d.get("rows_different_estimate") is not None:
        out.append(f"Rows with differences: about {_n(d['rows_different_estimate'])} in all (estimate); "
                   f"{_n(d['rows_different'])} explained below")
    else:
        out.append(f"Rows with differences: {_n(d['rows_different'])}")
    for g in res["groups"]:
        flag = "accepted" if g["accepted"] else ("explained" if g["explained"] else "INVESTIGATE")
        if g.get("approval"):
            flag = f"approved by {g['approval'].get('by')}"
        col = "" if g["column"] == "(row)" else f"{g['column']}: "
        extra = f" ({g['detail']})" if g["detail"] else ""
        out.append(f"  • {_rows(g['rows'])}  {col}{g['title']}{extra}  [{flag}]")
        if g["examples"]:
            e = g["examples"][0]
            out.append(f"      e.g. key {e['key']}: old {e['old']}  →  new {e['new']}")
        if not g["accepted"]:
            out.append(f"      why: {g['cause']}")
    if res.get("hints"):
        out.append("Root-cause hints (Pro):")
        for h in res["hints"]:
            out.append(f"  ➜ {h['text']}")
    for w in res.get("warnings", []):
        out.append(f"Note: {w}")
    out.append("")
    out.append(f"Verdict: {ICON[res['verdict']]} {res['verdict']}  {res['verdict_text']}")
    out.append(f"({res['seconds']}s, method: {res.get('method', '')})")
    return "\n".join(out)


CSS = """
:root{--ink:#1d2a33;--muted:#5b6b76;--line:#d9e1e6;--ok:#1f7a4d;--warn:#946200;--bad:#b3261e;--bg:#f6f8f9}
*{box-sizing:border-box}body{margin:0;font:15px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg)}
main{max-width:980px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px}
.meta{color:var(--muted);font-size:13px;word-break:break-word}
.verdict{border-radius:10px;padding:16px 18px;margin:18px 0;border:2px solid}
.verdict b{font-size:20px;display:block}
.MATCH{border-color:var(--ok);background:#eaf6ef}.EXPLAINED{border-color:var(--warn);background:#fff6df}.MISMATCH{border-color:var(--bad);background:#fdecea}
.kpis{display:flex;flex-wrap:wrap;gap:10px}.kpi{background:#fff;border:1px solid var(--line);border-radius:8px;padding:10px 14px;min-width:150px}
.kpi span{display:block;color:var(--muted);font-size:12px}.kpi strong{font-size:19px}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid var(--line);font-size:13.5px}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#eef2f4;font-weight:600}
td.v{font-family:ui-monospace,Consolas,monospace;white-space:pre}
.group{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:12px 0}
.tag{display:inline-block;font-size:12px;border-radius:99px;padding:2px 9px;margin-left:6px;border:1px solid}
.t-acc{color:var(--ok);border-color:var(--ok)}.t-exp{color:var(--warn);border-color:var(--warn)}.t-bad{color:var(--bad);border-color:var(--bad)}
.warn{color:var(--muted);font-size:13px}
footer{margin-top:36px;color:var(--muted);font-size:12px}
"""


def _e(s):
    return html.escape(str(s), quote=True)


def html_report(res):
    v = res["verdict"]
    p = []
    p.append("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>")
    p.append("<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">")
    p.append("<meta name='viewport' content='width=device-width,initial-scale=1'>")
    p.append(f"<title>ParityHawk report: {_e(res['name'])}</title><style>{CSS}</style></head><body><main>")
    p.append(f"<h1>ParityHawk report: {_e(res['name'])}</h1>")
    p.append(f"<div class='meta'>Old: {_e(res['old']['source'])}<br>New: {_e(res['new']['source'])}<br>"
             f"Key: {_e(', '.join(res['key']))} · Run {_e(res['started'])} · {res['seconds']}s · "
             f"ParityHawk {_e(res['version'])}</div>")
    p.append(f"<div class='verdict {v}'><b>{ICON[v]} {v}</b>{_e(res['verdict_text'])}</div>")
    d = res["differences"]
    p.append("<div class='kpis'>")
    for label, val in (("Rows in old", res["old"].get("rows")), ("Rows in new", res["new"].get("rows")),
                       ("Rows with differences", (f"about {d['rows_different_estimate']:,} (estimate); "
                                                  f"{d['rows_different']:,} explained"
                                                  if d.get("rows_different_estimate") is not None
                                                  else d["rows_different"])),
                       ("Missing in new", d["missing_in_new"]), ("Extra in new", d["extra_in_new"])):
        p.append(f"<div class='kpi'><span>{_e(label)}</span><strong>{_e(_n(val))}</strong></div>")
    p.append("</div>")

    p.append("<h2>Differences and their causes</h2>")
    if not res["groups"]:
        p.append("<p>No differences found.</p>")
    for g in res["groups"]:
        if g["accepted"]:
            tag = "<span class='tag t-acc'>accepted</span>"
        elif g["explained"]:
            tag = "<span class='tag t-exp'>explained, needs review</span>"
        else:
            tag = "<span class='tag t-bad'>investigate</span>"
        col = "" if g["column"] == "(row)" else f"{_e(g['column'])}: "
        extra = f" ({_e(g['detail'])})" if g["detail"] else ""
        p.append(f"<div class='group'><strong>{_e(_rows(g['rows']))} · {col}{_e(g['title'])}{extra}</strong>{tag}")
        p.append(f"<p>What it is: {_e(g['meaning'])}.<br>Likely cause: {_e(g['cause'])}<br>"
                 f"Pattern name (for accept:): <code>{_e(g['pattern'])}</code></p>")
        if g.get("approval"):
            a = g["approval"]
            tk = f" (ticket {a.get('ticket')})" if a.get("ticket") else ""
            p.append(f"<p><b>Approved by {_e(a.get('by'))} on {_e(a.get('at'))}{_e(tk)}:</b> {_e(a.get('reason'))}</p>")
        if g["examples"]:
            p.append("<div class='scroll'><table><tr><th>Key</th><th>Old</th><th>New</th><th>Note</th></tr>")
            for ex in g["examples"]:
                p.append(f"<tr><td class='v'>{_e(ex['key'])}</td><td class='v'>{_e(ex['old'])}</td>"
                         f"<td class='v'>{_e(ex['new'])}</td><td>{_e(ex.get('note', ''))}</td></tr>")
            p.append("</table></div>")
        p.append("</div>")

    if res.get("hints"):
        p.append("<h2>Root-cause hints</h2>")
        for h in res["hints"]:
            p.append(f"<div class='group'><strong>{_e(h['text'])}</strong>"
                     f"<p class='warn'>About: {_e(h['about'])}. Hints are statistics, not proof: check one example key.</p></div>")

    p.append("<h2>Level 1: totals (calculated inside each database)</h2><div class='scroll'><table>")
    p.append("<tr><th>Column</th><th>Measure</th><th>Old</th><th>New</th><th>Same?</th></tr>")
    for t in res.get("totals", []):
        p.append(f"<tr><td>{_e(t['column'])}</td><td>{_e(t['measure'])}</td><td class='v'>{_e(_n(t['old']))}</td>"
                 f"<td class='v'>{_e(_n(t['new']))}</td><td>{'✅' if t['equal'] else '❌'}</td></tr>")
    p.append("</table></div>")

    p.append("<h2>Columns compared</h2><div class='scroll'><table><tr><th>Old</th><th>New</th><th>Compared as</th></tr>")
    for c in res.get("columns", []):
        k = " (key)" if c["key"] else ""
        p.append(f"<tr><td>{_e(c['name'])}{k}</td><td>{_e(c['new_name'])}</td><td>{_e(c['kind'])}</td></tr>")
    p.append("</table></div>")
    if res.get("warnings"):
        p.append("<h2>Notes</h2>")
        for w in res["warnings"]:
            p.append(f"<p class='warn'>{_e(w)}</p>")
    dr = res.get("drill", {})
    p.append(f"<footer>Method: {_e(dr.get('method', ''))}. Rows pulled to this computer: "
             f"{_e(_n(dr.get('rows_fetched', 0)))}. ParityHawk only reads data; it never changes it. "
             f"Exit code {EXIT[v]}.</footer>")
    p.append("</main></body></html>")
    return "\n".join(p)


def private_dir(path):
    """Create an output folder that only the current user can open (Linux/macOS)."""
    os.makedirs(path, mode=0o700, exist_ok=True)


def private_open(path):
    """Open a file for writing that only the current user can read (Linux/macOS).
    On Windows, files inherit the folder's permissions: keep reports in your own folder."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "w", encoding="utf-8")


def write(res, out_dir):
    private_dir(out_dir)
    hp = os.path.join(out_dir, "report.html")
    jp = os.path.join(out_dir, "result.json")
    with private_open(hp) as f:
        f.write(html_report(res))
    data = {k: v for k, v in res.items() if k != "queries"}
    data["exit_code"] = EXIT[res["verdict"]]
    with private_open(jp) as f:
        json.dump(data, f, indent=2, default=str)
    return hp, jp
