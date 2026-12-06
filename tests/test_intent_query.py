"""`faildex intent` and `faildex report --repeats` (PR-D, gates D1-D8): reading the chain
of a failed instruction, and the repeats per failure key, from the graph. Synthetic logs
and events only."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from autolog import bash, claude, prompt
from eventfix import (
    FINDING,
    OTHER_FINDING,
    SESSION,
    SIG,
    caught,
    changed,
    escaped,
    failed,
    intent,
    notice,
    query,
    review,
    trusted,
    write,
)

from faildex import intents
from faildex.cli import main

REPO = Path(__file__).resolve().parents[1]
NO_INTENTS = "No failed instructions on record in this store."
TRY_SCENARIO = "To see an example: faildex intent list --scenario"


def ts(day: int, minute: int = 0) -> str:
    return f"2026-12-{day:02d}T10:{minute:02d}:00Z"


def _run(capsys, *argv) -> tuple[int, str]:
    capsys.readouterr()
    code = main([str(a) for a in argv])
    return code, capsys.readouterr().out


def _ingest(*argv) -> None:
    assert main(["ingest", *[str(a) for a in argv]]) == 0


# --- D1: the chain of one instruction ------------------------------------------------


def _chain_store(tmp_path: Path) -> tuple[Path, Path]:
    logs = tmp_path / "logs"
    claude(
        logs / f"{SESSION}.jsonl",
        SESSION,
        [
            prompt("fix the readme", "p1", mode="default"),
            bash("git status"),
            bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
            bash("git log -1 nope", "fatal: bad revision 'nope'"),
        ],
        entrypoint="cli",
        day="2026-12-06",
    )
    claude(  # another session got past the same failure
        logs / "other.jsonl",
        "other-session",
        [bash("cat missing.txt", "cat: missing.txt: No such file or directory"), bash("cat missing.txt")],
        day="2026-12-04",
    )
    events = write(
        tmp_path / "events.jsonl",
        [
            failed(1, ts(5), "p0", 1, 1),  # an earlier instruction, the same gate failure
            failed(2, ts(6, 1), "p1", 1, 1),
            caught(3, ts(6, 2), "p1", 2, 2, fixed_paths=["README.ko.md", "docs/a.md"]),
            notice(4, ts(6, 1), "p1", f"toolu_{SESSION}-main-1"),
            review(5, ts(6, 3), "p1", "human", "user", [(FINDING, "say why the table changed", "P1")]),
            review(6, ts(6, 3), "p1", "agent", "codex", [(OTHER_FINDING, "check the totals", "P2")]),
            trusted(7, ts(6, 4), gate="example-recovery", finding=FINDING, replay="none"),
        ],
    )
    store = tmp_path / "store"
    _ingest("--claude", logs, "--events", events, "--store", store)
    return store, events


class _Counting:
    """A store that counts the queries run on it."""

    def __init__(self, db):
        self._db = db
        self.runs = 0

    def execute(self, *args, **kwargs):
        self.runs += 1
        return self._db.execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_show_prints_the_five_steps_from_one_query(tmp_path, capsys, monkeypatch):
    from faildex import store as store_module

    store, events = _chain_store(tmp_path)
    opened = []
    real = store_module.open_store

    def counting(*args, **kwargs):
        opened.append(_Counting(real(*args, **kwargs)))
        return opened[-1]

    monkeypatch.setattr(store_module, "open_store", counting)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store, "--events", events)
    assert code == 0
    assert [db.runs for db in opened] == [1]
    heads = ["Instruction", "Command failures", "Gate failures", "Reviews and findings",
             "Gates adopted from these findings"]
    lines = out.splitlines()
    where = [next(n for n, line in enumerate(lines) if line.startswith(head)) for head in heads]
    assert where == sorted(where)
    instruction = "\n".join(lines[where[0]:where[1]])
    assert intent("p1") in instruction
    assert "2026-12-06T08:00:00Z (instruction line)" in instruction
    assert "typed" in instruction and "in (permission mode default, entrypoint cli" in instruction
    calls = "\n".join(lines[where[1]:where[2]])
    cat = calls.split("- ")[1]
    assert "cat" in cat and "cat: missing.txt: no such file or directory" in cat
    assert "notice: delivered" in cat
    assert "other sessions: failed in 1, got past it in 1" in cat
    git = calls.split("- ")[2]
    assert "notice: not on record" in git
    gates = "\n".join(lines[where[2]:where[3]])
    assert "readme-ko: caught (attempts 1, passed on run 2)" in gates
    assert SIG in gates and "exit 1" in gates
    assert "changed: README.ko.md, docs/a.md" in gates
    assert "earlier instructions with the same failure: 1" in gates
    reviews = "\n".join(lines[where[3]:where[4]])
    assert "human review by user" in reviews and "agent review by codex, round 1" in reviews
    assert "[P1] say why the table changed" in reviews
    assert "[P2] check the totals" in reviews
    adopted = "\n".join(lines[where[4]:])
    assert "example-recovery" in adopted and FINDING in adopted


def test_an_instruction_with_nothing_in_a_step_says_none(tmp_path, capsys):
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", [failed(1, ts(6), "p1", 1, 1)]), "--store", store)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0
    assert out.count("  none") == 3  # no command failures, reviews or adopted gates
    assert "unknown (no record of how)" in out  # an events-only store has no WORKED_IN


def test_show_of_an_id_the_store_does_not_hold_fails(tmp_path, capsys):
    store, _ = _chain_store(tmp_path)
    code, out = _run(capsys, "intent", "show", "claude-code:nope:nope", "--store", store)
    assert code == 1 and "claude-code:nope:nope" in out


# --- D2: the states of contract section 5 ------------------------------------------

STATES = {
    # instruction: (events, status, attempts, runs to pass)
    "c1": ([("f", 1, 1), ("c", 2, 1, 2)], "caught", 1, 2),
    "c2": ([("f", 1, 1), ("c", 2, 1, 2), ("f", 3, 1), ("e", 4, 1, "unchanged")], "escaped", 2, None),
    "c3": ([("f", 1, 1), ("f", 2, 1), ("f", 3, 1), ("f", 4, 1), ("e", 4, 2, "cap")], "escaped", 4, None),
    "c4": ([("f", 1, 1), ("e", 2, 1, "unchanged"), ("c", 3, 1, 2)], "caught", 1, 2),
    "c5": ([("f", 1, 1)], "pending", 1, None),
    "c6": ([("f", 1, 1), ("c", 2, 1, 2), ("f", 3, 1)], "pending", 2, None),
}


def _state_events() -> list:
    out, n = [], 0
    for day, (prompt_id, (steps, *_)) in enumerate(sorted(STATES.items()), start=1):
        attempt = 0
        for step in steps:
            n += 1
            kind, stop_seq, event_seq = step[:3]
            when = ts(day, n % 60)
            if kind == "f":
                attempt += 1
                out.append(failed(n, when, prompt_id, stop_seq, attempt, event_seq=event_seq,
                                  blocked=stop_seq < 4))
            elif kind == "c":
                out.append(caught(n, when, prompt_id, stop_seq, step[3], event_seq=event_seq))
            else:
                out.append(escaped(n, when, prompt_id, stop_seq, step[3], event_seq=event_seq))
    return out


def _state_phrase(status, attempts, runs) -> str:
    phrase = f"readme-ko: {status} (attempts {attempts}"
    return phrase + (f", passed on run {runs})" if runs else ")")


def test_show_and_list_give_the_states_of_the_contract(tmp_path, capsys):
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", _state_events()), "--store", store)
    code, listed = _run(capsys, "intent", "list", "--store", store)
    assert code == 0
    lines = listed.splitlines()
    for prompt_id, (_, status, attempts, runs) in STATES.items():
        phrase = _state_phrase(status, attempts, runs)
        row = lines[lines.index(intent(prompt_id)) + 1]
        assert phrase in row, (prompt_id, row)
        code, shown = _run(capsys, "intent", "show", intent(prompt_id), "--store", store)
        assert code == 0 and phrase in shown, prompt_id
    # Most recent first.
    order = [line for line in lines if line.startswith("claude-code:")]
    assert order == [intent(p) for p in sorted(STATES, reverse=True)]


def test_list_columns_and_top(tmp_path, capsys):
    store, _ = _chain_store(tmp_path)
    code, out = _run(capsys, "intent", "list", "--store", store, "--top", "1")
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == intent("p1")
    assert lines[1].split(" · ") == [
        "  2026-12-06T08:00:00Z",
        "in",
        "command failures 2",
        "gate failures: readme-ko: caught (attempts 1, passed on run 2)",
        "findings 2",
    ]
    assert intent("p0") not in out


# --- D3: repeats per failure key ---------------------------------------------------


def _repeat_events() -> list:
    return [
        # The same gate failure in three instructions: caught, caught, escaped.
        failed(1, ts(1), "q1", 1, 1),
        failed(2, ts(1, 1), "q1", 2, 2),  # a second try inside q1 is no repeat
        caught(3, ts(1, 2), "q1", 3, 3),
        failed(4, ts(2), "q2", 1, 1),
        caught(5, ts(2, 1), "q2", 2, 2),
        failed(6, ts(3), "q3", 1, 1),
        escaped(7, ts(3, 1), "q3", 2, "unchanged"),
        # Another gate fails three times inside one instruction only.
        failed(8, ts(4), "q4", 1, 1, gate="lint", sig="lint exited 1"),
        failed(9, ts(4, 1), "q4", 2, 2, gate="lint", sig="lint exited 1"),
        failed(10, ts(4, 2), "q4", 3, 3, gate="lint", sig="lint exited 1"),
        # A change of the gate in q5 is not a failure.
        changed(11, ts(5), "q5", 1),
        changed(12, ts(5, 1), "q5", 2),
        # The same finding in two instructions: a person's, then a review's.
        review(13, ts(1, 5), "q1", "human", "user", [(FINDING, "say why", "P1")]),
        review(14, ts(2, 5), "q2", "agent", "codex", [(FINDING, "say why", "P2")]),
        trusted(15, ts(6), gate="example-recovery", finding=FINDING, replay="none"),
    ]


def test_repeats_count_later_instructions_only(tmp_path):
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", _repeat_events()), "--store", store)
    from faildex.store import open_store

    db = open_store(store)
    try:
        rows = {(r["kind"], r["key"]): r for r in intents.repeats(db)}
    finally:
        db.close()
    gate = rows[("gate", f"readme-ko: {SIG}")]
    assert (gate["unit"], gate["seen"], gate["repeats"]) == ("instruction", 3, 2)
    assert (gate["caught"], gate["escaped"], gate["pending"]) == (2, 1, 0)
    assert gate["first"] == "2026-12-01"
    lint = rows[("gate", "lint: lint exited 1")]
    assert (lint["seen"], lint["repeats"], lint["pending"]) == (1, 0, 1)
    finding = rows[("finding", FINDING)]
    assert (finding["unit"], finding["seen"], finding["repeats"]) == ("instruction", 2, 1)
    assert (finding["human"], finding["review_caught"], finding["adopted"]) == (1, 1, ["example-recovery"])
    assert not [r for r in rows.values() if r["kind"] == "command"]


def test_report_repeats_leaves_out_keys_that_did_not_repeat(tmp_path, capsys):
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", _repeat_events()), "--store", store)
    code, out = _run(capsys, "report", "--repeats", "--store", store)
    assert code == 0
    gate = next(line for line in out.splitlines() if f"readme-ko: {SIG}" in line)
    assert gate.split()[:5] == ["gate", "instruction", "2026-12-01", "3", "2"]
    assert "caught 2, escaped 1, pending 0" in gate
    finding = next(line for line in out.splitlines() if FINDING in line)
    assert finding.split()[:5] == ["finding", "instruction", "2026-12-01", "2", "1"]
    assert "person 1, review caught 1, gate example-recovery" in finding
    assert "lint" not in out
    code, every = _run(capsys, "report", "--repeats", "--all", "--store", store)
    assert code == 0 and "lint: lint exited 1" in every


def test_command_repeats_count_sessions(tmp_path, capsys):
    logs = tmp_path / "logs"
    for n, day in enumerate(("2026-12-01", "2026-12-02", "2026-12-03")):
        claude(
            logs / f"s{n}.jsonl",
            f"s{n}",
            [prompt("go", f"p{n}"),
             bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
             bash("cat missing.txt", "cat: missing.txt: No such file or directory")],
            day=day,
        )
    store = tmp_path / "store"
    _ingest("--claude", logs, "--store", store)
    code, out = _run(capsys, "report", "--repeats", "--store", store)
    assert code == 0
    row = next(line for line in out.splitlines() if line.startswith("command"))
    assert row.split()[:5] == ["command", "session", "2026-12-01", "3", "2"]
    assert "cat: cat: missing.txt: no such file or directory" in row


# --- D4: by way of working ---------------------------------------------------------


def _loop_store(tmp_path: Path) -> Path:
    logs = tmp_path / "logs"
    claude(
        logs / f"{SESSION}.jsonl",
        SESSION,
        [
            bash("pwd"),  # before any instruction: unknown
            prompt("first", "p1", mode="default"),
            bash("git status"),
            bash("cat a", "cat: a: No such file or directory"),
            prompt("second", "p2", mode="auto"),
            bash("ls"),
            bash("cat b", "cat: b: No such file or directory"),
            bash("cat c", "cat: c: No such file or directory"),
        ],
        entrypoint="cli",
        day="2026-12-06",
    )
    events = write(
        tmp_path / "e.jsonl",
        [
            failed(1, ts(6, 1), "p2", 1, 1),
            escaped(2, ts(6, 2), "p2", 2, "unchanged"),
            review(3, ts(6, 3), "p1", "human", "user", [(FINDING, "x", "P1"), (OTHER_FINDING, "y", "P2")]),
            # No transcript line and no mode in its event: no way of working on record.
            {**failed(4, ts(6, 4), "p9", 1, 1), "permission_mode": None},
        ],
    )
    store = tmp_path / "store"
    _ingest("--claude", logs, "--events", events, "--store", store)
    return store


def test_by_loop_counts_match_a_hand_count(tmp_path, capsys):
    store = _loop_store(tmp_path)
    from faildex.store import open_store

    db = open_store(store)
    try:
        rows = intents.by_loop(db)
    finally:
        db.close()
    assert list(rows) == ["in", "on", "out", "unknown"]
    assert rows["in"] == {"calls": 2, "failed": 1, "intents": 1, "caught": 0, "escaped": 0,
                          "pending": 0, "human": 2}
    assert rows["on"] == {"calls": 3, "failed": 2, "intents": 1, "caught": 0, "escaped": 1,
                          "pending": 0, "human": 0}
    assert rows["out"] == {"calls": 0, "failed": 0, "intents": 0, "caught": 0, "escaped": 0,
                           "pending": 0, "human": 0}
    assert rows["unknown"] == {"calls": 1, "failed": 0, "intents": 1, "caught": 0, "escaped": 0,
                               "pending": 1, "human": 0}
    code, out = _run(capsys, "report", "--repeats", "--by-loop", "--store", store)
    assert code == 0
    table = {line.split()[0]: line.split() for line in out.splitlines() if line.split()
             and line.split()[0] in rows}
    assert table["in"][1:4] == ["2", "1", "500.0"]
    assert table["on"][1:4] == ["3", "2", "666.7"]
    assert table["out"][1:4] == ["0", "0", "-"]
    assert table["unknown"][1:4] == ["1", "0", "0.0"]
    assert "The way of working is estimated from the logs; rates are per call." in out


# --- D5: a store with no failed instruction -----------------------------------------


def _no_intents(tmp_path: Path) -> Path:
    logs = tmp_path / "logs"
    claude(logs / "s.jsonl", "s", [bash("cat a", "cat: a: No such file or directory")])
    private = tmp_path / "store"
    _ingest("--claude", logs, "--store", private)
    return private


@pytest.mark.parametrize(
    "argv",
    [
        ["intent", "list"],
        ["intent", "show", "claude-code:a:b"],
        ["report", "--repeats", "--by-loop"],
    ],
)
def test_a_store_without_instructions_says_so_in_one_line(tmp_path, capsys, public_copy, argv):
    for store in (public_copy, _no_intents(tmp_path)):
        code, out = _run(capsys, *argv, "--store", store)
        assert (code, out) == (0, NO_INTENTS + "\n" + TRY_SCENARIO + "\n"), store


def test_repeats_of_commands_show_without_instructions(capsys, public_copy):
    # The public store holds other agents' sessions only: command repeats still show.
    code, out = _run(capsys, "report", "--repeats", "--store", public_copy)
    assert code == 0
    lines = out.splitlines()
    rg = next(line for line in lines if "rg: regex parse error:" in line)
    assert rg.split()[:2] == ["command", "session"] and rg.split()[3:5] == ["8", "7"]
    assert "No gate failures or findings are on record in this store." in lines


def test_no_repeat_at_all_is_one_line(tmp_path, capsys):
    code, out = _run(capsys, "report", "--repeats", "--store", _no_intents(tmp_path))
    assert (code, out) == (0, "No failure key was seen again.\n")


def test_korean_says_it_too(tmp_path, capsys, public_copy):
    code, out = _run(capsys, "--lang", "ko", "intent", "list", "--store", public_copy)
    assert code == 0 and out.strip() and out.strip() != NO_INTENTS


# --- D6: the earlier report outputs ------------------------------------------------


def test_the_earlier_report_outputs_are_unchanged(tmp_path, capsys):
    # Captured with the code before PR-D (the same store, hook log and options).
    from test_intent_ingest import _events, _logs

    store = tmp_path / "s"
    _ingest("--claude", _logs(tmp_path / "logs"), "--events", _events(tmp_path / "e.jsonl"),
            "--store", store)
    log = tmp_path / "hook.jsonl"
    log.write_text('{"ts": "2026-12-05T09:00:00Z", "event": "tool"}\n{"ts": "2026-12-06T09:00:00Z"}\n'
                   "not json\n", encoding="utf-8")
    want = json.loads((REPO / "tests" / "fixtures" / "report-before-repeats.json").read_text(encoding="utf-8"))
    for lang in ("en", "ko"):
        for name, argv in {
            "plain": [],
            "split": ["--split", "2026-12-06"],
            "key": ["--split", "2026-12-06", "--key", "no such file"],
            "hook-log": ["--split", "2026-12-06", "--hook-log", log],
        }.items():
            code, out = _run(capsys, "--lang", lang, "report", "--store", store, *argv)
            assert (code, out) == (0, want[f"{lang} {name}"]), (lang, name)


@pytest.mark.parametrize(
    "argv",
    [
        ["report", "--by-loop"],
        ["report", "--all"],
        ["report", "--repeats", "--split", "2026-12-06"],
        ["report", "--repeats", "--key", ""],  # given, even if empty
        ["intent", "list", "--events", "e.jsonl"],
        ["intent", "recent", "--events", "e.jsonl"],
        ["intent", "show", "claude-code:a:b", "--claude", "logs"],
    ],
)
def test_options_that_do_not_go_together_are_usage_errors(tmp_path, argv):
    with pytest.raises(SystemExit) as done:
        main([*argv, "--store", str(tmp_path / "s")] if "recent" not in argv else argv)
    assert done.value.code == 2


# --- D7: a finding's text comes from the event log ---------------------------------


def test_without_the_event_log_a_finding_shows_its_key(tmp_path, capsys):
    store, events = _chain_store(tmp_path)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)  # no log at home
    assert code == 0
    assert f"[P1] {FINDING}" in out and "say why" not in out
    home_log = Path.home() / ".faildex" / "events.jsonl"
    home_log.parent.mkdir(parents=True, exist_ok=True)
    events.rename(home_log)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)  # the default log
    assert code == 0 and "[P1] say why the table changed" in out
    for row in query(store, "MATCH (n) RETURN properties(n) AS p"):
        for value in row["p"].values():
            assert "say why" not in str(value) and "check the totals" not in str(value)


def test_a_named_event_log_that_is_missing_is_refused(tmp_path, capsys):
    store, _ = _chain_store(tmp_path)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store,
                     "--events", tmp_path / "none.jsonl")
    assert code == 1 and "not found" in out


def _text_store(tmp_path: Path, findings: list) -> tuple[Path, list]:
    """p1 reviewed several times with the finding `FINDING`; `findings` gives each
    review's text (None: recorded without text, as `--same-as` does)."""
    events = [failed(1, ts(6), "p1", 1, 1)]
    for n, text in enumerate(findings, start=2):
        events.append(review(n, ts(6, n), "p1", "human", "user", [(FINDING, text, "P1")]))
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "all.jsonl", events), "--store", store)
    return store, events


