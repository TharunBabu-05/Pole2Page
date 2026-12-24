import json

import pytest

from pole2page.cli import main
from pole2page.sim import MAIN_CUT_P3, build_payload


def run(args, capsys):
    code = main(args)
    return code, capsys.readouterr()


def test_simulate_one_scenario(capsys):
    code, out = run(["simulate", "main_cut_p3"], capsys)
    assert code == 0
    assert "main_cut_p3: Main line cut at pole 3, then restored" in out.out
    assert "paged            [rules] [CRITICAL] F1: main line cut at P3" in out.out
    assert "PAGE  [CRITICAL] F1: main line cut at P3" in out.out and "SAFETY: treat every conductor as live" in out.out
    assert "resolved" in out.out and "2 pages, 0 model runs" in out.out


def test_simulate_all_and_quiet_pages(capsys):
    code, out = run(["simulate", "all", "--quiet-pages"], capsys)
    assert code == 0 and "PAGE" not in out.out and "glitch: Two bad readings" in out.out
    assert "229 readings -> 17 pages, 0 model runs, 0 drafts accepted" in out.out


def test_the_scripted_model_is_shown_working(capsys):
    code, out = run(["simulate", "storm", "--model", "scripted", "--quiet-pages"], capsys)
    assert code == 0 and "[agent]" in out.out and "1 model runs, 1 drafts accepted by the safety gate" in out.out


def test_a_bad_scripted_draft_is_rejected_in_the_output(capsys):
    code, out = run(["simulate", "storm", "--model", "scripted:unsafe", "--quiet-pages"], capsys)
    assert code == 0 and "rules_after_gate_rejected_draft" in out.out and "1 model runs, 0 drafts accepted" in out.out


def test_a_rejected_draft_is_explained_not_silent(capsys):
    _, out = run(["simulate", "storm", "--model", "scripted:invented_number", "--quiet-pages"], capsys)
    assert "agent: 2 turns, 4200 tokens, tools: get_feeder_layout > get_recent_readings > get_open_incidents > submit_dispatch" in out.out
    assert "safety gate: draft REJECTED, the rules' message is sent instead" in out.out
    assert "- number: 47 V does not appear in the incident data or tool results" in out.out
    _, out = run(["simulate", "storm", "--model", "scripted", "--quiet-pages"], capsys)
    assert "safety gate: draft accepted" in out.out and "REJECTED" not in out.out


def test_a_model_failure_is_shown(capsys):
    _, out = run(["simulate", "storm", "--model", "scripted:fails", "--quiet-pages"], capsys)
    assert "model error: RuntimeError: scripted model failure" in out.out and "rules_after_model_failed" in out.out


def test_emit_prints_valid_payloads_that_replay_to_the_same_result(tmp_path, capsys):
    code, out = run(["emit", "main_cut_p3"], capsys)
    lines = out.out.splitlines()
    assert code == 0 and len(lines) == 26 and json.loads(lines[10])["rc1"]["code"] == "MAIN_CUT_POLE3"
    assert json.loads(lines[0])["seq"] == 1 and " " not in lines[0]
    path = tmp_path / "e.jsonl"
    path.write_text(out.out, encoding="utf-8")
    code, replayed = run(["replay", str(path)], capsys)
    assert code == 0 and "PAGE  [CRITICAL] F1: main line cut at P3" in replayed.out
    assert run(["emit", "nope"], capsys)[0] == 1


def test_verbose_shows_every_reading(capsys):
    _, quiet = run(["simulate", "glitch", "--quiet-pages"], capsys)
    _, loud = run(["simulate", "glitch", "--quiet-pages", "--verbose"], capsys)
    assert "debouncing" not in quiet.out and "debouncing" in loud.out and "healthy" in loud.out


def test_unknown_scenario_and_model_mode(capsys):
    code, out = run(["simulate", "nope"], capsys)
    assert code == 1 and "unknown scenario" in out.err
    code, out = run(["simulate", "storm", "--model", "scripted:clever"], capsys)
    assert code == 1 and "mode must be one of" in out.err


def test_replay(tmp_path, capsys):
    lines = [json.dumps(build_payload(MAIN_CUT_P3 if 4 <= s <= 9 else {}, s)) for s in range(1, 16)]
    lines.insert(2, "not json")
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    code, out = run(["replay", str(path)], capsys)
    assert code == 1 and "line 3: rejected: the payload is not valid JSON" in out.out and "1 rejected lines" in out.out
    assert "PAGE  [CRITICAL] F1: main line cut at P3" in out.out


def test_classify(tmp_path, capsys):
    path = tmp_path / "p.json"
    path.write_text(json.dumps(build_payload(MAIN_CUT_P3, 1)), encoding="utf-8")
    code, out = run(["classify", str(path)], capsys)
    assert code == 0 and "critical" in out.out and "MAIN_CUT" in out.out and "PHASE_LOSS" in out.out
    assert "needs more than rules: no" in out.out and "Likely without supply: P4, P5, B1." in out.out
    path.write_text(json.dumps(build_payload({}, 1)), encoding="utf-8")
    assert run(["classify", str(path)], capsys)[1].out.strip() == "healthy: no observations"


@pytest.mark.parametrize("args, fragment", [
    (["classify", "missing.json"], "error:"), (["classify", "x", "--thing", "stranger"], "not on any feeder"),
    (["topology", "--topology", "missing.json"], "cannot read"),
])
def test_errors(args, fragment, capsys):
    code, out = run(args, capsys)
    assert code == 1 and fragment in out.err


def test_topology_command(capsys):
    code, out = run(["topology"], capsys)
    assert code == 0 and "main line: P1 - P2 - P3 - P4 - P5" in out.out and "B1 from P4" in out.out
    assert "gridguard-node-1" in out.out and "11.5 to 20.5 V" in out.out
