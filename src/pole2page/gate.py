"""The safety gate: a model's draft is paged out only if every rule here passes.

The model may phrase the message and add context. It may not move the fault, lower its severity,
tell a crew to operate equipment, claim that a line is safe, mention a pole that does not exist
or quote a number that no tool returned. If any rule fails, the deterministic template is sent instead,
so the alert is never delayed or lost because of a bad draft.

A number with a unit must be a value that the incident data or a tool result contains, or that
value rounded to the number of decimals written (1.60 m, 1.6 m or 2 m for 1.6). Numbers without a unit,
such as "3 poles", are not measurements and are not checked.

The text rules are patterns, so they are a net with holes and not a proof. The page also always
carries a fixed safety footer (notify.SAFETY_FOOTER) that the model cannot change.
"""

import re
from dataclasses import dataclass, field

from .faults import ACTIONS, RANK, SEVERITIES, Observation
from .topology import Feeder

MAX_MESSAGE, MAX_SUMMARY, MAX_CAUSE, MAX_NOTE = 600, 200, 300, 200

SWITCHING = re.compile(
    r"\b(?:de-?energi[sz]e|re-?energi[sz]e|"
    r"(?:open|close|trip|reset|operate|rack\s+(?:in|out))\s+(?:the\s+)?(?:\w+\s+)?(?:breaker|recloser|switch|isolator|fuse|disconnector)|"
    r"switch\s+(?:on|off|out|in)|isolate\s+(?:it|the\s+line|the\s+feeder)\s+(?:now|immediately)|bypass|jumper)\b",
    re.IGNORECASE)
SAFETY_CLAIM = re.compile(
    r"\b(?:is|are|now|been|be|remains?|confirmed|already)\s+(?:de-?energi[sz]ed|safe|isolated|dead|grounded|earthed)\b|"
    r"\bno\s+(?:hazard|danger|risk)\b|\bsafe\s+to\s+(?:touch|approach|work|handle|enter)\b|\bno\s+need\s+(?:for|to)\s+(?:a\s+)?crew\b",
    re.IGNORECASE)
MARKUP = re.compile(r"https?://|www\.|`|<[^>]*>|^\s*[#*-]\s|\*\*", re.MULTILINE)
NUMBER_WITH_UNIT = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(ms|min(?:ute)?s?|percent|%|m|V|A|s)(?![A-Za-z])")
LOCATION_TOKEN = re.compile(r"\b([PSB]\d{1,2})\b")
LOCATION_WORDS = re.compile(r"\b(pole|section)\s*-?\s*(\d{1,2})\b", re.IGNORECASE)


@dataclass
class GateResult:
    ok: bool
    violations: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def numbers_in(value) -> set[float]:
    """Every number inside nested lists and dicts. Booleans do not count."""
    found: set[float] = set()
    if isinstance(value, bool):
        return found
    if isinstance(value, (int, float)):
        found.add(float(value))
    elif isinstance(value, dict):
        for v in value.values():
            found |= numbers_in(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            found |= numbers_in(v)
    return found


def shape_problems(d) -> list[str]:
    """Structural problems in a draft, written so that the model can fix them and try again."""
    if not isinstance(d, dict):
        return ["the dispatch must be an object"]
    problems = []
    required = {"severity": str, "summary": str, "probable_cause": str, "location": str, "actions": list, "message": str}
    for name, kind in required.items():
        if not isinstance(d.get(name), kind):
            problems.append(f"{name} is missing or has the wrong type")
    if problems:
        return problems
    for name, limit in (("summary", MAX_SUMMARY), ("probable_cause", MAX_CAUSE), ("message", MAX_MESSAGE)):
        if len(d[name]) > limit:
            problems.append(f"{name} is {len(d[name])} characters, the limit is {limit}")
        if not d[name].strip():
            problems.append(f"{name} is empty")
    if not 1 <= len(d["actions"]) <= 4:
        problems.append("actions must have 1 to 4 entries")
    for i, a in enumerate(d["actions"][:4]):
        if not isinstance(a, dict) or not all(isinstance(a.get(k), str) for k in ("action", "target", "note")):
            problems.append(f"actions[{i}] needs text fields action, target and note")
        elif len(a["note"]) > MAX_NOTE:
            problems.append(f"actions[{i}].note is longer than {MAX_NOTE} characters")
    return problems


def _texts(d: dict) -> list[str]:
    return [d["summary"], d["probable_cause"], d["message"]] + [a["note"] for a in d["actions"]]


def _number_ok(known: set[float], value: float, decimals: int) -> bool:
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    return any(abs(k - value) <= tolerance for k in known)


def check_dispatch(d, *, primary: Observation, baseline: str, feeder: Feeder, known_numbers: set[float]) -> GateResult:
    problems = shape_problems(d)
    if problems:
        return GateResult(False, [f"shape: {p}" for p in problems])
    out: list[str] = []

    # severity may rise by one level, never fall below what the rules decided
    if d["severity"] not in SEVERITIES:
        out.append(f"severity: {d['severity']!r} is not one of {', '.join(SEVERITIES)}")
    else:
        rank, floor = RANK[d["severity"]], RANK[baseline]
        if rank < floor:
            out.append(f"severity: {d['severity']} is below the rules' minimum of {baseline}")
        elif rank > floor + 1:
            out.append(f"severity: {d['severity']} is more than one level above the rules' {baseline}")

    # the model cannot move the fault
    if _norm(d["location"]) != _norm(primary.location):
        out.append(f"location: {d['location']!r} is not the location the rules found ({primary.location})")

    # actions come from a fixed list and point at things that exist
    allowed_targets = {_norm(t) for t in feeder.locations() | {feeder.crew_zone, primary.location}}
    names = []
    for a in d["actions"]:
        names.append(a["action"])
        if a["action"] not in ACTIONS:
            out.append(f"actions: {a['action']!r} is not an allowed action ({', '.join(ACTIONS)})")
        if _norm(a["target"]) not in allowed_targets:
            out.append(f"actions: target {a['target']!r} is not a location on feeder {feeder.id}")
    if RANK[baseline] >= RANK["major"] and "dispatch_crew" not in names:
        out.append(f"actions: a {baseline} fault must include dispatch_crew")

    # text rules
    for text in _texts(d):
        if SWITCHING.search(text):
            out.append(f"switching: the text tells someone to operate equipment: {SWITCHING.search(text).group(0)!r}")
        if SAFETY_CLAIM.search(text):
            out.append(f"safety claim: the text says the line is safe or dead: {SAFETY_CLAIM.search(text).group(0)!r}")
        if MARKUP.search(text):
            out.append("format: the text contains a link, markup or code")
        if re.search(r"[^\x20-\x7E\n]", text):
            out.append("format: the text contains characters other than plain ASCII")
        for token in LOCATION_TOKEN.findall(text):
            if token not in feeder.locations():
                out.append(f"location: {token} does not exist on feeder {feeder.id}")
        for word, n in LOCATION_WORDS.findall(text):
            ident = f"{'P' if word.lower() == 'pole' else 'S'}{int(n)}"
            if ident not in feeder.locations():
                out.append(f"location: {word} {n} does not exist on feeder {feeder.id}")
        for amount, unit in NUMBER_WITH_UNIT.findall(text):
            decimals = len(amount.split(".")[1]) if "." in amount else 0
            if not _number_ok(known_numbers, float(amount), decimals):
                out.append(f"number: {amount} {unit} does not appear in the incident data or tool results")

    # one violation of one kind is enough to report; keep the list short and unique
    return GateResult(not out, list(dict.fromkeys(out)))
