"""Command-line tool.

  p2p simulate main_cut_p3                    run a scenario through the whole pipeline, no AWS
  p2p simulate storm --model scripted         with a scripted stand-in for the model (agent tier)
  p2p simulate storm --model bedrock          with Amazon Bedrock (needs AWS credentials)
  p2p emit main_cut_p3                        print the scenario's payloads as JSON lines (to publish or replay)
  p2p replay readings.jsonl                   feed saved payloads, one JSON object per line
  p2p classify payload.json                   show what the rules make of one payload
  p2p topology                                check and print the line layout

Exit codes: 0 success, 1 invalid input or failure.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import DEFAULT_MODEL_ID, BedrockAgent
from .config import Config
from .faults import classify, template_dispatch
from .engine import process_reading
from .notify import ConsoleNotifier
from .scripted import MODES, ScriptedModel
from .sim import SCENARIOS, START_MS, THING, build_payload, expanded_steps, readings

SCENARIO_STEPS = {name: expanded_steps(name) for name in SCENARIOS}
from .store import MemoryStore
from .telemetry import TelemetryError, parse_telemetry
from .topology import TopologyError, load_topology
from .triage import Context

QUIET = {"healthy", "debouncing", "updated"}


def _agent(args):
    if args.model == "none":
        return None
    if args.model.startswith("scripted"):
        mode = args.model.partition(":")[2] or "good"
        return BedrockAgent(ScriptedModel(mode), "scripted-stand-in")
    from .bedrock_client import make_client

    return BedrockAgent(make_client(args.region), args.model_id)


def _context(args) -> Context:
    topology = load_topology(args.topology)
    return Context(MemoryStore(), topology, ConsoleNotifier(), Config(), _agent(args))


def _show(step_seq: int, outcome, *, verbose: bool) -> None:
    if outcome.action in QUIET and not verbose:
        return
    tier = f" [{outcome.tier}]" if outcome.tier else ""
    print(f"  t+{step_seq:>3}s  {outcome.action:<16}{tier} {outcome.detail}".rstrip())


def _explain_triage(ctx: Context, incident_id: str) -> None:
    """Show what the model did and what the gate decided, so a rejected draft is never silent."""
    incident = next((i for i in ctx.store.incidents.values() if i.id == incident_id), None)
    note = incident.notification if incident else None
    if not note or not note.get("model") and not note.get("error"):
        return
    if note.get("model"):
        tools = [s["tool"] for s in note["transcript"] or []]
        usage = note["model"]["usage"]
        print(f"          agent: {note['model']['turns']} turns, {usage['totalTokens']} tokens, tools: {' > '.join(tools)}")
    gate = note.get("gate")
    if gate and gate["ok"]:
        print("          safety gate: draft accepted")
    elif gate:
        print("          safety gate: draft REJECTED, the rules' message is sent instead")
        for violation in gate["violations"]:
            print(f"            - {violation}")
    if note.get("error"):
        print(f"          model error: {note['error']}")


def _print_pages(ctx: Context, start: int) -> None:
    for page in ctx.notifier.sent[start:]:
        print()
        print(f"  PAGE  {page.subject}")
        for line in page.body.splitlines():
            print(f"        {line}")


def cmd_simulate(args) -> int:
    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    if names[0] not in SCENARIOS and args.scenario != "all":
        print(f"error: unknown scenario {args.scenario!r}; choose from: all, {', '.join(SCENARIOS)}", file=sys.stderr)
        return 1
    totals = {"readings": 0, "pages": 0, "agent": 0, "model": 0}
    for name in names:
        ctx = _context(args)
        print(f"{name}: {SCENARIOS[name][0]}")
        seen = 0
        for reading in readings(name):
            outcome = process_reading(reading, ctx)
            _show(reading.seq, outcome, verbose=args.verbose)
            if outcome.tier and outcome.incident_id:
                _explain_triage(ctx, outcome.incident_id)
            if len(ctx.notifier.sent) > seen and not args.quiet_pages:
                _print_pages(ctx, seen)
            seen = len(ctx.notifier.sent)
            totals["readings"] += 1
        pages = ctx.notifier.sent
        totals["pages"] += len(pages)
        totals["agent"] += sum(p.tier == "agent" for p in pages)
        totals["model"] += sum(1 for i in ctx.store.incidents.values() if i.notification and i.notification.get("model"))
        print()
    print(f"{totals['readings']} readings -> {totals['pages']} pages, {totals['model']} model runs, "
          f"{totals['agent']} drafts accepted by the safety gate")
    return 0


def cmd_emit(args) -> int:
    if args.scenario not in SCENARIOS:
        print(f"error: unknown scenario {args.scenario!r}; choose from: {', '.join(SCENARIOS)}", file=sys.stderr)
        return 1
    for reading in readings(args.scenario):
        print(json.dumps(build_payload(SCENARIO_STEPS[args.scenario][reading.seq - 1], reading.seq), separators=(",", ":")))
    return 0


def cmd_replay(args) -> int:
    ctx = _context(args)
    bad = 0
    for n, line in enumerate(Path(args.file).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            reading = parse_telemetry(line, thing=args.thing, received_ms=START_MS + n * 1000)
        except TelemetryError as exc:
            bad += 1
            print(f"  line {n}: rejected: {exc}")
            continue
        seen = len(ctx.notifier.sent)
        _show(n, process_reading(reading, ctx), verbose=args.verbose)
        _print_pages(ctx, seen)
    print(f"{len(ctx.notifier.sent)} pages, {bad} rejected lines")
    return 1 if bad else 0


def cmd_classify(args) -> int:
    topology = load_topology(args.topology)
    feeder = topology.feeder_of(args.thing)
    if feeder is None:
        print(f"error: {args.thing} is not on any feeder in the topology", file=sys.stderr)
        return 1
    try:
        reading = parse_telemetry(Path(args.payload).read_text(encoding="utf-8"), thing=args.thing, received_ms=START_MS)
    except (TelemetryError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    result = classify(reading, feeder)
    if not result.primary:
        print("healthy: no observations")
        return 0
    for o in result.observations:
        print(f"{o.severity:<8} {o.kind:<17} {o.location:<8} {o.summary}")
    print("needs more than rules:", "; ".join(result.reasons) if result.reasons else "no")
    print("\ndispatch without a model:\n  " + template_dispatch(result.primary, result.observations[1:], feeder).message)
    return 0


def cmd_topology(args) -> int:
    for fid, f in load_topology(args.topology).feeders.items():
        print(f"{fid}: {f.name}, zone {f.crew_zone}")
        print(f"  main line: {' - '.join(f.poles)}   sections: {', '.join(f.sections)}")
        print(f"  branches: {', '.join(f'{b} from {p}' for b, p in f.branches.items()) or 'none'}")
        print(f"  nominal voltage {f.v_min:g} to {f.v_max:g} V   sensor nodes: {', '.join(f.things)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="p2p", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--topology", help="topology JSON (default: the built-in Grid Guard lab feeder)")

    p = sub.add_parser("simulate", help="run a scenario through the whole pipeline")
    p.add_argument("scenario", help="all, " + ", ".join(SCENARIOS))
    p.add_argument("--model", default="none", help="none, scripted, scripted:<mode> or bedrock (default none). "
                   f"Modes: {', '.join(MODES)}")
    p.add_argument("--model-id", default=os.environ.get("P2P_MODEL_ID", DEFAULT_MODEL_ID))
    p.add_argument("--region", default=os.environ.get("AWS_REGION"))
    p.add_argument("--verbose", action="store_true", help="also show healthy, debouncing and updated readings")
    p.add_argument("--quiet-pages", action="store_true", help="do not print the pages")
    common(p)
    p.set_defaults(func=cmd_simulate)

    p = sub.add_parser("emit", help="print a scenario's telemetry payloads as JSON lines")
    p.add_argument("scenario", help=", ".join(SCENARIOS))
    p.set_defaults(func=cmd_emit)

    p = sub.add_parser("replay", help="feed saved payloads (JSON lines) through the pipeline")
    p.add_argument("file")
    p.add_argument("--thing", default=THING)
    p.add_argument("--model", default="none")
    p.add_argument("--model-id", default=DEFAULT_MODEL_ID)
    p.add_argument("--region", default=os.environ.get("AWS_REGION"))
    p.add_argument("--verbose", action="store_true")
    common(p)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("classify", help="show what the rules make of one payload")
    p.add_argument("payload")
    p.add_argument("--thing", default=THING)
    common(p)
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("topology", help="check and print the line layout")
    common(p)
    p.set_defaults(func=cmd_topology)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (TopologyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
