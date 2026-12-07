"""The repeat-v2 events (contract v5.2, N): report gate events (`user:<id>`, no project),
the requirement-list events projected as the built-in gate `builtin:asks`, `prompt_repeat`,
and how `ingest`, `report --repeats` and `intent show` read them. Invented data only."""

import json
import random
from pathlib import Path

from eventfix import (
    caught,
    escaped,
    event,
    failed,
    intent,
    review,
    session_fields,
    write,
)

from faildex.cli import main
from faildex.eventlog import clean, read_events
from faildex.projection import project_events

T = "2026-12-07T09:{:02d}:{:02d}Z"
REPORT = "user:summary-first"


def ts(minute: int, second: int = 0) -> str:
    return T.format(minute, second)


def report_failed(eid, when, prompt_id, stop_seq, attempt, blocked=True, event_seq=1):
    return event(
        "gate_failed",
        eid,
        when,
        **session_fields(prompt_id),
        project=None,
        gate=REPORT,
        trust_sha256="a" * 64,
        stop_seq=stop_seq,
        event_seq=event_seq,
        origin="user",
        finding=None,
        exit_code=None,
        sig="summary-first",
        sig_kind="report",
        attempt=attempt,
        blocked=blocked,
        state_commit=None,
        tree=None,
        ref=None,
    )


def report_caught(eid, when, prompt_id, stop_seq, runs_to_pass, event_seq=1):
    return event(
        "gate_caught",
        eid,
        when,
        **session_fields(prompt_id),
        project=None,
        gate=REPORT,
        trust_sha256="a" * 64,
        stop_seq=stop_seq,
        event_seq=event_seq,
        runs_to_pass=runs_to_pass,
        fixed_paths=[],
    )


def report_escaped(eid, when, prompt_id, stop_seq, reason, event_seq=1):
    """As gatehook writes it: the trust hash of the definition that blocked (K6)."""
    return event(
        "gate_escaped",
        eid,
        when,
        **session_fields(prompt_id),
        project=None,
        gate=REPORT,
        trust_sha256="a" * 64,
        stop_seq=stop_seq,
        event_seq=event_seq,
        reason=reason,
    )


def asks(name, eid, when, prompt_id, stop_seq, event_seq=1, **fields):
    return event(
        name,
        eid,
        when,
        **session_fields(prompt_id),
        stop_seq=stop_seq,
        event_seq=event_seq,
        **fields,
    )


def repeat(eid, when, prompt_id, key, seen, sessions):
    return event(
        "prompt_repeat",
        eid,
        when,
        intent=intent(prompt_id),
        key=key,
        seen=seen,
        sessions=sessions,
    )


def report_trusted(eid, when, finding=None):
    return event(
        "gate_trusted",
        eid,
        when,
        project=None,
        gate=REPORT,
        trust_sha256="a" * 64,
        origin="user",
        finding=finding,
        replay=None,
        replayed=0,
        missing=0,
        adoption_id=None,
    )


KEY = "1111222233334444"
FINDING = "0123456789abcdef"


def _events():
    return [
        # q1: the report gate blocks once, the next answer passes
        report_failed(101, ts(1), "q1", 1, 1),
        report_caught(102, ts(2), "q1", 2, 2),
        # q2: the report gate blocks, then asks blocks in the same Stop, both escape later
        report_failed(103, ts(3), "q2", 1, 1, event_seq=1),
        asks(
            "asks_blocked",
            104,
            ts(3),
            "q2",
            1,
            event_seq=2,
            reason="asks_open",
            items=["R2", "R3"],
            attempt=1,
            blocked=True,
        ),
        report_escaped(105, ts(4), "q2", 2, "unchanged", event_seq=1),
        asks("asks_escaped", 106, ts(4), "q2", 2, event_seq=2, reason="unchanged", items=["R2"]),
        # q3: asks blocks for a missing list once, then lets it go
        asks(
            "asks_blocked",
            107,
            ts(5),
            "q3",
            1,
            reason="asks_missing",
            items=[],
            attempt=1,
            blocked=True,
        ),
        asks("asks_escaped", 108, ts(6), "q3", 2, reason="missing", items=[]),
        # q4: asks blocks a silent drop, then the answer names it
        asks(
            "asks_blocked",
            109,
            ts(7),
            "q4",
            1,
            reason="asks_silent",
            items=["R1"],
            attempt=1,
            blocked=True,
        ),
        asks("asks_caught", 110, ts(8), "q4", 2, items=["R1"], runs_to_pass=2),
        # q6: only a repeated request: no node
        repeat(111, ts(9), "q6", KEY, 2, 2),
        report_trusted(112, ts(0), finding=FINDING),
        # a project gate failing alongside, as before
        failed(113, ts(10), "q1", 1, 1, event_seq=2),
        caught(114, ts(11), "q1", 2, 2, event_seq=2),
        review(
            115,
            ts(12),
            "q5",
            "human",
            "user",
            [(FINDING, "핵심요약", "correction")],
            recorded_by="faildex:repeat-confirm",
        ),
    ]


