"""`faildex review add` and `faildex findings`: reviews recorded by hand, and the findings
they raised, counted per instruction (contract sections 6, 7, 9 and 10).

A review is one `review` event in the event log: who reviewed (an agent with a model and a
round, or a person), which instruction it is about, and one or more findings, each a
single line with a key and a severity. The working state at that moment is kept as a
commit (failstate.snapshot) with one ref per finding key, so `faildex gate adopt` can
later check that a gate fails on that very state.

A finding's words live in the event log only. The graph keeps its key, its severity and
the id of the event that first raised it; `faildex findings` looks the words up here when
it shows them. Reviews never block anything: only a trusted gate does.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from faildex import eventlog, failstate
from faildex import events as ev
from faildex import fingerprint as fp

MAX_TEXT = 200
SEVERITIES = eventlog.SEVERITIES
HUMAN = "user"
# A gate is proposed once the same finding came back from people in this many instructions.
CANDIDATE_AT = 2
_KEY = re.compile(r"[0-9a-f]{16}")
_RECORDED_BY = re.compile(r"user|agent:\S+")
_SOURCE = re.compile(r".+:[0-9]+")
_END = " .!?。"


class ReviewError(ValueError):
    """A review that cannot be recorded; `usage` when the command line is at fault."""

    def __init__(self, message: str, usage: bool = False):
        super().__init__(message)
        self.usage = usage


# Findings ---------------------------------------------------------------------------------


def one_line(text: str) -> str:
    """`text` as one line: control characters become spaces, runs of blanks one space."""
    shown = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in text)
    return " ".join(shown.split())


def _normal(text: str) -> str:
    folded = " ".join(unicodedata.normalize("NFKC", one_line(text)).casefold().split())
    return folded.strip(_END)


def finding_key(text: str) -> str:
    """The first 16 hex digits of the sha256 of the line made normal: NFKC, casefolded,
    blanks as one space, no blanks or `.!?。` at either end."""
    return hashlib.sha256(_normal(text).encode("utf-8")).hexdigest()[:16]


def valid_key(value: str) -> bool:
    return bool(_KEY.fullmatch(value))


def findings_of(items: list[tuple[str, str]], severity: str, known: set[str]) -> list[dict]:
    """The findings of one review from the command line's (`text` | `key`, value) items,
    in order, each key once. `known` holds the keys the event log has (for `--same-as`)."""
    out: list[dict] = []
    seen: set[str] = set()
    for kind, value in items:
        if kind == "text":
            text = one_line(value)
            if not _normal(text):
                raise ReviewError("empty", usage=True)
            if len(text) > MAX_TEXT:
                raise ReviewError("long", usage=True)
            key, entry = finding_key(text), {"text": text}
        else:
            if not valid_key(value):
                raise ReviewError("bad_key", usage=True)
            if value not in known:
                raise ReviewError(value)
            key, entry = value, {}
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, **entry, "severity": severity})
    return out


# Which instruction ------------------------------------------------------------------------


@dataclass(frozen=True)
class Chosen:
    intent: str
    ts: str | None  # the instruction's time from its transcript line, if found


def transcript_folder(folder: Path) -> Path:
    """Claude Code's transcript folder for a working folder: every character that is not
    an ASCII letter or digit becomes `-`."""
    name = re.sub(r"[^A-Za-z0-9]", "-", str(folder))
    return Path.home() / ".claude" / "projects" / name


def _places(cwd: Path) -> list[tuple[Path, Path]]:
    """(working folder, its transcript folder) for this folder, its real path and its
    repository's top folder."""
    found: list[tuple[Path, Path]] = []
    for folder in (cwd, cwd.resolve(), fp.toplevel(cwd)):
        if folder is None:
            continue
        place = (Path(folder).resolve(), transcript_folder(folder))
        if place not in found:
            found.append(place)
    return found


def _folders(cwd: Path) -> list[Path]:
    found: list[Path] = []
    for _, where in _places(cwd):
        if where not in found:
            found.append(where)
    return found


