"""Report gates: regular expressions the agent's last answer must (or must not) match,
from `~/.faildex/report-gates.json`, one file for the user across every project.

```json
{"version": 1, "gates": [{"id": "summary-first", "pattern": "...", "flags": [],
  "scope": "head", "head_chars": 400, "min_chars": 300, "message": "...", "must": "match"}]}
```

A gate checks only the form of the answer: whether its pattern is found in the first
`head_chars` characters (`scope: "head"`) or in the first ALL_CHARS characters (`"all"`),
or, with `template` instead of a pattern, a built-in check: `status-summary` (a short
status line, then a key summary heading and three lines) or `lang-ko` (the answer is in
Korean). A gate with `mode: "shadow"` never blocks: the Stop hook records a
`gate_would_block` event instead. `sessions: "human"` limits a gate to sessions a person
directs (not `claude -p`, the Agent SDK, a session marked by an `agent_env` variable, or an
instruction starting with one of `agent_prompt_prefixes`).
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
permission_mode=..., session=session_of(...))`. See docs/report-gates.md.
"""

from __future__ import annotations

import hashlib
import json
import os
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
    ["id", "pattern", "flags", "scope", "head_chars", "min_chars", "message", "must", "finding",
     "template", "mode", "sessions", "agent_env", "headings", "status_chars"]
)  # fmt: skip
_PATTERN_KEYS = ("pattern", "flags", "scope", "head_chars", "must")  # not with a template

# v2: built-in templates, the session scope and the mode ------------------------------------
STATUS_SUMMARY = "status-summary"
LANG_KO = "lang-ko"
TEMPLATES = (STATUS_SUMMARY, LANG_KO)
TEMPLATE_MIN_CHARS = {STATUS_SUMMARY: 1500, LANG_KO: 300}
TEMPLATE_MESSAGES = {
    STATUS_SUMMARY: "Open with a short done/not-done line, then a key summary (핵심요약) of three lines.",
    LANG_KO: "Answer in Korean (code blocks aside).",
}
DEFAULT_HEADINGS = ("핵심요약", "핵심 요약", "Key summary")
MAX_HEADINGS = 10
MAX_HEADING = 40
STATUS_CHARS = 40  # the status line before the heading has at most this many characters
MAX_STATUS_CHARS = 200
FIRST_LINES = 4  # the heading is one of the first this many lines that are not blank
HEADING_EXTRA = 20  # a heading line may go on for this many characters after the heading
SUMMARY_LINES = 3
KO_SHARE = 0.2  # lang-ko fails below this share of Hangul among the letters
MODES = ("enforce", "shadow")
SESSIONS = ("all", "human")
# A set (not empty) variable of these names marks a session another agent drives.
DEFAULT_AGENT_ENV = ("FAILDEX_AGENT_DRIVEN",)
MAX_AGENT_ENV = 20
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
HEADLESS_PREFIX = "sdk"  # CLAUDE_CODE_ENTRYPOINT sdk-cli (claude -p), sdk-ts, sdk-py

# Why a gate failed, as events carry it (never the answer's words).
NO_MATCH = "no_match"  # a pattern that must match did not
FORBIDDEN = "forbidden_match"  # a pattern that must not match did
STATUS_MISSING = "status_missing"
SUMMARY_MISSING = "summary_missing"
SUMMARY_SHORT = "summary_short"
NOT_KOREAN = "not_korean"
REASON_CODES = (NO_MATCH, FORBIDDEN, STATUS_MISSING, SUMMARY_MISSING, SUMMARY_SHORT, NOT_KOREAN)
_FILE_KEYS = frozenset(["version", "gates"])

# The reason a passing result gives; a failing one gives the gate's message. The last four
# come with skipped=True: the gate did not judge the answer.
MATCHED = "matched"
NOT_MATCHED = "not matched"
SHORT = "short"
PLAN = "plan mode"
TIMEOUT_REASON = "timeout"
ERROR = "error"
STRUCTURED = "structured"  # a template skips an answer that starts with '{' or '[' (JSON)
OTHER_SESSION = "other session"  # `sessions: "human"` and this session is not one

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

