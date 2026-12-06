"""`faildex ingest` with the event log (B4 split loads, B8 unchanged outputs, B10 where
the events come from). Synthetic logs and events only."""

import json
import shutil
from pathlib import Path

import pytest
from autolog import bash, claude, prompt
from eventfix import (
    SESSION,
    SIG,
    caught,
    escaped,
    failed,
    intent,
    nodes,
    notice,
    query,
    review,
    snapshot,
    trusted,
    write,
)

from faildex import index, schema
from faildex.cli import main

REPO = Path(__file__).resolve().parents[1]


def ts(minute: int, second: int = 0) -> str:
    return f"2026-12-06T10:{minute:02d}:{second:02d}Z"


def _logs(root: Path) -> Path:
    claude(
        root / f"{SESSION}.jsonl",
        SESSION,
        [
            prompt("fix the readme", "p1", mode="default"),
            bash("git status"),
            bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
            prompt("again", "p2", mode="auto"),
            bash("ls"),
            bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
        ],
        entrypoint="cli",
        day="2026-12-06",
    )
    claude(
        root / "other.jsonl",
        "other-session",
        [bash("cat missing.txt", "cat: missing.txt: No such file or directory")],
        day="2026-12-05",
    )
    return root


def _events(path: Path) -> Path:
    return write(
        path,
        [
            failed(1, ts(1), "p1", 1, 1),
            caught(2, ts(2), "p1", 2, 2, fixed_paths=["README.ko.md", "docs/a.md"]),
            failed(3, ts(3), "p2", 1, 1),
            escaped(4, ts(4), "p2", 2, "unchanged"),
            failed(5, ts(5), "p9", 1, 1),  # an instruction no transcript holds
            notice(6, ts(1), "p1", f"toolu_{SESSION}-main-1"),
            review(7, ts(6), "p2", "human", "user", [("0123456789abcdef", "say how", "correction")]),
            trusted(8, ts(7), gate="example-recovery", finding="0123456789abcdef", replay="none"),
        ],
    )


def _ingest(*argv):
    assert main(["ingest", *[str(a) for a in argv]]) == 0


# --- B4: split loads keep what each source gave -------------------------------------


def test_events_alone_after_the_logs_keep_what_the_logs_gave(tmp_path):
    logs, events, store = _logs(tmp_path / "logs"), _events(tmp_path / "e.jsonl"), tmp_path / "s"
    _ingest("--claude", logs, "--store", store)
    before = nodes(store, "Intent")
    _ingest("--events", events, "--store", store)
    after = nodes(store, "Intent")
    for iid in (intent("p1"), intent("p2")):
        for key in ("kind", "prompt_sha256", "source_path", "source_line", "entrypoint",
                    "permission_mode", "ts", "prefix_match", "loop_config"):
            assert after[iid][key] == before[iid][key], (iid, key)
    rels = query(store, "MATCH (i:Intent)-[:WORKED_IN]->(l) RETURN i.id AS i, l.id AS l")
    assert {r["i"]: r["l"] for r in rels} == {intent("p1"): "in", intent("p2"): "on"}
    has = query(store, "MATCH (:Session)-[:HAS_INTENT]->(i) RETURN i.id AS i")
    assert {r["i"] for r in has} == {intent("p1"), intent("p2")}
    during = query(store, "MATCH (c:Call)-[:DURING]->(i) RETURN i.id AS i")
    assert sorted(r["i"] for r in during) == [intent("p1"), intent("p2")]
    assert after[intent("p9")]["kind"] == "unknown"  # made from its events alone


def test_events_first_then_logs_then_a_full_ingest_is_a_full_ingest(tmp_path, _isolated_home):
    home = _isolated_home
    logs = _logs(home / ".claude" / "projects")
    events = _events(home / ".faildex" / "events.jsonl")
    _ingest("--store", tmp_path / "full")
    want = snapshot(tmp_path / "full")
    split = tmp_path / "split"
    _ingest("--events", events, "--store", split)
    _ingest("--claude", logs, "--store", split)
    _ingest("--store", split)
    assert snapshot(split) == want


# --- B8: the outputs that were there before do not change --------------------------


