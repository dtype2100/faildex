"""Read Claude Code session transcripts (`.jsonl`) into `CallRecord`s.

A transcript holds one JSON object per line. An `assistant` record carries
`tool_use` blocks (the calls); a later `user` record carries the matching
`tool_result` block. Everything else is ignored, and a line that is not valid
JSON or not shaped as expected is skipped rather than raised.

Only normalized values leave this module: the command template and the error
signature. Raw command text and raw output are never put into a record.

`read_transcript` also says which instruction each call ran under (`promptId`) and
what each instruction line says about how the person worked (`permission-mode`
records, `entrypoint`, `isMeta`). The instruction's text is read only to hash it and
to match the configured prompt prefixes: a `Prompt` keeps its sha256 and its place,
never the text.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from faildex.autorule import hint_of, keep
from faildex.eventlog import storable
from faildex.normalize import command_template, error_signature, is_compound
from faildex.schema import CallRecord

AGENT = "claude-code"
SHELL_TOOL = "Bash"
_EXIT_CODE = re.compile(r"(?:<error>)?\s*Exit code:? (-?\d+)")


@dataclass
class _Call:
    seq: int
    tool_use_id: object
    tool: str
    command: str | None
    compound: bool
    ts: str | None
    line: int


@dataclass(frozen=True)
class Prompt:
    """One instruction line: where it is and what it says about the way of working."""

    prompt_id: str
    ts: str | None
    kind: str  # "typed" or "system"
    sha256: str
    source_path: str
    line: int
    permission_mode: str | None  # the last permission-mode record before the line
    entrypoint: str | None
    prefix_match: bool


@dataclass(frozen=True)
class CallMeta:
    """What a call's lines say beyond its record: its instruction, its tool_use id, and the
    permission mode and entrypoint in force when it was made."""

    prompt_id: str | None
    tool_use_id: str | None
    permission_mode: str | None
    entrypoint: str | None


@dataclass
class Transcript:
    """The instruction side of one transcript file."""

    path: str
    session_id: str  # as the store keys the session (a subagent's has /agent-<id>)
    prompts: dict[str, Prompt] = field(default_factory=dict)  # the first line per promptId
    calls: dict[int, CallMeta] = field(default_factory=dict)  # by the record's seq

    @property
    def conversation(self) -> str:
        """The conversation id: a subagent's transcript belongs to its parent's."""
        return self.session_id.split("/agent-", 1)[0]

    @property
    def sidechain(self) -> bool:
        return "/agent-" in self.session_id

    def splits(self, prompt_id: str) -> bool:
        """Whether the instruction id of `prompt_id` splits back into the same parts."""
        from faildex.eventlog import intent_id, split_intent

        parts = (AGENT, self.conversation, prompt_id)
        return split_intent(intent_id(*parts)) == parts

    def intent_of(self, seq: int) -> str | None:
        """The instruction id (contract section 1) of the call with this seq, if any."""
        meta = self.calls.get(seq)
        if meta is None or not meta.prompt_id:
            return None
        return f"{AGENT}:{self.conversation}:{meta.prompt_id}"


def _records(path: Path) -> Iterator[tuple[int, dict]]:
    """Yield (1-based line number, record) for every line that is a JSON object."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, start=1):
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict):
                yield number, record


def _blocks(record: dict, record_type: str, block_type: str) -> Iterator[dict]:
    """Yield the content blocks of one kind from a record of one type."""
    if record.get("type") != record_type:
        return
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, dict) and block.get("type") == block_type:
            yield block


