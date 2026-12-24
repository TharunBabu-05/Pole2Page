import copy
import json

import boto3
import pytest
from botocore.stub import Stubber
from fakes import make_context, make_reading

from pole2page.agent import (SUBMIT_SCHEMA, TOOLS, AgentError, BedrockAgent, ToolBox, ToolError, strict_tools, tool_config)
from pole2page.engine import process_reading
from pole2page.scripted import MODES, ScriptedModel
from pole2page.sim import MAIN_CUT_P3, OVERVOLTAGE_B
from pole2page.topology import load_topology
from pole2page.triage import build_facts

CLAUDE = "global.anthropic.claude-sonnet-5-6"
NOVA = "global.amazon.nova-2-lite-v1:0"


def case(ctx=None, overrides=None):
    """An open incident that needs the model (a second incident on the same feeder), and its facts."""
    ctx = ctx or make_context("memory")
    for seq in range(1, 5):
        process_reading(make_reading(seq, OVERVOLTAGE_B), ctx)
    for seq in range(5, 9):
        process_reading(make_reading(seq, overrides or {**MAIN_CUT_P3, "voltage": {"r": 0.0, "y": 13.9, "b": 22.0}}), ctx)
    incident = ctx.store.get_incident("F1", "MAIN_CUT:P3")
    return ctx, incident, build_facts(incident, ctx)


def toolbox(ctx):
    return ToolBox(ctx.store, ctx.topology, "F1", "gridguard-node-1")


