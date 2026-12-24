"""Reading in, page out: debounce, open or update an incident, triage once, resolve when healthy.

Each step is written so that a repeated or concurrent invocation is harmless:
a fault must repeat before it counts, an open incident absorbs further readings without paging
again, and the right to send a page is claimed atomically in the store.
"""

import logging
from dataclasses import dataclass

from .faults import RANK, classify, subject_for
from .incidents import FAILED, MAX_ATTEMPTS, NEW, OPEN, RESOLVED, SENT, Incident, incident_id
from .notify import SAFETY_FOOTER, Page
from .telemetry import Reading
from .triage import Context, triage

LOG = logging.getLogger(__name__)


@dataclass
class Outcome:
    action: str
    incident_id: str | None = None
    tier: str | None = None
    detail: str = ""


def process_reading(reading: Reading, ctx: Context) -> Outcome:
    feeder = ctx.topology.feeder_of(reading.thing)
    if feeder is None:
        return Outcome("unknown_sensor", detail=f"{reading.thing} is not on any feeder")

    cls = classify(reading, feeder)
    primary = cls.primary
    if primary is not None or reading.seq % ctx.config.healthy_sample_every == 0:
        ctx.store.save_reading(reading)

    if primary is None:
        return _healthy(reading, ctx, feeder.id)

    streak = ctx.store.pending_bump(reading.thing, primary.key, reading.seq)
    if streak < ctx.config.confirm_count:
        return Outcome("debouncing", detail=f"{primary.key} seen {streak} of {ctx.config.confirm_count} times")

    now = reading.received_ms
    observations = [o.to_dict() for o in cls.observations]
    existing = ctx.store.get_incident(feeder.id, primary.key)

    if existing is not None and existing.status == OPEN:
        existing.last_seen_ms, existing.occurrences = now, existing.occurrences + 1
        existing.observations = observations
        if RANK[primary.severity] > RANK[existing.severity]:
            existing.severity = primary.severity
        ctx.store.update_incident(existing)
        if existing.triage_state == FAILED and existing.attempts < MAX_ATTEMPTS:
            return _page(existing, ctx, now, "retried")
        return Outcome("updated", existing.id, detail=f"seen {existing.occurrences} times")

    if existing is not None and now - (existing.resolved_ms or 0) <= ctx.config.cooldown_s * 1000:
        existing.status, existing.resolved_ms = OPEN, None
        existing.last_seen_ms, existing.occurrences, existing.flaps = now, existing.occurrences + 1, existing.flaps + 1
        existing.observations = observations
        if existing.flaps == ctx.config.flap_page:
            existing.reasons = sorted(set(existing.reasons) | {f"the fault has cleared and returned {existing.flaps} times"})
            ctx.store.update_incident(existing)
            ctx.store.set_triage(feeder.id, existing.key, NEW, None, reset_attempts=True)
            return _page(ctx.store.get_incident(feeder.id, existing.key), ctx, now, "paged_for_flapping")
        ctx.store.update_incident(existing)
        return Outcome("reopened", existing.id, detail=f"returned {existing.flaps} times, not paged again")

    reasons = list(cls.reasons)
    others = [i for i in ctx.store.list_open(feeder.id) if i.key != primary.key]
    if others:
        reasons.append("another incident is open on this feeder: " + ", ".join(f"{i.kind} at {i.location}" for i in others))
    incident = Incident(
        id=incident_id(feeder.id, primary.key, now), feeder=feeder.id, thing=reading.thing, key=primary.key,
        kind=primary.kind, location=primary.location, severity=primary.severity, status=OPEN, opened_ms=now,
        last_seen_ms=now, observations=observations, reasons=sorted(set(reasons)))
    ctx.store.save_incident(incident)
    return _page(incident, ctx, now, "paged")


def _page(incident: Incident, ctx: Context, now: int, action: str) -> Outcome:
    if not ctx.store.claim_triage(incident.feeder, incident.key, now):
        return Outcome("already_handled", incident.id, detail="another invocation holds the page")
    try:
        record = triage(incident, ctx, now)
    except Exception as exc:
        ctx.store.set_triage(incident.feeder, incident.key, FAILED, {"error": f"{type(exc).__name__}: {exc}"[:300]})
        LOG.exception("could not page for %s", incident.id)
        raise
    ctx.store.set_triage(incident.feeder, incident.key, SENT, record)
    return Outcome(action, incident.id, record["tier"], record["subject"])


def _healthy(reading: Reading, ctx: Context, feeder_id: str) -> Outcome:
    streak = ctx.store.healthy_bump(reading.thing)
    if streak < ctx.config.resolve_count:
        return Outcome("healthy")
    resolved = []
    for incident in ctx.store.list_open(feeder_id):
        if incident.thing != reading.thing:
            continue
        incident.status, incident.resolved_ms = RESOLVED, reading.received_ms
        ctx.store.update_incident(incident)
        ctx.store.archive(incident)
        resolved.append(incident)
        _announce_restored(incident, ctx)
    ctx.store.clear_healthy(reading.thing)
    if not resolved:
        return Outcome("healthy")
    return Outcome("resolved", resolved[0].id, detail=", ".join(i.id for i in resolved))


def _announce_restored(incident: Incident, ctx: Context) -> None:
    """Tell the crew that readings are healthy again.

    Only for incidents that were paged, were not minor and cleared once and for all. A fault that has
    been flapping gets no notice each time it clears: the crew was already told that it keeps returning.
    """
    if incident.triage_state != SENT or RANK[incident.severity] < RANK["major"] or incident.flaps > 0:
        return
    feeder = ctx.topology.feeders[incident.feeder]
    minutes = ((incident.resolved_ms or incident.last_seen_ms) - incident.opened_ms) / 60000
    body = "\n".join([
        f"{incident.id} | INFO | Feeder {incident.feeder} ({feeder.crew_zone})",
        f"Readings from {incident.thing} have been healthy again after {minutes:.1f} minutes. "
        f"This only means the sensor stopped reporting the fault: confirm on site before treating the line as restored.",
        SAFETY_FOOTER])
    try:
        ctx.notifier.send(Page(incident.id, incident.feeder, "info",
                               subject_for("info", feeder, incident.primary).replace("[INFO]", "[INFO] cleared:", 1),
                               body, "rules"))
    except Exception:
        LOG.exception("could not send the restored notice for %s", incident.id)
