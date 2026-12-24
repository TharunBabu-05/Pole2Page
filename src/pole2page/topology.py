"""The line layout: feeders, poles, branches and which sensor node watches which feeder."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_ID = re.compile(r"^[A-Z][A-Z0-9_-]{0,15}$")
_THING = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_POLE = re.compile(r"^P(\d{1,2})$")
_SECTION = re.compile(r"^S(\d{1,2})$")


class TopologyError(ValueError):
    """The topology file is invalid."""


@dataclass
class Feeder:
    id: str
    name: str
    crew_zone: str
    v_min: float
    v_max: float
    poles: list[str]
    branches: dict[str, str]  # branch id -> the pole it leaves from
    things: list[str]
    section_len_m: float = 0.0

    @property
    def sections(self) -> list[str]:
        return [f"S{n}" for n in range(1, len(self.poles))]

    def locations(self) -> set[str]:
        """Every id that a message about this feeder may legitimately mention."""
        return set(self.poles) | set(self.branches) | set(self.sections) | {self.id}

    def layout(self) -> dict:
        return {
            "feeder": self.id, "name": self.name, "crew_zone": self.crew_zone,
            "main_line_poles_in_order": self.poles,
            "sections": {s: f"between {self.poles[int(s[1:]) - 1]} and {self.poles[int(s[1:])]}" for s in self.sections},
            "branches": {b: f"leaves the main line at {p}" for b, p in self.branches.items()},
            "nominal_voltage_range_v": [self.v_min, self.v_max],
            "section_length_m": self.section_len_m,
        }


@dataclass
class Topology:
    feeders: dict[str, Feeder] = field(default_factory=dict)

    def feeder_of(self, thing: str) -> Feeder | None:
        for f in self.feeders.values():
            if thing in f.things:
                return f
        return None


def _fail(message: str) -> None:
    raise TopologyError(message)


def parse_topology(data: dict) -> Topology:
    if not isinstance(data, dict) or not isinstance(data.get("feeders"), dict) or not data["feeders"]:
        _fail("the topology needs a non-empty feeders object")
    topo, seen_things = Topology(), set()
    for fid, f in data["feeders"].items():
        if not _ID.fullmatch(str(fid)):
            _fail(f"feeder id {fid!r} must be 1 to 16 characters of A-Z, 0-9, _ or - starting with a letter")
        if not isinstance(f, dict):
            _fail(f"feeder {fid} must be an object")
        poles = f.get("poles")
        if (not isinstance(poles, list) or len(poles) < 2 or len(set(poles)) != len(poles)
                or not all(isinstance(p, str) and _POLE.fullmatch(p) for p in poles)):
            _fail(f"feeder {fid}: poles must be a list of at least two distinct ids like P1")
        if [int(_POLE.fullmatch(p).group(1)) for p in poles] != list(range(1, len(poles) + 1)):
            _fail(f"feeder {fid}: poles must be numbered P1, P2, ... in order along the line")
        branches = f.get("branches", {})
        if not isinstance(branches, dict) or any(
                not isinstance(b, str) or not _ID.fullmatch(b) or _POLE.fullmatch(b) or _SECTION.fullmatch(b) or p not in poles
                for b, p in branches.items()):
            _fail(f"feeder {fid}: each branch id must be unused and must leave from an existing pole")
        things = f.get("things", [])
        if not isinstance(things, list) or not things or not all(isinstance(t, str) and _THING.fullmatch(t) for t in things):
            _fail(f"feeder {fid}: things must be a non-empty list of sensor node names")
        for t in things:
            if t in seen_things:
                _fail(f"sensor node {t} is assigned to more than one feeder")
            seen_things.add(t)
        volts = f.get("nominal_voltage", {})
        try:
            v_min, v_max = float(volts["min"]), float(volts["max"])
        except (KeyError, TypeError, ValueError):
            _fail(f"feeder {fid}: nominal_voltage needs numeric min and max")
        if not 0 <= v_min < v_max:
            _fail(f"feeder {fid}: nominal_voltage min must be below max")
        section = f.get("section_len_m", 0.0)
        if isinstance(section, bool) or not isinstance(section, (int, float)) or section < 0:
            _fail(f"feeder {fid}: section_len_m must be a non-negative number")
        zone = f.get("crew_zone", "")
        if not isinstance(zone, str) or not zone or len(zone) > 40:
            _fail(f"feeder {fid}: crew_zone must be a short text")
        topo.feeders[fid] = Feeder(fid, str(f.get("name", fid))[:60], zone, v_min, v_max, list(poles),
                                   dict(branches), list(things), float(section))
    return topo


def load_topology(path: str | Path | None = None) -> Topology:
    path = Path(path) if path else Path(__file__).with_name("topology.json")
    try:
        return parse_topology(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as exc:
        raise TopologyError(f"cannot read {path}: {exc}") from exc
