"""Report gates (contract v5 section 5): ~/.faildex/report-gates.json, its validation and
spec hash, the trust record's `user:<id>` entries, `check` on an answer, and the
`gate init|list|check|trust --report` commands. Every file here is in the test's own
temporary home (conftest.py)."""

import json
import sys
import time
from pathlib import Path

import pytest

from faildex import reportgate as rg
from faildex.cli import main

STARTER = rg.summary_first()["gates"][0]  # the v1 example, a pattern gate
PAD = "\n".join(f"- item {n}: the change and how it was checked." for n in range(12))


def _home() -> Path:
    return Path.home()


def _write(gates, home=None, version=1):
    path = rg.gates_path(home or _home())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "gates": gates}), encoding="utf-8")
    return path


def _gate(**changes):
    gate = dict(STARTER)
    gate.update(changes)
    return {key: value for key, value in gate.items() if value is not None}


def _trusted(gates):
    """`gates` as loaded, each one trusted as it is now (the library path, no terminal)."""
    path = _write(gates)
    rg.write_trust(_home(), rg.load(path.parent.parent).gates)
    return rg.load(_home()).gates


def _tty(monkeypatch, value):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: value, raising=False)


def _run(capsys, *argv):
    code = main(["gate", *argv])
    return code, capsys.readouterr().out


# W2-1: the file ---------------------------------------------------------------------------


def test_the_v1_example_follows_the_contract():
    (gate,) = rg.summary_first()["gates"]
    assert gate["id"] == "summary-first" and gate["scope"] == "head"
    assert (gate["head_chars"], gate["min_chars"]) == (1500, 300)
    assert gate["message"] == "Open the report with a three-line key summary (핵심요약)."
    _write([gate])
    assert rg.load(_home()).error is None


def test_the_documented_starter_is_the_one_init_writes():
    doc = (Path(__file__).parent.parent / "docs" / "report-gates.md").read_text(encoding="utf-8")
    block = doc[doc.index("```json\n") + 8 :]
    assert json.loads(block[: block.index("```")]) == rg.starter()


VALID = [
    ("starter", [STARTER]),
    ("defaults only", [{"id": "a", "pattern": "x", "message": "Say x."}]),
    (
        "every key",
        [
            _gate(
                scope="all",
                must="not_match",
                flags=["IGNORECASE", "DOTALL"],
                head_chars=5000,
                min_chars=0,
            )
        ],
    ),
    ("no flags", [_gate(flags=[])]),
    ("edge sizes", [_gate(head_chars=1, message="m" * 200, pattern="p" * 500)]),
    (
        "two gates",
        [STARTER, _gate(id="no-next", pattern="What's next", must="not_match", scope="all")],
    ),
    ("none", []),
    ("finding", [_gate(finding="0123456789abcdef")]),
]


@pytest.mark.parametrize("name, gates", VALID, ids=[v[0] for v in VALID])
def test_valid_files_load(name, gates):
    _write(gates)
    loaded = rg.load(_home())
    assert loaded.error is None
    assert [gate.id for gate in loaded.gates] == [gate["id"] for gate in gates]


