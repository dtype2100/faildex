"""The Claude Code adapter's instruction fields (B1): which instruction each call ran
under, what the instruction line says about how the person worked, and never its text."""

import hashlib
import json

from autolog import bash, claude, permission_mode, prompt

from faildex.adapters.claude_code import read_session, read_transcript

SESSION = "c0ffee00-0000-4000-8000-000000000001"
FIRST = "p-first-0001"
SECOND = "p-second-0002"
SECRET = "please rename the zanzibar module"  # an instruction's text: never in a record
NOTE = "<task-notification>job 7 finished</task-notification>"


def _main(tmp_path):
    return claude(
        tmp_path / "proj" / f"{SESSION}.jsonl",
        SESSION,
        [
            prompt(SECRET, FIRST, mode="default"),
            bash("git status"),
            bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
            permission_mode("acceptEdits"),
            prompt("second instruction", SECOND, blocks=True),
            bash("ls"),
            bash("python3 app.py", "ModuleNotFoundError: No module named 'flask'"),
            prompt(NOTE, "p-note-0003"),
            prompt("Caveat: the system wrote this", "p-meta-0004", meta=True),
        ],
        entrypoint="cli",
    )


def _sub(tmp_path):
    return claude(
        tmp_path / "proj" / SESSION / "subagents" / "agent-a1.jsonl",
        SESSION,
        [
            prompt("the task the main agent gave", SECOND),
            bash("make lint", "make: *** No rule to make target 'lint'.  Stop."),
            bash("make test"),
        ],
        agent_id="a1",
        entrypoint="cli",
    )


def test_every_call_names_its_instruction_and_tool_use(tmp_path):
    records, found = read_transcript(_main(tmp_path))
    assert found.conversation == SESSION and not found.sidechain
    by_seq = {seq: call for seq, call in found.calls.items()}
    assert [by_seq[r.seq].prompt_id for r in records] == [FIRST, FIRST, SECOND, SECOND]
    assert [by_seq[r.seq].tool_use_id for r in records] == [
        f"toolu_{SESSION}-main-{n}" for n in range(4)
    ]


def test_failed_calls_have_an_instruction_id_of_the_contract_shape(tmp_path):
    records, found = read_transcript(_main(tmp_path))
    failed = [r for r in records if not r.ok]
    assert len(failed) == 2
    ids = {found.intent_of(r.seq) for r in failed}
    assert ids == {f"claude-code:{SESSION}:{FIRST}", f"claude-code:{SESSION}:{SECOND}"}


def test_the_instruction_line_gives_mode_entrypoint_and_kind(tmp_path):
    _, found = read_transcript(_main(tmp_path))
    first, second = found.prompts[FIRST], found.prompts[SECOND]
    assert (first.kind, first.permission_mode, first.entrypoint) == ("typed", "default", "cli")
    # The mode changed between the two instructions: the second gets the later one.
    assert (second.kind, second.permission_mode) == ("typed", "acceptEdits")
    assert found.prompts["p-note-0003"].kind == "system"  # a <task-notification>
    assert found.prompts["p-meta-0004"].kind == "system"  # isMeta


def test_tool_result_lines_are_not_instructions(tmp_path):
    _, found = read_transcript(_main(tmp_path))
    assert set(found.prompts) == {FIRST, SECOND, "p-note-0003", "p-meta-0004"}
    assert found.prompts[FIRST].line == 2  # after the permission-mode record


def test_the_instruction_text_is_kept_only_as_a_hash_and_a_place(tmp_path):
    path = _main(tmp_path)
    records, found = read_transcript(path)
    first = found.prompts[FIRST]
    assert first.sha256 == hashlib.sha256(SECRET.encode("utf-8")).hexdigest()
    # Text blocks are joined with a newline before hashing.
    assert found.prompts[SECOND].sha256 == hashlib.sha256(b"second instruction").hexdigest()
    assert (first.source_path, first.line) == (str(path), 2)
    dumped = json.dumps([repr(found), [repr(r) for r in records]])
    for word in ("zanzibar", "second instruction", "job 7", "Caveat"):
        assert word not in dumped


