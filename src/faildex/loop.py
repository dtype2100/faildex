"""How a person worked on an instruction: in, on or out of the loop, as inferred from a
Claude Code transcript and the settings. faildex does not run any of these ways of
working; it only files failures under the way they happened (contract section 10).

The class is a pure function of (log fields, settings). Rule `v1`, first match wins:
1. headless (`entrypoint` is `sdk-cli`)             -> out
2. the instruction starts with a configured prefix  -> out (another agent wrote it)
3. permission mode `default` or `plan`              -> in
4. `auto`, `acceptEdits`, `bypassPermissions`, `dontAsk` -> on
5. anything else, no value included                 -> unknown

A subagent's call is `out`; a call of another agent, or one without an instruction id,
is `unknown`. It is an estimate: counts per class carry their sample size.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

LOOP_RULE = "v1"
STYLES = ("in", "on", "out", "unknown")
_IN = frozenset({"default", "plan"})
_ON = frozenset({"auto", "acceptEdits", "bypassPermissions", "dontAsk"})


def classify(*, entrypoint: str | None, prefix_match: bool, permission_mode: str | None) -> str:
    """The way of working of one instruction (rule v1)."""
    if entrypoint == "sdk-cli":
        return "out"
    if prefix_match:
        return "out"
    if permission_mode in _IN:
        return "in"
    if permission_mode in _ON:
        return "on"
    return "unknown"


def call_loop(agent: str, *, sidechain: bool, prompt_id: str | None, style: str | None) -> str:
    """The way of working of one call, given the class `style` its instruction had."""
    if agent != "claude-code":
        return "unknown"
    if sidechain:
        return "out"
    if not prompt_id or style is None:
        return "unknown"
    return style


def matches(text: str, prefixes: Iterable[str]) -> bool:
    """Whether the instruction starts (after leading blanks) with one of the prefixes."""
    start = text.lstrip()
    return any(prefix and start.startswith(prefix) for prefix in prefixes)


def prefixes(extra: Iterable[str] = ()) -> tuple[str, ...]:
    """The configured prompt prefixes: `agent_prompt_prefixes` of `~/.faildex/config.json`
    and those given on the command line, sorted, without empty or repeated ones."""
    from faildex.i18n import config_path

    found = [p for p in extra if isinstance(p, str) and p]
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    listed = data.get("agent_prompt_prefixes") if isinstance(data, dict) else None
    if isinstance(listed, list):
        found += [p for p in listed if isinstance(p, str) and p]
    return tuple(sorted(set(found)))


def config_hash(found: Iterable[str]) -> str:
    """`loop_config`: the first 8 hex of sha256 of the sorted prefixes joined by newlines."""
    text = "\n".join(sorted(set(found)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
