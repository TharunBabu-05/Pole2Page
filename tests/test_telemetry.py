import base64
import copy
import json

import pytest

from pole2page.sim import HEALTHY, build_payload
from pole2page.telemetry import MAX_PAYLOAD_BYTES, TelemetryError, decode_iot_event, parse_telemetry

NOW = 1_767_225_600_000


def good(**changes):
    payload = build_payload({}, 7)
    payload.update(changes)
    return payload


def problems_of(payload, thing="gridguard-node-1"):
    with pytest.raises(TelemetryError) as err:
        parse_telemetry(payload, thing=thing, received_ms=NOW)
    return err.value.problems


def test_valid_payload_in_every_form():
    payload = good()
    for form in (payload, json.dumps(payload), json.dumps(payload).encode()):
        r = parse_telemetry(form, thing="gridguard-node-1", received_ms=NOW)
        assert (r.thing, r.seq, r.uptime_ms, r.received_ms) == ("gridguard-node-1", 7, 7000, NOW)
        assert r.voltage == HEALTHY["voltage"] and r.current["b"] == 0.79
        assert r.relay == {"r": False, "y": False, "b": False}
        assert r.rc1.code == "LINE_HEALTHY" and r.rc2.code == ""


def test_round_trip_through_a_dict():
    r = parse_telemetry(good(), thing="gridguard-node-1", received_ms=NOW)
    from pole2page.telemetry import Reading
    assert Reading.from_dict(json.loads(json.dumps(r.to_dict()))) == r


def test_optional_parts_may_be_left_out():
    payload = good()
    payload.pop("relay", None)
    del payload["rc2"]
    r = parse_telemetry(payload, thing="gridguard-node-1", received_ms=NOW)
    assert r.rc2.code == "" and r.relay["r"] is False


@pytest.mark.parametrize("change, fragment", [
    ({"v": 2}, "v must be 1"),
    ({"seq": -1}, "seq must be"), ({"seq": 2**32}, "seq must be"), ({"seq": 1.5}, "seq must be"), ({"seq": True}, "seq must be"),
    ({"uptime_ms": "5"}, "uptime_ms"), ({"uptime_ms": 2**64}, "uptime_ms"), ({"uptime_ms": -1}, "uptime_ms"),
    ({"rc1": {"code": "MAIN_CUT\n"}}, "rc1.code"),
    ({"voltage": {"r": 1, "y": 2}}, "voltage must be an object with exactly"),
    ({"voltage": {"r": 1, "y": 2, "b": 3, "n": 4}}, "voltage must be an object with exactly"),
    ({"voltage": {"r": -1, "y": 2, "b": 3}}, "voltage.r"), ({"voltage": {"r": 1001, "y": 2, "b": 3}}, "voltage.r"),
    ({"current": {"r": "1", "y": 2, "b": 3}}, "current.r"), ({"current": {"r": float("nan"), "y": 2, "b": 3}}, "current.r"),
    ({"current": {"r": float("inf"), "y": 2, "b": 3}}, "current.r"), ({"current": {"r": True, "y": 2, "b": 3}}, "current.r"),
    ({"relay": {"r": 1, "y": 0, "b": 0}}, "relay must be"), ({"relay": [True]}, "relay must be"),
    ({"rc1": {"code": "lower"}}, "rc1.code"), ({"rc1": {"code": "A" * 41}}, "rc1.code"), ({"rc1": {"code": 5}}, "rc1.code"),
    ({"rc1": {"code": "X", "pole": 100}}, "rc1.pole"), ({"rc1": {"code": "X", "pole": 1.5}}, "rc1.pole"),
    ({"rc1": {"code": "X", "distance_m": -1}}, "rc1.distance_m"), ({"rc1": {"code": "X", "rc_time_ms": 1e9}}, "rc1.rc_time_ms"),
    ({"rc1": {"code": "X", "extra": 1}}, "rc1 must be an object"), ({"rc2": "none"}, "rc2 must be an object"),
    ({"surprise": 1}, "unknown fields: surprise"),
])
def test_rejected_payloads(change, fragment):
    assert any(fragment in p for p in problems_of(good(**change)))


def test_missing_fields_are_all_reported_at_once():
    problems = problems_of({"v": 1})
    assert len(problems) >= 4 and any("seq" in p for p in problems) and any("voltage" in p for p in problems)


@pytest.mark.parametrize("raw, fragment", [
    (b"not json", "not valid JSON"), (b"\xff\xfe", "not valid JSON"), (b"[1,2]", "must be a JSON object"),
    (b"null", "must be a JSON object"), (b" " * (MAX_PAYLOAD_BYTES + 1), "larger than"),
])
def test_unreadable_messages(raw, fragment):
    assert any(fragment in p for p in problems_of(raw))


@pytest.mark.parametrize("thing", ["", "a b", "x" * 65, "node/1", "node\n", None, 5, "node#"])
def test_bad_sender_names(thing):
    assert problems_of(good(), thing=thing) == ["the sender name is missing or malformed"]


def test_input_is_not_modified():
    payload = good()
    before = copy.deepcopy(payload)
    parse_telemetry(payload, thing="gridguard-node-1", received_ms=NOW)
    assert payload == before


# ------------------------------------------------------------------- the IoT rule event


def event(payload=None, **changes):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload or good()).encode()
    e = {"thing": "gridguard-node-1", "received_ms": NOW, "payload_b64": base64.b64encode(raw).decode()}
    e.update(changes)
    return e


def test_event_decoding():
    thing, received, raw = decode_iot_event(event())
    assert (thing, received) == ("gridguard-node-1", NOW) and json.loads(raw)["seq"] == 7


def test_a_thing_name_inside_the_payload_cannot_replace_the_sender():
    spoof = good(thing="gridguard-node-2")
    assert any("unknown fields: thing" in p for p in problems_of(spoof))
    thing, _, raw = decode_iot_event(event(spoof))
    assert thing == "gridguard-node-1"
    assert any("unknown fields" in p for p in problems_of(raw))


@pytest.mark.parametrize("bad", [
    None, [], "x", {"thing": "a b", "received_ms": NOW, "payload_b64": ""}, {"received_ms": NOW, "payload_b64": "e30="},
    event(received_ms=0), event(received_ms="1"), event(received_ms=True), event(payload_b64=5), event(payload_b64="!!!"),
    event(payload_b64="A" * (MAX_PAYLOAD_BYTES * 2 + 1)),
])
def test_bad_events(bad):
    with pytest.raises(TelemetryError):
        decode_iot_event(bad)
