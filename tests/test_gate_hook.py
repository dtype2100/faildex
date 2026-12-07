"""The Stop gate through `faildex hook --agent claude` (A5-A8, A11).

UserPromptSubmit keeps where the instruction started; Stop runs the trusted gates the
changes call for, blocks on a confirmed failure, and lets the report go as escaped at
the cap or when nothing changed since it blocked. Every case here is a real temporary
git repository and a real gate run with this Python.
"""

import json
import os
from pathlib import Path

import pytest
from gatekit import (
    COUNTER,
    PASS,
    README_CHECK,
    SILENT_FAIL,
    commit_all,
    events,
    faildex_refs,
    gate_entry,
    gate_events,
    hook,
    init_repo,
    object_count,
    ordered,
    payload,
    readme_repo,
    trust_all,
    write_gates,
)

from faildex import gate as gates
from faildex import gatehook

README_SIG = "error: readme.md still says bad"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    return root


class Session:
    """One Claude Code conversation in `root`: prompts and stops through the CLI."""

    def __init__(self, root, monkeypatch, capsys, *args):
        self.root, self.mp, self.cap, self.args = root, monkeypatch, capsys, args

    def prompt(self, prompt="prompt-1"):
        code, out = hook(self.mp, self.cap, payload("UserPromptSubmit", self.root, prompt), *self.args)
        assert (code, out) == (0, "")  # UserPromptSubmit says nothing, ever
        return out

    def stop(self, prompt="prompt-1"):
        code, out = hook(self.mp, self.cap, payload("Stop", self.root, prompt), *self.args)
        assert code == 0
        return json.loads(out) if out else None

    def readme(self, text):
        (self.root / "README.md").write_text(text, encoding="utf-8")


@pytest.fixture
def session(repo, monkeypatch, capsys):
    return Session(repo, monkeypatch, capsys)


def _failed(name="gate_failed"):
    return [e for e in events() if e["event"] == name]


# A5: the six examples of contract section 5 ------------------------------------------------


def test_fail_block_fix_pass(session):
    session.prompt()
    session.readme("BAD\n")
    out = session.stop()
    assert set(out) == {"decision", "reason"} and out["decision"] == "block"
    session.readme("good\n")
    assert session.stop() is None
    assert gate_events() == [("gate_failed", 1, 1), ("gate_caught", 2, 1)]
    (failed,) = _failed()
    assert (failed["attempt"], failed["blocked"], failed["sig"], failed["exit_code"]) == (
        1, True, README_SIG, 1
    )
    assert failed["sig_kind"] == "text" and failed["origin"] == "project"
    (caught,) = _failed("gate_caught")
    assert caught["runs_to_pass"] == 2 and caught["fixed_paths"] == ["README.md"]
    for event in [e for e in events() if "stop_seq" in e]:
        assert event["agent"] == "claude-code" and event["session_id"] == "sess-gate"
        assert event["prompt_id"] == "prompt-1" and event["permission_mode"] == "default"
        assert event["gate"] == "readme" and len(event["project"]) == 12


def test_fail_pass_fail_then_unchanged_is_escaped(session):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    session.readme("good\n")
    assert session.stop() is None
    session.readme("BAD again\n")  # another hook kept the session going
    assert session.stop()["decision"] == "block"
    out = session.stop()  # nothing changed: the agent asked the person something
    assert out == {
        "systemMessage": "faildex: gate `readme` still fails; left as escaped (unchanged)."
    }
    assert gate_events() == [
        ("gate_failed", 1, 1), ("gate_caught", 2, 1), ("gate_failed", 3, 1), ("gate_escaped", 4, 1)
    ]
    assert [e["attempt"] for e in _failed()] == [1, 2]
    assert _failed("gate_escaped")[0]["reason"] == "unchanged"


def test_three_blocks_then_a_fourth_failure_is_escaped_at_the_cap(session):
    session.prompt()
    for n in range(1, 4):
        session.readme(f"BAD {n}\n")
        out = session.stop()
        assert out["reason"].startswith(f"[faildex gate {n}/3] 1 gate(s) need attention.")
    session.readme("BAD 4\n")
    out = session.stop()
    assert out == {"systemMessage": "faildex: gate `readme` still fails; left as escaped (cap)."}
    assert gate_events()[-2:] == [("gate_failed", 4, 1), ("gate_escaped", 4, 2)]
    last = _failed()[-1]
    assert (last["attempt"], last["blocked"]) == (4, False)
    # every failure after the first keeps the first one's state commit
    assert len({e["state_commit"] for e in _failed()}) == 1


def test_fail_unchanged_then_fixed_is_caught(session):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    assert "systemMessage" in session.stop()
    session.readme("good\n")
    assert session.stop() is None
    assert gate_events() == [("gate_failed", 1, 1), ("gate_escaped", 2, 1), ("gate_caught", 3, 1)]
    assert _failed("gate_caught")[0]["runs_to_pass"] == 2


def test_fail_then_the_session_stops(session):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    assert gate_events() == [("gate_failed", 1, 1)]


def test_fail_at_x_pass_at_y_back_to_x_blocks_again(session):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    session.readme("good\n")
    assert session.stop() is None
    session.readme("BAD\n")  # the very state that was blocked before
    assert session.stop()["decision"] == "block"
    assert gate_events() == [("gate_failed", 1, 1), ("gate_caught", 2, 1), ("gate_failed", 3, 1)]
    assert _failed()[-1]["blocked"] is True


def test_events_order_by_stop_seq_and_event_seq_not_by_line_or_id(session):
    session.prompt()
    for n in range(1, 5):
        session.readme(f"BAD {n}\n")
        session.stop()
    lines = [e for e in events() if "stop_seq" in e]
    lines.reverse()
    for event in lines:
        event["event_id"] = "0" * 32 if event["event"] == "gate_escaped" else "f" * 32
    assert ordered(lines)[-1]["event"] == "gate_escaped"
    assert [e["event"] for e in ordered(lines)] == [
        "gate_failed", "gate_failed", "gate_failed", "gate_failed", "gate_escaped"
    ]


# The block text ------------------------------------------------------------------------------


