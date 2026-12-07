"""Failed instructions, read from the graph (plan S11, S12; contract sections 10 and 13).

`faildex intent show ID` reads the chain of one failed instruction with one Relate query
(`CHAIN`): the instruction and how the person was working, its failed commands with the
notice and other sessions' recoveries, its gate failures, the reviews and their findings,
and the gates adopted from those findings. A finding's text is never in the graph; it is
looked up in the event log when shown (`eventlog.pick_text`), and only its key is shown
when the log no longer has it. The MCP tool gives the chain without any finding's text.

`faildex intent list` lists failed instructions, most recent first; `intent recent`
reads the latest Claude Code log that ran in the current folder for recent instruction ids (to pass
to `review add --intent`). `faildex report --repeats` counts, per failure key, how many
sessions or instructions it was seen in and how many of those came after the first
(`repeats`), and `--by-loop` counts per way of working. The counts describe the record;
they do not measure what a gate changed.

The CLI and the MCP tool use the same functions. In a store with no `Intent` (the public
store, or one ingested before instructions were read) `intent list`, `intent show` and
`--by-loop` answer with one line; `report --repeats` still counts command failures.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from faildex.insight import RECOVERY_HOPS
from faildex.normalize import EQUALS_PATTERN, EQUALS_SIG, NOMATCH_PATTERN, NOMATCH_SIG

STYLES = ("in", "on", "out", "unknown")
NOMATCH_RE = NOMATCH_PATTERN
EQUALS_RE = EQUALS_PATTERN
_SHELL = {"nomatch": NOMATCH_RE, "equals": EQUALS_RE}
STATUSES = ("caught", "escaped", "pending")

# One query for the whole chain: each step is collected before the next starts, so the
# steps never multiply each other's rows.
#
# A failed call's other sessions are counted as the notice after a failed call counts
# them (`hook._precedent`, from `insight.failures`): the same failure key of the same
# command, or of any command for an error of the shell itself (`normalize.shell_sig`,
# older signatures included) or a call with no command; every session but the
# instruction's own conversation and its subagents (a subagent's call belongs to the
# instruction that started it, so its parent and siblings are not other sessions). One got past it when a later call of that failed call's command, within
# RECOVERY_HOPS calls, succeeded, neither line compound and the success not dated before
# the failure (parallel calls: a result may come back before an earlier call's).
CHAIN = f"""
MATCH (i:Intent {{id: $id}})
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, l.id AS loop
OPTIONAL MATCH (c:Call)-[:DURING]->(i)
OPTIONAL MATCH (s:Session)-[:HAS_CALL]->(c)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
OPTIONAL MATCH (c)-[:FAILED_WITH]->(e:ErrorSig)
WITH i, loop, c, k, e,
     CASE WHEN i.agent IS NOT NULL AND i.session_id IS NOT NULL
          THEN i.agent + ':' + i.session_id ELSE s.id END AS own,
     CASE WHEN e.sig =~ $nomatch THEN 'nomatch' WHEN e.sig =~ $equals THEN 'equals' END AS shell
OPTIONAL MATCH (oe:ErrorSig)
WHERE oe.sig = e.sig OR (shell = 'nomatch' AND oe.sig =~ $nomatch)
   OR (shell = 'equals' AND oe.sig =~ $equals)
OPTIONAL MATCH (os:Session)-[:HAS_CALL]->(oc:Call)-[:FAILED_WITH]->(oe)
WHERE os.id <> own AND NOT os.id STARTS WITH (own + '/agent-')
  AND (shell IS NOT NULL OR k IS NULL OR (oc)-[:RAN]->(k))
OPTIONAL MATCH (oc)-[:RAN]->(ok:Command)
OPTIONAL MATCH (oc)-[:NEXT*1..{RECOVERY_HOPS}]->(g:Call {{ok: true}})-[:RAN]->(ok)
WHERE coalesce(oc.compound, false) = false AND coalesce(g.compound, false) = false
  AND (oc.ts IS NULL OR g.ts IS NULL OR g.ts >= oc.ts)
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
WITH i, loop, calls, gates, r, who, f,
     collect({{key: pg.id, name: pg.name, project: pg.project}}) AS adopted
WITH i, loop, calls, gates, r, who,
     collect({{key: f.id, severity: f.severity, first_event: f.first_event, adopted: adopted}}) AS findings
