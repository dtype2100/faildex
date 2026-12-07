"""faildex as MCP tools, so an agent can ask the graph before it acts.

Relate's own MCP server exposes raw Cypher. These tools answer the two
questions an agent has in the moment, using the same queries as the hook and
`faildex rules`:

    preflight(command)   what has gone wrong with this command before, and
                         how earlier sessions got past it
    evidence(failure)    where a failure was seen: sessions, agents, pointers
    recurring(top)       the failures that span the most sessions
    intent(id)           the chain of one failed instruction (`faildex intent show`),
                         with each finding's key and severity but never its text

The store is opened read-only for each call; the tools never write.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field

from faildex.insight import (
    Failure,
    attach_templates,
    below_threshold,
    failures,
    proposals,
    template_generation,
    warnings_for_line,
)
from faildex.normalize import command_templates, has_unquoted_equals, has_unquoted_glob, shell_sig
from faildex.store import open_store


def _summary(item: Failure) -> dict:
    return {
        "failure": item.sig,
        "command": item.command,
        "sessions": len(item.sessions),
        "calls": item.calls,
        "agents": sorted(item.agents),
        "recoveries": item.recovered,
        "usual_fix": item.fix,
        "share_of_runs": round(item.calls / item.runs, 3) if item.runs else None,
        "rule": item.rule(),
        "evidence": item.evidence,
    }


def preflight(store: Path, command: str, min_sessions: int = 2) -> dict:
    templates = command_templates(command)
    if not templates and not (has_unquoted_glob(command) or has_unquoted_equals(command)):
        return {"command": None, "commands": [], "known_failures": []}
    generation = template_generation(store)  # before the store is opened
    db = open_store(store)
    try:
        _, pairs = warnings_for_line(db, command, min_sessions)
        attach_templates(db, store, [item for _, item in pairs], generation)
        below = [] if pairs else below_threshold(db, command)
    finally:
        db.close()
    found = {
        "command": pairs[0][0] if pairs else (templates[0] if templates else None),
        "commands": templates,
        "known_failures": [{**_summary(item), "command": t} for t, item in pairs[:5]],
    }
    if below:
        # Failures on record that warn about nothing (`faildex check` says the same): each
        # command of the line that has any, counted as `insight.below_threshold`; the rule
        # is one failure's, these counts are all of the command's.
        found["below_threshold"] = [
            {
                "command": item.command,
                "failures": item.failures,
                "sessions": item.sessions,
                "rate": "n/a" if item.rate is None else item.rate,
            }
            for item in below
        ]
    return found


def evidence(store: Path, failure: str) -> dict:
    key = failure.strip().lower()
    key = shell_sig(key) or key
    generation = template_generation(store)  # before the store is opened
    db = open_store(store)
    try:
        known = failures(db)
        item = known.get(key) or known.get(failure)
        if item is not None:
            attach_templates(db, store, [item], generation)
    finally:
        db.close()
    if item is None:
        return {"failure": failure, "found": False}
    return {**_summary(item), "found": True, "fixes": dict(item.fixes.most_common())}


def recurring(store: Path, top: int = 10, min_sessions: int = 2) -> list[dict]:
    top = max(0, top)  # a negative slice would count from the end
    generation = template_generation(store)  # before the store is opened
    db = open_store(store)
    try:
        items = proposals(db, min_sessions)[:top]
        attach_templates(db, store, items, generation)
        return [_summary(item) for item in items]
    finally:
        db.close()


INTENT_DESCRIPTION = (
    "One failed instruction: its failed commands, gate failures, review findings (key and "
    "severity) and the gates adopted from them. Ids look like claude-code:<conversation>:<prompt>. "
    "A finding's text stays in the person's event log: `faildex intent show <id>` shows it "
    "in their terminal."
)


def intent(store: Path, intent_id: str) -> dict:
    """The chain `faildex intent show` prints, as JSON: the same query. A finding's text
    is not in the answer: it stays in the person's event log, and this tool never reads
    that log (`faildex intent show <id>` shows it in a terminal)."""
    from faildex import intents

    db = open_store(store)
    try:
        found = intents.chain(db, intent_id)
    finally:
        db.close()
    if found is None:
        return {"intent": intent_id, "found": False}
    return {"found": True, **found}


def _answer(ask, *args):
    """The tool's answer; a store that is not there (or will not open) is an error the
    agent reads, with the reason: the framework would show only 'Error executing tool'."""
    import relate
    from mcp.server.mcpserver.exceptions import ToolError

    try:
        return ask(*args)
    except (FileNotFoundError, relate.OperationalError) as err:
        raise ToolError(str(err)) from err


def serve(store: Path) -> None:
    from mcp.server.mcpserver import MCPServer

    from faildex import __version__

    server = MCPServer(
        "faildex",
        version=__version__,
        instructions="Failures coding agents repeated in earlier sessions, and how they were "
        "fixed. After a shell command fails, call preflight with it before retrying it.",
    )

    @server.tool(name="preflight", description="Known recurring failures of a shell command.")
    def _preflight(command: str) -> dict:
        return _answer(preflight, store, command)

    @server.tool(name="evidence", description="Sessions and log pointers for one failure key.")
    def _evidence(failure: str) -> dict:
        return _answer(evidence, store, failure)

    @server.tool(name="recurring", description="Failures that span the most sessions.")
    def _recurring(top: Annotated[int, Field(ge=0)] = 10) -> list[dict]:
        return _answer(recurring, store, top)

    @server.tool(
        name="intent",
        description=INTENT_DESCRIPTION,
    )
    def _intent(id: str) -> dict:
        return _answer(intent, store, id)

    server.run("stdio")