# eventlog ---------------------------------------------------------------------------------


def test_report_gate_events_have_no_project():
    line = clean(report_failed(1, ts(1), "q1", 1, 1))
    assert line["gate"] == REPORT and line["project"] is None
    assert line["origin"] == "user" and line["sig_kind"] == "report"
    no_key = report_failed(1, ts(1), "q1", 1, 1)
    del no_key["project"]
    assert clean(no_key)["project"] is None
    # a project gate still needs its project, and a report gate never has one
    assert clean({**failed(2, ts(1), "q1", 1, 1), "project": None}) is None
    assert (
        clean({**report_failed(1, ts(1), "q1", 1, 1), "project": "a1b2c3d4e5f6"})["project"] is None
    )
    assert clean({**report_failed(1, ts(1), "q1", 1, 1), "gate": "user:Bad Name"}) is None
    assert clean(report_trusted(3, ts(1)))["origin"] == "user"


def test_asks_and_repeat_events_are_read():
    blocked = clean(_events()[3])
    assert blocked["reason"] == "asks_open" and blocked["items"] == ["R2", "R3"]
    assert clean({**_events()[3], "reason": "asks_other"}) is None
    no_attempt = dict(_events()[3])
    del no_attempt["attempt"]
    assert clean(no_attempt) is None  # attempt is required on asks_blocked only
    assert clean(_events()[6])["items"] == []  # an empty list of ids is a list
    assert "project" not in clean(_events()[3])  # no gate fields on asks events
    assert "items" not in clean({**_events()[3], "items": ["R2", "x"]})
    assert clean(_events()[7])["reason"] == "missing"
    seen = clean(_events()[10])
    assert (seen["key"], seen["seen"], seen["sessions"]) == (KEY, 2, 2)
    assert clean({**_events()[10], "key": "not-a-key"}) is None


def test_exempt_closes_a_report_gate_and_the_asks_check_as_escaped(tmp_path):
    """Contract N (#82 H4): a question or plan mode that ends the instruction closes what is
    still pending with reason exempt; the graph counts it as escaped. A project gate does
    not take exempt."""
    lines = [
        report_failed(1, ts(1), "q7", 1, 1),
        report_escaped(2, ts(2), "q7", 2, "exempt"),
        asks(
            "asks_blocked",
            3,
            ts(1),
            "q8",
            1,
            reason="asks_open",
            items=["R1"],
            attempt=1,
            blocked=True,
        ),
        # as #82 writes them (K6): with the intent and the attempt the list was blocked at
        asks(
            "asks_escaped",
            4,
            ts(2),
            "q8",
            2,
            intent=intent("q8"),
            items=["R1"],
            reason="exempt",
            attempt=1,
        ),
        failed(5, ts(1), "q9", 1, 1),
        escaped(6, ts(2), "q9", 2, "exempt"),
    ]
    assert clean(lines[1])["reason"] == "exempt" and clean(lines[3])["reason"] == "exempt"
    assert clean(lines[1])["trust_sha256"] == "a" * 64
    assert clean(lines[3])["items"] == ["R1"]  # taken with the fields #82 adds (intent, attempt)
    assert clean(lines[5]) is None
    assert clean(escaped(6, ts(2), "q9", 2, "cap"))["reason"] == "cap"
    assert clean(asks("asks_escaped", 7, ts(2), "q8", 2, reason="exempted")) is None
    events = read_events(write(tmp_path / "e.jsonl", lines))
    assert [e["event"] for e in events].count("gate_escaped") == 1
    failures = project_events(events)["nodes"]["GateFailure"]
    status = {gid: f["status"] for gid, f in failures.items()}
    assert status[f"{intent('q7')}:{REPORT}"] == "escaped"
    assert status[f"{intent('q8')}:builtin:asks"] == "escaped"
    # the project gate's exempt line was dropped: its failure stays pending
    assert {k: v for k, v in status.items() if "q9" in k} == {
        f"{intent('q9')}:a1b2c3d4e5f6:readme-ko": "pending"
    }