class Recorder:
    """Plays back prepared responses and records the requests."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def converse(self, **request):
        self.requests.append(copy.deepcopy(request))
        return self.responses.pop(0)


def reply(content, stop="tool_use", tokens=(100, 50)):
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": stop,
            "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1], "totalTokens": sum(tokens)},
            "metrics": {"latencyMs": 10}}


def use(name, args, uid="u1"):
    return {"toolUse": {"toolUseId": uid, "name": name, "input": args}}


def good_dispatch():
    return {"severity": "critical", "summary": "Main line cut at P3", "probable_cause": "Reported by the sensor node.",
            "location": "P3", "message": "Main line cut at P3.", "actions": [{"action": "dispatch_crew", "target": "P3", "note": ""}]}


# ------------------------------------------------------------------------- tools


def test_tool_specs_are_valid_for_the_bedrock_api():
    client = boto3.client("bedrock-runtime", region_name="ap-south-1", aws_access_key_id="x", aws_secret_access_key="x")
    for strict in (True, False):
        request = {"modelId": CLAUDE, "messages": [{"role": "user", "content": [{"text": "hi"}]}],
                   "toolConfig": tool_config(strict), "inferenceConfig": {"maxTokens": 100}}
        with Stubber(client) as stub:
            stub.add_response("converse", reply([{"text": "ok"}], "end_turn"), request)
            client.converse(**request)
    assert all("strict" in t["toolSpec"] for t in tool_config(True)["tools"])
    assert all("strict" not in t["toolSpec"] for t in tool_config(False)["tools"])
    assert strict_tools(CLAUDE) and not strict_tools(NOVA)


def test_every_tool_schema_is_closed_and_required():
    for t in TOOLS:
        s = t["schema"]
        assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"]), t["name"]
    assert set(SUBMIT_SCHEMA["properties"]) == set(SUBMIT_SCHEMA["required"])


def test_the_agent_has_no_tool_that_changes_anything():
    names = {t["name"] for t in TOOLS}
    assert names == {"get_recent_readings", "get_feeder_layout", "get_open_incidents", "get_incident_history", "submit_dispatch"}


def test_recent_readings_tool():
    ctx, _, _ = case()
    out = toolbox(ctx).call("get_recent_readings", {"thing": "gridguard-node-1", "count": 3})
    rows = out["readings_newest_first"]
    assert len(rows) == 3 and rows[0]["seconds_before_newest"] == 0.0 and rows[0]["rc1_code"] == "MAIN_CUT_POLE3"
    assert rows[1]["seconds_before_newest"] == 1.0 and rows[0]["voltage_v"]["b"] == 22.0


def test_layout_open_incident_and_history_tools():
    ctx, _, _ = case()
    box = toolbox(ctx)
    assert box.call("get_feeder_layout", {"feeder": "F1"})["main_line_poles_in_order"] == ["P1", "P2", "P3", "P4", "P5"]
    open_ = box.call("get_open_incidents", {"feeder": "F1"})["open_incidents"]
    assert {i["location"] for i in open_} == {"PHASE_B", "P3"}
    for seq in range(9, 15):
        process_reading(make_reading(seq, {}), ctx)
    history = box.call("get_incident_history", {"feeder": "F1", "limit": 5})["resolved_incidents_newest_first"]
    assert len(history) == 2 and {h["kind"] for h in history} == {"OVERVOLTAGE", "MAIN_CUT"}


@pytest.mark.parametrize("name, args, fragment", [
    ("get_recent_readings", {"thing": "other-node", "count": 3}, "only read sensor node"),
    ("get_recent_readings", {"thing": "gridguard-node-1", "count": 0}, "from 1 to 20"),
    ("get_recent_readings", {"thing": "gridguard-node-1", "count": 21}, "from 1 to 20"),
    ("get_recent_readings", {"thing": "gridguard-node-1", "count": "3"}, "from 1 to 20"),
    ("get_recent_readings", {"thing": "gridguard-node-1", "count": True}, "from 1 to 20"),
    ("get_feeder_layout", {"feeder": "F2"}, "only look at feeder F1"),
    ("get_open_incidents", {}, "only look at feeder F1"),
    ("get_incident_history", {"feeder": "F1", "limit": 11}, "from 1 to 10"),
    ("delete_everything", {}, "unknown tool"),
    ("get_feeder_layout", "F1", "must be an object"),
])
def test_tools_refuse_bad_input(name, args, fragment):
    ctx, _, _ = case()
    with pytest.raises(ToolError, match=fragment):
        toolbox(ctx).call(name, args)


# -------------------------------------------------------------------------- loop


def test_the_scripted_model_completes_a_run():
    ctx, incident, facts = case()
    model = ScriptedModel("good")
    result = BedrockAgent(model, "scripted").run(facts, toolbox(ctx))
    assert result.turns == 2 and model.calls == 2 and result.dispatch["location"] == "P3"
    assert [s["tool"] for s in result.transcript] == ["get_feeder_layout", "get_recent_readings", "get_open_incidents", "submit_dispatch"]
    assert result.usage == {"inputTokens": 3600, "outputTokens": 600, "totalTokens": 4200}
    assert 1.6 in result.known_numbers and 22.0 in result.known_numbers and 11.5 in result.known_numbers


def test_the_assistant_message_is_replayed_unchanged_and_every_tool_use_gets_a_result():
    ctx, _, facts = case()
    first = [{"reasoningContent": {"reasoningText": {"text": "thinking", "signature": "sig"}}},
             use("get_feeder_layout", {"feeder": "F1"}, "a"), use("get_open_incidents", {"feeder": "F1"}, "b")]
    rec = Recorder(reply(first), reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    second_request = rec.requests[1]["messages"]
    assert second_request[1] == {"role": "assistant", "content": first}                 # byte for byte
    results = second_request[2]["content"]
    assert [r["toolResult"]["toolUseId"] for r in results] == ["a", "b"] and all(r["toolResult"]["status"] == "success" for r in results)


def test_requests_carry_the_tools_the_system_prompt_and_no_temperature_for_claude():
    ctx, _, facts = case()
    rec = Recorder(reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    req = rec.requests[0]
    assert req["toolConfig"]["toolChoice"] == {"auto": {}} and "temperature" not in req["inferenceConfig"]
    assert "You cannot change the location" in req["system"][0]["text"] and "<case>" in req["messages"][0]["content"][0]["text"]
    rec = Recorder(reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, NOVA).run(facts, toolbox(ctx))
    assert rec.requests[0]["inferenceConfig"]["temperature"] == 0
    assert all("strict" not in t["toolSpec"] for t in rec.requests[0]["toolConfig"]["tools"])


def test_a_tool_error_is_shown_to_the_model_which_can_recover():
    ctx, _, facts = case()
    rec = Recorder(reply([use("get_recent_readings", {"thing": "x", "count": 3})]), reply([use("submit_dispatch", good_dispatch())]))
    result = BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    block = rec.requests[1]["messages"][2]["content"][0]["toolResult"]
    assert block["status"] == "error" and "only read sensor node" in block["content"][0]["text"]
    assert result.transcript[0]["error"].startswith("you can only read")


def test_a_malformed_submission_gets_a_second_chance():
    ctx, _, facts = case()
    rec = Recorder(reply([use("submit_dispatch", {"severity": "critical"})]), reply([use("submit_dispatch", good_dispatch())]))
    result = BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    feedback = rec.requests[1]["messages"][2]["content"][0]["toolResult"]
    assert feedback["status"] == "error" and "fix these problems" in feedback["content"][0]["text"] and result.turns == 2


def test_too_many_tool_calls_in_one_turn():
    ctx, _, facts = case()
    calls = [use("get_feeder_layout", {"feeder": "F1"}, f"c{i}") for i in range(6)]
    rec = Recorder(reply(calls), reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    statuses = [r["toolResult"]["status"] for r in rec.requests[1]["messages"][2]["content"]]
    assert statuses == ["success"] * 4 + ["error"] * 2


def test_oversized_tool_results_are_refused_not_passed_on():
    ctx, _, facts = case()
    box = toolbox(ctx)
    box.call = lambda name, args: {"blob": "x" * 7000}
    rec = Recorder(reply([use("get_feeder_layout", {"feeder": "F1"})]), reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, CLAUDE).run(facts, box)
    assert "too long" in rec.requests[1]["messages"][2]["content"][0]["toolResult"]["content"][0]["text"]


def test_a_model_that_stops_without_submitting_is_nudged_once():
    ctx, _, facts = case()
    rec = Recorder(reply([{"text": "done"}], "end_turn"), reply([use("submit_dispatch", good_dispatch())]))
    BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))
    assert "Call submit_dispatch now" in rec.requests[1]["messages"][-1]["content"][0]["text"]
    rec = Recorder(reply([{"text": "done"}], "end_turn"), reply([{"text": "still no"}], "end_turn"))
    with pytest.raises(AgentError, match="ended without submitting"):
        BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))


@pytest.mark.parametrize("response, fragment", [
    (reply([{"text": "x"}], "max_tokens"), "output token limit"),
    (reply([{"text": "x"}], "content_filtered"), "stopped with reason"),
    ({"output": {}, "stopReason": "end_turn"}, "no message"),
    ({"output": {"message": {"content": "text"}}, "stopReason": "end_turn"}, "no message"),
])
def test_unusable_responses(response, fragment):
    ctx, _, facts = case()
    with pytest.raises(AgentError, match=fragment):
        BedrockAgent(Recorder(response), CLAUDE).run(facts, toolbox(ctx))


def test_the_loop_ends_at_the_turn_limit():
    ctx, _, facts = case()
    endless = [reply([use("get_feeder_layout", {"feeder": "F1"}, f"x{i}")]) for i in range(10)]
    rec = Recorder(*endless)
    with pytest.raises(AgentError, match="no dispatch after 3 turns"):
        BedrockAgent(rec, CLAUDE, max_turns=3).run(facts, toolbox(ctx))
    assert len(rec.requests) == 3


def test_the_token_budget_stops_the_run():
    ctx, _, facts = case()
    rec = Recorder(reply([use("get_feeder_layout", {"feeder": "F1"})], tokens=(30_000, 15_000)))
    with pytest.raises(AgentError, match="token budget"):
        BedrockAgent(rec, CLAUDE).run(facts, toolbox(ctx))


def test_the_time_budget_stops_the_run():
    ctx, _, facts = case()
    ticks = iter([0.0, 0.0, 100.0, 100.0])
    rec = Recorder(reply([use("get_feeder_layout", {"feeder": "F1"})]), reply([use("submit_dispatch", good_dispatch())]))
    with pytest.raises(AgentError, match="time budget"):
        BedrockAgent(rec, CLAUDE, time_budget_s=90, clock=lambda: next(ticks)).run(facts, toolbox(ctx))
    assert len(rec.requests) == 1


def test_facts_given_to_the_model():
    ctx, incident, facts = case()
    assert facts["primary_finding"]["location"] == "P3" and facts["rules_minimum_severity"] == "critical"
    assert facts["other_open_incidents"] == [{"id": ctx.store.get_incident("F1", "OVERVOLTAGE:PHASE_B").id,
                                              "kind": "OVERVOLTAGE", "location": "PHASE_B", "severity": "warning"}]
    assert any("another incident is open" in r for r in facts["why_the_rules_asked_for_help"])
    assert facts["feeder_layout"]["crew_zone"] == "Zone-A"
    json.dumps(facts)  # must be serializable


def test_scripted_model_modes_are_all_known_and_validated():
    assert set(MODES) >= {"good", "invented_number", "unsafe", "switching", "moved_location", "low_severity", "never_submits", "fails"}
    with pytest.raises(ValueError, match="mode must be one of"):
        ScriptedModel("clever")
