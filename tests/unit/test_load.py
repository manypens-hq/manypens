"""The load test script creates its board with the intended mix of elements and runs against an instance.

The full measurement (19 participants, 150 s, measuring browser) does not belong in the test run. Here: the 5,000
elements are valid and have the required mix; a short run with 3 participants measures latencies.
"""

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

import jsonschema

from conftest import ADMIN_PASSWORD, api_create_accounts
from manypens.draw.limits import violations

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("load_test", ROOT / "scripts" / "load_test.py")
load_test = importlib.util.module_from_spec(spec)
sys.modules["load_test"] = load_test
spec.loader.exec_module(load_test)
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))


def test_generated_board_has_the_expected_mix_and_is_valid():
    els = load_test.board_elements()
    assert len(els) == 5000 and len({e["id"] for e in els}) == 5000
    assert Counter(e["type"] for e in els) == {"rectangle": 1500, "ellipse": 750, "diamond": 500, "arrow": 750,
                                              "line": 250, "freehand": 500, "text": 750}
    assert load_test.board_elements() == els  # fixed seed
    by_id = {e["id"]: e for e in els}
    for e in els:
        assert 0 <= e["x"] < 20000 and 0 <= e["y"] < 10000
        if e["type"] in ("rectangle", "ellipse", "diamond"):
            assert e["label"]["text"]
        if e["type"] == "arrow":
            assert by_id[e["startBinding"]["elementId"]]["type"] in ("rectangle", "ellipse", "diamond")
            assert by_id[e["endBinding"]["elementId"]]["type"] in ("rectangle", "ellipse", "diamond")
        if e["type"] == "freehand":
            assert len(e["points"]) == 40
        assert not violations(e), e
    assert {json.dumps(e["style"]["fill"], sort_keys=True) for e in els} == {
        json.dumps(f, sort_keys=True) for f in load_test.PATTERNS}
    doc = {"format": "manypens-board/v1", "name": "Load test", "elements": els}
    jsonschema.Draft202012Validator(SCHEMA).validate(doc)


def test_short_run_against_instance(fresh_instance, tmp_path):
    emails = api_create_accounts(fresh_instance, ["Loadtest"])
    out = tmp_path / "run.json"
    code = load_test.main(["--url", fresh_instance.url, "--email", emails["Loadtest"], "--password", ADMIN_PASSWORD,
                           "--participants", "3", "--warmup", "2", "--duration", "6", "--browser", "none",
                           "--out", str(out)])
    report = json.loads(out.read_text())
    assert code == 0 and not report["errors"]
    assert report["elements"] == 5000 and report["changes"] >= 6
    assert report["evaluatedSim"] >= report["changes"] - 1
    assert 0 < report["medianSimMs"] < 2000
    assert "Traceback" not in fresh_instance.log.read_text()


def test_evaluate_rejects_foreign_arrivals_and_matches_own(tmp_path):
    """Arrivals from another run (time before the send) or long after the measurement window do not count;
    matching ones are assigned. The evaluation is a separate step (--evaluate)."""
    raw = [{"id": "a", "field": "x", "value": 1.5, "sent": 1000.0, "sender": 0, "toNext": 10.0, "toAll": {"1": 10.0}},
           {"id": "b", "field": "x", "value": 2.5, "sent": 1001.0, "sender": 1, "toNext": 12.0, "toAll": {"0": 12.0}}]
    run = {"participants": 2, "durationS": 5, "window": [999.0, 1005.0], "raw": raw}
    (tmp_path / "run.json").write_text(json.dumps(run))
    arrivals = [{"id": "a", "field": "x", "value": 1.5, "t": 1000020},  # 20 ms after the send
                {"id": "b", "field": "x", "value": 2.5, "t": 990000}]  # before the send: another run
    (tmp_path / "arrivals.json").write_text(json.dumps(arrivals))
    code = load_test.main(["--evaluate", str(tmp_path / "run.json"), "--browser-log",
                           str(tmp_path / "arrivals.json"), "--out", str(tmp_path / "out.json")])
    out = json.loads((tmp_path / "out.json").read_text())
    assert code == 0
    assert (out["browserMatched"], out["browserRejected"], out["medianBrowserMs"]) == (1, 1, 20.0)
    # only foreign arrivals: a clear message, exit code 1
    (tmp_path / "foreign.json").write_text(json.dumps(arrivals[1:]))
    assert load_test.main(["--evaluate", str(tmp_path / "run.json"), "--browser-log",
                           str(tmp_path / "foreign.json"), "--out", str(tmp_path / "out2.json")]) == 1


def test_wrong_password_gives_message_not_traceback(fresh_instance, capsys):
    api_create_accounts(fresh_instance, ["Loadtest"])
    code = load_test.main(["--url", fresh_instance.url, "--email", "nobody@example.test", "--password", "wrong",
                           "--browser", "none"])
    assert code == 2 and "sign-in failed" in capsys.readouterr().out
