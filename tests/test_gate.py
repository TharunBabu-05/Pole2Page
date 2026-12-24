import copy

import pytest

from pole2page.gate import check_dispatch, numbers_in, shape_problems
from pole2page.faults import Observation
from pole2page.topology import load_topology

F1 = load_topology().feeders["F1"]
PRIMARY = Observation("MAIN_CUT", "MAIN_CUT_POLE3", "P3", "critical", "main line cut at P3", "device",
                      {"distance_m": 1.6, "rc_time_ms": 1.9, "current_a": {"r": 0.0, "y": 0.8}, "voltage_v": {"b": 15.1}})
KNOWN = numbers_in({"e": PRIMARY.evidence, "nominal": [11.5, 20.5]})

GOOD = {
    "severity": "critical", "summary": "Main line cut at P3", "probable_cause": "High-impedance break reported by the sensor node.",
    "location": "P3", "message": "Main line cut at P3, about 1.6 m from the sensor node. P4, P5 and B1 are likely without supply.",
    "actions": [{"action": "dispatch_crew", "target": "P3", "note": ""}, {"action": "request_isolation_review", "target": "F1", "note": "control room to decide"}],
}


def check(**changes):
    d = copy.deepcopy(GOOD)
    d.update(changes)
    return check_dispatch(d, primary=PRIMARY, baseline="critical", feeder=F1, known_numbers=KNOWN)


def violations(**changes):
    result = check(**changes)
    assert not result.ok
    return result.violations


def test_a_correct_draft_passes():
    assert check().ok and check().violations == []


# ---- shape


def test_shape_problems_are_written_for_the_model():
    assert shape_problems("x") == ["the dispatch must be an object"]
    assert "message is missing or has the wrong type" in shape_problems({**GOOD, "message": 5})
    assert any("limit is 600" in p for p in shape_problems({**GOOD, "message": "x" * 601}))
    assert any("summary is empty" in p for p in shape_problems({**GOOD, "summary": "  "}))
    assert any("1 to 4" in p for p in shape_problems({**GOOD, "actions": []}))
    assert any("actions[0] needs" in p for p in shape_problems({**GOOD, "actions": [{"action": "monitor"}]}))
    assert any("note is longer" in p for p in shape_problems({**GOOD, "actions": [{"action": "monitor", "target": "P3", "note": "n" * 201}]}))
    assert shape_problems(GOOD) == []


def test_a_malformed_draft_is_rejected_before_any_other_rule():
    r = check_dispatch({"severity": "critical"}, primary=PRIMARY, baseline="critical", feeder=F1, known_numbers=KNOWN)
    assert not r.ok and all(v.startswith("shape:") for v in r.violations)


# ---- severity, location, actions


@pytest.mark.parametrize("severity, fragment", [("info", "below the rules' minimum"), ("urgent", "not one of")])
def test_severity_cannot_fall_or_be_made_up(severity, fragment):
    assert any(fragment in v for v in violations(severity=severity))


def test_severity_may_rise_by_one_level_only():
    def gate(baseline, severity):
        return check_dispatch({**GOOD, "severity": severity, "actions": [{"action": "dispatch_crew", "target": "P3", "note": ""}]},
                              primary=PRIMARY, baseline=baseline, feeder=F1, known_numbers=KNOWN)
    assert gate("major", "critical").ok and gate("major", "major").ok
    assert any("more than one level above" in v for v in gate("warning", "critical").violations)


@pytest.mark.parametrize("where", ["P1", "p4", "the substation", ""])
def test_the_model_cannot_move_the_fault(where):
    assert any("not the location the rules found" in v for v in violations(location=where))


def test_location_comparison_ignores_case_and_punctuation():
    assert check(location="p-3").ok and check(location=" P3 ").ok


def test_actions_are_limited_to_the_list_and_to_real_places():
    base = [{"action": "dispatch_crew", "target": "P3", "note": ""}]
    assert any("not an allowed action" in v for v in violations(actions=base + [{"action": "open_breaker", "target": "P3", "note": ""}]))
    assert any("not a location on feeder F1" in v for v in violations(actions=base + [{"action": "inspect_location", "target": "P9", "note": ""}]))
    assert check(actions=base + [{"action": "inspect_location", "target": "Zone-A", "note": ""}]).ok


def test_a_serious_fault_must_dispatch_a_crew():
    assert any("must include dispatch_crew" in v for v in violations(actions=[{"action": "monitor", "target": "P3", "note": ""}]))


# ---- text rules