INVALID = [
    ("unknown key", [_gate(severity="high")], "severity"),
    ("duplicate id", [STARTER, STARTER], "duplicate"),
    ("broken regex", [_gate(pattern="(unclosed")], "pattern"),
    ("flag not allowed", [_gate(flags=["VERBOSE"])], "flags"),
    ("flags not a list", [_gate(flags="MULTILINE")], "flags"),
    ("flag twice", [_gate(flags=["DOTALL", "DOTALL"])], "flags"),
    ("head_chars 0", [_gate(head_chars=0)], "head_chars"),
    ("head_chars 5001", [_gate(head_chars=5001)], "head_chars"),
    ("head_chars true", [_gate(head_chars=True)], "head_chars"),
    ("min_chars -1", [_gate(min_chars=-1)], "min_chars"),
    ("min_chars too big", [_gate(min_chars=rg.MAX_MIN_CHARS + 1)], "min_chars"),
    ("min_chars text", [_gate(min_chars="300")], "min_chars"),
    ("message 201", [_gate(message="m" * 201)], "message"),
    ("message two lines", [_gate(message="one\ntwo")], "message"),
    ("message empty", [_gate(message="")], "message"),
    ("pattern 501", [_gate(pattern="p" * 501)], "pattern"),
    ("pattern empty", [_gate(pattern="")], "pattern"),
    ("no pattern", [{"id": "a", "message": "m"}], "pattern"),
    ("no message", [{"id": "a", "pattern": "x"}], "message"),
    ("bad id", [_gate(id="Summary First")], "id"),
    ("scope", [_gate(scope="tail")], "scope"),
    ("must", [_gate(must="maybe")], "must"),
    ("gate not an object", ["summary-first"], "gate"),
    ("finding not a key", [_gate(finding="Summary")], "finding"),
    # review r1: values that used to raise instead of making the file invalid, and a
    # trailing newline that `match` with `$` let through
    ("flag an object", [_gate(flags=[{}])], "flags"),
    ("flag a list", [_gate(flags=[[]])], "flags"),
    ("locale flag in the pattern", [_gate(pattern="(?L)a")], "pattern"),
    ("id with a trailing newline", [_gate(id="summary-first\n")], "id"),
    ("finding with a trailing newline", [_gate(finding="0123456789abcdef\n")], "finding"),
    # review r2 (G4): a lone surrogate has no UTF-8, so it could not be hashed
    ("pattern with a lone surrogate", [_gate(pattern="x\ud800")], "surrogate"),
]


@pytest.mark.parametrize("name, gates, word", INVALID, ids=[v[0] for v in INVALID])
def test_an_invalid_gate_makes_the_whole_file_invalid(name, gates, word):
    _write([*gates, _gate(id="fine")] if name != "duplicate id" else gates)
    loaded = rg.load(_home())
    assert loaded.gates == []
    assert loaded.error and word in loaded.error


@pytest.mark.parametrize(
    "text, word",
    [
        ('{"version": 2, "gates": []}', "version"),
        ('{"version": 1, "gates": [], "extra": 1}', "extra"),
        ('{"version": 1, "gates": {}}', "gates"),
        ('{"version": 1}', "gates"),
        ("[]", "object"),
        ("{not json", "JSON"),
    ],
)
def test_an_invalid_file_is_an_empty_list_and_an_error(text, word):
    path = rg.gates_path(_home())
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    loaded = rg.load(_home())
    assert loaded.gates == [] and word in loaded.error


def test_no_file_is_an_empty_list_and_no_error():
    loaded = rg.load(_home())
    assert loaded.gates == [] and loaded.error is None and not loaded.found


def test_key_order_and_written_defaults_do_not_change_the_spec_hash():
    _write([STARTER])
    (first,) = rg.load(_home()).gates
    _write([dict(reversed(list(STARTER.items())))])
    (reordered,) = rg.load(_home()).gates
    _write([_gate(flags=[], must="match")])
    (explicit,) = rg.load(_home()).gates
    assert rg.spec_hash(first) == rg.spec_hash(reordered) == rg.spec_hash(explicit)
    _write([_gate(pattern=STARTER["pattern"] + " ")])
    (changed,) = rg.load(_home()).gates
    assert rg.spec_hash(changed) != rg.spec_hash(first)
    _write([{"id": "a", "pattern": "x", "message": "m", "flags": ["DOTALL", "IGNORECASE"]}])
    (one,) = rg.load(_home()).gates
    _write([{"id": "a", "pattern": "x", "message": "m", "flags": ["IGNORECASE", "DOTALL"]}])
    (two,) = rg.load(_home()).gates
    assert rg.spec_hash(one) == rg.spec_hash(two)
    assert one.spec() == {
        "id": "a",
        "pattern": "x",
        "flags": ["DOTALL", "IGNORECASE"],
        "scope": "head",
        "head_chars": 400,
        "min_chars": 300,
        "message": "m",
        "must": "match",
        "finding": None,
    }