WITH i, loop, calls, gates,
     collect({{id: r.id, labels: labels(r), ts: r.ts, round: r.round, model: r.model,
              kind: who.kind, reviewer: who.name, findings: findings}}) AS reviews
RETURN properties(i) AS intent, loop, calls, gates, reviews
"""

# The `top` most recent instructions are chosen first; only theirs are read further.
_LIST = """
MATCH (i:Intent)
WITH i ORDER BY i.ts DESC, i.id DESC LIMIT $top
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, l.id AS loop
OPTIONAL MATCH (c:Call)-[:DURING]->(i)
WITH i, loop, count(DISTINCT c) AS calls
OPTIONAL MATCH (gf:GateFailure)-[:FOR]->(i)
OPTIONAL MATCH (gf)-[:OF]->(g:Gate)
WITH i, loop, calls,
     collect({id: gf.id, gate: g.name, status: gf.status, attempts: gf.attempts,
              runs_to_pass: gf.runs_to_pass}) AS gates
OPTIONAL MATCH (r)-[:REVIEWS]->(i)
OPTIONAL MATCH (r)-[:RAISED]->(f:Finding)
WITH i, loop, calls, gates, count(DISTINCT f) AS findings
RETURN i.id AS id, i.ts AS ts, loop, calls, gates, findings
ORDER BY ts DESC, id DESC
"""

_ANY = "MATCH (i:Intent) RETURN count(i) AS n"

# Repeats (plan S12): a command failure is counted per session, a gate failure and a
# finding per instruction; seen = how many, repeats = those after the first. An error of
# the shell itself is one failure whatever the command, told as zsh's, as the notice
# after a failed call and `faildex check` tell it.
_COMMAND_REPEATS = """
MATCH (s:Session)-[:HAS_CALL]->(c:Call)-[:FAILED_WITH]->(e:ErrorSig)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
WITH s, c, k, e.sig AS raw,
     CASE WHEN e.sig =~ $nomatch THEN $nomatch_sig WHEN e.sig =~ $equals THEN $equals_sig END AS shell
WITH CASE WHEN shell IS NULL THEN coalesce(k.template, c.tool) ELSE 'zsh' END AS command,
     coalesce(shell, raw) AS sig, count(DISTINCT s) AS seen, min(c.ts) AS first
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
RETURN g.id AS gate_key, g.name AS gate, g.project AS project, sig, seen, first, caught,
       escaped, pending
"""

_FINDING_REPEATS = """
MATCH (r)-[:RAISED]->(f:Finding)
MATCH (r)-[:REVIEWS]->(i:Intent)
WITH f, i, max(CASE WHEN r:HumanReview THEN 1 ELSE 0 END) AS human
WITH f, count(i) AS seen, sum(human) AS human
OPTIONAL MATCH (f)-[:PROMOTED_TO]->(g:Gate)
RETURN f.id AS key, f.first_seen AS first, seen, human,
       collect({key: g.id, name: g.name, project: g.project}) AS adopted
"""

# The calls `faildex report` counts: dated ones (it tells the undated apart).
_LOOP_CALLS = """
MATCH (:Session)-[:HAS_CALL]->(c:Call)
WHERE c.ts IS NOT NULL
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


def _adopted(gates: list) -> list[dict]:
    """Adopted gates, one per gate key, in key order. Two projects may each have a gate
    of the same name: they stay two."""
    by_key = {g["key"]: g for g in gates if g.get("key") is not None}
    return [by_key[key] for key in sorted(by_key)]


def gate_labels(gates: list[dict]) -> dict[str, str]:
    """{gate key: what to show}: the gate's name, with its project when another gate of
    the list has the same name."""
    names = [g.get("name") or "-" for g in gates]
    out = {}
    for gate, name in zip(gates, names):
        same = names.count(name) > 1
        out[gate["key"]] = f"{name} ({gate.get('project') or '-'})" if same else name
    return out