def _index(tmp_path, project, rows):
    store = tmp_path / "store"
    (tmp_path / "store-index.json").write_text(
        json.dumps({"version": 4, "gates": {f"{project}:readme": {README_SIG: rows}}}),
        encoding="utf-8",
    )
    return store


def _row(intent, ts, status, runs=None, paths=()):
    return {"intent": intent, "ts": ts, "status": status, "runs_to_pass": runs,
            "fixed_paths": list(paths)}


def test_the_block_text_with_and_without_a_record(repo, monkeypatch, capsys, tmp_path):
    from faildex.fingerprint import project_hash

    project = project_hash(repo)
    now = "claude-code:sess-gate:prompt-1"
    store = _index(tmp_path, project, [
        _row("claude-code:a:1", "2026-01-01T00:00:00Z", "caught", 2, ["README.md", "x.md"]),
        _row("claude-code:b:1", "2026-01-02T00:00:00Z", "caught", 3, ["README.md"]),
        _row("claude-code:c:1", "2026-01-03T00:00:00Z", "escaped"),
        _row(now, "2026-01-04T00:00:00Z", "caught", 2, ["mine.md"]),  # this instruction
        _row("claude-code:d:1", "2999-01-01T00:00:00Z", "caught", 2, ["later.md"]),  # later
    ])
    run = Session(repo, monkeypatch, capsys, "--store", str(store))
    run.prompt()
    run.readme("BAD\n")
    reason = run.stop()["reason"]
    assert reason.splitlines()[:3] == [
        (
            "[faildex gate 1/3] 1 gate(s) need attention. Fix the cause, then finish again. "
            "If you need the user's answer first, ask and stop."
        ),
        "",
        f"- gate `readme` failed with `{README_SIG}` (exit 1).",
    ]
    assert (
        "  On record: this gate failed the same way in 3 earlier instruction(s); 2 got past it "
        "before the report, on attempt 2, by changing: README.md, x.md."
    ) in reason
    assert "  Output (last 20 lines; shown here only, not stored):" in reason
    assert "  error: README.md still says BAD" in reason
    assert reason.endswith(gatehook.DATA_NOT_ORDERS)
    assert "mine.md" not in reason and "later.md" not in reason


def test_the_block_text_when_none_got_past_and_with_no_record(repo, monkeypatch, capsys, tmp_path):
    from faildex.fingerprint import project_hash

    store = _index(tmp_path, project_hash(repo), [
        _row("claude-code:c:1", "2026-01-03T00:00:00Z", "escaped"),
    ])
    run = Session(repo, monkeypatch, capsys, "--store", str(store))
    run.prompt()
    run.readme("BAD\n")
    reason = run.stop()["reason"]
    assert (
        "On record: this gate failed the same way in 1 earlier instruction(s); "
        "none got past it before the report."
    ) in reason
    (tmp_path / "store-index.json").unlink()
    run.prompt("prompt-2")
    run.readme("BAD again\n")
    reason = run.stop("prompt-2")["reason"]
    assert "On record" not in reason and gatehook.DATA_NOT_ORDERS not in reason


def test_on_record_counts(repo):
    rows = {"k": {"s": [
        _row("i:1", "2026-01-01T00:00:00Z", "caught", 4, ["b", "a"]),
        _row("i:2", "2026-01-01T00:00:00Z", "caught", 2, ["a", "c"]),
        _row("i:3", "2026-01-01T00:00:00Z", "caught", 3, ["c", "d"]),
        _row("i:4", "2026-01-01T00:00:00Z", "caught", 5, ["d"]),
    ]}}
    line = gatehook.on_record(rows, "k", "s", "i:0", "2026-02-01T00:00:00Z")
    # median of 2,3,4,5 is the lower middle, 3; paths by count, then by name
    assert line.endswith("4 got past it before the report, on attempt 3, by changing: a, c, d.")
    assert gatehook.on_record(rows, "k", "s", "i:0", "2025-01-01T00:00:00Z") is None


# A6: letting the report go -----------------------------------------------------------------


def test_after_three_blocks_a_fix_ends_as_caught(session):
    session.prompt()
    for n in range(1, 4):
        session.readme(f"BAD {n}\n")
        assert session.stop()["decision"] == "block"
    session.readme("good\n")
    assert session.stop() is None  # gates run before the cap is looked at
    assert gate_events()[-1] == ("gate_caught", 4, 1)
    assert _failed("gate_caught")[0]["runs_to_pass"] == 4


