"""Read the event log, `~/.faildex/events.jsonl` (contract sections 1, 7 and 9).

The Stop hook and the `gate`/`review` commands append one JSON object per line. This
module reads them back the same way whatever happened to the file: a line that is not
JSON, an event or field faildex does not know, a field of the wrong type, and a
repeated `event_id` are all skipped. A line without `event_id` (a hand-written one) is
known by the sha256 of its normalized JSON.

Order never comes from the file. `ordered` gives the order each kind of event is
reduced in: a Stop's events by `(stop_seq, event_seq)` within one instruction,
`gate_trusted` by `(ts, event_id)`, `review` by `(intent_ts, ts, event_id)`.

The graph never holds a finding's text: `finding_text` finds it here when it is shown.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

STOP_EVENTS = frozenset(
    {"gate_failed", "gate_caught", "gate_escaped", "gate_flaky", "gate_error", "gate_changed"}
)
SESSION_EVENTS = STOP_EVENTS | {"notice"}
EVENTS = SESSION_EVENTS | {"gate_trusted", "review"}
SEVERITIES = ("P0", "P1", "P2", "correction")  # highest first

_HEX = re.compile(r"^[0-9a-f]+$")
_GATE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_FINDING = re.compile(r"^[0-9a-f]{16}$")
_PROJECT = re.compile(r"^[0-9a-f]{12}$")


def default_path() -> Path:
    """`~/.faildex/events.jsonl`, read at call time (tests move the home folder)."""
    return Path.home() / ".faildex" / "events.jsonl"


def second(ts: object) -> str | None:
    """A time in the contract's spelling: UTC, whole seconds, ending in Z; None when it
    is not a time. One spelling per instant, so string order is time order."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def intent_id(agent: str, session_id: str, prompt_id: str) -> str:
    return f"{agent}:{session_id}:{prompt_id}"


def split_intent(value: object) -> tuple[str, str, str] | None:
    """(agent, conversation id, prompt id) of an instruction id, or None."""
    if not isinstance(value, str):
        return None
    agent, _, rest = value.partition(":")
    session_id, _, prompt_id = rest.rpartition(":")
    if not (agent and session_id and prompt_id):
        return None
    return agent, session_id, prompt_id


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _int(value: object) -> bool:
    return type(value) is int


def _opt(check):
    return lambda value: value is None or check(value)


def _relative(value: object) -> bool:
    """A project-relative POSIX path: no root, drive, backslash or `..`."""
    return (
        _text(value)
        and not value.startswith(("/", "~"))
        and "\\" not in value
        and not re.match(r"^[A-Za-z]:", value)
        and ".." not in value.split("/")
    )


# Field -> check, per group of events. A field that fails its check is dropped as if
# it were unknown; an event that then lacks a required field is skipped.
_COMMON = {"v": lambda v: v == 1, "event": lambda v: v in EVENTS, "event_id": _text, "ts": _text}
_SESSION = {
    "agent": _text,
    "session_id": _text,
    "prompt_id": _text,
    "permission_mode": _opt(_text),
    "stop_seq": _int,
    "event_seq": _int,
}
_GATE = {
    "project": lambda v: isinstance(v, str) and bool(_PROJECT.match(v)),
    "gate": lambda v: isinstance(v, str) and bool(_GATE_ID.match(v)),
    "trust_sha256": _opt(lambda v: isinstance(v, str) and bool(_HEX.match(v))),
}
_SHA = _opt(lambda v: isinstance(v, str) and bool(_HEX.match(v)))
_FIELDS = {
    "notice": {"tool_use_id": _text},
    "gate_failed": {
        "origin": lambda v: v in ("project", "finding"),
        "finding": _opt(lambda v: isinstance(v, str) and bool(_FINDING.match(v))),
        "exit_code": _opt(_int),
        "sig": _text,
        "sig_kind": lambda v: v in ("text", "exit"),
        "attempt": _int,
        "blocked": lambda v: isinstance(v, bool),
        "state_commit": _SHA,
        "tree": _SHA,
        "ref": _opt(_text),
        "incomplete": lambda v: isinstance(v, bool),
    },
    "gate_caught": {
        "runs_to_pass": _int,
        "fixed_paths": lambda v: isinstance(v, list) and all(isinstance(p, str) for p in v),
    },
    "gate_escaped": {"reason": lambda v: v in ("cap", "unchanged")},
    "gate_flaky": {},
    "gate_error": {"kind": _text},
    "gate_changed": {"blocked": lambda v: isinstance(v, bool)},
    "gate_trusted": {
        "origin": lambda v: v in ("project", "finding"),
        "finding": _opt(lambda v: isinstance(v, str) and bool(_FINDING.match(v))),
        "replay": lambda v: v in (None, "reproduced", "none"),
        "replayed": _int,
        "missing": _int,
        "adoption_id": _opt(_text),
    },
    "review": {
        "kind": lambda v: v in ("agent", "human"),
        "reviewer": _text,
        "intent": lambda v: split_intent(v) is not None,
        "intent_ts": _text,
        "project": _opt(lambda v: isinstance(v, str) and bool(_PROJECT.match(v))),
        "source": _opt(_text),
        "recorded_by": _opt(_text),
        "state_commit": _SHA,
        "incomplete": lambda v: isinstance(v, bool),
        "model": _opt(lambda v: isinstance(v, str)),
        "round": lambda v: _int(v) and v >= 1,
        "findings": lambda v: isinstance(v, list),
    },
}
_REQUIRED = {
    "notice": ("tool_use_id",),
    "gate_failed": ("project", "gate", "sig", "stop_seq"),
    "gate_caught": ("project", "gate", "stop_seq"),
    "gate_escaped": ("project", "gate", "stop_seq"),
    "gate_flaky": ("project", "gate"),
    "gate_error": ("project", "gate"),
    "gate_changed": ("project", "gate"),
    "gate_trusted": ("project", "gate"),
    "review": ("kind", "reviewer", "intent", "findings"),
}