# W2-2: the verdict ------------------------------------------------------------------------


SUMMARY = "1. Done: the gate.\n2. Checked: tests pass.\n3. Left: nothing.\n\n"
CASES = [
    ("starts with 핵심요약", "핵심요약\n" + SUMMARY + PAD, True, rg.MATCHED),
    ("heading", "## 핵심 요약\n" + SUMMARY + PAD, True, rg.MATCHED),
    ("bold", "**핵심요약**\n" + SUMMARY + PAD, True, rg.MATCHED),
    ("no summary", "Here is what I did.\n" + PAD, False, None),
    ("short", "Done. The tests pass.", True, rg.SHORT),
    ("summary after 400", "x" * 401 + "\n핵심요약\n" + SUMMARY + PAD, False, None),
    ("summary in the middle", "Done.\n\n핵심요약\n" + SUMMARY + PAD, False, None),
    (
        "one-line summary",
        "핵심요약: all done, " + "word " * 80,
        False,
        None,
    ),
    ("two lines only", "핵심요약\n1. " + "a" * 150 + "\n\n2. " + "b" * 150, False, None),
    # review r1: blank lines between the three lines, and Windows line ends
    (
        "blank lines between",
        "핵심요약\n첫 줄\n\n둘째 줄\n\n셋째 줄\n\n" + PAD,
        True,
        rg.MATCHED,
    ),
    ("crlf", ("핵심요약\n\n" + SUMMARY + PAD).replace("\n", "\r\n"), True, rg.MATCHED),
    ("colon and blank line", "  **핵심 요약:**\n\n" + SUMMARY + PAD, True, rg.MATCHED),
    ("long lines", "# 핵심요약\n" + ("1. " + "a" * 120 + "\n") * 3 + PAD, True, rg.MATCHED),
    # review r2 (G1): a byte order mark first, and lines of NBSP or ideographic space only
    ("byte order mark", "\ufeff핵심요약\n" + SUMMARY + PAD, True, rg.MATCHED),
    (
        "nbsp and ideographic space lines",
        "핵심요약\n\u00a0\n첫 줄\n\u3000\u3000\n둘째 줄\n \u00a0\r\n셋째 줄\n\n" + PAD,
        True,
        rg.MATCHED,
    ),
    ("ideographic space in the head", "# 핵심\u3000요약\n" + SUMMARY + PAD, True, rg.MATCHED),
    (
        "white space lines are not summary lines",
        "핵심요약\n첫 줄\n\u00a0\n\u3000\n둘째 줄\n\n## 작업내용\n" + PAD,
        False,
        None,
    ),
    # review r2 (G2): the three lines come before the next heading or table
    (
        "one-line summary then a heading",
        "핵심요약: 한 줄 요약\n\n## 작업내용\n" + PAD,
        False,
        None,
    ),
    (
        "two lines then a heading",
        "## 핵심요약\n1. 고침\n2. 확인\n### 남은 일\n3. 없음\n" + PAD,
        False,
        None,
    ),
    (
        "two lines then a table",
        "핵심요약\n1. 고침\n2. 확인\n\n| 항목 | 결과 |\n|---|---|\n| a | b |\n" + PAD,
        False,
        None,
    ),
    # review r2 of #83 (p3): only a Markdown heading ('#' x 1-6 and white space) ends it
    ("issue numbers", "핵심요약\n#83 머지했다\n#84 열었다\n#85 남았다\n\n" + PAD, True, rg.MATCHED),
    (
        "an issue number between bullets",
        "핵심요약\n- 고쳤다\n#83 PR 열었다\n- 남았다\n\n" + PAD,
        True,
        rg.MATCHED,
    ),
    ("seven #", "핵심요약\n1. 고침\n2. 확인\n####### 셋째\n\n" + PAD, True, rg.MATCHED),
    ("an empty heading", "핵심요약\n1. 고침\n2. 확인\n##\n3. 남음\n" + PAD, False, None),
    ("a heading after a tab", "핵심요약\n1. 고침\n2. 확인\n#\t남은 일\n3.\n" + PAD, False, None),
    (
        "three lines then a table",
        "핵심요약\n1. 고침\n2. 확인\n3. 남음\n\n| 항목 | 결과 |\n|---|---|\n" + PAD,
        True,
        rg.MATCHED,
    ),
]