def chain(db, intent_id: str) -> dict | None:
    """The chain of one failed instruction, from one query; None when the store has no
    instruction of that id."""
    rows = list(db.execute(CHAIN, {"id": intent_id, **_SHELL}))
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
    pairs: dict[tuple[str, str], dict] = {}
    for review in _present(row["reviews"]):
        kind = "human" if "HumanReview" in review["labels"] else "agent"
        findings = sorted(_present(review["findings"], "key"), key=lambda f: f["key"])
        for finding in findings:
            adopted = _adopted(finding["adopted"])
            finding["adopted"] = [g["key"] for g in adopted]
            for gate in adopted:
                pairs[(gate["key"], finding["key"])] = gate
        reviews.append({**review, "kind": kind, "findings": findings})
    reviews.sort(key=lambda r: (r["ts"] or "", r["id"]))
    return {
        "intent": row["intent"],
        "loop": row["loop"],
        "calls": calls,
        "gates": gates,
        "reviews": reviews,
        "adopted": [
            {"gate": gate["name"], "gate_key": key, "project": gate["project"], "finding": finding}
            for (key, finding), gate in sorted(pairs.items())
        ],
    }


def has_intents(db) -> bool:
    return next(iter(db.execute(_ANY)))["n"] > 0


def listing(db, top: int) -> list[dict]:
    """The `top` most recent failed instructions."""
    out = []
    for row in db.execute(_LIST, {"top": top}):
        gates = sorted(_present(row["gates"]), key=lambda g: (g["gate"] or "", g["id"]))
        out.append({**dict(row), "gates": gates})
    return out


def repeats(db) -> list[dict]:
    """One row per failure key: kind, unit, key, first (day), seen, repeats, and the
    counts of its kind. Sorted by repeats, most first."""
    rows = []
    shell = {**_SHELL, "nomatch_sig": NOMATCH_SIG, "equals_sig": EQUALS_SIG}
    for row in db.execute(_COMMAND_REPEATS, shell):
        rows.append(
            {"kind": "command", "unit": "session", "key": f"{row['command']}: {row['sig']}",
             "first": (row["first"] or "")[:10], "seen": row["seen"]}
        )
    gate_rows = list(db.execute(_GATE_REPEATS))
    gates = {r["gate_key"]: {"key": r["gate_key"], "name": r["gate"], "project": r["project"]}
             for r in gate_rows}
    labels = gate_labels(list(gates.values()))
    for row in gate_rows:
        rows.append(
            {"kind": "gate", "unit": "instruction", "key": f"{labels[row['gate_key']]}: {row['sig']}",
             "gate_key": row["gate_key"], "first": (row["first"] or "")[:10], "seen": row["seen"],
             "caught": row["caught"], "escaped": row["escaped"], "pending": row["pending"]}
        )
    for row in db.execute(_FINDING_REPEATS):
        adopted = _adopted(row["adopted"])
        labels = gate_labels(adopted)
        rows.append(
            {"kind": "finding", "unit": "instruction", "key": row["key"],
             "first": (row["first"] or "")[:10], "seen": row["seen"], "human": row["human"],
             "review_caught": row["seen"] - row["human"],
             "adopted": [labels[g["key"]] for g in adopted],
             "adopted_keys": [g["key"] for g in adopted]}
        )
    order = {"gate": 0, "finding": 1, "command": 2}
    for row in rows:
        row["repeats"] = max(row["seen"] - 1, 0)
    rows.sort(key=lambda r: (-r["repeats"], order[r["kind"]], r["first"], r["key"],
                             r.get("gate_key") or ""))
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
    digit of its path becomes `-`. Two folders can get the same name (`project.a` and
    `project_a`), so a log found here is used only if it ran in the folder (`ran_in`)."""
    path = str(Path(cwd).resolve()) if cwd is not None else os.getcwd()
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", path)


def same_folder(a: str | Path, b: str | Path) -> bool:
    """Whether two paths name one folder: the same file on disk when both exist (a
    folder named in another case on macOS, a link), else the same resolved path. A path
    that cannot be one (a NUL in it) is no folder."""
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except (OSError, ValueError):
        pass
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except (OSError, ValueError):
        return False


def ran_in(path: Path, folder: str | Path) -> bool:
    """Whether a Claude Code log ran in `folder`: the first line that names its working
    folder (`cwd`) names this one."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as lines:
            for line in lines:
                if '"cwd"' not in line:
                    continue
                try:
                    cwd = json.loads(line).get("cwd")
                except (ValueError, RecursionError, AttributeError):
                    continue
                if isinstance(cwd, str) and cwd:
                    return same_folder(cwd, str(folder))
    except (OSError, ValueError):
        return False
    return False