def _canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _findings(value: list) -> list[dict]:
    """The well-formed findings of a review: a key, a severity, and the text if any."""
    out = []
    for item in value:
        if not isinstance(item, dict):
            continue
        key, severity, text = item.get("key"), item.get("severity"), item.get("text")
        if not (isinstance(key, str) and _FINDING.match(key) and severity in SEVERITIES):
            continue
        entry = {"key": key, "severity": severity}
        if isinstance(text, str):
            entry["text"] = text
        out.append(entry)
    return out


def clean(obj: object) -> dict | None:
    """The event in a line, with only known fields of the right type, or None when the
    line is not an event faildex reads."""
    if not isinstance(obj, dict):
        return None
    name = obj.get("event")
    if name not in EVENTS or obj.get("v") != 1:
        return None
    checks = dict(_COMMON)
    if name in SESSION_EVENTS:
        checks |= _SESSION
    if name in STOP_EVENTS or name == "gate_trusted":
        checks |= _GATE
    checks |= _FIELDS[name]
    event = {key: obj[key] for key, check in checks.items() if key in obj and check(obj[key])}
    if "event_id" not in event:
        event["event_id"] = hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()[:32]
    event["ts"] = second(event.get("ts"))
    if event["ts"] is None:
        return None
    if name in SESSION_EVENTS and not all(k in event for k in ("agent", "session_id", "prompt_id")):
        return None
    if not all(key in event for key in _REQUIRED[name]):
        return None
    if name == "gate_caught":
        paths = [p for p in event.get("fixed_paths", []) if _relative(p)]
        event["fixed_paths"] = sorted(set(paths))[:20]
    if name == "review":
        event["findings"] = _findings(event["findings"])
        if not event["findings"]:
            return None
        if event["kind"] == "agent" and "round" not in event:
            return None
        event["intent_ts"] = second(event.get("intent_ts")) or event["ts"]
    return event


def read_events(*paths: str | Path) -> list[dict]:
    """Every event of the files once, by `event_id`, in a fixed order that does not depend
    on the files (`order_key`). A missing or unreadable file has no events."""
    found: dict[str, tuple[str, dict]] = {}
    for path in paths:
        _read_into(path, found)
    return sorted((event for _, event in found.values()), key=order_key)


def _read_into(path: str | Path, found: dict) -> None:
    try:
        handle = open(path, encoding="utf-8", errors="replace")  # noqa: SIM115
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                continue
            event = clean(obj)
            if event is None:
                continue
            text = _canonical(event)
            kept = found.get(event["event_id"])
            if kept is None or text < kept[0]:  # the same id twice: one, the same one always
                found[event["event_id"]] = (text, event)


def order_key(event: dict) -> tuple:
    """A total order of events that only uses what is in them (contract section 1). Stop
    events sort by `(stop_seq, event_seq)` inside their instruction and gate, trusts by
    `(ts, event_id)`, reviews by `(intent_ts, ts, event_id)`. Events of different kinds
    are never compared for a state, so their relative order only has to be fixed."""
    name = event["event"]
    if name in STOP_EVENTS:
        group = (0, event["agent"], event["session_id"], event["prompt_id"])
        return (*group, event.get("stop_seq", 0), event.get("event_seq", 0), event["event_id"])
    if name == "notice":
        return (1, event["ts"], "", "", 0, 0, event["event_id"])
    if name == "gate_trusted":
        return (2, event["ts"], "", "", 0, 0, event["event_id"])
    return (3, event["intent_ts"], event["ts"], "", 0, 0, event["event_id"])


def ordered(events: Iterable[dict]) -> list[dict]:
    return sorted(events, key=order_key)


def finding_text(path: str | Path, event_id: str, key: str) -> str | None:
    """The one-line text of finding `key` as the `review` event `event_id` recorded it,
    or None when the log no longer has it. The graph keeps only the key."""
    for event in read_events(path):
        if event["event"] != "review" or event["event_id"] != event_id:
            continue
        for item in event["findings"]:
            if item["key"] == key and "text" in item:
                return " ".join(item["text"].split())
    return None