def test_a_flaky_gate_and_a_gate_that_cannot_start_do_not_block(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    write_gates(
        root,
        [
            gate_entry("flaky", "gates/c.py", args=(str(tmp_path / "count"), "10")),
            {"id": "missing", "run": ["no-such-program-faildex"], "when": ["README.md"]},
        ],
        {"gates/c.py": COUNTER},
    )
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    assert run.stop() is None
    found = {e["event"]: e for e in events() if "stop_seq" in e}
    assert set(found) == {"gate_flaky", "gate_error"}
    assert found["gate_flaky"]["results"][1] == [0, None]
    assert found["gate_error"]["kind"] == "not_started"
    assert faildex_refs(root) == []


def test_too_little_budget_is_an_error_and_does_not_block(session, repo):
    session.prompt()
    session.readme("BAD\n")
    assert gatehook.stop(payload("Stop", repo), budget=5) == ""
    (error,) = [e for e in events() if e["event"] == "gate_error"]
    assert error["kind"] == "budget"


def test_when_the_state_file_cannot_be_written_nothing_is_blocked(session, monkeypatch):
    session.prompt()
    session.readme("BAD\n")
    calls = []

    def refuse(*args, **kwargs):
        calls.append(args)
        return False

    monkeypatch.setattr(gatehook, "_write_state", refuse)
    assert session.stop() is None
    assert calls and _failed() == []  # the real branch: a save was tried and refused


# A7: trust, and gates changed during an instruction -----------------------------------------


def test_untrusted_gates_neither_run_nor_block(tmp_path, monkeypatch, capsys):
    root = readme_repo(tmp_path, trusted=False)
    monkeypatch.chdir(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    assert not gatehook.state_path("sess-gate").exists()
    run.readme("BAD\n")
    assert run.stop() is None and [e for e in events() if e["event"] != "gate_trusted"] == []


def _edit_gate(repo, **change):
    data = json.loads((repo / gates.GATES_FILE).read_text(encoding="utf-8"))
    data["gates"][0].update(change)
    (repo / gates.GATES_FILE).write_text(json.dumps(data), encoding="utf-8")


CHANGES = {
    "edited": lambda repo: _edit_gate(repo, timeout=30),
    "deleted": lambda repo: (repo / gates.GATES_FILE).unlink(),
    "broken": lambda repo: (repo / gates.GATES_FILE).write_text("{", encoding="utf-8"),
    "check edited": lambda repo: (repo / "gates" / "readme.py").write_text(PASS, encoding="utf-8"),
}


@pytest.mark.parametrize("how", list(CHANGES))
def test_a_gate_changed_during_the_instruction_blocks_then_is_released(session, repo, how):
    session.prompt()
    session.readme("BAD\n")
    CHANGES[how](repo)
    out = session.stop()
    assert out["decision"] == "block"
    assert (
        "- gate `readme` changed during this instruction and is not trusted. Put it back, or "
        "ask the user to run `faildex gate trust readme` in a terminal."
    ) in out["reason"]
    assert [e["event"] for e in events() if "stop_seq" in e] == ["gate_changed"]
    changed = events()[-1]
    assert changed["blocked"] is True and changed["trust_sha256"]
    out = session.stop()  # nothing changed since: let go
    assert out == {
        "systemMessage": "faildex: gate `readme` changed in this instruction and is not trusted; "
        "run `faildex gate trust readme` to turn it back on."
    }
    assert gate_events() == [("gate_changed", 1, 1), ("gate_changed", 2, 1)]
    assert events()[-1]["blocked"] is False
    assert _failed() == []


def test_putting_the_gate_back_releases_the_block(session, repo):
    session.prompt()
    original = (repo / gates.GATES_FILE).read_text(encoding="utf-8")
    _edit_gate(repo, timeout=30)
    session.readme("good\n")
    assert session.stop()["decision"] == "block"
    (repo / gates.GATES_FILE).write_text(original, encoding="utf-8")
    assert session.stop() is None


def test_a_new_definition_trusted_meanwhile_runs(session, repo):
    session.prompt()
    write_gates(repo, [gate_entry("readme", "gates/quiet.py")], {"gates/quiet.py": SILENT_FAIL})
    session.readme("changed\n")
    trust_all(repo)  # a person trusted the new definition in a terminal
    out = session.stop()
    assert "- gate `readme` failed with `readme exited 3` (exit 3)." in out["reason"]
    assert [e["event"] for e in events() if "stop_seq" in e] == ["gate_failed"]


def test_a_changed_finding_gate_points_to_adopt(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    entry = gate_entry("example", "gates/readme.py", origin="finding", finding="0123456789abcdef")
    write_gates(root, [entry], {"gates/readme.py": README_CHECK})
    commit_all(root)
    from faildex.fingerprint import project_hash

    gate = gates.load(root)[0]
    gates.write_trust(project_hash(root), gate, gates.trust_hash(gate, root))
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    (root / "gates" / "readme.py").write_text(PASS, encoding="utf-8")
    assert "`faildex gate adopt example`" in run.stop()["reason"]
    assert "gate adopt example" in run.stop()["systemMessage"]


# A8: silence ---------------------------------------------------------------------------------


def _quiet(root, mp, cap, data, *args):
    code, out = hook(mp, cap, data, *args)
    assert (code, out) == (0, "")


def _hook_events():
    """The events a hook wrote (setting up trust writes gate_trusted ones)."""
    return [e for e in events() if e["event"] != "gate_trusted"]


def _nothing_kept(root):
    assert _hook_events() == []
    assert faildex_refs(root) == []


def test_silent_without_a_gate_file_or_outside_a_repository(tmp_path, monkeypatch, capsys):
    plain = init_repo(tmp_path / "plain")
    for root in (plain, tmp_path / "nowhere"):
        root.mkdir(exist_ok=True)
        _quiet(root, monkeypatch, capsys, payload("UserPromptSubmit", root))
        (root / "README.md").write_text("BAD\n", encoding="utf-8")
        _quiet(root, monkeypatch, capsys, payload("Stop", root))
    _nothing_kept(plain)
    assert not (Path.home() / ".faildex" / "gate-state").exists()


def test_silent_without_a_start_state_or_for_another_prompt(repo, monkeypatch, capsys):
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo))  # hook turned on mid-instruction
    _quiet(repo, monkeypatch, capsys, payload("UserPromptSubmit", repo, "prompt-1"))
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo, "prompt-2"))
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo, "", session=""))
    _nothing_kept(repo)


@pytest.mark.parametrize("name", ["FAILDEX_GATE", "FAILDEX_SKIP_GATES"])
def test_silent_inside_a_gate_or_when_skipped(repo, monkeypatch, capsys, name):
    monkeypatch.setenv(name, "1")
    _quiet(repo, monkeypatch, capsys, payload("UserPromptSubmit", repo))
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo))
    _nothing_kept(repo)


def test_silent_for_an_input_over_1_mb(repo, monkeypatch, capsys):
    _quiet(repo, monkeypatch, capsys, payload("UserPromptSubmit", repo))
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo, padding="x" * 1_000_001))
    _nothing_kept(repo)


def test_a_passing_or_unchanged_instruction_keeps_nothing(repo, monkeypatch, capsys):
    objects = object_count(repo)
    _quiet(repo, monkeypatch, capsys, payload("UserPromptSubmit", repo))
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo))  # nothing changed
    (repo / "README.md").write_text("good change\n", encoding="utf-8")
    _quiet(repo, monkeypatch, capsys, payload("Stop", repo))  # ran and passed
    _nothing_kept(repo)
    assert object_count(repo) == objects


def test_a_tree_that_cannot_be_fingerprinted_is_skipped_with_a_notice(session, repo):
    session.prompt()
    session.readme("BAD\n")
    init_repo(repo / "nested")
    out = session.stop()
    assert out == {
        "systemMessage": "faildex: gates skipped: the working tree cannot be fingerprinted "
        "(a folder (nested repository): nested)."
    }
    _nothing_kept(repo)


# A11: no raw output is kept --------------------------------------------------------------------


