"""The synthetic scenario: invented sessions of a made-up project, shipped with faildex.

`data/` holds five Claude Code transcripts and one event log that `generate.py` writes
(fixed ids and times; a test checks the committed files are its output). Nothing in them
comes from anyone's real sessions. They show the whole loop on a store of their own: a
command failure and its notice, a gate failure caught before the report, one finding
raised in three instructions, a gate adopted from it, and that gate failing again later,
once caught and once escaped.

The scenario never touches the public `store/` or its numbers. The first command that
needs it (`faildex demo`, a `--scenario` option) loads the files into a small store in
the cache folder, named after their content (`store`); `python -m faildex.scenario` (and
`make scenario-store`) builds it and prints what it holds.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import unicodedata
from dataclasses import replace
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
TRANSCRIPTS = "claude/tidepool"
EVENTS = "events.jsonl"
BUILD = 1  # bump when the way the store is built changes, so old caches are not read

# The made-up project's hash (contract section 1 makes it from a git folder; there is none).
PROJECT = hashlib.sha256(b"faildex synthetic scenario: tidepool").hexdigest()[:12]
CONVERSATIONS = (
    "5c3e4a10-0d6e-4f4b-9a51-1a2b3c4d5e01",
    "5c3e4a10-0d6e-4f4b-9a51-1a2b3c4d5e02",
    "5c3e4a10-0d6e-4f4b-9a51-1a2b3c4d5e03",
    "5c3e4a10-0d6e-4f4b-9a51-1a2b3c4d5e04",
    "5c3e4a10-0d6e-4f4b-9a51-1a2b3c4d5e05",
)
FINDING = "The Korean README was not updated along with the English one"
# What the scenario's gates print when they fail: shown (never stored), as a Stop shows it.
OUTPUTS = {
    "tests": (
        "FAILED tests/test_list.py::test_until_filters - AssertionError: assert 0 == 2\n"
        "1 failed, 12 passed in 0.31s\n"
    ),
    "readme-ko": (
        "error: README.ko.md is missing options that README.md documents\n"
        "  missing: --format\n"
    ),
}
# The instruction `faildex demo` and the docs show the chain of: every step is in it.
SHOWN = 1
# The instruction whose first Stop the demo shows the block of (the escaped one).
BLOCKED = 4


def _finding_key(text: str) -> str:
    """The finding key of contract section 1 (NFKC, casefolded, blanks as one space, no
    blanks or `.!?。` at either end; sha256, 16 hex digits)."""
    shown = " ".join("".join(" " if unicodedata.category(c) == "Cc" else c for c in text).split())
    folded = " ".join(unicodedata.normalize("NFKC", shown).casefold().split())
    return hashlib.sha256(folded.strip(" .!?。").encode("utf-8")).hexdigest()[:16]


FINDING_KEY = _finding_key(FINDING)


def events_path() -> Path:
    return DATA / EVENTS


def intent(n: int) -> str:
    """The instruction id of conversation `n`'s first instruction (0-based)."""
    from faildex.adapters.claude_code import read_transcript

    conv = CONVERSATIONS[n]
    _, transcript = read_transcript(DATA / TRANSCRIPTS / f"{conv}.jsonl")
    first = min(transcript.prompts.values(), key=lambda p: p.line)
    return f"claude-code:{conv}:{first.prompt_id}"


def files() -> list[Path]:
    return sorted(p for p in DATA.rglob("*") if p.is_file())


