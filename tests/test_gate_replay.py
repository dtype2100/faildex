"""`faildex gate replay --report`: the report gates run again over past Claude Code
sessions, to set what blocking would have cost beside the corrections that came next.

Every transcript here is synthetic; every file is in the test's own folder or home."""

import json
import os
from pathlib import Path

import pytest

from faildex import eventlog, gatehook
from faildex import reportgate as rg
from faildex.cli import main
from faildex.gatecli import ACTIONS, REPORT_ACTIONS
from faildex.i18n import CATALOG

ITEMS = "\n".join(f"- item {n}: what changed and how it was checked." for n in range(40))
LONG = "Here is the report.\n" + ITEMS  # over 1,500 characters, no summary: fails
GOOD = "Done.\n\n## Key summary\n- a\n- b\n- c\n\n## Work\n" + ITEMS
SHORT = "Done."
NOTICE = "<task-notification>a background task ended</task-notification>"
CORRECTION = "that is wrong"
STATUS = {"id": "status", "template": "status-summary", "mode": "shadow", "sessions": "human"}
KO = {"id": "ko", "template": "lang-ko", "mode": "shadow", "sessions": "human"}


class Log:
    """One transcript, record by record, in the shape Claude Code writes."""

    def __init__(self, session="s1", *, entrypoint="cli", sidechain=False):
        self.common = {"sessionId": session, "entrypoint": entrypoint, "isSidechain": sidechain}
        self.records = []

    def add(self, kind, **fields):
        self.records.append({"type": kind, **self.common, **fields})
        return self

    def user(self, prompt, text=None, ts="2026-01-02T00:00:00.000Z", **fields):
        """An instruction line, or the line of a tool result when there is no text."""
        result = [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]
        message = {"role": "user", "content": result if text is None else text}
        if prompt is not None:
            fields["promptId"] = prompt
        return self.add("user", timestamp=ts, message=message, **fields)

    def call(self, mid, text=None, *, stop=None, **usage):
        """One API message in two lines with the same id, usage and stop reason: its
        thinking, then its text (the end of a turn unless `stop` is given) or a tool call."""
        last = {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}
        if text is not None:
            last = {"type": "text", "text": text}
        stop = stop or ("tool_use" if text is None else "end_turn")
        for block in ({"type": "thinking", "thinking": "hm"}, last):
            message = {"id": mid, "role": "assistant", "stop_reason": stop, "content": [block]}
            self.add("assistant", message={**message, "usage": usage})
        return self

    def compact(self):
        return self.add("system", subtype="compact_boundary")

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(record, ensure_ascii=False) for record in self.records]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


def _gates(*gates):
    """The gates as the command loads them, from the home folder's file."""
    path = rg.gates_path(Path.home())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "gates": list(gates)}), encoding="utf-8")
    loaded = rg.load(Path.home())
    assert loaded.error is None, loaded.error
    return loaded.gates


def _replay(root, *gates, days=30):
    from faildex import gatereplay

    return gatereplay.replay(root, _gates(*(gates or (STATUS,))), Path.home(), days)


def _one(root, *gates, **options):
    """(the whole result, its only gate)."""
    found = _replay(root, *gates, **options)
    (gate,) = found["gates"]
    return found, gate


# Which answers fail --------------------------------------------------------------------------


@pytest.fixture
def plain(tmp_path, monkeypatch):
    monkeypatch.delenv("FAILDEX_AGENT_DRIVEN", raising=False)
    folder = tmp_path / "plain"
    folder.mkdir()
    return folder


def _write_config(**values):
    path = Path.home() / ".faildex" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values), encoding="utf-8")


# (session, entrypoint, permission mode, instruction, its answers): one instruction each.
CASES = {
    "summary-missing": ("cli", "default", "report", [LONG]),
    "status-missing": ("cli", "default", "report", ["## Key summary\n- a\n- b\n- c\n" + ITEMS]),
    "summary-short": ("cli", "default", "report", ["Done.\n## Key summary\n- a\n## W\n" + ITEMS]),
    "passes": ("cli", "default", "report", [GOOD]),
    "korean": ("claude-desktop", "default", "보고", ["완료.\n" + "항목을 고쳤습니다. " * 40]),
    "short": ("cli", "default", "report", [SHORT]),
    "question": ("cli", "default", "report", ["a word " * 60 + "\nGo on?"]),
    "relayed-question": ("cli", "default", "[PM] report", ["a word " * 60 + "\nGo on?"]),
    "json": ("cli", "default", "report", ['{"items": "' + "x" * 2000 + '"}']),
    "plan": ("cli", "plan", "report", [LONG]),
    "headless": ("sdk-cli", "default", "report", [LONG]),
    "relayed": ("cli", "default", "[PM] report", [LONG]),
    "fails-then-passes": ("cli", "default", "report", [LONG, GOOD]),
    "short-then-fails": ("cli", "default", "report", [SHORT, LONG]),
    "short-then-passes": ("cli", "default", "report", [SHORT, GOOD]),
    "short-then-question": ("cli", "default", "report", [SHORT, "a word " * 60 + "\nGo on?"]),
    "fails-twice": ("cli", "default", "report", ["## Key summary\n- a\n" + ITEMS, LONG]),
}


