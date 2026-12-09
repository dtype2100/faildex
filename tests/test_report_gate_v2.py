"""Report gates v2: the built-in templates `status-summary` and `lang-ko`, the `sessions`
scope (human-directed sessions only), and `mode` `shadow` (record `gate_would_block`,
never block). Every answer here is synthetic; every file is in the test's own home."""

import json
from pathlib import Path

import pytest

from faildex import eventlog, gatehook
from faildex import reportgate as rg

LINES = "\n".join(f"- item {n}: what changed and how it was checked." for n in range(40))
BODY = "\n\n## 작업내용\n" + LINES  # long enough for the 1,500-character floor
KO_BODY = "\n\n## 작업내용\n" + "\n".join(
    f"- 항목 {n}: 바꾼 것과 확인한 방법을 적었습니다." for n in range(60)
)
GOOD = "완료했습니다.\n\n## 핵심요약\n1. 하나\n2. 둘\n3. 셋" + BODY


def _home() -> Path:
    return Path.home()


def _write(gates):
    path = rg.gates_path(_home())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "gates": gates}), encoding="utf-8")
    return path


def _load(gates, trust=True):
    _write(gates)
    if trust:
        rg.write_trust(_home(), rg.load(_home()).gates)
    loaded = rg.load(_home())
    assert loaded.error is None, loaded.error
    return loaded.gates


def _one(gate: dict, answer: str, **kwargs):
    (result,) = rg.check(answer, _load([gate]), **kwargs)
    return result


SS = {"id": "status", "template": "status-summary"}
KO = {"id": "ko", "template": "lang-ko"}


# (a) status-summary -------------------------------------------------------------------------


def test_status_then_summary_and_three_lines_passes():
    result = _one(SS, GOOD)
    assert (result.passed, result.skipped, result.code) == (True, False, None)


@pytest.mark.parametrize(
    "head",
    [
        "완료.\n핵심 요약\n- a\n- b\n- c",
        "**미완료: 테스트 1개 실패**\n\n**핵심요약**\n1. a\n\n2. b\n3. c",
        "Done.\n## Key Summary\n* a\n* b\n* c",
        "**완료**\n> 핵심요약:\n1) a\n2) b\n3) c",
        "작업을 마쳤고 핵심요약은 아래에 적었습니다.\n완료.\n## 핵심요약\n- a\n- b\n- c",
        "핵심요약은 아래 세 줄로 정리했고 자세한 내용은 표에 있습니다.\n완료.\n## 핵심요약 (3줄)\n- a\n- b\n- c",
        "Merged.\nPR #12 is on main.\n### 핵심요약\n1. a\n2. b\n3. c",
        "완료.\n### 1. 핵심요약\n- a\n- b\n- c",  # a numbered section heading
        "Done.\n**2) Key summary**\n- a\n- b\n- c",
        "완료.\n## I. 핵심요약\n- a\n- b\n- c",
    ],
)
def test_status_summary_variants_that_pass(head):
    assert _one(SS, head + BODY).passed is True


