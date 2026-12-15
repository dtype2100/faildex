"""`faildex gate replay --report`: the report gates run again over the Claude Code sessions
on this machine, to weigh enforcing them before anyone does.

It answers one question: what would blocking have cost, and is there a sign that people
correct this form? It reads transcripts and counts. It writes nothing, asks no model, and
no word of a prompt or an answer leaves this module: only ids, counts, shares of usage and
places (`PATH:LINE`).

- An **instruction** is one `promptId` of the main thread: what a person typed, the notice
  of a finished task, another agent's message. Its first line with text gives its time,
  place and kind. The window is counted back from the newest one, so the same files give
  the same result on any day.
- An **answer** is the text of a message that ended a turn, from its last line with text:
  the line the Stop hook takes when it reads the transcript. It is judged as the hook
  judges it: `reportgate.applies`, `gatehook.exempt`, then `reportgate.check`; the gate
  need not be trusted. It is an answer to the promptId of the last user line before it,
  in that instruction's own file only: the hook keeps its state by session, and a
  conversation continued in another file is another session.
- **Usage** is tokens weighed by their price against new input (WEIGHTS), each API message
  once. A subagent's usage belongs to the instruction that started it. A main-thread user
  line without a promptId ends the instruction before it: what follows is a copy of older
  lines, no answer and no call that reads one again.
- **One block** costs the call made once more, the answer written and kept a second time,
  and that answer read again by every later call until the conversation is compacted
  (`_block`). It takes the second answer to be as long as the first: an estimate.

See docs/report-gates.md, "Replay past sessions".
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from faildex import corrections, gatehook, repeat
from faildex import reportgate as rg
from faildex.adapters.claude_code import AGENT, _prompt_text, _records, _str
from faildex.eventlog import intent_id, second

# The price of a token against a new input token, the same for every model: what is
# compared is a share of all usage, which a model's own ratios hardly move.
WEIGHTS = {"input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5}
GIVE_UP = 5  # a gate that leaves this many answers unfinished is not replayed any further
MOST_TOKENS = 10**12  # more than any API message holds: a count above it is damaged
QUESTION = "question"
_TIME = "%Y-%m-%dT%H:%M:%SZ"


@dataclass
class _Answer:
    text: str
    mode: object  # the permission mode in force
    entrypoint: str | None  # the session's, as the line or one before it says
    message: str  # the API message's id
    source: str  # PATH:LINE
    context: tuple[str, int]  # its file, and how often that was compacted before it
    calls: int  # the main thread's messages in the file so far, this one included
    later: int = 0  # those after it that read it again


@dataclass
class _Instruction:
    intent: str
    ts: str | None
    file: str
    source: str  # PATH:LINE
    person: bool
    correction: bool  # a person's, and it reads like one (corrections.candidate)
    agent_prompt: bool  # another agent wrote it, by `agent_prompt_prefixes`
    answers: list[_Answer] = field(default_factory=list)


@dataclass
class _Logs:
    """What the transcripts hold."""

    instructions: dict[str, _Instruction] = field(default_factory=dict)  # by promptId, as read
    # File by file, as its lines were written: (promptId, None) where an instruction begins,
    # (promptId, message id) where a main-thread API message is first seen with a promptId,
    # (promptId, answer) for an answer to an instruction of the same file
    order: list[list[tuple[str, str | _Answer | None]]] = field(default_factory=list)
    usage: dict[str, tuple] = field(default_factory=dict)  # message id: (promptId, tokens)
    placed: set[str] = field(default_factory=set)  # the message ids of the main thread's calls
    answered: set[str] = field(default_factory=set)  # the message ids taken as answers
    files: int = 0
    unreadable: int = 0


class _Verdict(NamedTuple):
    """A gate on one answer: it fails with `code`, it is not judged for the reason `why`,
    or, with neither, it passes."""

    code: str | None = None
    why: str | None = None


def replay(root: Path, gates: list, home: Path, days: int) -> dict | None:
    """What `faildex gate replay --report --json` prints, the gate file aside; None when no
    transcript under `root` holds an instruction with a promptId and a time."""
    logs = _read(root, home)
    times = [found.ts for found in logs.instructions.values() if found.ts]
    if not times:
        return None
    last = max(times)
    try:
        start = (datetime.strptime(last, _TIME) - timedelta(days=days)).strftime(_TIME)
    except (ValueError, OverflowError):  # the window reaches back past the year 1
        start = ""
    kept = {key: one for key, one in logs.instructions.items() if one.ts and one.ts >= start}
    spent = dict.fromkeys(kept, 0.0)
    alone = dict.fromkeys(kept, 0.0)  # what its subagents spent: no main-thread line has it
    for key, (prompt, tokens) in logs.usage.items():
        if prompt in kept:
            spent[prompt] += _price(tokens)
            if key not in logs.placed:
                alone[prompt] += _price(tokens)
    return {
        "claude": str(root),
        "days": days,
        "first": min(one.ts for one in kept.values()),
        "last": last,
        "files": logs.files,
        "unreadable": logs.unreadable,
        "instructions": len(kept),
        "answered": sum(bool(one.answers) for one in kept.values()),
        "usage": round(sum(spent.values())),
        "weights": dict(WEIGHTS),
        "gates": [_gate(gate, logs, kept, spent, alone) for gate in gates],
    }


# Reading the transcripts ----------------------------------------------------------------------


def _read(root: Path, home: Path) -> _Logs:
    logs = _Logs()
    for path in sorted(Path(root).rglob("*.jsonl")):
        logs.files += 1
        try:
            readable = path.is_file()  # not a folder, nor a pipe that would never end
            if readable:
                _read_file(path, logs, home)
        except OSError:
            readable = False
        logs.unreadable += not readable
    return logs


def _read_file(path: Path, logs: _Logs, home: Path) -> None:
    prompt = mode = entry = None
    events: list[tuple] = []
    calls: set[str] = set()  # the main thread's messages so far
    taken: set[str] = set()  # those made answers here
    compacted = 0
    open_answers: list[_Answer] = []  # those of the context being read
    run = last = None  # the main thread's message being read, and the answer made of it

    def close() -> None:
        for answer in open_answers:
            answer.later = len(calls) - answer.calls
        open_answers.clear()

    for line, record in _records(path):
        side = record.get("isSidechain") is True  # a subagent's own transcript
        mode = record.get("permissionMode") or mode
        entry = _str(record.get("entrypoint")) or entry
        if record.get("type") == "user":
            found = record.get("promptId")
            if not side:
                run = last = None
            if not repeat.valid_id(found):
                if not side:
                    prompt = None
                continue
            # A background subagent's later tool results carry the main thread's newer id.
            if not side or prompt is None:
                prompt = found
            text = _prompt_text(record)
            if side or not text or found in logs.instructions:
                continue
            session = record.get("sessionId")
            if not repeat.valid_id(session):  # a damaged line: the file is named after it
                session = path.stem
            person = _by_person(record, entry, text, home)
            logs.instructions[found] = _Instruction(
                intent=intent_id(AGENT, session, found),
                ts=second(record.get("timestamp")),
                file=str(path),
                source=f"{path}:{line}",
                person=person,
                correction=person and bool(corrections.candidate(text, home)),
                agent_prompt=rg.agent_prompt(text, home),
            )
            events.append((found, None))
        elif record.get("type") == "system" and record.get("subtype") == "compact_boundary":
            close()
            compacted += 1
            run = last = None
        elif record.get("type") == "assistant":
            message = record.get("message")
            key = message.get("id") if isinstance(message, dict) else None
            if not isinstance(key, str):
                continue
            _count_usage(logs, key, prompt, message.get("usage"))
            if side or prompt is None:  # a subagent's, or older lines repeated
                continue
            if key != run:
                run, last = key, None
            calls.add(key)
            if key not in logs.placed:
                logs.placed.add(key)
                events.append((prompt, key))
            text = gatehook._assistant_text(record)
            ended = message.get("stop_reason") == "end_turn" and text
            if not ended or record.get("isApiErrorMessage") is True:
                continue
            if last is not None:  # its text goes on in this line: the hook reads the last
                last.text, last.source = text, f"{path}:{line}"
                continue
            if key in taken or key in logs.answered:
                continue
            taken.add(key)
            last = _Answer(
                text=text,
                mode=mode,
                entrypoint=entry,
                message=key,
                source=f"{path}:{line}",
                context=(str(path), compacted),
                calls=len(calls),
            )
            events.append((prompt, last))
            open_answers.append(last)
    close()
    # Once the file is read, its instructions are known, those after their answers too.
    logs.order.append([])
    for prompt, item in events:
        if isinstance(item, _Answer):
            one = logs.instructions.get(prompt)
            if one is None or one.file != str(path):
                continue  # its instruction is in another file, or in none
            one.answers.append(item)
            logs.answered.add(item.message)
        logs.order[-1].append((prompt, item))


def _by_person(record: dict, entry: str | None, text: str, home: Path) -> bool:
    """Not a line Claude Code adds (`isMeta`, the summary a compaction leaves), not one of
    a headless run (`entry`, as the line or one before it says), and not one that says so
    by how it starts."""
    if record.get("isMeta") is True or record.get("isCompactSummary") is True:
        return False
    if str(entry).startswith(rg.HEADLESS_PREFIX):
        return False
    return corrections.by_person(text, home)


def _count_usage(logs: _Logs, key: str, prompt: str | None, usage: object) -> None:
    """Count an API message once, however many lines and files hold it: a continued
    session's file repeats earlier ones without their promptId, some without their tokens."""
    known, tokens = logs.usage.get(key, (None, (0, 0, 0, 0, 0)))
    logs.usage[key] = (known or prompt, max(tokens, _tokens(usage), key=sum))