def digest() -> str:
    """What names the cached store: the scenario's files, faildex's version, BUILD."""
    from faildex import __version__

    h = hashlib.sha256(f"{__version__}\n{BUILD}\n".encode())
    for path in files():
        h.update(path.relative_to(DATA).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def _pointer(path: str) -> str:
    """A transcript's place as a pointer relative to the scenario (never a local path)."""
    return "scenario/" + Path(path).resolve().relative_to(DATA).as_posix()


def read() -> tuple[list, list, list]:
    """(records, transcripts, events) of the scenario, with relative pointers."""
    from faildex.adapters import claude_code
    from faildex.eventlog import read_events

    records, transcripts = [], []
    for found, transcript in claude_code.read_transcripts(DATA / "claude"):
        records += [replace(r, source_path=_pointer(r.source_path)) for r in found]
        transcript.path = _pointer(transcript.path)
        transcript.prompts = {
            pid: replace(p, source_path=_pointer(p.source_path))
            for pid, p in transcript.prompts.items()
        }
        transcripts.append(transcript)
    return records, transcripts, read_events(events_path())


def build(out: Path) -> None:
    """Load the scenario into a new store at `out` (an empty or missing folder)."""
    import relate

    from faildex import projection
    from faildex.schema import ingest
    from faildex.store import mark_store

    records, transcripts, events = read()
    db = relate.connect(str(out))
    try:
        ingest(db, records)
        projection.write(db, records, transcripts, events)
        db.commit()
        db.flush()
    finally:
        db.close()
    mark_store(out)


def store() -> Path:
    """The scenario's store in the cache folder, built the first time it is needed (in a
    folder of this process's own, then moved in place, so two first runs cannot trip each
    other). Raises `CacheUnwritable` when no cache folder can take it."""
    from faildex.store import CacheUnwritable, _cache_roots, _own_folder, remove_tree

    name = f"scenario-{digest()}"
    problems = []
    for n, root in enumerate(_cache_roots()):
        target = root / name
        try:
            if n:  # the spare folder in the temporary folder: this user's alone
                root.mkdir(mode=0o700, exist_ok=True)
                if not _own_folder(root):
                    problems.append(f"{root}: not a folder of this user's own")
                    continue
            if (target / "manifest.json").is_file():
                return target
            root.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=f".{name}.tmp-", dir=root))
            try:
                build(work)
                try:
                    work.rename(target)
                except OSError:
                    if not (target / "manifest.json").is_file():
                        shutil.rmtree(target, ignore_errors=True)
                        work.rename(target)
            finally:
                if work.exists():
                    remove_tree(work)
            return target
        except OSError as err:
            problems.append(f"{root}: {err.strerror or err}")
    from faildex.i18n import t

    raise CacheUnwritable(t("err.scenario_unwritable", problems="; ".join(problems)))


def snapshot(db) -> dict:
    """Every node and relationship of a store, in a fixed order (to compare two builds)."""
    nodes = sorted(
        (tuple(sorted(r["l"])), sorted((k, repr(v)) for k, v in r["p"].items()))
        for r in db.execute("MATCH (n) RETURN labels(n) AS l, properties(n) AS p")
    )
    links = sorted(
        (r["t"], r["a"], r["b"])
        for r in db.execute(
            "MATCH (a)-[r]->(b) RETURN type(r) AS t, coalesce(a.id, a.sig, a.template, a.name) "
            "AS a, coalesce(b.id, b.sig, b.template, b.name) AS b"
        )
    )
    return {"nodes": nodes, "relationships": links}


def counts(db) -> dict[str, int]:
    """Nodes per label and relationships per type."""
    out: dict[str, int] = {}
    for row in db.execute("MATCH (n) RETURN labels(n) AS l, count(n) AS n"):
        for label in row["l"]:
            out[label] = out.get(label, 0) + row["n"]
    for row in db.execute("MATCH ()-[r]->() RETURN type(r) AS t, count(r) AS n"):
        out[f"[:{row['t']}]"] = out.get(f"[:{row['t']}]", 0) + row["n"]
    return dict(sorted(out.items()))


# --- what the demo and the docs show -------------------------------------------------------


def block_example(db) -> str:
    """The text the agent read when the Stop gate blocked it in the scenario's headless
    run: `gatehook.block_text` with the scenario store's gate record (as the hook index
    holds it) and the gate output the scenario's gate printed."""
    from faildex import gate as gates
    from faildex.adapters.claude_code import read_transcript
    from faildex.eventlog import read_events
    from faildex.gatehook import block_text
    from faildex.index import gate_records

    conv = CONVERSATIONS[BLOCKED]
    failed = next(
        e for e in read_events(events_path())
        if e["event"] == "gate_failed" and e["session_id"] == conv
    )
    _, transcript = read_transcript(DATA / TRANSCRIPTS / f"{conv}.jsonl")
    started = transcript.prompts[failed["prompt_id"]].ts.replace(".000Z", "Z")
    run = gates.Run(outcome="fail", exit_code=failed["exit_code"], sig=failed["sig"],
                    sig_kind=failed["sig_kind"], output=OUTPUTS[failed["gate"]])
    state = {"session_id": conv, "prompt_id": failed["prompt_id"], "project": PROJECT,
             "ts": started}
    confirmed = gates.Confirmed(verdict="fail", runs=[run, run])
    return block_text(1, [(failed["gate"], confirmed)], [], gate_records(db), state)


def chain_example(db) -> str:
    from faildex import intents
    from faildex.eventlog import finding_texts

    return intents.render_show(intents.chain(db, intent(SHOWN)), finding_texts(events_path()))


def repeats_example(db) -> str:
    from faildex import intents

    return intents.render_repeats(intents.repeats(db), False)


def main() -> int:
    from faildex.store import open_store

    path = store()
    db = open_store(path)
    try:
        found = counts(db)
    finally:
        db.close()
    print(f"synthetic scenario store: {path}")
    for name, n in found.items():
        print(f"  {name:<16} {n:>4}")
    return 0
