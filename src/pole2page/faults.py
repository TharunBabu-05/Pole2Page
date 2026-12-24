"""What a reading means: fault codes, electrical checks and the message that needs no model.

Everything here is deterministic. The device's fault codes come from the Grid Guard firmware
(RC distance measurement on two channels). The electrical checks look at the three phases.
The result is a list of observations, one of which is primary, plus the reasons why a case is
too unclear for rules alone.
"""

import re
from dataclasses import asdict, dataclass, field

from .telemetry import PHASES, Reading
from .topology import Feeder

SEVERITIES = ["info", "warning", "major", "critical"]
RANK = {s: i for i, s in enumerate(SEVERITIES)}

HEALTHY_CODES = {"", "LINE_HEALTHY"}
I_ZERO = 0.01          # below this a phase carries no current (the firmware's own NO_SIGNAL level)
I_PRESENT = 0.05       # above this a phase is clearly carrying current
IMBALANCE = 0.4        # relative spread between the highest and lowest phase current
V_HARD = 0.25          # a voltage this far outside the nominal range is "major"

# rc1 codes reported by the sensor node: kind, pole, severity and a plain description.
RC1_CODES = {
    "MAIN_CUT_POLE3": ("MAIN_CUT", "P3", "critical", "main line cut at P3"),
    "MAIN_CUT_POLE4_BR_OFF": ("MAIN_CUT", "P4", "critical", "main line cut at P4, branch off"),
    "MAIN_CUT_POLE4_BR_ACTIVE": ("MAIN_CUT", "P4", "critical", "main line cut at P4, branch still active"),
    "BRANCH_CUT_B1": ("BRANCH_CUT", "B1", "major", "branch B1 cut"),
    "BRANCH_OPEN_POLE5": ("BRANCH_OPEN", "P5", "warning", "line end open at P5"),
}
RC2_CODES = {"CUT_DETECTED": "SECTION_CUT"}

_POLE_IN_CODE = re.compile(r"POLE(\d+)")


@dataclass
class Observation:
    kind: str
    code: str
    location: str
    severity: str
    summary: str
    source: str  # "device" or "electrical"
    evidence: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.location}"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Observation":
        return cls(**d)


@dataclass
class Classification:
    observations: list[Observation]  # most important first
    reasons: list[str]               # why rules alone are not enough, empty when they are

    @property
    def primary(self) -> Observation | None:
        return self.observations[0] if self.observations else None


def _round(d: dict, digits: int = 2) -> dict:
    return {k: round(v, digits) for k, v in d.items()}


def _device(code: str, channel_name: str, reading: Reading, feeder: Feeder, reasons: list[str]) -> Observation | None:
    ch = reading.rc1 if channel_name == "rc1" else reading.rc2
    if code in HEALTHY_CODES:
        return None
    evidence = {"channel": channel_name, "code": code, "pole": ch.pole, "distance_m": round(ch.distance_m, 3),
                "rc_time_ms": round(ch.rc_time_ms, 3)}
    if channel_name == "rc2":
        kind = RC2_CODES.get(code)
        if kind is None:
            reasons.append(f"unknown device code {code} on {channel_name}")
            return Observation("UNKNOWN_CODE", code, f"{channel_name.upper()}", "major",
                               f"unrecognised device code {code} on channel {channel_name}", "device", evidence)
        section = ch.pole - 1
        loc = f"S{section}"
        if section < 1 or loc not in feeder.sections:
            reasons.append(f"section {loc} reported on {channel_name} is not on feeder {feeder.id}")
        return Observation(kind, code, loc, "critical",
                           f"line section {loc} cut" + (f" (between {feeder.poles[section - 1]} and "
                                                      f"{feeder.poles[section]})" if loc in feeder.sections else ""),
                           "device", evidence)
    known = RC1_CODES.get(code)
    if known is None:
        reasons.append(f"unknown device code {code} on {channel_name}")
        return Observation("UNKNOWN_CODE", code, f"{channel_name.upper()}", "major",
                           f"unrecognised device code {code} on channel {channel_name}", "device", evidence)
    kind, loc, severity, text = known
    wanted = _POLE_IN_CODE.search(code)
    if wanted and int(wanted.group(1)) != ch.pole:
        reasons.append(f"code {code} disagrees with the reported pole {ch.pole}")
    if loc not in feeder.locations():
        reasons.append(f"location {loc} from code {code} is not on feeder {feeder.id}")
    return Observation(kind, code, loc, severity, text, "device", evidence)


