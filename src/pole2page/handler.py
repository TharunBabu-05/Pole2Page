"""Lambda entry point: one telemetry message from the IoT rule in, at most one page out.

The IoT rule (template.yaml) passes three fields:
  thing         the sensor node's name, taken from the MQTT topic the broker authenticated
  received_ms   the broker's timestamp
  payload_b64   the raw message, base64-encoded, so a device cannot overwrite the other two

Environment: TABLE_NAME, TOPIC_ARN, MODEL_ID (the Bedrock model, or none), TOPOLOGY_PATH (optional),
CONFIRM_COUNT, RESOLVE_COUNT, COOLDOWN_S, MODEL_CALLS_PER_HOUR (see config.py).
"""

import logging
import os

from .agent import BedrockAgent
from .config import Config
from .engine import process_reading
from .notify import SnsNotifier
from .store import DynamoStore
from .telemetry import TelemetryError, decode_iot_event, parse_telemetry
from .topology import load_topology
from .triage import Context

LOG = logging.getLogger()
LOG.setLevel(logging.INFO)

_ctx: Context | None = None


def build_context(env: dict | None = None, *, dynamodb=None, sns=None, bedrock=None) -> Context:
    env = os.environ if env is None else env
    import boto3

    table, topic = env.get("TABLE_NAME", ""), env.get("TOPIC_ARN", "")
    if not table or not topic:
        raise RuntimeError("TABLE_NAME and TOPIC_ARN must be set")
    model_id = (env.get("MODEL_ID") or "none").strip()
    agent = None
    if model_id.lower() != "none":
        if bedrock is None:
            from .bedrock_client import make_client

            bedrock = make_client()
        agent = BedrockAgent(bedrock, model_id)
    return Context(
        store=DynamoStore(dynamodb or boto3.client("dynamodb"), table),
        topology=load_topology(env.get("TOPOLOGY_PATH") or None),
        notifier=SnsNotifier(sns or boto3.client("sns"), topic),
        config=Config.from_env(env), agent=agent)


def lambda_handler(event, context):
    global _ctx
    if _ctx is None:
        _ctx = build_context()
    try:
        thing, received_ms, raw = decode_iot_event(event)
        reading = parse_telemetry(raw, thing=thing, received_ms=received_ms)
    except TelemetryError as exc:
        # A bad message from a device is not an error of ours, so it does not fail the invocation.
        LOG.warning("rejected a message: %s", exc)
        return {"status": "rejected", "problems": exc.problems[:5]}
    outcome = process_reading(reading, _ctx)
    LOG.info("%s seq=%d -> %s %s", reading.thing, reading.seq, outcome.action, outcome.incident_id or "")
    return {"status": outcome.action, "incident": outcome.incident_id, "tier": outcome.tier}