# Usage ------------------------------------------------------------------------------------------


def _tokens(usage: object) -> tuple[int, ...]:
    """The tokens of one API message in the order of WEIGHTS. A count that is missing, no
    whole number, below 0 or above MOST_TOKENS is 0; a cache write that does not say for
    how long is for 5 minutes."""
    usage = usage if isinstance(usage, dict) else {}

    def count(box: object, name: str) -> int:
        value = box.get(name) if isinstance(box, dict) else None
        return value if type(value) is int and 0 <= value <= MOST_TOKENS else 0

    written = count(usage, "cache_creation_input_tokens")
    hour = min(written, count(usage.get("cache_creation"), "ephemeral_1h_input_tokens"))
    return (
        count(usage, "input_tokens"),
        written - hour,
        hour,
        count(usage, "cache_read_input_tokens"),
        count(usage, "output_tokens"),
    )


def _price(tokens: tuple[int, ...]) -> float:
    return sum(count * weight for count, weight in zip(tokens, WEIGHTS.values()))


def _block(tokens: tuple[int, ...], later: int) -> float:
    """What it costs to send the agent back once over an answer of these tokens, with
    `later` calls after it in the same context."""
    *context, output = tokens
    again = sum(context) + output * later  # read from the cache
    return WEIGHTS["cache_read"] * again + (WEIGHTS["output"] + WEIGHTS["cache_write_1h"]) * output