def _text(content: object) -> str:
    """Flatten a tool_result content (a string or a list of text blocks) to text."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)


def _prompt_text(record: dict) -> str | None:
    """The text of an instruction line: a user line whose content is a string or holds
    text blocks (a tool_result block beside them is skipped; a line of tool_result
    blocks only is not an instruction line). None for any other line."""
    if record.get("type") != "user":
        return None
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
    return "\n".join(texts) if texts else None


def _str(value: object) -> str | None:
    """A field this reader added (`promptId`, `permissionMode`, `entrypoint`): text the
    store takes, else as if it were not there."""
    return value if value and storable(value) else None


def _session_id(record: dict) -> str | None:
    """Session id of a record; a subagent transcript gets its own id under the parent."""
    session_id = record.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return None
    agent_id = record.get("agentId")
    if record.get("isSidechain") is True and isinstance(agent_id, str) and agent_id:
        return f"{session_id}/agent-{agent_id}"
    return session_id


def _command(tool: str, tool_input: object) -> tuple[str | None, bool]:
    """(template, compound) of a shell call; (None, False) for other tools."""
    if tool != SHELL_TOOL or not isinstance(tool_input, dict):
        return None, False
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None, False
    return command_template(command), is_compound(command)


def result_failure(text: str, shell: bool) -> tuple[str | None, int | None]:
    """(error signature, exit code) of a failed tool result's whole text, as the store
    keeps them. The exit code is read only from a shell call's result, and only read:
    the text keeps its first line for the signature."""
    found = _EXIT_CODE.match(text) if shell else None
    return error_signature(text), int(found.group(1)) if found else None


def failed_call(command: str, text: str, session_id: str = "") -> CallRecord:
    """The record the store would hold for a failed Bash call with this command line and
    this result text (a PostToolUseFailure hook's `error`). Its `command` and `failure`
    are the store's keys: the same steps as `read_session`, so the hook and the store
    cannot disagree on them."""
    template, compound = _command(SHELL_TOOL, {"command": command})
    sig, code = result_failure(text, True)
    return CallRecord(
        agent=AGENT,
        session_id=session_id,
        seq=0,
        tool=SHELL_TOOL,
        ok=False,
        command=template,
        error_sig=sig,
        exit_code=code,
        compound=compound,
    )


def failed_tool_call(tool: str, text: str, session_id: str = "") -> CallRecord:
    """The record the store would hold for a failed call of a tool that is not the shell
    (`Read`, `Edit`, `mcp__<server>__<tool>`) with this result text: the same steps as
    `read_session`, so a hook and the store cannot disagree on its failure key."""
    sig, code = result_failure(text, tool == SHELL_TOOL)
    return CallRecord(
        agent=AGENT,
        session_id=session_id,
        seq=0,
        tool=tool,
        ok=False,
        command=None,
        error_sig=sig,
        exit_code=code,
        compound=False,
    )


def count_tool_uses(path: str | Path) -> int:
    """Number of tool_use blocks in the file, with or without a result."""
    return sum(
        1 for _, record in _records(Path(path)) for _ in _blocks(record, "assistant", "tool_use")
    )


def read_session(path: str | Path, hints: dict | None = None) -> list[CallRecord]:
    """Return one record per tool call that has a result, in file order.

    With `hints`, the template hint of each failed call that has one (`autorule`) is
    filed there under the call's key; the records themselves never carry it.

    `seq` numbers every tool_use block of the file from 0, so a call that never
    got a result leaves a gap in `seq` instead of shifting the calls after it.
    """
    return read_transcript(path, hints)[0]


def read_transcript(
    path: str | Path, hints: dict | None = None, prefixes: Iterable[str] = ()
) -> tuple[list[CallRecord], Transcript]:
    """The records `read_session` gives, and the instruction side of the same file, read
    in one pass. `prefixes` are the configured prompt prefixes (`loop.prefixes`)."""
    from faildex.loop import matches

    prefixes = tuple(prefixes)
    session_id = None
    calls: list[_Call] = []
    metas: list[tuple[str | None, str | None]] = []  # (permission mode, entrypoint) per call
    # tool_use_id -> (failed, error signature, exit code, time the result arrived, hint,
    # promptId of the result line); the first result of an id wins.
    results: dict[object, tuple] = {}
    tools: dict[object, str] = {}
    prompts: dict[str, Prompt] = {}
    mode: str | None = None

    for number, record in _records(Path(path)):
        session_id = session_id or _session_id(record)
        if record.get("type") == "permission-mode":
            mode = _str(record.get("permissionMode")) or mode
            continue
        text = _prompt_text(record)
        prompt_id = _str(record.get("promptId"))
        if text is not None and prompt_id and prompt_id not in prompts:
            ts = record.get("timestamp")
            system = record.get("isMeta") is True or text.lstrip().startswith("<")
            prompts[prompt_id] = Prompt(
                prompt_id=prompt_id,
                ts=ts if isinstance(ts, str) else None,
                kind="system" if system else "typed",
                sha256=hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                source_path=str(path),
                line=number,
                permission_mode=mode,
                entrypoint=_str(record.get("entrypoint")),
                prefix_match=matches(text, prefixes),
            )
        del text  # the instruction's text goes no further than its hash
        for block in _blocks(record, "assistant", "tool_use"):
            name = block.get("name")
            tool = name if isinstance(name, str) and name else "unknown"
            ts = record.get("timestamp")
            if block.get("id") in tools:
                continue  # the same call logged twice is one call
            command, compound = _command(tool, block.get("input"))
            call = _Call(
                seq=len(calls),
                tool_use_id=block.get("id"),
                tool=tool,
                command=command,
                compound=compound,
                ts=ts if isinstance(ts, str) else None,
                line=number,
            )
            calls.append(call)
            metas.append((mode, _str(record.get("entrypoint"))))
            if isinstance(call.tool_use_id, str):
                tools.setdefault(call.tool_use_id, tool)
        for block in _blocks(record, "user", "tool_result"):
            tool_use_id = block.get("tool_use_id")
            if not isinstance(tool_use_id, str) or tool_use_id in results:
                continue
            failed = bool(block.get("is_error"))
            sig = code = hint = None
            if failed:
                text_out = _text(block.get("content"))
                shell = tools.get(tool_use_id) == SHELL_TOOL
                sig, code = result_failure(text_out, shell)
                hint = hint_of(text_out, shell) if sig and hints is not None else None
            arrived = record.get("timestamp")
            results[tool_use_id] = (
                failed,
                sig,
                code,
                arrived if isinstance(arrived, str) else None,
                hint,
                prompt_id,
            )

    session_id = session_id or Path(path).stem
    found = Transcript(path=str(path), session_id=session_id)
    # A promptId whose instruction id does not split back into the same parts (a `:` in
    # it, or no conversation id left) counts as missing.
    good = {pid for pid in prompts if found.splits(pid)}
    found.prompts = {pid: line for pid, line in prompts.items() if pid in good}
    out = []
    for call, (call_mode, entrypoint) in zip(calls, metas):
        if not isinstance(call.tool_use_id, str) or call.tool_use_id not in results:
            continue
        failed, sig, code, arrived, hint, prompt_id = results[call.tool_use_id]
        record = CallRecord(
            agent=AGENT,
            session_id=session_id,
            seq=call.seq,
            tool=call.tool,
            ok=not failed,
            # When the outcome became known: a call may return long after it was made.
            ts=arrived or call.ts,
            command=call.command,
            error_sig=sig,
            source_path=str(path),
            source_line=call.line,
            exit_code=code,
            compound=call.compound,
        )
        keep(hints, record, hint)
        out.append(record)
        if prompt_id is not None and not found.splits(prompt_id):
            prompt_id = None
        found.calls[call.seq] = CallMeta(prompt_id, call.tool_use_id, call_mode, entrypoint)
    return out, found


def read_dir(root: str | Path, hints: dict | None = None) -> Iterator[CallRecord]:
    """Yield the records of every `*.jsonl` file under root, in path order."""
    for path in sorted(Path(root).rglob("*.jsonl")):
        try:
            yield from read_session(path, hints)
        except OSError:
            continue


def read_transcripts(
    root: str | Path, hints: dict | None = None, prefixes: Iterable[str] = ()
) -> Iterator[tuple[list[CallRecord], Transcript]]:
    """`read_transcript` of every `*.jsonl` file under root, in path order."""
    for path in sorted(Path(root).rglob("*.jsonl")):
        try:
            yield read_transcript(path, hints, prefixes)
        except OSError:
            continue