@pytest.mark.parametrize(
    "texts, drop, want",
    [
        ([None, "the later text"], None, "the later text"),  # the first has no text
        (["the first text", "the later text"], 1, "the later text"),  # the first is gone
        (["   ", "the later text"], None, "the later text"),  # blanks are no text
        (["  \t ", None], None, FINDING),  # nothing to show but the key
    ],
)
def test_a_finding_s_text_is_the_first_one_the_log_still_has(tmp_path, capsys, texts, drop, want):
    store, events = _text_store(tmp_path, texts)
    log = write(tmp_path / "now.jsonl", [e for i, e in enumerate(events) if i != drop])
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store, "--events", log)
    assert code == 0
    assert f"[P1] {want}" in out


def test_pick_text_follows_the_contract_order():
    from faildex.eventlog import pick_text

    texts = {("e1", FINDING): "", ("e2", OTHER_FINDING): "other", ("e3", FINDING): "third",
             ("e4", FINDING): "fourth"}
    assert pick_text(texts, "e1", FINDING) == "third"
    assert pick_text(texts, "e4", FINDING) == "fourth"
    assert pick_text(texts, "gone", FINDING) == "third"
    assert pick_text(texts, "e1", "0" * 16) is None


# --- D8: recent instruction ids from the current folder's log ----------------------


