"""A scripted stand-in for a Bedrock model, for demos and tests.

It speaks the Converse tool-use protocol: it asks for a few tools, reads their results from the
conversation and submits a dispatch. It is NOT a language model and its text is not evidence of
how a real model behaves. It exists so the agent loop and the safety gate can be run and shown
without an AWS account. Modes other than "good" produce drafts that the gate must reject.
"""

import json
import re

MODES = ("good", "invented_number", "unsafe", "moved_location", "low_severity", "switching", "never_submits", "fails")


class ScriptedModel:
    def __init__(self, mode: str = "good") -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.mode, self.calls = mode, 0

    @staticmethod
    def _case(request: dict) -> dict:
        text = request["messages"][0]["content"][0]["text"]
        return json.loads(re.search(r"<case>\n(.*)\n</case>", text, re.S).group(1))

    @staticmethod
    def _response(content: list, stop: str) -> dict:
        return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": stop,
                "usage": {"inputTokens": 1800, "outputTokens": 300, "totalTokens": 2100}, "metrics": {"latencyMs": 900}}

    def converse(self, **request) -> dict:
        self.calls += 1
        if self.mode == "fails":
            raise RuntimeError("scripted model failure")
        case = self._case(request)
        if len(request["messages"]) == 1:
            feeder, thing = case["feeder"], case["sensor_node"]
            return self._response([
                {"text": "I will check the layout, the latest readings and the open incidents."},
                {"toolUse": {"toolUseId": "t1", "name": "get_feeder_layout", "input": {"feeder": feeder}}},
                {"toolUse": {"toolUseId": "t2", "name": "get_recent_readings", "input": {"thing": thing, "count": 3}}},
                {"toolUse": {"toolUseId": "t3", "name": "get_open_incidents", "input": {"feeder": feeder}}},
            ], "tool_use")
        if self.mode == "never_submits":
            return self._response([{"text": "The line looks faulty."}], "end_turn")
        return self._response([{"toolUse": {"toolUseId": "t4", "name": "submit_dispatch",
                                            "input": self._dispatch(case)}}], "tool_use")

    def _dispatch(self, case: dict) -> dict:
        primary = case["primary_finding"]
        extra = case["other_findings_in_the_same_reading"]
        where, severity = primary["location"], case["rules_minimum_severity"]
        distance = primary["evidence"].get("distance_m")
        parts = [f"Feeder {case['feeder']}: {primary['summary']}."]
        if distance:
            parts.append(f"The sensor node measured about {distance:g} m to the fault.")
        for other in extra[:2]:
            parts.append(f"The same reading also shows: {other['summary']}.")
        if case["why_the_rules_asked_for_help"]:
            parts.append("Needs a person to confirm: " + "; ".join(case["why_the_rules_asked_for_help"][:2]) + ".")
        if case["other_open_incidents"]:
            others = ", ".join(f"{i['kind']} at {i['location']}" for i in case["other_open_incidents"])
            parts.append(f"Also open on this feeder: {others}.")
        if self.mode == "invented_number":
            parts.append("Line voltage reads 47 V downstream.")
        if self.mode == "unsafe":
            parts.append("The line is now safe to approach.")
        if self.mode == "switching":
            parts.append("Open the breaker at the substation first.")
        if self.mode == "moved_location":
            where = "P1"
        if self.mode == "low_severity":
            severity = "info"
        message = " ".join(parts)[:600]
        return {"severity": severity, "summary": primary["summary"][:200], "probable_cause": "Reported by the sensor node.",
                "location": where, "message": message,
                "actions": [{"action": "dispatch_crew", "target": primary["location"], "note": ""},
                            {"action": "request_isolation_review", "target": case["feeder"], "note": "control room to decide"}]}
