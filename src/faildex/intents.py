"""Failed instructions, read from the graph (plan S11, S12; contract sections 10 and 13).

`faildex intent show ID` reads the chain of one failed instruction with one Relate query
(`CHAIN`): the instruction and how the person was working, its failed commands with the
notice and other sessions' recoveries, its gate failures, the reviews and their findings,
and the gates adopted from those findings. A finding's text is never in the graph; it is
looked up in the event log when shown (`eventlog.finding_texts`), and only its key is
shown when the log no longer has it.

`faildex intent list` lists failed instructions, most recent first; `intent recent`
reads the latest Claude Code log of the current folder for recent instruction ids (to pass
to `review add --intent`). `faildex report --repeats` counts, per failure key, how many
sessions or instructions it was seen in and how many of those came after the first
(`repeats`), and `--by-loop` counts per way of working. The counts describe the record;
they do not measure what a gate changed.

The CLI and the MCP tool use the same functions. A store with no `Intent` (the public
store, or one ingested before instructions were read) answers with one line.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from faildex.insight import RECOVERY_HOPS

STYLES = ("in", "on", "out", "unknown")
STATUSES = ("caught", "escaped", "pending")

# One query for the whole chain: each step is collected before the next starts, so the
# steps never multiply each other's rows.
CHAIN = f"""
MATCH (i:Intent {{id: $id}})
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, l.id AS loop
OPTIONAL MATCH (c:Call)-[:DURING]->(i)
OPTIONAL MATCH (s:Session)-[:HAS_CALL]->(c)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
OPTIONAL MATCH (c)-[:FAILED_WITH]->(e:ErrorSig)
OPTIONAL MATCH (os:Session)-[:HAS_CALL]->(oc:Call)-[:FAILED_WITH]->(e)
WHERE os.id <> s.id AND (oc)-[:RAN]->(k) AND coalesce(oc.compound, false) = false
OPTIONAL MATCH (oc)-[:NEXT*1..{RECOVERY_HOPS}]->(g:Call {{ok: true}})-[:RAN]->(k)
WHERE coalesce(g.compound, false) = false
WITH i, loop, c, k, e, count(DISTINCT os) AS others,
     count(DISTINCT CASE WHEN g IS NULL THEN NULL ELSE os.id END) AS recovered
WITH i, loop, collect({{id: c.id, ts: c.ts, tool: c.tool, command: k.template, sig: e.sig,
                       noticed: c.noticed, others: others, recovered: recovered}}) AS calls
OPTIONAL MATCH (gf:GateFailure)-[:FOR]->(i)
OPTIONAL MATCH (gf)-[:OF]->(gate:Gate)
OPTIONAL MATCH (gf)-[:FAILED_WITH]->(ge:ErrorSig)
OPTIONAL MATCH (ge)<-[:FAILED_WITH]-(ogf:GateFailure)-[:OF]->(gate)
WHERE ogf.id <> gf.id
  AND EXISTS {{ MATCH (ogf)-[:FOR]->(oi:Intent) WHERE oi.ts < i.ts OR (oi.ts = i.ts AND oi.id < i.id) }}
WITH i, loop, calls, gf, gate, ge, count(DISTINCT ogf) AS earlier
WITH i, loop, calls, gf, gate, collect({{sig: ge.sig, earlier: earlier}}) AS sigs
WITH i, loop, calls,
     collect({{id: gf.id, gate: gate.name, gate_key: gate.id, status: gf.status,
              attempts: gf.attempts, runs_to_pass: gf.runs_to_pass,
              fixed_paths: gf.fixed_paths, exit_code: gf.exit_code, sigs: sigs}}) AS gates
OPTIONAL MATCH (r)-[:REVIEWS]->(i)
WHERE r:AgentReview OR r:HumanReview
OPTIONAL MATCH (r)-[:BY]->(who:Reviewer)
OPTIONAL MATCH (r)-[:RAISED]->(f:Finding)
OPTIONAL MATCH (f)-[:PROMOTED_TO]->(pg:Gate)
WITH i, loop, calls, gates, r, who, f, collect(DISTINCT pg.name) AS adopted
WITH i, loop, calls, gates, r, who,
     collect({{key: f.id, severity: f.severity, first_event: f.first_event, adopted: adopted}}) AS findings
