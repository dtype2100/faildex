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


@pytest.mark.parametrize(
    "argv",
    [
        ["intent", "list"],
        ["intent", "show", "claude-code:a:b"],
        ["report", "--repeats"],
        ["report", "--repeats", "--by-loop"],
    ],
)
def test_a_store_without_instructions_says_so_in_one_line(tmp_path, capsys, public_copy, argv):
    logs = tmp_path / "logs"
    claude(logs / "s.jsonl", "s", [bash("cat a", "cat: a: No such file or directory")])
    private = tmp_path / "store"
    _ingest("--claude", logs, "--store", private)
    for store in (public_copy, private):
        code, out = _run(capsys, *argv, "--store", store)
        assert (code, out) == (0, NO_INTENTS + "\n"), store


def test_korean_says_it_too(tmp_path, capsys, public_copy):
    code, out = _run(capsys, "--lang", "ko", "intent", "list", "--store", public_copy)
    assert code == 0 and out.strip() and out.strip() != NO_INTENTS


# --- D6: the earlier report outputs ------------------------------------------------


def test_the_earlier_report_outputs_are_unchanged(tmp_path, capsys):
    from test_intent_ingest import _events, _logs

    store = tmp_path / "s"
    _ingest("--claude", _logs(tmp_path / "logs"), "--events", _events(tmp_path / "e.jsonl"),
            "--store", store)
    want = json.loads((REPO / "tests" / "fixtures" / "report-before-repeats.json").read_text(encoding="utf-8"))
    for lang in ("en", "ko"):
        for name, argv in {
            "plain": [],
            "split": ["--split", "2026-12-06"],
            "key": ["--split", "2026-12-06", "--key", "no such file"],
        }.items():
            code, out = _run(capsys, "--lang", lang, "report", "--store", store, *argv)
            assert (code, out) == (0, want[f"{lang} {name}"]), (lang, name)


@pytest.mark.parametrize("argv", [["--by-loop"], ["--all"], ["--repeats", "--split", "2026-12-06"]])
def test_repeat_options_go_with_repeats_alone(tmp_path, capsys, argv):
    with pytest.raises(SystemExit) as done:
        main(["report", *argv, "--store", str(tmp_path / "s")])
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


# --- D8: recent instruction ids from the current folder's log ----------------------


def _project_folder(cwd: Path) -> Path:
    name = re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))
    return Path.home() / ".claude" / "projects" / name


def test_recent_lists_the_latest_log_s_instruction_ids_without_text(tmp_path, capsys, monkeypatch):
    work = tmp_path / "work_dir.v2"
    work.mkdir()
    monkeypatch.chdir(work)
    folder = _project_folder(work)
    old = claude(folder / "old.jsonl", "old-session",
                 [prompt("an older secret", "o1"), bash("ls")], day="2026-12-01")
    new = claude(
        folder / "new.jsonl",
        SESSION,
        [prompt("first secret words", "n1"), bash("ls"), prompt("second secret words", "n2"),
         bash("pwd")],
        day="2026-12-06",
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


def test_recent_with_no_log_for_this_folder_says_so(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out = _run(capsys, "intent", "recent")
    assert code == 1 and "no Claude Code log" in out


def test_the_chain_query_in_the_schema_doc_runs(tmp_path):
    store, _ = _chain_store(tmp_path)
    doc = (REPO / "docs" / "schema.md").read_text(encoding="utf-8")
    cypher = re.search(r"```cypher\n(.*?)```", doc, re.DOTALL).group(1)
    [row] = query(store, cypher, id=intent("p1"))
    assert row["loop"] == "in"
    assert [c["noticed"] for c in row["calls"] if c["command"] == "cat"] == [True]
    assert row["gates"] == [{"gate": "readme-ko", "status": "caught", "attempts": 1}]