def _outputs(store: Path, out: Path, capsys) -> dict:
    found = {}
    for name, argv in {
        "rules": ["rules", "--store", store],
        "check": ["check", "cat missing.txt", "--store", store],
        "eval": ["eval", "--store", store],
        "report": ["report", "--store", store],
        "export-web": ["export-web", "--store", store, "--out", out],
        "demo": ["demo"],
    }.items():
        code = main([str(a) for a in argv])
        found[name] = (code, capsys.readouterr().out)
    found["export-web file"] = out.read_text(encoding="utf-8")
    return found


def test_adding_the_event_log_changes_no_earlier_output(tmp_path, capsys, public_copy):
    logs = _logs(tmp_path / "logs")
    store, out = tmp_path / "store", tmp_path / "site.json"
    # Before this feature: the calls only, through the single write path of old.
    from faildex.adapters.claude_code import read_dir
    from faildex.store import write_store

    records = list(read_dir(logs))

    def old(db):
        schema.ingest(db, records, local_paths=True)
        db.commit()

    write_store(store, old)
    before = _outputs(store, out, capsys)
    sigs_before = query(store, "MATCH (e:ErrorSig) RETURN e.sig AS s, e.kind AS k ORDER BY s")
    shutil.rmtree(store)
    _ingest("--claude", logs, "--events", _events(tmp_path / "e.jsonl"), "--store", store)
    capsys.readouterr()
    assert nodes(store, "GateFailure")  # the events are in
    after = _outputs(store, out, capsys)
    assert after == before
    sigs_after = query(store, "MATCH (e:ErrorSig) RETURN e.sig AS s, e.kind AS k ORDER BY s")
    assert [r for r in sigs_after if r["s"] != SIG] == sigs_before


def test_the_public_store_path_makes_no_new_constraint():
    assert schema.KEYS == {"Session": "id", "Call": "id", "Command": "template", "ErrorSig": "sig"}
    committed = (REPO / "store" / ".cypherlite" / "schema" / "schema.cypher").read_text()
    for label in ("Intent", "Gate", "Finding", "LoopStyle"):
        assert label not in committed


def test_new_pointers_stay_out_of_a_shared_store(tmp_path):
    import relate

    from faildex.eventlog import read_events
    from faildex.projection import write as project

    events = read_events(
        write(
            tmp_path / "e.jsonl",
            [review(1, ts(1), "a", "human", "user", [("0123456789abcdef", "x", "P1")],
                    source="/home/someone/log.jsonl:3")],
        )
    )
    db = relate.connect(str(tmp_path / "shared"))
    with pytest.raises(ValueError, match="local path"):
        project(db, [], None, events)
    project(db, [], None, events, local_paths=True)


# --- B10: where the events come from -----------------------------------------------


def test_a_full_ingest_reads_the_default_event_log(_isolated_home, tmp_path, capsys):
    _logs(_isolated_home / ".claude" / "projects")
    events = _events(_isolated_home / ".faildex" / "events.jsonl")
    _ingest()
    out = capsys.readouterr().out
    assert f"found {events}" in out and "events 8" in out
    store = _isolated_home / ".faildex" / "store"
    assert intent("p9") in nodes(store, "Intent")


def test_no_event_log_is_no_error(_isolated_home, capsys):
    _logs(_isolated_home / ".claude" / "projects")
    _ingest()
    out = capsys.readouterr().out
    assert "events" not in out


def test_only_an_event_log_in_the_default_folders_is_enough(_isolated_home, capsys):
    _events(_isolated_home / ".faildex" / "events.jsonl")
    _ingest()
    assert intent("p9") in nodes(_isolated_home / ".faildex" / "store", "Intent")


def test_events_alone_read_nothing_else_and_keep_the_hints(_isolated_home, tmp_path, capsys):
    from faildex import hints

    _logs(_isolated_home / ".claude" / "projects")
    store = _isolated_home / ".faildex" / "store"
    _ingest()
    calls = query(store, "MATCH (c:Call) RETURN count(c) AS n")
    kept = hints.load(store.resolve())["hints"]
    _logs(_isolated_home / ".claude" / "projects" / "more")  # new logs, not to be read
    capsys.readouterr()
    _ingest("--events", _events(tmp_path / "e.jsonl"))
    assert "found" not in capsys.readouterr().out
    assert query(store, "MATCH (c:Call) RETURN count(c) AS n") == calls
    data = hints.load(store.resolve())
    assert data["hints"] == kept and data["complete"]
    assert hints.usable(store.resolve(), index.fingerprint(store)) == kept


