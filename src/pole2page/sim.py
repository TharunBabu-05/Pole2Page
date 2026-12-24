"""A simulator for the sensor node, using the fault codes that the Grid Guard firmware reports.

Each scenario is a list of steps (count, overrides). One reading is produced per second of
simulated time and goes through the same validation, classification and incident logic as a
real message would. Nothing here touches the network or a clock.
"""

from dataclasses import dataclass

from .engine import Outcome, process_reading
from .telemetry import Reading, parse_telemetry
from .triage import Context

THING = "gridguard-node-1"
START_MS = 1_767_225_600_000  # 2026-01-01 00:00:00 UTC, so output is the same on every run

HEALTHY = {
    "voltage": {"r": 14.2, "y": 13.9, "b": 15.1},
    "current": {"r": 0.82, "y": 0.80, "b": 0.79},
    "rc1": {"code": "LINE_HEALTHY", "pole": 0, "distance_m": 0.0, "rc_time_ms": 0.0},
    "rc2": {"code": "", "pole": 0, "distance_m": 0.0, "rc_time_ms": 0.0},
}

_CUT_R = {"voltage": {"r": 0.0, "y": 13.9, "b": 15.1}, "current": {"r": 0.0, "y": 0.80, "b": 0.79}}


def _rc1(code: str, pole: int, dist: float, rc: float) -> dict:
    return {"code": code, "pole": pole, "distance_m": dist, "rc_time_ms": rc}


MAIN_CUT_P3 = {**_CUT_R, "rc1": _rc1("MAIN_CUT_POLE3", 3, 1.6, 1.9)}
BRANCH_CUT_B1 = {"current": {"r": 0.45, "y": 0.80, "b": 0.79}, "rc1": _rc1("BRANCH_CUT_B1", 4, 2.133, 6.4)}
SECTION_2_CUT = {"voltage": {"r": 14.2, "y": 0.0, "b": 15.1}, "current": {"r": 0.82, "y": 0.0, "b": 0.79},
                 "rc2": {"code": "CUT_DETECTED", "pole": 3, "distance_m": 1.067, "rc_time_ms": 1.5}}

OVERVOLTAGE_B = {"voltage": {"r": 14.2, "y": 13.9, "b": 22.0}}

SCENARIOS: dict[str, tuple[str, list[tuple[int, dict]]]] = {
    "main_cut_p3": ("Main line cut at pole 3, then restored", [(6, {}), (12, MAIN_CUT_P3), (8, {})]),
    "branch_cut_b1": ("Branch B1 cut, then restored", [(6, {}), (10, BRANCH_CUT_B1), (8, {})]),
    "glitch": ("Two bad readings in a row: filtered, nobody is paged", [(6, {}), (2, MAIN_CUT_P3), (8, {})]),
    "flapping": ("A fault that keeps clearing and returning",
                 [(6, {})] + [step for _ in range(4) for step in ((4, MAIN_CUT_P3), (5, {}))] + [(3, {})]),
    "storm": ("Two cuts at once on both channels: more than one location",
              [(6, {}), (10, {**SECTION_2_CUT, "voltage": {"r": 0.0, "y": 0.0, "b": 15.1}, "current": {"r": 0.0, "y": 0.0, "b": 0.79},
                              "rc1": _rc1("MAIN_CUT_POLE4_BR_ACTIVE", 4, 2.133, 8.1)}), (8, {})]),
    "second_fault": ("A line cut while an overvoltage warning is still open",
                     [(6, {}), (6, OVERVOLTAGE_B), (8, {**MAIN_CUT_P3, "voltage": {"r": 0.0, "y": 13.9, "b": 22.0}}), (8, {})]),
    "disagreement": ("Phase Y current vanishes but the sensor node reports a healthy line",
                     [(6, {}), (8, {"voltage": {"r": 14.2, "y": 0.0, "b": 15.1}, "current": {"r": 0.82, "y": 0.0, "b": 0.79}}), (8, {})]),
    "unknown_code": ("The firmware reports a code the cloud does not know", [(6, {}), (8, {"rc1": _rc1("TAMPER_DETECTED", 0, 0.0, 0.0)}), (8, {})]),
    "overvoltage": ("Phase B voltage above the nominal range", [(6, {}), (8, OVERVOLTAGE_B), (8, {})]),
}


def build_payload(overrides: dict, seq: int) -> dict:
    payload = {"v": 1, "seq": seq, "uptime_ms": seq * 1000, **{k: dict(v) if isinstance(v, dict) else v for k, v in HEALTHY.items()}}
    payload.update({k: dict(v) for k, v in overrides.items()})
    return payload


def expanded_steps(scenario: str) -> list[dict]:
    """The overrides of every reading of a scenario, one entry per second of simulated time."""
    return [overrides for count, overrides in SCENARIOS[scenario][1] for _ in range(count)]


def readings(scenario: str, thing: str = THING) -> list[Reading]:
    return [parse_telemetry(build_payload(overrides, seq), thing=thing, received_ms=START_MS + seq * 1000)
            for seq, overrides in enumerate(expanded_steps(scenario), 1)]


@dataclass
class Step:
    seq: int
    outcome: Outcome


def run(scenario: str, ctx: Context) -> list[Step]:
    return [Step(r.seq, process_reading(r, ctx)) for r in readings(scenario)]
