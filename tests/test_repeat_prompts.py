"""Repeated instructions found by UserPromptSubmit (contract v5 sections 1 to 3; W1-1 to
W1-4).

Every prompt here is invented. The working folder is a plain folder of the test (no git
repository) unless a case says otherwise; temporary folders count as ordinary folders
except where a case puts them back on the list of folders left out.
"""

import json
import time
from pathlib import Path

import pytest

from faildex import repeat
from faildex import review as rv

SUMMARY = "핵심 요약."  # the same sentence as "핵심요약" once normalized


@pytest.fixture(autouse=True)
def _note_on(monkeypatch):
    """These cases test the note and its ask step, off by default since intent-v3 F3
    (test_corrections.py covers the default): turned on as `repeat_note` "ask" does."""
    monkeypatch.setenv("FAILDEX_REPEAT_NOTE", "ask")


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def ups(cwd, text, session="sess-a", prompt="p-1"):
    return {
        "session_id": session,
        "prompt_id": prompt,
        "hook_event_name": "UserPromptSubmit",
        "cwd": str(cwd),
        "prompt": text,
    }


def index_lines(home=None):
    path = repeat.index_path(home)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def reviews(path=None):
    path = path or Path.home() / ".faildex" / "events.jsonl"
    if not path.exists():
        return []
    found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [e for e in found if e["event"] == "review"]


# W1-1: normalizing and leaving out ------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("핵심 요약.", "핵심요약"),
        ("핵심요약!!", "  핵심\t요약 "),
        ("Key Summary", "key-summary"),
        ("ＫＥＹ　ＳＵＭＭＡＲＹ", "key summary"),  # full-width letters and space
        ("핵심, 요약?", "핵심요약"),
        ("Straße", "STRASSE"),  # casefold, not lower
        ("line\none", "lineone"),  # control characters go too
    ],
)
def test_the_same_sentence_gets_the_same_key(a, b):
    assert repeat.sentence_key(a) == repeat.sentence_key(b)
    assert repeat.sentence_key(a) is not None


def test_different_sentences_get_different_keys():
    assert repeat.sentence_key("핵심요약") != repeat.sentence_key("핵심요약해")


def test_the_key_is_16_hex_digits_of_the_normal_form_and_not_the_finding_key():
    import hashlib

    key = repeat.sentence_key(SUMMARY)
    assert key == hashlib.sha256("핵심요약".encode()).hexdigest()[:16]
    assert key != rv.finding_key(SUMMARY)


@pytest.mark.parametrize(("text", "made"), [("a", False), ("ab", True), ("x" * 200, True), ("x" * 201, False)])
def test_a_key_only_for_2_to_200_characters(text, made):
    assert (repeat.sentence_key(text) is not None) is made


def test_one_and_201_characters_leave_the_index_empty(work):
    for n, text in enumerate(["a", "y" * 201]):
        assert repeat.on_prompt(ups(work, text, prompt=f"p-{n}")) == ""
    assert index_lines() == []


@pytest.mark.parametrize(
    "text",
    ["<command-name>/clear</command-name>", "[Request interrupted by user]", "  <system>x</system>",
     "/compact keep the summary", "/review"],
)
def test_system_lines_and_slash_commands_are_left_out(work, text):
    assert repeat.on_prompt(ups(work, text)) == ""
    assert index_lines() == []


@pytest.mark.parametrize(
    "text",
    ["진행", "진행해", "진행해줘.", "이어서", "이어서 진행", "계속", "승인", "권장안 진행",
     "권장안대로", "권장안대로 진행", "네", "응", "OK", "Yes!", "continue", "Go", "proceed."],
)
def test_go_ahead_words_are_left_out(work, text):
    assert repeat.on_prompt(ups(work, text)) == ""
    assert index_lines() == []


def test_a_temporary_working_folder_counts_like_any_other(work):
    # contract v5.1 E dropped this exclusion for the hook (scans still leave them out)
    repeat.on_prompt(ups(work, SUMMARY))
    assert len(index_lines()) == 1