def test_a_missing_or_folder_event_log_given_by_name_is_refused(tmp_path, capsys):
    assert main(["ingest", "--events", str(tmp_path / "none.jsonl"), "--store", str(tmp_path / "s")]) == 1
    assert "not found" in capsys.readouterr().out
    assert main(["ingest", "--events", str(tmp_path), "--store", str(tmp_path / "s")]) == 1
    assert "not a file" in capsys.readouterr().out


def test_the_background_refresh_reads_the_event_log(_isolated_home, tmp_path):
    _logs(_isolated_home / ".claude" / "projects")
    _events(_isolated_home / ".faildex" / "events.jsonl")
    import os
    import time

    from faildex import refresh

    store = tmp_path / "s"
    state, log = refresh.paths(store)
    state.mkdir()
    (state / "lock").write_text(f"{os.getpid()} {time.time():.0f}\n")
    _ingest("--store", store, "--refreshing")  # the ingest a hook's refresh starts
    assert "end exit=0" in log.read_text()
    assert intent("p9") in nodes(store, "Intent")
    assert query(store, "MATCH (c:Call {noticed: true}) RETURN c.tool_use_id AS t") == [
        {"t": f"toolu_{SESSION}-main-1"}
    ]


# --- review round 1: an instruction's time does not depend on the load order -------


def _timeless_logs(root: Path) -> Path:
    """p1's instruction line has no time; its failed call is later than its events."""
    path = claude(
        root / f"{SESSION}.jsonl",
        SESSION,
        [prompt("go", "p1", mode="default"),
         bash("cat a", "cat: a: No such file or directory", ts="2026-12-06T11:00:00.000Z")],
    )
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for line in lines:
        if line.get("promptId") and isinstance(line.get("message", {}).get("content"), str):
            del line["timestamp"]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return root