def test_a_findings_auto_mark_is_kept():
    line = review(1, ts(1), "q1", "human", "user", [(FINDING, "x", "correction")])
    line["findings"][0]["auto"] = True
    assert clean(line)["findings"] == [
        {"key": FINDING, "severity": "correction", "text": "x", "auto": True}
    ]
    line["findings"][0]["auto"] = False  # review r1: a false mark is kept too
    assert clean(line)["findings"][0]["auto"] is False
    line["findings"][0]["auto"] = "yes"
    assert "auto" not in clean(line)["findings"][0]


# projection -------------------------------------------------------------------------------


def test_report_and_asks_events_become_gates_and_gate_failures(tmp_path):
    projected = project_events(read_events(write(tmp_path / "e.jsonl", _events())))
    gates = projected["nodes"]["Gate"]
    assert gates[REPORT] == {
        "id": REPORT,
        "name": REPORT,
        "kind": "report",
        "first_seen": ts(0),
        "origin": "user",
        "finding": FINDING,
        "trust_sha256": "a" * 64,
        "trusted_at": ts(0),
    }
    assert gates["builtin:asks"] == {
        "id": "builtin:asks",
        "name": "asks",
        "kind": "builtin",
        "origin": "builtin",
        "first_seen": ts(3),
    }
    failures = projected["nodes"]["GateFailure"]
    status = {gid: f["status"] for gid, f in failures.items()}
    assert status == {
        f"{intent('q1')}:{REPORT}": "caught",
        f"{intent('q1')}:a1b2c3d4e5f6:readme-ko": "caught",
        f"{intent('q2')}:{REPORT}": "escaped",
        f"{intent('q2')}:builtin:asks": "escaped",
        f"{intent('q3')}:builtin:asks": "escaped",
        f"{intent('q4')}:builtin:asks": "caught",
    }
    assert failures[f"{intent('q4')}:builtin:asks"]["runs_to_pass"] == 2
    sigs = {(gid.split(":")[2], sig, kind) for gid, sig, kind in projected["sigs"]}
    assert ("q1", "summary-first", "report") in sigs
    assert ("q2", "asks_open", "asks") in sigs and ("q3", "asks_missing", "asks") in sigs
    assert ("PROMOTED_TO", "Finding", FINDING, "Gate", REPORT) in projected["links"]
    # a repeated request alone makes no instruction
    assert intent("q6") not in projected["intents"] and intent("q6") not in projected["seen"]


def test_mixed_events_in_any_order_give_one_projection(tmp_path):
    events = read_events(write(tmp_path / "e.jsonl", _events()))
    want = project_events(events)
    for seed in range(5):
        mixed = events[:]
        random.Random(seed).shuffle(mixed)
        assert project_events(mixed) == want


# the commands -----------------------------------------------------------------------------


def _outputs(tmp_path, capsys, lines, name):

    events = write(tmp_path / name / "events.jsonl", lines)
    store = tmp_path / name / "store"
    assert main(["ingest", "--store", str(store), "--events", str(events)]) == 0
    capsys.readouterr()
    argv = ["report", "--repeats", "--all", "--store", str(store), "--events", str(events)]
    assert main(argv) == 0
    repeats = capsys.readouterr().out
    assert (
        main(["intent", "show", intent("q2"), "--store", str(store), "--events", str(events)]) == 0
    )
    show = capsys.readouterr().out
    return repeats, show


def _confirm(*pairs, extra=None):
    """Write the temporary home's repeat.json as `faildex repeat confirm` leaves it."""
    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    confirmed = dict(pairs) | (extra or {})
    path.write_text(json.dumps({"ignore": [], "confirmed": confirmed}), encoding="utf-8")


def test_report_repeats_and_intent_show_read_the_new_events(tmp_path, capsys):
    _confirm((KEY, FINDING))
    repeats, show = _outputs(tmp_path, capsys, _events(), "a")
    assert f"{REPORT}: summary-first" in repeats
    assert "asks: asks_open" in repeats and "asks: asks_missing" in repeats
    assert "repeated requests: 1, confirmed: 1" in repeats
    assert "Stop checks of this instruction (4, in order):" in show
    lines = show[show.index("Stop checks") :].splitlines()[1:5]
    assert lines == [
        "  - stop 1: report gate summary-first failed (attempt 1)",
        "  - stop 1: requirement list blocked: asks_open (R2, R3)",
        "  - stop 2: report gate summary-first escaped (unchanged)",
        "  - stop 2: requirement list escaped (unchanged; R2)",
    ]
    reversed_lines = list(reversed(_events()))
    assert _outputs(tmp_path, capsys, reversed_lines, "b") == (repeats, show)


