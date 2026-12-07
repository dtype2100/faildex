"""Report gates: regular expressions the agent's last answer must (or must not) match,
from `~/.faildex/report-gates.json`, one file for the user across every project.

```json
{"version": 1, "gates": [{"id": "summary-first", "pattern": "...", "flags": ["MULTILINE"],
  "scope": "head", "head_chars": 400, "min_chars": 300, "message": "...", "must": "match"}]}
```

A gate checks only the form of the answer: whether a pattern is found in its first
`head_chars` characters (`scope: "head"`) or in its first ALL_CHARS characters (`"all"`).
Answers shorter than `min_chars` (counted without leading and trailing white space) are
not checked. The verdict is deterministic: the same answer and gates give the same
results every time. Nothing here keeps the answer.

Only trusted gates are checked: `~/.faildex/gate-trust.json` holds, under its top-level
`report` object, `{"user:<id>": {"spec_sha256": ..., "at": ...}}` for each definition a
person accepted with `faildex gate trust --report` in a terminal. A definition changed since
(key order and written defaults aside) is `changed` and not checked until trusted again.

The Stop hook calls `load(Path.home())`, then `check(answer, gates)`.
See docs/gates.md, "Report gates".
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from faildex import gate as gates_module

FILE = Path(".faildex") / "report-gates.json"
TRUST_FILE = Path(".faildex") / "gate-trust.json"
SECTION = "report"  # the trust record's top-level object for report gates
KEY_PREFIX = "user:"
MAX_FILE = 1024 * 1024
MAX_PATTERN = 500
MAX_MESSAGE = 200
MAX_HEAD_CHARS = 5000
MAX_MIN_CHARS = 100_000
ALL_CHARS = 200_000  # scope "all" reads this many characters at most
DEFAULT_HEAD_CHARS = 400
DEFAULT_MIN_CHARS = 300
FLAGS = {"IGNORECASE": re.IGNORECASE, "MULTILINE": re.MULTILINE, "DOTALL": re.DOTALL}
SCOPES = ("head", "all")
MUSTS = ("match", "not_match")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_GATE_KEYS = frozenset(
    ["id", "pattern", "flags", "scope", "head_chars", "min_chars", "message", "must"]
)
_FILE_KEYS = frozenset(["version", "gates"])

# The reason a passing result gives; a failing one gives the gate's message.
MATCHED = "matched"
NOT_MATCHED = "not matched"
SHORT = "short"

STARTER_ID = "summary-first"


class ReportGateError(ValueError):
    """The report gate file is not valid; the message says where."""


@dataclass(frozen=True)
class ReportGate:
    id: str
    pattern: str
    message: str
    flags: tuple[str, ...] = ()
    scope: str = "head"
    head_chars: int = DEFAULT_HEAD_CHARS
    min_chars: int = DEFAULT_MIN_CHARS
    must: str = "match"
    trust: str = "untrusted"  # trusted, untrusted, or changed (trusted before)
    regex: re.Pattern = field(default=None, compare=False, repr=False)  # type: ignore[assignment]

    @property
    def key(self) -> str:
        """The gate's name in the trust record and in events: `user:<id>`."""
        return KEY_PREFIX + self.id

    @property
    def trusted(self) -> bool:
        return self.trust == "trusted"

    def spec(self) -> dict:
        """The definition with its defaults filled and its flags sorted."""
        return {
            "id": self.id,
            "pattern": self.pattern,
            "flags": sorted(self.flags),
            "scope": self.scope,
            "head_chars": self.head_chars,
            "min_chars": self.min_chars,
            "message": self.message,
            "must": self.must,
        }


@dataclass(frozen=True)
class ReportResult:
    id: str
    passed: bool
    reason: str


class ReportGates(list):
    """The gates `load` read, in file order. `error` says why the file is not valid (then
    the list is empty); `found` is whether the file is there; `path` is where it was read."""

    def __init__(self, gates=(), *, path: Path, found: bool, error: str | None = None):
        super().__init__(gates)
        self.path = path
        self.found = found
        self.error = error


def gates_path(home: Path) -> Path:
    return Path(home) / FILE


def trust_path(home: Path) -> Path:
    return Path(home) / TRUST_FILE