def test_a_subagent_call_carries_its_parents_instruction(tmp_path):
    records, found = read_transcript(_sub(tmp_path))
    assert found.sidechain and found.conversation == SESSION
    assert records[0].session_id == f"{SESSION}/agent-a1"
    failed = [r for r in records if not r.ok]
    assert [found.intent_of(r.seq) for r in failed] == [f"claude-code:{SESSION}:{SECOND}"]
    # The task line the main agent gave is an instruction line too; the graph takes the
    # parent's line for the same promptId when there is one (contract section 10).
    assert set(found.prompts) == {SECOND} and found.prompts[SECOND].line == 1


def test_read_session_still_gives_the_same_records(tmp_path):
    path = _main(tmp_path)
    assert read_session(path) == read_transcript(path)[0]


def test_a_prefix_marks_the_instruction_without_keeping_the_text(tmp_path):
    path = claude(
        tmp_path / "s.jsonl",
        SESSION,
        [prompt("[PM order] do the thing", FIRST), bash("git log", "fatal: bad revision")],
    )
    _, plain = read_transcript(path)
    _, matched = read_transcript(path, prefixes=("[PM",))
    assert plain.prompts[FIRST].prefix_match is False
    assert matched.prompts[FIRST].prefix_match is True


def _user_line(content, prompt_id=FIRST):
    return {
        "type": "user",
        "sessionId": SESSION,
        "timestamp": "2026-11-17T08:00:00.000Z",
        "promptId": prompt_id,
        "message": {"role": "user", "content": content},
    }


RESULT = {"type": "tool_result", "tool_use_id": "toolu_x", "is_error": False, "content": "ok"}
NOTICE = {"type": "text", "text": "<system-reminder>a hook said this</system-reminder>"}


def test_a_line_with_text_and_a_tool_result_is_an_instruction_line(tmp_path):
    # Seen in real logs, either way round: the text blocks are the instruction.
    for n, content in enumerate(([NOTICE, RESULT], [RESULT, NOTICE])):
        path = tmp_path / f"mixed{n}.jsonl"
        path.write_text(json.dumps(_user_line(content)) + "\n", encoding="utf-8")
        _, found = read_transcript(path)
        line = found.prompts[FIRST]
        assert line.kind == "system"
        assert line.sha256 == hashlib.sha256(NOTICE["text"].encode()).hexdigest()


def test_several_text_blocks_are_joined_by_a_newline_before_hashing(tmp_path):
    blocks = [{"type": "text", "text": "one"}, {"type": "image"}, {"type": "text", "text": "two"}]
    path = tmp_path / "blocks.jsonl"
    path.write_text(json.dumps(_user_line(blocks)) + "\n", encoding="utf-8")
    _, found = read_transcript(path)
    assert found.prompts[FIRST].sha256 == hashlib.sha256(b"one\ntwo").hexdigest()


def test_a_mixed_line_still_gives_its_failed_call_and_is_its_instructions_first_line(tmp_path):
    # Review round 2 (U2): the tool_result beside the text is still read as the call's
    # result, and the mixed line is the first line of its promptId.
    def line(**fields):
        return {"sessionId": SESSION, "timestamp": "2026-11-17T08:00:00.000Z", **fields}

    use = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "cat a"}}
    failed = {"type": "tool_result", "tool_use_id": "toolu_1", "is_error": True,
              "content": "cat: a: No such file or directory"}
    order = {"type": "text", "text": "[PM order] next"}
    lines = [
        line(type="user", promptId=FIRST, message={"role": "user", "content": "start"}),
        line(type="assistant", message={"role": "assistant", "content": [use]}),
        line(type="user", promptId=SECOND, message={"role": "user", "content": [failed, order]}),
        line(type="user", promptId=SECOND, message={"role": "user", "content": "a later line"}),
    ]
    path = tmp_path / "mixed.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    records, found = read_transcript(path, prefixes=("[PM",))
    [call] = records
    assert not call.ok and call.error_sig and call.command == "cat"
    assert found.intent_of(call.seq) == f"claude-code:{SESSION}:{SECOND}"
    second = found.prompts[SECOND]
    assert (second.line, second.kind, second.prefix_match) == (3, "typed", True)
    assert second.sha256 == hashlib.sha256(order["text"].encode()).hexdigest()
    assert found.prompts[FIRST].prefix_match is False