@pytest.mark.parametrize(
    "head, code",
    [
        ("## 핵심요약\n1. a\n2. b\n3. c", rg.STATUS_MISSING),  # no status line first
        ("# F1 보고서\n## 핵심요약\n- a\n- b\n- c", rg.STATUS_MISSING),  # a title is no status
        ("# 완료\n> 핵심요약:\n1) a\n2) b\n3) c", rg.STATUS_MISSING),  # nor is any heading
        ("---\n핵심요약\n- a\n- b\n- c", rg.STATUS_MISSING),  # a thematic break
        ("* * *\n핵심요약\n- a\n- b\n- c", rg.STATUS_MISSING),
        ("| 상태 | 완료 |\n핵심요약\n- a\n- b\n- c", rg.STATUS_MISSING),  # a table line
        (
            "The key summary is below, see the details.\n- a\n- b\n- c",
            rg.SUMMARY_MISSING,
        ),  # prose that names the summary is no heading
        (
            "Key summary of the work done today and what is left.\n- a\n- b\n- c",
            rg.SUMMARY_MISSING,
        ),  # a line that starts with the heading but goes on as a sentence
        (
            "요청하신 작업을 모두 마쳤고 보고서와 영상도 함께 올려 두었으며 다음 단계도 정리했습니다.\n핵심요약\n1. a\n2. b\n3. c",
            rg.STATUS_MISSING,
        ),  # the line before the heading is longer than 40 characters
        (
            "완료했습니다.\n작업 내용을 정리합니다.\n세부 사항은 아래와 같습니다.\n표를 보세요.\n핵심요약\n1. a\n2. b\n3. c",
            rg.SUMMARY_MISSING,
        ),  # the heading is past the first four lines
        ("완료했습니다.\n아래에 정리했습니다.", rg.SUMMARY_MISSING),
        (
            "완료.\n1. 핵심요약은 표에 있고 나머지는 아래 작업 내용에 적었습니다.\n- a\n- b\n- c",
            rg.SUMMARY_MISSING,
        ),  # a numbered sentence that starts with the heading is no heading
        ("완료.\n12345. 핵심요약\n- a\n- b\n- c", rg.SUMMARY_MISSING),  # no section number
        ("완료.\n핵심요약\n1. a\n2. b\n## 작업내용", rg.SUMMARY_SHORT),  # two lines, then a heading
        (
            "완료.\n핵심요약\n1. a\n| 표 | 값 |\n2. b",
            rg.SUMMARY_SHORT,
        ),  # a table line is no summary line
    ],
)
def test_status_summary_failures_carry_a_reason_code(head, code):
    result = _one(SS, head + BODY)
    assert (result.passed, result.skipped, result.code) == (False, False, code)
    assert result.reason == rg.TEMPLATE_MESSAGES["status-summary"]


def test_a_summary_at_the_very_end_of_the_answer_is_short():
    answer = LINES + "\n\n" + "완료.\n핵심요약\n1. a"  # heading not in the first lines
    assert _one(SS, answer).code == rg.SUMMARY_MISSING
    two = "완료.\n핵심요약\n1. " + "가" * 800 + "\n2. " + "나" * 800
    assert _one(SS, two).code == rg.SUMMARY_SHORT


def test_status_summary_judges_only_long_answers_that_are_not_json():
    short = "## 핵심요약\n1. a\n2. b\n3. c\n" + "x" * 1000  # under 1,500
    result = _one(SS, short)
    assert (result.passed, result.skipped, result.reason) == (True, True, rg.SHORT)
    for opener in ("{", "[", "﻿  ["):
        result = _one(SS, opener + '"a": 1' + "x" * 2000)
        assert (result.passed, result.skipped, result.reason) == (True, True, rg.STRUCTURED)


def test_the_headings_and_the_status_length_can_be_set():
    gate = {**SS, "headings": ["TL;DR"], "status_chars": 80}
    long_status = "All three pull requests are merged and the release is tagged."  # 62
    assert _one(gate, f"{long_status}\nTL;DR\n- a\n- b\n- c" + BODY).passed is True
    assert _one(gate, "Done.\n핵심요약\n- a\n- b\n- c" + BODY).code == rg.SUMMARY_MISSING


def test_min_chars_of_a_template_can_be_changed():
    assert _one({**SS, "min_chars": 10}, "## 핵심요약\n- a\n- b\n- c").code == rg.STATUS_MISSING


# (b) lang-ko --------------------------------------------------------------------------------


def test_an_english_answer_fails_lang_ko():
    result = _one(KO, "Here is the report. " * 20)
    assert (result.passed, result.code) == (False, rg.NOT_KOREAN)
    assert result.reason == rg.TEMPLATE_MESSAGES["lang-ko"]