# One gate ---------------------------------------------------------------------------------------


def _judge(gate: rg.ReportGate, one: _Instruction, answer: _Answer) -> _Verdict:
    """The gate on one answer, in the Stop hook's order."""
    session = rg.Session(entrypoint=answer.entrypoint, agent_prompt=one.agent_prompt)
    if not rg.applies(gate, session):
        return _Verdict(why=rg.OTHER_SESSION)
    if gatehook.exempt({"permission_mode": answer.mode}, answer.text):
        return _Verdict(why=rg.PLAN if answer.mode == "plan" else QUESTION)
    (result,) = rg.check(answer.text, [gate], include_untrusted=True)
    return _Verdict(why=result.reason) if result.skipped else _Verdict(code=result.code)


def _verdicts(gate: rg.ReportGate, kept: dict) -> dict | None:
    """{an answer's message id: the verdict on it}; None once GIVE_UP answers were left
    unfinished (a pattern that backtracks without end takes 2 seconds for each)."""
    found = {}
    unfinished = 0
    for one in kept.values():
        for answer in one.answers:
            verdict = found[answer.message] = _judge(gate, one, answer)
            unfinished += verdict.why in (rg.TIMEOUT_REASON, rg.ERROR)
            if unfinished == GIVE_UP:
                return None
    return found