def _log_in(path: Path, session: str, items: list, cwd: Path, day: str) -> Path:
    """A Claude Code log whose lines name the folder it ran in, as Claude Code writes."""
    claude(path, session, items, day=day)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for line in lines:
        if line.get("type") in ("user", "assistant"):
            line["cwd"] = str(cwd)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def test_recent_lists_the_latest_log_s_instruction_ids_without_text(tmp_path, capsys, monkeypatch):
    work = tmp_path / "work_dir.v2"
    work.mkdir()
    monkeypatch.chdir(work)
    folder = intents.project_folder(work)
    old = _log_in(folder / "old.jsonl", "old-session", [prompt("an older secret", "o1"), bash("ls")],
                  work, "2026-12-01")
    new = _log_in(
        folder / "new.jsonl",
        SESSION,
        [prompt("first secret words", "n1"), bash("ls"), prompt("second secret words", "n2"), bash("pwd")],
        work,
        "2026-12-06",
    )
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))
    code, out = _run(capsys, "intent", "recent")
    assert code == 0
    ids = re.findall(r"claude-code:[^\s:]+:[^\s]+", out)
    assert ids == [intent("n2"), intent("n1")]
    assert "secret" not in out and "old-session" not in out
    code, out = _run(capsys, "intent", "recent", "--top", "1")
    assert re.findall(r"claude-code:[^\s:]+:[^\s]+", out) == [intent("n2")]


