"""The two stores must behave the same, and every DynamoDB request must be valid for the real API."""

import json

import boto3
import pytest
from botocore.stub import Stubber
from fakes import FakeDynamo, ValidationException, make_context, make_reading

from pole2page.engine import process_reading
from pole2page.incidents import NEW, Incident
from pole2page.sim import MAIN_CUT_P3, START_MS
from pole2page.store import ARCHIVE_TTL_S, READING_TTL_S, DynamoStore, MemoryStore


def stores():
    return [MemoryStore(), DynamoStore(FakeDynamo(), "table")]


def incident(**changes):
    base = dict(id="INC-1", feeder="F1", thing="gridguard-node-1", key="MAIN_CUT:P3", kind="MAIN_CUT", location="P3",
                severity="critical", status="open", opened_ms=START_MS, last_seen_ms=START_MS,
                observations=[{"kind": "MAIN_CUT", "code": "X", "location": "P3", "severity": "critical", "summary": "s",
                               "source": "device", "evidence": {"distance_m": 1.6}}])
    base.update(changes)
    return Incident(**base)


@pytest.mark.parametrize("store", stores(), ids=["memory", "dynamo"])
class TestBothStores:
    def test_readings_come_back_newest_first_with_every_field(self, store):
        for seq in range(1, 6):
            store.save_reading(make_reading(seq, MAIN_CUT_P3))
        rows = store.recent_readings("gridguard-node-1", 3)
        assert [r.seq for r in rows] == [5, 4, 3] and rows[0] == make_reading(5, MAIN_CUT_P3)
        assert store.recent_readings("nobody", 3) == []

    def test_streak_counting(self, store):
        t, k = "gridguard-node-1", "MAIN_CUT:P3"
        assert [store.pending_bump(t, k, s) for s in (1, 2, 3)] == [1, 2, 3]
        assert store.pending_bump(t, k, 5) == 4          # one message lost: still the same streak
        assert store.pending_bump(t, k, 20) == 1         # a long gap starts again
        assert store.pending_bump(t, "OTHER:P1", 21) == 1
        assert store.pending_bump(t, "OTHER:P1", 21) == 1  # a repeated sequence number is not a new reading
        assert store.pending_bump(t, "OTHER:P1", 22) == 2

    def test_a_healthy_reading_ends_the_fault_streak_and_counts_up(self, store):
        t, k = "gridguard-node-1", "MAIN_CUT:P3"
        store.pending_bump(t, k, 1); store.pending_bump(t, k, 2)
        assert [store.healthy_bump(t) for _ in range(3)] == [1, 2, 3]
        assert store.pending_bump(t, k, 6) == 1          # restarted by the healthy readings in between
        store.healthy_bump(t)
        store.clear_healthy(t)
        assert store.healthy_bump(t) == 1

    def test_incident_lifecycle(self, store):
        assert store.get_incident("F1", "MAIN_CUT:P3") is None
        store.save_incident(incident())
        got = store.get_incident("F1", "MAIN_CUT:P3")
        assert got == incident() and got.triage_state == NEW and got.primary.evidence == {"distance_m": 1.6}
        assert [i.id for i in store.list_open("F1")] == ["INC-1"] and store.list_open("F2") == []
        resolved = incident(status="resolved", resolved_ms=START_MS + 5000)
        store.update_incident(resolved)
        assert store.list_open("F1") == [] and store.get_incident("F1", "MAIN_CUT:P3").status == "resolved"
        store.archive(resolved)
        assert [i.id for i in store.history("F1", 5)] == ["INC-1"]

    def test_history_is_newest_first_and_limited(self, store):
        for n in range(1, 5):
            store.archive(incident(id=f"INC-{n}", opened_ms=START_MS + n * 1000, resolved_ms=START_MS + n * 1000 + 1))
        assert [i.id for i in store.history("F1", 3)] == ["INC-4", "INC-3", "INC-2"]

    def test_open_incidents_are_sorted_by_start(self, store):
        store.save_incident(incident(id="INC-B", key="B:1", opened_ms=START_MS + 9))
        store.save_incident(incident(id="INC-A", key="A:1", opened_ms=START_MS + 1))
        assert [i.id for i in store.list_open("F1")] == ["INC-A", "INC-B"]

    def test_triage_claims(self, store):
        store.save_incident(incident())
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is True
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is False
        store.set_triage("F1", "MAIN_CUT:P3", "failed", {"error": "x"})
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is True
        store.set_triage("F1", "MAIN_CUT:P3", "failed", None)
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is True
        store.set_triage("F1", "MAIN_CUT:P3", "failed", None)
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is False      # three attempts are enough
        store.set_triage("F1", "MAIN_CUT:P3", "new", None, reset_attempts=True)
        assert store.claim_triage("F1", "MAIN_CUT:P3", START_MS) is True
        assert store.claim_triage("F1", "NOPE:1", START_MS) is False

    def test_the_notification_survives_updates(self, store):
        store.save_incident(incident())
        store.claim_triage("F1", "MAIN_CUT:P3", START_MS)
        store.set_triage("F1", "MAIN_CUT:P3", "sent", {"tier": "rules", "subject": "s"})
        store.update_incident(incident(occurrences=7))
        got = store.get_incident("F1", "MAIN_CUT:P3")
        assert got.occurrences == 7 and got.triage_state == "sent" and got.notification == {"tier": "rules", "subject": "s"}

    def test_model_call_budget(self, store):
        assert [store.bump_model_calls(500) for _ in range(3)] == [1, 2, 3] and store.bump_model_calls(501) == 1