@pytest.mark.parametrize("order", ["together", "events then logs", "logs then events"])
def test_an_instructions_time_is_the_same_whatever_the_load_order(tmp_path, order):
    logs = _timeless_logs(tmp_path / "logs")
    events = write(tmp_path / "e.jsonl", [failed(1, ts(1), "p1", 1, 1)])
    store = tmp_path / "s"
    if order == "together":
        _ingest("--claude", logs, "--events", events, "--store", store)
    elif order == "events then logs":
        _ingest("--events", events, "--store", store)
        _ingest("--claude", logs, "--store", store)
    else:
        _ingest("--claude", logs, "--store", store)
        assert nodes(store, "Intent")[intent("p1")]["ts_source"] == "call"
        _ingest("--events", events, "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["ts"], found["ts_source"]) == (ts(1), "event")
    assert found["kind"] == "typed"


def test_a_line_time_beats_event_and_call_times(tmp_path):
    logs = _logs(tmp_path / "logs")
    store = tmp_path / "s"
    _ingest("--events", _events(tmp_path / "e.jsonl"), "--store", store)
    _ingest("--claude", logs, "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["ts"], found["ts_source"]) == ("2026-12-06T08:00:00Z", "line")


# --- review round 2: no instruction line at all, and a stored time of no source ----


def _lineless_logs(root: Path) -> Path:
    """p1's failed call (11:00) carries its promptId, but no instruction line is kept."""
    path = claude(
        root / f"{SESSION}.jsonl",
        SESSION,
        [prompt("go", "p1", mode="default"),
         bash("cat a", "cat: a: No such file or directory", ts="2026-12-06T11:00:00.000Z")],
    )
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    kept = [line for line in lines
            if not (line.get("promptId") and isinstance(line.get("message", {}).get("content"), str))]
    path.write_text("".join(json.dumps(line) + "\n" for line in kept), encoding="utf-8")
    return root


@pytest.mark.parametrize("order", ["together", "events then logs", "logs then events"])
def test_without_an_instruction_line_the_event_time_wins_whatever_the_order(tmp_path, order):
    logs = _lineless_logs(tmp_path / "logs")
    events = write(tmp_path / "e.jsonl", [failed(1, ts(1), "p1", 1, 1)])
    store = tmp_path / "s"
    if order == "together":
        _ingest("--claude", logs, "--events", events, "--store", store)
    elif order == "events then logs":
        _ingest("--events", events, "--store", store)
        _ingest("--claude", logs, "--store", store)
    else:
        _ingest("--claude", logs, "--store", store)
        found = nodes(store, "Intent")[intent("p1")]
        assert (found["ts"], found["ts_source"]) == ("2026-12-06T11:00:00Z", "call")
        _ingest("--events", events, "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["ts"], found["ts_source"], found["kind"]) == (ts(1), "event", "unknown")


def _forget_sources(store: Path) -> None:
    """An Intent written before `ts_source` existed: the same node without it."""
    from faildex.store import write_store

    def forget(db):
        db.execute("MATCH (i:Intent) SET i.ts_source = null")
        db.commit()

    write_store(store, forget)
    assert all("ts_source" not in props for props in nodes(store, "Intent").values())


def test_a_stored_line_time_of_no_source_is_kept_by_an_events_only_run(tmp_path):
    store = tmp_path / "s"
    _ingest("--claude", _logs(tmp_path / "logs"), "--store", store)
    before = nodes(store, "Intent")[intent("p1")]
    assert before["kind"] == "typed"
    _forget_sources(store)
    _ingest("--events", _events(tmp_path / "e.jsonl"), "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["ts"], found["ts_source"]) == (before["ts"], "line")


def test_a_stored_time_of_no_source_on_an_unknown_instruction_gives_way_to_events(tmp_path):
    store = tmp_path / "s"
    _ingest("--claude", _lineless_logs(tmp_path / "logs"), "--store", store)
    assert nodes(store, "Intent")[intent("p1")]["kind"] == "unknown"
    _forget_sources(store)
    _ingest("--events", write(tmp_path / "e.jsonl", [failed(1, ts(1), "p1", 1, 1)]), "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["ts"], found["ts_source"]) == (ts(1), "event")


# --- review round 3: a notice gives its instruction a time and a mode (R1) ---------


def _notice_only(path: Path, mode: str = "auto") -> Path:
    line = {**notice(1, ts(1), "p1", "toolu_x"), "permission_mode": mode}
    return write(path, [line])


def _way(store: Path) -> tuple:
    found = nodes(store, "Intent")[intent("p1")]
    rels = query(store, "MATCH (i:Intent {id: $id})-[:WORKED_IN]->(l) RETURN l.id AS l", id=intent("p1"))
    return found["ts"], found["ts_source"], found.get("permission_mode"), [r["l"] for r in rels]


@pytest.mark.parametrize("order", ["together", "logs then events", "events, logs, then a full ingest"])
def test_a_notice_gives_a_lineless_instruction_its_time_and_mode(_isolated_home, order):
    home = _isolated_home
    logs = _lineless_logs(home / ".claude" / "projects")
    events = _notice_only(home / ".faildex" / "events.jsonl")
    store = home / "s"
    if order == "together":
        _ingest("--claude", logs, "--events", events, "--store", store)
    elif order == "logs then events":
        _ingest("--claude", logs, "--store", store)
        assert _way(store)[1] == "call"
        _ingest("--events", events, "--store", store)
    else:
        # An events-only run cannot make an instruction from a notice alone, and a
        # logs-only run reads no events: the next full ingest sets it right.
        _ingest("--events", events, "--store", store)
        assert intent("p1") not in nodes(store, "Intent")
        _ingest("--claude", logs, "--store", store)
        _ingest("--store", store)
    assert _way(store) == (ts(1), "event", "auto", ["on"])


def test_a_notice_alone_makes_no_instruction(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / f"{SESSION}.jsonl", SESSION, [prompt("go", "p1", mode="default"), bash("ls")])
    store = tmp_path / "s"
    _ingest("--claude", logs, "--events", _notice_only(tmp_path / "e.jsonl"), "--store", store)
    assert intent("p1") not in nodes(store, "Intent")
    _ingest("--events", _notice_only(tmp_path / "e2.jsonl"), "--store", tmp_path / "s2")
    assert nodes(tmp_path / "s2", "Intent") == {}


def test_a_notice_s_mode_fills_a_line_without_a_mode_record(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / f"{SESSION}.jsonl", SESSION,
           [prompt("go", "p1"), bash("cat a", "cat: a: No such file or directory")])
    store = tmp_path / "s"
    _ingest("--claude", logs, "--events", _notice_only(tmp_path / "e.jsonl"), "--store", store)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["kind"], found["permission_mode"], found["ts_source"]) == ("typed", "auto", "line")
    assert _way(store)[3] == ["on"]
