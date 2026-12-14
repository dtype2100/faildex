"""Correction candidates on UserPromptSubmit (intent-v3 F3).

A deterministic set of correction expressions (Korean and English) marks an instruction
as a correction candidate. The hook writes one `correction_candidate` event (the
instruction id, a key of its normal form, the pattern ids; never its words), shows the
person one line (`systemMessage`) and gives the model nothing. The exact-repeat note and
its ask-the-user step are off by default (`repeat_note` in ~/.faildex/config.json).

Every prompt here is invented.
"""

import json
import re
from pathlib import Path

import pytest

from faildex import corrections, eventlog, gatehook, repeat
from faildex.cli import main

SESSION = "sess-c"


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def ups(cwd, text, session=SESSION, prompt="p-1", **more):
    return {
        "session_id": session,
        "prompt_id": prompt,
        "hook_event_name": "UserPromptSubmit",
        "cwd": str(cwd),
        "prompt": text,
        **more,
    }


def log_path() -> Path:
    return Path.home() / ".faildex" / "events.jsonl"


def raw_events(name="correction_candidate"):
    if not log_path().exists():
        return []
    rows = [
        json.loads(line) for line in log_path().read_text(encoding="utf-8").splitlines() if line
    ]
    return [e for e in rows if e["event"] == name]


def write_config(**values):
    path = Path.home() / ".faildex" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values), encoding="utf-8")


# The matcher -------------------------------------------------------------------------------


def test_the_patterns_are_the_v2_set_with_stable_ids():
    ids = [pid for pid, _ in corrections.PATTERNS]
    assert len(ids) == len(set(ids)) == 70
    assert ids[0] == "ko01" and ids[61] == "ko62" and ids[62] == "en01" and ids[-1] == "en08"
    assert all(re.fullmatch(r"(ko|en)[0-9]{2}", pid) for pid in ids)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("그게 아니라 요약을 먼저 쓰라는 거였어", {"ko02", "ko03", "ko20"}),
        ("이미 말했잖아. 세션 닫아", {"ko07", "ko08", "ko49"}),
        ("보고에서 결론이 빠졌어", {"ko23"}),
        ("앞으로는 한글로 답해", {"ko14", "ko34"}),
        ("네가 직접 실행할 수 있잖아", {"ko36"}),
        ("That is not what I asked, use the other reviewer instead", {"en01", "en03", "en06"}),
        ("Don't push yet", {"en07"}),
        ("WRONG folder", {"en05"}),
    ],
)
def test_correction_expressions_name_their_patterns(text, expected):
    assert set(corrections.matches(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "README에 설치 절차를 추가해 줘",
        "Add a test for the empty case",
        "오늘 회의 내용을 정리해",
        "stopwatch module needs a reset method",  # `stop` only as a whole word
        "",
    ],
)
def test_ordinary_instructions_match_nothing(text):
    assert corrections.matches(text) == []


def test_pasted_content_tags_are_ignored_and_only_the_first_600_characters_count():
    assert corrections.matches('<pasted_content name="wrong.txt">') == []
    assert corrections.matches("가" * 600 + " 그게 아니") == []
    assert corrections.matches("가" * 590 + " 그게 아니") == ["ko02"]


def test_matches_come_in_pattern_order_once_each():
    assert corrections.matches("wrong, wrong, again wrong") == ["en04", "en05"]


@pytest.mark.parametrize(
    ("text", "person"),
    [
        ("make the report shorter", True),
        ("continue", True),  # a go-ahead word: a person's, though no correction
        ("/review the last change", True),
        # Claude Code keeps a slash command in the transcript between tags.
        ("<command-message>review</command-message>\n<command-name>/review</command-name>", True),
        ("<command-name>/review</command-name>\n<command-args></command-args>", True),
        ('<pasted_content id="1">a log</pasted_content>', True),
        ('  <pasted_content id="1">[a line of a log]', False),
        ("<task-notification>a background task ended</task-notification>", False),
        ("  <system-reminder>the date changed</system-reminder>", False),
        ("[orch] start task 3", False),
        ("PM: start task 3", False),  # a configured prefix
        ("  PM: start task 3", False),
    ],
)
def test_who_wrote_an_instruction_goes_by_how_it_starts(text, person):
    write_config(agent_prompt_prefixes=["PM: "])
    assert corrections.by_person(text) is person


def test_the_key_is_16_hex_of_the_whole_normal_form_and_equals_the_sentence_key_when_short():
    import hashlib

    text = "그게 아니라, 요약 먼저!"
    normal = repeat.normalize(text)
    assert corrections.prompt_key(text) == hashlib.sha256(normal.encode()).hexdigest()[:16]
    assert corrections.prompt_key(text) == repeat.sentence_key(text)
    long = "그게 아니라 " + "가" * 400  # past the repeat index's 200 characters: still keyed
    assert re.fullmatch(r"[0-9a-f]{16}", corrections.prompt_key(long))
    assert corrections.prompt_key("?! ") is None


# The hook ----------------------------------------------------------------------------------