def test_the_default_temporary_folders_include_the_system_ones():
    import tempfile

    roots = {Path(p).as_posix() for p in repeat.TEMP_ROOTS}
    assert {"/tmp", "/private/tmp", "/var/folders"} <= roots
    assert repeat.under_temp(Path(tempfile.gettempdir()) / "x", repeat.default_temp_roots())


def test_sentences_and_keys_the_user_ignores_are_left_out(work):
    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ignore": ["다음 단계", "check status."]}), encoding="utf-8")
    assert repeat.on_prompt(ups(work, "다음단계!", prompt="p-1")) == ""
    assert repeat.on_prompt(ups(work, "Check Status", prompt="p-2")) == ""
    assert index_lines() == []
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-3"))
    assert len(index_lines()) == 1


def test_an_ignore_entry_with_no_words_leaves_long_instructions_in(work):
    """H7 (PR #82 round 2): `---` in `ignore` is the empty normal form; an instruction too
    long for a key (None) must not match it, or every long instruction is left out."""
    from faildex import asks

    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ignore": ["---", ""]}), encoding="utf-8")
    long = "please " + "update the release notes and the table " * 10
    assert repeat.key_of(repeat.normalize(long)) is None
    assert not repeat.is_ignored(repeat.normalize(long), repeat.settings())
    assert asks.is_target(long)


def test_a_broken_ignore_file_ignores_nothing(work):
    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    repeat.on_prompt(ups(work, SUMMARY))
    assert len(index_lines()) == 1


def test_faildex_repeat_0_turns_it_off(work, monkeypatch):
    monkeypatch.setenv("FAILDEX_REPEAT", "0")
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-1")) == ""
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")) == ""
    assert index_lines() == []


def test_an_index_line_holds_the_key_and_ids_never_the_words(work):
    repeat.on_prompt(ups(work, SUMMARY))
    (line,) = index_lines()
    assert set(line) == {"v", "key", "intent", "session", "ts", "project"}
    assert line["v"] == 1
    assert line["key"] == repeat.sentence_key(SUMMARY)
    assert line["intent"] == "claude-code:sess-a:p-1"
    assert line["session"] == "sess-a"
    assert line["project"] is None  # no git repository here
    assert line["ts"].endswith("Z")
    raw = repeat.index_path().read_text(encoding="utf-8")
    assert "핵심" not in raw and "요약" not in raw


def test_inside_a_git_repository_the_line_has_the_project(tmp_path):
    from gatekit import init_repo

    from faildex import fingerprint as fp

    root = init_repo(tmp_path / "repo")
    repeat.on_prompt(ups(root, SUMMARY))
    (line,) = index_lines()
    assert line["project"] == fp.project_hash(root)


# W1-2: observed, asked, confirmed, ignored (contract v5.2 K) ----------------------------------


def events_of(name, path=None):
    path = path or Path.home() / ".faildex" / "events.jsonl"
    if not path.exists():
        return []
    found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [e for e in found if e["event"] == name]


KEY = repeat.sentence_key(SUMMARY)


def test_the_same_key_in_another_instruction_is_observed(work):
    assert repeat.on_prompt(ups(work, "핵심요약", prompt="p-1")) == ""
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert out.startswith("[faildex repeat] The user has sent this same request in 1 earlier")
    assert "faildex repeat confirm" not in out  # not yet 3 instructions over 2 conversations
    (event,) = events_of("prompt_repeat")
    assert event["intent"] == "claude-code:sess-a:p-2"
    assert event["key"] == KEY
    assert (event["seen"], event["sessions"]) == (1, 1)
    assert (event["session_id"], event["prompt_id"]) == ("sess-a", "p-2")
    assert event["event_id"] == repeat.event_id("claude-code:sess-a:p-2", KEY, "prompt_repeat")
    assert "핵심" not in json.dumps(event, ensure_ascii=False)  # no words
    assert reviews() == []  # observed only
    assert not repeat.outbox_path().exists()  # sent, and taken out of the outbox


def test_the_same_instruction_sent_again_says_nothing(work):
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-1")) == ""
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")) == ""
    assert len(events_of("prompt_repeat")) == 1
    assert len(index_lines()) == 2  # written once each