def test_recent_reads_only_logs_that_ran_in_this_folder(tmp_path, capsys, monkeypatch):
    # Two folders whose names Claude Code files under the same project folder.
    dotted, underscored = tmp_path / "project.a", tmp_path / "project_a"
    dotted.mkdir()
    underscored.mkdir()
    shared = tmp_path / "logs"
    mine = _log_in(shared / "a.jsonl", "dotted-session", [prompt("x", "d1"), bash("ls")], dotted, "2026-12-05")
    theirs = _log_in(shared / "b.jsonl", "underscored-session", [prompt("y", "u1"), bash("ls")],
                     underscored, "2026-12-06")
    os.utime(mine, (1_000_000, 1_000_000))
    os.utime(theirs, (2_000_000, 2_000_000))  # the newer one is the other folder's
    monkeypatch.chdir(dotted)
    code, out = _run(capsys, "intent", "recent", "--claude", shared)
    assert code == 0 and "claude-code:dotted-session:d1" in out and "underscored" not in out
    monkeypatch.chdir(underscored)
    code, out = _run(capsys, "intent", "recent", "--claude", shared)
    assert code == 0 and "claude-code:underscored-session:u1" in out and "dotted" not in out
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    code, out = _run(capsys, "intent", "recent", "--claude", shared)
    assert code == 1 and "no Claude Code log" in out