def latest_log(folder: Path, cwd: str | Path | None = None) -> Path | None:
    """The most recent log in `folder` that ran in `cwd` (the current folder)."""
    here = cwd if cwd is not None else os.getcwd()
    logs = [p for p in folder.glob("*.jsonl") if p.is_file()] if folder.is_dir() else []
    logs.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return next((p for p in logs if ran_in(p, here)), None)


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


# --- writing ---------------------------------------------------------------------


def stop_checks(events_path: Path | None, intent_id: str) -> list[dict]:
    """The report gate and requirement-list events of one instruction in the event log, in
    the order its Stops wrote them (stop_seq, event_seq). Empty when there are none or the
    log cannot be read."""
    from faildex.eventlog import ASKS_STOP_EVENTS, USER_GATE, read_events
    from faildex.eventlog import intent_id as make_id

    if events_path is None:
        return []
    found = []
    for event in read_events(events_path):
        if "session_id" not in event:
            continue
        if make_id(event["agent"], event["session_id"], event["prompt_id"]) != intent_id:
            continue
        report = str(event.get("gate", "")).startswith(USER_GATE)
        if event["event"] in ASKS_STOP_EVENTS or (
            report and event["event"] in ("gate_failed", "gate_caught", "gate_escaped")
        ):
            found.append(event)
    return found  # read_events gives them in eventlog.order_key order


REPEAT_FILE = Path(".faildex") / "repeat.json"
REPEAT_LIMIT = 1024 * 1024  # repeat.CONFIG_LIMIT: a larger file reads as empty
_KEY = re.compile(r"[0-9a-f]{16}")


def confirmed_requests(home: Path | None = None) -> int:
    """How many sentence keys the user confirmed as a correction (`faildex repeat confirm`):
    the keys of `confirmed` in `home`/.faildex/repeat.json (contract K: one per sentence
    key, however many share a finding key). Read by the rules of W1's repeat.settings(): a
    byte order mark is skipped; no file, one over 1 MiB, or one that does not parse
    (nested too deep included) counts 0."""
    path = (home or Path.home()) / REPEAT_FILE
    try:
        if path.stat().st_size > REPEAT_LIMIT:
            return 0
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return 0
    confirmed = data.get("confirmed") if isinstance(data, dict) else None
    if not isinstance(confirmed, dict):
        return 0
    return sum(
        1
        for key, finding in confirmed.items()
        if _KEY.fullmatch(key) and isinstance(finding, str) and _KEY.fullmatch(finding)
    )


def request_repeats(events_path: Path | None, home: Path | None = None) -> tuple[int, int]:
    """(requests sent again: distinct sentence keys of `prompt_repeat` events, confirmed:
    sentence keys the user confirmed, from `home`'s repeat.json; see confirmed_requests)."""
    from faildex.eventlog import read_events

    keys = set()
    if events_path is not None:
        keys = {e["key"] for e in read_events(events_path) if e["event"] == "prompt_repeat"}
    return len(keys), confirmed_requests(home)


def render_request_repeats(requests: int, confirmed: int) -> str | None:
    from faildex.i18n import t

    if not (requests or confirmed):
        return None
    return t("repeats.requests", requests=requests, confirmed=confirmed)


def _stop_line(event: dict) -> str:
    from faildex.i18n import t

    name, items = event["event"], ", ".join(event.get("items") or [])
    values = {"stop": event["stop_seq"]}
    if name.startswith("asks_"):
        if name == "asks_blocked":
            text = t("intent.stop.asks_blocked", reason=event["reason"])
            text += f" ({items})" if items else ""
        elif name == "asks_caught":
            text = t("intent.stop.asks_caught", runs=event.get("runs_to_pass", "-"))
        else:
            detail = event["reason"] + (f"; {items}" if items else "")
            text = t("intent.stop.asks_escaped", detail=detail)
    else:
        gate = event["gate"].removeprefix("user:")
        if name == "gate_failed":
            text = t("intent.stop.report_failed", gate=gate, attempt=event.get("attempt", "-"))
        elif name == "gate_caught":
            text = t("intent.stop.report_caught", gate=gate, runs=event.get("runs_to_pass", "-"))
        else:
            text = t("intent.stop.report_escaped", gate=gate, reason=event.get("reason", "-"))
    return "  - " + t("intent.stop.at", **values) + text