def test_the_same_key_in_another_conversation_is_a_repeat(work):
    repeat.on_prompt(ups(work, SUMMARY, session="sess-a", prompt="p-1"))
    out = repeat.on_prompt(ups(work, "핵심요약", session="sess-b", prompt="p-1"))
    assert "in 1 earlier instruction(s)" in out
    (event,) = events_of("prompt_repeat")
    assert (event["intent"], event["sessions"]) == ("claude-code:sess-b:p-1", 2)


def test_three_instructions_over_two_conversations_ask_but_record_no_review(work):
    repeat.on_prompt(ups(work, SUMMARY, session="sess-a", prompt="p-1"))
    out = repeat.on_prompt(ups(work, SUMMARY, session="sess-a", prompt="p-2"))
    assert "faildex repeat confirm" not in out
    out = repeat.on_prompt(ups(work, "핵심, 요약!", session="sess-b", prompt="p-1"))
    assert out.endswith(
        "ask the user once whether to record it as a correction; if they agree, run "
        f"`faildex repeat confirm {KEY} --text '핵심요약'`, and if they decline, run "
        f"`faildex repeat ignore {KEY} --text '핵심요약'`."
    )
    assert reviews() == []  # no promotion without the person


def test_three_instructions_in_one_conversation_do_not_ask(work):
    for n in range(1, 4):
        out = repeat.on_prompt(ups(work, SUMMARY, prompt=f"p-{n}"))
    assert "faildex repeat confirm" not in out


def test_confirm_records_every_instruction_once_and_new_ones_get_a_review(work):
    repeat.on_prompt(ups(work, SUMMARY, session="sess-a", prompt="p-1"))
    repeat.on_prompt(ups(work, "핵심요약", session="sess-b", prompt="p-1"))
    done = repeat.confirm(KEY, "핵심 요약!")  # the words as typed or as the note gives them
    finding = rv.finding_key("핵심요약")
    assert (done.finding, done.text, done.written, done.already) == (finding, "핵심요약", 2, 0)
    found = reviews()
    assert sorted(e["intent"] for e in found) == ["claude-code:sess-a:p-1", "claude-code:sess-b:p-1"]
    for event in found:
        assert event["kind"] == "human" and event["reviewer"] == "user"
        assert event["recorded_by"] == "faildex:repeat-confirm"
        assert event["source"] is None and event["state_commit"] is None
        assert event["findings"] == [
            {"key": finding, "text": "핵심요약", "severity": "correction", "auto": True}]
        assert event["event_id"] == repeat.event_id(event["intent"], finding, "review")
    stamps = {line["intent"]: line["ts"] for line in index_lines()}
    assert all(e["intent_ts"] == stamps[e["intent"]] for e in found)
    # again: nothing new
    again = repeat.confirm(KEY, "핵심요약")
    assert (again.written, again.already) == (0, 2) and len(reviews()) == 2
    assert repeat.settings()["confirmed"] == {KEY: finding}
    # a new instruction of the key gets its review at once, and no question
    out = repeat.on_prompt(ups(work, SUMMARY, session="sess-c", prompt="p-1"))
    assert "faildex repeat confirm" not in out and out.startswith("[faildex repeat]")
    assert len(reviews()) == 3


def test_confirm_with_finding_joins_a_finding_recorded_before(work):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    done = repeat.confirm(KEY, "핵심요약", "0123456789abcdef")
    assert (done.finding, done.text) == ("0123456789abcdef", "핵심요약")
    assert {e["findings"][0]["key"] for e in reviews()} == {"0123456789abcdef"}


def test_confirm_refuses_what_it_cannot_record(work):
    with pytest.raises(repeat.RepeatError, match="bad_key"):
        repeat.confirm("xyz", "핵심요약")
    with pytest.raises(repeat.RepeatError, match="unknown_key"):
        repeat.confirm(KEY, "핵심요약")  # the index has no instruction of it
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    with pytest.raises(repeat.RepeatError, match="bad_finding"):
        repeat.confirm(KEY, "핵심요약", "nope")
    assert reviews() == [] and repeat.settings()["confirmed"] == {}