def test_the_project_folder_name_of_a_path():
    assert intents.project_folder(Path("/x/project.a_b-c")).name.endswith("-x-project-a-b-c")


def test_recent_with_no_log_for_this_folder_says_so(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out = _run(capsys, "intent", "recent")
    assert code == 1 and "no Claude Code log" in out


# --- review round 1 ----------------------------------------------------------------


def test_a_finding_s_first_seen_is_its_earliest_intent_ts(tmp_path):
    # The instruction's own time (its gate failure, day 1) is earlier than the time the
    # review gives it (day 3): the finding is first seen on day 3 (N3).
    events = [failed(1, ts(1), "p1", 1, 1),
              review(2, ts(4), "p1", "human", "user", [(FINDING, "x", "P1")], intent_ts=ts(3)),
              review(3, ts(5), "p2", "human", "user", [(FINDING, "x", "P1")], intent_ts=ts(5))]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    from faildex.store import open_store

    db = open_store(store)
    try:
        row = next(r for r in intents.repeats(db) if r["kind"] == "finding")
    finally:
        db.close()
    assert row["first"] == "2026-12-03"


OTHER_PROJECT = "0f0f0f0f0f0f"


def _two_project_store(tmp_path: Path) -> Path:
    """One finding adopted as `example-recovery` in two projects; p1 and p2 raised it."""
    events = [
        failed(1, ts(1), "p1", 1, 1),
        review(2, ts(1, 1), "p1", "human", "user", [(FINDING, "x", "P1")]),
        review(3, ts(2, 1), "p2", "human", "user", [(FINDING, "x", "P1")]),
        trusted(4, ts(3), gate="example-recovery", finding=FINDING, replay="none"),
        {**trusted(5, ts(3, 1), gate="example-recovery", finding=FINDING, replay="none"),
         "project": OTHER_PROJECT},
    ]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    return store


def test_gates_of_the_same_name_in_two_projects_stay_two(tmp_path, capsys):
    store = _two_project_store(tmp_path)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0
    adopted = out.split("Gates adopted from these findings")[1]
    assert "example-recovery (a1b2c3d4e5f6)" in adopted and f"example-recovery ({OTHER_PROJECT})" in adopted
    code, out = _run(capsys, "report", "--repeats", "--store", store)
    row = next(line for line in out.splitlines() if FINDING in line)
    # In gate key order: the project hash comes first in the key.
    assert f"gate example-recovery ({OTHER_PROJECT}), example-recovery (a1b2c3d4e5f6)" in row


def test_later_instructions_do_not_count_as_earlier(tmp_path, capsys):
    events = [failed(1, ts(1), "pa", 1, 1), failed(2, ts(1), "pb", 1, 1),  # the same time
              failed(3, ts(2), "pc", 1, 1)]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    want = {"pa": 0, "pb": 1, "pc": 2}  # ties go by instruction id
    for prompt_id, count in want.items():
        _, out = _run(capsys, "intent", "show", intent(prompt_id), "--store", store)
        assert f"earlier instructions with the same failure: {count}" in out, prompt_id


def test_a_person_and_a_review_raising_one_key_in_one_instruction_count_once(tmp_path):
    events = [review(1, ts(1), "p1", "human", "user", [(FINDING, "x", "P1")]),
              review(2, ts(1, 1), "p1", "agent", "codex", [(FINDING, "x", "P2")])]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    from faildex.store import open_store

    db = open_store(store)
    try:
        row = next(r for r in intents.repeats(db) if r["kind"] == "finding")
    finally:
        db.close()
    assert (row["seen"], row["repeats"], row["human"], row["review_caught"]) == (1, 0, 1, 0)


def test_a_wide_chain_has_no_repeats_and_no_gaps_from_one_query(tmp_path, monkeypatch):
    other_sig = "readme-ko exited 2"
    events = [
        failed(1, ts(6), "p1", 1, 1), failed(2, ts(6, 1), "p1", 2, 2, sig=other_sig),
        failed(3, ts(6, 2), "p1", 1, 1, gate="lint", sig="lint exited 1"),
        failed(4, ts(6, 3), "p1", 2, 2, gate="lint", sig="lint exited 2"),
        review(5, ts(6, 4), "p1", "human", "user", [(FINDING, "x", "P1"), (OTHER_FINDING, "y", "P2")]),
        review(6, ts(6, 5), "p1", "agent", "codex", [(FINDING, "x", "P2")]),
        trusted(7, ts(7), gate="g1", finding=FINDING, replay="none"),
        trusted(8, ts(7, 1), gate="g2", finding=FINDING, replay="none"),
        trusted(9, ts(7, 2), gate="g3", finding=OTHER_FINDING, replay="none"),
    ]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    from faildex.store import open_store

    db = _Counting(open_store(store))
    try:
        found = intents.chain(db, intent("p1"))
    finally:
        db.close()
    assert db.runs == 1
    assert [(g["gate"], [s["sig"] for s in g["sigs"]]) for g in found["gates"]] == [
        ("lint", ["lint exited 1", "lint exited 2"]), ("readme-ko", [other_sig, SIG])]
    assert [(r["kind"], [f["key"] for f in r["findings"]]) for r in found["reviews"]] == [
        ("human", sorted([FINDING, OTHER_FINDING])), ("agent", [FINDING])]
    assert [(a["gate"], a["finding"]) for a in found["adopted"]] == [
        ("g1", FINDING), ("g2", FINDING), ("g3", OTHER_FINDING)]


def test_korean_output_of_show_and_repeats(tmp_path, capsys):
    store, events = _chain_store(tmp_path)
    code, out = _run(capsys, "--lang", "ko", "intent", "show", intent("p1"), "--store", store,
                     "--events", events)
    assert code == 0 and "명령 실패 (2)" in out and "알림: 전달됨" in out
    code, out = _run(capsys, "--lang", "ko", "report", "--repeats", "--all", "--by-loop", "--store", store)
    assert code == 0 and "게이트" in out and "방식은 기록에서 추정한 분류" in out


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_table_headings_keep_two_spaces_between_columns(tmp_path, capsys, lang):
    store = _loop_store(tmp_path)
    code, out = _run(capsys, "--lang", lang, "report", "--repeats", "--all", "--by-loop", "--store", store)
    assert code == 0
    lines = out.splitlines()
    repeats_head = lines[0]
    loop_head = lines[lines.index("") + 1]
    assert len(re.split(r" {2,}", repeats_head.strip())) == 6, repeats_head
    assert len(re.split(r" {2,}", loop_head.strip())) == 9, loop_head


def test_a_console_that_cannot_print_the_text_gets_a_stand_in(tmp_path, capsys, monkeypatch):
    import io
    import sys

    store, events = _chain_store(tmp_path)
    ascii_out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stdout", ascii_out)
    assert main(["intent", "list", "--store", str(store)]) == 0
    assert main(["--lang", "ko", "intent", "show", intent("p1"), "--store", str(store),
                 "--events", str(events)]) == 0
    assert main(["--lang", "ko", "report", "--repeats", "--by-loop", "--store", str(store)]) == 0


def test_a_damaged_graph_shows_dashes(tmp_path, capsys):
    store, _ = _chain_store(tmp_path)
    from faildex.store import write_store

    def damage(db):
        db.execute("MATCH (g:Gate) SET g.name = null")
        db.execute("MATCH (i:Intent) SET i.ts_source = 'weird'")
        db.execute("MATCH (f:GateFailure) SET f.status = null, f.attempts = null")
        db.commit()

    write_store(store, damage)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0 and "(-)" in out and "- (attempts -)" in out
    code, out = _run(capsys, "intent", "list", "--store", store)
    assert code == 0 and "gate failures: -: - (attempts -)" in out


def test_list_cuts_to_top_before_it_reads_the_rest(tmp_path, capsys):
    store = tmp_path / "store"
    events = [failed(n, ts(1 + n % 9, n), f"q{n:02d}", 1, 1) for n in range(1, 21)]
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    assert "LIMIT $top" in intents._LIST.split("OPTIONAL MATCH")[0]
    _, out = _run(capsys, "intent", "list", "--top", "3", "--store", store)
    ids = [line for line in out.splitlines() if line.startswith("claude-code:")]
    every = sorted(((e["ts"], intent(e["prompt_id"])) for e in events), reverse=True)
    assert ids == [i for _, i in every[:3]]


def test_reading_commands_leave_the_store_as_it_was(tmp_path, capsys):
    import hashlib

    store, events = _chain_store(tmp_path)

    def state():
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in sorted(store.rglob("*")) if p.is_file()}

    before = state()
    for argv in (["intent", "list"], ["intent", "show", intent("p1"), "--events", events],
                 ["report", "--repeats", "--all", "--by-loop"]):
        assert _run(capsys, *argv, "--store", store)[0] == 0
    assert state() == before


