"""Synthetic agent logs for the automatic rule tests: invented sessions, no real records."""

from __future__ import annotations

import json
from pathlib import Path

GLOB = "(eval):1: no matches found: *.py"
EQUALS = "(eval):1: ==== not found"
FIELD = (
    "invalid arguments for act: action: unknown field `action`, "
    "expected one of `page`, `kind`, `ref`, `fields`"
)
VARIANT = "invalid arguments for act: kind: unknown variant `tap`, expected one of `click`, `type`, `fill`"
MISSING = "invalid arguments for navigate: (root): missing field `url`"
REF = "act failed: unknown ref e12; take a new snapshot."


def bash(command: str, error: str | None = None, ts: str | None = None) -> tuple:
    return ("Bash", {"command": command}, error, ts)


def tool(name: str, error: str | None = None, ts: str | None = None, **args) -> tuple:
    return (name, args, error, ts)


def claude(
    path: Path,
    session: str,
    calls: list[tuple],
    agent_id: str | None = None,
    day: str = "2026-11-17",
) -> Path:
    """A Claude Code transcript with these calls, each (tool, input, error or None, ts or
    None); an error text marks a failure. With `agent_id`, a subagent's transcript."""
    lines = []
    for n, (name, args, error, ts) in enumerate(calls):
        stamp = ts or f"{day}T09:{n:02d}:00.000Z"
        common = {"sessionId": session, "timestamp": stamp}
        if agent_id:
            common |= {"isSidechain": True, "agentId": agent_id}
        use = f"{session}-{agent_id or 'main'}-{n}"
        lines.append(
            {
                "type": "assistant",
                **common,
                "message": {
                    "content": [
                        {"type": "tool_use", "id": f"toolu_{use}", "name": name, "input": args}
                    ]
                },
            }
        )
        content = "ok" if error is None else error
        if error is not None and name == "Bash":
            content = f"Exit code 1\n{error}"
        lines.append(
            {
                "type": "user",
                **common,
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"toolu_{use}",
                            "is_error": error is not None,
                            "content": content,
                        }
                    ]
                },
            }
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    return path
