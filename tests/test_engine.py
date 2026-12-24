"""The pipeline, run against both stores. Every test here uses the ctx fixture from conftest."""

import pytest
from fakes import make_context, make_reading

from pole2page.config import Config
from pole2page.engine import process_reading
from pole2page.incidents import FAILED, OPEN, RESOLVED, SENT
from pole2page.sim import (BRANCH_CUT_B1, HEALTHY, MAIN_CUT_P3, OVERVOLTAGE_B, SECTION_2_CUT, START_MS, readings, run)

OTHER_FEEDER_CUT = {**MAIN_CUT_P3}


def feed(ctx, start, count, overrides=None):
    return [process_reading(make_reading(start + i, overrides), ctx) for i in range(count)]


def actions(outcomes):
    return [o.action for o in outcomes]


def test_a_healthy_line_pages_nobody(ctx):
    assert set(actions(feed(ctx, 1, 30))) == {"healthy"} and ctx.notifier.sent == []


def test_a_fault_must_repeat_before_it_counts(ctx):
    out = feed(ctx, 1, 2, MAIN_CUT_P3)
    assert actions(out) == ["debouncing", "debouncing"] and ctx.notifier.sent == []
    assert actions(feed(ctx, 3, 1, MAIN_CUT_P3)) == ["paged"] and len(ctx.notifier.sent) == 1


def test_a_glitch_is_forgotten_when_the_line_looks_healthy_in_between(ctx):
    seq = 1
    for _ in range(5):
        feed(ctx, seq, 2, MAIN_CUT_P3); feed(ctx, seq + 2, 1)
        seq += 3
    assert ctx.notifier.sent == []


def test_a_missing_reading_does_not_break_the_streak_but_a_long_gap_does(ctx):
    assert process_reading(make_reading(1, MAIN_CUT_P3), ctx).action == "debouncing"
    assert process_reading(make_reading(3, MAIN_CUT_P3), ctx).action == "debouncing"     # one message lost
    assert process_reading(make_reading(4, MAIN_CUT_P3), ctx).action == "paged"          # streak is 3
    ctx2 = make_context("memory")
    for seq in (1, 2, 20, 21):                                                           # a gap of 18 messages
        out = process_reading(make_reading(seq, MAIN_CUT_P3), ctx2)
    assert out.action == "debouncing" and ctx2.notifier.sent == []


def test_a_change_of_fault_restarts_the_streak(ctx):
    feed(ctx, 1, 2, MAIN_CUT_P3)
    assert actions(feed(ctx, 3, 2, BRANCH_CUT_B1)) == ["debouncing", "debouncing"]
    assert ctx.notifier.sent == []


def test_one_page_per_incident_however_long_it_lasts(ctx):
    out = feed(ctx, 1, 60, MAIN_CUT_P3)
    assert actions(out).count("paged") == 1 and actions(out).count("updated") == 57
    assert len(ctx.notifier.sent) == 1
    inc = ctx.store.list_open("F1")[0]
    assert inc.occurrences == 58 and inc.triage_state == SENT and inc.notification["tier"] == "rules"


def test_the_page_content(ctx):
    feed(ctx, 1, 3, MAIN_CUT_P3)
    page = ctx.notifier.sent[0]
    assert page.subject == "[CRITICAL] F1: main line cut at P3" and page.tier == "rules" and page.severity == "critical"
    assert "Location: P3" in page.body and "Likely without supply: P4, P5, B1." in page.body
    assert page.body.splitlines()[-1].startswith("SAFETY: treat every conductor as live")


def test_recovery_resolves_the_incident_and_tells_the_crew(ctx):
    feed(ctx, 1, 6, MAIN_CUT_P3)
    out = feed(ctx, 7, 5)
    assert actions(out) == ["healthy"] * 4 + ["resolved"]
    assert ctx.store.list_open("F1") == [] and len(ctx.store.history("F1", 5)) == 1
    assert len(ctx.notifier.sent) == 2 and ctx.notifier.sent[1].severity == "info"
    assert "confirm on site" in ctx.notifier.sent[1].body and ctx.notifier.sent[1].body.endswith("isolation.")


def test_minor_incidents_are_resolved_without_a_notice(ctx):
    feed(ctx, 1, 4, OVERVOLTAGE_B)
    assert len(ctx.notifier.sent) == 1
    feed(ctx, 5, 5)
    assert ctx.store.list_open("F1") == [] and len(ctx.notifier.sent) == 1