def test_confirmed_counts_sentence_keys_not_finding_keys(tmp_path, capsys):
    """Review r2 (G3): two sentences confirmed as one finding are 2 confirmed; a
    repeat-confirm review event alone is not a confirmation; bad entries are not counted."""
    events = write(tmp_path / "events.jsonl", _events())
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--events", str(events)]) == 0
    argv = ["report", "--repeats", "--store", str(store), "--events", str(events)]
    capsys.readouterr()
    assert main(argv) == 0
    assert "repeated requests: 1, confirmed: 0" in capsys.readouterr().out
    _confirm(
        (KEY, FINDING),
        ("5555666677778888", FINDING),
        extra={"short": FINDING, "9999aaaabbbbcccc": "not a key", "AAAA222233334444": FINDING},
    )
    assert main(argv) == 0
    assert "repeated requests: 1, confirmed: 2" in capsys.readouterr().out
    (Path.home() / ".faildex" / "repeat.json").write_text("{damaged", encoding="utf-8")
    assert main(argv) == 0
    assert "repeated requests: 1, confirmed: 0" in capsys.readouterr().out


def test_repeat_json_is_read_as_repeat_settings_reads_it():
    """Review r1 of #83: a byte order mark is skipped; a file nested too deep or over 1 MiB
    counts 0 and does not stop the command."""
    from faildex.intents import confirmed_requests
    from faildex.repeat import CONFIG_LIMIT as REPEAT_LIMIT  # K7: repeat.settings() reads it

    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    good = json.dumps({"ignore": [], "confirmed": {KEY: FINDING}})
    path.write_bytes(good.encode("utf-8-sig"))
    assert confirmed_requests() == 1
    path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    assert confirmed_requests() == 0
    path.write_text(good[:-1] + "," + '"pad": "' + "x" * REPEAT_LIMIT + '"}', encoding="utf-8")
    assert path.stat().st_size > REPEAT_LIMIT and confirmed_requests() == 0


def test_deeply_nested_repeat_json_does_not_stop_report_repeats(tmp_path, capsys):
    path = Path.home() / ".faildex" / "repeat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    events = write(tmp_path / "events.jsonl", _events())
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--events", str(events)]) == 0
    capsys.readouterr()
    assert main(["report", "--repeats", "--store", str(store), "--events", str(events)]) == 0
    assert "repeated requests: 1, confirmed: 0" in capsys.readouterr().out


def test_without_the_new_events_the_outputs_are_as_before(tmp_path, capsys):
    old = [
        e
        for e in _events()
        if e["event"] in ("gate_failed", "gate_caught", "review") and e.get("project")
    ]
    events = write(tmp_path / "events.jsonl", old)
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--events", str(events)]) == 0
    capsys.readouterr()
    assert main(["report", "--repeats", "--store", str(store)]) == 0
    assert "repeated requests" not in capsys.readouterr().out
    assert (
        main(["intent", "show", intent("q1"), "--store", str(store), "--events", str(events)]) == 0
    )
    assert "Stop checks" not in capsys.readouterr().out


def test_report_repeats_with_a_missing_events_file_is_an_error(tmp_path, capsys):
    store = tmp_path / "store"
    events = write(tmp_path / "events.jsonl", _events())
    assert main(["ingest", "--store", str(store), "--events", str(events)]) == 0
    capsys.readouterr()
    missing = tmp_path / "missing.jsonl"
    assert main(["report", "--repeats", "--store", str(store), "--events", str(missing)]) == 1
    assert "missing.jsonl" in capsys.readouterr().out


def test_korean_lines(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FAILDEX_LANG", "ko")
    _confirm((KEY, FINDING))
    repeats, show = _outputs(tmp_path, capsys, _events(), "ko")
    assert "반복된 요청: 1, 확정: 1" in repeats
    assert "이 지시의 Stop 검사 (4개, 순서대로):" in show
    assert json.dumps(show, ensure_ascii=False)