def test_the_mcp_help_names_the_intent_tool():
    from faildex.i18n import CATALOG

    for lang in ("en", "ko"):
        assert "intent" in CATALOG[lang]["cmd.mcp"] and "intent" in CATALOG[lang]["about.mcp"]


# --- review round 2 ----------------------------------------------------------------

CAT_ERR = "cat: missing.txt: No such file or directory"
GLOB_ERR = "(eval):1: no matches found: *.md"


def _other_sessions(out: str) -> list[tuple[int, int]]:
    """(failed in, got past it in) of each failed call `intent show` printed, in order."""
    found = re.findall(r"other sessions: failed in (\d+), got past it in (\d+)|other sessions: no record", out)
    return [(int(a), int(b)) if a else (0, 0) for a, b in found]


def _others_by_call(out: str) -> list[tuple[str, tuple[int, int]]]:
    """(command, (failed in, got past it in)) of each failed call `intent show` printed."""
    found = re.findall(
        r"^  - (\S+?): .*\n    .*other sessions: (?:failed in (\d+), got past it in (\d+)|no record)",
        out, re.MULTILINE,
    )
    return [(command, (int(a), int(b)) if a else (0, 0)) for command, a, b in found]


def test_a_subagent_s_failure_does_not_count_its_own_conversation(tmp_path, capsys):
    """A subagent's calls belong to the instruction that started it: its parent
    conversation and its sibling subagents are the instruction's own, not other sessions."""
    logs = tmp_path / "logs"
    claude(logs / f"{SESSION}.jsonl", SESSION,
           [prompt("go", "p1"), bash("cat missing.txt", CAT_ERR), bash("cat missing.txt")], day="2026-12-06")
    for agent in ("x1", "x2"):
        claude(logs / SESSION / "subagents" / f"agent-{agent}.jsonl", SESSION,
               [bash("cat missing.txt", CAT_ERR), bash("cat missing.txt")], agent_id=agent, prompt_id="p1",
               day="2026-12-06")
    store = tmp_path / "store"
    _ingest("--claude", logs, "--store", store)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0 and _others_by_call(out) == [("cat", (0, 0))] * 3
    claude(logs / "z.jsonl", "z", [bash("cat missing.txt", CAT_ERR)], day="2026-12-01")
    store = tmp_path / "store2"
    _ingest("--claude", logs, "--store", store)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0 and _others_by_call(out) == [("cat", (1, 0))] * 3


