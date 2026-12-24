"""The incident record: one open problem on a feeder, from first alert to restoration."""

import hashlib
from dataclasses import asdict, dataclass, field

from .faults import Observation

OPEN, RESOLVED = "open", "resolved"
NEW, CLAIMED, SENT, FAILED = "new", "claimed", "sent", "failed"
MAX_ATTEMPTS = 3


@dataclass
class Incident:
    id: str
    feeder: str
    thing: str
    key: str
    kind: str
    location: str
    severity: str
    status: str
    opened_ms: int
    last_seen_ms: int
    resolved_ms: int | None = None
    occurrences: int = 1
    flaps: int = 0
    observations: list[dict] = field(default_factory=list)  # primary first
    reasons: list[str] = field(default_factory=list)        # why rules alone were not enough
    triage_state: str = NEW
    attempts: int = 0
    notification: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Incident":
        return cls(**d)

    @property
    def primary(self) -> Observation:
        return Observation.from_dict(self.observations[0])

    @property
    def supporting(self) -> list[Observation]:
        return [Observation.from_dict(o) for o in self.observations[1:]]


def incident_id(feeder: str, key: str, opened_ms: int) -> str:
    """A short id that is stable for the same feeder, fault and start time."""
    digest = hashlib.sha256(f"{feeder}|{key}|{opened_ms}".encode()).hexdigest()[:8]
    return f"INC-{digest.upper()}"