def test_a_correction_shows_the_person_one_line_and_gives_the_model_nothing(work):
    text = "그게 아니라 요약을 먼저 쓰라는 거였어"
    out = gatehook.respond(ups(work, text))
    found = json.loads(out)
    assert set(found) == {"systemMessage"}  # no hookSpecificOutput, no additionalContext
    line = found["systemMessage"]
    assert "\n" not in line and len(line) <= 160
    assert "ko02" in line and "faildex corrections" in line
    (event,) = raw_events()
    assert event["intent"] == f"claude-code:{SESSION}:p-1"
    assert event["key"] == corrections.prompt_key(text)
    assert event["patterns"] == ["ko02", "ko03", "ko20"]
    assert event["session_id"] == SESSION and event["prompt_id"] == "p-1"


def test_no_word_of_the_instruction_is_kept(work):
    text = "That is not what I asked about the zebra-umbrella migration"
    gatehook.respond(ups(work, text))
    stored = log_path().read_text(encoding="utf-8")
    assert raw_events() and "zebra" not in stored and "umbrella" not in stored
    assert "asked" not in stored and "migration" not in stored


def test_an_ordinary_instruction_records_nothing_and_says_nothing(work):
    assert gatehook.respond(ups(work, "README에 설치 절차를 추가해 줘")) == ""
    assert raw_events() == []


@pytest.mark.parametrize(
    "text",
    [
        "[PM 지시] 그게 아니라 다시 해",  # a relayed instruction
        "<task-notification>wrong</task-notification>",
        "/review again",
    ],
)
def test_system_lines_relays_and_slash_commands_are_left_out(work, text):
    assert gatehook.respond(ups(work, text)) == ""
    assert raw_events() == []


def test_an_instruction_that_starts_with_a_pasted_content_tag_still_counts(work):
    out = gatehook.respond(ups(work, '<pasted_content name="notes.txt">\n그게 아니라 요약 먼저'))
    assert json.loads(out)["systemMessage"]
    assert raw_events()[0]["patterns"] == ["ko02", "ko03"]


def test_agent_prompt_prefixes_are_left_out(work):
    write_config(agent_prompt_prefixes=["Reviewer:"])
    assert gatehook.respond(ups(work, "Reviewer: this is wrong")) == ""
    assert raw_events() == []


def test_the_hook_run_twice_loads_one_event(work):
    text = "아니, 다시 만들어"
    first = gatehook.respond(ups(work, text))
    second = gatehook.respond(ups(work, text))
    assert first and second
    assert len(raw_events()) == 2
    loaded = [e for e in eventlog.read_events(log_path()) if e["event"] == "correction_candidate"]
    assert len(loaded) == 1


def test_off_by_environment_or_config(work, monkeypatch):
    monkeypatch.setenv("FAILDEX_CORRECTIONS", "0")
    assert gatehook.respond(ups(work, "그게 아니라", prompt="p-1")) == ""
    monkeypatch.delenv("FAILDEX_CORRECTIONS")
    write_config(correction_candidates=False)
    assert gatehook.respond(ups(work, "그게 아니라", prompt="p-2")) == ""
    assert raw_events() == []


def test_a_bad_session_id_records_nothing(work):
    assert gatehook.respond(ups(work, "그게 아니라", session="../x")) == ""
    assert raw_events() == []


def test_an_event_log_that_cannot_be_written_says_nothing(work):
    log_path().parent.mkdir(parents=True, exist_ok=True)
    log_path().mkdir()  # a folder where the file should be
    assert gatehook.respond(ups(work, "그게 아니라")) == ""


def test_with_a_requirement_list_the_list_goes_to_the_model_and_the_line_to_the_person(work):
    text = "그게 아니라 다음을 해\n- R1 요약 먼저\n- R2 결론 끝에"
    found = json.loads(gatehook.respond(ups(work, text)))
    assert "faildex corrections" in found["systemMessage"]
    context = found["hookSpecificOutput"]
    assert context["hookEventName"] == "UserPromptSubmit"
    assert context["additionalContext"].startswith("[faildex asks]")
    assert "correction" not in context["additionalContext"]


def test_through_the_command_line(work, monkeypatch, capsys):
    from gatekit import hook

    code, out = hook(monkeypatch, capsys, ups(work, "Don't push yet"))
    assert code == 0
    assert set(json.loads(out)) == {"systemMessage"}
    assert raw_events()[0]["patterns"] == ["en07"]


# The exact-repeat note: off by default -------------------------------------------------------


def test_the_repeat_note_is_off_by_default_but_the_repeat_is_still_recorded(work):
    for n, session in enumerate(["s-1", "s-2", "s-3"]):
        out = repeat.on_prompt(ups(work, "핵심 요약.", session=session, prompt=f"p-{n}"))
        assert out == ""
    assert len(raw_events("prompt_repeat")) == 2
    assert len(repeat.read_index()) == 3


def test_the_repeat_note_comes_back_with_the_config_flag(work):
    write_config(repeat_note="note")
    repeat.on_prompt(ups(work, "핵심 요약.", session="s-1", prompt="p-1"))
    repeat.on_prompt(ups(work, "핵심 요약.", session="s-2", prompt="p-2"))
    out = repeat.on_prompt(ups(work, "핵심 요약.", session="s-3", prompt="p-3"))
    assert out.startswith("[faildex repeat]") and "faildex repeat confirm" not in out


