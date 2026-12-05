"""Hand-written event lines in the shape of the event log contract (sections 7 and 9), and
a way to read a whole store back as plain data for comparison. Invented data only."""

from __future__ import annotations

import json
from pathlib import Path

SESSION = "c0ffee00-0000-4000-8000-000000000001"
PROJECT = "a1b2c3d4e5f6"
GATE = "readme-ko"
GATE_KEY = f"{PROJECT}:{GATE}"
TRUST = "7" * 64
SIG = "readme.ko.md: missing section <n>"
OTHER_SIG = "readme-ko exited 2"
# Finding keys (the first 16 hex of a sha256, as the contract makes them).
FINDING = "0123456789abcdef"
OTHER_FINDING = "fedcba9876543210"


def intent(prompt_id: str, session: str = SESSION) -> str:
    return f"claude-code:{session}:{prompt_id}"


def _id(n: int | str) -> str:
    return f"{n:032x}" if isinstance(n, int) else n


def session_fields(prompt_id: str, mode: str | None = "default", session: str = SESSION) -> dict:
    return {
        "agent": "claude-code",
        "session_id": session,
        "prompt_id": prompt_id,
        "permission_mode": mode,
    }


def gate_fields(gate: str = GATE, project: str = PROJECT) -> dict:
    return {"project": project, "gate": gate, "trust_sha256": TRUST}


def event(name: str, eid, ts: str, **fields) -> dict:
    return {"v": 1, "event": name, "event_id": _id(eid), "ts": ts, **fields}


def failed(eid, ts, prompt_id, stop_seq, attempt, sig=SIG, gate=GATE, blocked=True, event_seq=1, **more):
    return event(
        "gate_failed",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        origin="project",
        finding=None,
        exit_code=1,
        sig=sig,
        sig_kind="text",
        attempt=attempt,
        blocked=blocked,
        state_commit="c" * 40 if attempt == 1 else None,
        tree="d" * 40 if attempt == 1 else None,
        ref=f"refs/faildex/failures/{SESSION}/{prompt_id}/{gate}" if attempt == 1 else None,
        incomplete=False,
        **more,
    )


def caught(eid, ts, prompt_id, stop_seq, runs_to_pass, fixed_paths=("README.ko.md",), gate=GATE, event_seq=1):
    return event(
        "gate_caught",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        runs_to_pass=runs_to_pass,
        fixed_paths=list(fixed_paths),
    )


def escaped(eid, ts, prompt_id, stop_seq, reason, gate=GATE, event_seq=1):
    return event(
        "gate_escaped",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        reason=reason,
    )


def flaky(eid, ts, prompt_id, stop_seq, gate=GATE, event_seq=1):
    return event(
        "gate_flaky",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        results=[[1, SIG], [0, None]],
    )


def error(eid, ts, prompt_id, stop_seq, gate=GATE, event_seq=1):
    return event(
        "gate_error",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        kind="timeout",
    )


def changed(eid, ts, prompt_id, stop_seq, gate=GATE, event_seq=1):
    return event(
        "gate_changed",
        eid,
        ts,
        **session_fields(prompt_id),
        **gate_fields(gate),
        stop_seq=stop_seq,
        event_seq=event_seq,
        blocked=True,
    )


def notice(eid, ts, prompt_id, tool_use_id, session=SESSION):
    return event("notice", eid, ts, **session_fields(prompt_id, session=session), tool_use_id=tool_use_id)


def trusted(eid, ts, gate=GATE, finding=None, replay=None):
    return event(
        "gate_trusted",
        eid,
        ts,
        **gate_fields(gate),
        origin="finding" if finding else "project",
        finding=finding,
        replay=replay,
        replayed=1 if replay == "reproduced" else 0,
        missing=0,
        adoption_id="0badf00d" if finding else None,
    )


def review(eid, ts, prompt_id, kind, reviewer, findings, intent_ts=None, **more):
    fields = {
        "kind": kind,
        "reviewer": reviewer,
        "intent": intent(prompt_id),
        "intent_ts": intent_ts or ts,
        "project": PROJECT,
        "source": None,
        "recorded_by": "user",
        "state_commit": None,
        "incomplete": False,
        "findings": [
            {"key": key, "text": text, "severity": severity} for key, text, severity in findings
        ],
    }
    if kind == "agent":
        fields |= {"model": more.pop("model", "m-1"), "round": more.pop("round", 1)}
    return event("review", eid, ts, **(fields | more))


def write(path: Path, events: list, tail: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e, ensure_ascii=False, sort_keys=True) for e in events]
    path.write_text("".join(line + "\n" for line in lines) + tail, encoding="utf-8")
    return path


def snapshot(store: Path) -> dict:
    """Every node with its labels and properties, and every relationship between two node
    identities, sorted: two stores that hold the same graph give the same snapshot."""
    from faildex.store import open_store

    db = open_store(store)
    try:
        nodes = [
            json.dumps([sorted(row["l"]), row["p"]], sort_keys=True)
            for row in db.execute("MATCH (n) RETURN labels(n) AS l, properties(n) AS p")
        ]
        rels = [
            json.dumps([row["t"], _ident(row["a"], row["la"]), _ident(row["b"], row["lb"]), row["p"]],
                       sort_keys=True)
            for row in db.execute(
                "MATCH (a)-[r]->(b) RETURN type(r) AS t, labels(a) AS la, properties(a) AS a, "
                "labels(b) AS lb, properties(b) AS b, properties(r) AS p"
            )
        ]
    finally:
        db.close()
    return {"nodes": sorted(nodes), "rels": sorted(rels)}


def _ident(props: dict, labels: list) -> list:
    for key in ("id", "template", "sig", "name"):
        if key in props:
            return [sorted(labels), props[key]]
    return [sorted(labels), None]


def nodes(store: Path, label: str) -> dict:
    """{id: properties} of every node with this label."""
    from faildex.store import open_store

    db = open_store(store)
    try:
        return {row["p"]["id"]: row["p"] for row in db.execute(f"MATCH (n:{label}) RETURN properties(n) AS p")}
    finally:
        db.close()


def query(store: Path, cypher: str, **params) -> list[dict]:
    from faildex.store import open_store

    db = open_store(store)
    try:
        return [dict(row) for row in db.execute(cypher, params)]
    finally:
        db.close()
