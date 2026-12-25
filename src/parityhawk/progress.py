"""Migration progress, the way Spotify runs big migrations: one place that shows how far the
migration has come, who still has tables to prove, and what to fix next (Spotify Engineering,
"Tech Migrations, the Spotify Way": a migrations map, progress tracked per team in Backstage,
and an owner who drives it to 100%).

`parityhawk run-all` already compares every pair. This adds:
  - proven share: pairs that MATCH or whose differences are all EXPLAINED (accepted);
  - the change since the last run-all into the same folder, and any pair that went backwards;
  - progress per owner (add `owner: payments-team` to a pair file);
  - the next pairs to fix, fewest differing rows first (quick wins), errors last.

History is a small JSON-lines file in the reports folder on your machine. Nothing is sent."""
from __future__ import annotations

import datetime as dt
import json
import os

PROVEN = ("MATCH", "EXPLAINED")
HISTORY = "progress-history.jsonl"


def snapshot(rows: list[dict], when: str | None = None) -> dict:
    total = len(rows)
    proven = sum(1 for r in rows if r["verdict"] in PROVEN)
    owners: dict = {}
    for r in rows:
        o = owners.setdefault(r.get("owner") or "(no owner)", {"pairs": 0, "proven": 0})
        o["pairs"] += 1
        o["proven"] += r["verdict"] in PROVEN
    for o in owners.values():
        o["pct"] = round(100.0 * o["proven"] / o["pairs"], 1)
    return {"at": when or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "pairs": total, "proven": proven, "pct": round(100.0 * proven / total, 1) if total else 0.0,
            "verdicts": {r["pair"]: r["verdict"] for r in rows}, "owners": owners}


def last(folder: str) -> dict | None:
    p = os.path.join(folder, HISTORY)
    if not os.path.exists(p):
        return None
    prev = None
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                try:
                    prev = json.loads(line)
                except ValueError:
                    continue          # one damaged line must not hide the rest
    return prev


def save(folder: str, snap: dict) -> None:
    """Append, readable only by you (Linux/macOS), like the reports."""
    fd = os.open(os.path.join(folder, HISTORY), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(snap) + "\n")


def compare_runs(now: dict, prev: dict | None) -> dict:
    if not prev:
        return {"delta_pct": None, "went_back": [], "newly_proven": []}
    pv = prev.get("verdicts", {})
    went_back = [p for p, v in now["verdicts"].items() if pv.get(p) in PROVEN and v not in PROVEN]
    newly = [p for p, v in now["verdicts"].items() if v in PROVEN and pv.get(p) not in PROVEN]
    return {"delta_pct": round(now["pct"] - prev.get("pct", 0.0), 1), "went_back": went_back, "newly_proven": newly}


def fix_next(rows: list[dict], n: int = 5) -> list[dict]:
    todo = [r for r in rows if r["verdict"] not in PROVEN]
    todo.sort(key=lambda r: (r["verdict"] == "ERROR", r.get("rows_different") or 0, r["pair"]))
    return todo[:n]


def lines(now: dict, change: dict, nxt: list[dict]) -> list[str]:
    out = [f"Migration progress: {now['proven']} of {now['pairs']} pairs proven ({now['pct']:g}%)"
           + ("" if change["delta_pct"] is None else f", {change['delta_pct']:+g} points since last run")]
    if change["went_back"]:
        out.append("Went backwards since last run: " + ", ".join(change["went_back"]))
    if change["newly_proven"]:
        out.append("Newly proven: " + ", ".join(change["newly_proven"]))
    if len(now["owners"]) > 1 or "(no owner)" not in now["owners"]:
        for name, o in sorted(now["owners"].items(), key=lambda kv: (kv[1]["pct"], kv[0])):
            out.append(f"  {name}: {o['proven']} of {o['pairs']} ({o['pct']:g}%)")
    if nxt:
        out.append("Fix next: " + ", ".join(
            f"{r['pair']} ({'error' if r['verdict'] == 'ERROR' else format(r.get('rows_different') or 0, ',') + ' rows'})"
            for r in nxt))
    return out