@pytest.mark.parametrize("words", ["핵심 요약 해줘", "", "핵", "x" * 201])
def test_confirm_needs_the_words_of_the_key(work, words):
    """C1: the words given must make the key again; nothing is written otherwise."""
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    with pytest.raises(repeat.RepeatError, match="text_mismatch"):
        repeat.confirm(KEY, words)
    with pytest.raises(repeat.RepeatError, match="text_mismatch"):
        repeat.ignore(KEY, words)
    assert reviews() == [] and repeat.settings() == {"ignore": [], "confirmed": {}}
    assert not repeat.outbox_path().exists()


def test_confirm_reads_no_conversation_log(work, monkeypatch):
    """C1: run in another process after the hook ended, it needs the index and --text only."""
    from faildex.adapters import claude_code

    def no_logs(*_args, **_kwargs):
        raise AssertionError("a conversation log was read")

    monkeypatch.setattr(claude_code, "_records", no_logs)
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    assert repeat.confirm(KEY, "핵심요약").written == 1


def test_an_ignored_key_says_nothing_again(work):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert repeat.ignore(KEY) is True
    assert repeat.ignore(KEY) is False
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-3")) == ""
    assert len(events_of("prompt_repeat")) == 1


def test_settings_keep_keys_faildex_does_not_know(work):
    path = repeat.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ignore": ["다음단계"], "mine": 1}), encoding="utf-8")
    repeat.ignore(KEY)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mine"] == 1 and data["ignore"] == ["다음단계", KEY]


def test_an_agent_prompt_prefix_is_left_out(work):
    config = Path.home() / ".faildex" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"agent_prompt_prefixes": ["[PM 지시"]}), encoding="utf-8")
    assert repeat.excluded("  [PM 지시] do it")
    config.write_text(json.dumps({"agent_prompt_prefixes": ["PM:"]}), encoding="utf-8")
    assert repeat.on_prompt(ups(work, "PM: 핵심요약", prompt="p-1")) == ""
    assert index_lines() == []


def test_an_event_the_log_would_not_take_waits_in_the_outbox(work):
    from faildex import events as ev

    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    log = Path.home() / ".faildex" / "events.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with ev.locked(ev.lock_beside(log), 1.0):  # the event log is busy
        out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"), budget=0.5)
    assert out.startswith("[faildex repeat]")
    assert events_of("prompt_repeat") == []
    (waiting,) = [json.loads(line) for line in repeat.outbox_path().read_text().splitlines()]
    assert [e["event"] for e in waiting["events"]] == ["prompt_repeat"]
    assert [line["intent"] for line in waiting["index"]] == ["claude-code:sess-a:p-2"]
    repeat.on_prompt(ups(work, "anything else", prompt="p-3"))  # the next instruction sends it
    assert len(events_of("prompt_repeat")) == 1
    assert not repeat.outbox_path().exists()


def test_the_events_go_to_the_events_file_given(work, tmp_path):
    log = tmp_path / "log" / "events.jsonl"
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"), events=log)
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"), events=log)
    assert len(events_of("prompt_repeat", log)) == 1
    assert events_of("prompt_repeat") == []


def test_the_repeat_state_has_one_lock(work):
    from faildex import events as ev

    repeat.lock_path().parent.mkdir(parents=True, exist_ok=True)
    with ev.locked(repeat.lock_path(), 1.0):
        assert repeat.on_prompt(ups(work, SUMMARY)) == ""  # busy past 0.2 s: silent
    assert index_lines() == []
    assert repeat.lock_path().name == "repeat.lock"


# W1-3: what the agent is told --------------------------------------------------------------


def test_the_note_word_for_word(work):
    repeat.on_prompt(ups(work, "핵심요약", prompt="p-1"))
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert out == (
        '[faildex repeat] The user has sent this same request in 1 earlier instruction(s): '
        '"핵심요약". If it corrects how you answered before, apply it now and in later answers '
        "without being asked. If it is a routine request, ignore this note."
    )