WITH i, loop, calls, gates,
     collect({{id: r.id, labels: labels(r), ts: r.ts, round: r.round, model: r.model,
              kind: who.kind, reviewer: who.name, findings: findings}}) AS reviews
RETURN properties(i) AS intent, loop, calls, gates, reviews
"""

_LIST = """
MATCH (i:Intent)
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, l.id AS loop
OPTIONAL MATCH (c:Call)-[:DURING]->(i)
WITH i, loop, count(DISTINCT c) AS calls
OPTIONAL MATCH (gf:GateFailure)-[:FOR]->(i)
OPTIONAL MATCH (gf)-[:OF]->(g:Gate)
WITH i, loop, calls,
     collect({gate: g.name, status: gf.status, attempts: gf.attempts,
              runs_to_pass: gf.runs_to_pass}) AS gates
OPTIONAL MATCH (r)-[:REVIEWS]->(i)
OPTIONAL MATCH (r)-[:RAISED]->(f:Finding)
WITH i, loop, calls, gates, count(DISTINCT f) AS findings
RETURN i.id AS id, i.ts AS ts, loop, calls, gates, findings
ORDER BY ts DESC, id DESC
LIMIT $top
"""

_ANY = "MATCH (i:Intent) RETURN count(i) AS n"

# Repeats (plan S12): a command failure is counted per session, a gate failure and a
# finding per instruction; seen = how many, repeats = those after the first.
_COMMAND_REPEATS = """
MATCH (s:Session)-[:HAS_CALL]->(c:Call)-[:FAILED_WITH]->(e:ErrorSig)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
WITH coalesce(k.template, c.tool) AS command, e.sig AS sig,
     count(DISTINCT s) AS seen, min(c.ts) AS first
RETURN command, sig, seen, first
"""

_GATE_REPEATS = """
MATCH (gf:GateFailure)-[:OF]->(g:Gate)
MATCH (gf)-[:FOR]->(i:Intent)
MATCH (gf)-[:FAILED_WITH]->(e:ErrorSig)
WITH g, e.sig AS sig, count(DISTINCT i) AS seen, min(i.ts) AS first,
     sum(CASE WHEN gf.status = 'caught' THEN 1 ELSE 0 END) AS caught,
     sum(CASE WHEN gf.status = 'escaped' THEN 1 ELSE 0 END) AS escaped,
     sum(CASE WHEN gf.status = 'pending' THEN 1 ELSE 0 END) AS pending
RETURN g.id AS gate_key, g.name AS gate, sig, seen, first, caught, escaped, pending
"""

_FINDING_REPEATS = """
MATCH (r)-[:RAISED]->(f:Finding)
MATCH (r)-[:REVIEWS]->(i:Intent)
WITH f, i, max(CASE WHEN r:HumanReview THEN 1 ELSE 0 END) AS human
WITH f, count(i) AS seen, min(i.ts) AS first, sum(human) AS human
OPTIONAL MATCH (f)-[:PROMOTED_TO]->(g:Gate)
RETURN f.id AS key, seen, first, human, collect(DISTINCT g.name) AS adopted
"""

_LOOP_CALLS = """
MATCH (c:Call)
RETURN coalesce(c.loop, 'unknown') AS loop, count(c) AS calls,
       sum(CASE WHEN c.ok THEN 0 ELSE 1 END) AS failed
"""

_LOOP_INTENTS = """
MATCH (i:Intent)
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, coalesce(l.id, 'unknown') AS loop
OPTIONAL MATCH (gf:GateFailure)-[:FOR]->(i)
WITH i, loop,
     sum(CASE WHEN gf.status = 'caught' THEN 1 ELSE 0 END) AS caught,
     sum(CASE WHEN gf.status = 'escaped' THEN 1 ELSE 0 END) AS escaped,
     sum(CASE WHEN gf.status = 'pending' THEN 1 ELSE 0 END) AS pending
OPTIONAL MATCH (h:HumanReview)-[:REVIEWS]->(i)
OPTIONAL MATCH (h)-[:RAISED]->(f:Finding)
WITH i, loop, caught, escaped, pending, count(DISTINCT f) AS human
RETURN loop, count(i) AS intents, sum(caught) AS caught, sum(escaped) AS escaped,
       sum(pending) AS pending, sum(human) AS human
