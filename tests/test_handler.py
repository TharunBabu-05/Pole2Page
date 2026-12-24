import base64
import json

import boto3
import pytest
from botocore.stub import Stubber
from fakes import FakeDynamo

from pole2page import handler
from pole2page.notify import SAFETY_FOOTER, Page, SnsNotifier, clean_subject
from pole2page.sim import MAIN_CUT_P3, START_MS, build_payload

ENV = {"TABLE_NAME": "table", "TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:topic", "MODEL_ID": "none"}


class FakeSns:
    def __init__(self):
        self.published = []

    def publish(self, **kwargs):
        self.published.append(kwargs)
        return {"MessageId": f"m-{len(self.published)}"}


def iot_event(seq, overrides=None, thing="gridguard-node-1"):
    raw = json.dumps(build_payload(overrides or {}, seq)).encode()
    return {"thing": thing, "received_ms": START_MS + seq * 1000, "payload_b64": base64.b64encode(raw).decode()}


@pytest.fixture
def lam(monkeypatch):
    sns = FakeSns()
    monkeypatch.setattr(handler, "_ctx", handler.build_context(ENV, dynamodb=FakeDynamo(), sns=sns))
    return sns


def test_a_cut_flows_from_the_iot_event_to_an_sns_message(lam):
    results = [handler.lambda_handler(iot_event(s, MAIN_CUT_P3), None)["status"] for s in range(1, 5)]
    assert results == ["debouncing", "debouncing", "paged", "updated"]
    assert len(lam.published) == 1
    message = lam.published[0]
    assert message["Subject"] == "[CRITICAL] F1: main line cut at P3" and message["Message"].endswith(SAFETY_FOOTER)
    assert message["MessageAttributes"]["severity"] == {"DataType": "String", "StringValue": "critical"}
    assert message["TopicArn"] == ENV["TOPIC_ARN"]


def test_the_response_names_the_incident_and_tier(lam):
    for s in range(1, 3):
        handler.lambda_handler(iot_event(s, MAIN_CUT_P3), None)
    out = handler.lambda_handler(iot_event(3, MAIN_CUT_P3), None)
    assert out["status"] == "paged" and out["tier"] == "rules" and out["incident"].startswith("INC-")


@pytest.mark.parametrize("event", [
    {}, {"thing": "gridguard-node-1"}, {"thing": "a b", "received_ms": START_MS, "payload_b64": "e30="},
    {"thing": "gridguard-node-1", "received_ms": START_MS, "payload_b64": "!!!"},
    {"thing": "gridguard-node-1", "received_ms": START_MS, "payload_b64": base64.b64encode(b"not json").decode()},
    {"thing": "gridguard-node-1", "received_ms": START_MS, "payload_b64": base64.b64encode(b'{"v":1}').decode()},
])
def test_bad_messages_are_rejected_without_failing_the_invocation(lam, event):
    out = handler.lambda_handler(event, None)
    assert out["status"] == "rejected" and out["problems"] and lam.published == []


def test_a_message_from_an_unknown_sensor_is_ignored(lam):
    assert handler.lambda_handler(iot_event(1, MAIN_CUT_P3, thing="stranger-9"), None)["status"] == "unknown_sensor"


def test_a_failing_page_makes_the_invocation_fail_and_is_retried_by_the_next_message(lam):
    class Down(FakeSns):
        def publish(self, **kwargs):
            raise RuntimeError("SNS is down")

    handler._ctx.notifier = SnsNotifier(Down(), ENV["TOPIC_ARN"])
    for s in (1, 2):
        handler.lambda_handler(iot_event(s, MAIN_CUT_P3), None)
    with pytest.raises(RuntimeError, match="SNS is down"):
        handler.lambda_handler(iot_event(3, MAIN_CUT_P3), None)
    handler._ctx.notifier = SnsNotifier(lam, ENV["TOPIC_ARN"])
    assert handler.lambda_handler(iot_event(4, MAIN_CUT_P3), None)["status"] == "retried" and len(lam.published) == 1


# ------------------------------------------------------------------------- configuration


def test_the_context_is_built_from_the_environment():
    ctx = handler.build_context({**ENV, "CONFIRM_COUNT": "5", "MODEL_CALLS_PER_HOUR": "3"}, dynamodb=FakeDynamo(), sns=FakeSns())
    assert ctx.config.confirm_count == 5 and ctx.config.model_calls_per_hour == 3 and ctx.agent is None
    ctx = handler.build_context({**ENV, "MODEL_ID": "global.amazon.nova-2-lite-v1:0"}, dynamodb=FakeDynamo(), sns=FakeSns(), bedrock=object())
    assert ctx.agent.model_id == "global.amazon.nova-2-lite-v1:0"


@pytest.mark.parametrize("env, fragment", [
    ({}, "TABLE_NAME and TOPIC_ARN"), ({"TABLE_NAME": "t"}, "TABLE_NAME and TOPIC_ARN"),
    ({**ENV, "CONFIRM_COUNT": "0"}, "CONFIRM_COUNT must be between"), ({**ENV, "RESOLVE_COUNT": "many"}, "must be a whole number"),
    ({**ENV, "COOLDOWN_S": "-1"}, "COOLDOWN_S must be between"), ({**ENV, "MODEL_CALLS_PER_HOUR": "99999"}, "must be between"),
])
def test_bad_configuration_fails_loudly_at_start(env, fragment):
    with pytest.raises((RuntimeError, ValueError), match=fragment):
        handler.build_context(env, dynamodb=FakeDynamo(), sns=FakeSns())


def test_blank_settings_use_the_defaults():
    ctx = handler.build_context({**ENV, "CONFIRM_COUNT": " "}, dynamodb=FakeDynamo(), sns=FakeSns())
    assert ctx.config.confirm_count == 3


# ----------------------------------------------------------------------------- SNS


def test_the_sns_request_is_valid_for_the_real_api():
    client = boto3.client("sns", region_name="ap-south-1", aws_access_key_id="x", aws_secret_access_key="x")
    page = Page("INC-1", "F1", "critical", "[CRITICAL] F1: cut", "body", "rules")
    expected = {"TopicArn": ENV["TOPIC_ARN"], "Subject": "[CRITICAL] F1: cut", "Message": "body", "MessageAttributes": {
        "severity": {"DataType": "String", "StringValue": "critical"}, "feeder": {"DataType": "String", "StringValue": "F1"},
        "tier": {"DataType": "String", "StringValue": "rules"}}}
    with Stubber(client) as stub:
        stub.add_response("publish", {"MessageId": "abc"}, expected)
        assert SnsNotifier(client, ENV["TOPIC_ARN"]).send(page) == "abc"


def test_subjects_are_one_line_of_ascii_up_to_100_characters():
    assert clean_subject("a\nb\u2014c") == "a?b?c" and len(clean_subject("x" * 500)) == 100