# --------------------------------------------------------------------------- DynamoDB specifics


def test_every_request_is_valid_for_the_real_dynamodb_api():
    """FakeDynamo validates each call against botocore's DynamoDB model and DynamoDB's expression rules."""
    ctx = make_context("dynamo")
    from pole2page.sim import run
    for name in ("main_cut_p3", "flapping", "second_fault", "storm"):
        run(name, ctx)
    ops = {op for op, _ in ctx.store.db.calls}
    assert {"PutItem", "GetItem", "UpdateItem", "Query", "DeleteItem"} >= ops and {"PutItem", "UpdateItem", "Query"} <= ops


def test_reserved_words_in_expressions_would_be_caught_by_the_fake():
    db = FakeDynamo()
    with pytest.raises(ValidationException, match="reserved word"):
        db.query(TableName="t", KeyConditionExpression="pk = :pk", FilterExpression="status = :open",
                 ExpressionAttributeValues={":pk": {"S": "x"}, ":open": {"S": "open"}})
    with pytest.raises(ValidationException, match="unused or missing"):
        db.query(TableName="t", KeyConditionExpression="pk = :pk",
                 ExpressionAttributeValues={":pk": {"S": "x"}, ":extra": {"S": "y"}})


def test_stored_items_have_the_documented_layout_and_ttl():
    db = FakeDynamo()
    store = DynamoStore(db, "table")
    r = make_reading(1, MAIN_CUT_P3)
    store.save_reading(r)
    store.save_incident(incident())
    store.archive(incident(resolved_ms=START_MS + 1000))
    reading_item = db.items[("R#gridguard-node-1", f"{r.received_ms:016d}#0000000001")]
    assert int(reading_item["ttl"]["N"]) == r.received_ms // 1000 + READING_TTL_S
    assert json.loads(reading_item["doc"]["S"])["rc1"]["code"] == "MAIN_CUT_POLE3"
    inc_item = db.items[("INC#F1", "MAIN_CUT:P3")]
    assert inc_item["status"]["S"] == "open" and inc_item["triage_state"]["S"] == "new" and "ttl" not in inc_item
    assert "triage_state" not in json.loads(inc_item["doc"]["S"])
    assert int(db.items[("ARC#F1", f"{START_MS:016d}#INC-1")]["ttl"]["N"]) == (START_MS + 1000) // 1000 + ARCHIVE_TTL_S


def test_the_cost_of_a_reading_is_small_and_known():
    """A healthy reading is one write. A faulty reading is a stored reading plus a state update."""
    ctx = make_context("dynamo")

    def ops(seq, overrides):
        ctx.store.db.calls.clear()
        process_reading(make_reading(seq, overrides), ctx)
        return [op for op, _ in ctx.store.db.calls]

    assert ops(1, {}) == ["UpdateItem"]
    assert ops(2, MAIN_CUT_P3) == ["PutItem", "UpdateItem", "PutItem"]     # reading, state (new streak), state created
    assert ops(3, MAIN_CUT_P3) == ["PutItem", "UpdateItem"]
    assert ops(4, MAIN_CUT_P3)[:2] == ["PutItem", "UpdateItem"]            # then the incident is opened and paged
    assert ops(5, MAIN_CUT_P3) == ["PutItem", "UpdateItem", "GetItem", "UpdateItem"]   # an open incident absorbs it


def test_dynamo_calls_validate_against_a_real_client_model_with_the_stubber():
    client = boto3.client("dynamodb", region_name="ap-south-1", aws_access_key_id="x", aws_secret_access_key="x")
    store = DynamoStore(client, "t")
    with Stubber(client) as stub:
        stub.add_response("query", {"Items": [], "Count": 0}, {
            "TableName": "t", "KeyConditionExpression": "pk = :pk", "FilterExpression": "#s = :open",
            "ExpressionAttributeNames": {"#s": "status"}, "ExpressionAttributeValues": {":pk": {"S": "INC#F1"}, ":open": {"S": "open"}},
            "ConsistentRead": True})
        assert store.list_open("F1") == []
        stub.add_response("query", {"Items": [], "Count": 0}, {
            "TableName": "t", "KeyConditionExpression": "pk = :pk", "ExpressionAttributeValues": {":pk": {"S": "R#n"}},
            "ScanIndexForward": False, "Limit": 5, "ConsistentRead": True})
        assert store.recent_readings("n", 5) == []
