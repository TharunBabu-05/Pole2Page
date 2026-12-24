import pytest
from fakes import make_context, make_reading

from pole2page.agent import BedrockAgent
from pole2page.config import Config
from pole2page.engine import process_reading
from pole2page.incidents import SENT
from pole2page.scripted import ScriptedModel
from pole2page.sim import MAIN_CUT_P3, OVERVOLTAGE_B, START_MS, run

BOTH = {**MAIN_CUT_P3, "voltage": {"r": 0.0, "y": 13.9, "b": 22.0}}


def agent(mode="good"):
    return BedrockAgent(ScriptedModel(mode), "scripted-stand-in")


def second_incident(ctx):
    for seq in range(1, 5):
        process_reading(make_reading(seq, OVERVOLTAGE_B), ctx)
    for seq in range(5, 9):
        process_reading(make_reading(seq, BOTH), ctx)
    return ctx.notifier.sent[-1], ctx.store.get_incident("F1", "MAIN_CUT:P3")


@pytest.mark.parametrize("kind", ["memory", "dynamo"])
def test_the_model_is_used_only_when_the_rules_ask_for_it(kind):
    model = ScriptedModel()
    ctx = make_context(kind, agent=BedrockAgent(model, "scripted-stand-in"))
    run("main_cut_p3", ctx)
    assert model.calls == 0 and all(p.tier == "rules" for p in ctx.notifier.sent)
    run("storm", make_context(kind, agent=BedrockAgent(model, "scripted-stand-in")))
    assert model.calls == 2


@pytest.mark.parametrize("kind", ["memory", "dynamo"])
def test_an_accepted_draft_is_sent_with_its_provenance(kind):
    ctx = make_context(kind, agent=agent())
    page, incident = second_incident(ctx)
    assert page.tier == "agent" and "Source: agent (scripted-stand-in), checked by the safety gate" in page.body
    note = incident.notification
    assert note["gate"] == {"ok": True, "violations": []} and note["model"]["turns"] == 2
    assert note["model"]["usage"]["totalTokens"] == 4200 and note["error"] is None
    assert [s["tool"] for s in note["transcript"]][-1] == "submit_dispatch"
    assert incident.triage_state == SENT and page.body.splitlines()[-1].startswith("SAFETY:")
    assert "Also open on this feeder: OVERVOLTAGE at PHASE_B." in page.body


@pytest.mark.parametrize("mode, rule", [
    ("invented_number", "number: 47"), ("unsafe", "safety claim"), ("switching", "switching"),
    ("moved_location", "not the location the rules found"), ("low_severity", "below the rules' minimum"),
])
def test_a_rejected_draft_falls_back_to_the_rules_and_keeps_the_evidence(mode, rule):
    ctx = make_context("memory", agent=agent(mode))
    page, incident = second_incident(ctx)
    assert page.tier == "rules_after_gate_rejected_draft" and page.severity == "critical"
    assert "47 V" not in page.body and "safe to approach" not in page.body and "Open the breaker" not in page.body
    assert "Source: rules (after gate rejected draft)" in page.body
    note = incident.notification
    assert note["gate"]["ok"] is False and any(rule in v for v in note["gate"]["violations"])
    assert note["rejected_draft"]["location"] in ("P3", "P1") and note["model"]["turns"] == 2


@pytest.mark.parametrize("mode, fragment", [("fails", "scripted model failure"), ("never_submits", "ended without submitting")])
def test_a_failing_model_never_stops_the_page(mode, fragment):
    ctx = make_context("memory", agent=agent(mode))
    page, incident = second_incident(ctx)
    assert page.tier == "rules_after_model_failed" and fragment in incident.notification["error"]
    assert "Likely without supply" in page.body


def test_the_hourly_budget_is_a_hard_limit():
    model = ScriptedModel()
    ctx = make_context("memory", agent=BedrockAgent(model, "scripted-stand-in"), config=Config(model_calls_per_hour=1))
    run("storm", ctx)
    run("unknown_code", ctx)
    pages = [p for p in ctx.notifier.sent if p.severity != "info"]
    assert model.calls == 2 and [p.tier for p in pages] == ["agent", "rules_over_budget"]


def test_a_budget_of_zero_disables_the_model():
    model = ScriptedModel()
    ctx = make_context("memory", agent=BedrockAgent(model, "scripted-stand-in"), config=Config(model_calls_per_hour=0))
    run("storm", ctx)
    assert model.calls == 0 and ctx.notifier.sent[0].tier == "rules_over_budget"


def test_without_an_agent_the_tier_says_so():
    ctx = make_context("memory")
    page, _ = second_incident(ctx)
    assert page.tier == "rules_no_model" and "Source: rules (no model)" in page.body


def test_the_budget_counts_per_hour():
    ctx = make_context("memory")
    assert [ctx.store.bump_model_calls(100) for _ in range(3)] == [1, 2, 3] and ctx.store.bump_model_calls(101) == 1


def test_every_scenario_page_ends_with_the_safety_footer_whatever_the_tier():
    for mode in ("good", "unsafe", "fails"):
        for name in ("storm", "disagreement", "unknown_code", "main_cut_p3"):
            ctx = make_context("memory", agent=agent(mode))
            run(name, ctx)
            assert ctx.notifier.sent and all(p.body.rstrip().endswith("isolation.") for p in ctx.notifier.sent), (mode, name)


def test_no_page_ever_contains_a_switching_instruction_or_a_safety_claim():
    from pole2page.gate import SAFETY_CLAIM, SWITCHING
    for mode in ("good", "invented_number", "unsafe", "switching", "moved_location", "low_severity"):
        ctx = make_context("memory", agent=agent(mode))
        for name in ("storm", "disagreement", "unknown_code", "second_fault", "flapping"):
            run(name, ctx)
        for p in ctx.notifier.sent:
            assert not SWITCHING.search(p.body) and not SAFETY_CLAIM.search(p.body), (mode, p.body)


def test_the_severity_of_a_page_is_never_below_the_rules():
    from pole2page.faults import RANK
    for mode in ("good", "low_severity"):
        ctx = make_context("memory", agent=agent(mode))
        page, incident = second_incident(ctx)
        assert RANK[page.severity] >= RANK[incident.severity]
