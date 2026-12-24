"""Where readings and incidents live.

Two implementations of the same interface: MemoryStore for the simulator and the tests, and
DynamoStore for AWS. Everything is stored as JSON text inside a DynamoDB item, so Python floats
never meet DynamoDB's Decimal rules, and only the fields used for lookups are real attributes.

DynamoDB layout (one table, partition key pk, sort key sk, TTL attribute ttl):

  R#<thing>      <received_ms>#<seq>   one reading                (expires after a few days)
  STATE#<thing>  -                     the streak counters of a sensor node: fault_key, fault_n, last_seq, healthy_n.
                                       One write per reading, whether healthy or faulty.
  INC#<feeder>   <key>                 the latest incident for a fault key (status open or resolved).
                                       triage_state, attempts and notification are separate attributes that
                                       only claim_triage and set_triage change, so a later update of the
                                       incident can never reset "already paged" and cause a second page.
  ARC#<feeder>   <opened_ms>#<id>      history of resolved incidents (expires after 90 days)
  BUDGET#<hour>  -                     model calls made in an hour (expires)
"""

import json
from collections import defaultdict
from typing import Protocol

from .incidents import CLAIMED, FAILED, MAX_ATTEMPTS, NEW, OPEN, RESOLVED, Incident
from .telemetry import Reading

STALE_CLAIM_MS = 300_000  # a claim older than this was left by an invocation that died, and can be retaken
SEQ_GAP = 3  # a fault reading continues a streak if its sequence number is at most this far past the last one
READING_TTL_S = 3 * 24 * 3600
ARCHIVE_TTL_S = 90 * 24 * 3600
BUDGET_TTL_S = 2 * 3600


class Store(Protocol):
    def save_reading(self, reading: Reading) -> None: ...
    def recent_readings(self, thing: str, count: int) -> list[Reading]: ...
    def pending_bump(self, thing: str, key: str, seq: int) -> int: ...
    def healthy_bump(self, thing: str) -> int: ...
    def clear_healthy(self, thing: str) -> None: ...
    def get_incident(self, feeder: str, key: str) -> Incident | None: ...
    def save_incident(self, incident: Incident) -> None: ...
    def update_incident(self, incident: Incident) -> None: ...
    def set_triage(self, feeder: str, key: str, state: str, notification: dict | None, *,
                   reset_attempts: bool = False) -> None: ...
    def list_open(self, feeder: str) -> list[Incident]: ...
    def history(self, feeder: str, limit: int) -> list[Incident]: ...
    def archive(self, incident: Incident) -> None: ...
    def claim_triage(self, feeder: str, key: str, now_ms: int) -> bool: ...
    def bump_model_calls(self, hour: int) -> int: ...


