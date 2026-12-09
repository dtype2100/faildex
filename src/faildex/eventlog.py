"""Read the event log, `~/.faildex/events.jsonl` (contract sections 1, 7 and 9).

The Stop hook and the `gate`/`review` commands append one JSON object per line. This
module reads them back the same way whatever happened to the file: a line that is not
JSON, an event or field faildex does not know, a field of the wrong type, and a
repeated `event_id` are all skipped, and so is a line that raises anything at all while it
is read: one line never stops the rest. A line without `event_id` (a hand-written one) is
known by the sha256 of its normalized JSON. Text goes on only when UTF-8 can encode it and
it holds no NUL (`storable`), and integers only when the store's 64 bits hold them.

Order never comes from the file. `ordered` gives the order each kind of event is
reduced in: a Stop's events by `(stop_seq, event_seq)` within one instruction,
`gate_trusted` by `(ts, event_id)`, `review` by `(intent_ts, ts, event_id)`.

Contract v5 adds (repeat-v2 contract, N): report gate events, the Stop events of a gate
named `user:<id>` with `project` null, `origin` "user" and `sig_kind` "report"; the
requirement-list events `asks_blocked`, `asks_caught` and `asks_escaped`, Stop events of
their own; `prompt_repeat` (an instruction sent again: the sentence key and counts, never
the text); and a finding's `auto` mark. Report gates v2 add `gate_would_block`: a report
gate in shadow mode that failed (gate, reason code, Stop sequence; never the answer).

intent-v3 F3 adds `correction_candidate` (an instruction with a correction expression:
its key and the ids of the patterns that matched, never the text). It makes no node.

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
# The requirement-list check's Stop events: ordered with the gate events by (stop_seq,
# event_seq), but they name no gate and no project (contract v5.3 U).
ASKS_STOP_EVENTS = frozenset({"asks_blocked", "asks_caught", "asks_escaped"})
# A report gate in shadow mode failed: what it would have blocked, never blocked. A Stop
# event of a report gate (`user:<id>`, no project) with a reason code, never the answer.
SHADOW_EVENTS = frozenset({"gate_would_block"})
SESSION_EVENTS = STOP_EVENTS | ASKS_STOP_EVENTS | SHADOW_EVENTS | {"notice"}
EVENTS = SESSION_EVENTS | {"gate_trusted", "review", "prompt_repeat", "correction_candidate"}
USER_GATE = "user:"  # a report gate's name in events and in the graph: user:<id>
# reportgate.REASON_CODES (not imported: reading the log needs no report gate module)
WOULD_BLOCK_REASONS = (
    "no_match", "forbidden_match", "status_missing", "summary_missing", "summary_short",
    "not_korean",
)  # fmt: skip
ASKS_REASONS = ("asks_missing", "asks_invalid", "asks_open", "asks_removed", "asks_silent")
SEVERITIES = ("P0", "P1", "P2", "correction")  # highest first

# Matched with fullmatch: `$` would let a trailing newline through.
_HEX = re.compile(r"[0-9a-f]+")
_GATE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_FINDING = re.compile(r"[0-9a-f]{16}")
_PROJECT = re.compile(r"[0-9a-f]{12}")
_ASK_ID = re.compile(r"R[0-9]{1,2}")
_PATTERN_ID = re.compile(r"(ko|en)[0-9]{2}")  # corrections.PATTERNS
_DRIVE = re.compile(r"[A-Za-z]:")
_I64 = 1 << 63  # the store's integers are signed 64-bit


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
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):  # not a time, or one UTC cannot hold
        return None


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


def storable(value: object) -> bool:
    """Text the store, the hook index and a terminal all take as it is: UTF-8 can encode it
    (no unpaired surrogate) and it holds no NUL."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _text(value: object) -> bool:
    return bool(value) and storable(value)


def _int(value: object) -> bool:
    return type(value) is int and -_I64 <= value < _I64


def _count(value: object) -> bool:
    """A number that cannot be below zero: a sequence, an attempt, a count, a round."""
    return type(value) is int and 0 <= value < _I64


def _opt(check):
    return lambda value: value is None or check(value)