def test_a_returning_fault_reopens_the_same_incident_quietly(ctx):
    feed(ctx, 1, 4, MAIN_CUT_P3)
    first = ctx.store.list_open("F1")[0].id
    feed(ctx, 5, 5)
    out = feed(ctx, 10, 3, MAIN_CUT_P3)
    assert actions(out)[-1] == "reopened" and ctx.store.list_open("F1")[0].id == first
    assert [p.severity for p in ctx.notifier.sent] == ["critical", "info"]   # the page, then the cleared notice; no second page
    assert ctx.store.list_open("F1")[0].flaps == 1


def test_a_flapping_fault_gets_one_more_page_then_stays_quiet(ctx):
    seq = 1
    for _ in range(6):
        feed(ctx, seq, 4, MAIN_CUT_P3); feed(ctx, seq + 4, 5)
        seq += 9
    # the first page, the cleared notice from its first clearing, and one more page when it keeps coming back
    assert [p.severity for p in ctx.notifier.sent] == ["critical", "info", "critical"]
    assert ctx.store.history("F1", 20)[0].flaps >= 3
    assert "returned 3 times" in "".join(ctx.store.get_incident("F1", "MAIN_CUT:P3").reasons)
    # once it has flapped, clearing no longer sends a notice: the crew already knows it keeps returning


def test_a_fault_that_returns_after_the_cooldown_is_a_new_incident(ctx):
    feed(ctx, 1, 4, MAIN_CUT_P3)
    first = ctx.store.list_open("F1")[0].id
    feed(ctx, 5, 5)
    late = Config().cooldown_s + 100
    out = [process_reading(make_reading(100 + i, MAIN_CUT_P3), ctx) for i in range(3)]
    assert out[-1].action in ("paged", "reopened")
    # readings use START_MS + seq seconds, so seq 100 is only 95 s later: force the long gap with real timestamps
    from pole2page.telemetry import parse_telemetry
    from pole2page.sim import build_payload
    ctx2 = make_context("memory")
    def at(seq, overrides, delay=0):
        return parse_telemetry(build_payload(overrides, seq), thing="gridguard-node-1", received_ms=START_MS + seq * 1000 + delay * 1000)
    for s in range(1, 4): process_reading(at(s, MAIN_CUT_P3), ctx2)
    for s in range(4, 9): process_reading(at(s, {}), ctx2)
    outs = [process_reading(at(s, MAIN_CUT_P3, late), ctx2) for s in range(20, 23)]
    assert outs[-1].action == "paged" and outs[-1].incident_id != first
    assert len(ctx2.notifier.sent) == 3  # page, cleared notice, page


def test_a_second_incident_on_the_same_feeder_is_paged_and_marked_for_the_agent(ctx):
    feed(ctx, 1, 4, OVERVOLTAGE_B)
    feed(ctx, 5, 4, {**MAIN_CUT_P3, "voltage": {"r": 0.0, "y": 13.9, "b": 22.0}})
    assert len(ctx.notifier.sent) == 2
    second = ctx.store.get_incident("F1", "MAIN_CUT:P3")
    assert any("another incident is open" in r and "OVERVOLTAGE at PHASE_B" in r for r in second.reasons)
    assert ctx.notifier.sent[1].tier == "rules_no_model"


def test_both_incidents_resolve_together(ctx):
    feed(ctx, 1, 4, OVERVOLTAGE_B)
    feed(ctx, 5, 4, {**MAIN_CUT_P3, "voltage": {"r": 0.0, "y": 13.9, "b": 22.0}})
    out = feed(ctx, 9, 5)
    assert out[-1].action == "resolved" and ctx.store.list_open("F1") == []


def test_an_unknown_sensor_is_ignored(ctx):
    out = process_reading(make_reading(1, MAIN_CUT_P3, thing="stranger-9"), ctx)
    assert out.action == "unknown_sensor" and ctx.notifier.sent == []
    assert ctx.store.recent_readings("stranger-9", 5) == []


def test_severity_can_rise_while_open(ctx):
    feed(ctx, 1, 4, {"voltage": {"r": 14.2, "y": 13.9, "b": 22.0}})
    assert ctx.store.list_open("F1")[0].severity == "warning"
    feed(ctx, 5, 3, {"voltage": {"r": 14.2, "y": 13.9, "b": 30.0}})
    assert ctx.store.list_open("F1")[0].severity == "major" and len(ctx.notifier.sent) == 1