def test_the_replay_finds_what_the_stop_hook_records(plain, tmp_path, monkeypatch):
    """The same answers through the Stop hook and through the replay of their transcripts:
    the same instructions, gates and reason codes."""
    gates = _gates(
        STATUS,
        KO,
        {"id": "starts", "pattern": r"\ADone", "message": "Start with Done.", "mode": "shadow"},
        {"id": "no-x", "pattern": "xxx", "message": "No xxx.", "must": "not_match",
         "scope": "all", "mode": "shadow"},
    )  # fmt: skip
    rg.write_trust(Path.home(), gates)
    _write_config(agent_prompt_prefixes=["[PM] "])
    for name, (entrypoint, mode, text, answers) in CASES.items():
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
        payload = {"session_id": f"s-{name}", "prompt_id": f"p-{name}", "cwd": str(plain),
                   "permission_mode": mode, "transcript_path": "/dev/null"}  # fmt: skip
        gatehook.respond({**payload, "hook_event_name": "UserPromptSubmit", "prompt": text})
        # The transcript says the mode on the user's line only.
        log = Log(f"s-{name}", entrypoint=entrypoint)
        log.user(f"p-{name}", text, permissionMode=mode)
        log.call(f"t-{name}", LONG, stop="tool_use")  # text before a tool call: no answer
        for number, answer in enumerate(answers):
            stop = {"hook_event_name": "Stop", "last_assistant_message": answer}
            assert gatehook.respond({**payload, **stop}) == ""  # shadow: nothing is blocked
            log.call(f"m-{name}-{number}", answer)
            log.user(f"p-{name}", "Stop hook feedback: ...", isMeta=True)
        log.write(tmp_path / "logs" / f"{name}.jsonl")
    events = eventlog.read_events(Path.home() / ".faildex" / "events.jsonl")
    hook = {
        (f"claude-code:{e['session_id']}:{e['prompt_id']}", e["gate"], e["reason"])
        for e in events
        if e["event"] == "gate_would_block"
    }
    from faildex import gatereplay

    result = gatereplay.replay(tmp_path / "logs", rg.load(Path.home()).gates, Path.home(), 30)
    found = [
        (row["intent"], f"user:{gate['id']}", row["reason"])
        for gate in result["gates"]
        for row in gate["blocked"]
    ]
    assert len(found) == len(set(found)) and set(found) == hook
    assert {reason for _, _, reason in found} == set(rg.REASON_CODES)
    assert result["instructions"] == result["answered"] == len(CASES)
    status = result["gates"][0]
    assert status["would_block"]["instructions"] == 6 and status["judged"] == 8
    assert status["not_judged"] == {
        "other session": 3, "plan mode": 1, "question": 1, "short": 3, "structured": 1
    }  # fmt: skip


def test_a_blocked_instruction_is_listed_by_its_first_failing_answer(tmp_path):
    log = Log().user("p1", "report").call("m1", SHORT).call("m2", "## Key summary\n" + ITEMS)
    path = log.call("m3", LONG).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert gate["blocked"] == [
        {"intent": "claude-code:s1:p1", "reason": "status_missing", "source": f"{path}:5"}
    ]
    assert gate["would_block"] == {
        "instructions": 1,
        "reasons": {"status_missing": 1},
        "first": "2026-01-02T00:00:00Z",
        "last": "2026-01-02T00:00:00Z",
    }


def test_an_instruction_begins_at_its_first_line_with_text(tmp_path):
    """Not at a tool result that carries its id; an id with nothing else is none."""
    log = Log().user("p1", ts="2026-01-01T00:00:00Z").call("m0").user("p1", "report")
    log.call("m1", LONG).user("p2", ts="2026-01-03T00:00:00Z").call("m2", LONG)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["instructions"], found["first"]) == (1, "2026-01-02T00:00:00Z")
    assert [row["intent"] for row in gate["blocked"]] == ["claude-code:s1:p1"]


def test_an_answer_before_its_instructions_first_line_with_text_is_its(tmp_path):
    log = Log().user("p1").call("m0", LONG).user("p1", "report").call("m1", SHORT)
    path = log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["answered"], gate["judged"]) == (1, 1)
    assert [row["source"] for row in gate["blocked"]] == [f"{path}:3"]


@pytest.mark.parametrize("session", ["secret words", {"a": "secret words"}, None])
def test_a_session_id_that_is_no_id_gives_way_to_the_files_name(tmp_path, session):
    """Claude Code names a transcript after its session; the id of a damaged line carries
    no text out."""
    Log(session).user("p1", "report").call("m1", LONG).write(tmp_path / "s9.jsonl")
    _, gate = _one(tmp_path)
    assert [row["intent"] for row in gate["blocked"]] == ["claude-code:s9:p1"]


@pytest.mark.parametrize("prompt", ["a:b", "a b", "x" * 129])
def test_a_prompt_id_that_cannot_name_an_instruction_is_none(tmp_path, prompt):
    Log().user(prompt, "report").call("m1", LONG).write(tmp_path / "a.jsonl")
    Log("s2").user("p2", "report").call("m2", SHORT).write(tmp_path / "b.jsonl")
    found, _ = _one(tmp_path)
    assert found["instructions"] == 1


@pytest.mark.parametrize("stop", ["max_tokens", "stop_sequence", "refusal", "pause_turn"])
def test_only_the_end_of_a_turn_is_an_answer(tmp_path, stop):
    Log().user("p1", "report").call("m1", LONG, stop=stop).write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["answered"], gate["judged"]) == (0, 0)


def test_an_api_error_and_an_answer_without_an_instruction_are_no_answers(tmp_path):
    log = Log().call("m0", LONG).user("p1", "report").call("m1", LONG)
    for record in log.records[-2:]:
        record["isApiErrorMessage"] = True
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["instructions"], found["answered"]) == (1, 0)
    assert (gate["judged"], gate["not_judged"], gate["blocked"]) == (0, {}, [])


def test_records_that_are_not_as_expected_stop_nothing(tmp_path):
    log = Log().add("user").add("user", promptId=7, message="x").add("assistant", message=["x"])
    log.user(["p0"], "report")
    log.add("assistant", message={"id": None}).add("assistant", message={"id": ["m0"]})
    log.add("system").add(None)
    log.user("p1", "report", permissionMode=3).call("m1", LONG)
    log.records[-1]["entrypoint"] = 5
    path = log.write(tmp_path / "a.jsonl")
    with path.open("a", encoding="utf-8") as file:
        file.write('{"type": "assistant", "mess\n[1, 2]\n\n')
    _, gate = _one(tmp_path)
    assert [row["intent"] for row in gate["blocked"]] == ["claude-code:s1:p1"]


def test_an_answer_without_an_entrypoint_takes_its_sessions(tmp_path):
    log = Log(entrypoint="sdk-cli").user("p1", "report").call("m1", LONG)
    for record in log.records[1:]:
        del record["entrypoint"]
    log.write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert (gate["judged"], gate["not_judged"]) == (0, {"other session": 1})


def test_a_line_without_an_id_in_a_subagents_file_moves_none_of_its_usage(tmp_path):
    """Only the main thread's lines without an id are copies of older ones."""
    Log().user("p1", "report").call("m1", SHORT).write(tmp_path / "a.jsonl")
    agent = Log(sidechain=True).user("p1", "look at it").call("a1", input_tokens=10)
    agent.user(None).call("a2", input_tokens=100)
    agent.write(tmp_path / "a" / "subagents" / "agent-1.jsonl")
    found, _ = _one(tmp_path)
    assert found["usage"] == 110