@pytest.mark.parametrize("name, answer, passed, reason", CASES, ids=[c[0] for c in CASES])
def test_the_starter_gate_on_answers(name, answer, passed, reason):
    gates = _trusted([STARTER])
    (result,) = rg.check(answer, gates)
    assert result.id == "summary-first" and result.passed is passed
    assert result.reason == (reason if passed else STARTER["message"])
    assert result.skipped is (reason == rg.SHORT)
    if name == "short":
        assert len(answer) < 300
    else:
        assert len(answer) >= 300


def test_must_not_match_is_the_opposite():
    gate = _gate(
        id="no-next",
        pattern=r"what'?s next",
        flags=["IGNORECASE"],
        scope="all",
        must="not_match",
        message="Do the work instead of listing what is next.",
    )
    gates = _trusted([gate])
    clean = "핵심요약\n" + SUMMARY + PAD
    (ok,) = rg.check(clean, gates)
    assert ok.passed and ok.reason == rg.NOT_MATCHED
    (bad,) = rg.check(clean + "\n\n## What's next\n- more", gates)
    assert not bad.passed and bad.reason == gate["message"]


def test_scope_all_reads_only_the_first_200000_characters():
    gate = _gate(id="tail", pattern="NEEDLE", scope="all", message="Say NEEDLE.")
    gates = _trusted([gate])
    assert rg.check("x" * (rg.ALL_CHARS - 6) + "NEEDLE", gates)[0].passed
    assert not rg.check("x" * (rg.ALL_CHARS - 5) + "NEEDLE", gates)[0].passed


def test_every_trusted_gate_gives_one_result_in_file_order():
    gates = _trusted([_gate(id="b"), _gate(id="a", pattern="nothing-like-this")])
    answer = "핵심요약\n" + SUMMARY + PAD
    assert [(r.id, r.passed) for r in rg.check(answer, gates)] == [("b", True), ("a", False)]


def test_plan_mode_checks_nothing():
    gates = _trusted([STARTER])
    (result,) = rg.check("no summary\n" + PAD, gates, permission_mode="plan")
    assert (result.passed, result.skipped, result.reason) == (True, True, rg.PLAN)
    assert not rg.check("no summary\n" + PAD, gates, permission_mode="default")[0].passed


def test_a_pattern_that_backtracks_forever_stops_the_batch_and_is_skipped(monkeypatch):
    assert rg.TIMEOUT == 2.0
    monkeypatch.setattr(rg, "TIMEOUT", 0.5)
    first = _gate(id="first", pattern="a", flags=[], scope="all", min_chars=0)
    slow = _gate(id="slow", pattern="(a+)+$", flags=[], scope="all", min_chars=0)
    after = _gate(id="after", pattern="a", flags=[], scope="all", min_chars=0)
    gates = _trusted([first, slow, after])
    start = time.perf_counter()
    results = rg.check("a" * 40 + "b" + "c" * 300, gates)
    took = time.perf_counter() - start
    assert [(r.id, r.passed, r.skipped, r.reason) for r in results] == [
        ("first", True, False, rg.MATCHED),
        ("slow", True, True, rg.TIMEOUT_REASON),
        ("after", True, True, rg.TIMEOUT_REASON),
    ]
    assert took < 3


