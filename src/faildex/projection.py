"""Instructions that failed, gate failures and review findings, into the graph
(contract section 10). Called only by `faildex ingest` on a private store.

New nodes (no raw text in any of them):
    Intent       id = "<agent>:<conversation id>:<prompt id>"  an instruction that failed
    LoopStyle    id = in / on / out / unknown                  how the person worked
    Gate         id = "<project hash>:<gate id>"               a deterministic check
                 id = "user:<id>"                              a report gate (no project)
                 id = "builtin:asks", name "asks"              the requirement-list check
    GateFailure  id = "<intent>:<gate key>"                    that gate failing in that instruction
    AgentReview  id = "<intent>:agent:<reviewer>:<round>"      an agent review that raised findings
    HumanReview  id = "<intent>:human:<event id>"              a person's review that did
    Reviewer     id = "agent:<name>" / "human:<name>"
    Finding      id = finding key                              an intent failure: key and severity only

Relationships:
    (Session)-[:HAS_INTENT]->(Intent)   (Call {ok:false})-[:DURING]->(Intent)
    (Intent)-[:WORKED_IN]->(LoopStyle)
    (GateFailure)-[:OF]->(Gate)  (GateFailure)-[:FOR]->(Intent)  (GateFailure)-[:FAILED_WITH]->(ErrorSig)
    (AgentReview|HumanReview)-[:REVIEWS]->(Intent)  -[:BY]->(Reviewer)  -[:RAISED]->(Finding)
    (Finding)-[:PROMOTED_TO]->(Gate)

The requirement-list events (`asks_blocked`, `asks_caught`, `asks_escaped`) are the Stop
events of the built-in gate `builtin:asks`: they make its gate failures as `gate_failed`,
`gate_caught` and `gate_escaped` make a gate's, the reason a block gave as the signature
(kind `asks`). A report gate's events carry `project` null and make the gate `user:<id>`.
`prompt_repeat` and `correction_candidate` make no node.

Only failures make nodes: an instruction gets an Intent only with a failed call, a
`gate_failed` or a `review`. A gate that only passed, a review without findings and an
instruction that only succeeded leave nothing.

The projection is computed from the whole event file each time, and the nodes it
touches are rewritten whole, so line order, repeats and split loads give one graph.
A run that did not read the transcripts keeps what they gave (an Intent's transcript
fields, `HAS_INTENT`, `DURING`, `WORKED_IN`) and fills only what is empty; a run that
did not read the event file leaves the event nodes alone.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from faildex.eventlog import (
    ASKS_STOP_EVENTS,
    SEVERITIES,
    STOP_EVENTS,
    intent_id,
    ordered,
    second,
    split_intent,
    storable,
)
from faildex.loop import LOOP_RULE, call_loop, classify, config_hash
from faildex.schema import _check_pointer, _run

LABELS = (
    "Intent",
    "LoopStyle",
    "Gate",
    "GateFailure",
    "AgentReview",
    "HumanReview",
    "Reviewer",
    "Finding",
)
_TRANSCRIPT_FIELDS = (
    "kind",
    "prompt_sha256",
    "source_path",
    "source_line",
    "entrypoint",
    "sidechain",
    "prefix_match",
    "loop_config",
)
_RANK = {severity: n for n, severity in enumerate(SEVERITIES)}  # lower is higher


def ensure_schema(db) -> None:
    """Key constraints of the new labels: made here, on the private ingest path only, so
    `build-store` and the committed `store/` never get them."""
    for label in LABELS:
        db.execute(
            f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS "
            f"FOR (n:{label}) REQUIRE n.id IS UNIQUE"
        )


def _rows(db, query: str, rows: list[dict]) -> list[dict]:
    out = []
    for i in range(0, len(rows), 2000):
        out += [dict(row) for row in db.execute(query, {"rows": rows[i : i + 2000]})]
    return out


# --- calls -------------------------------------------------------------------------


def _prompt_map(transcripts: Iterable) -> dict[tuple[str, str], tuple]:
    """(conversation, prompt id) -> (Prompt, from a subagent's transcript): the first line
    of a transcript that is not a subagent's, else the first of a subagent's."""
    found: dict[tuple[str, str], tuple] = {}
    for t in transcripts:
        for prompt in t.prompts.values():
            key = (t.conversation, prompt.prompt_id)
            rank = (t.sidechain, prompt.source_path, prompt.line)
            if key not in found or rank < found[key][2]:
                found[key] = (prompt, t.sidechain, rank)
    return {key: (prompt, side) for key, (prompt, side, _) in found.items()}


def _call_rows(records, by_session, prompts) -> list[dict]:
    rows = []
    for r in records:
        tool_use_id = None
        if r.agent != "claude-code" or r.session_id not in by_session:
            style = "unknown"
        else:
            t = by_session[r.session_id]
            meta = t.calls.get(r.seq)
            prompt_id = meta.prompt_id if meta else None
            tool_use_id = meta.tool_use_id if meta and not r.ok else None
            tool_use_id = tool_use_id if storable(tool_use_id) else None
            known = prompts.get((t.conversation, prompt_id)) if prompt_id else None
            prompt = known[0] if known else None
            entrypoint = (meta.entrypoint if meta else None) or (prompt.entrypoint if prompt else None)
            inner = classify(
                entrypoint=entrypoint,
                prefix_match=prompt.prefix_match if prompt else False,
                permission_mode=meta.permission_mode if meta else None,
            )
            style = call_loop(r.agent, sidechain=t.sidechain, prompt_id=prompt_id, style=inner)
        rows.append({"call_key": r.call_key, "loop": style, "tool_use_id": tool_use_id})
    return rows


_CALL_EXTRAS = """
UNWIND $rows AS row
MATCH (c:Call {id: row.call_key})
SET c.loop = row.loop, c.tool_use_id = row.tool_use_id
"""

_NOTICED = """
MATCH (c:Call)
WHERE c.ok = false AND c.tool_use_id IS NOT NULL AND c.tool_use_id IN $ids
SET c.noticed = true
"""

# --- instructions ------------------------------------------------------------------

_EXISTING = """
UNWIND $rows AS row
MATCH (i:Intent {id: row.id})
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
RETURN i.id AS id, properties(i) AS p, l.id AS loop
"""

_INTENTS = """
UNWIND $rows AS row
MERGE (i:Intent {id: row.id})
SET i = row.props
"""

_CLEAR_WORKED_IN = """
UNWIND $rows AS row
MATCH (i:Intent {id: row.id})-[r:WORKED_IN]->()
DELETE r
"""

_WORKED_IN = """
UNWIND $rows AS row
MATCH (i:Intent {id: row.id})
MERGE (l:LoopStyle {id: row.loop})
MERGE (i)-[:WORKED_IN]->(l)
"""

_HAS_INTENT = """
UNWIND $rows AS row
MATCH (s:Session {id: row.session}), (i:Intent {id: row.id})
MERGE (s)-[:HAS_INTENT]->(i)
"""

_CLEAR_DURING = """
UNWIND $rows AS row
MATCH (c:Call {id: row.call_key})-[r:DURING]->()
DELETE r
"""

_DURING = """
UNWIND $rows AS row
MATCH (c:Call {id: row.call_key}), (i:Intent {id: row.intent})
MERGE (c)-[:DURING]->(i)
"""


def _event_intent(event: dict) -> str | None:
    if event["event"] == "review":
        return event["intent"]
    if "session_id" in event:
        return intent_id(event["agent"], event["session_id"], event["prompt_id"])
    return None


def _intent_props(iid, prompt, existing, ev_ts, ev_mode, call_ts, events_read, loop_cfg):
    """An Intent's properties from this run's transcript line (`prompt`, with whether it
    came from a subagent's transcript), its events, and what the store already holds.

    `ts` comes from the best source there is, recorded in `ts_source`: the instruction
    line (`line`), else the earliest of its events (`event`), else its earliest failed
    call (`call`). A run that did not read a source keeps the stored value of that
    source, so a lower one never replaces a higher one, whatever the load order."""
    agent, session_id, prompt_id = split_intent(iid)
    x = existing or {}
    from_log = x.get("kind") in ("typed", "system")  # the store has transcript fields
    if prompt is not None:
        line, side = prompt
        fields = {
            "kind": line.kind,
            "prompt_sha256": line.sha256,
            "source_path": line.source_path,
            "source_line": line.line,
            "entrypoint": line.entrypoint,
            "sidechain": side,
            "prefix_match": line.prefix_match,
            "loop_config": loop_cfg,
        }
        mode = line.permission_mode or (ev_mode if events_read else x.get("permission_mode"))
    elif from_log:
        fields = {key: x.get(key) for key in _TRANSCRIPT_FIELDS}
        mode = x.get("permission_mode") or ev_mode
    else:
        fields = {
            "kind": "unknown",
            "prompt_sha256": None,
            "source_path": None,
            "source_line": None,
            "entrypoint": None,
            "sidechain": False,
            "prefix_match": False,
            "loop_config": loop_cfg,
        }
        mode = ev_mode or x.get("permission_mode")
    stored = _source(x)
    candidates = (
        ("line", second(prompt[0].ts) if prompt is not None else _kept(x, "line")),
        ("event", ev_ts if events_read else _kept(x, "event")),
        ("call", call_ts or _kept(x, "call")),
    )
    ts_source, ts = next(((name, value) for name, value in candidates if value), (stored, x.get("ts")))
    props = {
        "id": iid,
        "agent": agent,
        "session_id": session_id,
        "prompt_id": prompt_id,
        "ts": ts,
        "ts_source": ts_source,
        "permission_mode": mode,
        "loop_rule": LOOP_RULE,
        **fields,
    }
    style = classify(
        entrypoint=props["entrypoint"],
        prefix_match=bool(props["prefix_match"]),
        permission_mode=mode,
    )
    return {k: v for k, v in props.items() if v is not None}, style


def _source(existing: dict) -> str | None:
    """Where the stored time came from. A node written before `ts_source` existed counts
    as the instruction line's when it holds transcript fields (`kind` typed or system), and
    as a failed call's, the lowest, otherwise; writing it again fills `ts_source` in."""
    if not existing.get("ts"):
        return None
    if existing.get("ts_source"):
        return existing["ts_source"]
    return "line" if existing.get("kind") in ("typed", "system") else "call"


def _kept(existing: dict, source: str) -> str | None:
    """The stored time when it came from `source`."""
    return existing.get("ts") if _source(existing) == source else None


def _storable(props: dict) -> dict:
    """The properties to write: text the store, the index and a terminal take as it is
    (`eventlog.storable`). The readers already drop the rest; this is the last check."""
    return {k: v for k, v in props.items() if k == "id" or not isinstance(v, str) or storable(v)}


# --- event nodes -------------------------------------------------------------------

_SET = """
UNWIND $rows AS row
MERGE (n:{label} {{id: row.id}})
SET n = row.props
"""

_CLEAR_OUT = """
UNWIND $rows AS row
MATCH (n:{label} {{id: row.id}})-[r:{types}]->()
DELETE r
"""

_LINK = """
UNWIND $rows AS row
MATCH (a:{a} {{id: row.a}}), (b:{b} {{id: row.b}})
MERGE (a)-[:{rel}]->(b)
"""

_FAILED_WITH = """
UNWIND $rows AS row
MATCH (f:GateFailure {id: row.a})
MERGE (e:ErrorSig {sig: row.sig})
  ON CREATE SET e.kind = row.kind
MERGE (f)-[:FAILED_WITH]->(e)
"""


ASKS_GATE = "builtin:asks"
# A requirement-list event as the gate event it counts as.
_AS_GATE = {"asks_blocked": "gate_failed", "asks_caught": "gate_caught", "asks_escaped": "gate_escaped"}


def _gate_key(event: dict) -> str:
    if event["event"] in ASKS_STOP_EVENTS:
        return ASKS_GATE
    if event.get("project") is None:  # a report gate: user:<id>
        return event["gate"]
    return f"{event['project']}:{event['gate']}"


def _kind(event: dict) -> str:
    """The gate event an event counts as: itself, or for a requirement-list event the
    gate event it stands for."""
    return _AS_GATE.get(event["event"], event["event"])


def project_events(events: list[dict]) -> dict:
    """The event nodes and their links, from every event of the file (a pure function).

    Returns {"nodes": {label: {id: props}}, "links": [(rel, label a, id a, label b,
    id b)], "sigs": [(gate failure id, sig, kind)], "intents": {...}, "seen": {...}}.
    "seen" gives every instruction any session event names its earliest time and first
    permission mode, (ts, mode); "intents" holds the same for the instructions the events
    alone may make (a gate failure or a review). A notice, flaky, error or changed event
    adds to what is known of an instruction but makes none."""
    events = ordered(events)  # the order the contract reduces in, whatever was given
    nodes: dict[str, dict[str, dict]] = defaultdict(dict)
    links: set[tuple] = set()
    sigs: list[tuple] = []

    # Instructions: the earliest time and the first permission mode of their events.
    seen: dict[str, list] = {}
    for event in events:
        iid = _event_intent(event)
        if iid is None:
            continue
        when = event["intent_ts"] if event["event"] == "review" else event["ts"]
        entry = seen.setdefault(iid, [when, None, None])
        entry[0] = min(entry[0], when)
        mode = event.get("permission_mode")
        rank = (event["ts"], event.get("stop_seq", 0), event.get("event_seq", 0), event["event_id"])
        if mode and (entry[2] is None or rank < entry[2]):
            entry[1], entry[2] = mode, rank
    failing = {
        _event_intent(e) for e in events if _kind(e) in ("gate_failed", "review")
    }
    known = {iid: (entry[0], entry[1]) for iid, entry in seen.items()}
    intents = {iid: known[iid] for iid in failing if iid}

    # Gates: made by a failure or a trust.
    gate_events: dict[str, list] = defaultdict(list)
    for event in events:
        if _kind(event) in ("gate_failed", "gate_trusted"):
            gate_events[_gate_key(event)].append(event)
    for key, found in gate_events.items():
        trusts = [e for e in found if e["event"] == "gate_trusted"]  # (ts, event_id) order
        fails = sorted((e for e in found if _kind(e) == "gate_failed"),
                       key=lambda e: (e["ts"], e["event_id"]))
        props = {
            "id": key,
            "project": found[0].get("project"),
            "name": "asks" if key == ASKS_GATE else found[0]["gate"],
            "first_seen": min(e["ts"] for e in found),
        }
        if key == ASKS_GATE:
            props |= {"kind": "builtin", "origin": "builtin"}
        elif props["project"] is None:
            props["kind"] = "report"
        if trusts:
            last = trusts[-1]
            props |= {
                "origin": last.get("origin"),
                "finding": last.get("finding"),
                "trust_sha256": last.get("trust_sha256"),
                "trusted_at": last["ts"],
                "replay": last.get("replay"),
            }
        elif fails and key != ASKS_GATE:
            props |= {"origin": fails[-1].get("origin"), "finding": fails[-1].get("finding")}
        nodes["Gate"][key] = {k: v for k, v in props.items() if v is not None}

    # Gate failures: one per (instruction, gate), from its Stop events in Stop order.
    stops: dict[tuple, list] = defaultdict(list)
    for event in events:
        if _kind(event) in ("gate_failed", "gate_caught", "gate_escaped"):
            stops[(_event_intent(event), _gate_key(event))].append(event)
    for (iid, key), found in stops.items():
        found.sort(key=lambda e: (e.get("stop_seq", 0), e.get("event_seq", 0), e["event_id"]))
        fails = [e for e in found if _kind(e) == "gate_failed"]
        if not fails:
            continue
        first, last = fails[0], found[-1]
        status = {"gate_failed": "pending", "gate_caught": "caught", "gate_escaped": "escaped"}[
            _kind(last)
        ]
        gid = f"{iid}:{key}"
        props = {
            "id": gid,
            "ts": first["ts"],
            "tree": first.get("tree"),
            "state_commit": first.get("state_commit"),
            "ref": first.get("ref"),
            "incomplete": first.get("incomplete"),
            "trust_sha256": first.get("trust_sha256"),
            "exit_code": first.get("exit_code"),
            "attempts": len(fails),
            "status": status,
        }
        if status == "caught":
            props["runs_to_pass"] = last.get("runs_to_pass")
            props["fixed_paths"] = "\n".join(last.get("fixed_paths", [])) or None
        nodes["GateFailure"][gid] = {k: v for k, v in props.items() if v is not None}
        links |= {("OF", "GateFailure", gid, "Gate", key), ("FOR", "GateFailure", gid, "Intent", iid)}
        kinds: dict[str, str] = {}
        for e in fails:
            if e["event"] == "asks_blocked":
                kinds.setdefault(e["reason"], "asks")
            else:
                kinds.setdefault(e["sig"], e.get("sig_kind", "text"))
        sigs += [(gid, sig, kind) for sig, kind in kinds.items()]

    # Reviews, reviewers and findings, in (intent_ts, ts, event_id) order.
    for event in (e for e in events if e["event"] == "review"):
        iid, name, kind = event["intent"], event["reviewer"], event["kind"]
        reviewer = f"{kind}:{name}"
        nodes["Reviewer"][reviewer] = {"id": reviewer, "kind": kind, "name": name}
        if kind == "agent":
            label, rid = "AgentReview", f"{iid}:agent:{name}:{event['round']}"
            props = {"id": rid, "ts": event["ts"], "model": event.get("model"), "round": event["round"]}
        else:
            label, rid = "HumanReview", f"{iid}:human:{event['event_id']}"
            props = {
                "id": rid,
                "ts": event["ts"],
                "source": event.get("source"),
                "recorded_by": event.get("recorded_by"),
            }
        nodes[label][rid] = {k: v for k, v in props.items() if v is not None}
        links |= {("REVIEWS", label, rid, "Intent", iid), ("BY", label, rid, "Reviewer", reviewer)}
        for item in event["findings"]:
            key = item["key"]
            links.add(("RAISED", label, rid, "Finding", key))
            have = nodes["Finding"].get(key)
            if have is None:
                nodes["Finding"][key] = {
                    "id": key,
                    "severity": item["severity"],
                    "first_seen": event["intent_ts"],
                    "first_event": event["event_id"],
                }
            elif _RANK[item["severity"]] < _RANK[have["severity"]]:
                have["severity"] = item["severity"]

    # Gates adopted from a finding: every (finding, gate) pair stays, trusted again or not.
    for event in (e for e in events if e["event"] == "gate_trusted" and e.get("finding")):
        key = event["finding"]
        nodes["Finding"].setdefault(key, {"id": key})
        links.add(("PROMOTED_TO", "Finding", key, "Gate", _gate_key(event)))

    return {"nodes": nodes, "links": sorted(links), "sigs": sigs, "intents": intents, "seen": known}


def _source_path(source: str | None) -> str | None:
    """The file of a review's `<file>:<line>`: the line number is taken off only when the
    end is one, so `C:/x` stays whole (and is seen as local)."""
    if not source:
        return None
    path, sep, line = source.rpartition(":")
    return path if sep and line.isdigit() and path else source


# --- the write ---------------------------------------------------------------------


def write(
    db,
    records: list,
    transcripts: list | None,
    events: list[dict] | None,
    prefixes: Iterable[str] = (),
    local_paths: bool = False,
) -> dict:
    """Write the instruction side of one ingest. `transcripts` is None when this run read
    no Claude Code transcripts, `events` None when it read no event file. Returns counts."""
    ensure_schema(db)
    if events is not None:  # an instruction id that does not split back is no instruction
        events = [e for e in events if _event_intent(e) is None or split_intent(_event_intent(e))]
    loop_cfg = config_hash(prefixes)
    read_log = transcripts is not None
    transcripts = transcripts or []
    by_session = {t.session_id: t for t in transcripts}
    prompts = _prompt_map(transcripts)

    _run(db, _CALL_EXTRAS, _call_rows(records, by_session, prompts))

    # Failed calls read this run, by instruction.
    failed_calls: dict[str, list] = defaultdict(list)
    during = []
    for r in records:
        if r.ok or r.agent != "claude-code" or r.session_id not in by_session:
            continue
        iid = by_session[r.session_id].intent_of(r.seq)
        iid = iid if iid and split_intent(iid) else None
        during.append({"call_key": r.call_key, "intent": iid})
        if iid:
            failed_calls[iid].append(r.ts)

    projected = project_events(events) if events is not None else None
    event_intents = projected["intents"] if projected else {}
    event_seen = projected["seen"] if projected else {}
    touched = set(failed_calls) | set(event_intents)
    # Instructions already in the store that this run's transcripts or events describe.
    known = [{"id": intent_id("claude-code", conv, pid)} for conv, pid in prompts] if read_log else []
    known += [{"id": iid} for iid in sorted(event_seen)]
    touched |= {row["id"] for row in _rows(db, _EXISTING, known)}
    ids = sorted(i for i in touched if split_intent(i))
    found = _rows(db, _EXISTING, [{"id": i} for i in ids])
    existing = {row["id"]: row["p"] for row in found}
    stored_loop = {row["id"]: row["loop"] for row in found}

    intent_rows, style_rows, session_rows, filled = [], [], [], []
    for iid in ids:
        agent, conv, pid = split_intent(iid)
        ev_ts, ev_mode = event_seen.get(iid, (None, None))
        calls_ts = [t for t in (second(ts) for ts in failed_calls.get(iid, [])) if t]
        props, style = _intent_props(
            iid,
            prompts.get((conv, pid)),
            existing.get(iid),
            ev_ts,
            ev_mode,
            min(calls_ts) if calls_ts else None,
            events is not None,
            loop_cfg,
        )
        if not local_paths:
            _check_pointer(props.get("source_path"))
        intent_rows.append({"id": iid, "props": _storable(props)})
        style_rows.append({"id": iid, "loop": style})
        if not read_log and stored_loop.get(iid) == "unknown" and style != "unknown":
            # The transcripts left the way unknown and the events now tell it: fill it.
            filled.append({"id": iid, "loop": style})
        session_rows.append({"id": iid, "session": f"{agent}:{conv}"})
    _run(db, _INTENTS, intent_rows)
    if read_log:
        _run(db, _CLEAR_WORKED_IN, style_rows)
        _run(db, _WORKED_IN, style_rows)
        _run(db, _HAS_INTENT, session_rows)
        _run(db, _CLEAR_DURING, during)
        _run(db, _DURING, [row for row in during if row["intent"]])
    else:
        _run(db, _CLEAR_WORKED_IN, filled)
        _run(db, _WORKED_IN, filled)

    counts = {"intents": len(ids), "gate_failures": 0, "findings": 0}
    if projected is None:
        return counts
    nodes = projected["nodes"]
    if not local_paths:
        for review in nodes.get("HumanReview", {}).values():
            _check_pointer(_source_path(review.get("source")))
    for label in ("Gate", "Reviewer", "Finding", "GateFailure", "AgentReview", "HumanReview"):
        rows = [{"id": k, "props": _storable(v)} for k, v in sorted(nodes.get(label, {}).items())]
        _run(db, _SET.format(label=label), rows)
    clears = {
        "GateFailure": "OF|FOR|FAILED_WITH",
        "AgentReview": "REVIEWS|BY|RAISED",
        "HumanReview": "REVIEWS|BY|RAISED",
        "Finding": "PROMOTED_TO",
    }
    for label, types in clears.items():
        rows = [{"id": k} for k in sorted(nodes.get(label, {}))]
        _run(db, _CLEAR_OUT.format(label=label, types=types), rows)
    grouped: dict[tuple, list] = defaultdict(list)
    for rel, a_label, a, b_label, b in projected["links"]:
        grouped[(rel, a_label, b_label)].append({"a": a, "b": b})
    for (rel, a_label, b_label), rows in sorted(grouped.items()):
        _run(db, _LINK.format(a=a_label, b=b_label, rel=rel), rows)
    _run(db, _FAILED_WITH, [{"a": g, "sig": s, "kind": k} for g, s, k in projected["sigs"]])
    notices = sorted({e["tool_use_id"] for e in events if e["event"] == "notice"})
    if notices:
        db.execute(_NOTICED, {"ids": notices})
    counts["gate_failures"] = len(nodes.get("GateFailure", {}))
    counts["findings"] = len(nodes.get("Finding", {}))
    return counts


__all__ = ["LABELS", "STOP_EVENTS", "ensure_schema", "project_events", "write"]