class MemoryStore:
    def __init__(self) -> None:
        self.readings: dict[str, list[Reading]] = defaultdict(list)
        self.state: dict[str, dict] = {}
        self.incidents: dict[tuple[str, str], Incident] = {}
        self.archived: dict[str, list[Incident]] = defaultdict(list)
        self.budget: dict[int, int] = defaultdict(int)
        self.claimed_at: dict[tuple[str, str], int] = {}

    def save_reading(self, reading: Reading) -> None:
        self.readings[reading.thing].append(reading)

    def recent_readings(self, thing: str, count: int) -> list[Reading]:
        return list(self.readings[thing][-count:][::-1])  # newest first

    def pending_bump(self, thing: str, key: str, seq: int) -> int:
        s = self.state.setdefault(thing, {"fault_key": "", "fault_n": 0, "last_seq": -10, "healthy_n": 0})
        continues = s["fault_key"] == key and 0 < seq - s["last_seq"] <= SEQ_GAP
        s.update(fault_key=key, fault_n=s["fault_n"] + 1 if continues else 1, last_seq=seq, healthy_n=0)
        return s["fault_n"]

    def healthy_bump(self, thing: str) -> int:
        s = self.state.setdefault(thing, {"fault_key": "", "fault_n": 0, "last_seq": -10, "healthy_n": 0})
        s.update(fault_n=0, healthy_n=s["healthy_n"] + 1)
        return s["healthy_n"]

    def clear_healthy(self, thing: str) -> None:
        if thing in self.state:
            self.state[thing]["healthy_n"] = 0

    def get_incident(self, feeder: str, key: str) -> Incident | None:
        inc = self.incidents.get((feeder, key))
        return Incident.from_dict(inc.to_dict()) if inc else None  # a copy, as a database would return

    def save_incident(self, incident: Incident) -> None:
        self.incidents[(incident.feeder, incident.key)] = Incident.from_dict(incident.to_dict())

    def update_incident(self, incident: Incident) -> None:
        stored = self.incidents[(incident.feeder, incident.key)]
        fresh = Incident.from_dict(incident.to_dict())
        fresh.triage_state, fresh.attempts, fresh.notification = stored.triage_state, stored.attempts, stored.notification
        self.incidents[(incident.feeder, incident.key)] = fresh

    def set_triage(self, feeder: str, key: str, state: str, notification: dict | None, *,
                   reset_attempts: bool = False) -> None:
        stored = self.incidents[(feeder, key)]
        stored.triage_state = state
        if reset_attempts:
            stored.attempts = 0
        if notification is not None:
            stored.notification = json.loads(json.dumps(notification))

    def list_open(self, feeder: str) -> list[Incident]:
        found = [Incident.from_dict(i.to_dict()) for (f, _), i in self.incidents.items() if f == feeder and i.status == OPEN]
        return sorted(found, key=lambda i: (i.opened_ms, i.id))

    def history(self, feeder: str, limit: int) -> list[Incident]:
        return list(reversed(self.archived[feeder]))[:limit]

    def archive(self, incident: Incident) -> None:
        self.archived[incident.feeder].append(Incident.from_dict(incident.to_dict()))

    def claim_triage(self, feeder: str, key: str, now_ms: int) -> bool:
        inc = self.incidents.get((feeder, key))
        if inc is None or inc.attempts >= MAX_ATTEMPTS:
            return False
        stale = inc.triage_state == CLAIMED and now_ms - self.claimed_at.get((feeder, key), 0) > STALE_CLAIM_MS
        if inc.triage_state not in (NEW, FAILED) and not stale:
            return False
        inc.triage_state, inc.attempts = CLAIMED, inc.attempts + 1
        self.claimed_at[(feeder, key)] = now_ms
        return True

    def bump_model_calls(self, hour: int) -> int:
        self.budget[hour] += 1
        return self.budget[hour]


