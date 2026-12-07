"""Report gates: regular expressions the agent's last answer must (or must not) match,
from `~/.faildex/report-gates.json`, one file for the user across every project.

```json
{"version": 1, "gates": [{"id": "summary-first", "pattern": "...", "flags": [],
  "scope": "head", "head_chars": 400, "min_chars": 300, "message": "...", "must": "match"}]}
```

A gate checks only the form of the answer: whether its pattern is found in the first
`head_chars` characters (`scope: "head"`) or in the first ALL_CHARS characters (`"all"`).
Answers shorter than `min_chars` (counted without leading and trailing white space) are
not checked. The patterns run in a separate Python process (`python -I`) that is stopped
after TIMEOUT seconds: a pattern that backtracks without end is then skipped, never a
block. Nothing here keeps the answer.

Only trusted gates are checked. `~/.faildex/gate-trust.json` holds, beside the project
gates' `projects`, `"report_gates": {"<id>": {"spec_hash": ..., "trusted_at": ...}}` for each
definition a person accepted with `faildex gate trust --report` in a terminal. A definition
changed since (key order and written defaults aside) is `changed` and is not checked until
trusted again. Events name a report gate `user:<id>` (`ReportGate.key`).

The Stop hook calls `load(Path.home())`, then `check(answer, loaded.gates,
permission_mode=...)`. See docs/report-gates.md.
"""

from __future__ import annotations

import hashlib
import json
import queue
import re
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

from faildex import gate as gates_module

FILE = Path(".faildex") / "report-gates.json"
TRUST_FILE = Path(".faildex") / "gate-trust.json"
SECTION = "report_gates"  # the trust record's top-level object for report gates
KEY_PREFIX = "user:"
MAX_FILE = 1024 * 1024
MAX_PATTERN = 500
MAX_MESSAGE = 200
MAX_HEAD_CHARS = 5000
MAX_MIN_CHARS = 100_000
ALL_CHARS = 200_000  # scope "all" reads this many characters at most
DEFAULT_HEAD_CHARS = 400
DEFAULT_MIN_CHARS = 300
TIMEOUT = 2.0  # seconds all the gates of one check may run before their process is stopped
FLAGS = {"IGNORECASE": re.IGNORECASE, "MULTILINE": re.MULTILINE, "DOTALL": re.DOTALL}
SCOPES = ("head", "all")
MUSTS = ("match", "not_match")
# Matched with fullmatch: `$` would let a trailing newline through.
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_FINDING = re.compile(r"[0-9a-f]{16}")
_GATE_KEYS = frozenset(
    ["id", "pattern", "flags", "scope", "head_chars", "min_chars", "message", "must", "finding"]
)
_FILE_KEYS = frozenset(["version", "gates"])

# The reason a passing result gives; a failing one gives the gate's message. The last four
# come with skipped=True: the gate did not judge the answer.
MATCHED = "matched"
NOT_MATCHED = "not matched"
SHORT = "short"
PLAN = "plan mode"
TIMEOUT_REASON = "timeout"
ERROR = "error"

# For reports written in Korean: the first line that is not empty (a byte order mark,
# white space, '#', '*' and '>' aside) starts with 핵심요약, and three lines that are not
# empty follow it before the next Markdown heading (1 to 6 '#' and white space, as in
# "## 작업내용") or table line ('|'). A line such as "#83 merged" is not a heading; a
# heading's '#' cut off by the end of the head (`head_chars`) is not a summary line
# either. A line of white space only (also NBSP, ideographic space or a Windows line
# end) is blank; blank lines are allowed before and between the three.
STARTER_PATTERN = (
    r"\A\ufeff?\s*(?:[#*>][^\S\n]*)*핵심[^\S\n]*요약[^\n]*\n(?:[^\S\n]*\n)*"
    r"(?:[^\S\n]*(?!#{1,6}(?:\s|\Z))[^\s|][^\n]*(?:\n(?:[^\S\n]*\n)*|\Z)){3}"
)
STARTER_HEAD_CHARS = 1500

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
    finding: str | None = None  # the finding key this gate answers (for the gap note)
    trust: str = "untrusted"  # trusted, untrusted, or changed (trusted before)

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
            "finding": self.finding,
        }


@dataclass(frozen=True)
class ReportResult:
    """One gate's verdict. `skipped`: the gate did not judge the answer (short, plan mode,
    timeout, error) and does not block; `passed` is then True. `reason` is English: the
    gate's message when it failed, else one of MATCHED, NOT_MATCHED, SHORT, PLAN,
    TIMEOUT_REASON or ERROR."""

    id: str
    passed: bool
    skipped: bool
    reason: str