def held_in(path: Path) -> Path | None:
    """The working folder a transcript's conversation was held in: the `cwd` Claude Code
    writes on its message lines (the first one found), as written."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                folder = row.get("cwd") if isinstance(row, dict) else None
                if isinstance(folder, str) and folder:
                    return Path(folder)
    except OSError:
        return None
    return None


def same_folder(a: Path | None, b: Path) -> bool:
    """Whether two paths name one folder: os.path.samefile when both exist (a file system
    that ignores case sees `Work` and `work` as one), else the same real path as the
    system compares names (normcase); a path that cannot be read (a NUL in it) is not.
    The rule PR-D uses for its transcripts."""
    if a is None:
        return False
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except (OSError, ValueError):
        return False


def newest_transcript(cwd: Path) -> Path | None:
    """The newest top-level transcript (by modification time) of a conversation held in
    this folder (or its repository's top folder). Two folders can share a transcript
    folder (`project.a` and `project_a` both become `project-a`), so a transcript counts
    only when the working folder written in it is the folder it was looked up for."""
    files = []
    for folder, where in _places(cwd):
        try:
            found = [p for p in where.glob("*.jsonl") if p.is_file()]
        except OSError:
            continue
        files += [p for p in found if p not in files and same_folder(held_in(p), folder)]
    if not files:
        return None
    return max(files, key=lambda p: (p.stat().st_mtime, str(p)))


def _prompts(path: Path) -> tuple[str, list]:
    """(conversation id, every instruction line of a transcript, in file order)."""
    from faildex.adapters.claude_code import read_transcript

    _, found = read_transcript(path)
    return found.conversation, sorted(found.prompts.values(), key=lambda p: p.line)


def _typed(path: Path) -> tuple[str, list]:
    """(conversation id, the instructions a person typed, in file order) of a transcript."""
    conversation, prompts = _prompts(path)
    return conversation, [p for p in prompts if p.kind == "typed"]


def recent(cwd: Path, back: int) -> Chosen:
    """The last instruction someone typed in this folder's newest conversation (`back`
    0), or the one before (`back` 1). ReviewError when there is no such instruction."""
    path = newest_transcript(cwd)
    if path is None:
        raise ReviewError("no_transcript")
    try:
        conversation, typed = _typed(path)
    except OSError as err:
        raise ReviewError("no_transcript") from err
    if len(typed) <= back:
        raise ReviewError("too_few")
    chosen = typed[-1 - back]
    iid = eventlog.intent_id(ev.AGENT, conversation, chosen.prompt_id)
    return Chosen(iid, eventlog.second(chosen.ts))


def given(intent: str, cwd: Path) -> Chosen:
    """An instruction named by id; its time from its transcript when one is found. Any
    instruction line counts here (a system line too), not only typed ones: the id says
    which."""
    parts = eventlog.split_intent(intent)
    if parts is None:
        raise ReviewError("bad_intent", usage=True)
    _, conversation, prompt_id = parts
    places = _folders(cwd) + [Path.home() / ".claude" / "projects" / "*"]
    for place in places:
        try:
            files = sorted(place.parent.glob(f"{place.name}/{glob.escape(conversation)}.jsonl"))
        except (OSError, ValueError):
            continue
        for path in files:
            try:
                _, prompts = _prompts(path)
            except OSError:
                continue
            for item in prompts:
                if item.prompt_id == prompt_id:
                    return Chosen(intent, eventlog.second(item.ts))
    return Chosen(intent, None)


# The finding state ------------------------------------------------------------------------


def finding_ref(key: str, commit: str) -> str:
    return f"{failstate.FINDINGS}{failstate.ref_part(key)}/{commit[:12]}"


def keep_state(root: Path, keys: list[str], ts: str) -> dict:
    """Commit the working state of `root` and make one ref per finding key, then prune the
    oldest finding refs past failstate.KEEP, all under the failure-state lock. Returns
    {"state_commit", "incomplete", "refs"}; no commit when the lock or git fails."""
    lock = failstate.LOCK.expanduser()
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with ev.locked(lock, failstate.LOCK_WAIT):
            state = failstate.snapshot(root, ts)
            commit = state["state_commit"]
            refs = [finding_ref(key, commit) for key in keys]
            for ref in refs:
                failstate.create_ref(root, ref, commit)
            failstate.prune(root, failstate.FINDINGS)
    except (ev.LockBusy, fp.FingerprintError, OSError, ValueError):
        return {"state_commit": None, "incomplete": False, "refs": []}
    return {"state_commit": commit, "incomplete": state["incomplete"], "refs": refs}


# Writing a review -------------------------------------------------------------------------


def events_inside(root: Path, events: Path) -> bool:
    """Whether the event log `events` is a file a state of `root` would hold: inside its
    working folder (not under .git) and not ignored by git. Such a state would carry the
    findings' words, which belong in the event log only."""
    path = Path(events).expanduser().resolve()
    try:
        rel = path.relative_to(Path(root).resolve())
    except ValueError:
        return False
    if not rel.parts or rel.parts[0] == ".git":
        return False
    done = fp.git(root, "check-ignore", "-q", "--", rel.as_posix(), check=False)
    return done.returncode != 0  # 0: ignored; 1: not; anything else: take it as not