def _count_store(tmp_path: Path) -> Path:
    """p1 failed `cat missing.txt` and hit a glob that matched nothing; other sessions:
    - `a` failed `cat` and then ran it fine (a recovery),
    - `b` failed `cat`, and a later call of `cat` whose result came back first succeeded
      (parallel calls: no recovery, its result is dated before the failure),
    - `c` failed `cat` inside a compound line (a failure, but it proves no recovery),
    - `d` hit the same glob error with another command and then ran it fine (a shell
      error is one failure whatever the command),
    - the instruction's own subagent failed `cat` too (a call of the instruction, and
      not another session)."""
    logs = tmp_path / "logs"
    claude(logs / f"{SESSION}.jsonl", SESSION,
           [prompt("go", "p1"), bash("cat missing.txt", CAT_ERR), bash("ls *.md", GLOB_ERR)],
           day="2026-12-06")
    claude(logs / SESSION / "subagents" / "agent-x1.jsonl", SESSION, [bash("cat missing.txt", CAT_ERR)],
           agent_id="x1", prompt_id="p1", day="2026-12-06")
    claude(logs / "a.jsonl", "a", [bash("cat missing.txt", CAT_ERR), bash("cat missing.txt")], day="2026-12-01")
    claude(logs / "b.jsonl", "b",
           [bash("cat missing.txt", CAT_ERR, ts="2026-12-02T09:02:00.000Z"),
            bash("cat missing.txt", ts="2026-12-02T09:01:00.000Z")], day="2026-12-02")
    claude(logs / "c.jsonl", "c", [bash("cat missing.txt && ls", CAT_ERR), bash("cat missing.txt")],
           day="2026-12-03")
    claude(logs / "d.jsonl", "d", [bash("rm *.md", GLOB_ERR), bash("rm -f x")], day="2026-12-04")
    store = tmp_path / "store"
    _ingest("--claude", logs, "--store", store)
    return store


def test_a_success_whose_result_came_back_first_is_no_recovery(tmp_path, capsys):
    logs = tmp_path / "logs"
    claude(logs / f"{SESSION}.jsonl", SESSION, [prompt("go", "p1"), bash("cat missing.txt", CAT_ERR)],
           day="2026-12-06")
    claude(logs / "b.jsonl", "b",
           [bash("cat missing.txt", CAT_ERR, ts="2026-12-02T09:02:00.000Z"),
            bash("cat missing.txt", ts="2026-12-02T09:01:00.000Z")], day="2026-12-02")
    store = tmp_path / "store"
    _ingest("--claude", logs, "--store", store)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0 and _other_sessions(out) == [(1, 0)]


def test_intent_show_and_repeats_count_as_the_notice_does(tmp_path, capsys):
    """The same store, the same failure keys: `intent show` and `report --repeats` give the
    numbers the notice after a failed call (`hook._precedent`, from `insight.failures`)
    gives. Where the definitions differ on purpose:
    - "other sessions" are every session but the instruction's own and its subagents,
      later ones too; the notice, built when the call failed, knew only earlier ones;
    - "got past it" counts sessions; the notice's recovered counts failed calls;
    - `report --repeats` counts every session, the instruction's own included."""
    from faildex.adapters.claude_code import failed_call
    from faildex.hook import _precedent
    from faildex.insight import failures
    from faildex.normalize import NOMATCH_SIG
    from faildex.store import open_store

    store = _count_store(tmp_path)
    code, out = _run(capsys, "intent", "show", intent("p1"), "--store", store)
    assert code == 0
    db = open_store(store)
    try:
        want = []
        for line in ("cat missing.txt", "ls *.md"):
            record = failed_call(line, "Exit code 1\n" + (CAT_ERR if line.startswith("cat") else GLOB_ERR),
                                 SESSION)
            item = _precedent(db, record, 1)
            key = record.session_key  # as the store keys sessions: the agent first
            own = lambda stored, key=key: stored == key or stored.startswith(f"{key}/agent-")
            want.append((len(item.sessions), len({s for s in item.session_fixes if not own(s)})))
        cat_sig = failed_call("cat missing.txt", "Exit code 1\n" + CAT_ERR).error_sig
        every = {"cat": failures(db, "cat")[cat_sig], "zsh": failures(db)[NOMATCH_SIG]}
    finally:
        db.close()
    # a, b and c failed cat and a got past it; d hit the glob and got past it with rm.
    assert want == [(3, 1), (1, 1)]
    # The subagent's cat failure is the instruction's too, with the same other sessions.
    assert sorted(_others_by_call(out)) == [("cat", want[0]), ("cat", want[0]), ("ls", want[1])]
    code, out = _run(capsys, "report", "--repeats", "--all", "--store", store)
    rows = {line.split("  ")[-1].split("  [")[0].strip(): line.split() for line in out.splitlines()[1:-1]}
    assert rows[f"cat: {cat_sig}"][3] == str(len(every["cat"].sessions))  # every session
    assert rows[f"zsh: {NOMATCH_SIG}"][3] == str(len(every["zsh"].sessions))


def test_by_loop_counts_the_calls_report_counts(tmp_path):
    """`report` counts dated calls only (an undated one is told apart); `--by-loop`, the
    same calls, so its sample adds up to the report's."""
    from faildex.report import agents
    from faildex.store import open_store

    logs = tmp_path / "logs"
    path = claude(logs / f"{SESSION}.jsonl", SESSION,
                  [prompt("go", "p1"), bash("cat missing.txt", CAT_ERR), bash("ls"), bash("pwd", "boom")],
                  day="2026-12-06")
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for line in lines[-2:]:  # the last call (its use and its result) has no time
        line.pop("timestamp", None)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    store = tmp_path / "store"
    _ingest("--claude", logs, "--store", store)
    db = open_store(store)
    try:
        undated = next(iter(db.execute("MATCH (c:Call) WHERE c.ts IS NULL RETURN count(c) AS n")))["n"]
        reported = [sum(v[n] for v in agents(db).values()) for n in (1, 2)]
        looped = intents.by_loop(db)
    finally:
        db.close()
    assert undated == 1
    assert [sum(r[k] for r in looped.values()) for k in ("calls", "failed")] == reported