def test_a_korean_answer_with_english_names_passes_lang_ko():
    answer = "`faildex gate check`를 실행했고 PR #12를 main에 병합했습니다. " * 10
    assert _one(KO, answer).passed is True


def test_code_blocks_do_not_count_for_lang_ko():
    code = "```python\n" + "def run(value):\n    return value * 2\n" * 40 + "```\n"
    answer = "아래 코드를 바꿨고 테스트를 모두 통과했습니다. 확인 방법도 적었습니다.\n" + code
    assert len(answer) > 300
    assert _one(KO, answer).passed is True
    english = "I changed the code below and every test passed.\n" + code
    assert _one(KO, english).code == rg.NOT_KOREAN
    tilde = (
        "아래 코드를 바꿨습니다. 확인했습니다.\n~~~\n" + "plain english words here\n" * 30 + "~~~\n"
    )
    assert _one(KO, tilde).passed is True


def test_lang_ko_skips_short_and_structured_answers():
    assert _one(KO, "Done, all tests pass.").reason == rg.SHORT
    assert _one(KO, '{"result": "' + "english " * 60 + '"}').reason == rg.STRUCTURED


def test_an_answer_with_no_letters_passes_lang_ko():
    assert _one(KO, "1234567890 " * 40).passed is True


PATHS = (
    "src/faildex/reportgate.py:629 tests/test_report_gate_v2.py docs/report-gates.md "
    "session_id prompt_id CLAUDE_CODE_ENTRYPOINT=sdk-cli https://example.com/a/b.html"
)


def test_paths_and_identifiers_do_not_count_for_lang_ko():
    """A Korean technical report names many files without backticks; they are not English."""
    answer = "\n".join(
        f"- {PATHS}를 고쳤습니다. 확인 완료." for _ in range(5)
    )
    assert len(answer) > 300
    assert rg.korean_share(answer) >= rg.KO_SHARE
    assert _one(KO, answer).passed is True
    english = "\n".join(f"- I fixed {PATHS} and checked it." for _ in range(5))
    assert _one(KO, english).code == rg.NOT_KOREAN


def test_an_indented_code_block_does_not_count_for_lang_ko():
    code = "\n".join("    result = compute(value, other) and more english words" for _ in range(30))
    answer = "아래 코드를 바꿨고 테스트를 통과했습니다.\n\n" + code + "\n\n확인했습니다.\n"
    assert len(answer) > 300
    assert _one(KO, answer).passed is True
    nested = "\n".join(
        f"- 항목 {n}\n    - English nested bullet item that explains things {n}" for n in range(8)
    )  # an indented list item is prose, not code
    assert _one(KO, nested).code == rg.NOT_KOREAN
    english = "I changed the code below.\n\n" + code + "\n\nAll tests pass now, see above.\n"
    assert _one(KO, english).code == rg.NOT_KOREAN


# Validation and the spec hash ---------------------------------------------------------------


@pytest.mark.parametrize(
    "gate, words",
    [
        ({**SS, "pattern": "x"}, "template"),
        ({**SS, "flags": []}, "template"),
        ({**SS, "scope": "all"}, "template"),
        ({**SS, "head_chars": 10}, "template"),
        ({**SS, "must": "match"}, "template"),
        ({"id": "a", "template": "nope"}, "template must be"),
        ({**KO, "headings": ["x"]}, "headings"),
        ({**KO, "status_chars": 30}, "status_chars"),
        ({**SS, "headings": []}, "headings"),
        ({**SS, "headings": ["  "]}, "headings"),
        ({**SS, "headings": ["a\nb"]}, "headings"),
        ({**SS, "status_chars": 0}, "status_chars"),
        ({**SS, "status_chars": 201}, "status_chars"),
        ({**SS, "mode": "warn"}, "mode"),
        ({**SS, "sessions": "agents"}, "sessions"),
        ({**SS, "sessions": "human", "agent_env": ["BAD-NAME"]}, "agent_env"),
        ({**SS, "agent_env": ["A", "A"]}, "agent_env"),
        ({**SS, "agent_env": "A"}, "agent_env"),
        ({"id": "a", "message": "x"}, "pattern"),  # neither a pattern nor a template
        ({"id": "a", "pattern": "x", "headings": ["y"], "message": "m"}, "headings"),
    ],
)
def test_invalid_v2_keys_make_the_file_invalid(gate, words):
    _write([gate])
    loaded = rg.load(_home())
    assert loaded.gates == [] and words in loaded.error