def _gate(gate: rg.ReportGate, logs: _Logs, kept: dict, spent: dict, alone: dict) -> dict:
    row = {
        "id": gate.id,
        "spec_sha256": rg.spec_hash(gate),
        "trust": gate.trust,
        "mode": gate.mode,
    }
    verdicts = _verdicts(gate, kept)
    if verdicts is None:
        return {**row, "gave_up": GIVE_UP, "would_block": None}
    blocked, times = [], []
    passed = unpriced = 0
    not_judged: Counter = Counter()
    costs: dict[str, float] = {}  # by message id: the block at each instruction's first failure
    for one in kept.values():
        judged = [(answer, verdicts[answer.message]) for answer in one.answers]
        failing = next((pair for pair in judged if pair[1].code), None)
        if failing is not None:
            answer, verdict = failing  # the hook, too, records a gate once per instruction
            tokens = logs.usage[answer.message][1]
            unpriced += not any(tokens)  # no transcript gave its usage
            costs[answer.message] = _block(tokens, answer.later)
            blocked.append({"intent": one.intent, "reason": verdict.code, "source": answer.source})
            times.append(one.ts)
        elif any(verdict.why is None for _, verdict in judged):
            passed += 1
        elif judged:
            not_judged[judged[0][1].why] += 1
    firsts: dict[tuple, float] = {}  # the first block of each context, as the lines were written
    for events in logs.order:
        for _, item in events:
            if isinstance(item, _Answer) and item.message in costs:
                firsts.setdefault(item.context, costs[item.message])
    every, first = sum(costs.values()), sum(firsts.values())
    groups, found = _corrections(logs, kept, verdicts, alone)
    took = sum(cost for cost, _ in found)
    total = sum(spent.values())

    def share(cost: float) -> float | None:
        return cost / total if total else None

    def needed(cost: float) -> float:
        return cost * len(found) / took  # over what one of them took on the mean

    return {
        **row,
        "judged": len(blocked) + passed,
        "not_judged": dict(sorted(not_judged.items())),
        "would_block": {
            "instructions": len(blocked),
            "reasons": dict(sorted(Counter(place["reason"] for place in blocked).items())),
            "first": min(times, default=None),
            "last": max(times, default=None),
        },
        "cost": {
            "every": share(every),
            "kept": share(first),
            "kept_instructions": len(firsts),
            "unpriced": unpriced,
        },
        "next": groups,
        "corrections_cost": share(took),
        "needed": {"every": needed(every), "kept": needed(first)} if took else None,
        "blocked": blocked,
        "corrections": [{**place, "share": share(cost)} for cost, place in found],
    }


def _corrections(logs: _Logs, kept: dict, verdicts: dict, alone: dict) -> tuple[dict, list]:
    """What the person said next, in the order the lines were written: a person's
    instruction goes by the answers the gate is for since their previous one in the file,
    `after_failing` when the gate failed any of them, else `after_others` (none: in
    neither). An instruction outside the window still ends what came before it. With the
    corrections after a failing answer, the most expensive first, each as (usage until the
    person's next instruction, place): the main thread's calls written in between, and
    what the subagents of each instruction begun in between spent."""
    groups = {
        name: {"instructions": 0, "corrections": 0} for name in ("after_failing", "after_others")
    }
    found: list[list] = []
    for events in logs.order:
        current = None
        failing: list[str] = []
        answered = False
        for prompt, item in events:
            if isinstance(item, str):  # a call of the main thread
                if current is not None and prompt in kept:
                    current[0] += _price(logs.usage[item][1])
                continue
            if item is not None:
                verdict = verdicts.get(item.message)  # none outside the window
                if verdict is None or verdict.why == rg.OTHER_SESSION:
                    continue
                answered = True
                if verdict.code:
                    failing.append(item.source)
                continue
            one = logs.instructions[prompt]
            if one.person:
                current = None
                if answered and prompt in kept:
                    group = groups["after_failing" if failing else "after_others"]
                    group["instructions"] += 1
                    group["corrections"] += one.correction
                if failing and one.correction and prompt in kept:
                    current = [0.0, {"intent": one.intent, "source": one.source, "after": failing}]
                    found.append(current)
                failing, answered = [], False
            if current is not None and prompt in kept:
                current[0] += alone[prompt]
    found.sort(key=lambda pair: -pair[0])
    return groups, found