def _items(value: object) -> bool:
    """A requirement list's item ids (R1 to R99)."""
    return isinstance(value, list) and all(
        isinstance(item, str) and _ASK_ID.fullmatch(item) for item in value
    )


def _relative(value: object) -> bool:
    """A project-relative POSIX path: no root, drive, backslash or `..`."""
    return (
        _text(value)
        and not value.startswith(("/", "~"))
        and "\\" not in value
        and not _DRIVE.match(value)
        and ".." not in value.split("/")
    )


# Field -> check, per group of events. A field that fails its check is dropped as if
# it were unknown; an event that then lacks a required field is skipped.
# `v` and `event` are checked in `clean` first: a list or an object must not reach a set
# lookup, and True is not 1.
_COMMON = {"v": lambda v: type(v) is int, "event": _text, "event_id": _text, "ts": _text}
_SESSION = {
    "agent": _text,
    "session_id": _text,
    "prompt_id": _text,
    "permission_mode": _opt(_text),
    "stop_seq": _count,
    "event_seq": _count,
}
_GATE = {
    "project": _opt(lambda v: isinstance(v, str) and bool(_PROJECT.fullmatch(v))),
    "gate": lambda v: isinstance(v, str) and bool(_GATE_ID.fullmatch(v.removeprefix(USER_GATE))),
    "trust_sha256": _opt(lambda v: isinstance(v, str) and bool(_HEX.fullmatch(v))),
}
_SHA = _opt(lambda v: isinstance(v, str) and bool(_HEX.fullmatch(v)))
_FIELDS = {
    "notice": {"tool_use_id": _text},
    "gate_failed": {
        "origin": lambda v: v in ("project", "finding", "user"),
        "finding": _opt(lambda v: isinstance(v, str) and bool(_FINDING.fullmatch(v))),
        "exit_code": _opt(_int),
        "sig": _text,
        "sig_kind": lambda v: v in ("text", "exit", "report"),
        "attempt": _count,
        "blocked": lambda v: isinstance(v, bool),
        "state_commit": _SHA,
        "tree": _SHA,
        "ref": _opt(_text),
        "incomplete": lambda v: isinstance(v, bool),
    },
    "gate_caught": {
        "runs_to_pass": _count,
        "fixed_paths": lambda v: isinstance(v, list) and all(isinstance(p, str) for p in v),
    },
    # exempt (contract N, #82 H4): a question or plan mode ended the instruction while a
    # report gate's block was pending; only a report gate (user:<id>) takes it.
    "gate_escaped": {"reason": lambda v: v in ("cap", "unchanged", "exempt")},
    "gate_flaky": {},
    "gate_would_block": {"reason": lambda v: v in WOULD_BLOCK_REASONS},
    "gate_error": {"kind": _text},
    "gate_changed": {"blocked": lambda v: isinstance(v, bool)},
    "gate_trusted": {
        "origin": lambda v: v in ("project", "finding", "user"),
        "finding": _opt(lambda v: isinstance(v, str) and bool(_FINDING.fullmatch(v))),
        "replay": lambda v: v in (None, "reproduced", "none"),
        "replayed": _count,
        "missing": _count,
        "adoption_id": _opt(_text),
    },
    "review": {
        "kind": lambda v: v in ("agent", "human"),
        "reviewer": _text,
        "intent": lambda v: _text(v) and split_intent(v) is not None,
        "intent_ts": _text,
        "project": _opt(lambda v: isinstance(v, str) and bool(_PROJECT.fullmatch(v))),
        "source": _opt(_text),
        "recorded_by": _opt(_text),
        "state_commit": _SHA,
        "incomplete": lambda v: isinstance(v, bool),
        "model": _opt(storable),
        "round": lambda v: _count(v) and v >= 1,
        "findings": lambda v: isinstance(v, list),
    },
    "asks_blocked": {
        "reason": lambda v: v in ASKS_REASONS,
        "items": _items,
        "attempt": _count,
        "blocked": lambda v: isinstance(v, bool),
    },
    "asks_caught": {"items": _items, "runs_to_pass": _count},
    "asks_escaped": {
        "reason": lambda v: v in ("cap", "unchanged", "missing", "exempt"),
        "items": _items,
    },
    "prompt_repeat": {
        "intent": lambda v: _text(v) and split_intent(v) is not None,
        "key": lambda v: isinstance(v, str) and bool(_FINDING.fullmatch(v)),
        "seen": _count,
        "sessions": _count,
    },
    "correction_candidate": {
        "intent": lambda v: _text(v) and split_intent(v) is not None,
        "key": lambda v: isinstance(v, str) and bool(_FINDING.fullmatch(v)),
        "patterns": lambda v: isinstance(v, list) and bool(v) and all(
            isinstance(p, str) and _PATTERN_ID.fullmatch(p) for p in v
        ),
    },
}
_REQUIRED = {
    "notice": ("tool_use_id",),
    "gate_failed": ("project", "gate", "sig", "stop_seq"),
    "gate_caught": ("project", "gate", "stop_seq"),
    "gate_escaped": ("project", "gate", "stop_seq"),
    "gate_flaky": ("project", "gate"),
    "gate_would_block": ("gate", "reason", "stop_seq"),
    "gate_error": ("project", "gate"),
    "gate_changed": ("project", "gate"),
    "gate_trusted": ("project", "gate"),
    "review": ("kind", "reviewer", "intent", "findings"),
    "asks_blocked": ("reason", "stop_seq", "attempt"),
    "asks_caught": ("stop_seq",),
    "asks_escaped": ("reason", "stop_seq"),
    "prompt_repeat": ("intent", "key"),
    "correction_candidate": ("intent", "key", "patterns"),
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
        if not (
            isinstance(key, str) and _FINDING.fullmatch(key) and isinstance(severity, str)
            and severity in SEVERITIES
        ):
            continue
        entry = {"key": key, "severity": severity}
        if storable(text):
            entry["text"] = text
        if isinstance(item.get("auto"), bool):
            entry["auto"] = item["auto"]
        out.append(entry)
    return out


def clean(obj: object) -> dict | None:
    """The event in a line, with only known fields of the right type, or None when the
    line is not an event faildex reads."""
    if not isinstance(obj, dict):
        return None
    name, version = obj.get("event"), obj.get("v")
    if not (isinstance(name, str) and name in EVENTS and type(version) is int and version == 1):
        return None
    checks = dict(_COMMON)
    if name in SESSION_EVENTS:
        checks |= _SESSION
    if name in STOP_EVENTS or name in SHADOW_EVENTS or name == "gate_trusted":
        checks |= _GATE
    checks |= _FIELDS[name]
    event = {key: obj[key] for key, check in checks.items() if key in obj and check(obj[key])}
    if "event_id" not in event:
        # A lone surrogate in a field faildex does not read still names the line.
        normal = _canonical(obj).encode("utf-8", "surrogatepass")
        event["event_id"] = hashlib.sha256(normal).hexdigest()[:32]
    event["ts"] = second(event.get("ts"))
    if event["ts"] is None:
        return None
    if name in SESSION_EVENTS:
        parts = tuple(event.get(k) for k in ("agent", "session_id", "prompt_id"))
        # The instruction id must split back into the same three parts (no `:` in the
        # agent or the prompt id).
        if None in parts or split_intent(intent_id(*parts)) != parts:
            return None
    if name in STOP_EVENTS or name == "gate_trusted":
        # A report gate (user:<id>) belongs to no project; every other gate to one.
        user = event.get("gate", "").startswith(USER_GATE)
        if user:
            event["project"] = None
        elif event.get("project") is None or event.get("reason") == "exempt":
            return None
    if name in SHADOW_EVENTS:
        if not event.get("gate", "").startswith(USER_GATE):
            return None  # only a report gate has a shadow mode
        event["project"] = None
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
    found: dict[str, dict] = {}
    for path in paths:
        _read_into(path, found)
    return sorted(found.values(), key=order_key)


def _read_into(path: str | Path, found: dict) -> None:
    try:
        # utf-8-sig: a byte order mark at the start of the file (a Windows editor's) is not
        # part of the first line.
        handle = open(path, encoding="utf-8-sig", errors="replace")  # noqa: SIM115
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                event = clean(json.loads(line))
                if event is None:
                    continue
                kept = found.get(event["event_id"])
                # The same id twice is one event, always the same one; the normal form is
                # made only then.
                if kept is None or _canonical(event) < _canonical(kept):
                    found[event["event_id"]] = event
            except Exception:  # noqa: BLE001, S112 - whatever one line holds, it is only that line
                continue


def would_block(events: Iterable[dict]) -> dict[str, dict]:
    """For each report gate (`user:<id>`), how many instructions its shadow mode would have
    blocked: `gate_would_block` events counted once per (session, instruction, gate),
    the first one's reason code counted in `reasons`, and the first and last times. A
    log written before the hook recorded each instruction once counts the same."""
    found: dict[str, dict] = {}
    seen: set[tuple] = set()
    for event in ordered(e for e in events if e.get("event") == "gate_would_block"):
        key = (event["agent"], event["session_id"], event["prompt_id"], event["gate"])
        if key in seen:
            continue
        seen.add(key)
        entry = found.setdefault(
            event["gate"], {"instructions": 0, "reasons": {}, "first": None, "last": None}
        )
        entry["instructions"] += 1
        entry["reasons"][event["reason"]] = entry["reasons"].get(event["reason"], 0) + 1
        ts = event["ts"]
        entry["first"] = ts if entry["first"] is None else min(entry["first"], ts)
        entry["last"] = ts if entry["last"] is None else max(entry["last"], ts)
    for entry in found.values():
        entry["reasons"] = dict(sorted(entry["reasons"].items()))
    return found


def order_key(event: dict) -> tuple:
    """A total order of events that only uses what is in them (contract section 1). Stop
    events sort by `(stop_seq, event_seq)` inside their instruction and gate, trusts by
    `(ts, event_id)`, reviews by `(intent_ts, ts, event_id)`. Events of different kinds
    are never compared for a state, so their relative order only has to be fixed."""
    name = event["event"]
    if name in STOP_EVENTS or name in ASKS_STOP_EVENTS or name in SHADOW_EVENTS:
        group = (0, event["agent"], event["session_id"], event["prompt_id"])
        return (*group, event.get("stop_seq", 0), event.get("event_seq", 0), event["event_id"])
    if name == "notice":
        return (1, event["ts"], "", "", 0, 0, event["event_id"])
    if name == "gate_trusted":
        return (2, event["ts"], "", "", 0, 0, event["event_id"])
    if name == "prompt_repeat":
        return (4, event["ts"], "", "", 0, 0, event["event_id"])
    if name == "correction_candidate":
        return (5, event["ts"], "", "", 0, 0, event["event_id"])
    return (3, event["intent_ts"], event["ts"], "", 0, 0, event["event_id"])


def ordered(events: Iterable[dict]) -> list[dict]:
    return sorted(events, key=order_key)


def _one_line(text: str) -> str:
    """A finding's text for display: control characters become spaces, runs of blanks one,
    and a character UTF-8 cannot encode becomes `?`, so printing it never raises."""
    spaced = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in text)
    return " ".join(spaced.split()).encode("utf-8", "replace").decode("utf-8")


def finding_texts(source) -> dict[tuple[str, str], str]:
    """{(event_id, finding key): one-line text} of every finding the `review` events
    recorded. `source` is the list `read_events` gave, or a path (read once)."""
    events = read_events(source) if isinstance(source, (str, Path)) else source
    out = {}
    for event in events:
        if event["event"] != "review":
            continue
        for item in event["findings"]:
            if "text" in item:
                out[(event["event_id"], item["key"])] = _one_line(item["text"])
    return out


def pick_text(texts: dict[tuple[str, str], str], first_event: str | None, key: str) -> str | None:
    """The text to show for finding `key` (contract section 10): the text of its first
    event; else that of the earliest review event still in the log that has one (`texts`,
    from `finding_texts`, is in event order); else None, and the key is shown. A text that
    is empty or only blanks is no text."""
    text = texts.get((first_event, key)) if first_event is not None else None
    if text:
        return text
    return next((text for (_, k), text in texts.items() if k == key and text), None)


def finding_text(path: str | Path, event_id: str, key: str) -> str | None:
    """The one-line text of finding `key` as the `review` event `event_id` recorded it,
    or None when the log no longer has it. The graph keeps only the key."""
    return finding_texts(path).get((event_id, key))