def test_the_ask_step_needs_its_own_level(work):
    write_config(repeat_note="ask")
    repeat.on_prompt(ups(work, "핵심 요약.", session="s-1", prompt="p-1"))
    repeat.on_prompt(ups(work, "핵심 요약.", session="s-2", prompt="p-2"))
    out = repeat.on_prompt(ups(work, "핵심 요약.", session="s-3", prompt="p-3"))
    assert "faildex repeat confirm" in out


@pytest.mark.parametrize(("env", "config", "level"), [
    (None, None, "off"), (None, "note", "note"), ("ask", "off", "ask"), ("off", "ask", "off"),
    (None, "loud", "off"), ("bogus", "note", "note"), (None, True, "off"),
])  # fmt: skip
def test_the_note_level_reads_the_environment_then_the_config(monkeypatch, env, config, level):
    if env is not None:
        monkeypatch.setenv("FAILDEX_REPEAT_NOTE", env)
    if config is not None:
        write_config(repeat_note=config)
    assert repeat.note_level() == level


# The event in the log ------------------------------------------------------------------------


def _candidate(**fields):
    found = {
        "v": 1, "event": "correction_candidate", "event_id": "a" * 32, "ts": "2026-12-01T10:00:00Z",
        "intent": "claude-code:s:p", "key": "ab" * 8, "patterns": ["ko02"],
    }  # fmt: skip
    found.update(fields)
    return found


def test_the_log_reader_keeps_the_known_fields_only():
    event = eventlog.clean(_candidate(text="그게 아니라", agent="claude-code", session_id="s"))
    assert event is not None
    assert set(event) == {"v", "event", "event_id", "ts", "intent", "key", "patterns"}


@pytest.mark.parametrize(
    "bad",
    [
        {"patterns": []},
        {"patterns": ["xx99"]},
        {"patterns": "ko02"},
        {"intent": "nope"},
        {"key": "XYZ"},
    ],
)
def test_the_log_reader_skips_a_malformed_candidate(bad):
    assert eventlog.clean(_candidate(**bad)) is None


def test_a_candidate_makes_no_node():
    from faildex.projection import project_events

    found = project_events([eventlog.clean(_candidate())])
    assert not any(found["nodes"].values()) and not found["links"] and not found["intents"]


# `faildex corrections` ----------------------------------------------------------------------


def _log(*rows):
    log_path().parent.mkdir(parents=True, exist_ok=True)
    with log_path().open("a", encoding="utf-8") as handle:
        for n, (ts, patterns) in enumerate(rows):
            handle.write(
                json.dumps(_candidate(event_id=f"{n:032x}", ts=ts, patterns=patterns)) + "\n"
            )


def test_corrections_lists_counts_by_day_and_pattern_without_words(capsys, monkeypatch):
    monkeypatch.setattr(corrections, "today", lambda: "2026-12-09")
    _log(
        ("2026-12-08T01:00:00Z", ["ko02", "ko03"]),
        ("2026-12-08T09:00:00Z", ["ko02"]),
        ("2026-12-09T03:00:00Z", ["en07"]),
        ("2026-10-01T03:00:00Z", ["ko10"]),  # older than 30 days
    )
    assert main(["corrections"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("3 ")  # three candidates in the last 30 days
    day8 = next(line for line in out.splitlines() if line.startswith("2026-12-08"))
    assert re.search(r"\b2\b", day8) and "ko02 2" in day8 and "ko03 1" in day8
    day9 = next(line for line in out.splitlines() if line.startswith("2026-12-09"))
    assert "en07 1" in day9
    assert "2026-10-01" not in out and "ko10" not in out
    assert "그게" not in out


def test_corrections_days_and_events_options(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(corrections, "today", lambda: "2026-12-09")
    _log(("2026-12-01T01:00:00Z", ["ko02"]))
    other = tmp_path / "other.jsonl"
    other.write_text(json.dumps(_candidate(ts="2026-12-09T01:00:00Z", patterns=["en05"])) + "\n")
    assert main(["corrections", "--days", "3"]) == 0
    assert "2026-12-01" not in capsys.readouterr().out
    assert main(["corrections", "--events", str(other)]) == 0
    out = capsys.readouterr().out
    assert "en05 1" in out and "ko02" not in out


def test_corrections_with_none_says_so_in_both_languages(capsys):
    assert main(["corrections"]) == 0
    assert "No correction candidate" in capsys.readouterr().out
    assert main(["--lang", "ko", "corrections"]) == 0
    assert "교정 후보" in capsys.readouterr().out


def test_corrections_rejects_days_out_of_range(capsys):
    with pytest.raises(SystemExit) as done:
        main(["corrections", "--days", "0"])
    assert done.value.code == 2
    assert main(["corrections", "--days", "99999"]) == 2


def test_corrections_patterns_lists_every_id(capsys):
    assert main(["corrections", "--patterns"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in out] == [pid for pid, _ in corrections.PATTERNS]