def test_the_note_with_the_question_word_for_word(work):
    for n, session in enumerate(["sess-a", "sess-a", "sess-b"]):
        out = repeat.on_prompt(ups(work, SUMMARY, session=session, prompt=f"p-{n}"))
    assert out == (
        '[faildex repeat] The user has sent this same request in 2 earlier instruction(s): '
        '"핵심요약". If it corrects how you answered before, apply it now and in later answers '
        "without being asked. If it is a routine request, ignore this note. When the same "
        "request has come in 3 or more instructions across 2 or more conversations, ask the "
        "user once whether to record it as a correction; if they agree, run `faildex repeat "
        f"confirm {KEY} --text '핵심요약'`, and if they decline, run `faildex repeat ignore "
        f"{KEY} --text '핵심요약'`."
    )


def test_the_note_quotes_the_first_40_characters_of_the_normal_form(work):
    text = "Always put the three line key summary first and keep it short, please"
    repeat.on_prompt(ups(work, text, prompt="p-1"))
    out = repeat.on_prompt(ups(work, text, prompt="p-2"))
    assert f'instruction(s): "{repeat.normalize(text)[:40]}". If it' in out


def test_no_repeat_prints_nothing(work):
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-1")) == ""
    assert repeat.on_prompt(ups(work, "다른 지시", prompt="p-2")) == ""


GAP = (
    "A gate for this finding exists ({}) and the request still came back: "
    "treat it as a gap in that gate."
)


def _confirmed(finding="0123456789abcdef"):
    path = repeat.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"confirmed": {KEY: finding}}), encoding="utf-8")


def test_a_project_gate_from_the_confirmed_finding_adds_the_gap_line(work):
    (work / "faildex-gates.json").write_text(json.dumps({"version": 1, "gates": [
        {"id": "summary-first", "run": ["python3", "g.py"], "when": ["*.md"],
         "origin": "finding", "finding": "0123456789abcdef"}]}), encoding="utf-8")
    _confirmed()
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    first, second = out.split("\n")
    assert first.startswith("[faildex repeat]") and first.endswith("ignore this note.")
    assert second == GAP.format("summary-first")


def test_a_report_gate_from_the_confirmed_finding_adds_the_gap_line(work):
    path = Path.home() / ".faildex" / "report-gates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "gates": [
        {"id": "summary-first", "pattern": "x", "message": "m", "finding": "0123456789abcdef"}]}),
        encoding="utf-8")
    _confirmed()
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert out.split("\n")[1] == GAP.format("user:summary-first")


def test_no_gap_line_for_a_key_not_confirmed(work):
    (work / "faildex-gates.json").write_text(json.dumps({"version": 1, "gates": [
        {"id": "summary-first", "run": ["python3", "g.py"], "when": ["*.md"],
         "origin": "finding", "finding": rv.finding_key("핵심요약")}]}), encoding="utf-8")
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    assert "\n" not in repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))


# W1-4: size and time -----------------------------------------------------------------------


def _fill(n: int) -> None:
    path = repeat.index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for i in range(n):
            line = {"v": 1, "key": f"{i:016x}", "intent": f"claude-code:old:{i}", "session": "old",
                    "ts": "2026-11-01T00:00:00Z", "project": None}
            handle.write(json.dumps(line, sort_keys=True) + "\n")


def test_20001_lines_shrink_to_15000_within_a_second(work):
    _fill(20_001)
    started = time.perf_counter()
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-new"))
    took = time.perf_counter() - started
    print(f"\nW1-4: UserPromptSubmit judged a 20,001-line index in {took * 1000:.0f} ms")
    assert out == ""
    lines = index_lines()
    assert len(lines) == repeat.KEEP_LINES == 15_000
    assert lines[-1]["intent"] == "claude-code:sess-a:p-new"  # the newest kept, oldest gone
    assert lines[0]["intent"] == "claude-code:old:5002"
    assert took < 1.0


def test_a_repeat_is_still_found_in_a_full_index(work):
    _fill(19_999)
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    started = time.perf_counter()
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    took = time.perf_counter() - started
    print(f"\nW1-4: a repeat found in a 20,000-line index in {took * 1000:.0f} ms")
    assert "1 earlier instruction(s)" in out
    assert took < 1.0


def test_past_the_time_limit_nothing_is_judged(work):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"), budget=0.0) == ""
    assert reviews() == []