def test_healthy_readings_are_sampled_but_faulty_ones_are_all_kept(ctx):
    feed(ctx, 1, 30)
    feed(ctx, 31, 5, MAIN_CUT_P3)
    rows = ctx.store.recent_readings("gridguard-node-1", 100)
    assert [r.seq for r in rows if r.rc1.code == ""] == []
    assert sum(1 for r in rows if r.rc1.code == "MAIN_CUT_POLE3") == 5
    assert sum(1 for r in rows if r.rc1.code == "LINE_HEALTHY") == 3   # seq 10, 20, 30
    assert rows[0].seq == 35                                              # newest first


# ---- failures of the notification service


def test_a_failed_page_is_retried_by_the_next_reading(ctx):
    ctx.notifier.fail_next = 1
    out = feed(ctx, 1, 2, MAIN_CUT_P3)
    with pytest.raises(RuntimeError, match="unavailable"):
        process_reading(make_reading(3, MAIN_CUT_P3), ctx)
    assert ctx.store.list_open("F1")[0].triage_state == FAILED and ctx.notifier.sent == []
    assert process_reading(make_reading(4, MAIN_CUT_P3), ctx).action == "retried"
    assert len(ctx.notifier.sent) == 1 and ctx.store.list_open("F1")[0].triage_state == SENT
    assert actions(feed(ctx, 5, 3, MAIN_CUT_P3)) == ["updated"] * 3 and len(ctx.notifier.sent) == 1


def test_it_gives_up_after_three_attempts(ctx):
    ctx.notifier.fail_next = 99
    feed(ctx, 1, 2, MAIN_CUT_P3)
    errors = 0
    for seq in range(3, 12):
        try:
            process_reading(make_reading(seq, MAIN_CUT_P3), ctx)
        except RuntimeError:
            errors += 1
    assert errors == 3 and ctx.store.list_open("F1")[0].attempts == 3


def test_a_second_invocation_cannot_page_while_the_first_holds_the_claim(ctx):
    feed(ctx, 1, 3, MAIN_CUT_P3)
    inc = ctx.store.list_open("F1")[0]
    ctx.store.set_triage("F1", inc.key, "new", None, reset_attempts=True)
    assert ctx.store.claim_triage("F1", inc.key, START_MS) is True
    assert ctx.store.claim_triage("F1", inc.key, START_MS + 1000) is False        # already claimed
    assert ctx.store.claim_triage("F1", inc.key, START_MS + 400_000) is True      # the first invocation died: retake


def test_an_update_never_resets_the_paged_state(ctx):
    feed(ctx, 1, 3, MAIN_CUT_P3)
    stale = ctx.store.list_open("F1")[0]
    stale.triage_state, stale.notification = "new", None   # what a racing writer holding old data would carry
    ctx.store.update_incident(stale)
    fresh = ctx.store.get_incident("F1", stale.key)
    assert fresh.triage_state == SENT and fresh.notification["tier"] == "rules"


# ---- the scenarios of the simulator


# (severity, tier) of every page, in order. An "info" page is the cleared notice.
EXPECTED = {
    "main_cut_p3": [("critical", "rules"), ("info", "rules")],
    "branch_cut_b1": [("major", "rules"), ("info", "rules")],
    "glitch": [],
    "overvoltage": [("warning", "rules")],
    "disagreement": [("critical", "rules_no_model"), ("info", "rules")],
    "unknown_code": [("major", "rules_no_model"), ("info", "rules")],
    "storm": [("critical", "rules_no_model"), ("info", "rules")],
    "second_fault": [("warning", "rules"), ("critical", "rules_no_model"), ("info", "rules")],
    "flapping": [("critical", "rules"), ("info", "rules"), ("critical", "rules_no_model")],
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_scenarios_without_a_model(name, ctx):
    run(name, ctx)
    assert [(p.severity, p.tier) for p in ctx.notifier.sent] == EXPECTED[name]


def test_the_rules_alone_handle_the_common_cases_so_the_model_is_not_needed():
    for name in ("main_cut_p3", "branch_cut_b1", "overvoltage"):
        c = make_context("memory")
        run(name, c)
        assert all(p.tier == "rules" for p in c.notifier.sent)


def test_the_share_of_pages_that_needed_more_than_rules_is_what_the_readme_says():
    """README and assets/ladder.svg: the rules wrote 12 of the 17 pages, the other five were the unclear cases."""
    tiers = []
    for name in EXPECTED:
        c = make_context("memory")
        run(name, c)
        tiers += [p.tier for p in c.notifier.sent]
    assert len(tiers) == 17 and tiers.count("rules") == 12 and tiers.count("rules_no_model") == 5


def test_scenario_readings_are_deterministic():
    assert [r.to_dict() for r in readings("storm")] == [r.to_dict() for r in readings("storm")]
    assert readings("main_cut_p3")[0].received_ms == START_MS + 1000
