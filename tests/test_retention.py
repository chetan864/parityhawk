"""Retention and deletion of report folders (0.2.0): nothing is deleted without --yes."""
import json
import os
import time

from parityhawk import cli, retention
from parityhawk.demo import build


def _age(folder, days):
    t = time.time() - days * 86400
    for d, _, names in os.walk(folder):
        for n in names:
            os.utime(os.path.join(d, n), (t, t))


def _reports(tmp_path):
    build(str(tmp_path / "d"), 300)
    pairs = tmp_path / "pairs"
    pairs.mkdir()
    (pairs / "orders.yml").write_text(open(tmp_path / "d" / "pair.yml").read()
                                      .replace("legacy.db", "../d/legacy.db").replace("modern.duckdb", "../d/modern.duckdb"))
    reports = tmp_path / "reports"
    for day, age in (("2026-06-01", 200), ("2026-12-17", 1)):
        cli.main(["run-all", str(pairs), "--out", str(reports / day)])
        _age(reports / day, age)
    return reports


def test_purge_lists_then_deletes_only_old_reports(tmp_path, capsys):
    reports = _reports(tmp_path)
    old = reports / "2026-06-01"
    assert json.loads((old / "summary.json").read_text())["tool"] == "parityhawk"
    (old / "my-notes.txt").write_text("keep me")
    capsys.readouterr()
    assert cli.main(["purge", str(reports), "--older-than", "180"]) == 0
    out = capsys.readouterr().out
    assert "Would delete 2 report folder(s)" in out and "Nothing was deleted" in out
    assert (old / "summary.json").exists()
    assert cli.main(["purge", str(reports), "--older-than", "180", "--yes"]) == 0
    assert not (old / "summary.json").exists() and not (old / "orders").exists()
    assert (old / "my-notes.txt").read_text() == "keep me"          # not ours: kept, so is its folder
    assert (reports / "2026-12-17" / "summary.json").exists()      # newer than 180 days: kept
    assert (reports / "2026-12-17" / "orders" / "report.html").exists()


def test_empty_folders_are_removed_but_never_the_root(tmp_path):
    reports = _reports(tmp_path)
    assert cli.main(["purge", str(reports), "--older-than", "0", "--yes"]) == 0
    assert reports.exists() and os.listdir(reports) == []


def test_other_files_are_never_touched(tmp_path):
    f = tmp_path / "result.json"
    f.write_text(json.dumps({"tool": "something-else"}))
    _age(tmp_path, 999)
    assert retention.find(str(tmp_path)) == []
    assert cli.main(["purge", str(tmp_path), "--older-than", "1", "--yes"]) == 0
    assert f.exists()


def test_needs_a_period_and_reads_the_env(tmp_path, monkeypatch, capsys):
    reports = _reports(tmp_path)
    assert cli.main(["purge", str(reports), "--yes"]) == 3
    monkeypatch.setenv("PARITYHAWK_RETENTION_DAYS", "180")
    assert cli.main(["purge", str(reports), "--yes"]) == 0
    assert not (reports / "2026-06-01").exists()
    monkeypatch.setenv("PARITYHAWK_RETENTION_DAYS", "soon")
    assert cli.main(["purge", str(reports)]) == 3


def test_symlinks_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "result.json").write_text(json.dumps({"tool": "parityhawk"}))
    _age(outside, 999)
    root = tmp_path / "root"
    root.mkdir()
    try:
        os.symlink(outside, root / "link")
    except (OSError, NotImplementedError):
        return
    assert cli.main(["purge", str(root), "--older-than", "1", "--yes"]) == 0
    assert (outside / "result.json").exists()