def test_a_template_gate_has_defaults():
    (gate,) = _load([SS])
    assert (gate.template, gate.min_chars, gate.mode, gate.sessions) == (
        "status-summary",
        1500,
        "enforce",
        "all",
    )
    assert gate.message == rg.TEMPLATE_MESSAGES["status-summary"]
    assert gate.headings == rg.DEFAULT_HEADINGS and gate.status_chars == 40
    (ko,) = _load([KO])
    assert ko.min_chars == 300


def test_a_pattern_gate_keeps_its_spec_hash():
    """A gate trusted before v2 stays trusted: its spec, and so its hash, did not change."""
    entry = {"id": "summary-first", "pattern": "x", "message": "Say x."}
    (gate,) = _load([entry], trust=False)
    old = {"id": "summary-first", "pattern": "x", "flags": [], "scope": "head",
           "head_chars": 400, "min_chars": 300, "message": "Say x.", "must": "match",
           "finding": None}  # fmt: skip
    text = json.dumps(old, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    import hashlib

    assert rg.spec_hash(gate) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    (same,) = _load([{**entry, "mode": "enforce", "sessions": "all"}], trust=False)
    assert rg.spec_hash(same) == rg.spec_hash(gate)
    (shadow,) = _load([{**entry, "mode": "shadow"}], trust=False)
    assert rg.spec_hash(shadow) != rg.spec_hash(gate)


def test_changing_a_template_option_needs_trust_again():
    _load([{**SS, "mode": "shadow"}])
    _write([{**SS, "mode": "shadow", "status_chars": 60}])
    (gate,) = rg.load(_home()).gates
    assert gate.trust == "changed"
    _write([{**SS, "mode": "enforce"}])
    assert rg.load(_home()).gates[0].trust == "changed"


def test_the_starter_is_the_two_templates_in_shadow_for_human_sessions():
    data = rg.starter()
    assert [g["id"] for g in data["gates"]] == ["status-summary", "lang-ko"]
    for gate in data["gates"]:
        assert gate["mode"] == "shadow" and gate["sessions"] == "human"
    _write(data["gates"])
    assert rg.load(_home()).error is None


# (c) sessions -------------------------------------------------------------------------------


def test_the_session_of_a_hook():
    s = rg.session_of({"permission_mode": "default"}, {"CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert (s.entrypoint, s.agent_prompt) == ("cli", False)
    s = rg.session_of({}, {}, agent_prompt=True)
    assert s.entrypoint is None and s.agent_prompt is True


@pytest.mark.parametrize(
    "environ, agent_prompt, applies",
    [
        ({"CLAUDE_CODE_ENTRYPOINT": "cli"}, False, True),
        ({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}, False, True),
        ({}, False, True),  # nothing known: a person is assumed
        ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, False, False),  # claude -p
        ({"CLAUDE_CODE_ENTRYPOINT": "sdk-py"}, False, False),  # the Agent SDK
        ({"CLAUDE_CODE_ENTRYPOINT": "cli", "FAILDEX_AGENT_DRIVEN": "1"}, False, False),
        ({"CLAUDE_CODE_ENTRYPOINT": "cli", "FAILDEX_AGENT_DRIVEN": ""}, False, True),
        ({"CLAUDE_CODE_ENTRYPOINT": "cli", "HERDR_PANE_ID": "p1"}, False, True),  # not listed
        ({"CLAUDE_CODE_ENTRYPOINT": "cli"}, True, False),  # an agent wrote the instruction
    ],
)
def test_sessions_human_applies_only_to_a_person_at_the_keyboard(environ, agent_prompt, applies):
    (human,) = _load([{**SS, "sessions": "human"}])
    (every,) = _load([{**SS, "sessions": "all"}])
    session = rg.session_of({}, environ, agent_prompt=agent_prompt)
    assert rg.applies(human, session) is applies
    assert rg.applies(every, session) is True


def test_agent_env_lists_the_markers_of_agent_driven_sessions():
    (gate,) = _load([{**SS, "sessions": "human", "agent_env": ["HERDR_PANE_ID", "ORCA_PANE_KEY"]}])
    assert rg.applies(gate, rg.session_of({}, {"HERDR_PANE_ID": "3"})) is False
    assert rg.applies(gate, rg.session_of({}, {"FAILDEX_AGENT_DRIVEN": "1"})) is True


def test_check_skips_a_gate_this_session_is_out_of():
    gates = _load([{**SS, "sessions": "human"}])
    session = rg.session_of({}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    (result,) = rg.check("x" * 2000, gates, session=session)
    assert (result.passed, result.skipped, result.reason) == (True, True, rg.OTHER_SESSION)
    (result,) = rg.check("x" * 2000, gates)  # no session given (the CLI): judged
    assert result.passed is False


def test_the_agent_prompt_prefixes_mark_an_agent_instruction():
    config = _home() / ".faildex" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"agent_prompt_prefixes": ["[PM "]}), encoding="utf-8")
    assert rg.agent_prompt("  [PM 지시] 작업", _home()) is True
    assert rg.agent_prompt("작업해 줘", _home()) is False
    assert rg.agent_prompt(None, _home()) is False


