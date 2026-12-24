"""Turning an incident into a page, on the cheapest tier that is safe.

Tier "rules": the deterministic template. Used whenever the rules are sure of the case.
Tier "agent": the model's draft, used only if it passes the gate.
Fallbacks, all of which send the template: the model is disabled or over budget, the model
call failed, or the gate rejected the draft. The page always goes out.
"""

import logging
from dataclasses import dataclass

from .agent import AgentError, ToolBox
from .config import Config
from .faults import Dispatch, subject_for, template_dispatch
from .gate import check_dispatch
from .incidents import Incident
from .notify import SAFETY_FOOTER, Notifier, Page
from .store import Store
from .topology import Topology

LOG = logging.getLogger(__name__)

TIER_RULES = "rules"
TIER_AGENT = "agent"
TIER_NO_MODEL = "rules_no_model"
TIER_BUDGET = "rules_over_budget"
TIER_REJECTED = "rules_after_gate_rejected_draft"
TIER_FAILED = "rules_after_model_failed"


@dataclass
class Context:
    store: Store
    topology: Topology
    notifier: Notifier
    config: Config
    agent: object | None = None  # anything with run(facts, tools) -> AgentResult


def build_facts(incident: Incident, ctx: Context) -> dict:
    feeder = ctx.topology.feeders[incident.feeder]
    others = [i for i in ctx.store.list_open(incident.feeder) if i.id != incident.id]
    return {
        "incident": incident.id, "feeder": incident.feeder, "sensor_node": incident.thing,
        "rules_minimum_severity": incident.severity,
        "primary_finding": incident.observations[0],
        "other_findings_in_the_same_reading": incident.observations[1:],
        "why_the_rules_asked_for_help": incident.reasons,
        "times_seen": incident.occurrences, "times_returned_after_clearing": incident.flaps,
        "other_open_incidents": [{"id": i.id, "kind": i.kind, "location": i.location, "severity": i.severity}
                                 for i in others],
        "feeder_layout": feeder.layout(),
    }


def compose(dispatch: Dispatch, incident: Incident, feeder_zone: str, source: str) -> str:
    actions = "; ".join(f"{a['action']} {a['target']}" + (f" ({a['note']})" if a["note"] else "")
                        for a in dispatch.actions)
    return "\n".join([
        f"{incident.id} | {dispatch.severity.upper()} | Feeder {incident.feeder} ({feeder_zone})",
        dispatch.message.strip(),
        f"Location: {dispatch.location}",
        f"Suggested actions: {actions}",
        f"Source: {source}",
        SAFETY_FOOTER,
    ])


def _compact(transcript: list[dict]) -> list[dict]:
    return [{k: v for k, v in step.items() if k in ("tool", "input", "error", "result_chars")} for step in transcript][:12]


def triage(incident: Incident, ctx: Context, now_ms: int) -> dict:
    """Choose the tier, build the page, send it and return the record stored on the incident."""
    feeder = ctx.topology.feeders[incident.feeder]
    primary = incident.primary
    dispatch = template_dispatch(primary, incident.supporting, feeder)
    tier, record = TIER_RULES, {"model": None, "gate": None, "error": None, "transcript": None}

    if incident.reasons:
        if ctx.agent is None:
            tier = TIER_NO_MODEL
        elif ctx.store.bump_model_calls(now_ms // 3_600_000) > ctx.config.model_calls_per_hour:
            tier = TIER_BUDGET
        else:
            tier = _ask_model(incident, ctx, dispatch, record)
            if tier == TIER_AGENT:
                dispatch = Dispatch(**record.pop("_dispatch"))
            record.pop("_dispatch", None)

    source = "rules" if tier != TIER_AGENT else f"agent ({record['model']['id']}), checked by the safety gate"
    if tier not in (TIER_RULES, TIER_AGENT):
        source = f"rules ({tier.replace('rules_', '').replace('_', ' ')})"
    body = compose(dispatch, incident, feeder.crew_zone, source)
    subject = subject_for(dispatch.severity, feeder, primary)
    page = Page(incident.id, incident.feeder, dispatch.severity, subject, body, tier)
    message_id = ctx.notifier.send(page)
    return {"tier": tier, "subject": subject, "body": body, "severity": dispatch.severity,
            "message_id": message_id, "sent_ms": now_ms, **record}


def _ask_model(incident: Incident, ctx: Context, template: Dispatch, record: dict) -> str:
    primary = incident.primary
    feeder = ctx.topology.feeders[incident.feeder]
    try:
        result = ctx.agent.run(build_facts(incident, ctx), ToolBox(ctx.store, ctx.topology, incident.feeder, incident.thing))
    except AgentError as exc:
        record["error"] = str(exc)
        return TIER_FAILED
    except Exception as exc:  # the call failed (network, access, quota): the page must still go out
        LOG.exception("model call failed for %s", incident.id)
        record["error"] = f"{type(exc).__name__}: {exc}"[:300]
        return TIER_FAILED

    gate = check_dispatch(result.dispatch, primary=primary, baseline=incident.severity, feeder=feeder,
                          known_numbers=result.known_numbers)
    record["model"] = {"id": result.model_id, "turns": result.turns, "usage": result.usage}
    record["gate"] = {"ok": gate.ok, "violations": gate.violations}
    record["transcript"] = _compact(result.transcript)
    if not gate.ok:
        record["rejected_draft"] = result.dispatch
        return TIER_REJECTED
    record["_dispatch"] = {k: result.dispatch[k] for k in
                           ("severity", "summary", "probable_cause", "location", "actions", "message")}
    return TIER_AGENT