STARTER_ID = "summary-first"  # the v1 example (summary_first())
STARTER_IDS = (STATUS_SUMMARY, LANG_KO)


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
    template: str | None = None  # a built-in check in place of the pattern
    mode: str = "enforce"  # shadow: record gate_would_block, never block
    sessions: str = "all"  # human: only sessions a person directs
    agent_env: tuple[str, ...] = DEFAULT_AGENT_ENV
    headings: tuple[str, ...] = DEFAULT_HEADINGS
    status_chars: int = STATUS_CHARS

    @property
    def key(self) -> str:
        """The gate's name in the trust record and in events: `user:<id>`."""
        return KEY_PREFIX + self.id

    @property
    def trusted(self) -> bool:
        return self.trust == "trusted"

    @property
    def shadow(self) -> bool:
        return self.mode == "shadow"

    def spec(self) -> dict:
        """The definition with its defaults filled and its flags sorted. A v2 key is in it
        only when it differs from its default, so a gate written before v2 keeps its spec
        and its hash (and stays trusted)."""
        if self.template is None:
            found = {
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
        else:
            found = {
                "id": self.id,
                "template": self.template,
                "min_chars": self.min_chars,
                "message": self.message,
                "finding": self.finding,
            }
            if self.template == STATUS_SUMMARY:
                if self.headings != DEFAULT_HEADINGS:
                    found["headings"] = list(self.headings)
                if self.status_chars != STATUS_CHARS:
                    found["status_chars"] = self.status_chars
        if self.mode != "enforce":
            found["mode"] = self.mode
        if self.sessions != "all":
            found["sessions"] = self.sessions
        if tuple(sorted(self.agent_env)) != tuple(sorted(DEFAULT_AGENT_ENV)):
            found["agent_env"] = sorted(self.agent_env)
        return found

    def effective(self) -> dict:
        """The values a template gate runs with, defaults included (`spec` leaves the v2
        defaults out to keep the hash of gates written before v2); {} for a pattern gate,
        whose spec already has them all."""
        if self.template is None:
            return {}
        found = {
            "template": self.template,
            "min_chars": self.min_chars,
            "mode": self.mode,
            "sessions": self.sessions,
            "agent_env": sorted(self.agent_env),
        }
        if self.template == STATUS_SUMMARY:
            found["headings"] = list(self.headings)
            found["status_chars"] = self.status_chars
        else:
            found["ko_share"] = KO_SHARE
        return found


@dataclass(frozen=True)
class ReportResult:
    """One gate's verdict. `skipped`: the gate did not judge the answer (short, plan mode,
    timeout, error, a JSON answer for a template, a session the gate is not for) and does
    not block; `passed` is then True. `reason` is English: the gate's message when it
    failed, else one of MATCHED, NOT_MATCHED, SHORT, PLAN, TIMEOUT_REASON, ERROR,
    STRUCTURED or OTHER_SESSION. `code`, for a failure only, is one of REASON_CODES."""

    id: str
    passed: bool
    skipped: bool
    reason: str
    code: str | None = None


@dataclass(frozen=True)
class Session:
    """What a hook can tell of the session: CLAUDE_CODE_ENTRYPOINT, the names of the
    environment variables that are set (not empty), and whether the instruction started
    with one of `agent_prompt_prefixes` (another agent wrote it)."""

    entrypoint: str | None = None
    env: frozenset = frozenset()
    agent_prompt: bool = False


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
    """The file `faildex gate init --report` writes: the two templates, in shadow mode
    (they record what they would block and never block), for sessions a person directs."""
    return {
        "version": 1,
        "gates": [
            {"id": STATUS_SUMMARY, "template": STATUS_SUMMARY, "mode": "shadow",
             "sessions": "human"},
            {"id": LANG_KO, "template": LANG_KO, "mode": "shadow", "sessions": "human"},
        ],
    }  # fmt: skip


def summary_first() -> dict:
    """A file with the v1 example: the pattern gate `summary-first` (enforced, every
    session), for reports that open with 핵심요약 on their first line."""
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
    template = entry.get("template")
    if template is not None:
        return _template_gate(entry, gate_id, where, template)
    for key in ("headings", "status_chars"):
        if key in entry:
            raise ReportGateError(f"{where}: {key} goes only with template {STATUS_SUMMARY}")
    pattern = entry.get("pattern")
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= MAX_PATTERN:
        raise ReportGateError(
            f"{where}: pattern must be text of 1 to {MAX_PATTERN} characters"
            f" (or give a template: {', '.join(TEMPLATES)})"
        )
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
    message = _message(entry.get("message"), where)
    must = entry.get("must", "match")
    if must not in MUSTS:
        raise ReportGateError(f"{where}: must must be match or not_match")
    finding = _finding(entry.get("finding"), where)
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
        **_v2(entry, where),
    )


