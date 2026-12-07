"""The requirement list of a long or listed instruction (contract v5.1 sections 4 and F).

An instruction of 200 characters or more, or with two or more lines that start like a
list item (`-`, `*`, `•`, `1.` to `99.`, `①` to `⑳`), is told on UserPromptSubmit to
write its requirements to `~/.faildex/asks/<conversation id>/<prompt id>.json`:

    {"items": [{"id": "R1", "text": "...", "status": "todo|done|narrowed|dropped",
                "note": "..."}]}

The agent writes that file; faildex only reads it, so the instruction's words never pass
through faildex. At Stop the list is checked, in this order, and the first reason that
holds blocks the final answer:

- asks_missing: no file, a file that is not JSON, or no `items` list, when no list with
  ids was found earlier in the instruction (after one was, it is asks_removed)
- asks_invalid: 1 to 50 items, each with a unique id `R<1-2 digits>`, one of the four
  statuses, a one-line `text` of at most 120 characters, and a `note` of at most 200
  characters (required when narrowed or dropped); anything else
- asks_removed: an id the list had at the first Stop that found a list is gone (its
  well-formed ids count even when other fields were out of format)
- asks_open: an item still `todo`
- asks_silent: an item narrowed or dropped that the final answer does not own up to: a
  line of the answer must hold its id (R2 is not R20) and one of OWNED (`narrowed`,
  `dropped`, `skipped`, `omitted`, `reduced`, `줄임`, `줄였`, `줄여`, `축소`, `뺌`, `뺐`,
  `빼고`, `제외`, `생략`)

At Stop a missing list blocks once: when it is still missing at the next Stop the answer
goes (escaped, `missing`), since the session may not be allowed to write there. A list
that was there and is gone is no missing list: its ids were removed.

The same instructions are left out as from the repeat index (repeat.excluded). A
conversation or prompt id outside `[A-Za-z0-9_-]{1,80}` gets no list (it names a file).
FAILDEX_ASKS=0 turns it off. Lists older than KEEP_DAYS are removed on UserPromptSubmit.

Limits: an item marked `done` that was not done, and a list the agent wrote without an
item from the start, are not caught here; the person's next request is, by the repeat
index. In plan mode no list is asked for.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from faildex import repeat

SWEEP_TIME = 0.2  # seconds a UserPromptSubmit gives the sweep of old lists at most
ASKS_DIR = "asks"
LONG = 200
LISTED = 2
MAX_ITEMS = 50
MAX_TEXT = 120
KEEP_DAYS = 7
STATUSES = ("todo", "done", "narrowed", "dropped")
OWNED = (
    "narrowed", "dropped", "skipped", "omitted", "reduced",
    "줄임", "줄였", "줄여", "축소", "뺌", "뺐", "빼고", "제외", "생략",
)  # fmt: skip
MAX_NOTE = 200
LIST_LIMIT = 1024 * 1024
_MARK = re.compile(r"^\s*(?:[-*•](?:\s|$)|[1-9][0-9]?\.(?:\s|$)|[①-⑳])")
_ITEM_ID = re.compile(r"R[0-9]{1,2}")
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_OWNED = re.compile("|".join(re.escape(word) for word in OWNED), re.IGNORECASE)


def enabled() -> bool:
    return os.environ.get("FAILDEX_ASKS") != "0"


def valid_ids(session: object, prompt: object) -> bool:
    return all(isinstance(v, str) and _FILE_ID.fullmatch(v) for v in (session, prompt))


def listed_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if _MARK.match(line))


def is_target(text: object, home: Path | None = None) -> bool:
    """Whether an instruction gets a requirement list (contract section 4)."""
    if not (enabled() and isinstance(text, str)) or repeat.excluded(text, home):
        return False
    return len(text) >= LONG or listed_lines(text) >= LISTED


def list_path(session: str, prompt: str, home: Path | None = None) -> Path:
    return repeat.faildex_home(home) / ASKS_DIR / session / f"{prompt}.json"


def instruction(path: Path) -> str:
    """What the agent is told on UserPromptSubmit (contract section 4), word for word."""
    return (
        "[faildex asks] This instruction has several requirements. Before you finish, "
        f"write them to {path} as JSON: "
        '{"items":[{"id":"R1","text":"<one line, at most 120 characters>",'
        '"status":"todo|done|narrowed|dropped",'
        '"note":"<why, if narrowed or dropped; at most 200 characters>"}]}. Update the '
        "statuses before your final "
        "answer. If you narrowed or dropped any item, name its id and say so in your final "
        'answer. Write each one on its own line, like "R2: dropped - <why>".'
    )


def sweep(
    home: Path | None = None,
    days: int = KEEP_DAYS,
    now: float | None = None,
    deadline: float | None = None,
) -> int:
    """Remove lists older than `days` days and the conversation folders left empty; how
    many were removed. Stops at `deadline` (time.monotonic()), what is left waiting for
    the next sweep (PR #82 round 3, K3). Never raises."""
    removed = 0
    edge = (time.time() if now is None else now) - days * 86400
    top = repeat.faildex_home(home) / ASKS_DIR

    def late() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    try:
        folders = []
        for path in top.iterdir():
            if late():
                break
            if path.is_dir() and not path.is_symlink():
                folders.append(path)
    except OSError:
        return 0
    for folder in folders:
        if late():
            break
        gone = 0
        try:
            for item in folder.iterdir():
                if late():
                    break
                if item.suffix == ".json" and item.is_file() and item.stat().st_mtime < edge:
                    item.unlink()
                    gone += 1
            if gone:
                folder.rmdir()  # only when that left it empty
        except OSError:
            pass
        removed += gone
    return removed


@dataclass(frozen=True)
class Verdict:
    reason: str  # asks_missing, asks_invalid, asks_removed, asks_open or asks_silent
    items: tuple[str, ...]  # the ids it is about (none for asks_missing)


def digest(path: Path) -> str | None:
    """The sha256 of the list file as it is now; None when it cannot be read."""
    try:
        return hashlib.sha256(repeat.read_small(path, LIST_LIMIT)).hexdigest()
    except repeat.TooLarge:
        return "too-big"
    except OSError:
        return None


def read_items(path: Path) -> list | None:
    """The `items` list of the file; None when there is no file, no JSON or no list."""
    try:
        data = repeat.read_small_json(path, LIST_LIMIT)
    except (OSError, ValueError, RecursionError):  # a list nested too deep is no list
        return None
    items = data.get("items") if isinstance(data, dict) else None
    return items if isinstance(items, list) and items else None


def _problems(items: list) -> list[str]:
    """The items that break the format, by id (or `#<place>` when the id is no good)."""
    bad: list[str] = []
    seen: set[str] = set()
    if len(items) > MAX_ITEMS:
        bad.append(f"more than {MAX_ITEMS} items")
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            bad.append(f"#{n}")
            continue
        item_id, status, text, note = (item.get(k) for k in ("id", "status", "text", "note"))
        good_id = isinstance(item_id, str) and _ITEM_ID.fullmatch(item_id) is not None
        name = item_id if good_id and item_id not in seen else f"#{n}"
        ok = (
            good_id
            and item_id not in seen
            and status in STATUSES
            and isinstance(text, str)
            and text.strip() != ""
            and len(text) <= MAX_TEXT
            and "\n" not in text
            and "\r" not in text
            and (note is None or (isinstance(note, str) and len(note) <= MAX_NOTE))
            and (
                status not in ("narrowed", "dropped")
                or (isinstance(note, str) and note.strip() != "")
            )
        )
        if good_id:
            seen.add(item_id)
        if not ok:
            bad.append(name)
    return bad


def owned_up(item_id: str, message: str) -> bool:
    """Whether a line of the final answer holds `item_id` (R1 is not R10) and one of
    the words of OWNED."""
    mark = re.compile(r"(?<![0-9A-Za-z])" + re.escape(item_id) + r"(?![0-9A-Za-z])")
    return any(mark.search(line) and _OWNED.search(line) for line in message.splitlines())


def first_ids(path: Path) -> list[str] | None:
    """The well-formed ids (`R1` to `R99`) of the list as it is, in order, once each,
    even when other fields are out of format: what a later list may not drop. None when
    there is no list or no such id."""
    items = read_items(path)
    if items is None:
        return None
    found: list[str] = []
    for item in items:
        item_id = item.get("id") if isinstance(item, dict) else None
        if isinstance(item_id, str) and _ITEM_ID.fullmatch(item_id) and item_id not in found:
            found.append(item_id)
    return found[:MAX_ITEMS] or None  # a list may hold no more (PR #82 round 2, H8)


def event_items(items) -> list[str]:
    """The ids an event may carry (`R1` to `R99`): a place (`#3`) or the too-many line of
    asks_invalid stays in the block text only (eventlog keeps `items` of ids only)."""
    return [item for item in items if isinstance(item, str) and _ITEM_ID.fullmatch(item)]


def check(path: Path, message: str, first: list[str] | None = None) -> Verdict | None:
    """The first reason the list blocks the final answer `message`; None when it passes.
    `first` holds the ids the list had at the first Stop of the instruction."""
    items = read_items(path)
    if items is None:  # a list whose ids were seen and is gone now removed them all (H5)
        return Verdict("asks_removed", tuple(first)) if first else Verdict("asks_missing", ())
    bad = _problems(items)
    if bad:
        return Verdict("asks_invalid", tuple(bad))
    ids = {item["id"] for item in items}
    gone = [item_id for item_id in (first or []) if item_id not in ids]
    if gone:
        return Verdict("asks_removed", tuple(gone))
    open_ = [item["id"] for item in items if item["status"] == "todo"]
    if open_:
        return Verdict("asks_open", tuple(open_))
    silent = [
        item["id"]
        for item in items
        if item["status"] in ("narrowed", "dropped") and not owned_up(item["id"], message)
    ]
    if silent:
        return Verdict("asks_silent", tuple(silent))
    return None


def why(verdict: Verdict, path: Path) -> str:
    """One line of the block text: the reason and the ids, never an item's words."""
    ids = ", ".join(verdict.items)
    head = f"requirement list ({verdict.reason}): "
    if verdict.reason == "asks_missing":
        return head + (
            f"{path} is missing, not valid JSON, or has no items. Write it as asked at the "
            "start of this instruction."
        )
    if verdict.reason == "asks_invalid":
        return head + (
            f"not in the asked format: {ids}. Each item needs a unique id R1 to R99, a status "
            f"(todo, done, narrowed, dropped), a one-line text of at most {MAX_TEXT} "
            f"characters, and a note of at most {MAX_NOTE} characters when narrowed or dropped."
        )
    if verdict.reason == "asks_removed":
        return head + f"items gone from the list: {ids}. Put them back with their status."
    if verdict.reason == "asks_open":
        return head + (
            f"still todo: {ids}. Do them, or mark them narrowed or dropped with a note and "
            "say so in your final answer."
        )
    return head + (
        f"narrowed or dropped but not said in your final answer: {ids}. For each, write a "
        'line like "R2: dropped - <why>".'
    )