def _gate_state(gate: dict) -> str:
    from faildex.i18n import t

    status = t(f"intent.status.{gate['status']}") if gate["status"] in STATUSES else gate["status"]
    attempts = gate["attempts"] if gate["attempts"] is not None else "-"
    values = {"gate": gate["gate"] or "-", "status": status or "-", "attempts": attempts}
    if gate["status"] == "caught" and gate.get("runs_to_pass"):
        return t("intent.state_passed", runs=gate["runs_to_pass"], **values)
    return t("intent.state", **values)


TS_SOURCES = ("line", "event", "call")


def render_show(found: dict, texts: dict, stops: list[dict] | None = None) -> str:
    from faildex.eventlog import pick_text
    from faildex.i18n import t

    intent = found["intent"]
    none = "  " + t("intent.none")
    known = intent.get("ts_source") in TS_SOURCES
    source = t(f"intent.ts_source.{intent['ts_source']}") if known else "-"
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
            text = pick_text(texts, finding["first_event"], finding["key"]) or finding["key"]
            lines.append(f"    [{finding['severity'] or '-'}] {text}")
    if not found["reviews"]:
        lines.append(none)
    lines.append(t("intent.head.adopted", count=len(found["adopted"])))
    gates = {item["gate_key"]: {"key": item["gate_key"], "name": item["gate"],
                                "project": item["project"]} for item in found["adopted"]}
    labels = gate_labels(list(gates.values()))
    for item in found["adopted"]:
        gate = labels[item["gate_key"]]
        lines.append("  - " + t("intent.adopted", gate=gate, finding=item["finding"]))
    if not found["adopted"]:
        lines.append(none)
    if stops:
        lines.append(t("intent.head.stops", count=len(stops)))
        lines += [_stop_line(event) for event in stops]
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


def _table(rows: list[list[str]], right: tuple[int, ...] = ()) -> list[str]:
    """Rows of cells as lines: each column as wide as its widest cell in terminal
    columns (Hangul takes two), two spaces between columns, `right` columns aligned
    right. The last column, when aligned left, is not padded."""
    from faildex.i18n import pad, width

    sizes = [max(width(row[n]) for row in rows) for n in range(len(rows[0]))]
    last = len(sizes) - 1
    lines = []
    for row in rows:
        cells = []
        for n, cell in enumerate(row):
            if n in right:
                cells.append(pad(cell, sizes[n], ">"))
            else:
                cells.append(cell if n == last else pad(cell, sizes[n]))
        lines.append("  ".join(cells))
    return lines


def render_repeats(rows: list[dict], every: bool) -> str:
    """The repeats table, or one line when no key repeated (`every`: every key)."""
    from faildex.i18n import t

    shown = [r for r in rows if every or r["repeats"]]
    if not shown:
        return t("repeats.none")
    table = [[t("repeats.col.kind"), t("repeats.col.unit"), t("repeats.col.first"),
              t("repeats.col.seen"), t("repeats.col.repeats"), t("repeats.col.key")]]
    for row in shown:
        key = row["key"]
        if row["kind"] == "gate":
            key += "  [" + t("repeats.gate", **{k: row[k] for k in STATUSES}) + "]"
        elif row["kind"] == "finding":
            detail = t("repeats.finding", human=row["human"], review=row["review_caught"])
            if row["adopted"]:
                detail += ", " + t("repeats.adopted", gates=", ".join(row["adopted"]))
            key += f"  [{detail}]"
        table.append([t(f"repeats.kind.{row['kind']}"), t(f"repeats.unit.{row['unit']}"),
                      row["first"] or "-", str(row["seen"]), str(row["repeats"]), key])
    return "\n".join([*_table(table, right=(3, 4)), t("repeats.legend")])


def render_by_loop(rows: dict[str, dict]) -> str:
    from faildex.i18n import t

    table = [[t("loop.col.way"), t("report.col.calls"), t("report.col.failed"),
              t("report.col.per_1000"), t("loop.col.intents"), t("loop.col.caught"),
              t("loop.col.escaped"), t("loop.col.pending"), t("loop.col.human")]]
    for style, row in rows.items():
        rate = f"{1000 * row['failed'] / row['calls']:.1f}" if row["calls"] else "-"
        table.append([style, f"{row['calls']:,}", f"{row['failed']:,}", rate,
                      *(f"{row[k]:,}" for k in ("intents", "caught", "escaped", "pending", "human"))])
    return "\n".join([*_table(table, right=tuple(range(1, 9))), t("loop.legend")])
