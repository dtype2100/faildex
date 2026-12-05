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


def prompt(
    text: str,
    prompt_id: str,
    mode: str | None = None,
    meta: bool = False,
    blocks: bool = False,
    ts: str | None = None,
) -> dict:
    """A user's instruction line in `claude`'s list: its text (as one string, or as text
    blocks with `blocks`), its `promptId`, the `permission-mode` record before it when
    `mode` is given, and `isMeta` for a line the system put in."""
    return {"prompt": text, "id": prompt_id, "mode": mode, "meta": meta, "blocks": blocks, "ts": ts}


def permission_mode(mode: str) -> dict:
    """A `permission-mode` record on its own in `claude`'s list (the mode changed)."""
    return {"mode_only": mode}


def claude(
    path: Path,
    session: str,
    calls: list,
    agent_id: str | None = None,
    day: str = "2026-11-17",
    entrypoint: str | None = None,
    prompt_id: str | None = None,
) -> Path:
    """A Claude Code transcript with these calls, each (tool, input, error or None, ts or
    None); an error text marks a failure. With `agent_id`, a subagent's transcript.

    The list may also hold `prompt(...)` and `permission_mode(...)` items: every call
    after a prompt carries its `promptId` on the result line, as Claude Code writes it.
    `prompt_id` gives the calls before any prompt one (a subagent's calls carry the
    parent's). `entrypoint` goes on every message line."""
    lines = []
    current = prompt_id
    n = 0
    for item in calls:
        if isinstance(item, dict):
            stamp = item.get("ts") or f"{day}T08:{len(lines) % 60:02d}:00.000Z"
            mode = item.get("mode_only") or item.get("mode")
            if mode:
                lines.append({"type": "permission-mode", "permissionMode": mode, "sessionId": session})
            if "prompt" not in item:
                continue
            current = item["id"]
            text = item["prompt"]
            content = [{"type": "text", "text": text}] if item["blocks"] else text
            line = {
                "type": "user",
                "sessionId": session,
                "timestamp": stamp,
                "promptId": current,
                "message": {"role": "user", "content": content},
            }
            if item["meta"]:
                line["isMeta"] = True
            if entrypoint:
                line["entrypoint"] = entrypoint
            if agent_id:
                line |= {"isSidechain": True, "agentId": agent_id}
            lines.append(line)
            continue
        name, args, error, ts = item
        stamp = ts or f"{day}T09:{n:02d}:00.000Z"
        common = {"sessionId": session, "timestamp": stamp}
        if agent_id:
            common |= {"isSidechain": True, "agentId": agent_id}
        if entrypoint:
            common["entrypoint"] = entrypoint
        use = f"{session}-{agent_id or 'main'}-{n}"
        n += 1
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
        result = {"type": "user", **common}
        if current:
            result["promptId"] = current
        result["message"] = {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": f"toolu_{use}",
                    "is_error": error is not None,
                    "content": content,
                }
            ]
        }
        lines.append(result)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    return path
