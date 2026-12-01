"""Failures faildex can write an exact Fix for, so a rule can be picked without a person.

A rule is picked automatically only for a failure whose wording faildex knows: the zsh
glob and `=` errors of a shell call, and, from any other tool, an argument error that
names what the tool accepts (`invalid arguments for <tool>: <path>: unknown field ...`)
or a stale page reference. The judgement reads exactly the line `error_signature` made
the failure key from (`normalize.picked_line`), so a hint always belongs to its key.

A hint keeps only the words its template is made of: the tool, where in the arguments,
and the accepted names. Each must have a plain shape (letters, digits, `_`, `-`); any
other text gives no hint, so nothing else from the output is ever kept.
"""

from __future__ import annotations

import re

from faildex.normalize import _EQUALS, _NOMATCH, picked_line

SHELL_TOOL = "zsh"
MAX_TOKENS = 30
_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
_PATH = re.compile(r"\(root\)|[A-Za-z0-9_-]{1,40}(?:\.[A-Za-z0-9_-]{1,40})*")
_ARGS = re.compile(
    r"^(?:Error: )?invalid arguments for (?P<tool>[A-Za-z0-9_.:-]{1,64}): (?P<path>\S+): "
    r"(?P<rest>.*)$"
)
_FIELD = re.compile(r"^unknown field `(?P<x>[^`]*)`, expected one of (?P<list>.*)$")
_VARIANT = re.compile(r"^unknown variant `[^`]*`, expected one of (?P<list>.*)$")
_MISSING = re.compile(r"^missing field `(?P<x>[A-Za-z0-9_-]{1,40})`$")
_REF = re.compile(r"^act failed: unknown ref e\d+; take a new snapshot\.$")
_QUOTES = "`'\""


def _hint(template: str, tool: str, location: str = "", tokens: list[str] | None = None) -> dict:
    return {"template": template, "tool": tool, "location": location, "tokens": tokens or []}


def _names(listed: str) -> list[str] | None:
    """The names of an `expected one of` list, or None when any item is not a plain name
    or there are none or more than MAX_TOKENS."""
    names = []
    for item in listed.split(","):
        item = item.strip().rstrip(",.;").strip()
        if not item:
            continue
        if len(item) >= 2 and item[0] == item[-1] and item[0] in _QUOTES:
            item = item[1:-1]
        if not _NAME.fullmatch(item):
            return None
        names.append(item)
    return names if 0 < len(names) <= MAX_TOKENS else None


def _parent(path: str, field: str) -> str:
    """Where a named field sits: the path, less the field when the path ends with it."""
    if path == "(root)" or path == field:
        return "(root)"
    if path.endswith("." + field):
        return path[: -len(field) - 1]
    return path


def hint_of(text: str, shell: bool) -> dict | None:
    """The template hint of a failed call's output, or None when faildex cannot write an
    exact Fix for it. `shell` says whether the call ran a shell command: the zsh
    templates belong to shell calls only, the tool templates to every other call."""
    line = picked_line(text)
    if line is None:
        return None
    if shell:
        if _NOMATCH.match(line):
            return _hint("glob", SHELL_TOOL)
        if _EQUALS.match(line):
            return _hint("equals", SHELL_TOOL)
        return None
    if _REF.match(line):
        return _hint("ref", "act")
    found = _ARGS.match(line)
    if not found or not _PATH.fullmatch(found["path"]):
        return None
    tool, path, rest = found["tool"], found["path"], found["rest"]
    if field := _FIELD.match(rest):
        names = _names(field["list"])
        return _hint("field", tool, _parent(path, field["x"]), names) if names else None
    if variant := _VARIANT.match(rest):
        names = _names(variant["list"])
        return _hint("variant", tool, path, names) if names else None
    if missing := _MISSING.match(rest):
        return _hint("missing", tool, _parent(path, missing["x"]), [missing["x"]])
    return None


def conversation(agent: str, session_id: str) -> str:
    """The conversation a session belongs to: a Claude Code subagent's transcript
    (`<session>/agent-<id>`) counts with the session that started it."""
    return f"{agent}:{session_id.split('/agent-', 1)[0]}"


def keep(hints: dict | None, record, hint: dict | None) -> None:
    """File the hint of a failed call under the call's key, when the reader collects them."""
    if hints is not None and hint:
        hints[record.call_key] = {
            **hint,
            "conversation": conversation(record.agent, record.session_id),
            "ts": record.ts,
        }

