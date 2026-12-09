"""Repeated requests, noticed by `faildex hook --agent claude` on UserPromptSubmit
(contract v5.2 sections 1 to 3 and K, L).

A person who sends the same request again may be telling the agent that an earlier
answer missed what they wanted. Each instruction, whole, is made normal (NFKC,
casefolded, every punctuation, blank and control character removed) and, when the
result is 2 to 200 characters long, keyed by the first 16 hex digits of its sha256. The
key, the instruction's id, the conversation, the time and the project go in
`~/.faildex/prompt-keys.jsonl`, one line each: never the words.

Observed (automatic): an instruction whose key the index holds for another instruction.
The hook writes one `prompt_repeat` event (key and counts, no words). Since intent-v3 F3
it tells the agent nothing by default: the exact match caught none of 15 repeated
corrections (they come back reworded; corrections.py looks for those), and the ask step
worked 1 time in 4. With `repeat_note` "note" (`~/.faildex/config.json`, or
FAILDEX_REPEAT_NOTE) it prints a note the agent reads before it answers; with "ask", once
the request has come in 3 or more instructions over 2 or more conversations, the note
also asks the agent to ask the person, once, whether it is a correction.

Confirmed (by the person, through the agent): `faildex repeat confirm KEY --text WORDS`
checks that WORDS give KEY once made normal (the index keeps no words, and no log is read
again), writes a `review` event for every instruction of that key (a person's correction
whose text is the normal form, `recorded_by` faildex:repeat-confirm) and keeps
`confirmed[KEY] = <finding key>` in `~/.faildex/repeat.json`; from then on each new
instruction of that key gets its `review` on UserPromptSubmit. `--finding FKEY` joins it
to a finding recorded before. `faildex repeat ignore KEY` puts the key under `ignore`: no
note again. When a gate of the project, or a report gate, comes from a confirmed finding,
the note says the request came back past it (a gap in that gate).

Left out: text starting (after leading blanks) with `<`, `[` or `/`, or with one of the
`agent_prompt_prefixes` of `~/.faildex/config.json`; a go-ahead word ("진행",
"continue", ...); a sentence or key under `ignore`. FAILDEX_REPEAT=0 turns it off.

The index (`prompt-keys.jsonl`), the outbox (`repeat-outbox.jsonl`) and `repeat.json`
change only under `~/.faildex/repeat.lock` (contract v5.3 T): each change is put in the
outbox first, then applied; its events are written after the lock is let go, and it
leaves the outbox after that. Whoever takes the lock replays the outbox first, so a
process stopped at any point leaves nothing half done. The hook waits at most LOCK_WAIT
for the lock and takes at most BUDGET seconds in all; past that it says nothing. The
index keeps at most MAX_LINES lines: past that the oldest go, down to KEEP_LINES, through
a spare file swapped in. Nothing in the hook path raises.

`faildex findings --scan-prompts` fills the index from Claude Code's logs (`scan`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
import time
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from faildex import events as ev

INDEX = "prompt-keys.jsonl"
LOCK = "repeat.lock"
OUTBOX = "repeat-outbox.jsonl"
CONFIG = "repeat.json"
MAX_LINES = 20_000
KEEP_LINES = 15_000
BUDGET = 1.0
LOCK_WAIT = 0.2
CLEAR_TIME = 0.05  # kept at the end of the budget to take sent entries out of the outbox
CLI_WAIT = 10.0  # how long a command waits for repeat.lock
MIN_CHARS, MAX_CHARS = 2, 200
ASK_INSTRUCTIONS = 3
ASK_SESSIONS = 2
NOTE_LEVELS = ("off", "note", "ask")
SHOWN = 40
CONFIRMED_BY = "faildex:repeat-confirm"
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders")
# Go-ahead words, already in their normal form.
PROGRESS = frozenset(
    {
        "진행", "진행해", "진행해줘", "이어서", "이어서진행", "계속", "승인", "권장안진행",
        "권장안대로", "권장안대로진행", "네", "응", "ok", "yes", "continue", "go", "proceed",
    }
)  # fmt: skip
_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_KEY = re.compile(r"[0-9a-f]{16}")
INDEX_LIMIT = 64 * 1024 * 1024
CONFIG_LIMIT = 1024 * 1024


def faildex_home(home: Path | None = None) -> Path:
    """`~/.faildex` of `home` (the user's home folder, read at call time by default)."""
    return (home if home is not None else Path.home()) / ".faildex"


def index_path(home: Path | None = None) -> Path:
    return faildex_home(home) / INDEX


def lock_path(home: Path | None = None) -> Path:
    return faildex_home(home) / LOCK


def outbox_path(home: Path | None = None) -> Path:
    return faildex_home(home) / OUTBOX


def settings_path(home: Path | None = None) -> Path:
    return faildex_home(home) / CONFIG


def enabled() -> bool:
    return os.environ.get("FAILDEX_REPEAT") != "0"


def valid_id(value: object) -> bool:
    """A conversation or prompt id that can name an instruction."""
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def valid_key(value: object) -> bool:
    return isinstance(value, str) and _KEY.fullmatch(value) is not None


# Keys ---------------------------------------------------------------------------------------


def normalize(text: str) -> str:
    """NFKC, casefolded, without punctuation (P*), blanks (Z*) or control characters (C*)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] not in "PZC")


def key_of(normal: str) -> str | None:
    if not MIN_CHARS <= len(normal) <= MAX_CHARS:
        return None
    return hashlib.sha256(normal.encode("utf-8")).hexdigest()[:16]


def sentence_key(text: str) -> str | None:
    """The sentence key of `text`; None unless its normal form has 2 to 200 characters."""
    return key_of(normalize(text))


# Small files of faildex's own -------------------------------------------------------------------


class TooLarge(OSError):
    """A file larger than the most read of it."""


def read_small(path: Path, limit: int) -> bytes:
    """The bytes of a regular file of at most `limit` bytes. Opened without blocking first
    and checked to be a regular file, as `gate.read_json` does, so a FIFO put in its place
    makes no hook wait (PR #82 round 3, K3). OSError when it is missing, not a regular
    file or cannot be read; TooLarge past `limit`."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"{path}: not a regular file")
        if info.st_size > limit:
            raise TooLarge(f"{path}: larger than {limit} bytes")
        chunks, size = [], 0
        while size <= limit:
            block = os.read(fd, min(1 << 20, limit + 1 - size))
            if not block:
                break
            chunks.append(block)
            size += len(block)
    finally:
        os.close(fd)
    if size > limit:
        raise TooLarge(f"{path}: larger than {limit} bytes")
    return b"".join(chunks)


def read_small_json(path: Path, limit: int = CONFIG_LIMIT):
    """The JSON of a small file of faildex's own (`read_small`), a BOM allowed. OSError
    when it cannot be read; ValueError or RecursionError when it is not JSON."""
    return json.loads(read_small(path, limit).decode("utf-8-sig"))


# Settings: ~/.faildex/repeat.json -------------------------------------------------------------


def settings(home: Path | None = None) -> dict:
    """{"ignore": [...], "confirmed": {key: finding key}, ...}; parts that are missing or
    not valid read as empty (other keys are kept as they are)."""
    try:
        data = read_small_json(settings_path(home))
    except (OSError, ValueError, RecursionError):
        return {"ignore": [], "confirmed": {}}
    if not isinstance(data, dict):
        return {"ignore": [], "confirmed": {}}
    ignore = data.get("ignore")
    confirmed = data.get("confirmed")
    data["ignore"] = [i for i in ignore if isinstance(i, str)] if isinstance(ignore, list) else []
    data["confirmed"] = (
        {k: v for k, v in confirmed.items() if valid_key(k) and valid_key(v)}
        if isinstance(confirmed, dict)
        else {}
    )
    return data


def ignored(home: Path | None = None, found: dict | None = None) -> frozenset[str]:
    """The normal forms of the sentences and the keys under `ignore`."""
    found = settings(home) if found is None else found
    return frozenset(normalize(item) for item in found["ignore"])


def apply_change(data: dict, change: object) -> None:
    """Apply one change of repeat.json kept in an outbox entry: {"confirm": [key,
    finding]} or {"ignore": key}. Applying one twice gives what applying it once gave."""
    if not isinstance(change, dict):
        return
    pair = change.get("confirm")
    if isinstance(pair, list) and len(pair) == 2 and valid_key(pair[0]) and valid_key(pair[1]):
        data["confirmed"][pair[0]] = pair[1]
        data["ignore"] = [item for item in data["ignore"] if item != pair[0]]
    key = change.get("ignore")
    if valid_key(key):
        if key not in data["ignore"]:
            data["ignore"].append(key)
        data["confirmed"].pop(key, None)


def _write_settings(home: Path | None, data: dict) -> None:
    """Replace repeat.json through a spare file (the caller holds repeat.lock)."""
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _rewrite(settings_path(home), [text.encode("utf-8")])


# What is left out ---------------------------------------------------------------------------


def user_config(home: Path | None = None) -> dict:
    """`.faildex/config.json` in `home`; {} when it is missing or not a JSON object."""
    try:
        data = read_small_json(faildex_home(home) / "config.json")
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def note_level(home: Path | None = None) -> str:
    """What the agent is told of a repeated request (intent-v3 F3): "off" (the default:
    nothing; the index and the events are kept as before), "note" (the note) or "ask"
    (the note and, past ASK_INSTRUCTIONS over ASK_SESSIONS, the ask-the-user step).
    FAILDEX_REPEAT_NOTE, then `repeat_note` of `.faildex/config.json`; any other value
    counts as unset."""
    for value in (os.environ.get("FAILDEX_REPEAT_NOTE"), user_config(home).get("repeat_note")):
        if value in NOTE_LEVELS:
            return value
    return "off"


def agent_prefixes(home: Path | None = None) -> tuple[str, ...]:
    """`agent_prompt_prefixes` of `.faildex/config.json` in `home`: no other file is read."""
    listed = user_config(home).get("agent_prompt_prefixes")
    if not isinstance(listed, list):
        return ()
    return tuple(sorted({p for p in listed if isinstance(p, str) and p}))


def left_out(
    text: str, home: Path | None = None, prefixes: tuple[str, ...] | None = None
) -> bool:
    """Whether an instruction is left out whatever repeat.json says: a system line, a
    slash command, an agent's prompt (`agent_prompt_prefixes` of `home`, or `prefixes`
    when the caller read them once) or a go-ahead word."""
    from faildex import loop

    if text.lstrip().startswith(("<", "[", "/")):
        return True
    if loop.matches(text, agent_prefixes(home) if prefixes is None else prefixes):
        return True
    return normalize(text) in PROGRESS


def is_ignored(normal: str, found: dict) -> bool:
    gone = ignored(found=found)
    key = key_of(normal)  # None for a text too short or too long: no key to match (H7)
    return normal in gone or (key is not None and key in gone)


def excluded(
    text: str,
    home: Path | None = None,
    found: dict | None = None,
    prefixes: tuple[str, ...] | None = None,
) -> bool:
    """Whether an instruction is left out: `left_out`, or a sentence or key ignored."""
    if left_out(text, home, prefixes):
        return True
    return is_ignored(normalize(text), settings(home) if found is None else found)


def default_temp_roots() -> list[Path]:
    return [Path(p) for p in TEMP_ROOTS] + [Path(tempfile.gettempdir())]


def temp_roots() -> list[Path]:
    """The folders whose conversations `scan` leaves out (tests replace this)."""
    return default_temp_roots()


def under_temp(cwd: Path, roots: list[Path]) -> bool:
    places = {Path(os.path.abspath(cwd))}
    try:
        places.add(Path(cwd).resolve())
    except OSError:
        pass
    for root in roots:
        bases = {Path(os.path.abspath(root))}
        try:
            bases.add(Path(root).resolve())
        except OSError:
            pass
        if any(base == place or base in place.parents for place in places for base in bases):
            return True
    return False


# The index ----------------------------------------------------------------------------------


def project_of(cwd: object, deadline: float | None = None) -> str | None:
    """The project hash of the repository `cwd` is in; None outside one (a file check
    first, so a folder outside any repository costs no git call)."""
    from faildex import fingerprint as fp

    if not isinstance(cwd, str) or not cwd:
        return None
    try:
        here = Path(cwd).resolve()
        if not any((folder / ".git").exists() for folder in (here, *here.parents)):
            return None
        root = fp.toplevel(here, deadline)
        return fp.project_hash(root, deadline) if root is not None else None
    except Exception:  # noqa: BLE001 - no project is a project of null
        return None


def _left(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


class OutOfTime(Exception):
    pass


def _append(path: Path, row: dict, sync: bool = False) -> None:
    """One JSON line at the end of `path` (the caller holds repeat.lock); a file that
    does not end with a newline gets one first. A new file is the owner's only. `sync`
    waits until the line is on disk."""
    line = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        size = os.fstat(fd).st_size
        if size:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":
                line = b"\n" + line
        os.write(fd, line)
        if sync:
            os.fsync(fd)
    finally:
        os.close(fd)


def _append_many(path: Path, rows: list[dict]) -> None:
    """`_append` for many lines, written at once."""
    chunk = b"".join(
        (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8") for row in rows
    )
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        size = os.fstat(fd).st_size
        if size:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":
                chunk = b"\n" + chunk
        os.write(fd, chunk)
    finally:
        os.close(fd)


def _rewrite(path: Path, lines: list[bytes]) -> None:
    """Replace `path` with `lines` through a spare file (the caller holds the lock)."""
    spare = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(spare, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.writelines(lines)
        os.replace(spare, path)
    finally:
        try:
            spare.unlink()
        except OSError:
            pass


def _trim(path: Path, keep: int = KEEP_LINES) -> None:
    """Keep the newest `keep` lines (the caller holds the lock)."""
    with path.open("rb") as handle:
        kept = handle.read().splitlines(keepends=True)[-keep:]
    if kept and not kept[-1].endswith(b"\n"):
        kept[-1] += b"\n"
    _rewrite(path, kept)


@dataclass
class Seen:
    """What the index holds for one key: {instruction: its first line}, and whether the
    instruction being judged is there already."""

    rows: dict[str, dict] = field(default_factory=dict)
    present: bool = False
    lines: int = 0


def _scan_index(path: Path, key: str, intent: str, deadline: float | None) -> Seen:
    found = Seen()
    try:
        if path.stat().st_size > INDEX_LIMIT:
            raise OutOfTime  # an index this big is not read inside a hook
        handle = path.open(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return found
    with handle:
        for found.lines, line in enumerate(handle, start=1):
            if deadline is not None and found.lines % 1000 == 0 and time.monotonic() >= deadline:
                raise OutOfTime
            if key not in line and intent not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or not isinstance(row.get("intent"), str):
                continue
            if row["intent"] == intent:
                found.present = True
            elif row.get("key") == key:
                found.rows.setdefault(row["intent"], row)
    if deadline is not None and time.monotonic() >= deadline:
        raise OutOfTime
    return found


def line_of(key: str, intent: str, session: str, ts: str, project: str | None) -> dict:
    return {"v": 1, "key": key, "intent": intent, "session": session, "ts": ts, "project": project}


def read_index(home: Path | None = None) -> list[dict]:
    """Every well-formed line of the index, in file order."""
    out = []
    try:
        with index_path(home).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (
                    isinstance(row, dict)
                    and isinstance(row.get("key"), str)
                    and isinstance(row.get("intent"), str)
                ):
                    out.append(row)
    except OSError:
        return []
    return out


def _index_intents(path: Path) -> tuple[set[str], int]:
    """The instructions the index holds, and its line count."""
    known: set[str] = set()
    lines = 0
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for lines, line in enumerate(handle, start=1):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(row, dict) and isinstance(row.get("intent"), str):
                    known.add(row["intent"])
    except FileNotFoundError:
        pass
    return known, lines


def _good_row(row: object) -> bool:
    return (
        isinstance(row, dict)
        and valid_key(row.get("key"))
        and isinstance(row.get("intent"), str)
    )


def _index_add(home: Path | None, rows: list[dict]) -> int:
    """Append the lines whose instruction the index lacks, then shrink it past MAX_LINES
    (the caller holds repeat.lock); how many were appended."""
    path = index_path(home)
    known, lines = _index_intents(path)
    new = []
    for row in rows:
        if _good_row(row) and row["intent"] not in known:
            known.add(row["intent"])
            new.append(row)
    if new:
        _append_many(path, new)
    if new and lines + len(new) > MAX_LINES:
        _trim(path)
    return len(new)


def remember(home: Path | None, rows: list[dict], events: Path | None = None) -> int:
    """Add the lines whose instruction the index does not hold yet, through the outbox;
    how many were added."""
    mine = None
    with _held(home, CLI_WAIT) as waiting:
        known, _ = _index_intents(index_path(home))
        new = []
        for row in rows:
            if row["intent"] not in known:
                known.add(row["intent"])
                new.append(row)
        if new:
            mine = _entry(index=new)
            _post(home, mine)
            _boundary("outbox")
            _index_add(home, new)
            _boundary("index")
    _commit(home, waiting + ([mine] if mine else []), events, time.monotonic() + CLI_WAIT)
    return len(mine["index"]) if mine else 0


# Events and the outbox ----------------------------------------------------------------------


def event_id(intent: str, key: str, kind: str) -> str:
    """An event's id from what it is about: the same event written twice is one."""
    return hashlib.sha256(f"{intent}{key}{kind}".encode()).hexdigest()[:32]


def repeat_event(payload: dict, intent: str, key: str, seen: int, sessions: int) -> dict:
    """The `prompt_repeat` event (contract v5.1 D): ids and counts, no words."""
    return ev.event(
        "prompt_repeat",
        event_id=event_id(intent, key, "prompt_repeat"),
        **ev.session_fields(payload),
        intent=intent,
        key=key,
        seen=seen,
        sessions=sessions,
    )


def review_event(
    intent: str, finding: str, text: str | None, intent_ts: str, project: str | None
) -> dict:
    """The `review` event of a confirmed repeated request in one instruction."""
    from faildex import review as rv

    item = {"key": finding, "severity": "correction", "auto": True}
    if text:
        item["text"] = text
    return ev.event(
        "review",
        event_id=event_id(intent, finding, "review"),
        kind="human",
        reviewer=rv.HUMAN,
        intent=intent,
        intent_ts=intent_ts,
        project=project,
        source=None,
        recorded_by=CONFIRMED_BY,
        state_commit=None,
        incomplete=False,
        findings=[item],
    )


# repeat.lock and the outbox (contract v5.3 T) ------------------------------------------------
#
# The index, the outbox and repeat.json change only under repeat.lock. A change is first
# put in the outbox, one line holding the index lines, the events and the repeat.json
# change, then applied; the events are written once the lock is let go, and the entry
# leaves the outbox after that, under the lock again. Whoever takes the lock replays the
# outbox first (index lines the index lacks, repeat.json changes) and sends its events
# again, so a process killed at any point leaves nothing half done for long. Event ids
# come from what they are about: an event sent twice is loaded once.


def _boundary(point: str) -> None:
    """A point where the state has been saved; the tests stop the process here."""


def _entry(index: list | None = None, events: list | None = None, change: dict | None = None) -> dict:
    entry: dict = {"v": 1, "id": uuid.uuid4().hex}
    if index:
        entry["index"] = index
    if events:
        entry["events"] = events
    if change:
        entry["settings"] = change
    return entry


def _dump(entry: dict) -> bytes:
    return (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _read_outbox(path: Path) -> list[dict]:
    """The outbox entries in file order; a line cut short or not an entry is skipped."""
    out = []
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    out.append(entry)
    except OSError:
        return []
    return out


def _events_of(entry: dict) -> list[dict]:
    found = entry.get("events")
    if not isinstance(found, list):
        return []
    return [e for e in found if isinstance(e, dict) and isinstance(e.get("event_id"), str)]


def _replay(home: Path | None, entries: list[dict], deadline: float | None = None) -> None:
    """Apply what the outbox holds and the index or repeat.json lack (the caller holds
    repeat.lock). Changes to repeat.json are applied in the outbox's order. OutOfTime
    past `deadline`, before each step: what is not applied stays in the outbox."""
    rows = [row for entry in entries for row in (entry.get("index") or []) if _good_row(row)]
    if rows:
        _check(deadline)
        _index_add(home, rows)
    changes = [entry["settings"] for entry in entries if isinstance(entry.get("settings"), dict)]
    if changes:
        data = settings(home)
        before = json.dumps(data, sort_keys=True)
        for change in changes:
            apply_change(data, change)
        if json.dumps(data, sort_keys=True) != before:
            _check(deadline)
            _write_settings(home, data)


def _check(deadline: float | None) -> None:
    """OutOfTime once `deadline` (time.monotonic) is reached."""
    if deadline is not None and time.monotonic() >= deadline:
        raise OutOfTime


@contextmanager
def _held(home: Path | None, wait: float, deadline: float | None = None):
    """Hold repeat.lock, the outbox replayed; yields the entries the outbox had."""
    faildex_home(home).mkdir(parents=True, exist_ok=True)
    with ev.locked(lock_path(home), wait):
        entries = _read_outbox(outbox_path(home))
        if entries:
            _replay(home, entries, deadline)
        yield entries


def _post(home: Path | None, entry: dict) -> None:
    """Put `entry` at the end of the outbox, on disk before it returns."""
    _append(outbox_path(home), entry, sync=True)


def _send(entries: list[dict], events: Path | None, deadline: float) -> set[str]:
    """Write the entries' events to the event log, in order, until one cannot be or
    `deadline` is reached (none is begun after it); the ids written. The rest stay in the
    outbox."""
    sent: set[str] = set()
    for entry in entries:
        for event in _events_of(entry):
            if event["event_id"] in sent:
                continue
            if time.monotonic() >= deadline:
                return sent
            try:
                ev.append(event, events, wait=min(ev.LOCK_WAIT, _left(deadline)))
            except OSError:
                return sent
            sent.add(event["event_id"])
    return sent


def _done(entries: list[dict], sent: set[str]) -> set[str]:
    """The entries that may leave the outbox: every event of theirs sent. A repeat.json
    change after an entry still waiting stays, so a replay applies them in order."""
    gone: set[str] = set()
    waiting = False
    for entry in entries:
        ok = all(event["event_id"] in sent for event in _events_of(entry))
        if ok and not (waiting and entry.get("settings")):
            gone.add(entry["id"])
        waiting = waiting or not ok
    return gone


def _clear(home: Path | None, gone: set[str], wait: float) -> None:
    """Read the outbox again and replace it without the entries in `gone`."""
    if not gone:
        return
    path = outbox_path(home)
    try:
        with ev.locked(lock_path(home), wait):
            kept = [_dump(entry) for entry in _read_outbox(path) if entry["id"] not in gone]
            if kept:
                _rewrite(path, kept)
            else:
                path.unlink(missing_ok=True)
    except OSError:
        pass  # replayed at the next lock: an event id is loaded once


def _commit(home: Path | None, entries: list[dict], events: Path | None, deadline: float) -> set[str]:
    """After the lock: send the entries' events, then take the finished entries out."""
    _boundary("unlocked")
    sent = _send(entries, events, deadline - CLEAR_TIME)
    _boundary("sent")
    gone = _done(entries, sent)
    # Even at the deadline: an entry sent and left in the outbox would be sent again
    # first at every run, and a slow log would never get past it (H6). Sending stops
    # CLEAR_TIME early, so this wait is the time kept for it.
    _clear(home, gone, max(CLEAR_TIME, min(LOCK_WAIT, _left(deadline))))
    return sent


# What the agent is told -----------------------------------------------------------------------


def shell_words(normal: str) -> str:
    """`normal` as one shell word that a POSIX shell (and PowerShell) takes as it is:
    in single quotes, so a backtick or `$` in it runs nothing. A normal form has no `'`
    (punctuation is removed), and shlex.quote escapes one anyway."""
    return shlex.quote(normal)


def notice(count: int, normal: str, key: str, ask: bool, gap: str | None = None) -> str:
    """The note (contract v5.2 K), word for word."""
    text = (
        f"[faildex repeat] The user has sent this same request in {count} earlier "
        f'instruction(s): "{normal[:SHOWN]}". If it corrects how you answered before, apply '
        "it now and in later answers without being asked. If it is a routine request, "
        "ignore this note."
    )
    if ask:
        words = shell_words(normal)
        confirm = f"faildex repeat confirm {key} --text {words}"
        ignore = f"faildex repeat ignore {key} --text {words}"
        text += (
            f" When the same request has come in {ASK_INSTRUCTIONS} or more instructions across "
            f"{ASK_SESSIONS} or more conversations, ask the user once whether to record it as a "
        )
        if "`" in normal:  # a backtick would end an inline code span early (H9)
            text += (
                "correction; if they agree, run the first command below, and if they decline, "
                f"run the second, each a whole line as it is:\n    {confirm}\n    {ignore}"
            )
        else:  # contract v5.2 K, word for word
            text += f"correction; if they agree, run `{confirm}`, and if they decline, run `{ignore}`."
    if gap:
        text += (
            f"\nA gate for this finding exists ({gap}) and the request still came back: "
            "treat it as a gap in that gate."
        )
    return text


def gap_gate(finding: str, cwd: object, home: Path | None = None) -> str | None:
    """A gate that comes from `finding`: one of the project's (`faildex-gates.json`,
    origin finding) or a report gate (`report-gates.json`, key `finding`). Only those two
    files are read."""
    from faildex import gate as gates

    if isinstance(cwd, str) and cwd:
        try:
            here = Path(cwd).resolve()
            for folder in (here, *here.parents):
                if (folder / gates.GATES_FILE).is_file():
                    for gate in gates.load(folder):
                        if gate.origin == "finding" and gate.finding == finding:
                            return gate.id
                    break
                if (folder / ".git").exists():
                    break
        except Exception:  # noqa: BLE001, S110 - a gate file in error names no gate
            pass
    try:
        data = read_small_json(faildex_home(home) / "report-gates.json")
        for gate in data.get("gates", []):
            if isinstance(gate, dict) and gate.get("finding") == finding and isinstance(gate.get("id"), str):
                return f"user:{gate['id']}"
    except Exception:  # noqa: BLE001, S110
        pass
    return None


# One instruction ----------------------------------------------------------------------------


def on_prompt(
    payload: dict,
    *,
    home: Path | None = None,
    events: Path | None = None,
    budget: float = BUDGET,
) -> str:
    """UserPromptSubmit: send the outbox, index the instruction and, when it repeats an
    earlier one, send the events and return the note. "" otherwise, and on any problem."""
    try:
        return _on_prompt(payload, home, events, time.monotonic() + budget)
    except Exception:  # noqa: BLE001 - a hook must not break the session it watches
        return ""


def _on_prompt(payload: dict, home: Path | None, events: Path | None, deadline: float) -> str:
    if not enabled():
        return ""
    session, prompt, text = (payload.get(k) for k in ("session_id", "prompt_id", "prompt"))
    if not (valid_id(session) and valid_id(prompt)):
        return ""
    key = normal = None
    if isinstance(text, str) and not left_out(text, home):
        normal = normalize(text)
        key = key_of(normal)
    intent = f"{ev.AGENT}:{session}:{prompt}"
    path = index_path(home)
    if key is None and not outbox_path(home).exists():
        return ""
    project = project_of(payload.get("cwd"), deadline) if key else None
    now = ev.now()
    seen = Seen()
    found: dict = {"confirmed": {}}
    mine = None
    try:
        with _held(home, min(LOCK_WAIT, _left(deadline)), deadline) as waiting:
            found = settings(home)
            if key is not None and is_ignored(normal, found):
                key = None
            if key is not None:
                seen = _scan_index(path, key, intent, deadline)
            if key is not None and not seen.present:
                new: list[dict] = []
                if seen.rows:
                    sessions = {row.get("session") for row in seen.rows.values()} | {session}
                    new.append(repeat_event(payload, intent, key, len(seen.rows), len(sessions)))
                finding = found["confirmed"].get(key)
                if finding:
                    new.append(review_event(intent, finding, normal, now, project))
                line = line_of(key, intent, session, now, project)
                _check(deadline)  # nothing new is begun past the deadline
                mine = _entry(index=[line], events=new)
                _post(home, mine)
                _boundary("outbox")
                _append(path, line)
                if seen.lines + 1 > MAX_LINES:
                    _trim(path)
                _boundary("index")
    except (OutOfTime, OSError):
        return ""  # LockBusy is an OSError
    _commit(home, waiting + ([mine] if mine else []), events, deadline)
    if key is None or seen.present or not seen.rows:
        return ""
    level = note_level(home)
    if level == "off":
        return ""  # recorded above; the model is told nothing (intent-v3 F3)
    sessions = {row.get("session") for row in seen.rows.values()} | {session}
    finding = found["confirmed"].get(key)
    ask = (
        level == "ask"
        and finding is None
        and len(seen.rows) + 1 >= ASK_INSTRUCTIONS
        and len(sessions) >= ASK_SESSIONS
    )
    gap = gap_gate(finding, payload.get("cwd"), home) if finding else None
    return notice(len(seen.rows), normal, key, ask, gap)


# `faildex repeat confirm` and `faildex repeat ignore` -----------------------------------------


class RepeatError(ValueError):
    pass


def _logged_ids(events: Path | None) -> set[str]:
    found: set[str] = set()
    try:
        with ev.path_of(events).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("event_id"), str):
                    found.add(entry["event_id"])
    except OSError:
        pass
    return found


@dataclass
class Confirmed:
    finding: str
    text: str
    written: int  # review events written now
    already: int  # instructions whose review was in the log before
    waiting: int = 0  # review events left in the outbox, written at the next lock


def checked_text(key: str, text: object) -> str:
    """The normal form of `text` when its sentence key is `key` (RepeatError
    `text_mismatch` otherwise): the index keeps no words, so the command is given them."""
    normal = normalize(text) if isinstance(text, str) else ""
    if key_of(normal) != key:
        raise RepeatError("text_mismatch")
    return normal


def confirm(
    key: str,
    text: str,
    finding: str | None = None,
    *,
    home: Path | None = None,
    events: Path | None = None,
) -> Confirmed:
    """Record the repeated request `key`, whose words are `text`, as a person's correction
    in every instruction the index has for it, and keep it confirmed. RepeatError:
    `bad_key`, `bad_finding`, `text_mismatch` (the words are not the key's), `unknown_key`.
    Reads the index and `text` only, never a conversation log."""
    from faildex import review as rv

    if not valid_key(key):
        raise RepeatError("bad_key")
    if finding is not None and not valid_key(finding):
        raise RepeatError("bad_finding")
    normal = checked_text(key, text)
    finding = finding or rv.finding_key(normal)
    logged = _logged_ids(events)
    with _held(home, CLI_WAIT) as waiting:
        rows: dict[str, dict] = {}
        for row in read_index(home):
            if row["key"] == key:
                rows.setdefault(row["intent"], row)
        if not rows:
            raise RepeatError("unknown_key")
        reviews = [
            review_event(
                intent,
                finding,
                normal,
                row["ts"] if isinstance(row.get("ts"), str) else ev.now(),
                row["project"] if isinstance(row.get("project"), str) else None,
            )
            for intent, row in sorted(rows.items(), key=lambda kv: (str(kv[1].get("ts")), kv[0]))
        ]
        new = [entry for entry in reviews if entry["event_id"] not in logged]
        mine = _entry(events=new, change={"confirm": [key, finding]})
        _post(home, mine)
        _boundary("outbox")
        data = settings(home)
        apply_change(data, mine["settings"])
        _write_settings(home, data)
        _boundary("settings")
    sent = _commit(home, [*waiting, mine], events, time.monotonic() + CLI_WAIT)
    written = sum(1 for entry in new if entry["event_id"] in sent)
    return Confirmed(finding, normal, written, len(reviews) - len(new), len(new) - written)


def ignore(
    key: str, text: str | None = None, *, home: Path | None = None, events: Path | None = None
) -> bool:
    """Put `key` under `ignore` (and out of `confirmed`); False when it was there.
    RepeatError: `bad_key`, `text_mismatch` (`text` given and not the key's words)."""
    if not valid_key(key):
        raise RepeatError("bad_key")
    if text is not None:
        checked_text(key, text)
    with _held(home, CLI_WAIT) as waiting:
        data = settings(home)
        added = key not in data["ignore"]
        mine = _entry(change={"ignore": key})
        _post(home, mine)
        _boundary("outbox")
        apply_change(data, mine["settings"])
        _write_settings(home, data)
        _boundary("settings")
    _commit(home, [*waiting, mine], events, time.monotonic() + CLI_WAIT)
    return added


# Filling the index from the logs (`faildex findings --scan-prompts`) ------------------------


@dataclass
class Repeat:
    key: str
    text: str  # as first typed: shown on screen only, never written
    instructions: int
    sessions: int


def _since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def scan(
    claude: Path, days: int = 30, home: Path | None = None, events: Path | None = None
) -> tuple[int, list[Repeat]]:
    """Read the instructions people typed in the last `days` days from Claude Code's logs
    (`claude/*/*.jsonl`), add their keys to the index (ids only), and return (lines
    written, the repeats: keys seen in two or more instructions, most first). Left out as
    by the hook, and so are conversations run in a temporary folder and system lines."""
    from faildex.adapters.claude_code import _prompt_text, _records
    from faildex.eventlog import second
    from faildex.review import one_line

    since = _since(days)
    roots = temp_roots()
    found = settings(home)
    prefixes = agent_prefixes(home)  # read once for the whole scan
    rows: list[dict] = []
    texts: dict[str, str] = {}
    projects: dict[str, str | None] = {}
    try:
        files = sorted(p for p in Path(claude).glob("*/*.jsonl") if p.is_file())
    except OSError:
        files = []
    for path in files:
        done: set[str] = set()
        try:
            records = list(_records(path))
        except OSError:
            continue
        for _, record in records:
            text = _prompt_text(record)
            prompt, session = record.get("promptId"), record.get("sessionId")
            if text is None or not valid_id(prompt) or not valid_id(session) or prompt in done:
                continue
            done.add(prompt)
            ts = second(record.get("timestamp"))
            cwd = record.get("cwd")
            cwd = cwd if isinstance(cwd, str) and cwd else None  # a broken log line
            if record.get("isMeta") is True or ts is None or ts < since:
                continue
            if cwd is not None and under_temp(Path(cwd), roots):
                continue
            if excluded(text, home, found, prefixes):
                continue
            key = key_of(normalize(text))
            if key is None:
                continue
            if cwd not in projects:
                projects[cwd] = project_of(cwd)
            rows.append(line_of(key, f"{ev.AGENT}:{session}:{prompt}", session, ts, projects[cwd]))
            texts.setdefault(key, one_line(text))
    rows.sort(key=lambda r: (r["ts"], r["intent"]))
    written = remember(home, rows, events)
    by_key: dict[str, dict[str, str]] = {}
    for row in read_index(home):
        if row["key"] in texts:
            by_key.setdefault(row["key"], {})[row["intent"]] = str(row.get("session"))
    repeats = [
        Repeat(key, texts[key], len(intents), len(set(intents.values())))
        for key, intents in by_key.items()
        if len(intents) >= 2
    ]
    repeats.sort(key=lambda r: (-r.instructions, -r.sessions, r.text))
    return written, repeats
