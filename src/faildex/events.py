"""Writing faildex's event log, `~/.faildex/events.jsonl`: one JSON object per line.

The hook (a notice after a failure, the Stop gate's events) and the CLI (`faildex gate
trust`) append here. `faildex ingest` reads it (event_id removes duplicates, and the order
is `(ts, stop_seq, event_id)`, never the order of the lines).

No event holds a gate's output, an instruction or a report: only ids, hashes,
signatures and project-relative paths. Each line is written under a lock; a file that
does not end with a newline (a writer cut off) gets one first, so lines never join.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

EVENTS = Path("~/.faildex/events.jsonl")
AGENT = "claude-code"
# How long a writer waits for the lock, in seconds.
LOCK_WAIT = 5.0


def path_of(path: Path | None = None) -> Path:
    return (path or EVENTS).expanduser()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def event(name: str, **fields) -> dict:
    """A new event: `v`, `event`, a fresh `event_id`, `ts` (now unless given), the fields."""
    found = {"v": 1, "event": name, "event_id": uuid.uuid4().hex, "ts": now()}
    found.update(fields)
    return found


class LockBusy(OSError):
    pass


def lock_beside(path: Path) -> Path:
    """The lock file of `path`: `.<name>.lock` beside its real path (links followed)."""
    real = Path(path).expanduser().resolve()
    return real.with_name(f".{real.name}.lock")


def locked(lock: Path, wait: float = LOCK_WAIT):
    """`locks.held(lock)` waiting at most `wait` seconds; raises LockBusy past that."""
    return _locked(lock, wait)


def _locked(lock: Path, wait: float):
    """`locks.held` without blocking past `wait` seconds (LockBusy then)."""
    from contextlib import ExitStack

    from faildex.locks import held

    end = time.monotonic() + wait
    while True:
        stack = ExitStack()
        got = stack.enter_context(held(lock, wait=False))
        if got:
            return stack
        stack.close()
        if time.monotonic() >= end:
            raise LockBusy(f"{lock} is held by another process")
        time.sleep(0.02)


def append(entry: dict, path: Path | None = None, wait: float = LOCK_WAIT) -> dict:
    """Append one event (made with `event`, or any dict: missing `v`, `event_id`, `ts` are
    filled) as one line, waiting at most `wait` seconds for the lock. A new file is the
    owner's only (0o600). Raises OSError (LockBusy past the wait) when it is not written."""
    entry = {"v": 1, "event_id": uuid.uuid4().hex, "ts": now(), **entry}
    target = path_of(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    with _locked(lock_beside(target), wait):
        fd = os.open(
            target, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600
        )
        try:
            size = os.fstat(fd).st_size
            if size:
                os.lseek(fd, size - 1, os.SEEK_SET)
                if os.read(fd, 1) != b"\n":
                    line = b"\n" + line
            os.write(fd, line)
        finally:
            os.close(fd)
    return entry


def session_fields(payload: dict) -> dict:
    """The fields of an event that happened in a Claude Code session."""

    def text(name: str):
        value = payload.get(name)
        return value if isinstance(value, str) else None

    return {
        "agent": AGENT,
        "session_id": text("session_id"),
        "prompt_id": text("prompt_id"),
        "permission_mode": text("permission_mode"),
    }