def _electrical(reading: Reading, feeder: Feeder) -> list[Observation]:
    out: list[Observation] = []
    amps, volts = reading.current, reading.voltage
    for p in PHASES:
        others = [amps[q] for q in PHASES if q != p]
        if amps[p] < I_ZERO and max(others) > I_PRESENT:
            out.append(Observation(
                "PHASE_LOSS", f"PHASE_LOSS_{p.upper()}", f"PHASE_{p.upper()}", "critical",
                f"phase {p.upper()} carries no current while the other phases do", "electrical",
                {"phase": p.upper(), "current_a": _round(amps), "voltage_v": _round(volts)}))
        elif amps[p] > I_PRESENT and not feeder.v_min <= volts[p] <= feeder.v_max:
            under = volts[p] < feeder.v_min
            limit = feeder.v_min if under else feeder.v_max
            far = abs(volts[p] - limit) / limit > V_HARD
            out.append(Observation(
                "UNDERVOLTAGE" if under else "OVERVOLTAGE", f"{'UNDER' if under else 'OVER'}VOLTAGE_{p.upper()}",
                f"PHASE_{p.upper()}", "major" if far else "warning",
                f"phase {p.upper()} voltage {volts[p]:.1f} V is {'below' if under else 'above'} the nominal "
                f"{feeder.v_min:g} to {feeder.v_max:g} V range", "electrical",
                {"phase": p.upper(), "voltage_v": round(volts[p], 2), "nominal_min_v": feeder.v_min,
                 "nominal_max_v": feeder.v_max}))
    present = [amps[p] for p in PHASES]
    if all(a > I_PRESENT for a in present) and (max(present) - min(present)) / max(present) > IMBALANCE:
        out.append(Observation(
            "CURRENT_IMBALANCE", "CURRENT_IMBALANCE", feeder.id, "warning",
            "phase currents differ by more than 40 percent", "electrical", {"current_a": _round(amps)}))
    return out


def classify(reading: Reading, feeder: Feeder) -> Classification:
    reasons: list[str] = []
    found: list[Observation] = []
    for name, ch in (("rc1", reading.rc1), ("rc2", reading.rc2)):
        obs = _device(ch.code, name, reading, feeder, reasons)
        if obs:
            found.append(obs)
    electrical = _electrical(reading, feeder)
    found += electrical

    device = [o for o in found if o.source == "device"]
    if any(o.kind == "PHASE_LOSS" for o in electrical) and not device:
        reasons.append("current is missing on a phase but the sensor node reports no fault")
    if len({o.location for o in device}) > 1:
        reasons.append("the sensor node reports faults at more than one location")
    found.sort(key=lambda o: (-RANK[o.severity], o.source != "device", o.location, o.kind))
    return Classification(found, sorted(set(reasons)))


# ----------------------------------------------------------------- the dispatch text

ACTIONS = ("dispatch_crew", "inspect_location", "request_isolation_review", "monitor")


@dataclass
class Dispatch:
    severity: str
    summary: str
    probable_cause: str
    location: str
    actions: list[dict]
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


def downstream(feeder: Feeder, location: str) -> list[str]:
    """Poles and branches on the far side of a main-line location, in order."""
    if location in feeder.poles:
        i = feeder.poles.index(location)
        poles = feeder.poles[i + 1:]
        branches = [b for b, at in feeder.branches.items() if at in feeder.poles[i:]]
        return poles + branches
    if location in feeder.sections:
        i = int(location[1:])
        poles = feeder.poles[i:]
        branches = [b for b, at in feeder.branches.items() if at in poles]
        return poles + branches
    return []


def template_dispatch(primary: Observation, supporting: list[Observation], feeder: Feeder) -> Dispatch:
    """The message that is sent when no model is needed, or when the model's draft is rejected."""
    where = primary.location
    distance = primary.evidence.get("distance_m")
    parts = [f"Feeder {feeder.id} ({feeder.crew_zone}): {primary.summary}."]
    if distance:
        parts.append(f"The sensor node measured about {distance:g} m to the fault.")
    far = downstream(feeder, where) if primary.kind in ("MAIN_CUT", "SECTION_CUT") else []
    if far:
        parts.append(f"Likely without supply: {', '.join(far)}.")
    if primary.code.endswith("BR_ACTIVE"):
        parts.append("Branch B1 may still be energized from the other side.")
    if len(supporting):
        parts.append("Also seen: " + "; ".join(o.summary for o in supporting[:3]) + ".")
    severity = primary.severity
    actions = [{"action": "monitor" if severity == "info" else "inspect_location" if severity == "warning"
                else "dispatch_crew", "target": where, "note": ""}]
    if severity == "critical":
        actions.append({"action": "request_isolation_review", "target": feeder.id, "note": "control room to confirm"})
    return Dispatch(severity, primary.summary[:1].upper() + primary.summary[1:], "Reported by the sensor node.",
                    where, actions, " ".join(parts))


def subject_for(severity: str, feeder: Feeder, primary: Observation) -> str:
    text = f"[{severity.upper()}] {feeder.id}: {primary.summary}"
    return re.sub(r"[^\x20-\x7E]", "?", text)[:98]