def test_the_stop_hook_s_deadline_comes_first(monkeypatch):
    slow = _gate(id="slow", pattern="(a+)+$", flags=[], scope="all", min_chars=0)
    gates = _trusted([slow])
    start = time.perf_counter()
    (result,) = rg.check("a" * 40 + "b", gates, deadline=time.monotonic() + 0.3)
    assert result.skipped and result.reason == rg.TIMEOUT_REASON
    assert time.perf_counter() - start < 1.5


def test_a_deadline_already_past_starts_no_process(monkeypatch):
    gates = _trusted([STARTER])

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(rg.subprocess, "Popen", no_process)
    (result,) = rg.check("no summary\n" + PAD, gates, deadline=time.monotonic() - 1)
    assert (result.passed, result.skipped, result.reason) == (True, True, rg.TIMEOUT_REASON)


def test_a_child_that_never_reads_is_stopped_without_a_thread_error(monkeypatch):
    import threading

    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda args: raised.append(args))
    monkeypatch.setattr(rg, "_CHILD", "import time\ntime.sleep(30)\n")
    gate = _gate(id="all", pattern="x", flags=[], scope="all", min_chars=0)
    gates = _trusted([gate])
    before = threading.active_count()
    # more than a pipe holds: the writer is still writing when the child is killed
    (result,) = rg.check("a" * rg.ALL_CHARS, gates, deadline=time.monotonic() + 0.3)
    assert result.skipped and result.reason == rg.TIMEOUT_REASON
    assert raised == [] and threading.active_count() == before


def test_a_lone_surrogate_in_a_pattern_neither_stops_load_nor_spec_hash():
    _write([_gate(id="fine")])
    (fine,) = rg.load(_home()).gates
    rg.write_trust(_home(), [fine])
    _write([_gate(id="fine", pattern="x\ud800"), _gate(id="other")])
    loaded = rg.load(_home())
    assert loaded.gates == [] and loaded.found
    assert "gate fine" in loaded.error and "\\ud800" in loaded.error
    odd = rg.ReportGate(id="odd", pattern="x\ud800", message="m")
    assert len(rg.spec_hash(odd)) == 64 and rg.spec_hash(odd) != rg.spec_hash(fine)


def test_an_answer_with_a_lone_surrogate_is_checked():
    gates = _trusted([STARTER])
    answer = "핵심요약\n1. a\ud800\n2. b\n3. c\n" + PAD
    (result,) = rg.check(answer, gates)
    assert (result.passed, result.skipped) == (True, False)


# W2-3: determinism and speed --------------------------------------------------------------


def test_the_same_input_gives_the_same_result_100_times():
    gates = _trusted([STARTER, _gate(id="no-next", pattern="next", scope="all", must="not_match")])
    for answer in ("핵심요약\n" + SUMMARY + PAD, "plain\n" + PAD + " next", "short"):
        first = rg.check(answer, gates)
        assert all(rg.check(answer, gates) == first for _ in range(100))


def test_a_1mb_answer_is_checked_within_2_s_and_its_patterns_within_50_ms(capsys):
    import re

    no_next = _gate(
        id="no-next", pattern=r"what'?s next", scope="all", flags=["IGNORECASE"], must="not_match"
    )
    gates = _trusted([STARTER, no_next])
    answer = "핵심요약\n" + SUMMARY + ("lorem ipsum dolor sit amet " * 40000)[: 1 << 20]
    assert len(answer) > 1_000_000
    whole = sorted(_timed(rg.check, answer, gates) for _ in range(5))
    assert [r.passed for r in rg.check(answer, gates)] == [True, True]

    def patterns_only():
        for gate in gates:
            re.compile(gate.pattern, rg._bits(gate.flags)).search(rg._text(answer, gate))

    alone = sorted(_timed(patterns_only) for _ in range(5))
    with capsys.disabled():
        print(
            f"\nreport gate check, 1 MB answer, 2 gates: with the process {whole[2] * 1000:.1f} ms"
            f" (median of 5), patterns alone {alone[2] * 1000:.2f} ms"
        )
    assert whole[2] < 2.0 and alone[2] < 0.05