def test_earlier_gate_failures_are_the_index_s_earlier_records(tmp_path, capsys):
    """`intent show`'s earlier instructions with the same gate failure are the records the
    Stop hook's index keeps for that gate and signature, before the instruction (the index
    keeps the latest GATE_RECORDS of them; here fewer)."""
    from faildex.index import gate_records
    from faildex.store import open_store

    events = [failed(1, ts(1), "pa", 1, 1), failed(2, ts(1), "pb", 1, 1), failed(3, ts(2), "pc", 1, 1),
              {**failed(4, ts(1), "pz", 1, 1), "project": OTHER_PROJECT}]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    db = open_store(store)
    try:
        records = gate_records(db)["a1b2c3d4e5f6:readme-ko"][SIG]
    finally:
        db.close()
    for prompt_id in ("pa", "pb", "pc"):
        mine = next(r for r in records if r["intent"] == intent(prompt_id))
        earlier = [r for r in records if (r["ts"], r["intent"]) < (mine["ts"], mine["intent"])]
        _, out = _run(capsys, "intent", "show", intent(prompt_id), "--store", store)
        assert f"earlier instructions with the same failure: {len(earlier)}" in out, prompt_id


@pytest.mark.parametrize(
    "sig",
    ["no matches found: <glob>", "(eval):1: no matches found: *.py", "zsh:<n>: no matches found: <path>*",
     "ZSH:3: No Matches Found: x", "=<word> not found", "(eval):1: ==== not found", "zsh: =x not found",
     "no matches found", "cat: x: no such file", "(eval):1: ==== not found extra"],
)
def test_the_graph_s_shell_error_patterns_agree_with_python_s(tmp_path, sig):
    import relate

    from faildex.normalize import is_equals_sig, is_nomatch_sig

    db = relate.connect(str(tmp_path / "re"))
    try:
        row = next(iter(db.execute(
            "RETURN $sig =~ $nomatch AS nomatch, $sig =~ $equals AS equals",
            {"sig": sig, "nomatch": intents.NOMATCH_RE, "equals": intents.EQUALS_RE},
        )))
    finally:
        db.close()
    assert (row["nomatch"], row["equals"]) == (is_nomatch_sig(sig), is_equals_sig(sig))


def test_a_folder_named_in_another_case_is_the_same_folder(tmp_path, capsys, monkeypatch):
    real = tmp_path / "CaseDir"
    real.mkdir()
    if not (tmp_path / "casedir").exists():
        pytest.skip("this file system tells case apart")
    shared = tmp_path / "logs"
    _log_in(shared / "a.jsonl", "case-session", [prompt("x", "k1"), bash("ls")], tmp_path / "casedir",
            "2026-12-06")
    monkeypatch.chdir(real)
    assert intents.same_folder(str(tmp_path / "casedir"), str(real))
    code, out = _run(capsys, "intent", "recent", "--claude", shared)
    assert code == 0 and "claude-code:case-session:k1" in out


def test_a_log_whose_folder_cannot_be_a_path_is_skipped(tmp_path, capsys, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    shared = tmp_path / "logs"
    good = _log_in(shared / "a.jsonl", "good-session", [prompt("x", "g1"), bash("ls")], work, "2026-12-05")
    bad = _log_in(shared / "b.jsonl", "bad-session", [prompt("y", "b1"), bash("ls")], work, "2026-12-06")
    bad.write_text(bad.read_text(encoding="utf-8").replace(json.dumps(str(work)), json.dumps(f"{work}\x00x")),
                   encoding="utf-8")
    os.utime(good, (1_000_000, 1_000_000))
    os.utime(bad, (2_000_000, 2_000_000))
    monkeypatch.chdir(work)
    assert intents.ran_in(bad, work) is False
    assert intents.same_folder(f"{work}\x00x", str(work)) is False
    code, out = _run(capsys, "intent", "recent", "--claude", shared)
    assert code == 0 and "claude-code:good-session:g1" in out


def test_gate_failures_of_one_name_in_two_projects_are_two_rows(tmp_path, capsys):
    other = {"project": OTHER_PROJECT}
    events = [
        failed(1, ts(1), "p1", 1, 1), {**failed(2, ts(1, 1), "q1", 1, 1), **other},
        failed(3, ts(2), "p2", 1, 1), {**failed(4, ts(2, 1), "q2", 1, 1), **other},
    ]
    store = tmp_path / "store"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    code, out = _run(capsys, "report", "--repeats", "--store", store)
    assert code == 0
    gates = [line for line in out.splitlines() if SIG in line]
    assert len(gates) == 2
    # In gate key order, the project hash first in the key.
    assert f"readme-ko ({OTHER_PROJECT}): {SIG}" in gates[0]
    assert f"readme-ko (a1b2c3d4e5f6): {SIG}" in gates[1]


@pytest.mark.parametrize(
    "argv",
    [
        ["intent", "show", "claude-code:a:b", "--top", "3", "--store", "s"],
        ["intent", "recent", "--store", "s"],
        ["intent", "list", ""],  # an id given, even if empty
        ["intent", "recent", ""],
    ],
)
def test_an_option_the_action_does_not_use_is_a_usage_error(argv):
    with pytest.raises(SystemExit) as done:
        main(argv)
    assert done.value.code == 2


def test_the_chain_query_in_the_schema_doc_runs(tmp_path):
    store, _ = _chain_store(tmp_path)
    doc = (REPO / "docs" / "schema.md").read_text(encoding="utf-8")
    cypher = re.search(r"```cypher\n(.*?)```", doc, re.DOTALL).group(1)
    [row] = query(store, cypher, id=intent("p1"))
    assert row["loop"] == "in"
    assert [c["noticed"] for c in row["calls"] if c["command"] == "cat"] == [True]
    assert row["gates"] == [{"gate": "readme-ko", "status": "caught", "attempts": 1}]