def record(
    *,
    kind: str,
    reviewer: str,
    chosen: Chosen,
    findings: list[dict],
    cwd: Path,
    model: str | None = None,
    round_: int | None = None,
    source: str | None = None,
    recorded_by: str | None = None,
    snapshot: bool = True,
    events: Path | None = None,
) -> tuple[dict, dict]:
    """Keep the state (inside a git repository, unless `snapshot` is off) and append the
    `review` event. Returns (the event, the state). Nothing is written without findings."""
    if not findings:
        raise ReviewError("empty", usage=True)
    ts = ev.now()
    root = fp.toplevel(cwd)
    project = fp.project_hash(root) if root is not None else None
    state = {"state_commit": None, "incomplete": False, "refs": [], "why": None}
    if root is None:
        state["why"] = "no_repo"
    elif not snapshot:
        state["why"] = "no_snapshot"
    elif events_inside(root, events or eventlog.default_path()):
        raise ReviewError("events_inside")
    else:
        state = {**keep_state(root, [f["key"] for f in findings], ts), "why": None}
        if state["state_commit"] is None:
            state["why"] = "busy"
    fields = {
        "ts": ts,
        "kind": kind,
        "reviewer": reviewer,
        "intent": chosen.intent,
        "intent_ts": chosen.ts or ts,
        "project": project,
        "source": source,
        "recorded_by": recorded_by,
        "state_commit": state["state_commit"],
        "incomplete": state["incomplete"],
        "findings": findings,
    }
    if kind == "agent":
        fields |= {"model": model if model is not None else "", "round": round_}
    entry = ev.append(ev.event("review", **fields), events)
    return entry, state


def check_source(value: str | None) -> bool:
    return value is None or bool(_SOURCE.fullmatch(value))


def check_recorded_by(value: str | None) -> bool:
    return value is None or bool(_RECORDED_BY.fullmatch(value))


def known_keys(events: list[dict]) -> set[str]:
    return {f["key"] for e in events if e["event"] == "review" for f in e["findings"]}


# Findings in the store --------------------------------------------------------------------

_FINDINGS = "MATCH (f:Finding) RETURN properties(f) AS p"
_HUMAN = (
    "MATCH (r:HumanReview)-[:RAISED]->(f:Finding), (r)-[:REVIEWS]->(i:Intent) "
    "RETURN f.id AS key, i.id AS intent, i.ts AS ts"
)
_AGENT = (
    "MATCH (r:AgentReview)-[:RAISED]->(f:Finding), (r)-[:REVIEWS]->(i:Intent) "
    "RETURN f.id AS key, r.id AS review, i.ts AS ts"
)
_ADOPTED = (
    "MATCH (f:Finding)-[:PROMOTED_TO]->(g:Gate) "
    "RETURN f.id AS key, properties(g) AS g"
)


def _rows(db, query: str) -> list[dict]:
    try:
        return [dict(row) for row in db.execute(query)]
    except Exception:  # noqa: BLE001 - a store without these labels has none of them
        return []


def earliest_texts(events: list[dict]) -> dict[str, str]:
    """{finding key: the words of the earliest `review` event that has them}, in log
    order (eventlog.ordered), never by event id."""
    texts = eventlog.finding_texts(events)
    out: dict[str, str] = {}
    for event in eventlog.ordered(events):
        for item in event["findings"] if event["event"] == "review" else ():
            text = texts.get((event["event_id"], item["key"]))
            if text is not None:
                out.setdefault(item["key"], text)
    return out


def finding_text(events: list[dict], key: str, first: str | None = None) -> str | None:
    """The words shown for finding `key` (findings and gate adopt show the same): those
    of event `first` (the store's first_event) when the log still has them, else the
    earliest that remain; None when no event has them."""
    if first is not None:
        text = eventlog.finding_texts(events).get((first, key))
        if text is not None:
            return text
    return earliest_texts(events).get(key)


def _project_gates(root: Path | None):
    """(project hash, {gate id: Gate} of this project's gate file, the trust record), or
    None outside a repository. A gate file that is gone or not valid defines no gate: the
    project is still known, so its adopted gates show as changed, not as unchecked."""
    if root is None:
        return None
    from faildex import gate as gates

    try:
        defined = {gate.id: gate for gate in gates.load(root)}
    except (OSError, ValueError):
        defined = {}
    return fp.project_hash(root), defined, gates.read_trust()