@dataclass
class LoadResult:
    """What `load` read: the gates in file order, each with its trust state. `error` says
    why the file is not valid (then `gates` is empty); `found` is whether the file is
    there; `path` is where it was read."""

    gates: list
    error: str | None = None
    path: Path | None = None
    found: bool = False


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
                "pattern": STARTER_PATTERN,
                "flags": [],
                "scope": "head",
                "head_chars": STARTER_HEAD_CHARS,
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
    if not isinstance(gate_id, str) or not _ID.fullmatch(gate_id):
        raise ReportGateError(
            f"{where}: id must be 1-40 of a-z, 0-9, '-' and '_', starting with a letter or digit"
        )
    where = f"gate {gate_id}"
    pattern = entry.get("pattern")
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= MAX_PATTERN:
        raise ReportGateError(f"{where}: pattern must be text of 1 to {MAX_PATTERN} characters")
    try:  # a lone surrogate ("\ud800" in the JSON) has no UTF-8: it could not be hashed
        pattern.encode("utf-8")
    except UnicodeEncodeError as err:
        raise ReportGateError(
            f"{where}: pattern has a lone surrogate (\\u{ord(err.object[err.start]):04x})"
        ) from err
    flags = entry.get("flags", [])
    if (
        not isinstance(flags, list)
        or any(not isinstance(flag, str) or flag not in FLAGS for flag in flags)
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
    finding = entry.get("finding")
    if finding is not None and (not isinstance(finding, str) or not _FINDING.fullmatch(finding)):
        raise ReportGateError(f"{where}: finding must be a finding key (16 of 0-9, a-f)")
    try:
        re.compile(pattern, _bits(flags))
    except (re.error, RecursionError, OverflowError, ValueError, TypeError) as err:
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
        finding=finding,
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
    as the project gates' spec hash is. A lone surrogate, which `load` never lets through,
    is hashed as its UTF-8-like bytes instead of raising."""
    text = json.dumps(gate.spec(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def trust_hash(gate: ReportGate) -> str:
    """The hash the trust record keeps for a report gate (`spec_hash`): a report gate has no
    files, so its trust hash is its spec hash. Events carry it as `trust_sha256`."""
    return spec_hash(gate)


def _trust_entries(home: Path, record: dict | None = None) -> dict:
    if record is None:
        record = gates_module.read_trust(trust_path(home))
    entries = record.get(SECTION) if isinstance(record, dict) else None
    return entries if isinstance(entries, dict) else {}


def _state(entries: dict, gate: ReportGate) -> str:
    entry = entries.get(gate.id)
    known = entry.get("spec_hash") if isinstance(entry, dict) else None
    if not isinstance(known, str):
        return "untrusted"
    return "trusted" if known == spec_hash(gate) else "changed"


def load(home: Path, *, trust: dict | None = None) -> LoadResult:
    """The report gates in `home`/.faildex/report-gates.json (`home` is the user's home
    folder, Path.home()), each with its trust state from `trust` (the trust record, as
    gate.read_trust gives it) or, without it, from `home`/.faildex/gate-trust.json. No
    file: no gates, `error` None. A file that is not valid: no gates and `error` saying
    why. Never raises for what is in the files."""
    path = gates_path(home)
    try:
        data = gates_module.read_json(path, MAX_FILE)
    except FileNotFoundError:
        return LoadResult([], path=path, found=False)
    except gates_module.Unreadable as err:
        return LoadResult([], error=str(err), path=path, found=True)
    try:
        parsed = parse(data)
    except ReportGateError as err:
        return LoadResult([], error=str(err), path=path, found=True)
    entries = _trust_entries(home, trust)
    ready = [replace(gate, trust=_state(entries, gate)) for gate in parsed]
    return LoadResult(ready, path=path, found=True)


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
    every other key (the project gates' `projects`) is kept. Returns the entries written."""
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
            entry = {"spec_hash": spec_hash(gate), "trusted_at": when}
            record[SECTION][gate.id] = entry
            written.append(entry)
        gates_module.replace_json(target, record)
    return written


# Checking an answer -----------------------------------------------------------------------


def _text(message: str, gate: ReportGate) -> str:
    return message[: gate.head_chars] if gate.scope == "head" else message[:ALL_CHARS]


# The child process: reads {"texts": [...], "gates": [[pattern, flags, text index], ...]} on
# stdin, then writes "1" (found) or "0" for each gate, one line each, as each is known.
_CHILD = """import json, re, sys
data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
for pattern, flags, index in data["gates"]:
    found = re.compile(pattern, flags).search(data["texts"][index]) is not None
    sys.stdout.write("1\\n" if found else "0\\n")
    sys.stdout.flush()
"""


def _search(jobs: list, deadline: float) -> list:
    """For each (gate, text): True or False (found or not), TIMEOUT_REASON when the
    searches were not done by `deadline` (time.monotonic), or ERROR when they could not
    run. All of them run in one separate process, killed at the deadline; none is started
    when the deadline has passed already."""
    if deadline <= time.monotonic():
        return [TIMEOUT_REASON] * len(jobs)
    texts: list[str] = []
    where: dict[str, int] = {}
    order = []
    for gate, text in jobs:
        if text not in where:
            where[text] = len(texts)
            texts.append(text)
        order.append([gate.pattern, _bits(gate.flags), where[text]])
    # ASCII JSON: a lone surrogate in the answer travels as an escape, never as bytes
    # UTF-8 cannot encode.
    payload = json.dumps({"texts": texts, "gates": order}).encode("ascii")
    if not sys.executable:
        return [ERROR] * len(jobs)
    try:
        child = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _CHILD],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError):
        return [ERROR] * len(jobs)
    lines: queue.Queue = queue.Queue()

    def feed() -> None:
        try:
            child.stdin.write(payload)
            child.stdin.close()
        except (OSError, ValueError, RuntimeError):
            pass  # the child was stopped while it was being fed

    def read() -> None:
        try:
            for line in child.stdout:
                lines.put(line.strip())
        except (OSError, ValueError, RuntimeError):
            pass
        lines.put(None)

    workers = [threading.Thread(target=work, daemon=True) for work in (feed, read)]
    for worker in workers:
        worker.start()
    results: list = []
    try:
        while len(results) < len(jobs):
            try:
                line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                results += [TIMEOUT_REASON] * (len(jobs) - len(results))
                break
            if line not in (b"0", b"1"):  # the child ended without an answer
                results += [ERROR] * (len(jobs) - len(results))
                break
            results.append(line == b"1")
    finally:
        _stop(child, workers)
    return results