def _timed(function, *args):
    start = time.perf_counter()
    function(*args)
    return time.perf_counter() - start


# W2-4: trust ------------------------------------------------------------------------------


def test_an_untrusted_gate_is_listed_but_not_checked():
    _write([STARTER])
    (gate,) = rg.load(_home()).gates
    assert gate.trust == "untrusted" and gate.key == "user:summary-first"
    assert rg.check("no summary\n" + PAD, rg.load(_home()).gates) == []
    (result,) = rg.check("no summary\n" + PAD, rg.load(_home()).gates, include_untrusted=True)
    assert not result.passed


def test_a_gate_changed_after_trust_is_not_checked_until_trusted_again():
    gates = _trusted([STARTER])
    assert gates[0].trust == "trusted"
    _write([_gate(pattern="Summary")])
    (changed,) = rg.load(_home()).gates
    assert changed.trust == "changed"
    assert rg.check("no summary\n" + PAD, [changed]) == []
    _write([dict(reversed(list(STARTER.items())))])  # back as it was, keys reordered
    assert rg.load(_home()).gates[0].trust == "trusted"


def test_trust_keeps_the_project_gates_and_writes_user_keys():
    trust = rg.trust_path(_home())
    trust.parent.mkdir(parents=True)
    projects = {"abc123def456": {"readme-ko": {"trust_sha256": "f" * 64, "at": "x"}}}
    trust.write_text(json.dumps({"version": 1, "projects": projects}), encoding="utf-8")
    gates = _trusted([STARTER])
    record = json.loads(trust.read_text(encoding="utf-8"))
    assert record["projects"] == projects
    entry = record["report_gates"]["summary-first"]
    assert entry["spec_hash"] == rg.spec_hash(gates[0]) == rg.trust_hash(gates[0])
    assert entry["trusted_at"].endswith("Z")
    # and the project gates' own writer keeps the report gates
    from faildex import gate as gates_module

    gates_module.write_trust(
        "abc123def456", gates_module.Gate("x", ("true",), ("*",)), "e" * 64, path=trust
    )
    assert json.loads(trust.read_text(encoding="utf-8"))["report_gates"] == record["report_gates"]


def test_a_trust_record_with_only_report_gates_keeps_them_when_a_project_gate_is_trusted():
    _trusted([STARTER])
    trust = rg.trust_path(_home())
    record = json.loads(trust.read_text(encoding="utf-8"))
    del record["projects"]
    trust.write_text(json.dumps(record), encoding="utf-8")
    from faildex import gate as gates_module

    gate = gates_module.Gate("x", ("true",), ("*",))
    gates_module.write_trust("abc123def456", gate, "e" * 64, path=trust)
    after = json.loads(trust.read_text(encoding="utf-8"))
    assert after["report_gates"] == record["report_gates"]
    assert after["projects"]["abc123def456"]["x"]["trust_sha256"] == "e" * 64
    assert rg.load(_home()).gates[0].trusted


def test_trust_writes_a_gate_trusted_event(capsys, monkeypatch, tmp_path):
    from faildex.eventlog import read_events

    monkeypatch.chdir(tmp_path)
    _tty(monkeypatch, True)
    _write([_gate(finding="0123456789abcdef")])
    log = tmp_path / "events.jsonl"
    assert _run(capsys, "trust", "--report", "--events", str(log))[0] == 0
    (event,) = read_events(log)
    (gate,) = rg.load(_home()).gates
    assert event["event"] == "gate_trusted" and event["gate"] == "user:summary-first"
    assert event["project"] is None and event["origin"] == "user"
    assert event["trust_sha256"] == rg.trust_hash(gate)
    assert event["finding"] == "0123456789abcdef"
    assert _run(capsys, "trust", "--report", "--events", str(log))[0] == 0  # already: no event
    assert len(read_events(log)) == 1


