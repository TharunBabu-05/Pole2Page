import pytest
from fakes import make_reading

from pole2page.faults import (RANK, SEVERITIES, Observation, classify, downstream, subject_for, template_dispatch)
from pole2page.sim import BRANCH_CUT_B1, MAIN_CUT_P3, SECTION_2_CUT
from pole2page.topology import load_topology

F1 = load_topology().feeders["F1"]


def cls(overrides=None, seq=1):
    return classify(make_reading(seq, overrides), F1)


def codes(c):
    return [(o.kind, o.location, o.severity) for o in c.observations]


def test_healthy_reading_has_no_observations():
    c = cls()
    assert c.primary is None and c.observations == [] and c.reasons == []


@pytest.mark.parametrize("code, pole, kind, location, severity", [
    ("MAIN_CUT_POLE3", 3, "MAIN_CUT", "P3", "critical"),
    ("MAIN_CUT_POLE4_BR_OFF", 4, "MAIN_CUT", "P4", "critical"),
    ("MAIN_CUT_POLE4_BR_ACTIVE", 4, "MAIN_CUT", "P4", "critical"),
    ("BRANCH_CUT_B1", 4, "BRANCH_CUT", "B1", "major"),
    ("BRANCH_OPEN_POLE5", 5, "BRANCH_OPEN", "P5", "warning"),
])
def test_every_code_the_firmware_reports(code, pole, kind, location, severity):
    c = cls({"rc1": {"code": code, "pole": pole, "distance_m": 1.0, "rc_time_ms": 2.0}})
    assert codes(c)[0] == (kind, location, severity) and c.reasons == []
    assert c.primary.evidence["code"] == code and c.primary.source == "device"


def test_channel_two_section_cut():
    c = cls(SECTION_2_CUT)
    assert (c.primary.kind, c.primary.location, c.primary.severity) == ("SECTION_CUT", "S2", "critical")
    assert "between P2 and P3" in c.primary.summary


def test_electrical_phase_loss_is_found_next_to_the_device_code():
    c = cls(MAIN_CUT_P3)
    assert codes(c) == [("MAIN_CUT", "P3", "critical"), ("PHASE_LOSS", "PHASE_R", "critical")]
    assert c.reasons == []


def test_primary_prefers_the_device_when_severities_tie():
    assert cls(MAIN_CUT_P3).primary.source == "device"


def test_phase_loss_without_a_device_fault_asks_for_help():
    c = cls({"voltage": {"r": 14.2, "y": 0.0, "b": 15.1}, "current": {"r": 0.82, "y": 0.0, "b": 0.79}})
    assert codes(c) == [("PHASE_LOSS", "PHASE_Y", "critical")]
    assert c.reasons == ["current is missing on a phase but the sensor node reports no fault"]


def test_no_phase_loss_when_every_phase_is_quiet():
    assert cls({"current": {"r": 0.0, "y": 0.0, "b": 0.0}, "voltage": {"r": 0.0, "y": 0.0, "b": 0.0}}).primary is None


@pytest.mark.parametrize("volts, kind, severity", [
    (11.0, "UNDERVOLTAGE", "warning"), (6.0, "UNDERVOLTAGE", "major"), (21.0, "OVERVOLTAGE", "warning"), (30.0, "OVERVOLTAGE", "major"),
])
def test_voltage_checks(volts, kind, severity):
    c = cls({"voltage": {"r": 14.2, "y": 13.9, "b": volts}})
    assert codes(c) == [(kind, "PHASE_B", severity)]
    assert c.primary.evidence["voltage_v"] == volts


def test_voltage_is_ignored_on_a_dead_phase():
    assert cls({"voltage": {"r": 0.0, "y": 13.9, "b": 15.1}, "current": {"r": 0.0, "y": 0.0, "b": 0.0}}).primary is None


def test_current_imbalance():
    c = cls({"current": {"r": 0.9, "y": 0.5, "b": 0.8}})
    assert codes(c) == [("CURRENT_IMBALANCE", "F1", "warning")]
    assert cls({"current": {"r": 0.9, "y": 0.7, "b": 0.8}}).primary is None