@pytest.mark.parametrize("folder", ["s1/subagents", "t"])  # read before its session, and after
def test_a_subagents_answer_is_not_judged(tmp_path, folder):
    Log().user("p1", "report").call("m1", SHORT).write(tmp_path / "s1.jsonl")
    agent = Log(sidechain=True).user("p1", "look at it").call("a1", LONG)
    agent.write(tmp_path / folder / "agent-1.jsonl")
    _, gate = _one(tmp_path)
    assert (gate["judged"], gate["not_judged"]) == (0, {"short": 1})


# The window ----------------------------------------------------------------------------------


def test_the_window_ends_at_the_newest_instruction(tmp_path):
    """The same files give the same result on any day: the days are counted back from the
    newest instruction, and what came before them takes its usage with it."""
    log = Log().user("p1", "report", ts="2025-12-01T10:00:00Z").call("m1", LONG, input_tokens=5)
    log.user("p2", "report", ts="2025-12-20T10:00:00+09:00").call("m2", LONG, input_tokens=70)
    log.user("p3", "report", ts="2025-12-21T01:00:00Z").call("m3", LONG, input_tokens=900)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["first"], found["last"]) == ("2025-12-01T10:00:00Z", "2025-12-21T01:00:00Z")
    assert (found["days"], found["instructions"], found["usage"]) == (30, 3, 975)
    assert gate["would_block"]["first"] == found["first"]
    assert gate["would_block"]["last"] == found["last"]
    found, gate = _one(tmp_path, days=1)
    assert (found["first"], found["instructions"], found["usage"]) == (
        "2025-12-20T01:00:00Z",
        2,
        970,
    )
    assert gate["would_block"]["instructions"] == 2


def test_a_time_near_the_year_1_is_counted_back_without_error(tmp_path):
    """30 days before it there is no date: every instruction is in the window."""
    log = Log().user("p0", "report", ts="0001-01-01T00:00:00Z").call("m0", LONG)
    log.user("p1", "report", ts="0001-01-02T00:00:00Z").call("m1", LONG)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["instructions"], gate["would_block"]["instructions"]) == (2, 2)


def test_an_empty_line_is_not_the_first_line_with_text(tmp_path):
    log = Log().user("p1", "", ts="2026-01-01T00:00:00Z").user("p1", "report").call("m1", LONG)
    log.write(tmp_path / "a.jsonl")
    found, _ = _one(tmp_path)
    assert found["first"] == "2026-01-02T00:00:00Z"


def test_an_instruction_without_a_time_is_left_out_with_its_usage(tmp_path):
    log = Log().user("p1", "report", ts=None).call("m1", LONG, input_tokens=5)
    log.user("p2", "report").call("m2", LONG, input_tokens=7).write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["instructions"], found["usage"]) == (1, 7)
    assert [row["intent"] for row in gate["blocked"]] == ["claude-code:s1:p2"]


def test_first_and_last_go_by_time_not_by_file(tmp_path):
    log = Log().user("p1", "report", ts="2026-01-03T00:00:00Z").call("m1", LONG)
    log.write(tmp_path / "a.jsonl")
    log = Log("s2").user("p2", "report", ts="2026-01-01T00:00:00Z").call("m2", LONG)
    log.write(tmp_path / "b.jsonl")
    _, gate = _one(tmp_path)
    blocked = gate["would_block"]
    assert (blocked["first"], blocked["last"]) == ("2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z")


def test_no_instruction_gives_nothing(tmp_path):
    assert _replay(tmp_path) is None
    Log().user(None, "report").call("m1", LONG).write(tmp_path / "old.jsonl")  # no promptId
    assert _replay(tmp_path) is None


# Usage and cost ------------------------------------------------------------------------------


def test_tokens_weigh_by_their_price(tmp_path):
    split = {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 10}
    log = Log().user("p1", "report")
    log.call("m1", input_tokens=1, output_tokens=2, cache_read_input_tokens=30,
             cache_creation_input_tokens=110, cache_creation=split)  # fmt: skip
    log.call("m2", cache_creation_input_tokens=1000)  # not said for how long: 5 minutes
    log.call("m3", input_tokens=None, output_tokens=True, cache_read_input_tokens="9")
    log.call("m4", cache_creation_input_tokens=100,  # never more than was written
             cache_creation={"ephemeral_1h_input_tokens": 900})  # fmt: skip
    log.call("m5", input_tokens=-1000, output_tokens=2)  # no count of tokens: 0
    log.call("m6", output_tokens=10**400)
    log.write(tmp_path / "a.jsonl")
    found = _replay(tmp_path)
    expected = 1 + 5 * 2 + 0.1 * 30 + 1.25 * 100 + 2 * 10 + 1.25 * 1000 + 2 * 100 + 5 * 2
    assert found["usage"] == round(expected)
    assert found["weights"] == {
        "input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5
    }  # fmt: skip


@pytest.mark.parametrize(
    "usage", [None, "none", {"cache_creation": {"ephemeral_1h_input_tokens": 9}}]
)
def test_an_answer_without_usable_usage_is_counted_apart(tmp_path, usage):
    log = Log().user("p1", "report").call("m1", LONG)
    for record in log.records[1:]:
        record["message"]["usage"] = usage
        if usage is None:
            del record["message"]["usage"]
    log.user("p2", "next").call("m2", SHORT, input_tokens=7).write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["usage"], gate["would_block"]["instructions"]) == (7, 1)
    assert (gate["cost"]["every"], gate["cost"]["unpriced"]) == (0, 1)


@pytest.mark.parametrize("names", [("a", "b"), ("b", "a")])
def test_usage_is_counted_once_in_its_own_instruction(tmp_path, names):
    """A continued session's file repeats an answer, its instruction's id and most of its
    tokens left out; a background subagent's later tool results carry the main thread's newer id.
    Neither moves usage nor counts it twice, whichever file is read first."""
    first, second = names
    log = Log().user("p0", "start", ts="2025-01-01T00:00:00Z").call("m0", SHORT, input_tokens=10**6)
    log.user("p1", "report").call("m1", LONG, cache_read_input_tokens=10)
    log.user("p2", CORRECTION).call("m2", SHORT, input_tokens=1000)
    log.write(tmp_path / f"{first}.jsonl")
    copy = Log("s2").user(None, "report").call("m1", LONG, input_tokens=2)  # less in all
    copy.write(tmp_path / f"{second}.jsonl")
    agent = Log(sidechain=True).user("p1", "look at it").call("a1", input_tokens=10)
    agent.user("p2").call("a2", "Found it.", input_tokens=100)
    agent.write(tmp_path / first / "subagents" / "agent-1.jsonl")
    found, gate = _one(tmp_path)
    assert found["usage"] == 1111
    assert gate["would_block"]["instructions"] == 1
    (correction,) = gate["corrections"]
    assert correction["share"] == pytest.approx(1000 / 1111)


