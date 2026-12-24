"""Telemetry messages from a sensor node, and their validation.

The payload comes from a device on a pole, so it is untrusted: every field is checked,
unknown fields are rejected, and the identity of the sender is taken from the MQTT topic
(see template.yaml), never from the payload.

Payload, version 1 (field names follow the Grid Guard firmware's struct_message):

    {"v": 1, "seq": 42, "uptime_ms": 123456,
     "voltage": {"r": 14.2, "y": 13.9, "b": 15.1},     volts
     "current": {"r": 0.82, "y": 0.80, "b": 0.79},     amperes
     "relay":   {"r": false, "y": false, "b": false},  optional
     "rc1": {"code": "LINE_HEALTHY", "pole": 0, "distance_m": 0.0, "rc_time_ms": 0.0},
     "rc2": {"code": "", "pole": 0, "distance_m": 0.0, "rc_time_ms": 0.0}}

rc1 and rc2 are the two RC distance-measurement channels of the sensor node.
"""

import base64
import binascii
import json
import math
import re
from dataclasses import asdict, dataclass, field

MAX_PAYLOAD_BYTES = 4096
PHASES = ("r", "y", "b")

_CODE = re.compile(r"^[A-Z0-9_]{0,40}$")
_THING = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_TOP_KEYS = {"v", "seq", "uptime_ms", "voltage", "current", "relay", "rc1", "rc2"}
_CHANNEL_KEYS = {"code", "pole", "distance_m", "rc_time_ms"}


class TelemetryError(ValueError):
    """The message is not a valid telemetry payload."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Channel:
    code: str = ""
    pole: int = 0
    distance_m: float = 0.0
    rc_time_ms: float = 0.0


@dataclass
class Reading:
    thing: str
    seq: int
    uptime_ms: int
    received_ms: int
    voltage: dict[str, float]
    current: dict[str, float]
    relay: dict[str, bool] = field(default_factory=lambda: {p: False for p in PHASES})
    rc1: Channel = field(default_factory=Channel)
    rc2: Channel = field(default_factory=Channel)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Reading":
        return cls(d["thing"], d["seq"], d["uptime_ms"], d["received_ms"], d["voltage"], d["current"], d["relay"],
                   Channel(**d["rc1"]), Channel(**d["rc2"]))


def _number(value, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and low <= value <= high else None


def _integer(value, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def _phases(obj, name: str, low: float, high: float, problems: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(obj, dict) or set(obj) != set(PHASES):
        problems.append(f"{name} must be an object with exactly r, y and b")
        return out
    for p in PHASES:
        value = _number(obj[p], low, high)
        if value is None:
            problems.append(f"{name}.{p} must be a number from {low} to {high}")
        else:
            out[p] = value
    return out


def _channel(obj, name: str, problems: list[str]) -> Channel:
    if obj is None:
        return Channel()
    if not isinstance(obj, dict) or not set(obj) <= _CHANNEL_KEYS:
        problems.append(f"{name} must be an object with code, pole, distance_m and rc_time_ms")
        return Channel()
    code = obj.get("code", "")
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        problems.append(f"{name}.code must be up to 40 characters of A-Z, 0-9 and _")
        code = ""
    pole = _integer(obj.get("pole", 0), 0, 99)
    distance = _number(obj.get("distance_m", 0.0), 0.0, 10_000.0)
    rc_time = _number(obj.get("rc_time_ms", 0.0), 0.0, 100_000.0)
    for label, value in (("pole", pole), ("distance_m", distance), ("rc_time_ms", rc_time)):
        if value is None:
            problems.append(f"{name}.{label} is out of range")
    return Channel(code, pole or 0, distance or 0.0, rc_time or 0.0)


def parse_telemetry(payload: bytes | str | dict, *, thing: str, received_ms: int) -> Reading:
    """Validate a payload and return a Reading. Raises TelemetryError with every problem found."""
    if not isinstance(thing, str) or not _THING.fullmatch(thing):
        raise TelemetryError(["the sender name is missing or malformed"])
    if isinstance(payload, (bytes, str)):
        raw = payload.encode() if isinstance(payload, str) else payload
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise TelemetryError([f"the payload is larger than {MAX_PAYLOAD_BYTES} bytes"])
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TelemetryError(["the payload is not valid JSON"]) from None
    if not isinstance(payload, dict):
        raise TelemetryError(["the payload must be a JSON object"])

    problems: list[str] = []
    extra = sorted(set(payload) - _TOP_KEYS)
    if extra:
        problems.append("unknown fields: " + ", ".join(str(k)[:30] for k in extra[:5]))
    if payload.get("v") != 1:
        problems.append("v must be 1")
    seq = _integer(payload.get("seq"), 0, 2**32 - 1)
    if seq is None:
        problems.append("seq must be a whole number from 0 to 4294967295")
    uptime = _integer(payload.get("uptime_ms"), 0, 2**64 - 1)  # the firmware sends an unsigned 64-bit counter
    if uptime is None:
        problems.append("uptime_ms must be a whole number from 0 to 18446744073709551615")
    voltage = _phases(payload.get("voltage"), "voltage", 0.0, 1000.0, problems)
    current = _phases(payload.get("current"), "current", 0.0, 1000.0, problems)

    relay = {p: False for p in PHASES}
    raw_relay = payload.get("relay")
    if raw_relay is not None:
        if isinstance(raw_relay, dict) and set(raw_relay) == set(PHASES) and all(isinstance(v, bool) for v in raw_relay.values()):
            relay = dict(raw_relay)
        else:
            problems.append("relay must be an object of booleans r, y and b")
    rc1 = _channel(payload.get("rc1"), "rc1", problems)
    rc2 = _channel(payload.get("rc2"), "rc2", problems)
    if problems:
        raise TelemetryError(problems)
    return Reading(thing, seq, uptime, int(received_ms), voltage, current, relay, rc1, rc2)


def decode_iot_event(event: dict) -> tuple[str, int, bytes]:
    """Read the event produced by the IoT rule in template.yaml.

    The rule passes the topic's thing name, the broker timestamp and the raw payload encoded
    as base64, so a device cannot overwrite the sender field by putting one in its payload.
    """
    if not isinstance(event, dict):
        raise TelemetryError(["the event is not an object"])
    thing, received, b64 = event.get("thing"), event.get("received_ms"), event.get("payload_b64")
    if not isinstance(thing, str) or not _THING.fullmatch(thing):
        raise TelemetryError(["the event has no valid thing name"])
    if isinstance(received, bool) or not isinstance(received, int) or received <= 0:
        raise TelemetryError(["the event has no valid received_ms"])
    if not isinstance(b64, str) or len(b64) > MAX_PAYLOAD_BYTES * 2:
        raise TelemetryError(["the event has no valid payload_b64"])
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise TelemetryError(["payload_b64 is not valid base64"]) from None
    return thing, received, raw