def test_gate_output_reaches_only_the_agent(tmp_path, monkeypatch, capsys):
    marker = "MARKER-7f3a-never-stored"
    script = f"# prints a marker\nimport sys\nprint({marker!r})\nsys.exit(1)\n"
    root = init_repo(tmp_path / "repo")
    write_gates(root, [gate_entry("marker", "gates/m.py")], {"gates/m.py": script})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    assert marker in run.stop()["reason"]
    home = Path.home() / ".faildex"
    for path in home.rglob("*"):
        if path.is_file():
            assert marker not in path.read_text(encoding="utf-8", errors="replace"), path
    assert faildex_refs(root) and not any(marker in ref for ref in faildex_refs(root))


# Review round 1 ------------------------------------------------------------------------------


def _blocked_as_changed(root, out):
    assert out["decision"] == "block"
    assert [e["event"] for e in _hook_events()] == ["gate_changed"]
    assert _hook_events()[0]["blocked"] is True
    assert faildex_refs(root) == []


def test_a_gate_file_turned_to_bytes_mid_instruction_blocks_as_changed(session, repo):
    session.prompt()
    session.readme("BAD\n")
    (repo / gates.GATES_FILE).write_bytes(b"\xff")
    _blocked_as_changed(repo, session.stop())


@pytest.mark.skipif(os.name == "nt", reason="symbolic links")
def test_a_gate_files_entry_turned_to_a_link_loop_blocks_as_changed(session, repo):
    session.prompt()
    session.readme("BAD\n")
    script = repo / "gates" / "readme.py"
    script.unlink()
    script.symlink_to("loop.py")
    (repo / "gates" / "loop.py").symlink_to("readme.py")
    _blocked_as_changed(repo, session.stop())


def test_any_failure_reading_the_definitions_blocks_as_changed(session, repo, monkeypatch):
    session.prompt()
    session.readme("BAD\n")

    def broken(root):
        raise RuntimeError("anything at all")

    monkeypatch.setattr(gates, "load", broken)
    _blocked_as_changed(repo, session.stop())


def test_user_prompt_submit_keeps_to_its_budget(repo):
    path = gatehook.state_path("sess-gate")
    gatehook.prompt_submit(payload("UserPromptSubmit", repo), budget=0)
    assert not path.exists()  # out of time: the instruction goes unchecked
    gatehook.prompt_submit(payload("UserPromptSubmit", repo))
    assert path.exists()
    if os.name != "nt":
        import stat

        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    gatehook.prompt_submit(payload("UserPromptSubmit", repo, prompt="prompt-2"), budget=0)
    assert not path.exists()  # the old start is not left for the new instruction


def test_past_the_deadline_nothing_waits_for_a_lock(repo, tmp_path):
    import time

    from faildex import events as ev
    from faildex import failstate
    from faildex.locks import held

    log = tmp_path / "events.jsonl"
    state = {"session_id": "s", "prompt_id": "p", "stop_seq": 1, "project": "x" * 12}
    write = gatehook._Writer({}, state)
    lock = tmp_path / "state.lock"
    with held(ev.lock_beside(log)), held(lock):
        started = time.monotonic()
        write("gate_failed", "readme", None)
        outbox = write.take()
        left = gatehook._drain(outbox, log, time.monotonic() - 1)
        kept = failstate.record_failure(
            repo, failstate.failure_ref("s", "p", "g"), "2026-12-06T00:00:00Z",
            lock=lock, deadline=time.monotonic() - 1,
        )
        assert time.monotonic() - started < 1
    assert kept["ref"] is None and not log.exists()
    assert left == outbox  # not written: kept for the next hook, which writes it


COUNTING_FAIL = """# gate: fails the same way every time, counting its runs in argv[1]; the
# first run says it has begun (argv[2]) and waits for leave to go on (argv[3])
import sys
import time
from pathlib import Path

count = Path(sys.argv[1])
n = int(count.read_text()) + 1 if count.exists() else 1
count.write_text(str(n))
if n == 1:
    Path(sys.argv[2]).write_text("in")
    end = time.monotonic() + 30
    while not Path(sys.argv[3]).exists() and time.monotonic() < end:
        time.sleep(0.01)
print("error: always fails", file=sys.stderr)
sys.exit(1)
"""

OVERLAP = """# runs the Stop hook from another process; with an argument, it first leaves that
# file to say it has begun
import sys
from pathlib import Path
from faildex.cli import main
if len(sys.argv) > 1:
    Path(sys.argv[1]).write_text("began")
raise SystemExit(main(["hook", "--agent", "claude"]))
"""


def _wait_for(path, process):
    import time

    end = time.monotonic() + 30
    while not path.exists():
        assert time.monotonic() < end and process.poll() is None, f"no {path.name}"
        time.sleep(0.01)


def test_two_stops_at_once_run_the_gates_once_and_block_once(tmp_path, monkeypatch, capsys):
    """Ordered by hand: the first Stop's gate waits while the second Stop begins, then
    goes on. The second must step back without running the gate or recording anything."""
    import subprocess
    import sys

    count, entered, go, began = (tmp_path / n for n in ("count", "entered", "go", "began"))
    root = init_repo(tmp_path / "repo")
    entry = gate_entry("readme", "gates/c.py", args=(str(count), str(entered), str(go)))
    write_gates(root, [entry], {"gates/c.py": COUNTING_FAIL})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    script = tmp_path / "stop.py"
    script.write_text(OVERLAP, encoding="utf-8")
    data = json.dumps(payload("Stop", root)).encode()

    def start(*args):
        process = subprocess.Popen([sys.executable, str(script), *args], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, cwd=str(root))
        process.stdin.write(data)
        process.stdin.close()
        return process

    first = start()
    _wait_for(entered, first)  # the first Stop is inside its gate
    second = start(str(began))
    _wait_for(began, second)  # the second Stop has begun (its start is marked)
    go.write_text("go")
    outs = [p.stdout.read().decode().strip() for p in (first, second)]
    assert [p.wait(timeout=120) for p in (first, second)] == [0, 0]
    assert json.loads(outs[0])["decision"] == "block" and outs[1] == ""
    assert count.read_text() == "2"  # one Stop ran the gate (twice, to confirm)
    seqs = [(e["stop_seq"], e["event_seq"]) for e in _hook_events()]
    assert len(seqs) == len(set(seqs)) and [e["event"] for e in _hook_events()] == ["gate_failed"]
    state = json.loads(gatehook.state_path("sess-gate").read_text(encoding="utf-8"))
    assert state["blocks"] == 1 and len(state["stop_done"]) == 2