def test_a_damaged_trust_record_trusts_nothing():
    _trusted([STARTER])
    rg.trust_path(_home()).write_text("{broken", encoding="utf-8")
    assert rg.load(_home()).gates[0].trust == "untrusted"


def test_trust_outside_a_terminal_is_refused(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _tty(monkeypatch, False)
    assert _run(capsys, "init", "--report")[0] == 0
    code, out = _run(capsys, "trust", "--report")
    assert code == 1 and "terminal" in out
    assert not rg.trust_path(_home()).exists()
    assert rg.load(_home()).gates[0].trust == "untrusted"


def test_trust_in_a_terminal(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # not a git repository: report gates do not need one
    _tty(monkeypatch, True)
    _write([STARTER])
    code, out = _run(capsys, "trust", "--report")
    (gate,) = rg.load(_home()).gates
    assert code == 0 and gate.trust == "trusted"
    assert f"summary-first: trusted ({rg.spec_hash(gate)[:12]})" in out
    code, out = _run(capsys, "trust", "--report", "summary-first")
    assert code == 0 and "trusted already" in out
    code, out = _run(capsys, "trust", "--report", "nope")
    assert code == 1 and "nope" in out


def test_trust_of_an_invalid_file_writes_nothing(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _tty(monkeypatch, True)
    _write([_gate(pattern="(")])
    code, out = _run(capsys, "trust", "--report")
    assert code == 1 and "not valid" in out
    assert not rg.trust_path(_home()).exists()


# W2-5: the commands -----------------------------------------------------------------------


def test_init_twice_keeps_the_file(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code, out = _run(capsys, "init", "--report")
    path = rg.gates_path(_home())
    assert code == 0 and str(path) in out and "status-summary, lang-ko" in out
    assert "shadow" in out and "never block" in out
    assert json.loads(path.read_text(encoding="utf-8")) == rg.starter()
    path.write_text(path.read_text(encoding="utf-8").replace("shadow", "enforce"), encoding="utf-8")
    edited = path.read_text(encoding="utf-8")
    code, out = _run(capsys, "init", "--report")
    assert code == 0 and "left as it is" in out
    assert path.read_text(encoding="utf-8") == edited
    assert not (tmp_path / "faildex-gates.json").exists()


def test_list(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code, out = _run(capsys, "list", "--report")
    assert code == 1 and "gate init --report" in out
    _write([STARTER])
    code, out = _run(capsys, "list", "--report")
    assert code == 0
    assert "summary-first  not trusted" in out and STARTER["pattern"] in out
    assert STARTER["message"] in out and "1500" in out and "300" in out
    code, out = _run(capsys, "list", "--report", "--json")
    listed = json.loads(out)
    (row,) = listed["gates"]
    assert listed["file"] == str(rg.gates_path(_home()))
    assert row["trust"] == "untrusted" and row["spec_sha256"] == rg.spec_hash(
        rg.load(_home()).gates[0]
    )
    _write([])
    assert "defines no report gates" in _run(capsys, "list", "--report")[1]
    _write([_gate(flags=["X"])])
    code, out = _run(capsys, "list", "--report")
    assert code == 1 and "not valid" in out and "flags" in out


def test_check_exit_codes(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write([STARTER])
    good = tmp_path / "good.md"
    good.write_text("**핵심요약**\n" + SUMMARY + PAD, encoding="utf-8")
    bad = tmp_path / "bad.md"
    bad.write_text("Here is what I did.\n" + PAD, encoding="utf-8")
    short = tmp_path / "short.md"
    short.write_text("Done.", encoding="utf-8")
    code, out = _run(capsys, "check", "--report", "--message-file", str(good))
    assert code == 0 and "summary-first: pass" in out and "not trusted" in out
    code, out = _run(capsys, "check", "--report", "--message-file", str(bad))
    assert code == 1 and "summary-first: fail" in out and STARTER["message"] in out
    code, out = _run(capsys, "check", "--report", "--message-file", str(short))
    assert code == 0 and "shorter than 300" in out
    code, out = _run(capsys, "check", "--report", "--message-file", str(tmp_path / "none.md"))
    assert code == 1 and "none.md" in out
    code, out = _run(capsys, "check", "--report", "--message-file", str(bad), "other")
    assert code == 1 and "other" in out


def test_check_reads_a_message_file_with_a_byte_order_mark(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _write([STARTER])
    answer = tmp_path / "bom.md"
    answer.write_bytes(("핵심요약\r\n" + SUMMARY + PAD).encode("utf-8-sig"))
    code, out = _run(capsys, "check", "--report", "--message-file", str(answer))
    assert code == 0 and "summary-first: pass" in out


def test_check_strips_the_byte_order_mark_for_any_pattern(capsys, monkeypatch, tmp_path):
    """Review r1 of #83 (agy): the starter pattern allows a BOM itself; a pattern that does
    not shows that the command, not the pattern, drops it."""
    monkeypatch.chdir(tmp_path)
    _write([_gate(id="plain", pattern=r"\A핵심요약", min_chars=0)])
    answer = tmp_path / "bom.md"
    answer.write_bytes("핵심요약\n1. a\n".encode("utf-8-sig"))
    code, out = _run(capsys, "check", "--report", "--message-file", str(answer))
    assert code == 0 and "plain: pass" in out


def test_check_without_a_file_of_gates(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    answer = tmp_path / "a.md"
    answer.write_text("hello", encoding="utf-8")
    code, out = _run(capsys, "check", "--report", "--message-file", str(answer))
    assert code == 1 and "gate init --report" in out


def test_korean_output(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FAILDEX_LANG", "ko")
    code, out = _run(capsys, "init", "--report")
    assert code == 0 and "status-summary" in out and "썼습니다" in out and "섀도" in out
    assert "그대로" in _run(capsys, "init", "--report")[1]
    code, out = _run(capsys, "list", "--report")
    assert code == 0 and "신뢰되지 않음" in out
    bad = tmp_path / "bad.md"
    bad.write_text("Here is what I did.\n" + PAD, encoding="utf-8")
    code, out = _run(capsys, "check", "--report", "--message-file", str(bad))
    assert code == 1 and "실패" in out
    _tty(monkeypatch, False)
    code, out = _run(capsys, "trust", "--report")
    assert code == 1 and "터미널" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "--report"],
        ["adopt", "x", "--report"],
        ["init", "--report", "--hooks", "project"],
        ["check", "--report"],
        ["check", "--message-file", "a.md"],
        ["list", "--report", "x"],
        ["list", "--report", "--events", "e.jsonl"],
    ],
)
def test_options_that_do_not_go_together(argv, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stop:
        main(["gate", *argv])
    assert stop.value.code == 2


def test_a_heading_cut_by_the_end_of_the_head_is_not_a_summary_line():
    """K5 (PR #84 round, Claude P2-2): the head ends at 1,500 characters; a heading whose
    '#' are all that is left of it there is a heading, not the third summary line."""
    gates = _trusted([STARTER])
    lead = "핵심요약\n1. 고침\n2. "
    filler = "확" * (rg.STARTER_HEAD_CHARS - len(lead) - len("\n##"))
    answer = lead + filler + "\n## 작업내용\n" + PAD
    assert answer[: rg.STARTER_HEAD_CHARS].endswith("\n##")
    (result,) = rg.check(answer, gates)
    assert result.passed is False
    whole = lead + "확인\n3. 남음\n## 작업내용\n" + PAD  # the third line there: it passes
    (result,) = rg.check(whole, gates)
    assert result.passed is True