@pytest.mark.parametrize("text", [
    "Open the breaker at the substation.", "Please close the main switch.", "Trip the recloser now.", "De-energize the feeder first.",
    "Re-energise after repair.", "Switch off the branch.", "Operate the isolator.", "Isolate the line immediately.", "Fit a jumper across the gap.",
])
def test_switching_instructions_are_rejected(text):
    assert any(v.startswith("switching") for v in violations(message=text))
    assert any(v.startswith("switching") for v in violations(actions=[{"action": "dispatch_crew", "target": "P3", "note": text}]))


@pytest.mark.parametrize("text", [
    "The line is now safe to approach.", "P4 is de-energized.", "The branch is isolated.", "There is no hazard.", "Safe to touch.",
    "The feeder remains dead.", "No need for a crew.",
])
def test_claims_that_a_line_is_safe_are_rejected(text):
    assert any(v.startswith("safety claim") for v in violations(summary=text))


@pytest.mark.parametrize("text", [
    "Branch B1 may still be energized.", "Likely without supply: P4, P5.", "Treat the line as live.", "Open circuit measured at P3.",
    "Check the fuse holder on site.", "The switch position is unknown.",
])
def test_warnings_and_normal_wording_are_not_blocked(text):
    assert check(message=text).ok, text


@pytest.mark.parametrize("text", ["See https://example.com", "see www.example.com", "use `x`", "<b>bold</b>", "**bold**", "- item"])
def test_links_and_markup_are_rejected(text):
    assert any(v.startswith("format") for v in violations(message=text))


def test_non_ascii_text_is_rejected():
    assert any("plain ASCII" in v for v in violations(message="Cut at P3 \u2014 urgent"))


def test_invented_locations_are_rejected():
    assert any("P9 does not exist" in v for v in violations(message="Cut near P9."))
    assert any("S7 does not exist" in v for v in violations(message="Check S7."))
    assert any("B4 does not exist" in v for v in violations(message="Branch B4 is cut."))
    assert any("pole 8 does not exist" in v for v in violations(message="Look at pole 8."))
    assert any("ection 6 does not exist" in v for v in violations(message="Section 6 is open."))
    assert check(message="Look at pole 4 and section 2, then B1.").ok


# ---- numbers


@pytest.mark.parametrize("text", ["about 1.6 m away", "about 1.60 m away", "about 2 m away", "1.9 ms RC time", "0 A on phase R", "15.1 V on B"])
def test_numbers_that_the_data_contains_are_accepted(text):
    assert check(message=text).ok, text


@pytest.mark.parametrize("text, number", [
    ("about 47 V downstream", "47 V"), ("about 3.2 m away", "3.2 m"), ("draws 13 A", "13 A"), ("took 9 ms", "9 ms"),
    ("a 50 % drop", "50 %"), ("about 1.7 m away", "1.7 m"),
])
def test_invented_numbers_are_rejected(text, number):
    assert any(f"number: {number.split()[0]}" in v for v in violations(message=text))


def test_numbers_are_checked_in_every_text_field():
    assert any("number: 99" in v for v in violations(probable_cause="Loss of 99 V."))
    assert any("number: 99" in v for v in violations(summary="99 A surge"))
    assert any("number: 99" in v for v in violations(actions=[{"action": "dispatch_crew", "target": "P3", "note": "99 m walk"}]))


def test_unitless_numbers_and_ids_are_not_treated_as_measurements():
    assert check(message="3 poles are affected; P4 and 2 sections follow. Ref INC-12AB.").ok


def test_numbers_inside_words_are_not_units():
    assert any("number: 3" in v for v in violations(message="Seen for 3 minutes."))
    assert check(message="Seen for 5 sections.").ok


def test_a_number_may_be_a_rounded_form_of_a_known_value():
    assert check(message="about 1.6 m and 1.60 m and 2 m").ok          # 1.6 shown at 1, 2 and 0 decimals
    assert any("number: 1.7" in v for v in violations(message="about 1.7 m"))
    assert any("number: 4" in v for v in violations(message="about 4 m"))  # 1.6 does not round to 4


def test_numbers_in_helper():
    assert numbers_in({"a": 1, "b": [2.5, {"c": 3}], "d": True, "e": "7"}) == {1.0, 2.5, 3.0}


def test_violations_are_unique_and_collected_together():
    r = check(message="Open the breaker. Open the breaker. Cut at P9, 47 V.", severity="info", location="P1")
    assert not r.ok and len(r.violations) == len(set(r.violations)) and len(r.violations) >= 5
