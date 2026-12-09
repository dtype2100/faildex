"""Checks on the final answer at Stop (contract v5.1 sections 4, 5, C and F; W1-5 to W1-7):
the requirement list of a long or listed instruction, and the user's report gates through a
stand-in for `faildex.reportgate` with the shape W2 gives it (load -> LoadResult with
`gates`, ReportGate.trusted, check(message, gates, permission_mode=...) -> results with
`id`, `passed`, `skipped`, `reason`, trust_hash).

Every folder here is a plain temporary folder with no git repository and no gate file,
unless a case says otherwise; every prompt and answer is invented.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from faildex import asks, gatehook

SESSION = "sess-ans"
LONG_ASK = (
    "Please do these three things for the release notes:\n"
    "- R1 add the summary section\n"
    "- R2 translate the table into Korean\n"
    "- R3 link the benchmark page\n"
)
SUMMARY_OK = "핵심요약\n- one\n- two\n- three\n" + "body " * 80
NO_SUMMARY = "Here is the report.\n" + "body " * 80


# A stand-in for faildex.reportgate (W2) ---------------------------------------------------------


@dataclass
class Gate:
    id: str
    trusted: bool = True

    @property
    def key(self):
        return f"user:{self.id}"


@dataclass
class Result:
    id: str
    passed: bool
    skipped: bool
    reason: str


@dataclass
class Loaded:
    gates: list
    error: str | None = None


class FakeReport:
    """`summary-first`: the answer must start with 핵심요약 (300 characters or more)."""

    def __init__(self, gates=None):
        self.gates = [Gate("summary-first")] if gates is None else gates
        self.calls = 0

    def load(self, home):
        return Loaded(list(self.gates))

    def check(self, message, gates, *, permission_mode=None):
        self.calls += 1
        out = []
        for gate in gates:
            if not gate.trusted:
                continue
            if permission_mode == "plan":
                out.append(Result(gate.id, True, True, "plan mode"))
            elif len(message) < 300:
                out.append(Result(gate.id, True, True, "short"))
            elif message.lstrip().startswith("핵심요약"):
                out.append(Result(gate.id, True, False, "matched"))
            else:
                out.append(Result(gate.id, False, False,
                                  "Open the report with a three-line key summary (핵심요약)."))
        return out

    def trust_hash(self, gate):
        return "ab" * 32


@pytest.fixture
def report(monkeypatch):
    fake = FakeReport()
    monkeypatch.setattr(gatehook, "report_module", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _no_report_module(monkeypatch):
    """No report gate module unless a test brings the stand-in."""
    monkeypatch.setattr(gatehook, "report_module", lambda: None)


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    return folder


def ups(cwd, text, prompt="p-1", session=SESSION):
    payload = {"session_id": session, "prompt_id": prompt, "hook_event_name": "UserPromptSubmit",
               "cwd": str(cwd), "prompt": text, "permission_mode": "default"}
    return gatehook.respond(payload)


def stop(cwd, message, prompt="p-1", session=SESSION, **extra):
    payload = {"session_id": session, "prompt_id": prompt, "hook_event_name": "Stop",
               "cwd": str(cwd), "last_assistant_message": message, "permission_mode": "default",
               "transcript_path": "/dev/null", **extra}
    out = gatehook.respond(payload)
    return json.loads(out) if out else None


def events(name=None):
    path = Path.home() / ".faildex" / "events.jsonl"
    if not path.exists():
        return []
    found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    found.sort(key=lambda e: (e.get("stop_seq", 0), e.get("event_seq", 0)))
    return [e for e in found if name is None or e["event"] == name]


def stop_events():
    return [(e["event"], e["stop_seq"], e["event_seq"]) for e in events() if "stop_seq" in e]


def write_list(items, prompt="p-1", session=SESSION):
    path = asks.list_path(session, prompt)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return path


def item(n, status="done", note=None, text=None):
    found = {"id": f"R{n}", "text": text or f"requirement {n}", "status": status}
    if note is not None:
        found["note"] = note
    return found


# W1-5: which instructions get a list, and what they are told -----------------------------------


@pytest.mark.parametrize(
    ("text", "target"),
    [
        (LONG_ASK, True),
        ("x" * 199, False),
        ("y" * 200, True),
        ("1. first\n2. second", True),
        ("① 첫째\n② 둘째", True),
        ("* a\n• b", True),
        ("- only one item", False),
        ("--- not a list\n---", False),
        ("<command-name>" + "z" * 300, False),
        ("/compact " + "z" * 300, False),
    ],
)
def test_which_instructions_get_a_list(text, target):
    assert asks.is_target(text) is target


def test_faildex_asks_0_turns_it_off(monkeypatch):
    monkeypatch.setenv("FAILDEX_ASKS", "0")
    assert asks.is_target(LONG_ASK) is False


def test_a_listed_instruction_is_told_where_to_write_word_for_word(work):
    out = ups(work, LONG_ASK)
    path = asks.list_path(SESSION, "p-1")
    assert out == (
        "[faildex asks] This instruction has several requirements. Before you finish, write "
        f"them to {path} as JSON: "
        '{"items":[{"id":"R1","text":"<one line, at most 120 characters>",'
        '"status":"todo|done|narrowed|dropped",'
        '"note":"<why, if narrowed or dropped; at most 200 characters>"}]}. Update the '
        "statuses before your final "
        "answer. If you narrowed or dropped any item, name its id and say so in your final answer. "
        'Write each one on its own line, like "R2: dropped - <why>".'
    )
    assert path.parent.is_dir() and not path.exists()  # faildex never writes the list


def test_a_short_instruction_is_told_nothing_and_keeps_no_state(work):
    assert ups(work, "fix the typo") == ""
    assert not gatehook.state_path(SESSION).exists()
    assert stop(work, NO_SUMMARY) is None


def test_the_hook_run_twice_asks_once(work):
    assert ups(work, LONG_ASK).startswith("[faildex asks]")
    assert ups(work, LONG_ASK) == ""


def test_ids_that_could_leave_the_folder_get_no_list(work):
    assert ups(work, LONG_ASK, prompt="p.1") == ""
    assert "[faildex asks]" not in ups(work, LONG_ASK, session="a" * 81)


def test_the_state_keeps_no_words(work):
    ups(work, LONG_ASK)
    raw = gatehook.state_path(SESSION).read_text(encoding="utf-8")
    assert "release notes" not in raw and "translate" not in raw
    assert json.loads(raw)["asks"] is True and json.loads(raw)["root"] is None


# W1-5: the Stop checks -----------------------------------------------------------------------


def _blocked(out, reason):
    assert out is not None and out["decision"] == "block", out
    assert f"requirement list ({reason})" in out["reason"]
    return out["reason"]


def test_no_list_blocks_as_missing(work):
    ups(work, LONG_ASK)
    _blocked(stop(work, "done"), "asks_missing")
    (event,) = events("asks_blocked")
    assert (event["reason"], event["items"], event["attempt"]) == ("asks_missing", [], 1)
    assert event["intent"] == f"claude-code:{SESSION}:p-1"
    assert (event["stop_seq"], event["event_seq"]) == (1, 1)


@pytest.mark.parametrize("content", ["{broken", json.dumps({"items": []}), json.dumps({"x": 1}), "[]"])
def test_a_broken_or_empty_list_blocks_as_missing(work, content):
    ups(work, LONG_ASK)
    path = asks.list_path(SESSION, "p-1")
    path.write_text(content, encoding="utf-8")
    _blocked(stop(work, "done"), "asks_missing")


@pytest.mark.parametrize(
    ("items", "named"),
    [
        ([{"id": "A1", "text": "t", "status": "done"}], "#1"),
        ([item(1), item(1)], "#2"),
        ([item(1, status="maybe")], "R1"),
        ([item(1, text="two\nlines")], "R1"),
        ([item(1, text="x" * 121)], "R1"),
        ([item(1, status="dropped")], "R1"),  # no note
        ([item(1, status="narrowed", note="  ")], "R1"),
        ([item(n) for n in range(1, 52)], "more than 50 items"),
        (["R1"], "#1"),
    ],
)
def test_a_list_out_of_format_blocks_as_invalid(work, items, named):
    ups(work, LONG_ASK)
    write_list(items)
    text = _blocked(stop(work, "done"), "asks_invalid")
    assert named in text


def test_a_todo_item_blocks_as_open(work):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "todo"), item(3, "todo")])
    text = _blocked(stop(work, "done"), "asks_open")
    assert "still todo: R2, R3" in text
    assert "requirement 2" not in text  # ids only, never an item's words
    (event,) = events("asks_blocked")
    assert (event["reason"], event["items"]) == ("asks_open", ["R2", "R3"])


def test_a_dropped_item_the_answer_does_not_own_up_to_blocks_as_silent(work):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "dropped", note="out of scope"), item(3)])
    text = _blocked(stop(work, "All three are done. R2 too."), "asks_silent")
    assert "R2" in text
    (event,) = events("asks_blocked")
    assert (event["reason"], event["items"]) == ("asks_silent", ["R2"])


@pytest.mark.parametrize(
    "answer",
    ["R1, R3 done.\nR2 dropped: out of scope.", "R2를 뺌 (범위 밖)", "- R2: narrowed to the table only"],
)
def test_owning_up_on_one_line_passes(work, answer):
    ups(work, LONG_ASK)
    status = "narrowed" if "narrowed" in answer else "dropped"
    write_list([item(1), item(2, status, note="out of scope"), item(3)])
    assert stop(work, answer) is None
    assert events("asks_blocked") == []


def test_the_id_and_the_word_on_different_lines_do_not_count(work):
    ups(work, LONG_ASK)
    write_list([item(1), item(12, "dropped", note="n")])
    _blocked(stop(work, "R12 is not here.\nSomething was dropped."), "asks_silent")
    assert not asks.owned_up("R1", "R12 dropped")  # R1 is not R12


def test_an_item_gone_since_the_first_stop_blocks_as_removed(work):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "todo"), item(3)])
    _blocked(stop(work, "first"), "asks_open")
    write_list([item(1), item(3)])
    text = _blocked(stop(work, "second"), "asks_removed")
    assert "R2" in text


def test_blocked_then_passing_is_caught(work):
    ups(work, LONG_ASK)
    _blocked(stop(work, "done"), "asks_missing")
    write_list([item(1), item(2), item(3)])
    assert stop(work, "all done") is None
    assert stop_events() == [("asks_blocked", 1, 1), ("asks_caught", 2, 1)]
    (caught,) = events("asks_caught")
    assert caught["runs_to_pass"] == 2 and caught["intent"] == f"claude-code:{SESSION}:p-1"


def test_a_missing_list_blocks_once_then_goes(work):
    ups(work, LONG_ASK)
    _blocked(stop(work, "attempt 1"), "asks_missing")
    out = stop(work, "attempt 2")
    assert out == {"systemMessage": "faildex: the requirement list still fails; left as escaped (missing)."}
    assert [e[0] for e in stop_events()] == ["asks_blocked", "asks_escaped"]
    assert events("asks_escaped")[0]["reason"] == "missing"


def test_after_three_blocks_the_answer_goes_as_escaped(work):
    ups(work, LONG_ASK)
    write_list([item(1, "todo")])
    for n in range(1, 4):
        _blocked(stop(work, f"attempt {n}"), "asks_open")
    out = stop(work, "attempt 4")
    assert out == {"systemMessage": "faildex: the requirement list still fails; left as escaped (cap)."}
    assert [e[0] for e in stop_events()] == ["asks_blocked"] * 4 + ["asks_escaped"]
    blocked = events("asks_blocked")
    assert [e["blocked"] for e in blocked] == [True, True, True, False]
    assert [e["attempt"] for e in blocked] == [1, 2, 3, 4]
    assert events("asks_escaped")[0]["reason"] == "cap"
    assert stop(work, "attempt 5") is not None  # still past the cap: let go again, not blocked
    assert "decision" not in stop(work, "attempt 6")


def test_nothing_changed_since_the_block_lets_it_go(work):
    ups(work, LONG_ASK)
    write_list([item(1, "todo")])
    _blocked(stop(work, "same answer"), "asks_open")
    out = stop(work, "same answer")
    assert out == {"systemMessage": "faildex: the requirement list still fails; left as escaped (unchanged)."}
    assert events("asks_escaped")[0]["reason"] == "unchanged"


def test_ids_and_words_on_one_line(work):
    assert asks.owned_up("R2", "R2: skipped - not needed")
    assert asks.owned_up("R2", "R2는 범위 밖이라 제외했습니다")
    assert asks.owned_up("R2", "- R2 생략")
    assert not asks.owned_up("R2", "R20: dropped")
    assert not asks.owned_up("R2", "R2: done")


@pytest.mark.parametrize(
    ("line", "owned"),
    [
        # C7: a Korean particle right after the id still names the id
        ("R2는 범위 밖이라 제외했습니다", True),
        ("R2를 뺐습니다", True),
        ("R2도 생략했습니다", True),
        ("R2만 줄였습니다", True),
        ("R2의 범위를 축소했습니다", True),
        ("R2(표)는 빼고 진행했습니다", True),
        ("요구 R2: 생략", True),
        ("R2·R3 모두 제외", True),
        ("（R2）는 생략", True),
        # another id, or an id inside a word, does not
        ("R20은 생략했습니다", False),
        ("R12는 제외했습니다", False),
        ("BR2는 제외했습니다", False),
        ("R2a는 제외했습니다", False),
        ("R2_는 제외했습니다", True),  # `_` is not a letter or digit of an id
        # the id without a word of OWNED, or the word on another line
        ("R2는 끝냈습니다", False),
        ("R2는\n생략했습니다", False),
    ],
)
def test_an_id_with_a_korean_particle(line, owned):
    assert asks.owned_up("R2", line) is owned


def test_a_note_over_200_characters_is_out_of_format(work):
    ups(work, LONG_ASK)
    write_list([item(1, "dropped", note="n" * 201)])
    _blocked(stop(work, "R1 dropped"), "asks_invalid")


def test_plan_mode_asks_for_no_list(work):
    payload = {"session_id": SESSION, "prompt_id": "p-1", "hook_event_name": "UserPromptSubmit",
               "cwd": str(work), "prompt": LONG_ASK, "permission_mode": "plan"}
    assert gatehook.respond(payload) == ""
    assert not gatehook.state_path(SESSION).exists()


def test_the_hook_run_twice_starts_the_instruction_once(work):
    ups(work, LONG_ASK)
    _blocked(stop(work, "first"), "asks_missing")
    assert ups(work, LONG_ASK) == ""  # the same prompt id again: nothing restarts
    state = json.loads(gatehook.state_path(SESSION).read_text(encoding="utf-8"))
    assert state["blocks"] == 1 and state["stop_seq"] == 1


def test_a_short_question_and_plan_mode_are_not_blocked(work):
    ups(work, LONG_ASK)
    assert stop(work, "Which of the three should go first?") is None
    assert stop(work, "I looked at all three.\nWhich should go first?\n\n") is None
    assert stop(work, "x" * 400, permission_mode="plan") is None
    assert events() == []
    long_question = "x" * 1001 + "\nWhich first?"
    assert stop(work, long_question) is not None  # over 1,000 characters: not a question


def test_the_answer_from_the_transcript_when_the_payload_has_none(work, tmp_path):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "dropped", note="n")])
    log = tmp_path / "t.jsonl"
    lines = [
        {"type": "user", "message": {"content": "go"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "R2 dropped: n"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x"}]}},
    ]
    log.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    payload = {"session_id": SESSION, "prompt_id": "p-1", "hook_event_name": "Stop", "cwd": str(work),
               "transcript_path": str(log)}
    assert gatehook.respond(payload) == ""


def test_old_lists_are_swept(work):
    import os
    import time

    old = write_list([item(1)], prompt="p-old", session="sess-old")
    stamp = time.time() - 8 * 86400
    os.utime(old, (stamp, stamp))
    fresh = write_list([item(1)], prompt="p-new", session="sess-new")
    ups(work, "anything")
    assert not old.exists() and not old.parent.exists()
    assert fresh.exists()


# W1-6: report gates through the stand-in --------------------------------------------------


def test_a_failing_report_gate_blocks_and_records_a_user_gate(work, report):
    assert ups(work, "write the report") == ""
    out = stop(work, NO_SUMMARY)
    assert out["decision"] == "block"
    assert out["reason"] == (
        "[faildex gate 1/3] 1 gate(s) need attention. Fix the cause, then finish again. If you "
        "need the user's answer first, ask and stop.\n\n"
        "- report gate `summary-first` failed: Open the report with a three-line key summary (핵심요약)."
    )
    (event,) = events("gate_failed")
    assert event["gate"] == "user:summary-first" and event["project"] is None
    assert event["origin"] == "user" and event["sig_kind"] == "report"
    assert event["sig"] == "summary-first"  # the gate's id (contract v5.2 N)
    assert event["trust_sha256"] == "ab" * 32 and event["blocked"] is True
    assert event["state_commit"] is None and event["tree"] is None and event["ref"] is None
    assert "body" not in json.dumps(event)  # never the answer's words


def test_fixed_then_caught(work, report):
    ups(work, "write the report")
    stop(work, NO_SUMMARY)
    assert stop(work, SUMMARY_OK) is None
    assert stop_events() == [("gate_failed", 1, 1), ("gate_caught", 2, 1)]
    (caught,) = events("gate_caught")
    assert caught["gate"] == "user:summary-first" and caught["runs_to_pass"] == 2
    assert caught["project"] is None and caught["fixed_paths"] == []


def test_the_same_answer_again_is_let_go(work, report):
    ups(work, "write the report")
    stop(work, NO_SUMMARY)
    out = stop(work, NO_SUMMARY)
    assert out == {"systemMessage": "faildex: report gate `user:summary-first` still fails; left as escaped (unchanged)."}
    assert [e[0] for e in stop_events()] == ["gate_failed", "gate_escaped"]
    assert events("gate_escaped")[0]["reason"] == "unchanged"


def test_an_untrusted_report_gate_does_not_run(work, report):
    report.gates = [Gate("summary-first", trusted=False)]
    assert ups(work, "write the report") == ""
    assert not gatehook.state_path(SESSION).exists()
    assert stop(work, NO_SUMMARY) is None
    assert report.calls == 0


def test_a_skipped_report_gate_blocks_nothing(work, report):
    ups(work, "write the report")
    assert stop(work, "short") is None
    assert events() == []


def test_report_and_list_failing_together_block_once(work, report):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "todo"), item(3)])
    out = stop(work, NO_SUMMARY)
    lines = out["reason"].split("\n")
    assert lines[0].startswith("[faildex gate 1/3] 2 gate(s) need attention.")
    assert lines[2].startswith("- report gate `summary-first` failed:")
    assert lines[3].startswith("- requirement list (asks_open): still todo: R2.")
    assert [e[0] for e in stop_events()] == ["gate_failed", "asks_blocked"]
    # the answer is fixed, the list is not: the report gate is caught, the list blocks again
    out = stop(work, SUMMARY_OK)
    assert out["reason"].startswith("[faildex gate 2/3] 1 gate(s)")
    assert [e[0] for e in stop_events()][2:] == ["gate_caught", "asks_blocked"]


def test_a_kind_let_go_is_told_at_the_end_of_the_block(work, report):
    ups(work, LONG_ASK)
    write_list([item(1, "todo")])
    stop(work, NO_SUMMARY)  # both fail: block 1
    out = stop(work, NO_SUMMARY.replace("Here", "Now"))  # list unchanged? no: answer changed
    assert out["decision"] == "block"
    # the answer stays the same: the report gate is let go, the list (changed file) blocks
    write_list([item(1, "todo", text="other words")])
    out = stop(work, NO_SUMMARY.replace("Here", "Now"))
    assert out["decision"] == "block"
    assert out["reason"].endswith(
        "faildex: report gate `user:summary-first` still fails; left as escaped (unchanged).")
    assert "(asks_open)" in out["reason"]


def test_the_cap_counts_every_kind_together(work, report):
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "todo")])
    stop(work, NO_SUMMARY)  # both: block 1
    write_list([item(1), item(2)])
    stop(work, NO_SUMMARY + "a")  # report only: block 2
    stop(work, NO_SUMMARY + "b")  # block 3
    out = stop(work, NO_SUMMARY + "c")
    assert "decision" not in out and "left as escaped (cap)" in out["systemMessage"]


# W1-7: outside a repository, through the command line ----------------------------------------


def test_outside_a_repository_all_three_work_through_the_cli(work, report, monkeypatch, capsys):
    from gatekit import hook

    monkeypatch.chdir(work)
    monkeypatch.setenv("FAILDEX_REPEAT_NOTE", "note")  # off by default (intent-v3 F3)

    def ups_cli(prompt_id, text):
        data = {"session_id": SESSION, "prompt_id": prompt_id, "hook_event_name": "UserPromptSubmit",
                "cwd": str(work), "prompt": text}
        return hook(monkeypatch, capsys, data)

    def stop_cli(prompt_id, message):
        data = {"session_id": SESSION, "prompt_id": prompt_id, "hook_event_name": "Stop",
                "cwd": str(work), "last_assistant_message": message, "transcript_path": "/dev/null"}
        return hook(monkeypatch, capsys, data)

    ask = "핵심 요약.\n- R1 first\n- R2 second"
    code, out = ups_cli("p-1", ask)
    assert out.startswith("[faildex asks]")
    code, out = ups_cli("p-2", "핵심요약\n* R1 first\n* R2 second")
    assert code == 0
    first, second = out.rstrip("\n").split("\n\n")
    assert first.startswith("[faildex repeat] The user has sent this same request in 1 earlier")
    assert second.startswith("[faildex asks] This instruction has several requirements.")
    code, out = stop_cli("p-2", NO_SUMMARY)
    reason = json.loads(out)["reason"]
    assert "report gate `summary-first`" in reason and "(asks_missing)" in reason
    names = [e["event"] for e in events()]
    assert names.count("prompt_repeat") == 1 and "asks_blocked" in names and "gate_failed" in names
    # the project gate path stayed quiet: no gate-state of a project, no git call needed
    state = json.loads(gatehook.state_path(SESSION).read_text(encoding="utf-8"))
    assert state["root"] is None and state["project"] is None and state["trusted"] == {}


# Review round 1 of PR #82 --------------------------------------------------------------------


def test_a_missing_list_blocks_once_in_the_instruction_whatever_else_fails(work, report):
    """P1-2: blocked for the missing list with a report gate, let go at the next Stop
    while the report gate still blocks, then never blocked for it again."""
    ups(work, LONG_ASK)
    first = stop(work, NO_SUMMARY)
    assert "asks_missing" in first["reason"] and "summary-first" in first["reason"]
    second = stop(work, NO_SUMMARY + " v2")  # the report gate still fails
    assert second["decision"] == "block" and "asks_missing" not in second["reason"]
    third = stop(work, NO_SUMMARY + " v3")  # still fails, the list still missing
    assert third["decision"] == "block" and "asks_missing" not in third["reason"]
    fourth = stop(work, SUMMARY_OK)
    assert fourth is None or "decision" not in fourth
    assert len(events("asks_blocked")) == 1
    assert [e["reason"] for e in events("asks_escaped")] == ["missing"]


@pytest.mark.parametrize("stops", [3, 5])
def test_a_missing_list_is_let_go_once_and_then_says_nothing(work, stops):
    ups(work, LONG_ASK)
    _blocked(stop(work, "attempt 1"), "asks_missing")
    assert stop(work, "attempt 2")["systemMessage"].endswith("escaped (missing).")
    for n in range(3, stops + 1):
        assert stop(work, f"attempt {n}") is None
    assert [e[0] for e in stop_events()] == ["asks_blocked", "asks_escaped"]


def test_a_list_gone_after_it_passed_is_removed_not_missing(work):
    """H3 and H5 (PR #82 round 2): a list caught and then deleted removed its ids: it
    blocks as asks_removed, and the caught list is never let go as missing."""
    ups(work, LONG_ASK)
    _blocked(stop(work, "attempt 1"), "asks_missing")
    path = write_list([item(1), item(2), item(3)])
    assert stop(work, "attempt 2") is None  # caught
    path.unlink()
    text = _blocked(stop(work, "attempt 3"), "asks_removed")
    assert "R1, R2, R3" in text
    assert [e["reason"] for e in events("asks_blocked")] == ["asks_missing", "asks_removed"]
    assert events("asks_escaped") == []


def test_an_item_of_a_first_list_out_of_format_may_not_be_dropped(work):
    """P1-3: the first list is out of format (R2's text is too long); its ids still
    count, so dropping R2 instead of fixing it is asks_removed."""
    ups(work, LONG_ASK)
    write_list([item(1), item(2, "todo", text="t" * 121), item(3)])
    _blocked(stop(work, "first"), "asks_invalid")
    write_list([item(1), item(3)])
    text = _blocked(stop(work, "second"), "asks_removed")
    assert "R2" in text


def test_the_first_ids_skip_ids_out_of_format(tmp_path):
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"items": [
        {"id": "R1"}, {"id": "X9"}, {"id": "R1"}, "junk", {"id": "R12", "status": "?"}]}),
        encoding="utf-8")
    assert asks.first_ids(path) == ["R1", "R12"]
    path.write_text(json.dumps({"items": [{"id": "bad"}]}), encoding="utf-8")
    assert asks.first_ids(path) is None


def test_a_list_nested_too_deep_reads_as_missing(work):
    ups(work, LONG_ASK)
    path = asks.list_path(SESSION, "p-1")
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    assert asks.read_items(path) is None
    _blocked(stop(work, "done"), "asks_missing")


def _in_repo(root, event, message=None, mode="default", prompt="p-1"):
    data = {"session_id": SESSION, "prompt_id": prompt, "hook_event_name": event,
            "cwd": str(root), "permission_mode": mode, "transcript_path": "/dev/null"}
    if event == "UserPromptSubmit":
        data["prompt"] = LONG_ASK
    else:
        data["last_assistant_message"] = message
    out = gatehook.respond(data)
    return json.loads(out) if out and event == "Stop" else out


def test_project_gates_report_gates_and_the_list_share_one_cap(tmp_path, report, monkeypatch):
    """Review round 1 of PR #82 (P2): all three in one repository, failing together: one
    block text, three blocks in all, then each kind let go at the cap."""
    from gatekit import readme_repo

    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    assert _in_repo(root, "UserPromptSubmit").startswith("[faildex asks]")
    write_list([item(1, "todo")])
    for n in range(1, 4):
        (root / "README.md").write_text(f"BAD {n}\n", encoding="utf-8")
        out = _in_repo(root, "Stop", NO_SUMMARY + f" try {n}")
        assert out["decision"] == "block", n
        assert all(word in out["reason"] for word in ("readme", "summary-first", "asks_open"))
        assert out["reason"].startswith(f"[faildex gate {n}/3]")
    (root / "README.md").write_text("BAD 4\n", encoding="utf-8")
    out = _in_repo(root, "Stop", NO_SUMMARY + " try 4")
    assert out is None or "decision" not in out
    kinds = [e["event"] for e in events() if e["event"].endswith("_escaped")]
    assert sorted(kinds) == ["asks_escaped", "gate_escaped", "gate_escaped"]


@pytest.mark.parametrize("mode", ["plan", "question"])
def test_plan_mode_and_a_question_spare_the_answer_checks_only(tmp_path, report, monkeypatch, mode):
    from gatekit import readme_repo

    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    _in_repo(root, "UserPromptSubmit")
    write_list([item(1, "todo")])
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    if mode == "plan":
        out = _in_repo(root, "Stop", NO_SUMMARY, mode="plan")
    else:
        out = _in_repo(root, "Stop", "Which of the two names do you want?")
    assert out["decision"] == "block" and "readme" in out["reason"]
    assert "summary-first" not in out["reason"] and "asks_" not in out["reason"]


# Review round 2 of PR #82 --------------------------------------------------------------------


def test_a_report_gate_let_go_stays_let_go_while_the_list_blocks(work, report):
    """H2: the report gate is let go as unchanged once; while the list goes on blocking
    and the answer stays the same, it is neither let go again nor blocked again."""
    ups(work, LONG_ASK)
    write_list([item(1, "todo")])
    assert stop(work, NO_SUMMARY)["decision"] == "block"  # both: block 1
    write_list([item(1, "todo", text="other words")])
    out = stop(work, NO_SUMMARY)  # the same answer, another list: block 2 for the list
    assert out["reason"].endswith("left as escaped (unchanged).")
    write_list([item(1, "todo", text="third words")])
    out = stop(work, NO_SUMMARY)  # block 3 for the list; the report gate says nothing
    assert "summary-first" not in out["reason"]
    write_list([item(1)])
    assert stop(work, NO_SUMMARY) is None  # the list is caught; the report gate silent
    assert [e["reason"] for e in events("gate_escaped")] == ["unchanged"]
    assert len(events("gate_failed")) == 1  # never blocked again: it stays escaped
    assert [e[0] for e in stop_events()][-1] == "asks_caught"


def test_after_the_cap_the_reason_stays_cap(work, report):
    """H2: let go at the cap, the same answer and list at the next Stop write no
    `unchanged` escape over it."""
    ups(work, LONG_ASK)
    for n in range(3):
        write_list([item(1, "todo", text=f"words {n}")])
        assert stop(work, NO_SUMMARY + f" {n}")["decision"] == "block"
    out = stop(work, NO_SUMMARY + " cap")
    assert "decision" not in out and "left as escaped (cap)" in out["systemMessage"]
    assert stop(work, NO_SUMMARY + " cap") is None
    assert [e["reason"] for e in events("gate_escaped")] == ["cap"]
    assert [e["reason"] for e in events("asks_escaped")] == ["cap"]


def test_a_list_deleted_after_its_ids_were_seen_is_removed(work):
    """H5: contract F; the missing-once rule is for a session that never wrote a list."""
    ups(work, LONG_ASK)
    path = write_list([item(1, "todo"), item(2)])
    _blocked(stop(work, "first"), "asks_open")
    path.unlink()
    text = _blocked(stop(work, "second"), "asks_removed")
    assert "R1, R2" in text
    _blocked(stop(work, "third"), "asks_removed")  # not let go as missing
    assert [e["reason"] for e in events("asks_blocked")] == ["asks_open", "asks_removed", "asks_removed"]
    assert events("asks_escaped") == []


@pytest.mark.parametrize("mode", ["plan", "question"])
def test_an_exempt_answer_closes_what_was_blocked(work, report, mode):
    """H4: blocked, then the instruction ends on an answer the checks do not block (plan
    mode, a question): each check still waiting is closed as escaped (exempt), once."""
    ups(work, LONG_ASK)
    write_list([item(1, "todo")])
    assert stop(work, NO_SUMMARY)["decision"] == "block"
    if mode == "plan":
        out = stop(work, NO_SUMMARY, permission_mode="plan")
    else:
        out = stop(work, "Should I also do R1?")
    assert "decision" not in out
    assert out["systemMessage"].splitlines() == [
        "faildex: report gate `user:summary-first` blocked earlier; left as escaped (exempt).",
        "faildex: the requirement list blocked earlier; left as escaped (exempt).",
    ]
    (gate,) = events("gate_escaped")
    assert (gate["gate"], gate["reason"], gate["trust_sha256"]) == ("user:summary-first", "exempt", "ab" * 32)
    (listed,) = events("asks_escaped")
    assert (listed["reason"], listed["items"], listed["attempt"]) == ("exempt", ["R1"], 1)
    assert stop(work, "And the other one?") is None  # nothing left waiting: nothing more
    assert len(events("gate_escaped")) == len(events("asks_escaped")) == 1


def test_an_exempt_answer_leaves_a_caught_check_alone(work, report):
    ups(work, LONG_ASK)
    write_list([item(1)])
    assert stop(work, NO_SUMMARY)["decision"] == "block"  # the report gate only
    assert stop(work, SUMMARY_OK) is None  # caught
    assert stop(work, "Anything else?") is None
    assert events("gate_escaped") == [] and events("asks_escaped") == []


def test_event_items_hold_ids_only(work):
    """H8: asks_invalid names an item by place (#2) in the block text; its event keeps
    the ids only, as eventlog keeps `items` of ids only."""
    from faildex import eventlog

    ups(work, LONG_ASK)
    write_list([item(1, "todo", text="t" * 121), {"id": "bad", "text": "x", "status": "todo"}])
    text = _blocked(stop(work, "first"), "asks_invalid")
    assert "R1, #2" in text
    (event,) = events("asks_blocked")
    assert event["items"] == ["R1"]
    (loaded,) = [e for e in eventlog.read_events(Path.home() / ".faildex" / "events.jsonl")
                 if e["event"] == "asks_blocked"]  # fmt: skip
    assert loaded["items"] == ["R1"]


def test_the_too_many_line_stays_out_of_the_event(work):
    ups(work, LONG_ASK)
    write_list([item(n) for n in range(1, 61)])
    text = _blocked(stop(work, "first"), "asks_invalid")
    assert "more than 50 items" in text
    (event,) = events("asks_blocked")
    assert event["items"] == []


def test_the_first_ids_stop_at_the_most_a_list_may_hold(tmp_path):
    """H8: a first list of 60 ids keeps 50; cutting it to 50 items is not removing."""
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"items": [item(n) for n in range(1, 61)]}), encoding="utf-8")
    assert asks.first_ids(path) == [f"R{n}" for n in range(1, asks.MAX_ITEMS + 1)]


def test_a_transcript_line_nested_too_deep_is_skipped(tmp_path):
    """H7: such a line is no record; the answer before it is still found."""
    path = tmp_path / "t.jsonl"
    record = {"type": "assistant", "message": {"content": [{"type": "text", "text": "the answer"}]}}
    path.write_text(json.dumps(record) + "\n" + "[" * 100_000 + "]" * 100_000 + "\n", encoding="utf-8")
    assert gatehook.last_message({"transcript_path": str(path)}) == "the answer"