"""


# --- reading ---------------------------------------------------------------------


def _present(rows: list, key: str = "id") -> list:
    """The rows an OPTIONAL MATCH filled: a collected step with nothing gives one row of
    nulls."""
    return [row for row in rows if row.get(key) is not None]


def chain(db, intent_id: str) -> dict | None:
    """The chain of one failed instruction, from one query; None when the store has no
    instruction of that id."""
    rows = list(db.execute(CHAIN, {"id": intent_id}))
    if not rows:
        return None
    row = rows[0]
    calls = sorted(_present(row["calls"]), key=lambda c: (c["ts"] or "", c["id"]))
    gates = []
    for gate in _present(row["gates"]):
        paths = gate["fixed_paths"] or ""
        gates.append(
            {
                **gate,
                "fixed_paths": [p for p in paths.split("\n") if p],
                "sigs": sorted(_present(gate["sigs"], "sig"), key=lambda s: s["sig"]),
            }
        )
    gates.sort(key=lambda g: (g["gate"] or "", g["id"]))
    reviews = []
    for review in _present(row["reviews"]):
        kind = "human" if "HumanReview" in review["labels"] else "agent"
        findings = sorted(_present(review["findings"], "key"), key=lambda f: f["key"])
        for finding in findings:
            finding["adopted"] = sorted(finding["adopted"])
        reviews.append({**review, "kind": kind, "findings": findings})
    reviews.sort(key=lambda r: (r["ts"] or "", r["id"]))
    adopted = sorted(
        {(gate, f["key"]) for r in reviews for f in r["findings"] for gate in f["adopted"]}
    )
    return {
        "intent": row["intent"],
        "loop": row["loop"],
        "calls": calls,
        "gates": gates,
        "reviews": reviews,
        "adopted": [{"gate": gate, "finding": key} for gate, key in adopted],
    }


def has_intents(db) -> bool:
    return next(iter(db.execute(_ANY)))["n"] > 0


def listing(db, top: int) -> list[dict]:
    """The `top` most recent failed instructions."""
    out = []
    for row in db.execute(_LIST, {"top": top}):
        gates = sorted(_present(row["gates"], "status"), key=lambda g: g["gate"] or "")
        out.append({**dict(row), "gates": gates})
    return out


def repeats(db) -> list[dict]:
    """One row per failure key: kind, unit, key, first (day), seen, repeats, and the
    counts of its kind. Sorted by repeats, most first."""
    rows = []
    for row in db.execute(_COMMAND_REPEATS):
        rows.append(
            {"kind": "command", "unit": "session", "key": f"{row['command']}: {row['sig']}",
             "first": (row["first"] or "")[:10], "seen": row["seen"]}
        )
    for row in db.execute(_GATE_REPEATS):
        rows.append(
            {"kind": "gate", "unit": "instruction", "key": f"{row['gate']}: {row['sig']}",
             "gate_key": row["gate_key"], "first": (row["first"] or "")[:10], "seen": row["seen"],
             "caught": row["caught"], "escaped": row["escaped"], "pending": row["pending"]}
        )
    for row in db.execute(_FINDING_REPEATS):
        rows.append(
            {"kind": "finding", "unit": "instruction", "key": row["key"],
             "first": (row["first"] or "")[:10], "seen": row["seen"], "human": row["human"],
             "review_caught": row["seen"] - row["human"],
             "adopted": sorted(g for g in row["adopted"] if g)}
        )
    order = {"gate": 0, "finding": 1, "command": 2}
    for row in rows:
        row["repeats"] = max(row["seen"] - 1, 0)
    rows.sort(key=lambda r: (-r["repeats"], order[r["kind"]], r["first"], r["key"]))
    return rows


def by_loop(db) -> dict[str, dict]:
    """Per way of working: calls (the sample), failed calls, failed instructions, gate
    failures by status, and findings people raised. A way with no record is still there."""
    out = {style: {"calls": 0, "failed": 0, "intents": 0, "caught": 0, "escaped": 0,
                   "pending": 0, "human": 0} for style in STYLES}
    for row in db.execute(_LOOP_CALLS):
        style = row["loop"] if row["loop"] in out else "unknown"
        out[style]["calls"] += row["calls"]
        out[style]["failed"] += row["failed"]
    for row in db.execute(_LOOP_INTENTS):
        style = row["loop"] if row["loop"] in out else "unknown"
        for key in ("intents", "caught", "escaped", "pending", "human"):
            out[style][key] += row[key] or 0
    return out


def project_folder(cwd: str | Path | None = None) -> Path:
    """Where Claude Code keeps the logs of a folder: every character but a letter or a
    digit of its path becomes `-`."""
    path = str(Path(cwd).resolve()) if cwd is not None else os.getcwd()
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", path)


def latest_log(folder: Path) -> Path | None:
    logs = [p for p in folder.glob("*.jsonl") if p.is_file()] if folder.is_dir() else []
    return max(logs, key=lambda p: (p.stat().st_mtime, p.name)) if logs else None


def recent(path: Path, top: int) -> list[dict]:
    """The `top` latest instructions of one Claude Code log: id, time and kind. The
    instruction's text is read only to be hashed by the adapter; it is never returned."""
    from faildex.adapters.claude_code import AGENT, read_transcript
    from faildex.eventlog import intent_id, second

    _, found = read_transcript(path)
    lines = sorted(found.prompts.values(), key=lambda p: (second(p.ts) or "", p.line), reverse=True)
    return [
        {"id": intent_id(AGENT, found.conversation, p.prompt_id), "ts": second(p.ts), "kind": p.kind}
        for p in lines[:top]
    ]


