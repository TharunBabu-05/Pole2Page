import copy
import json

import pytest

from pole2page.topology import TopologyError, load_topology, parse_topology

BASE = {"feeders": {"F1": {
    "name": "Test", "crew_zone": "Zone-A", "nominal_voltage": {"min": 11.5, "max": 20.5}, "section_len_m": 0.5,
    "poles": ["P1", "P2", "P3"], "branches": {"B1": "P2"}, "things": ["node-1"]}}}


def variant(**feeder_changes):
    data = copy.deepcopy(BASE)
    data["feeders"]["F1"].update(feeder_changes)
    return data


def test_built_in_topology():
    topo = load_topology()
    f = topo.feeder_of("gridguard-node-1")
    assert f.id == "F1" and f.poles == ["P1", "P2", "P3", "P4", "P5"] and f.branches == {"B1": "P4"}
    assert f.sections == ["S1", "S2", "S3", "S4"]
    assert f.locations() == {"P1", "P2", "P3", "P4", "P5", "B1", "S1", "S2", "S3", "S4", "F1"}
    assert topo.feeder_of("somebody-else") is None


def test_layout_text_for_the_model():
    layout = parse_topology(BASE).feeders["F1"].layout()
    assert layout["sections"] == {"S1": "between P1 and P2", "S2": "between P2 and P3"}
    assert layout["branches"] == {"B1": "leaves the main line at P2"}


@pytest.mark.parametrize("data, fragment", [
    ({}, "non-empty feeders"), ({"feeders": {}}, "non-empty feeders"), ({"feeders": []}, "non-empty feeders"),
    ({"feeders": {"f 1": BASE["feeders"]["F1"]}}, "feeder id"), ({"feeders": {"F1": "x"}}, "must be an object"),
])
def test_bad_top_level(data, fragment):
    with pytest.raises(TopologyError, match=fragment):
        parse_topology(data)


@pytest.mark.parametrize("changes, fragment", [
    ({"poles": ["P1"]}, "at least two"), ({"poles": ["P1", "P1"]}, "distinct"), ({"poles": ["A", "B"]}, "at least two distinct ids like P1"),
    ({"poles": ["P1", "P3"]}, "numbered P1, P2"), ({"poles": ["P2", "P1"]}, "numbered P1, P2"),
    ({"branches": {"B1": "P9"}}, "existing pole"), ({"branches": {"P5": "P1"}}, "existing pole"), ({"branches": {"S1": "P1"}}, "existing pole"),
    ({"branches": []}, "existing pole"),
    ({"things": []}, "non-empty list"), ({"things": ["bad name"]}, "non-empty list"), ({"things": "node-1"}, "non-empty list"),
    ({"nominal_voltage": {"min": 5}}, "numeric min and max"), ({"nominal_voltage": {"min": 20, "max": 10}}, "min must be below max"),
    ({"nominal_voltage": {"min": "a", "max": 1}}, "numeric min and max"),
    ({"section_len_m": -1}, "section_len_m"), ({"section_len_m": True}, "section_len_m"),
    ({"crew_zone": ""}, "crew_zone"), ({"crew_zone": "z" * 41}, "crew_zone"),
])
def test_bad_feeders(changes, fragment):
    with pytest.raises(TopologyError, match=fragment):
        parse_topology(variant(**changes))


def test_a_sensor_node_cannot_be_on_two_feeders():
    data = copy.deepcopy(BASE)
    data["feeders"]["F2"] = copy.deepcopy(data["feeders"]["F1"])
    with pytest.raises(TopologyError, match="more than one feeder"):
        parse_topology(data)


def test_loading_from_a_file(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps(BASE), encoding="utf-8")
    assert load_topology(path).feeders["F1"].crew_zone == "Zone-A"
    with pytest.raises(TopologyError, match="cannot read"):
        load_topology(tmp_path / "missing.json")
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(TopologyError, match="cannot read"):
        load_topology(path)
