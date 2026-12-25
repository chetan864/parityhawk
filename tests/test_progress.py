import json
import os

import pytest

from parityhawk import cli, progress


def rows(**verdicts):
    return [{"pair": p, "verdict": v, "rows_different": n, **({"owner": o} if o else {})}
            for p, (v, n, o) in verdicts.items()]


def test_snapshot_and_owners():
    s = progress.snapshot(rows(a=("MATCH", 0, "pay"), b=("EXPLAINED", 3, "pay"), c=("MISMATCH", 9, "risk"),
                               d=("ERROR", 0, None)))
    assert s["proven"] == 2 and s["pct"] == 50.0
    assert s["owners"]["pay"]["pct"] == 100.0 and s["owners"]["risk"]["pct"] == 0.0


def test_change_since_last_run_and_fix_next():
    before = progress.snapshot(rows(a=("MATCH", 0, None), b=("MISMATCH", 5, None), c=("MISMATCH", 500, None)))
    now = progress.snapshot(rows(a=("MISMATCH", 2, None), b=("MATCH", 0, None), c=("MISMATCH", 400, None),
                                 d=("ERROR", 0, None)))
    ch = progress.compare_runs(now, before)
    assert ch["went_back"] == ["a"] and ch["newly_proven"] == ["b"] and ch["delta_pct"] == -8.3
    nxt = progress.fix_next(rows(a=("MISMATCH", 2, None), c=("MISMATCH", 400, None), d=("ERROR", 0, None)))
    assert [r["pair"] for r in nxt] == ["a", "c", "d"]          # quick wins first, errors last
    text = "\n".join(progress.lines(now, ch, nxt))
    assert "Went backwards" in text and "Fix next: a (2 rows)" in text


def test_history_round_trip(tmp_path):
    assert progress.last(str(tmp_path)) is None
    s1 = progress.snapshot(rows(a=("MATCH", 0, None)), when="t1")
    progress.save(str(tmp_path), s1)
    (tmp_path / progress.HISTORY).open("a").write("not json\n")
    assert progress.last(str(tmp_path))["at"] == "t1"
    if os.name == "posix":
        assert oct(os.stat(tmp_path / progress.HISTORY).st_mode)[-3:] == "600"


def test_run_all_writes_progress(tmp_path, monkeypatch, capsys):
    for name, owner in (("orders", "pay"), ("refunds", "pay"), ("limits", "risk")):
        (tmp_path / f"{name}.yml").write_text(
            f"old: {{type: csv, path: a.csv}}\nnew: {{type: csv, path: b.csv}}\nkey: id\nowner: {owner}\n")
    verdict = {"orders": "MATCH", "refunds": "MISMATCH", "limits": "MATCH"}

    def fake_compare(cfg):
        v = verdict[cfg["name"]]
        return {"verdict": v, "old": {"rows": 10}, "new": {"rows": 10},
                "differences": {"rows_different": 0 if v == "MATCH" else 4}, "seconds": 0.1}
    monkeypatch.setattr(cli, "compare", fake_compare)
    monkeypatch.setattr(cli, "write", lambda res, d: (os.path.join(d, "report.html"), None))
    monkeypatch.setattr(cli, "_record", lambda res, hp: None)
    monkeypatch.setattr(cli, "load", lambda f, over=None: {"name": os.path.splitext(os.path.basename(f))[0],
                                                           "owner": "pay" if "limits" not in f else "risk"})
    out = tmp_path / "rep"
    cli.main(["run-all", str(tmp_path), "--out", str(out)])
    text = capsys.readouterr().out
    assert "2 of 3 pairs proven" in text and "Fix next: refunds (4 rows)" in text
    summary = json.loads((out / "summary.json").read_text())
    assert summary["progress"]["owners"]["risk"]["pct"] == 100.0
    verdict["orders"] = "MISMATCH"
    cli.main(["run-all", str(tmp_path), "--out", str(out)])
    assert "Went backwards since last run: orders" in capsys.readouterr().out