def starter() -> dict:
    """The file `faildex gate init --report` writes: the contract's one example."""
    return {
        "version": 1,
        "gates": [
            {
                "id": STARTER_ID,
                "pattern": "^\\s*(#+\\s*)?\\**\\s*핵심\\s*요약",
                "flags": ["MULTILINE"],
                "scope": "head",
                "head_chars": DEFAULT_HEAD_CHARS,
                "min_chars": DEFAULT_MIN_CHARS,
                "message": "Open the report with a three-line key summary (핵심요약).",
            }
        ],
    }


# Reading and validating -------------------------------------------------------------------


def _int(value, name: str, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ReportGateError(f"{where}: {name} must be a whole number from {low} to {high}")
    return value


def _one_line(text: str) -> bool:
    return not any(unicodedata.category(char).startswith("C") for char in text)


def _gate(entry: object, number: int) -> ReportGate:
    where = f"gate {number}"
    if not isinstance(entry, dict):
        raise ReportGateError(f"{where}: each gate must be a JSON object")
    unknown = sorted(set(entry) - _GATE_KEYS)
    if unknown:
        raise ReportGateError(f"{where}: unknown key(s) {', '.join(unknown)}")
    gate_id = entry.get("id")
    if not isinstance(gate_id, str) or not _ID.match(gate_id):
        raise ReportGateError(
            f"{where}: id must be 1-40 of a-z, 0-9, '-' and '_', starting with a letter or digit"
        )
    where = f"gate {gate_id}"
    pattern = entry.get("pattern")
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= MAX_PATTERN:
        raise ReportGateError(f"{where}: pattern must be text of 1 to {MAX_PATTERN} characters")
    flags = entry.get("flags", [])
    if (
        not isinstance(flags, list)
        or any(flag not in FLAGS for flag in flags)
        or len(set(flags)) != len(flags)
    ):
        raise ReportGateError(f"{where}: flags must be a list of {', '.join(FLAGS)}, each once")
    scope = entry.get("scope", "head")
    if scope not in SCOPES:
        raise ReportGateError(f"{where}: scope must be head or all")
    head_chars = _int(
        entry.get("head_chars", DEFAULT_HEAD_CHARS), "head_chars", where, 1, MAX_HEAD_CHARS
    )
    min_chars = _int(
        entry.get("min_chars", DEFAULT_MIN_CHARS), "min_chars", where, 0, MAX_MIN_CHARS
    )
    message = entry.get("message")
    if (
        not isinstance(message, str)
        or not message.strip()
        or len(message) > MAX_MESSAGE
        or not _one_line(message)
    ):
        raise ReportGateError(f"{where}: message must be one line of 1 to {MAX_MESSAGE} characters")
    must = entry.get("must", "match")
    if must not in MUSTS:
        raise ReportGateError(f"{where}: must must be match or not_match")
    try:
        regex = re.compile(pattern, _bits(flags))
    except (re.error, RecursionError, OverflowError) as err:
        raise ReportGateError(f"{where}: pattern does not compile ({err})") from err
    return ReportGate(
        id=gate_id,
        pattern=pattern,
        message=message,
        flags=tuple(sorted(flags)),
        scope=scope,
        head_chars=head_chars,
        min_chars=min_chars,
        must=must,
        regex=regex,
    )


def parse(data: object) -> list[ReportGate]:
    """The gates of a parsed report gate file, untrusted. ReportGateError when any part of
    it is not valid: the whole file is then not used."""
    if not isinstance(data, dict):
        raise ReportGateError("the file must be a JSON object")
    unknown = sorted(set(data) - _FILE_KEYS)
    if unknown:
        raise ReportGateError(f"unknown key(s) {', '.join(unknown)}")
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        raise ReportGateError("version must be 1")
    entries = data.get("gates")
    if not isinstance(entries, list):
        raise ReportGateError("gates must be a list")
    found, seen = [], set()
    for number, entry in enumerate(entries, start=1):
        gate = _gate(entry, number)
        if gate.id in seen:
            raise ReportGateError(f"gate {gate.id}: duplicate id")
        seen.add(gate.id)
        found.append(gate)
    return found


def spec_hash(gate: ReportGate) -> str:
    """sha256 of the definition (defaults filled, flags sorted), key order aside, serialized
    as the project gates' spec hash is."""
    return hashlib.sha256(gates_module._canonical(gate.spec())).hexdigest()


def trust_hash(gate: ReportGate) -> str:
    """The hash the trust record keeps for a report gate: its spec hash (a report gate has
    no files)."""
    return spec_hash(gate)


def _trust_entries(home: Path) -> dict:
    record = gates_module.read_trust(trust_path(home))
    entries = record.get(SECTION)
    return entries if isinstance(entries, dict) else {}


def _state(entries: dict, gate: ReportGate) -> str:
    entry = entries.get(gate.key)
    known = entry.get("spec_sha256") if isinstance(entry, dict) else None
    if not isinstance(known, str):
        return "untrusted"
    return "trusted" if known == spec_hash(gate) else "changed"


def load(home: Path) -> ReportGates:
    """The report gates in `home`/.faildex/report-gates.json, each with its trust state.
    No file: an empty list, `error` None. A file that is not valid: an empty list and
    `error` saying why. Never raises for what is in the files."""
    path = gates_path(home)
    try:
        data = gates_module.read_json(path, MAX_FILE)
    except FileNotFoundError:
        return ReportGates(path=path, found=False)
    except gates_module.Unreadable as err:
        return ReportGates(path=path, found=True, error=str(err))
    try:
        parsed = parse(data)
    except ReportGateError as err:
        return ReportGates(path=path, found=True, error=str(err))
    entries = _trust_entries(home)
    ready = [replace(gate, trust=_state(entries, gate)) for gate in parsed]
    return ReportGates(ready, path=path, found=True)


def trusted(gates, home: Path | None = None) -> list[ReportGate]:
    """The gates that are trusted: by the state `load` gave them, or, with `home`, by the
    trust record in `home` read now."""
    if home is None:
        return [gate for gate in gates if gate.trusted]
    entries = _trust_entries(home)
    return [gate for gate in gates if _state(entries, gate) == "trusted"]


def write_trust(home: Path, gates, *, at: str | None = None, wait: float | None = None) -> list:
    """Record each of `gates`, as it is now, as trusted in `home`'s trust record: no
    terminal check (`faildex gate trust --report` makes it first; a test or a bench sets
    up a temporary home with this). The record is read and replaced whole under its lock;
    the project gates' part is kept as it is. Returns the entries written."""
    from faildex.events import LOCK_WAIT, lock_beside, locked

    target = trust_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    when = at or gates_module.now()
    written = []
    with locked(lock_beside(target), LOCK_WAIT if wait is None else wait):
        record = gates_module.read_trust(target)
        record["version"] = 1
        if not isinstance(record.get(SECTION), dict):
            record[SECTION] = {}  # missing or damaged: this part starts again
        for gate in gates:
            entry = {"spec_sha256": spec_hash(gate), "at": when}
            record[SECTION][gate.key] = entry
            written.append(entry)
        gates_module.replace_json(target, record)
    return written


# Checking an answer -----------------------------------------------------------------------


def _text(message: str, gate: ReportGate) -> str:
    return message[: gate.head_chars] if gate.scope == "head" else message[:ALL_CHARS]


def check(message: str, gates, *, include_untrusted: bool = False) -> list[ReportResult]:
    """One result per trusted gate (every gate with `include_untrusted`), in their order.
    A failing result's reason is the gate's message; a passing one's is MATCHED,
    NOT_MATCHED or SHORT (the answer is shorter than min_chars, so it was not checked).
    Deterministic, and bounded: at most `head_chars` or ALL_CHARS characters are searched."""
    message = message if isinstance(message, str) else ""
    size = len(message.strip())
    results = []
    for gate in gates:
        if not (include_untrusted or gate.trusted):
            continue
        if size < gate.min_chars:
            results.append(ReportResult(gate.id, True, SHORT))
            continue
        regex = gate.regex or re.compile(gate.pattern, _bits(gate.flags))
        found = regex.search(_text(message, gate)) is not None
        if gate.must == "match":
            results.append(ReportResult(gate.id, found, MATCHED if found else gate.message))
        else:
            results.append(
                ReportResult(gate.id, not found, gate.message if found else NOT_MATCHED)
            )
    return results


def _bits(flags) -> int:
    bits = 0
    for flag in flags:
        bits |= FLAGS[flag]
    return bits


def dumps(data: dict) -> str:
    """A report gate file's text as faildex writes it."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