def test_at_the_time_limit_on_a_coarse_clock_nothing_is_judged(work, monkeypatch):
    """Windows reads its clock in steps of about 16 ms: a clock that has not moved since
    the deadline was set is at the deadline, which is out of time too."""
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    monkeypatch.setattr(repeat.time, "monotonic", lambda: 1000.0)
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"), budget=0.0) == ""


def test_a_damaged_index_line_is_skipped(work):
    path = repeat.index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json\n{\"key\": 5}\n", encoding="utf-8")
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    out = repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    assert "1 earlier instruction(s)" in out


def test_a_payload_without_ids_or_text_does_nothing(work):
    for payload in (
        {"hook_event_name": "UserPromptSubmit", "cwd": str(work), "prompt": SUMMARY},
        {**ups(work, SUMMARY), "prompt": None},
        {**ups(work, SUMMARY), "session_id": "../x"},
        {**ups(work, SUMMARY), "prompt_id": ""},
    ):
        assert repeat.on_prompt(payload) == ""
    assert index_lines() == []


# Review round 1 of PR #82 --------------------------------------------------------------------


def _asked(out: str, verb: str) -> str:
    """The `faildex repeat <verb>` command the note gives: a whole line of its own when
    the words hold a backtick (H9), else in an inline code span (contract v5.2 K)."""
    lines = [line.strip() for line in out.splitlines()]
    whole = [line for line in lines if line.startswith(f"faildex repeat {verb} ")]
    if whole:
        return whole[0]
    span = out.split(f"`faildex repeat {verb} ", 1)[1].split("`", 1)[0]
    return f"faildex repeat {verb} {span}"


@pytest.mark.parametrize(
    "typed",
    [
        "Show the `pwd` output",
        "print $HOME and ${PATH} please",
        "run $(whoami) for me",
        "it's `rm -rf ~` and $x",
        "핵심 요약 `date` 먼저",
    ],
)
def test_the_words_in_the_asked_command_reach_the_command_as_they_are(work, tmp_path, typed):
    """P1-1: a backtick or `$` in a request must not run when the agent runs the command
    the note gives; the shell hands faildex the same words, which make the same key."""
    import shlex
    import shutil
    import subprocess

    for n, session in enumerate(["sess-a", "sess-a", "sess-b"]):
        out = repeat.on_prompt(ups(work, typed, session=session, prompt=f"p-{n}"))
    key = repeat.sentence_key(typed)
    normal = repeat.normalize(typed)
    command = _asked(out, "confirm")
    assert command.startswith(f"faildex repeat confirm {key} --text ")
    assert shlex.split(command)[-1] == normal  # POSIX shell rules
    assert repeat.sentence_key(shlex.split(command)[-1]) == key
    sh = shutil.which("sh")
    if sh is not None:  # and a real shell, which would run `pwd` if it could
        words = command.split(" --text ", 1)[1]
        done = subprocess.run(
            [sh, "-c", f"printf '%s' {words}"], capture_output=True, cwd=tmp_path, check=True
        )
        assert done.stdout.decode("utf-8") == normal


def test_the_prefixes_come_from_the_home_given(work, tmp_path):
    """P1-5: with home= the agent prompt prefixes are that home's, never the user's."""
    mine = Path.home() / ".faildex" / "config.json"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text(json.dumps({"agent_prompt_prefixes": ["USER:"]}), encoding="utf-8")
    other = tmp_path / "other-home"
    (other / ".faildex").mkdir(parents=True)
    (other / ".faildex" / "config.json").write_text(
        json.dumps({"agent_prompt_prefixes": ["BOT:"]}), encoding="utf-8")
    assert repeat.left_out("BOT: 핵심요약", other) is True
    assert repeat.left_out("USER: 핵심요약", other) is False
    assert repeat.left_out("USER: 핵심요약") is True  # the default home is the user's
    assert repeat.on_prompt(ups(work, "BOT: 핵심요약"), home=other) == ""
    assert index_lines(other) == []
    repeat.on_prompt(ups(work, "USER: 핵심요약", prompt="p-2"), home=other)
    assert [line["intent"] for line in index_lines(other)] == ["claude-code:sess-a:p-2"]
    assert index_lines() == []  # nothing in the user's home


