"""Retention and deletion of report folders this tool wrote.

    parityhawk purge REPORTS --older-than 180          # lists what would be deleted; deletes nothing
    parityhawk purge REPORTS --older-than 180 --yes    # deletes it

Nothing is deleted unless you run purge with --yes. Only files ParityHawk itself writes are deleted
(report.html, result.json, summary.html, summary.json, progress-history.jsonl); anything else you put in a report folder is left where it is, and so is the folder.
The age of a report folder is the time its newest ParityHawk file was written. Symbolic links are
never followed. Set PARITYHAWK_RETENTION_DAYS to use a default for --older-than (for a scheduled clean-up).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

ENV = "PARITYHAWK_RETENTION_DAYS"
KNOWN = {'report.html', 'result.json', 'summary.html', 'summary.json', 'progress-history.jsonl'}


@dataclass
class Folder:
    path: str
    newest: float                      # epoch seconds of the newest file this tool wrote
    files: list = field(default_factory=list)    # files that purge deletes
    others: list = field(default_factory=list)   # files it leaves alone

    def age_days(self, now: float | None = None) -> float:
        return ((now or time.time()) - self.newest) / 86400


def _json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def default_days() -> float | None:
    v = os.environ.get(ENV, "").strip()
    if not v:
        return None
    try:
        d = float(v)
    except ValueError:
        raise ValueError(f"{ENV} must be a number of days, not {v!r}")
    if d < 0:
        raise ValueError(f"{ENV} must be 0 or more days")
    return d


def is_report(folder: str, names) -> bool:
    """A ParityHawk report folder: its result.json or run-all summary.json was written by ParityHawk."""
    if "result.json" in names:
        r = _json(os.path.join(folder, "result.json"))
        if isinstance(r, dict) and r.get("tool") == "parityhawk":
            return True
    if "summary.json" in names:
        s = _json(os.path.join(folder, "summary.json"))
        if isinstance(s, dict) and (s.get("tool") == "parityhawk" or (
                isinstance(s.get("counts"), dict) and "MATCH" in s["counts"] and isinstance(s.get("pairs"), list))):
            return True
    return False


def find(root: str) -> list[Folder]:
    """Every folder under root (root included) that holds a report this tool wrote."""
    if not os.path.isdir(root):
        raise FileNotFoundError(f"{root} is not a folder")
    out = []
    for d, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        if not is_report(d, names):
            continue
        f = Folder(d, 0.0)
        for n in sorted(names):
            p = os.path.join(d, n)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            if n in KNOWN:
                f.files.append(p)
                f.newest = max(f.newest, os.path.getmtime(p))
            else:
                f.others.append(p)
        if f.files:
            out.append(f)
    return out


def old(root: str, days: float, now: float | None = None) -> list[Folder]:
    now = now or time.time()
    return [f for f in find(root) if f.age_days(now) >= days]


def delete(folders: list[Folder], root: str) -> int:
    """Delete the files listed in each folder, then any folder left empty (never root itself)."""
    n = 0
    root = os.path.abspath(root)
    for f in folders:
        for p in f.files:
            try:
                os.remove(p)
                n += 1
            except FileNotFoundError:
                pass
        d = os.path.abspath(f.path)
        while d != root and d.startswith(root + os.sep):
            try:
                os.rmdir(d)          # only succeeds when the folder is empty
            except OSError:
                break
            d = os.path.dirname(d)
    return n


def run(root: str, days: float | None, yes: bool, out=print) -> int:
    """The purge command. Returns an exit code."""
    if days is None:
        days = default_days()
    if days is None:
        out(f"Say how old a report must be to go: --older-than DAYS (or set {ENV}).")
        return 3
    if days < 0:
        out("--older-than must be 0 or more days.")
        return 3
    folders = old(root, days)
    if not folders:
        out(f"Nothing to delete: no ParityHawk reports older than {days:g} days in {root}.")
        return 0
    nfiles = sum(len(f.files) for f in folders)
    out(f"{'Deleting' if yes else 'Would delete'} {len(folders)} report folder(s) older than {days:g} days "
        f"({nfiles} file(s)):")
    for f in folders[:50]:
        kept = f", {len(f.others)} other file(s) kept" if f.others else ""
        out(f"  {os.path.relpath(f.path, root)}  ({f.age_days():.0f} days old{kept})")
    if len(folders) > 50:
        out(f"  ... and {len(folders) - 50} more")
    if not yes:
        out("Nothing was deleted. Add --yes to delete them.")
        return 0
    n = delete(folders, root)
    out(f"Deleted {n} file(s).")
    return 0