# (d) shadow in the Stop hook ----------------------------------------------------------------

SESSION = "sess-v2"


def _hook(cwd, event, message=None, prompt="p-1", text="write the report"):
    data = {
        "session_id": SESSION,
        "prompt_id": prompt,
        "hook_event_name": event,
        "cwd": str(cwd),
        "permission_mode": "default",
        "transcript_path": "/dev/null",
    }
    if event == "UserPromptSubmit":
        data["prompt"] = text
    else:
        data["last_assistant_message"] = message
    out = gatehook.respond(data)
    if event == "Stop":
        return json.loads(out) if out else None
    return out


def _events(name=None):
    path = _home() / ".faildex" / "events.jsonl"
    return [e for e in eventlog.read_events(path) if name is None or e["event"] == name]


def _raw_text() -> str:
    path = _home() / ".faildex" / "events.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def plain(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.delenv("FAILDEX_AGENT_DRIVEN", raising=False)
    folder = tmp_path / "plain"
    folder.mkdir()
    return folder


SECRET = "zebra-quartz-unique-words"
BAD = f"Here is the report about {SECRET}.\n" + LINES


def test_a_shadow_gate_records_and_never_blocks(plain):
    _load([{**SS, "mode": "shadow", "sessions": "human"}, {**KO, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", BAD) is None  # no block
    found = _events("gate_would_block")
    assert sorted((e["gate"], e["reason"]) for e in found) == [
        ("user:ko", rg.NOT_KOREAN),
        ("user:status", rg.SUMMARY_MISSING),
    ]
    hashes = {gate.key: rg.trust_hash(gate) for gate in rg.load(_home()).gates}
    for event in found:
        assert event["session_id"] == SESSION and event["prompt_id"] == "p-1"
        assert event["ts"] and event["stop_seq"] == 1 and event["project"] is None
        assert event["trust_sha256"] == hashes[event["gate"]]
    assert SECRET not in _raw_text() and "Here is the report" not in _raw_text()
    assert _events("gate_failed") == [] and _events("gate_escaped") == []


def test_a_shadow_gate_that_passes_records_nothing(plain):
    _load([{**SS, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", GOOD) is None
    assert _events() == []


def test_an_untrusted_shadow_gate_is_not_run(plain):
    _load([{**SS, "mode": "shadow"}], trust=False)
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", BAD) is None
    assert _events("gate_would_block") == []


def test_an_enforced_template_gate_blocks(plain):
    _load([{**SS, "mode": "enforce"}])
    _hook(plain, "UserPromptSubmit")
    out = _hook(plain, "Stop", BAD)
    assert out["decision"] == "block"
    assert "report gate `status` failed" in out["reason"]
    assert SECRET not in out["reason"]
    (failed,) = _events("gate_failed")
    assert failed["gate"] == "user:status" and failed["sig"] == "status"
    assert _hook(plain, "Stop", GOOD) is None
    assert _events("gate_caught")[0]["gate"] == "user:status"


def test_a_headless_session_runs_no_human_gate(plain, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    _load([{**SS, "mode": "shadow", "sessions": "human"}])
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", BAD) is None
    assert _events() == []
    state = gatehook.state_path(SESSION)
    assert not state.exists()  # nothing to check: no state kept for this instruction


def test_an_agent_marked_session_runs_no_human_gate(plain, monkeypatch):
    monkeypatch.setenv("FAILDEX_AGENT_DRIVEN", "1")
    _load([{**SS, "mode": "shadow", "sessions": "human"}, {**KO, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    _hook(plain, "Stop", BAD)
    assert [e["gate"] for e in _events("gate_would_block")] == ["user:ko"]  # sessions all


def test_an_instruction_from_another_agent_runs_no_human_gate(plain):
    config = _home() / ".faildex" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"agent_prompt_prefixes": ["[PM "]}), encoding="utf-8")
    _load([{**SS, "mode": "shadow", "sessions": "human"}])
    _hook(plain, "UserPromptSubmit", text="[PM 지시] write the report")
    _hook(plain, "Stop", BAD)
    assert _events("gate_would_block") == []
    _hook(plain, "UserPromptSubmit", prompt="p-2", text="write the report")
    _hook(plain, "Stop", BAD, prompt="p-2")
    assert [e["prompt_id"] for e in _events("gate_would_block")] == ["p-2"]


def test_shadow_and_enforce_together(plain):
    _load([{**SS, "mode": "enforce"}, {**KO, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    out = _hook(plain, "Stop", BAD)
    assert out["decision"] == "block" and "`ko`" not in out["reason"]
    assert [e["gate"] for e in _events("gate_would_block")] == ["user:ko"]
    assert [e["gate"] for e in _events("gate_failed")] == ["user:status"]


def test_a_shadow_gate_records_once_per_instruction(plain):
    """A Stop that an enforced gate blocks runs again; the shadow gate that fails each time
    is recorded once for the instruction, not once for each Stop."""
    _load([{**SS, "mode": "enforce"}, {**KO, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", BAD)["decision"] == "block"
    assert _hook(plain, "Stop", BAD + "\nmore english")["decision"] == "block"
    _hook(plain, "Stop", BAD + "\nstill english")
    assert [e["gate"] for e in _events("gate_would_block")] == ["user:ko"]
    _hook(plain, "UserPromptSubmit", prompt="p-2")
    _hook(plain, "Stop", BAD, prompt="p-2")
    found = [(e["prompt_id"], e["gate"]) for e in _events("gate_would_block")]
    assert sorted(found) == [("p-1", "user:ko"), ("p-2", "user:ko")]


def test_a_question_or_plan_mode_records_no_would_block(plain):
    _load([{**KO, "mode": "shadow"}])
    _hook(plain, "UserPromptSubmit")
    assert _hook(plain, "Stop", "Shall I go on with the English text? " * 9 + "\nOK?") is None
    assert _events("gate_would_block") == []


# The event log ------------------------------------------------------------------------------


def _line(**changes):
    event = {"v": 1, "event": "gate_would_block", "event_id": "e1", "ts": "2026-12-09T00:00:00Z",
             "agent": "claude-code", "session_id": "s", "prompt_id": "p", "permission_mode": "default",
             "stop_seq": 1, "event_seq": 1, "project": None, "gate": "user:status",
             "trust_sha256": "ab" * 32, "reason": rg.STATUS_MISSING}  # fmt: skip
    event.update(changes)
    return event


def test_the_event_log_reads_gate_would_block():
    event = eventlog.clean(_line(message="the answer's words"))
    assert event["gate"] == "user:status" and event["reason"] == rg.STATUS_MISSING
    assert "message" not in event  # a field faildex does not know is dropped
    assert eventlog.clean(_line(gate="tests")) is None  # only a report gate
    assert eventlog.clean(_line(reason="free text of the answer")) is None
    assert eventlog.clean(_line(stop_seq=None)) is None
    for code in rg.REASON_CODES:
        assert eventlog.clean(_line(reason=code)) is not None


# The commands -------------------------------------------------------------------------------


def _cli(capsys, *argv):
    from faildex.cli import main

    code = main(["gate", *argv])
    return code, capsys.readouterr().out


def test_init_writes_the_v2_starter_and_list_shows_it(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code, out = _cli(capsys, "init", "--report")
    assert code == 0 and "status-summary, lang-ko" in out
    code, out = _cli(capsys, "list", "--report")
    assert code == 0
    assert "status-summary  not trusted" in out and "lang-ko  not trusted" in out
    assert "template: status-summary" in out and "template: lang-ko" in out
    assert out.count("shadow: records gate_would_block, never blocks") == 2
    assert out.count("only sessions a person directs") == 2
    assert "1500" in out and "300" in out
    rows = json.loads(_cli(capsys, "list", "--report", "--json")[1])["gates"]
    assert [row["template"] for row in rows] == ["status-summary", "lang-ko"]
    assert rows[0]["mode"] == "shadow" and rows[0]["sessions"] == "human"


def test_list_json_shows_the_values_in_effect(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _cli(capsys, "init", "--report")
    rows = json.loads(_cli(capsys, "list", "--report", "--json")[1])["gates"]
    status, ko = rows
    assert "headings" not in status  # the spec: defaults left out (its hash is unchanged)
    assert status["effective"] == {
        "template": "status-summary", "min_chars": 1500, "mode": "shadow", "sessions": "human",
        "agent_env": ["FAILDEX_AGENT_DRIVEN"], "headings": list(rg.DEFAULT_HEADINGS),
        "status_chars": 40,
    }  # fmt: skip
    assert ko["effective"] == {
        "template": "lang-ko", "min_chars": 300, "mode": "shadow", "sessions": "human",
        "agent_env": ["FAILDEX_AGENT_DRIVEN"], "ko_share": rg.KO_SHARE,
    }  # fmt: skip


def test_list_counts_would_block_once_per_instruction(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _cli(capsys, "init", "--report")
    log = _home() / ".faildex" / "events.jsonl"
    lines = [
        _line(event_id="a1", session_id="s1", prompt_id="p1", stop_seq=1),
        _line(event_id="a2", session_id="s1", prompt_id="p1", stop_seq=2),  # same instruction
        _line(
            event_id="a3",
            session_id="s1",
            prompt_id="p2",
            reason=rg.SUMMARY_MISSING,
            ts="2026-12-10T00:00:00Z",
        ),
        _line(
            event_id="a4", session_id="s2", prompt_id="p1", gate="user:lang-ko", reason=rg.NOT_KOREAN
        ),
    ]
    log.write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    rows = {r["id"]: r for r in json.loads(_cli(capsys, "list", "--report", "--json")[1])["gates"]}
    assert rows["status-summary"]["would_block"]["instructions"] == 0  # user:status is not it
    assert rows["lang-ko"]["would_block"] == {
        "instructions": 1, "reasons": {rg.NOT_KOREAN: 1},
        "first": "2026-12-09T00:00:00Z", "last": "2026-12-09T00:00:00Z",
    }  # fmt: skip
    log.write_text(
        "".join(json.dumps({**e, "gate": "user:status-summary"}) + "\n" for e in lines[:3]),
        encoding="utf-8",
    )
    rows = {r["id"]: r for r in json.loads(_cli(capsys, "list", "--report", "--json")[1])["gates"]}
    assert rows["status-summary"]["would_block"] == {
        "instructions": 2, "reasons": {rg.STATUS_MISSING: 1, rg.SUMMARY_MISSING: 1},
        "first": "2026-12-09T00:00:00Z", "last": "2026-12-10T00:00:00Z",
    }  # fmt: skip
    code, out = _cli(capsys, "list", "--report")
    assert code == 0
    assert "would have blocked 2 instructions (status_missing 1, summary_missing 1)" in out


def test_check_marks_a_shadow_failure(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _cli(capsys, "init", "--report")
    answer = tmp_path / "a.md"
    answer.write_text("Here is what I did.\n" + LINES, encoding="utf-8")
    code, out = _cli(capsys, "check", "--report", "--message-file", str(answer))
    assert code == 1
    assert f"status-summary: fail ({rg.SUMMARY_MISSING}): " in out
    assert f"lang-ko: fail ({rg.NOT_KOREAN}): " in out
    assert "(shadow: the Stop hook records it and does not block)" in out
    answer.write_text(GOOD.replace(BODY, KO_BODY), encoding="utf-8")
    code, out = _cli(capsys, "check", "--report", "--message-file", str(answer))
    assert code == 0 and "status-summary: pass" in out and "lang-ko: pass" in out


def test_trust_names_the_template(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    _cli(capsys, "init", "--report")
    code, out = _cli(capsys, "trust", "--report")
    assert code == 0 and "It checks: template status-summary" in out
    assert all(gate.trusted for gate in rg.load(_home()).gates)


@pytest.mark.parametrize(
    "answer",
    [
        "`" * 1_000_000,
        "```x\n" * 250_000,
        "~" * 500_000 + "\n" + "a" * 500_000,
        "가나다 abc `x` ~~~\n" * 60_000,
        "\n" * 1_000_000 + "x",
        "a" * 1_000_000,
        "a/" * 500_000,
        "a." * 500_000 + "x",
        "    abc def\n" * 80_000,
        "핵심요약 " * 200_000,
        "가" + "." * 1_000_000,
        "가" + "=" * 1_000_000,
        "가" + ":" * 1_000_000,
        "가 " + "/\\._:=@" * 125_000,
        "가" + "-" * 1_000_000 + ".",
    ],
    ids=["backticks", "fences", "tildes", "mixed", "blank lines", "letters", "slashes",
         "dots", "indented", "headings", "dot run", "equals run", "colon run",
         "separator mix", "dash run"],
)
def test_the_templates_read_a_1mb_answer_in_linear_time(answer):
    import time

    gates = _load([SS, KO])
    started = time.perf_counter()
    rg.check(answer, gates)
    assert time.perf_counter() - started < 1.0


def test_a_fence_closes_only_with_its_own_kind_and_length():
    prose = "이 답은 한국어로 썼고 코드 블록만 영어입니다. 확인했습니다. " * 3
    english = "this English text is outside every fence " * 10
    assert _one(KO, prose + "\n````\ncode\n```\nstill code " * 5 + "\n````\n").passed is True
    assert _one(KO, prose + "\n~~~\nfenced english\n~~~\n" + english).code == rg.NOT_KOREAN