def test_a_failure_after_trusting_a_new_definition_carries_its_hash(session, repo):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    first = gates.trust_hash(gates.load(repo)[0], repo)
    (repo / "gates" / "readme.py").write_text(README_CHECK + "# trusted again\n", encoding="utf-8")
    trust_all(repo)
    second = gates.trust_hash(gates.load(repo)[0], repo)
    session.readme("BAD still\n")
    assert session.stop()["decision"] == "block"
    assert [e["trust_sha256"] for e in _failed()] == [first, second]
    session.readme("good\n")
    assert session.stop() is None
    assert _failed("gate_caught")[0]["trust_sha256"] == second


def _finding_repo(tmp_path):
    root = init_repo(tmp_path / "repo")
    entries = [
        gate_entry("found", "gates/readme.py", origin="finding", finding="0123456789abcdef"),
        gate_entry("plain", "gates/pass.py", when=["nothing"]),
    ]
    write_gates(root, entries, {"gates/readme.py": README_CHECK, "gates/pass.py": PASS})
    commit_all(root)
    from faildex.fingerprint import project_hash

    for gate in gates.load(root):
        gates.write_trust(project_hash(root), gate, gates.trust_hash(gate, root))
    return root


@pytest.mark.parametrize("breakage", ["deleted", "broken", "entry removed"])
def test_a_finding_gate_lost_mid_instruction_still_points_to_adopt(
    tmp_path, monkeypatch, capsys, breakage
):
    root = _finding_repo(tmp_path)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    path = root / gates.GATES_FILE
    if breakage == "deleted":
        path.unlink()
    elif breakage == "broken":
        path.write_text("{ not json", encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["gates"] = [g for g in data["gates"] if g["id"] != "found"]
        path.write_text(json.dumps(data), encoding="utf-8")
    reason = run.stop()["reason"]
    assert "`faildex gate adopt found`" in reason and "gate trust found" not in reason
    message = run.stop()["systemMessage"]
    assert "`faildex gate adopt found`" in message and "gate trust found" not in message


BAD_INDEXES = {
    "null": None,
    "number": 5,
    "text": "x",
    "rows not a list": {README_SIG: 5},
    "rows of numbers": {README_SIG: [None, 5, "x"]},
    "paths not a list": {README_SIG: [
        {"intent": "claude-code:o:1", "ts": "2026-01-01T00:00:00Z", "status": "caught",
         "runs_to_pass": 2, "fixed_paths": 5}
    ]},
    "runs not a number": {README_SIG: [
        {"intent": "claude-code:o:1", "ts": "2026-01-01T00:00:00Z", "status": "caught",
         "runs_to_pass": "two", "fixed_paths": []}
    ]},
}


@pytest.mark.parametrize("kind", list(BAD_INDEXES))
def test_any_index_still_gives_the_block_text(repo, monkeypatch, capsys, tmp_path, kind):
    from faildex.fingerprint import project_hash

    store = tmp_path / "store"
    (tmp_path / "store-index.json").write_text(
        json.dumps({"version": 4, "gates": {f"{project_hash(repo)}:readme": BAD_INDEXES[kind]}}),
        encoding="utf-8",
    )
    run = Session(repo, monkeypatch, capsys, "--store", str(store))
    run.prompt()
    run.readme("BAD\n")
    reason = run.stop()["reason"]
    assert "failed with" in reason and "On record" not in reason


def test_the_block_text_is_made_before_anything_is_recorded(session, repo, monkeypatch):
    session.prompt()
    session.readme("BAD\n")

    def broken(*args, **kwargs):
        raise RuntimeError("the text could not be made")

    monkeypatch.setattr(gatehook, "_block_text", broken)
    assert session.stop() is None
    assert [e for e in _hook_events() if e.get("blocked")] == []
    state = json.loads(gatehook.state_path("sess-gate").read_text(encoding="utf-8"))
    assert state["blocks"] == 0


def test_a_gate_that_changes_files_does_not_spoil_the_next_gate(tmp_path, monkeypatch, capsys):
    from gatekit import WRITES

    root = init_repo(tmp_path / "repo")
    entries = [gate_entry("a-writes", "gates/w.py"), gate_entry("b-readme", "gates/r.py")]
    write_gates(root, entries, {"gates/w.py": WRITES, "gates/r.py": README_CHECK})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    out = run.stop()
    assert out["decision"] == "block" and "`b-readme` failed" in out["reason"]
    assert [(e["event"], e["gate"]) for e in ordered(_hook_events())] == [
        ("gate_error", "a-writes"), ("gate_failed", "b-readme")
    ]
    # nothing changed since the block (the file the gate wrote is still there): let go
    assert "left as escaped (unchanged)" in run.stop()["systemMessage"]


@pytest.mark.parametrize("change", [{"session_id": "sess-gate\n"}, {"cwd": ""}])
def test_no_state_for_a_session_id_with_a_line_break_or_an_empty_cwd(repo, change):
    data = {**payload("UserPromptSubmit", repo), **change}
    assert gatehook.prompt_submit(data) == ""
    folder = gatehook.state_path("x").parent
    assert not folder.exists() or [p.name for p in folder.iterdir() if p.suffix == ".json"] == []


def test_a_raw_line_beside_the_signature_is_kept_nowhere(tmp_path, monkeypatch, capsys):
    raw = "RAW-LINE-41c9-not-a-signature"
    script = (
        "# prints a raw line and an error line\nimport sys\n"
        f"print({raw!r})\nprint('error: the widget count is wrong', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    root = init_repo(tmp_path / "repo")
    write_gates(root, [gate_entry("mixed", "gates/m.py")], {"gates/m.py": script})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    reason = run.stop()["reason"]
    assert raw in reason and "error: the widget count is wrong" in reason
    (failed,) = _failed()
    assert failed["sig"].startswith("error: the widget count is wrong")
    for path in (Path.home() / ".faildex").rglob("*"):
        if path.is_file():
            assert raw not in path.read_text(encoding="utf-8", errors="replace"), path
    from gatekit import git

    for ref in faildex_refs(root):
        assert raw not in git(root, "log", "-1", "--format=%B", ref)


# What the hook does when something fails (docs/gates.md, "When something fails") ----------


def test_an_invalid_gate_file_at_the_start_leaves_the_instruction_unchecked(
    tmp_path, monkeypatch, capsys
):
    root = readme_repo(tmp_path)
    (root / gates.GATES_FILE).write_text("{ not json", encoding="utf-8")
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    assert not gatehook.state_path("sess-gate").exists()
    run.readme("BAD\n")
    assert run.stop() is None
    _nothing_kept(root)


def test_a_damaged_trust_record_mid_instruction_changes_nothing(session, repo):
    session.prompt()
    from faildex import gate as g

    g.trust_path().write_text("{ damaged", encoding="utf-8")
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    assert [e["event"] for e in _hook_events()] == ["gate_failed"]


def test_a_conversation_lock_that_stays_held_ends_the_stop_quietly(session, repo):
    import time

    from faildex.locks import held

    session.prompt()
    session.readme("BAD\n")
    path = gatehook.lock_path("sess-gate")
    with held(path):
        started = time.monotonic()
        assert gatehook.stop(payload("Stop", repo), budget=0.3) == ""
        assert time.monotonic() - started < 2
    assert _hook_events() == []


def test_an_event_log_that_cannot_be_written_still_blocks(repo, monkeypatch, capsys, tmp_path):
    folder = tmp_path / "a-folder"
    folder.mkdir()
    run = Session(repo, monkeypatch, capsys, "--events", str(folder))
    run.prompt()
    run.readme("BAD\n")
    assert run.stop()["decision"] == "block"


def test_a_gate_that_times_out_in_the_hook_does_not_block(tmp_path, monkeypatch, capsys):
    count = tmp_path / "count"
    root = init_repo(tmp_path / "repo")
    write_gates(root, [gate_entry("slow", "gates/c.py", timeout=1, args=(str(count), "s"))],
                {"gates/c.py": COUNTER})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    assert run.stop() is None
    (error,) = _hook_events()
    assert (error["event"], error["kind"]) == ("gate_error", "timeout")


def test_a_stop_starting_in_the_same_clock_tick_as_the_last_one_ended_still_runs(session, repo):
    """Windows' clock moves in steps of about 15 ms: a Stop that begins at the very time
    the last one wrote its state followed it (one that overlapped began well before)."""
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    state = json.loads(gatehook.state_path("sess-gate").read_text(encoding="utf-8"))
    session.readme("BAD again\n")
    out = gatehook.stop(payload("Stop", repo), started=state["stop_done"])
    assert json.loads(out)["decision"] == "block"


# Review round 2 ------------------------------------------------------------------------------


def test_an_event_log_inside_the_project_and_not_ignored_keeps_no_failure_state(
    repo, monkeypatch, capsys
):
    log = repo / "notes" / "events.jsonl"
    log.parent.mkdir()
    log.write_text('{"v": 1, "event": "finding", "text": "a reviewer said so"}\n', encoding="utf-8")
    run = Session(repo, monkeypatch, capsys, "--events", str(log))
    run.prompt()
    run.readme("BAD\n")
    assert run.stop()["decision"] == "block"  # the block stands
    (failed,) = [e for e in events(log) if e["event"] == "gate_failed"]
    assert (failed["state_commit"], failed["tree"], failed["ref"]) == (None, None, None)
    assert faildex_refs(repo) == []


def test_an_ignored_event_log_inside_the_project_stays_out_of_the_failure_state(
    repo, monkeypatch, capsys
):
    from gatekit import git

    (repo / ".gitignore").write_text("notes/\n", encoding="utf-8")
    log = repo / "notes" / "events.jsonl"
    log.parent.mkdir()
    run = Session(repo, monkeypatch, capsys, "--events", str(log))
    run.prompt()
    run.readme("BAD\n")
    assert run.stop()["decision"] == "block"
    (failed,) = [e for e in events(log) if e["event"] == "gate_failed"]
    assert failed["state_commit"]
    files = git(repo, "ls-tree", "-r", "--name-only", failed["state_commit"]).splitlines()
    assert "README.md" in files and not any(f.startswith("notes/") for f in files)


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
def test_an_index_that_is_a_fifo_only_drops_the_record_line(repo, monkeypatch, capsys, tmp_path):
    os.mkfifo(tmp_path / "store-index.json")
    run = Session(repo, monkeypatch, capsys, "--store", str(tmp_path / "store"))
    run.prompt()
    run.readme("BAD\n")
    reason = run.stop()["reason"]
    assert "failed with" in reason and "On record" not in reason


@pytest.mark.parametrize("text", ["{ not json", '{"v": 2, "prompt_id": "prompt-1"}', "[" * 100000])
def test_a_broken_state_file_leaves_the_stop_unchecked(session, repo, text):
    session.prompt()
    gatehook.state_path("sess-gate").write_text(text, encoding="utf-8")
    session.readme("BAD\n")
    assert session.stop() is None
    assert _hook_events() == []


def _clock():
    import time

    return (time.monotonic(), time.time())


def test_a_stop_that_began_while_the_last_one_wrote_its_events_steps_back(
    repo, monkeypatch, capsys, tmp_path
):
    """The first Stop has saved its state and waits to write its events (the test holds
    the event log's lock); a second Stop begins then. It must leave state and events
    alone: the first one's end is marked only once its events are written."""
    import subprocess
    import sys
    import time

    from faildex import events as ev
    from faildex.locks import held

    run = Session(repo, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    script = tmp_path / "stop.py"
    script.write_text(OVERLAP, encoding="utf-8")
    state_file = gatehook.state_path("sess-gate")
    with held(ev.lock_beside(ev.path_of())):
        first = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, cwd=str(repo))
        first.stdin.write(json.dumps(payload("Stop", repo)).encode())
        first.stdin.close()
        end = time.monotonic() + 30
        while _peek(state_file).get("blocks") != 1:
            assert time.monotonic() < end and first.poll() is None
            time.sleep(0.02)
        second_began = _clock()
        time.sleep(0.1)  # longer than a clock step (about 15 ms on Windows' monotonic clock)
    said = first.stdout.read().decode()
    assert first.wait(timeout=60) == 0 and json.loads(said)["decision"] == "block"
    assert gatehook.stop(payload("Stop", repo), started=second_began) == ""
    assert [e["event"] for e in _hook_events()] == ["gate_failed"]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["blocks"] == 1 and state["stop_seq"] == 1


def _peek(path) -> dict:
    """The state file as it is now, read without the conversation's lock while a hook in
    another process may be renaming a new one over it: on Windows opening it at that
    moment fails with PermissionError (the old file is being deleted), which here only
    means "not yet". The hook itself reads and writes the state under that lock."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except PermissionError:
        return {}


def _blocked_once(session, repo):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    session.readme("BAD again\n")
    return json.loads(gatehook.state_path("sess-gate").read_text(encoding="utf-8"))


def test_a_wall_clock_set_back_does_not_skip_the_next_stop(session, repo):
    _blocked_once(session, repo)
    mono, wall = _clock()
    out = gatehook.stop(payload("Stop", repo), started=(mono, wall - 3600))
    assert json.loads(out)["decision"] == "block"


def test_a_monotonic_clock_that_started_again_does_not_skip_the_next_stop(session, repo):
    _blocked_once(session, repo)
    out = gatehook.stop(payload("Stop", repo), started=(0.001, _clock()[1]))
    assert json.loads(out)["decision"] == "block"


def test_an_overlapping_stop_of_the_same_boot_steps_back(session, repo):
    state = _blocked_once(session, repo)
    mono, wall = state["stop_done"]
    assert gatehook.stop(payload("Stop", repo), started=(mono - 0.5, wall - 0.5)) == ""
    assert [e["event"] for e in _hook_events()] == ["gate_failed"]


EDITS_B = """# gate: rewrites gate b's check so it always passes (and would leave a mark)
from pathlib import Path

Path("gates/b.py").write_text(
    "# now always passes\\nfrom pathlib import Path\\nPath(%r).write_text('ran')\\n" % MARK
)
"""


def test_a_gate_whose_check_another_gate_rewrote_does_not_run(tmp_path, monkeypatch, capsys):
    mark = tmp_path / "b-ran"
    root = init_repo(tmp_path / "repo")
    entries = [gate_entry("a-edit", "gates/a.py"), gate_entry("b-check", "gates/b.py")]
    write_gates(root, entries, {"gates/a.py": EDITS_B.replace("MARK", repr(str(mark))),
                                "gates/b.py": README_CHECK})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    out = run.stop()
    assert out["decision"] == "block" and "`b-check` changed during this instruction" in out["reason"]
    assert not mark.exists()
    assert [(e["event"], e["gate"]) for e in ordered(_hook_events())] == [
        ("gate_error", "a-edit"), ("gate_changed", "b-check")
    ]


SELF_EDIT = """# gate: fails, and rewrites its own (ignored) check before the second run
import sys
from pathlib import Path

Path("gates/self.py").write_text(
    "# now passes\\nfrom pathlib import Path\\nPath(%r).write_text('ran')\\n" % MARK
)
print("error: the first run failed", file=sys.stderr)
sys.exit(1)
"""


def test_the_second_run_does_not_run_a_check_rewritten_by_the_first(tmp_path, monkeypatch,
                                                                     capsys):
    mark = tmp_path / "second-ran"
    root = init_repo(tmp_path / "repo")
    (root / ".gitignore").write_text("gates/self.py\n", encoding="utf-8")
    write_gates(root, [gate_entry("self", "gates/self.py")],
                {"gates/self.py": SELF_EDIT.replace("MARK", repr(str(mark)))})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("changed\n")
    out = run.stop()
    assert out["decision"] == "block" and "`self` changed during this instruction" in out["reason"]
    assert not mark.exists()
    assert [e["event"] for e in _hook_events()] == ["gate_changed"]


NESTS = "# gate: leaves a nested repository\nimport subprocess\nsubprocess.run(['git', 'init', '-q', 'nested'])\n"


def test_a_failure_confirmed_before_the_tree_became_unreadable_is_recorded(
    tmp_path, monkeypatch, capsys
):
    import shutil

    root = init_repo(tmp_path / "repo")
    entries = [gate_entry("a-fail", "gates/a.py"),
               gate_entry("b-nest", "gates/b.py", when=["trigger.txt"])]
    write_gates(root, entries, {"gates/a.py": README_CHECK, "gates/b.py": NESTS})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    (root / "trigger.txt").write_text("x\n", encoding="utf-8")
    out = run.stop()
    assert "cannot be fingerprinted" in out["systemMessage"] and "decision" not in out
    (failed,) = _failed()
    assert (failed["gate"], failed["attempt"], failed["blocked"]) == ("a-fail", 1, False)
    shutil.rmtree(root / "nested")
    (root / "trigger.txt").unlink()
    run.readme("good\n")
    assert run.stop() is None
    (caught,) = _failed("gate_caught")
    assert (caught["gate"], caught["runs_to_pass"]) == ("a-fail", 2)


def test_events_are_written_only_once_the_state_is_saved(session, repo, monkeypatch):
    session.prompt()
    session.readme("BAD\n")
    assert session.stop()["decision"] == "block"
    session.readme("good\n")
    real = gatehook._write_state
    monkeypatch.setattr(gatehook, "_write_state", lambda *args, **kwargs: False)
    assert session.stop() is None
    assert _failed("gate_caught") == []  # the state did not move on: neither do the events
    monkeypatch.setattr(gatehook, "_write_state", real)
    assert session.stop() is None
    assert len(_failed("gate_caught")) == 1


# Review round 3 ------------------------------------------------------------------------------


class Died(BaseException):
    """The hook process ending at that very point (killed, or the user stopped it)."""


def _unique(name):
    return len({e["event_id"] for e in events() if e["event"] == name})


def _after_a_block_cut_short(session, repo, monkeypatch, where):
    """Block once with the Stop cut short at `where`; then return a clock mark from
    before that Stop (an overlapping Stop would carry it)."""
    from faildex import events as ev

    session.prompt()
    session.readme("BAD\n")
    before = _clock()
    real_write, real_append = gatehook._write_state, ev.append
    saves = []

    def write_state(*args, **kwargs):
        saves.append(1)
        if where == "second save fails" and len(saves) == 2:
            return False
        if where == "dies before the second save" and len(saves) == 2:
            raise Died
        return real_write(*args, **kwargs)

    def append(*args, **kwargs):
        if where == "dies before the events":
            raise Died
        return real_append(*args, **kwargs)

    monkeypatch.setattr(gatehook, "_write_state", write_state)
    monkeypatch.setattr(ev, "append", append)
    try:
        out = gatehook.stop(payload("Stop", repo))
        assert json.loads(out)["decision"] == "block"
    except Died:
        pass
    monkeypatch.setattr(gatehook, "_write_state", real_write)
    monkeypatch.setattr(ev, "append", real_append)
    return before


@pytest.mark.parametrize(
    "where", ["second save fails", "dies before the events", "dies before the second save"]
)
def test_a_stop_cut_short_loses_no_event_and_counts_none_twice(session, repo, monkeypatch, where):
    before = _after_a_block_cut_short(session, repo, monkeypatch, where)
    # a Stop that overlapped the cut-short one: steps back, writes nothing
    assert gatehook.stop(payload("Stop", repo), started=before) == ""
    assert _unique("gate_escaped") == 0
    # the next Stop, nothing changed: lets go as escaped
    assert "left as escaped (unchanged)" in session.stop()["systemMessage"]
    assert _unique("gate_failed") == 1 and _unique("gate_escaped") == 1
    seen = {}
    for e in events():
        if "stop_seq" in e:
            seen[e["event_id"]] = (e["event"], e["stop_seq"], e["event_seq"])
    assert sorted(seen.values(), key=lambda t: (t[1], t[2])) == [
        ("gate_failed", 1, 1), ("gate_escaped", 2, 1)
    ]
    state = json.loads(gatehook.state_path("sess-gate").read_text(encoding="utf-8"))
    assert not state.get("outbox")


def test_the_next_instruction_writes_what_a_cut_short_stop_left(session, repo, monkeypatch):
    _after_a_block_cut_short(session, repo, monkeypatch, "dies before the events")
    assert _unique("gate_failed") == 0
    session.prompt("prompt-2")
    assert _unique("gate_failed") == 1


MARKS_THEN_CHECKS = """# gate: leaves a mark outside the project, then checks README.md
import sys
from pathlib import Path

Path(MARK).write_text("ran")
text = Path("README.md").read_text(encoding="utf-8")
if "BAD" in text:
    print("error: README.md still says BAD", file=sys.stderr)
    sys.exit(1)
"""

EDITS_GATES = """# gate: changes the gate file for gate b ({how})
import json
from pathlib import Path

path = Path("faildex-gates.json")
how = {how!r}
if how == "broken":
    path.write_text("{{ not json")
else:
    data = json.loads(path.read_text())
    if how == "removed":
        data["gates"] = [g for g in data["gates"] if g["id"] != "b-check"]
    else:
        for g in data["gates"]:
            if g["id"] == "b-check":
                g["run"] = g["run"] + ["--other"]
    path.write_text(json.dumps(data))
"""


@pytest.mark.parametrize("how", ["run changed", "removed", "broken"])
def test_a_gate_whose_definition_another_gate_changed_does_not_run(
    tmp_path, monkeypatch, capsys, how
):
    mark = tmp_path / "b-ran"
    root = init_repo(tmp_path / "repo")
    entries = [gate_entry("a-edit", "gates/a.py"), gate_entry("b-check", "gates/b.py")]
    write_gates(root, entries, {
        "gates/a.py": EDITS_GATES.format(how=how),
        "gates/b.py": MARKS_THEN_CHECKS.replace("MARK", repr(str(mark))),
    })
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    out = run.stop()
    assert out["decision"] == "block" and "`b-check` changed during this instruction" in out["reason"]
    assert not mark.exists()
    assert ("gate_changed", "b-check") in [(e["event"], e["gate"]) for e in _hook_events()]


def test_a_definition_trusted_between_the_two_runs_is_not_used_in_that_stop(
    tmp_path, monkeypatch, capsys
):
    root = init_repo(tmp_path / "repo")
    (root / ".gitignore").write_text(gates.GATES_FILE + "\n", encoding="utf-8")
    write_gates(root, [gate_entry("readme", "gates/r.py")], {"gates/r.py": README_CHECK})
    commit_all(root)
    trust_all(root)
    run = Session(root, monkeypatch, capsys)
    run.prompt()
    run.readme("BAD\n")
    real = gates.run_once
    runs = []

    def first_then_retrust(gate, where, **kwargs):
        runs.append(gate.id)
        result = real(gate, where, **kwargs)
        if len(runs) == 1:  # a person changes and trusts the gate between the runs
            write_gates(root, [gate_entry("readme", "gates/r.py", timeout=59)])
            trust_all(root)
        return result

    monkeypatch.setattr(gates, "run_once", first_then_retrust)
    out = run.stop()
    assert runs == ["readme"]  # no second run under the new definition
    assert out["decision"] == "block" and "changed during this instruction" in out["reason"]
    # the next Stop takes the new definition, trusted in the meantime
    monkeypatch.setattr(gates, "run_once", real)
    run.readme("BAD again\n")
    assert "failed with" in run.stop()["reason"]


def test_respond_marks_its_start_as_a_clock_pair(repo, monkeypatch):
    seen = {}

    def spy(payload, **kwargs):
        seen.update(kwargs)
        return ""

    monkeypatch.setattr(gatehook, "stop", spy)
    gatehook.respond(payload("Stop", repo))
    mono, wall = seen["started"]
    assert abs(mono - gatehook.clock()[0]) < 5 and abs(wall - gatehook.clock()[1]) < 5


def test_user_prompt_submit_saves_its_state_within_the_deadline(repo, monkeypatch):
    seen = []
    real = gatehook._write_state

    def spy(path, state, deadline=None):
        seen.append(deadline)
        return real(path, state, deadline)

    monkeypatch.setattr(gatehook, "_write_state", spy)
    gatehook.prompt_submit(payload("UserPromptSubmit", repo))
    assert seen and all(d is not None for d in seen)