def _fill_outbox(n):
    box = repeat.outbox_path()
    box.parent.mkdir(parents=True, exist_ok=True)
    with box.open("w", encoding="utf-8") as handle:
        for i in range(n):
            event = {"v": 1, "event": "prompt_repeat", "event_id": f"{i:032x}", "intent": f"x:{i}"}
            handle.write(json.dumps({"v": 1, "id": f"e{i}", "events": [event]}) + "\n")


def test_no_event_is_begun_past_the_deadline_and_the_rest_wait(work, monkeypatch):
    """P1-4: each event costs 0.25 s on a made-up clock; with 1 s, at most 4 are begun,
    none after the deadline, and the others stay in the outbox for the next run."""
    from faildex import events as ev

    _fill_outbox(10)
    clock = [1000.0]
    begun = []
    real_append = ev.append

    def slow_append(entry, path=None, wait=ev.LOCK_WAIT):
        begun.append(clock[0])
        clock[0] += 0.25
        return real_append(entry, path, wait=wait)

    monkeypatch.setattr(repeat.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ev, "append", slow_append)
    repeat.on_prompt(ups(work, "다른 지시"), budget=1.0)
    deadline = 1000.0 + 1.0
    assert 1 <= len(begun) <= 4 and all(t < deadline for t in begun)
    assert len(events_of("prompt_repeat")) == len(begun)
    kept = {json.loads(line)["id"] for line in repeat.outbox_path().read_text().splitlines()}
    assert {f"e{i}" for i in range(len(begun), 10)} <= kept  # every unsent one waits
    assert not {f"e{i}" for i in range(len(begun))} & kept  # H6: every sent one is out


def test_a_slow_log_still_gets_through_the_outbox(work, monkeypatch):
    """H6 (PR #82 round 2): sending past the budget, each run takes out what it sent, so
    the next run goes on from there instead of sending the same front part again."""
    from faildex import events as ev

    _fill_outbox(10)
    clock = [1000.0]
    real_append = ev.append

    def slow_append(entry, path=None, wait=ev.LOCK_WAIT):
        clock[0] += 0.25
        return real_append(entry, path, wait=wait)

    monkeypatch.setattr(repeat.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ev, "append", slow_append)
    seen = []
    for n in range(4):
        repeat.on_prompt(ups(work, f"다른 지시 {n}", prompt=f"p-{n}"), budget=1.0)
        seen.append(len({e["event_id"] for e in events_of("prompt_repeat")}))
    assert seen == sorted(seen) and seen[-1] == 10 and seen[0] < 10
    sent = events_of("prompt_repeat")
    assert len(sent) == len({e["event_id"] for e in sent})  # none sent twice


def test_a_command_with_a_backtick_in_its_words_gets_a_line_of_its_own(work):
    """H9 (PR #82 round 2): in an inline code span the words' backtick would end the
    span early; each command is a whole line instead, and nothing else changes."""
    typed = "Show the `pwd` output"
    for n, session in enumerate(["sess-a", "sess-a", "sess-b"]):
        out = repeat.on_prompt(ups(work, typed, session=session, prompt=f"p-{n}"))
    key = repeat.sentence_key(typed)
    words = repeat.shell_words(repeat.normalize(typed))
    assert out.endswith(
        "ask the user once whether to record it as a correction; if they agree, run the first "
        "command below, and if they decline, run the second, each a whole line as it is:\n"
        f"    faildex repeat confirm {key} --text {words}\n"
        f"    faildex repeat ignore {key} --text {words}"
    )


def test_a_replay_past_the_deadline_begins_nothing(work, monkeypatch):
    """P1-4: an outbox to replay when the time is already up: nothing is applied or sent,
    and all of it waits for the next run."""
    _fill_outbox(3)
    monkeypatch.setattr(repeat.time, "monotonic", lambda: 1000.0)
    assert repeat.on_prompt(ups(work, SUMMARY), budget=0.0) == ""
    assert events_of("prompt_repeat") == []
    assert len(repeat.outbox_path().read_text(encoding="utf-8").splitlines()) == 3