def _message(message: object, where: str) -> str:
    if (
        not isinstance(message, str)
        or not message.strip()
        or len(message) > MAX_MESSAGE
        or not _one_line(message)
    ):
        raise ReportGateError(f"{where}: message must be one line of 1 to {MAX_MESSAGE} characters")
    return message


def _finding(finding: object, where: str) -> str | None:
    if finding is not None and (not isinstance(finding, str) or not _FINDING.fullmatch(finding)):
        raise ReportGateError(f"{where}: finding must be a finding key (16 of 0-9, a-f)")
    return finding


def _v2(entry: dict, where: str) -> dict:
    """`mode`, `sessions` and `agent_env`, which any gate may have."""
    mode = entry.get("mode", "enforce")
    if mode not in MODES:
        raise ReportGateError(f"{where}: mode must be enforce or shadow")
    sessions = entry.get("sessions", "all")
    if sessions not in SESSIONS:
        raise ReportGateError(f"{where}: sessions must be all or human")
    names = entry.get("agent_env", list(DEFAULT_AGENT_ENV))
    if (
        not isinstance(names, list)
        or len(names) > MAX_AGENT_ENV
        or any(not isinstance(name, str) or not _ENV_NAME.fullmatch(name) for name in names)
        or len(set(names)) != len(names)
    ):
        raise ReportGateError(
            f"{where}: agent_env must be a list of at most {MAX_AGENT_ENV} environment variable"
            " names (A-Z, a-z, 0-9 and _), each once"
        )
    return {"mode": mode, "sessions": sessions, "agent_env": tuple(names)}