def _proposed(root: Path | None, here) -> dict[str, list[str]]:
    """{finding key: ids of the gates in this project's gate file that come from it and
    are not trusted as they are now}."""
    if here is None:
        return {}
    from faildex import gate as gates

    project, defined, record_ = here
    found: dict[str, list[str]] = defaultdict(list)
    for gate in defined.values():
        if gate.origin == "finding" and not gates.is_trusted(record_, project, gate, root):
            found[gate.finding].append(gate.id)
    return found


def _now_trusted(gate_node: dict, root: Path | None, here) -> bool | None:
    """Whether an adopted Gate of the graph is trusted as it is now: None when that cannot
    be checked here (outside the repository, or a gate of another project)."""
    if here is None or gate_node.get("project") != here[0]:
        return None
    from faildex import gate as gates

    project, defined, record_ = here
    gate = defined.get(gate_node.get("name") or "")
    return gate is not None and gates.is_trusted(record_, project, gate, root)


def _gate_state(adopted: list[dict], proposed: list[str], root: Path | None, here) -> dict:
    """The state of a finding's gate: adopted (trusted as it is now, or on record only
    when that cannot be checked: `checked` False), changed (adopted, but its definition
    or files changed since, so it no longer runs), proposed, or none."""
    on_record = sorted(adopted, key=lambda g: (g.get("trusted_at") or "", g["id"]))
    trusted, changed = [], []
    for gate in on_record:
        now = _now_trusted(gate, root, here)
        (changed if now is False else trusted).append((gate, now))
    if trusted:
        last = trusted[-1][0]
        return {
            "state": "adopted",
            "gates": [g.get("name") or g["id"] for g, _ in trusted],
            "replay": last.get("replay"),
            "adopted_at": last["trusted_at"],
            "checked": all(now for _, now in trusted),
        }
    if changed:
        last = changed[-1][0]
        return {
            "state": "changed",
            "gates": [g.get("name") or g["id"] for g, _ in changed],
            "replay": last.get("replay"),
            "adopted_at": last["trusted_at"],
            "checked": True,
        }
    if proposed:
        return {"state": "proposed", "gates": sorted(proposed), "replay": None,
                "adopted_at": None, "checked": here is not None}  # fmt: skip
    return {"state": "none", "gates": [], "replay": None, "adopted_at": None,
            "checked": here is not None}  # fmt: skip


def collect(db, events: list[dict], root: Path | None) -> list[dict]:
    """One row per Finding in the store: its text (from the event log), severity, the
    instructions people raised it in, the agent reviews that did, when it was seen, and
    the state of its gate. Sorted: gate gaps, then candidates, then the rest; within each
    the most instructions first, then the latest."""
    human: dict[str, dict[str, str | None]] = defaultdict(dict)
    for row in _rows(db, _HUMAN):
        human[row["key"]][row["intent"]] = row["ts"]
    agent: dict[str, dict[str, str | None]] = defaultdict(dict)
    for row in _rows(db, _AGENT):
        agent[row["key"]][row["review"]] = row["ts"]
    adopted: dict[str, list[dict]] = defaultdict(list)
    for row in _rows(db, _ADOPTED):
        gate = row["g"] or {}
        if gate.get("finding") == row["key"] and gate.get("trusted_at"):
            adopted[row["key"]].append(gate)
    texts, earliest = eventlog.finding_texts(events), earliest_texts(events)
    here = _project_gates(root)
    proposed = _proposed(root, here)
    rows = []
    for node in _rows(db, _FINDINGS):
        props = node["p"] or {}
        key = props.get("id")
        if not isinstance(key, str):
            continue
        text = texts.get((props.get("first_event"), key)) or earliest.get(key)
        times = [t for t in [*human[key].values(), *agent[key].values()] if t]
        if props.get("first_seen"):
            times.append(props["first_seen"])
        state = _gate_state(adopted[key], proposed.get(key, []), root, here)
        working = state["state"] == "adopted"
        people = len(human[key])
        gap = working and any((t or "") > state["adopted_at"] for t in human[key].values())
        rows.append(
            {
                "key": key,
                "text": text,
                "severity": props.get("severity"),
                "human_instructions": people,
                "agent_reviews": len(agent[key]),
                "first_seen": min(times) if times else None,
                "last_seen": max(times) if times else None,
                "gate": state,
                "candidate": people >= CANDIDATE_AT and not working,
                "gap": gap,
            }
        )
    rows.sort(key=lambda r: r["key"])
    rows.sort(key=lambda r: r["last_seen"] or "", reverse=True)
    rows.sort(key=lambda r: (not r["gap"], not r["candidate"], -r["human_instructions"]))
    return rows