def _stop(child: subprocess.Popen, workers: list) -> None:
    """Kill the child, let the threads that feed and read it see the pipes break, and only
    then close the pipes: closing one a thread is still using races with it."""
    if child.poll() is None:
        try:
            child.kill()
        except OSError:
            pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    for worker in workers:
        worker.join(timeout=2)
    for stream in (child.stdout, child.stdin):
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def check(
    message: str,
    gates,
    *,
    permission_mode: str | None = None,
    deadline: float | None = None,
    include_untrusted: bool = False,
) -> list[ReportResult]:
    """One result per trusted gate (every gate given, with `include_untrusted`), in their
    order. A gate judges the answer unless the answer is shorter than its min_chars (SHORT),
    `permission_mode` is "plan" (PLAN), or the searches were not done in time or could not
    run (TIMEOUT_REASON, ERROR): those are skipped, and pass. All the searches run in one
    separate process, stopped after TIMEOUT seconds or at `deadline` (time.monotonic, the
    Stop hook's budget left), whichever comes first. A failing result's reason is the
    gate's message. The same answer and gates give the same results (a timeout aside);
    at most `head_chars` or ALL_CHARS characters of the answer are read."""
    message = message if isinstance(message, str) else ""
    chosen = [gate for gate in gates if include_untrusted or gate.trusted]
    if permission_mode == "plan":
        return [ReportResult(gate.id, True, True, PLAN) for gate in chosen]
    size = len(message.strip())
    judged = [index for index, gate in enumerate(chosen) if size >= gate.min_chars]
    until = time.monotonic() + TIMEOUT
    until = until if deadline is None else min(until, deadline)
    jobs = [(chosen[i], _text(message, chosen[i])) for i in judged]
    hits = dict(zip(judged, _search(jobs, until) if jobs else []))
    results = []
    for index, gate in enumerate(chosen):
        hit = hits.get(index, SHORT)
        if not isinstance(hit, bool):
            results.append(ReportResult(gate.id, True, True, hit))
        elif gate.must == "match":
            results.append(ReportResult(gate.id, hit, False, MATCHED if hit else gate.message))
        else:
            reason = gate.message if hit else NOT_MATCHED
            results.append(ReportResult(gate.id, not hit, False, reason))
    return results


def _bits(flags) -> int:
    bits = 0
    for flag in flags:
        bits |= FLAGS[flag]
    return bits


def dumps(data: dict) -> str:
    """A report gate file's text as faildex writes it."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