def _template_gate(entry: dict, gate_id: str, where: str, template: object) -> ReportGate:
    if template not in TEMPLATES:
        raise ReportGateError(f"{where}: template must be {' or '.join(TEMPLATES)}")
    given = [key for key in _PATTERN_KEYS if key in entry]
    if given:
        raise ReportGateError(f"{where}: a template gate takes no {', '.join(given)}")
    headings, status_chars = DEFAULT_HEADINGS, STATUS_CHARS
    if template == STATUS_SUMMARY:
        listed = entry.get("headings", list(DEFAULT_HEADINGS))
        if (
            not isinstance(listed, list)
            or not 1 <= len(listed) <= MAX_HEADINGS
            or any(
                not isinstance(h, str)
                or not _norm(h)
                or len(h) > MAX_HEADING
                or not _one_line(h)
                for h in listed
            )
        ):
            raise ReportGateError(
                f"{where}: headings must be a list of 1 to {MAX_HEADINGS} one-line texts of 1 to"
                f" {MAX_HEADING} characters"
            )
        headings = tuple(listed)
        status_chars = _int(
            entry.get("status_chars", STATUS_CHARS), "status_chars", where, 1, MAX_STATUS_CHARS
        )
    else:
        for key in ("headings", "status_chars"):
            if key in entry:
                raise ReportGateError(f"{where}: {key} goes only with template {STATUS_SUMMARY}")
    min_chars = _int(
        entry.get("min_chars", TEMPLATE_MIN_CHARS[template]), "min_chars", where, 0, MAX_MIN_CHARS
    )
    message = _message(entry.get("message", TEMPLATE_MESSAGES[template]), where)
    return ReportGate(
        id=gate_id,
        pattern="",
        message=message,
        min_chars=min_chars,
        finding=_finding(entry.get("finding"), where),
        template=template,
        headings=headings,
        status_chars=status_chars,
        **_v2(entry, where),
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


# The session: who directs it ---------------------------------------------------------------


def session_of(payload: dict, environ=None, *, agent_prompt: bool = False) -> Session:
    """What the hook can tell of its session. Claude Code gives a hook no field that says
    `claude -p` or another agent; it sets CLAUDE_CODE_ENTRYPOINT in its own environment,
    which the hook inherits (`cli`, `claude-desktop`, ... for a person; `sdk-cli` for
    `claude -p`, `sdk-ts`/`sdk-py` for the Agent SDK). `environ` is os.environ unless
    given; `agent_prompt` says the instruction started with an agent prompt prefix
    (`agent_prompt`, read at UserPromptSubmit, where the prompt is)."""
    environ = os.environ if environ is None else environ
    entry = environ.get("CLAUDE_CODE_ENTRYPOINT")
    names = frozenset(name for name, value in environ.items() if isinstance(value, str) and value)
    return Session(
        entrypoint=entry if isinstance(entry, str) and entry else None,
        env=names,
        agent_prompt=bool(agent_prompt),
    )


def agent_prompt(prompt: object, home: Path | None = None) -> bool:
    """Whether the instruction starts (after leading blanks) with one of the
    `agent_prompt_prefixes` of `home`/.faildex/config.json: another agent wrote it."""
    if not isinstance(prompt, str):
        return False
    from faildex.loop import matches
    from faildex.repeat import agent_prefixes

    return matches(prompt, agent_prefixes(home))


def applies(gate: ReportGate, session: Session | None) -> bool:
    """Whether the gate judges answers of this session. `sessions: "all"`: always.
    `"human"`: not in a headless run (CLAUDE_CODE_ENTRYPOINT sdk-*), not when one of the
    gate's `agent_env` variables is set, not for an instruction another agent wrote; a
    session nothing is known of (None, as in `gate check --report`) is judged."""
    if gate.sessions == "all" or session is None:
        return True
    if session.entrypoint is not None and session.entrypoint.startswith(HEADLESS_PREFIX):
        return False
    if any(name in session.env for name in gate.agent_env):
        return False
    return not session.agent_prompt


# The templates ------------------------------------------------------------------------------

_MD_HEADING = re.compile(r"#{1,6}(?:\s|$)")
_BREAK = re.compile(r"(?:[-*_][^\S\n]*){3,}")  # a thematic break: ---, * * *, ___
_FENCE_OPEN = re.compile(r"`{3,}|~{3,}")  # at the start of a line, indent aside
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_MARKS = "#*>_` \t"  # Markdown marks around a heading or a status line
_HEADING_TAIL = "*_`:：.-—–"  # what may close a heading line: "핵심요약:", "**Key summary**"
_SECTION_NO = re.compile(r"(?:\d{1,2}|[IVX]{1,4})[.)]\s*")  # "### 1. 핵심요약", "## II) Key summary"


def _norm(text: str) -> str:
    """A heading as it is compared: no white space, case folded."""
    return "".join(text.split()).casefold()


def _structured(message: str) -> bool:
    return message.lstrip("\ufeff \t\r\n").startswith(("{", "["))


def _heading_line(line: str, keys: list[str]) -> bool:
    """Whether the line is a summary heading: Markdown marks and a section number
    (`_SECTION_NO`) aside, it starts with one of the headings, and at most HEADING_EXTRA
    characters (such as "(3줄)") follow it, so a sentence that names or starts with the
    heading is not one."""
    text = line.lstrip(_MARKS)
    numbered = _SECTION_NO.match(text)
    if numbered:
        text = text[numbered.end() :].lstrip(_MARKS)
    core = _norm(text)
    for key in keys:
        if core.startswith(key):
            rest = core[len(key) :].strip(_HEADING_TAIL)
            if len(rest) <= HEADING_EXTRA:
                return True
    return False


def _status_line(line: str, limit: int) -> bool:
    """Whether the line before the heading is a status line: not a Markdown heading (a
    document title such as "# F1 보고서"), a thematic break or a table line, and of 1 to
    `limit` characters once the Markdown marks are taken off."""
    if _MD_HEADING.match(line) or _BREAK.fullmatch(line) or line.startswith("|"):
        return False
    status = line.strip(_MARKS)
    return 0 < len(status) <= limit


def status_summary(message: str, gate: ReportGate) -> str | None:
    """None when the answer opens as the template asks, else the reason code. Among the
    first FIRST_LINES lines that are not blank, a line is a summary heading
    (`_heading_line`); the line before it is a status line (`_status_line`, at most
    `status_chars` characters); and the SUMMARY_LINES lines after it that are not blank
    are neither a Markdown heading nor a table line."""
    lines = [line.strip() for line in message[:ALL_CHARS].splitlines() if line.strip()]
    keys = [_norm(heading) for heading in gate.headings]
    for index, line in enumerate(lines[:FIRST_LINES]):
        if not _heading_line(line, keys):
            continue
        if not index or not _status_line(lines[index - 1], gate.status_chars):
            return STATUS_MISSING
        after = lines[index + 1 : index + 1 + SUMMARY_LINES]
        good = [a for a in after if not _MD_HEADING.match(a) and not a.startswith("|")]
        return None if len(good) == SUMMARY_LINES == len(after) else SUMMARY_SHORT
    return SUMMARY_MISSING


def _prose(text: str) -> str:
    """The text without its fenced code blocks, line by line in linear time: a line that
    starts (indent aside) with 3 or more ` or ~ opens a block, which a line of only the
    same character, at least as many, closes; a block left open runs to the end."""
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    for line in text.split("\n"):
        stripped = line.lstrip(" \t")
        if fence is None:
            opened = _FENCE_OPEN.match(stripped)
            if opened:
                fence = (opened.group()[0], len(opened.group()))
            else:
                kept.append(line)
            continue
        run = len(stripped) - len(stripped.lstrip(fence[0]))
        if run >= fence[1] and not stripped[run:].strip():
            fence = None
    return "\n".join(kept)


# A path, a URL or an identifier written without backticks: letters and digits joined by
# '/', '\\', '.', '_', ':', '=' or '@' (src/a.py, session_id, KEY=value, https://...). It
# starts only where such a run starts (no letter, digit or separator before it), so a long
# run of separators alone ('.' * n after a Hangul letter) is tried once, not once per
# character: it reads the answer once.
_CODE_WORD = re.compile(
    r"(?<![A-Za-z0-9~+\-/\\._:=@])[A-Za-z0-9~+\-]*(?:[/\\._:=@]+[A-Za-z0-9~+\-]+)+"
)
_LIST_ITEM = re.compile(r"(?:[-*+]|\d{1,9}[.)])(?:\s|$)")


def _hangul(char: str) -> bool:
    return "\uac00" <= char <= "\ud7a3" or "\u1100" <= char <= "\u11ff" or "\u3130" <= char <= "\u318f"


def _indented_code(line: str) -> bool:
    """A line of an indented code block: 4 spaces or a tab first, no Hangul, and not a
    list item (a nested item of a list is prose)."""
    if not line.startswith(("    ", "\t")):
        return False
    body = line.strip()
    return bool(body) and not _LIST_ITEM.match(body) and not any(_hangul(c) for c in body)


def korean_share(message: str) -> float:
    """The share of Hangul among the letters of the answer, code aside: fenced blocks
    (``` or ~~~), indented code lines (`_indented_code`), `inline code`, and paths, URLs
    and identifiers written without backticks (`_CODE_WORD`); 1.0 when no letter is left."""
    prose = _prose(message[:ALL_CHARS]).split("\n")
    text = "\n".join(line for line in prose if not _indented_code(line))
    text = _CODE_WORD.sub(" ", _INLINE_CODE.sub("", text))
    letters = hangul = 0
    for char in text:
        if char.isalpha():
            letters += 1
            if _hangul(char):
                hangul += 1
    return hangul / letters if letters else 1.0


def _template(message: str, gate: ReportGate) -> str | None:
    if gate.template == STATUS_SUMMARY:
        return status_summary(message, gate)
    return NOT_KOREAN if korean_share(message) < KO_SHARE else None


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
    session: Session | None = None,
) -> list[ReportResult]:
    """One result per trusted gate (every gate given, with `include_untrusted`), in their
    order. A gate judges the answer unless the answer is shorter than its min_chars (SHORT),
    `permission_mode` is "plan" (PLAN), the gate is not for `session` (OTHER_SESSION,
    `applies`), a template gate's answer starts with '{' or '[' (STRUCTURED), or the
    searches were not done in time or could not run (TIMEOUT_REASON, ERROR): those are
    skipped, and pass. The patterns run in one separate process, stopped after TIMEOUT
    seconds or at `deadline` (time.monotonic, the Stop hook's budget left), whichever comes
    first; the templates run here (they read the answer once, in linear time). A failing
    result's reason is the gate's message and its code one of REASON_CODES. The same
    answer and gates give the same results (a timeout aside); at most `head_chars` or
    ALL_CHARS characters of the answer are read."""
    message = message if isinstance(message, str) else ""
    chosen = [gate for gate in gates if include_untrusted or gate.trusted]
    if permission_mode == "plan":
        return [ReportResult(gate.id, True, True, PLAN) for gate in chosen]
    size = len(message.strip())
    skips: dict[int, str] = {}
    for index, gate in enumerate(chosen):
        if not applies(gate, session):
            skips[index] = OTHER_SESSION
        elif size < gate.min_chars:
            skips[index] = SHORT
        elif gate.template is not None and _structured(message):
            skips[index] = STRUCTURED
    judged = [i for i, gate in enumerate(chosen) if i not in skips and gate.template is None]
    until = time.monotonic() + TIMEOUT
    until = until if deadline is None else min(until, deadline)
    jobs = [(chosen[i], _text(message, chosen[i])) for i in judged]
    hits = dict(zip(judged, _search(jobs, until) if jobs else []))
    results = []
    for index, gate in enumerate(chosen):
        if index in skips:
            results.append(ReportResult(gate.id, True, True, skips[index]))
            continue
        if gate.template is not None:
            code = _template(message, gate)
            reason = MATCHED if code is None else gate.message
            results.append(ReportResult(gate.id, code is None, False, reason, code))
            continue
        hit = hits.get(index, ERROR)
        if not isinstance(hit, bool):
            results.append(ReportResult(gate.id, True, True, hit))
        elif gate.must == "match":
            reason, code = (MATCHED, None) if hit else (gate.message, NO_MATCH)
            results.append(ReportResult(gate.id, hit, False, reason, code))
        else:
            reason = gate.message if hit else NOT_MATCHED
            results.append(ReportResult(gate.id, not hit, False, reason, FORBIDDEN if hit else None))
    return results


def _bits(flags) -> int:
    bits = 0
    for flag in flags:
        bits |= FLAGS[flag]
    return bits


def dumps(data: dict) -> str:
    """A report gate file's text as faildex writes it."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