def test_unknown_code_is_major_and_asks_for_help():
    c = cls({"rc1": {"code": "TAMPER_DETECTED", "pole": 0, "distance_m": 0, "rc_time_ms": 0}})
    assert codes(c) == [("UNKNOWN_CODE", "RC1", "major")] and "unknown device code TAMPER_DETECTED on rc1" in c.reasons[0]
    c = cls({"rc2": {"code": "NEW_CODE", "pole": 0, "distance_m": 0, "rc_time_ms": 0}})
    assert c.primary.location == "RC2"


def test_code_and_pole_that_disagree_ask_for_help():
    c = cls({"rc1": {"code": "MAIN_CUT_POLE3", "pole": 5, "distance_m": 1.0, "rc_time_ms": 2.0}})
    assert c.primary.location == "P3" and any("disagrees with the reported pole 5" in r for r in c.reasons)


def test_a_section_that_does_not_exist_asks_for_help():
    c = cls({"rc2": {"code": "CUT_DETECTED", "pole": 9, "distance_m": 1.0, "rc_time_ms": 2.0}})
    assert c.primary.location == "S8" and any("not on feeder F1" in r for r in c.reasons)
    c = cls({"rc2": {"code": "CUT_DETECTED", "pole": 1, "distance_m": 1.0, "rc_time_ms": 2.0}})
    assert c.primary.location == "S0" and c.reasons


def test_faults_at_two_locations_in_one_reading_ask_for_help():
    both = {**SECTION_2_CUT, "rc1": {"code": "MAIN_CUT_POLE4_BR_ACTIVE", "pole": 4, "distance_m": 2.1, "rc_time_ms": 8.0}}
    c = cls(both)
    assert "the sensor node reports faults at more than one location" in c.reasons


def test_ordering_is_deterministic_and_most_severe_first():
    c = cls({**BRANCH_CUT_B1, "voltage": {"r": 14.2, "y": 13.9, "b": 30.0}})
    assert [RANK[o.severity] for o in c.observations] == sorted((RANK[o.severity] for o in c.observations), reverse=True)
    assert cls({**BRANCH_CUT_B1}).primary.kind == "BRANCH_CUT"


def test_observation_key_and_round_trip():
    o = cls(MAIN_CUT_P3).primary
    assert o.key == "MAIN_CUT:P3" and Observation.from_dict(o.to_dict()) == o


def test_downstream_locations():
    assert downstream(F1, "P3") == ["P4", "P5", "B1"]
    assert downstream(F1, "S2") == ["P3", "P4", "P5", "B1"]
    assert downstream(F1, "P5") == [] and downstream(F1, "PHASE_R") == [] and downstream(F1, "B1") == []


def test_template_dispatch_for_a_cut():
    c = cls(MAIN_CUT_P3)
    d = template_dispatch(c.primary, c.observations[1:], F1)
    assert d.severity == "critical" and d.location == "P3"
    assert "Likely without supply: P4, P5, B1." in d.message and "about 1.6 m" in d.message
    assert [a["action"] for a in d.actions] == ["dispatch_crew", "request_isolation_review"]


def test_template_dispatch_for_a_branch_still_energized():
    c = cls({"rc1": {"code": "MAIN_CUT_POLE4_BR_ACTIVE", "pole": 4, "distance_m": 2.1, "rc_time_ms": 8.0}})
    assert "Branch B1 may still be energized" in template_dispatch(c.primary, [], F1).message


@pytest.mark.parametrize("overrides, action", [({"voltage": {"r": 14.2, "y": 13.9, "b": 21.0}}, "inspect_location"), (BRANCH_CUT_B1, "dispatch_crew")])
def test_template_actions_follow_the_severity(overrides, action):
    c = cls(overrides)
    assert template_dispatch(c.primary, [], F1).actions[0]["action"] == action


def test_subject_is_one_ascii_line():
    c = cls(MAIN_CUT_P3)
    s = subject_for("critical", F1, c.primary)
    assert s == "[CRITICAL] F1: main line cut at P3"
    long = Observation("X", "X", "P1", "major", "é\nvery " * 40, "device")
    out = subject_for("major", F1, long)
    assert len(out) <= 98 and "\n" not in out and out.isascii()


def test_severity_scale():
    assert SEVERITIES == ["info", "warning", "major", "critical"] and RANK["critical"] == 3