class DynamoStore:
    """DynamoDB implementation, written against the low-level client so every request can be checked offline."""

    def __init__(self, client, table: str) -> None:
        self.db, self.table = client, table

    # -- readings
    def save_reading(self, reading: Reading) -> None:
        self.db.put_item(TableName=self.table, Item={
            "pk": {"S": f"R#{reading.thing}"}, "sk": {"S": f"{reading.received_ms:016d}#{reading.seq:010d}"},
            "doc": {"S": json.dumps(reading.to_dict(), separators=(",", ":"))},
            "ttl": {"N": str(reading.received_ms // 1000 + READING_TTL_S)}})

    def recent_readings(self, thing: str, count: int) -> list[Reading]:
        out = self.db.query(TableName=self.table, KeyConditionExpression="pk = :pk",
                            ExpressionAttributeValues={":pk": {"S": f"R#{thing}"}}, ScanIndexForward=False,
                            Limit=count, ConsistentRead=True)
        return [Reading.from_dict(json.loads(i["doc"]["S"])) for i in out.get("Items", [])]

    # -- counters
    @staticmethod
    def _state_key(thing: str) -> dict:
        return {"pk": {"S": f"STATE#{thing}"}, "sk": {"S": "-"}}

    def pending_bump(self, thing: str, key: str, seq: int) -> int:
        """Count this fault reading. The streak continues only if it is the same fault, a short step after the
        last reading, and no healthy reading came in between (a healthy reading sets fault_n back to zero)."""
        try:
            out = self.db.update_item(
                TableName=self.table, Key=self._state_key(thing),
                UpdateExpression="ADD fault_n :one SET last_seq = :seq, healthy_n = :zero",
                ConditionExpression="fault_key = :k AND last_seq BETWEEN :lo AND :hi",
                ExpressionAttributeValues={":one": {"N": "1"}, ":k": {"S": key}, ":seq": {"N": str(seq)},
                                           ":zero": {"N": "0"}, ":lo": {"N": str(seq - SEQ_GAP)},
                                           ":hi": {"N": str(seq - 1)}},
                ReturnValues="UPDATED_NEW")
            return int(out["Attributes"]["fault_n"]["N"])
        except self.db.exceptions.ConditionalCheckFailedException:
            self.db.put_item(TableName=self.table, Item={
                **self._state_key(thing), "fault_key": {"S": key}, "fault_n": {"N": "1"}, "last_seq": {"N": str(seq)},
                "healthy_n": {"N": "0"}})
            return 1

    def healthy_bump(self, thing: str) -> int:
        out = self.db.update_item(
            TableName=self.table, Key=self._state_key(thing), UpdateExpression="ADD healthy_n :one SET fault_n = :zero",
            ExpressionAttributeValues={":one": {"N": "1"}, ":zero": {"N": "0"}}, ReturnValues="UPDATED_NEW")
        return int(out["Attributes"]["healthy_n"]["N"])

    def clear_healthy(self, thing: str) -> None:
        self.db.update_item(TableName=self.table, Key=self._state_key(thing), UpdateExpression="SET healthy_n = :zero",
                            ExpressionAttributeValues={":zero": {"N": "0"}})

    # -- incidents
    _TRIAGE_FIELDS = ("triage_state", "attempts", "notification")

    def _doc(self, incident: Incident) -> str:
        data = {k: v for k, v in incident.to_dict().items() if k not in self._TRIAGE_FIELDS}
        return json.dumps(data, separators=(",", ":"))

    def _inc_item(self, incident: Incident) -> dict:
        item = {"pk": {"S": f"INC#{incident.feeder}"}, "sk": {"S": incident.key}, "status": {"S": incident.status},
                "triage_state": {"S": incident.triage_state}, "attempts": {"N": str(incident.attempts)},
                "doc": {"S": self._doc(incident)}}
        if incident.notification is not None:
            item["notification"] = {"S": json.dumps(incident.notification, separators=(",", ":"))}
        return item

    @staticmethod
    def _load(item: dict) -> Incident:
        data = json.loads(item["doc"]["S"])
        data["triage_state"] = item["triage_state"]["S"]
        data["attempts"] = int(item["attempts"]["N"])
        data["notification"] = json.loads(item["notification"]["S"]) if "notification" in item else None
        return Incident.from_dict(data)

    def get_incident(self, feeder: str, key: str) -> Incident | None:
        out = self.db.get_item(TableName=self.table, Key={"pk": {"S": f"INC#{feeder}"}, "sk": {"S": key}},
                               ConsistentRead=True)
        return self._load(out["Item"]) if "Item" in out else None

    def save_incident(self, incident: Incident) -> None:
        self.db.put_item(TableName=self.table, Item=self._inc_item(incident))

    def update_incident(self, incident: Incident) -> None:
        """Change the incident's facts without touching the triage attributes."""
        self.db.update_item(
            TableName=self.table, Key={"pk": {"S": f"INC#{incident.feeder}"}, "sk": {"S": incident.key}},
            UpdateExpression="SET #s = :s, doc = :doc", ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": {"S": incident.status}, ":doc": {"S": self._doc(incident)}})

    def set_triage(self, feeder: str, key: str, state: str, notification: dict | None, *,
                   reset_attempts: bool = False) -> None:
        sets = ["triage_state = :t"]
        values = {":t": {"S": state}}
        if reset_attempts:
            sets.append("attempts = :zero")
            values[":zero"] = {"N": "0"}
        if notification is not None:
            sets.append("notification = :n")
            values[":n"] = {"S": json.dumps(notification, separators=(",", ":"))}
        self.db.update_item(TableName=self.table, Key={"pk": {"S": f"INC#{feeder}"}, "sk": {"S": key}},
                            UpdateExpression="SET " + ", ".join(sets), ConditionExpression="attribute_exists(pk)",
                            ExpressionAttributeValues=values)

    def list_open(self, feeder: str) -> list[Incident]:
        out = self.db.query(TableName=self.table, KeyConditionExpression="pk = :pk",
                            FilterExpression="#s = :open", ExpressionAttributeNames={"#s": "status"},
                            ExpressionAttributeValues={":pk": {"S": f"INC#{feeder}"}, ":open": {"S": OPEN}},
                            ConsistentRead=True)
        found = [self._load(i) for i in out.get("Items", [])]
        return sorted(found, key=lambda i: (i.opened_ms, i.id))

    def history(self, feeder: str, limit: int) -> list[Incident]:
        out = self.db.query(TableName=self.table, KeyConditionExpression="pk = :pk",
                            ExpressionAttributeValues={":pk": {"S": f"ARC#{feeder}"}}, ScanIndexForward=False,
                            Limit=limit)
        return [self._archived(i) for i in out.get("Items", [])]

    def archive(self, incident: Incident) -> None:
        ttl = (incident.resolved_ms or incident.last_seen_ms) // 1000 + ARCHIVE_TTL_S
        self.db.put_item(TableName=self.table, Item={
            "pk": {"S": f"ARC#{incident.feeder}"}, "sk": {"S": f"{incident.opened_ms:016d}#{incident.id}"},
            "doc": {"S": json.dumps(incident.to_dict(), separators=(",", ":"))}, "ttl": {"N": str(ttl)}})

    @staticmethod
    def _archived(item: dict) -> Incident:
        return Incident.from_dict(json.loads(item["doc"]["S"]))

    def claim_triage(self, feeder: str, key: str, now_ms: int) -> bool:
        """Atomically move new or failed (or a stale claim) to claimed, so two invocations never page twice."""
        try:
            self.db.update_item(
                TableName=self.table, Key={"pk": {"S": f"INC#{feeder}"}, "sk": {"S": key}},
                UpdateExpression="SET triage_state = :claimed, claimed_ms = :now ADD attempts :one",
                ConditionExpression=("attribute_exists(pk) AND attempts < :max AND (triage_state IN (:new, :failed) "
                                     "OR (triage_state = :claimed AND claimed_ms < :stale))"),
                ExpressionAttributeValues={":claimed": {"S": CLAIMED}, ":one": {"N": "1"}, ":new": {"S": NEW},
                                           ":failed": {"S": FAILED}, ":max": {"N": str(MAX_ATTEMPTS)},
                                           ":now": {"N": str(now_ms)}, ":stale": {"N": str(now_ms - STALE_CLAIM_MS)}})
            return True
        except self.db.exceptions.ConditionalCheckFailedException:
            return False

    def bump_model_calls(self, hour: int) -> int:
        out = self.db.update_item(
            TableName=self.table, Key={"pk": {"S": f"BUDGET#{hour}"}, "sk": {"S": "-"}},
            UpdateExpression="ADD n :one SET #t = :ttl", ExpressionAttributeNames={"#t": "ttl"},
            ExpressionAttributeValues={":one": {"N": "1"}, ":ttl": {"N": str(hour * 3600 + BUDGET_TTL_S)}},
            ReturnValues="UPDATED_NEW")
        return int(out["Attributes"]["n"]["N"])