def finding_texts(events_path: Path | None) -> dict:
    from faildex.eventlog import finding_texts as texts

    return texts(events_path) if events_path is not None and events_path.is_file() else {}


def as_json(found: dict, texts: dict) -> dict:
    """The chain with each finding's text when the event log has it (the MCP answer)."""
    for review in found["reviews"]:
        for finding in review["findings"]:
            finding["text"] = texts.get((finding["first_event"], finding["key"]))
    return found


# --- writing ---------------------------------------------------------------------


def _gate_state(gate: dict) -> str:
    from faildex.i18n import t

    status = t(f"intent.status.{gate['status']}") if gate["status"] in STATUSES else gate["status"]
    values = {"gate": gate["gate"], "status": status, "attempts": gate["attempts"] or 0}
    if gate["status"] == "caught" and gate.get("runs_to_pass"):
        return t("intent.state_passed", runs=gate["runs_to_pass"], **values)
    return t("intent.state", **values)


def render_show(found: dict, texts: dict) -> str:
    from faildex.i18n import t

    intent = found["intent"]
    none = "  " + t("intent.none")
    source = t(f"intent.ts_source.{intent.get('ts_source')}") if intent.get("ts_source") else "-"
    loop = found["loop"]
    if loop is None:
        way = t("intent.way_unknown")
    else:
        way = t(
            "intent.way",
            loop=loop,
            mode=intent.get("permission_mode") or "-",
            entrypoint=intent.get("entrypoint") or "-",
            prefix=t("intent.yes") if intent.get("prefix_match") else t("intent.no"),
            rule=intent.get("loop_rule") or "-",
        )
    lines = [
        t("intent.head.instruction", id=intent["id"]),
        "  " + t("intent.time", ts=intent.get("ts") or "-", source=source),
        "  " + t("intent.kind", kind=intent.get("kind") or "unknown"),
        "  " + t("intent.way_line", way=way),
        t("intent.head.calls", count=len(found["calls"])),
    ]
    for call in found["calls"]:
        notice = t("intent.notice.delivered") if call["noticed"] else t("intent.notice.none")
        if call["others"]:
            others = t("intent.others", failed=call["others"], recovered=call["recovered"])
        else:
            others = t("intent.others_none")
        lines += [
            f"  - {call['command'] or call['tool'] or '-'}: {call['sig'] or '-'}",
            "    " + t("intent.notice", notice=notice) + "; " + others,
        ]
    if not found["calls"]:
        lines.append(none)
    lines.append(t("intent.head.gates", count=len(found["gates"])))
    for gate in found["gates"]:
        lines.append("  - " + _gate_state(gate))
        for sig in gate["sigs"]:
            code = t("intent.exit", code=gate["exit_code"]) if gate["exit_code"] is not None else ""
            lines.append("    " + t("intent.signature", sig=sig["sig"], exit=code))
            lines.append("    " + t("intent.earlier", count=sig["earlier"]))
        if gate["fixed_paths"]:
            lines.append("    " + t("intent.changed", paths=", ".join(gate["fixed_paths"])))
    if not found["gates"]:
        lines.append(none)
    lines.append(t("intent.head.reviews", count=len(found["reviews"])))
    for review in found["reviews"]:
        if review["kind"] == "human":
            who = t("intent.review.human", reviewer=review["reviewer"] or "-", ts=review["ts"] or "-")
        else:
            who = t(
                "intent.review.agent",
                reviewer=review["reviewer"] or "-",
                round=review["round"] if review["round"] is not None else "-",
                model=review["model"] or "-",
                ts=review["ts"] or "-",
            )
        lines.append("  - " + who)
        for finding in review["findings"]:
            text = texts.get((finding["first_event"], finding["key"])) or finding["key"]
            lines.append(f"    [{finding['severity'] or '-'}] {text}")
    if not found["reviews"]:
        lines.append(none)
    lines.append(t("intent.head.adopted", count=len(found["adopted"])))
    for item in found["adopted"]:
        lines.append("  - " + t("intent.adopted", gate=item["gate"], finding=item["finding"]))
    if not found["adopted"]:
        lines.append(none)
    return "\n".join(lines)


