"""The template hints of a store, kept beside it in `<store>-hints.json`.

The store keeps no output text, so the words an automatic rule is made of (the tool,
where in its arguments, the names it accepts: `autorule.hint_of`) are read while the
logs are, and kept here, one entry per failed call, keyed like the store's `Call`.

An ingest that reads every default log folder rebuilds the file from nothing. An
ingest of named sources only adds to the store, so it carries the earlier hints over,
but only when they were complete and made for the very store it writes over (the
store's fingerprint, as `index.fingerprint`); a call it read again replaces its old
hint or loses it. Otherwise the file says `complete: false`. A file that is not
complete, or whose fingerprint is not the store's, is not used: the automatic picks
then ask for a full `faildex ingest`.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

HINTS_VERSION = 1
TEMPLATES = frozenset(["glob", "equals", "field", "variant", "missing", "ref"])


def beside(store: Path) -> Path:
    """Where the hints of a store are kept: next to it (symlinks resolved), as its index."""
    store = Path(store).resolve()
    return store.parent / f"{store.name}-hints.json"


def _entry_ok(entry) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("template") in TEMPLATES
        and all(isinstance(entry.get(k), str) for k in ("tool", "location", "conversation"))
        and isinstance(entry.get("tokens"), list)
        and all(isinstance(token, str) for token in entry["tokens"])
        and (entry.get("ts") is None or isinstance(entry.get("ts"), str))
    )


def load(store: Path) -> dict | None:
    """The hints file of a store as written, or None when it is missing or damaged."""
    try:
        data = json.loads(beside(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (
        isinstance(data, dict)
        and data.get("version") == HINTS_VERSION
        and isinstance(data.get("store_fp"), str)
        and isinstance(data.get("complete"), bool)
        and isinstance(data.get("hints"), dict)
        and all(_entry_ok(entry) for entry in data["hints"].values())
    ):
        return None
    return data


def usable(store: Path, fingerprint: str | None) -> dict | None:
    """The hints of the store whose fingerprint was `fingerprint`, or None when they cannot
    be trusted: no file, a file an ingest left incomplete, or one made for another state
    of the store.

    The caller reads the fingerprint first, then this, then the store, then the
    fingerprint again: if it is still the same, hints and store are of one generation.
    Reading the fingerprint only after the hints would let an ingest swap the store in
    between and pair old hints with a new store."""
    data = load(store)
    if (
        data is None
        or fingerprint is None
        or not data["complete"]
        or data["store_fp"] != fingerprint
    ):
        return None
    return data["hints"]


def merge(
    old: dict | None, pre_fp: str | None, found: dict, reread: set[str], full: bool
) -> tuple[dict, bool]:
    """(hints, complete) after an ingest that found `found` among the calls `reread`.

    `old` is the hints file before the ingest and `pre_fp` the fingerprint of the store
    it writes over (None when there was no store). A full ingest starts over; so does
    the first ingest into a new store. An ingest of named sources carries `old` over
    only when it is complete and made for that store.
    """
    if full or pre_fp is None:
        return dict(found), True
    kept = old["hints"] if old is not None else {}
    merged = {key: entry for key, entry in kept.items() if key not in reread} | found
    complete = old is not None and old["complete"] and old["store_fp"] == pre_fp
    return merged, complete


def write(path: Path, store_fp: str, complete: bool, hints: dict) -> None:
    """Write the hints file so that a reader sees the old file or the new one."""
    from faildex.index import _replace

    data = {
        "version": HINTS_VERSION,
        "store_fp": store_fp,
        "complete": complete,
        "hints": dict(sorted(hints.items())),
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        _replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