def test_an_answer_copied_after_a_compaction_counts_once(tmp_path):
    """It stays with the instruction it answered, and so does its usage."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=10).compact()
    log.user("p2", CORRECTION).call("m1", LONG, input_tokens=10).call("m2", SHORT, input_tokens=90)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert (found["usage"], gate["would_block"]["instructions"]) == (100, 1)
    assert gate["corrections"][0]["share"] == pytest.approx(90 / 100)


@pytest.mark.parametrize("texts", [(SHORT, LONG), (LONG, SHORT)])
def test_a_message_whose_text_goes_on_in_another_line_is_judged_by_its_last(tmp_path, texts):
    """As the Stop hook reads the transcript: by its last line with text."""
    log = Log().user("p1", "report").call("m1", texts[0])
    log.records.append(json.loads(json.dumps(log.records[-1])))
    log.records[-1]["message"]["content"] = [{"type": "text", "text": texts[1]}]
    path = log.write(tmp_path / "a.jsonl")
    assert gatehook.last_message({"transcript_path": str(path)}) == texts[1]
    _, gate = _one(tmp_path)
    expected = [f"{path}:4"] if texts[1] == LONG else []
    assert [row["source"] for row in gate["blocked"]] == expected


@pytest.mark.parametrize("between", ["compaction", "instruction"])
def test_a_message_seen_again_later_is_a_copy_that_changes_nothing(tmp_path, between):
    """After a compaction, or after the person's next instruction, its text does not go on
    from the answer's own lines."""
    log = Log().user("p1", "report").call("m1", LONG)
    log.compact() if between == "compaction" else log.user("p2", CORRECTION)
    path = log.call("m1", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert [row["source"] for row in gate["blocked"]] == [f"{path}:3"]


@pytest.mark.parametrize("names", [("a", "b"), ("b", "a")])
def test_what_follows_a_line_without_an_id_is_no_instructions(tmp_path, names):
    """A continued session's file may repeat an older answer after a newer instruction:
    the line before it has no promptId. Whichever file is read first, the answer and its
    usage stay with the instruction they came from."""
    first, second = names
    old = Log().user("p0", "report", ts="2025-01-01T00:00:00Z").call("m0", LONG, input_tokens=900)
    old.write(tmp_path / f"{first}.jsonl")
    new = Log("s2").user("p9", "hello").call("m9", SHORT, input_tokens=100)
    new.user(None, "report").call("m0", LONG, input_tokens=900).write(tmp_path / f"{second}.jsonl")
    found, gate = _one(tmp_path)
    assert (found["instructions"], found["usage"]) == (1, 100)
    assert (gate["judged"], gate["would_block"]["instructions"]) == (0, 0)


def test_the_cost_of_a_block(tmp_path):
    """The call made once more (its context of 1,000 read again), the answer of 100
    written and kept a second time, and read again by each later call of the main thread
    until the conversation is compacted (3 calls) or its file ends (1):
    100 + 500 + 200 + 10 a call."""
    tokens = {"input_tokens": 100, "cache_creation_input_tokens": 300,
              "cache_read_input_tokens": 600, "output_tokens": 100}  # fmt: skip
    log = Log().user("p1", "report").call("m1", LONG, **tokens)
    log.user("p2", "next").call("c1").add("system", subtype="turn_duration").user("p2").call("c2")
    log.records += Log(sidechain=True).call("a1").records
    log.user("p2").call("c3", SHORT).compact()
    log.user("p3", "more").call("m3", LONG, **tokens).user("p4", "more").call("c4", SHORT)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert gate["cost"]["every"] * found["usage"] == pytest.approx(830 + 810)
    assert gate["cost"]["every"] == gate["cost"]["kept"]


def test_older_lines_repeated_after_a_line_without_an_id_read_no_answer_again(tmp_path):
    """They are no later call: the block costs 10 + 700, not 10 more."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=100, output_tokens=100)
    log.user(None, "report").call("m0", LONG, input_tokens=5).write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert gate["cost"]["every"] * found["usage"] == pytest.approx(710)


def test_kept_counts_the_first_block_of_each_context(tmp_path):
    """When the agent keeps the form once told, until the conversation is compacted."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=100)
    log.user("p2", "next").call("m2", LONG, input_tokens=300)
    log.compact().user("p3", "more").call("m3", LONG, input_tokens=100)
    log.compact().user("p5", "more").call("m5", LONG, input_tokens=100)
    log.write(tmp_path / "a.jsonl")
    Log("s2").user("p4", "report").call("m4", LONG, input_tokens=100).write(tmp_path / "b.jsonl")
    _, gate = _one(tmp_path)
    assert gate["would_block"]["instructions"] == 5
    assert gate["cost"]["kept_instructions"] == 4
    assert gate["cost"]["every"] == pytest.approx(70 / 700)
    assert gate["cost"]["kept"] == pytest.approx(40 / 700)


def test_kept_takes_the_first_block_as_the_lines_were_written(tmp_path):
    """An instruction whose id comes back after another one failed: the other's block came
    first in that context."""
    log = Log().user("p1", "report").call("m1", SHORT, input_tokens=100)
    log.user("p2", "next").call("m2", LONG, input_tokens=300)
    log.user("p1").call("m3", LONG, input_tokens=600).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert (gate["would_block"]["instructions"], gate["cost"]["kept_instructions"]) == (2, 1)
    assert gate["cost"]["every"] == pytest.approx(90 / 1000)
    assert gate["cost"]["kept"] == pytest.approx(30 / 1000)


# The corrections that came next --------------------------------------------------------------


def _next(gate):
    """((instructions, corrections) after a failing answer, the same after any other)."""
    after = (gate["next"]["after_failing"], gate["next"]["after_others"])
    return tuple((group["instructions"], group["corrections"]) for group in after)


def test_one_correction_counts_once(tmp_path):
    """Three failing answers, two of them to a notice and to another agent, then the
    person's correction: one correction, after all three."""
    log = Log().user("p1", "report").call("m1", LONG).user("p2", NOTICE).call("m2", LONG)
    log.user("p3", "[orch] go on").call("m3", LONG)
    path = log.user("p4", CORRECTION).call("m4", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert _next(gate) == ((1, 1), (0, 0))
    (correction,) = gate["corrections"]
    assert correction["intent"] == "claude-code:s1:p4" and correction["source"] == f"{path}:10"
    assert correction["after"] == [f"{path}:{line}" for line in (3, 6, 9)]


def test_a_correction_after_any_other_answer_is_not_the_gates(tmp_path):
    log = Log().user("p1", "report").call("m1", SHORT).user("p2", CORRECTION).call("m2", GOOD)
    log.user("p3", CORRECTION).call("m3", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert (_next(gate), gate["corrections"]) == (((0, 0), (2, 2)), [])


@pytest.mark.parametrize("text", ["continue", "<command-name>/review</command-name>"])
def test_a_go_ahead_word_or_a_slash_command_ends_it(tmp_path, text):
    """The person went on after the failing answer: a later correction is of a later one."""
    log = Log().user("p1", "report").call("m1", LONG).user("p2", text).call("m2", SHORT)
    log.user("p3", CORRECTION).call("m3", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert _next(gate) == ((1, 0), (1, 1))


def test_a_short_answer_in_between_does_not_hide_a_failing_one(tmp_path):
    log = Log().user("p1", "report").call("m1", LONG).user("p2", NOTICE).call("m2", SHORT)
    log.user("p3", CORRECTION).call("m3", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert _next(gate) == ((1, 1), (0, 0))


def test_without_an_answer_in_between_an_instruction_is_in_neither_group(tmp_path):
    """One typed again before an answer came, the first one of a file, whatever the file
    before it ended with, and one after an answer the gate is not for (a headless run's)."""
    log = Log().user("p1", "report").call("m1", SHORT).user("p2", CORRECTION)
    log.user("p3", CORRECTION).call("m3", LONG).write(tmp_path / "a.jsonl")
    log = Log("s2").user("p4", CORRECTION).call("m4", LONG)
    log.records[-1]["entrypoint"] = "sdk-cli"
    log.user("p5", CORRECTION).write(tmp_path / "b.jsonl")
    _, gate = _one(tmp_path)
    assert (_next(gate), gate["corrections"]) == (((0, 0), (1, 1)), [])


def test_lines_no_person_typed_are_no_instruction_of_a_person(tmp_path):
    """Claude Code's own lines, the summary a compaction leaves and headless runs: their
    words are nobody's correction."""
    log = Log().user("p1", "report").call("m1", LONG)
    log.user("p2", CORRECTION, isMeta=True).call("m2", SHORT).write(tmp_path / "a.jsonl")
    log = Log("s2", entrypoint="sdk-cli").user("p3", "report").call("m3", LONG)
    log.user("p4", CORRECTION).call("m4", SHORT).write(tmp_path / "b.jsonl")
    log = Log("s3").user("p5", "report").call("m5", LONG).compact()  # and its summary
    log.user("p6", CORRECTION, isCompactSummary=True).call("m6", SHORT)
    log.write(tmp_path / "c.jsonl")
    _, gate = _one(tmp_path, {**STATUS, "sessions": "all"})
    assert gate["would_block"]["instructions"] == 3
    assert _next(gate) == ((0, 0), (0, 0))


def test_an_answer_counts_where_it_was_written(tmp_path):
    """An instruction whose id comes back after the person's next one: its later answer
    came after that instruction, not before it."""
    log = Log().user("p1", "report").call("m1", SHORT).user("p2", CORRECTION).call("m2", SHORT)
    log.user("p1").call("m3", LONG).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert (_next(gate), gate["corrections"]) == (((0, 0), (1, 1)), [])
    assert gate["would_block"]["instructions"] == 1


def test_an_instruction_without_a_time_still_ends_the_answers_before_it(tmp_path):
    """It is left out of the count, not out of the order: the answer to it is not judged,
    so what came after it is in neither group."""
    log = Log().user("p1", "report").call("m1", LONG).user("p2", CORRECTION, ts=None)
    log.call("m2", SHORT).user("p3", CORRECTION).call("m3", SHORT).write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert found["instructions"] == 2
    assert (_next(gate), gate["corrections"]) == (((0, 0), (0, 0)), [])


@pytest.mark.parametrize("names", [("a", "b"), ("b", "a")])
def test_an_answer_in_another_file_than_its_instructions_is_none(tmp_path, names):
    """A continued session's file may go on with an instruction of an earlier file. The Stop
    hook judges no answer there (next test), nor does the replay, whichever file is read
    first: the person's first instruction there is in neither group. The usage stays."""
    first, second = names
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=100)
    path = log.write(tmp_path / f"{first}.jsonl")
    log = Log("s2").user("p1").call("m2", LONG, input_tokens=300)
    log.user("p2", CORRECTION).call("m3", SHORT).write(tmp_path / f"{second}.jsonl")
    found, gate = _one(tmp_path)
    assert (found["usage"], [row["source"] for row in gate["blocked"]]) == (400, [f"{path}:3"])
    assert gate["cost"]["every"] == pytest.approx(10 / 400)
    assert _next(gate) == ((0, 0), (0, 0))


def test_a_message_is_one_answer_wherever_it_is(tmp_path):
    """Verdicts and costs go by the message's id."""
    Log().user("p1", "report").call("m1", LONG).write(tmp_path / "a.jsonl")
    Log("s2").user("p2", "report").call("m1", LONG).write(tmp_path / "b.jsonl")
    found, gate = _one(tmp_path)
    assert (found["answered"], gate["would_block"]["instructions"]) == (1, 1)


def test_the_stop_hook_judges_no_answer_in_another_session_than_its_instruction(
    plain, monkeypatch
):
    """It keeps its state by session: a Stop in a session that has seen no instruction, or
    another one last, records nothing."""
    rg.write_trust(Path.home(), _gates(STATUS))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    common = {"cwd": str(plain), "permission_mode": "default", "transcript_path": "/dev/null"}
    for session, prompt, text in (("s1", "p1", "report"), ("s3", "p3", "report")):
        start = {"hook_event_name": "UserPromptSubmit", "prompt": text}
        gatehook.respond({**common, "session_id": session, "prompt_id": prompt, **start})
    for session in ("s2", "s3"):  # none in s2; p3 was the last in s3
        stop = {"hook_event_name": "Stop", "last_assistant_message": LONG}
        assert gatehook.respond({**common, "session_id": session, "prompt_id": "p1", **stop}) == ""
    events = eventlog.read_events(Path.home() / ".faildex" / "events.jsonl")
    assert [e for e in events if e["event"] == "gate_would_block"] == []
    stop = {"hook_event_name": "Stop", "last_assistant_message": LONG}
    gatehook.respond({**common, "session_id": "s1", "prompt_id": "p1", **stop})
    events = eventlog.read_events(Path.home() / ".faildex" / "events.jsonl")
    assert [e["prompt_id"] for e in events if e["event"] == "gate_would_block"] == ["p1"]


@pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-ts", "sdk-py"])
def test_no_headless_run_has_a_person(tmp_path, entrypoint):
    log = Log(entrypoint=entrypoint).user("p1", "report").call("m1", LONG)
    log.user("p2", CORRECTION).call("m2", SHORT).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path, {**STATUS, "sessions": "all"})
    assert _next(gate) == ((0, 0), (0, 0))


def test_a_headless_run_has_no_person_where_only_its_first_line_says_so(tmp_path):
    log = Log(entrypoint="sdk-cli").user("p1", "report").call("m1", LONG)
    log.user("p2", CORRECTION).call("m2", SHORT)
    for record in log.records[1:]:
        del record["entrypoint"]
    log.write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path, {**STATUS, "sessions": "all"})
    assert (gate["would_block"]["instructions"], _next(gate)) == (1, ((0, 0), (0, 0)))


@pytest.mark.parametrize(
    "text",
    [
        "/review don't touch the tests",
        (
            "<command-message>review</command-message>\n<command-name>/review</command-name>\n"
            "<command-args>that is wrong</command-args>"
        ),
    ],
)
def test_a_slash_command_is_a_persons_but_no_correction(tmp_path, text):
    log = Log().user("p1", "report").call("m1", LONG).user("p2", text).call("m2", SHORT)
    log.write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert _next(gate) == ((1, 0), (0, 0))


def test_a_correction_costs_until_the_persons_next_instruction(tmp_path):
    """What was spent on it and on the notices after it, not what came next in the file or
    in another one."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=1)
    log.user("p2", CORRECTION).call("m2", SHORT, input_tokens=10)
    log.user("p3", NOTICE).call("m3", SHORT, input_tokens=100)
    log.user("p4", "thanks").call("m4", LONG, input_tokens=1000)
    log.user("p6", CORRECTION).call("m6", SHORT, input_tokens=1).write(tmp_path / "a.jsonl")
    Log("s2").user("p5", NOTICE).call("m5", SHORT, input_tokens=889).write(tmp_path / "b.jsonl")
    _, gate = _one(tmp_path)
    assert [row["share"] for row in gate["corrections"]] == pytest.approx([110 / 2001, 1 / 2001])
    assert gate["corrections_cost"] == pytest.approx(111 / 2001)


def test_a_corrections_cost_ends_where_the_persons_next_instruction_was_written(tmp_path):
    """Its id may come back after that instruction: what was spent then is not its. What its
    subagents spent is, wherever their file is."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=10)
    log.user("p2", CORRECTION).call("m2", SHORT, input_tokens=100)
    log.user("p3", "thanks").call("m3", SHORT, input_tokens=1)
    log.user("p2").call("m4", SHORT, input_tokens=900).write(tmp_path / "a.jsonl")
    agent = Log(sidechain=True).user("p2", "look at it").call("a1", input_tokens=50)
    agent.write(tmp_path / "a" / "subagents" / "agent-1.jsonl")
    found, gate = _one(tmp_path)
    assert found["usage"] == 1061
    (correction,) = gate["corrections"]
    assert correction["share"] == pytest.approx(150 / 1061)


def test_a_corrections_cost_holds_the_subagents_of_instructions_begun_before_the_next(tmp_path):
    """Not only its own: those of a notice that came after it as well."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=10)
    log.user("p2", CORRECTION).call("m2", SHORT, input_tokens=100)
    log.user("p3", NOTICE).call("m3", SHORT, input_tokens=1).write(tmp_path / "a.jsonl")
    agent = Log(sidechain=True).user("p3", "look at it").call("a1", input_tokens=50)
    agent.write(tmp_path / "a" / "subagents" / "agent-1.jsonl")
    found, gate = _one(tmp_path)
    assert found["usage"] == 161
    assert gate["corrections"][0]["share"] == pytest.approx(151 / 161)


def test_a_corrections_cost_leaves_out_what_an_instruction_not_counted_spent(tmp_path):
    """One without a time is not counted, nor is its usage, in a correction's either."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=10)
    log.user("p2", CORRECTION).call("m2", SHORT, input_tokens=100)
    log.user("p3", NOTICE, ts=None).call("m3", SHORT, input_tokens=1000)
    log.write(tmp_path / "a.jsonl")
    found, gate = _one(tmp_path)
    assert found["usage"] == 110
    assert gate["corrections"][0]["share"] == pytest.approx(100 / 110)


def test_the_most_expensive_correction_comes_first(tmp_path):
    for name, spent in (("a", 5), ("b", 80), ("c", 5)):
        log = Log(name).user(f"{name}1", "report").call(f"{name}m1", LONG, input_tokens=10)
        log.user(f"{name}2", CORRECTION).call(f"{name}m2", SHORT, input_tokens=spent)
        log.write(tmp_path / f"{name}.jsonl")
    _, gate = _one(tmp_path)
    assert [row["intent"][-2:] for row in gate["corrections"]] == ["b2", "a2", "c2"]


def test_needed_is_the_cost_over_the_mean_cost_of_a_correction(tmp_path):
    """Three blocks of 10 each against two corrections of 15 on the mean: 2 of them; with
    the form kept, one block is paid: 0.67."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=100)
    log.user("p2", CORRECTION).call("m2", LONG, input_tokens=0, cache_read_input_tokens=100)
    log.user("p3", CORRECTION).call("m3", LONG, input_tokens=20, cache_read_input_tokens=80)
    log.write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)
    assert _next(gate) == ((2, 2), (0, 0))
    mean = (10 + 28) / 2
    assert gate["needed"]["every"] == pytest.approx(30 / mean)
    assert gate["needed"]["kept"] == pytest.approx(10 / mean)


def test_nothing_to_divide_by(tmp_path):
    Log().user("p1", "report").call("m1", LONG).user("p2", CORRECTION).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)  # no usage at all
    assert (gate["cost"]["every"], gate["cost"]["kept"]) == (None, None)
    assert (gate["corrections_cost"], gate["needed"]) == (None, None)
    assert gate["corrections"][0]["share"] is None
    Log().user("p1", "report").call("m1", LONG, input_tokens=1).write(tmp_path / "a.jsonl")
    _, gate = _one(tmp_path)  # usage, no correction
    assert (gate["corrections_cost"], gate["needed"]) == (0, None)


# A gate that does not finish -----------------------------------------------------------------


@pytest.mark.parametrize("reason", [rg.TIMEOUT_REASON, rg.ERROR])
def test_a_pattern_that_does_not_finish_is_given_up(tmp_path, monkeypatch, reason):
    """Five answers it leaves unfinished are enough: the rest are not tried, and the next
    gate is replayed as usual."""
    log = Log()
    for number in range(8):
        log.user(f"p{number}", "report").call(f"m{number}", LONG)
    log.write(tmp_path / "a.jsonl")
    tried = []

    def slow(jobs, deadline):
        tried.append(jobs)
        return [reason] * len(jobs)

    monkeypatch.setattr(rg, "_search", slow)
    pattern = {"id": "slow", "pattern": "(a+)+$", "message": "No.", "mode": "shadow"}
    gates = _replay(tmp_path, pattern, STATUS)["gates"]
    assert len(tried) == 5
    assert gates[0] == {
        "id": "slow",
        "spec_sha256": rg.spec_hash(_gates(pattern)[0]),
        "trust": "untrusted",
        "mode": "shadow",
        "gave_up": 5,
        "would_block": None,
    }
    assert gates[1]["would_block"]["instructions"] == 8


def test_five_unfinished_answers_of_one_instruction_are_enough(tmp_path, monkeypatch):
    log = Log().user("p1", "report")
    for number in range(8):
        log.call(f"m{number}", LONG)
    log.write(tmp_path / "a.jsonl")
    tried = []

    def slow(jobs, deadline):
        tried.append(jobs)
        return [rg.TIMEOUT_REASON] * len(jobs)

    monkeypatch.setattr(rg, "_search", slow)
    _, gate = _one(tmp_path, {"id": "slow", "pattern": "x", "message": "No."})
    assert gate["would_block"] is None and len(tried) == 5


def test_a_few_unfinished_answers_are_left_out(tmp_path, monkeypatch):
    log = Log()
    for number in range(4):
        log.user(f"p{number}", "report").call(f"m{number}", LONG)
    log.write(tmp_path / "a.jsonl")
    monkeypatch.setattr(rg, "_search", lambda jobs, deadline: [rg.ERROR] * len(jobs))
    _, gate = _one(tmp_path, {"id": "slow", "pattern": "x", "message": "No."})
    assert (gate["judged"], gate["not_judged"]) == (0, {"error": 4})


# The command ---------------------------------------------------------------------------------


def _run(capsys, *argv):
    """The command, gate ids first: Python 3.10 and 3.11 take no positional argument
    after an option here."""
    ids = [str(arg) for arg in argv if str(arg) in ("status", "ko", "slow", "other")]
    rest = [str(arg) for arg in argv if str(arg) not in ids]
    code = main(["gate", "replay", *ids, "--report", *rest])
    return code, capsys.readouterr().out


def _example(root):
    """Two failing answers in one context (a block of 100, then one of 105), the second to
    a correction that cost 150, then an answer that passes; 10,000 in all."""
    log = Log().user("p1", "report").call("m1", LONG, input_tokens=1000)
    log.user("p2", CORRECTION).call("m2", LONG, input_tokens=50, cache_read_input_tokens=1000)
    log.user("p3", "thanks").call("m3", GOOD, input_tokens=8850)
    return log.write(root / "project" / "a.jsonl")


def test_the_text_sets_the_cost_beside_the_corrections(tmp_path, capsys):
    _gates(STATUS)
    _example(tmp_path)
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 0
    assert out == (
        f"{tmp_path}: 3 instructions from 2026-01-02 to 2026-01-02, 3 with an answer\n"
        "\n"
        "status  not trusted\n"
        "  would have blocked 2 of the 3 instructions it judged (67%): summary_missing 2\n"
        "  cost, each of those answers written once more: 2.05% of all usage; 1.00% if the agent"
        " keeps the form until the conversation is compacted\n"
        "  the person's next instruction reads like a correction: 1 of 2 after a failing answer"
        " (50%), 0 of 0 after any other (-)\n"
        "  those after a failing answer took 1.50% of all usage; blocking pays for itself once it"
        " prevents about 2 of their average size (1 if the form is kept)\n"
        "\n"
        '"Reads like a correction" goes by words: about half are no correction, and others are'
        " about something else. --json lists each with its share of usage, the most expensive"
        " first: add up the shares of those about the gate's form and set the sum against the"
        " cost.\n"
    )


def test_the_text_leaves_out_what_there_is_nothing_to_say_of(tmp_path, capsys):
    _gates(STATUS, KO)
    log = Log().user("p1", "보고").call("m1", "완료.\n" + "항목을 고쳤습니다. " * 40)
    log.write(tmp_path / "a.jsonl")
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 0
    assert out.splitlines()[2:] == [
        "status  not trusted",
        "  would have blocked 0 of the 0 instructions it judged (-): -",
        "",
        "ko  not trusted",
        "  would have blocked 0 of the 1 instructions it judged (0%): -",
    ]
    log.user("p2", "next").call("m2", LONG).write(tmp_path / "a.jsonl")  # fails, no usage
    code, out = _run(capsys, "--claude", tmp_path, "status")
    assert code == 0 and "of all usage" not in out
    assert "  no transcript gives the usage of 1 of those answers: each counts as 0\n" in out
    assert "reads like a correction: 0 of 0 after a failing answer (-), 0 of 1" in out


def test_the_text_in_korean(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FAILDEX_LANG", "ko")
    _gates(STATUS)
    _example(tmp_path)
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 0
    for words in ("지시 3건", "3건 중 2건(67%)", "2.05%", "2건 중 1건(50%)", "약 2건", "--json"):
        assert words in out, words


def test_the_json_is_the_replay_with_the_gate_file(tmp_path, capsys):
    gates = _gates(STATUS, KO)
    root = tmp_path / "보고서"
    _example(root)
    code, out = _run(capsys, "status", "--claude", root, "--days", "7", "--json")
    assert code == 0 and out.isascii()
    from faildex import gatereplay

    expected = gatereplay.replay(root, gates[:1], Path.home(), 7)
    assert json.loads(out) == {"file": str(rg.gates_path(Path.home())), **expected}


def test_the_default_folder_is_claude_codes_own(capsys):
    _gates(STATUS)
    _example(Path.home() / ".claude" / "projects")
    code, out = _run(capsys)
    assert code == 0 and out.startswith(f"{Path('~/.claude/projects')}: 3 instructions from ")
    code, out = _run(capsys, "--json")
    assert json.loads(out)["days"] == 30
    code, out = _run(capsys, "--json", "--days", "3650")
    assert json.loads(out)["days"] == 3650


def test_no_word_of_a_prompt_an_answer_or_a_call_comes_out(tmp_path, capsys, monkeypatch):
    _gates(STATUS, {"id": "p", "pattern": "walnut", "message": "Say walnut.", "must": "not_match"})
    log = Log().user("p1", "zebra report").call("m1", "quartz walnut\n" + ITEMS, input_tokens=9)
    log.add("assistant", message={"id": "m2", "stop_reason": "tool_use", "usage": {}, "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "onyx"}}]})  # fmt: skip
    log.user("p2", "that is wrong, zebra").call("m3", SHORT, input_tokens=9)
    log.write(tmp_path / "a.jsonl")
    outs = [_run(capsys, "--claude", tmp_path), _run(capsys, "--claude", tmp_path, "--json")]
    monkeypatch.setenv("FAILDEX_LANG", "ko")
    outs.append(_run(capsys, "--claude", tmp_path))
    for code, out in outs:
        assert code == 0 and "1" in out
        for word in ("zebra", "quartz", "walnut", "onyx", "that is wrong", "item 1", "report\n"):
            assert word not in out, word


def test_a_given_up_gate_is_an_error_and_the_next_one_is_shown(tmp_path, capsys, monkeypatch):
    _gates({"id": "slow", "pattern": "(a+)+$", "message": "No."}, STATUS)
    log = Log()
    for number in range(6):
        log.user(f"p{number}", "report").call(f"m{number}", LONG)
    log.write(tmp_path / "a.jsonl")
    monkeypatch.setattr(rg, "_search", lambda jobs, deadline: [rg.TIMEOUT_REASON] * len(jobs))
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 1
    assert (
        "slow  not trusted\n"
        "  not replayed: on 5 answers its pattern did not finish in 2 seconds or could not run\n"
        "\n"
        "status  not trusted\n"
        "  would have blocked 6 of the 6 instructions it judged (100%): summary_missing 6\n"
    ) in out
    code, out = _run(capsys, "--claude", tmp_path, "--json", "slow")
    assert code == 1 and json.loads(out)["gates"][0]["would_block"] is None


def test_a_transcript_that_cannot_be_read_is_counted(tmp_path, capsys, monkeypatch):
    from faildex import gatereplay

    _gates(STATUS)
    _example(tmp_path)
    closed = Log("s2").user("p9", "report").call("m9", LONG).write(tmp_path / "closed.jsonl")
    records = gatereplay._records

    def refuse(path):
        if path == closed:
            raise PermissionError(13, "Permission denied")
        return records(path)

    monkeypatch.setattr(gatereplay, "_records", refuse)
    code, out = _run(capsys, "--claude", tmp_path)
    lines = out.splitlines()
    assert code == 0 and ": 3 instructions from" in lines[0]
    assert lines[1] == "1 of 2 files could not be read to the end"
    code, out = _run(capsys, "--claude", tmp_path, "--json")
    assert (code, json.loads(out)["files"], json.loads(out)["unreadable"]) == (0, 2, 1)


def test_a_folder_named_like_a_transcript_cannot_be_read(tmp_path):
    (tmp_path / "odd.jsonl").mkdir()
    Log().user("p1", "report").call("m1", LONG).write(tmp_path / "a.jsonl")
    found, _ = _one(tmp_path)
    assert (found["files"], found["unreadable"]) == (2, 1)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_pipe_named_like_a_transcript_is_not_waited_for(tmp_path):
    os.mkfifo(tmp_path / "pipe.jsonl")
    Log().user("p1", "report").call("m1", LONG).write(tmp_path / "a.jsonl")
    found, _ = _one(tmp_path)
    assert (found["files"], found["unreadable"]) == (2, 1)


def test_errors_exit_1(tmp_path, capsys):
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 1 and "faildex gate init --report" in out  # no gate file
    _gates(STATUS)
    code, out = _run(capsys, "--claude", tmp_path, "other")
    assert code == 1 and "no gate named other" in out
    code, out = _run(capsys, "--claude", tmp_path / "none")
    assert code == 1 and f"not found: {tmp_path / 'none'}" in out
    path = _example(tmp_path)
    code, out = _run(capsys, "--claude", path)
    assert code == 1 and "is a file; --claude takes a folder" in out
    path.unlink()
    for option in ((), ("--json",)):
        code, out = _run(capsys, "--claude", tmp_path, *option)
        assert code == 1 and "no instruction with a promptId and a time" in out
        assert str(tmp_path) in out
    rg.gates_path(Path.home()).write_text("{", encoding="utf-8")
    code, out = _run(capsys, "--claude", tmp_path)
    assert code == 1 and "not valid" in out


def test_without_a_gate_no_transcript_is_read(tmp_path, capsys):
    _gates()
    code, out = _run(capsys, "--claude", tmp_path / "none")
    assert code == 0 and "defines no report gates" in out
    code, out = _run(capsys, "--claude", tmp_path / "none", "--json")
    assert code == 0
    assert json.loads(out) == {"file": str(rg.gates_path(Path.home())), "gates": []}


@pytest.mark.parametrize(
    ("argv", "words"),
    [
        (["replay"], "needs --report"),
        (["replay", "--report", "--days", "0"], "--days"),
        (["replay", "--report", "--days", "3651"], "1 to 3650"),
        (["replay", "--report", "--events", "e.jsonl"], "--events"),
        (["replay", "--report", "--hooks", "project"], "--hooks"),
        (["replay", "--report", "--all"], "--all"),
        (["replay", "--report", "--message-file", "a.md"], "--message-file"),
        (["list", "--report", "--claude", "logs"], "--claude"),
        (["check", "--days", "7"], "--days"),
        (["check", "--json"], "--json"),
    ],
)
def test_options_that_do_not_go_with_it_exit_2(argv, words, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["gate", *argv])
    assert stop.value.code == 2
    assert words in capsys.readouterr().err


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_the_help_names_every_action(lang):
    for key, actions in (("opt.gate.action", ACTIONS), ("opt.gate.report", REPORT_ACTIONS)):
        for action in actions:
            assert action in CATALOG[lang][key], (key, action)
