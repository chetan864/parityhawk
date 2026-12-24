"""One test per edge case found by Jhon Doe, our AI test agent (Dec 2026)."""
import json

import pytest
import yaml

from parityhawk import cli, server
from parityhawk.apihost import ApiError


def pair(d, old, new, ext="csv", **more):
    d.mkdir(exist_ok=True)
    (d / f"old.{ext}").write_text(old)
    (d / f"new.{ext}").write_text(new)
    side = {k: more.pop(k) for k in ("where",) if k in more}
    (d / "p.yml").write_text(yaml.safe_dump({"key": "id", "old": {"type": "file", "path": f"old.{ext}", **side},
                                             "new": {"type": "file", "path": f"new.{ext}", **side}, **more}))
    return d / "p.yml"


def run(tmp_path, *a, **k):
    code = cli.main(["compare", str(pair(tmp_path / "d", *a, **k)), "--out", str(tmp_path / "o")])
    f = tmp_path / "o" / "result.json"
    return code, json.loads(f.read_text(encoding="utf-8"), parse_constant=lambda c: pytest.fail(c)) if f.exists() else None


def test_one_odd_table_does_not_stop_the_night(tmp_path, monkeypatch):
    f = tmp_path / "all"
    pair(f, "id,a\n1,2\n", "id,a\n1,2\n").rename(f / "b_good.yml")
    pair(f, "id,a\n1,2\n", "id,a\n1,2\n", exclude=["a"]).rename(f / "a_bad.yml")
    real = cli.compare
    monkeypatch.setattr(cli, "compare", lambda cfg, **k: 1 / 0 if cfg["name"] == "a_bad" else real(cfg, **k))
    assert cli.main(["run-all", str(f), "--out", str(tmp_path / "r")]) == 3
    rows = {r["pair"]: r for r in json.loads((tmp_path / "r" / "summary.json").read_text())["pairs"]}
    assert rows["a_bad"]["verdict"] == "ERROR" and "ZeroDivision" in rows["a_bad"]["error"] and rows["b_good"]["verdict"] == "MATCH"


def test_text_far_down_a_number_column(tmp_path):
    body = "id,a\n" + "".join(f"{i},{i}\n" for i in range(30000))
    code, res = run(tmp_path, body + "30000,abc\n", body + "30000,abd\n")
    assert code == 1 and res["differences"]["rows_different"] == 1


@pytest.mark.parametrize("a,b", [("900000000000000.01", "900000000000000.02"), ("99999999999999.9999", "99999999999999.9991"),
                                 ("1234567890123.123456", "1234567890123.123457")])
def test_long_numbers_in_csv(tmp_path, a, b):
    code, res = run(tmp_path, f"id,amt\n1,{a}\n2,1.5\n", f"id,amt\n1,{b}\n2,1.5\n")
    assert code != 0 and res["differences"]["rows_different"] == 1
    assert run(tmp_path, f"id,amt\n1,{a}\n", f"id,amt\n1,{a}\n", where="amt > 5")[0] == 0


def test_long_numbers_in_json_get_a_warning(tmp_path):
    _, res = run(tmp_path, '{"id":1,"amt":900000000000000.01}\n', '{"id":1,"amt":900000000000000.02}\n', ext="jsonl")
    assert "more digits" in " ".join(res["warnings"])


def test_nothing_compared_is_not_a_match(tmp_path):
    t = "id,a\n1,2\n"
    code, res = run(tmp_path, t, t, where="id = 9")
    assert code == 2 and "NOTHING COMPARED" in res["verdict_text"]
    assert run(tmp_path, t, t, where="id = 9", options={"allow_empty": True})[0] == 0


def test_verdict_says_what_was_left_out(tmp_path):
    code, res = run(tmp_path, '{"id":1,"a":{"x":1}}\n', '{"id":1,"a":{"x":2}}\n', ext="jsonl")
    assert code == 2 and "ONLY THE KEY" in res["verdict_text"]
    code, res = run(tmp_path, "id,a\n1,2\n", "id,a,b\n1,2,3\n")
    assert code == 0 and "1 of 2 columns" in res["verdict_text"]
    assert run(tmp_path, "id,a\n1,2\n", "id,a\n1,3\n", exclude=["a"])[0] == 2


@pytest.mark.parametrize("more,says", [({"exlude": ["a"]}, "exclude"), ({"tolerence": {"a": 5}}, "tolerance"), ({"accept": ["ronding"]}, "rounding"),
                                       ({"tolerance": {"a": float("nan")}}, "0 or more"), ({"tolerance": {"a": float("inf")}}, "0 or more")])
def test_typing_mistakes_are_refused(tmp_path, capsys, more, says):
    assert run(tmp_path, "id,a\n1,2\n", "id,a\n1,2\n", **more)[0] == 3
    assert says in capsys.readouterr().err


def test_settings_for_columns_that_are_not_there(tmp_path):
    w = " ".join(run(tmp_path, "id,a\n1,2\n", "id,a\n1,2\n", exclude=["zz"], tolerance={"yy": 1})[1]["warnings"])
    assert "'zz'" in w and "'yy'" in w


def test_nan_is_its_own_value(tmp_path):
    t = "id,a\n1,NaN\n2,1.5\n3,inf\n"
    assert run(tmp_path, t, t)[0] == 0
    code, res = run(tmp_path, t, t.replace("NaN", "2.5"))
    assert code == 1 and res["differences"]["rows_different"] == 1


def test_slips_get_one_line(tmp_path, capsys):
    p = pair(tmp_path / "d", "id,a\n1,2\n", "id,a\n1,2\n")
    (tmp_path / "f").write_text("x")
    assert cli.main(["compare", str(tmp_path)]) == 3 and cli.main(["compare", str(p), "--out", str(tmp_path / "f")]) == 3
    assert "Traceback" not in capsys.readouterr().err
    with pytest.raises(ApiError) as e:
        server.compare_rows({"key": "x", "old": [{"id": 1}], "new": [{"id": 1}]}, {})
    assert "parityhawk-api" not in str(e.value) and "'x' is not in old" in str(e.value)