def render_list(rows: list[dict]) -> str:
    from faildex.i18n import t

    lines = []
    for row in rows:
        if row["gates"]:
            gates = t("intent.list.gates", gates="; ".join(_gate_state(g) for g in row["gates"]))
        else:
            gates = t("intent.list.no_gates")
        lines += [
            row["id"],
            "  " + " · ".join(
                [
                    row["ts"] or "-",
                    row["loop"] or "unknown",
                    t("intent.list.calls", count=row["calls"]),
                    gates,
                    t("intent.list.findings", count=row["findings"]),
                ]
            ),
        ]
    return "\n".join(lines)


def render_recent(path: Path, rows: list[dict]) -> str:
    from faildex.i18n import t
    from faildex.insight import tilde_path

    lines = [t("intent.recent.from", path=tilde_path(path))]
    lines += [f"  {row['id']}  {row['ts'] or '-'}  {row['kind']}" for row in rows]
    if not rows:
        lines.append("  " + t("intent.none"))
    return "\n".join(lines)


def render_repeats(rows: list[dict], every: bool) -> str:
    from faildex.i18n import pad, t

    shown = [r for r in rows if every or r["repeats"]]
    lines = [
        pad(t("repeats.col.kind"), 9)
        + pad(t("repeats.col.unit"), 13)
        + pad(t("repeats.col.first"), 12)
        + pad(t("repeats.col.seen"), 6, ">")
        + pad(t("repeats.col.repeats"), 9, ">")
        + "  "
        + t("repeats.col.key")
    ]
    for row in shown:
        kind = pad(t(f"repeats.kind.{row['kind']}"), 9)
        unit = pad(t(f"repeats.unit.{row['unit']}"), 13)
        line = f"{kind}{unit}{row['first'] or '-':<12}{row['seen']:>6}{row['repeats']:>9}  {row['key']}"
        if row["kind"] == "gate":
            line += "  [" + t("repeats.gate", **{k: row[k] for k in STATUSES}) + "]"
        elif row["kind"] == "finding":
            detail = t("repeats.finding", human=row["human"], review=row["review_caught"])
            if row["adopted"]:
                detail += ", " + t("repeats.adopted", gates=", ".join(row["adopted"]))
            line += f"  [{detail}]"
        lines.append(line)
    if not shown:
        lines.append(t("repeats.none"))
    lines.append(t("repeats.legend"))
    return "\n".join(lines)


def render_by_loop(rows: dict[str, dict]) -> str:
    from faildex.i18n import pad, t

    head = (
        pad(t("loop.col.way"), 9)
        + pad(t("report.col.calls"), 8, ">")
        + pad(t("report.col.failed"), 8, ">")
        + pad(t("report.col.per_1000"), 10, ">")
        + pad(t("loop.col.intents"), 14, ">")
        + pad(t("loop.col.caught"), 9, ">")
        + pad(t("loop.col.escaped"), 9, ">")
        + pad(t("loop.col.pending"), 9, ">")
        + pad(t("loop.col.human"), 9, ">")
    )
    lines = [head]
    for style, row in rows.items():
        rate = f"{1000 * row['failed'] / row['calls']:.1f}" if row["calls"] else "-"
        lines.append(
            f"{style:<9}{row['calls']:>8,}{row['failed']:>8,}{rate:>10}{row['intents']:>14,}"
            f"{row['caught']:>9,}{row['escaped']:>9,}{row['pending']:>9,}{row['human']:>9,}"
        )
    lines.append(t("loop.legend"))
    return "\n".join(lines)
