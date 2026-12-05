"""The Stop gate through `faildex hook --agent claude` (A5-A8, A11).

UserPromptSubmit keeps where the instruction started; Stop runs the trusted gates the
changes call for, blocks on a confirmed failure, and lets the report go as escaped at
the cap or when nothing changed since it blocked. Every case here is a real temporary
git repository and a real gate run with this Python.
"""

import json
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
    last = max(lines, key=lambda e: (e["stop_seq"], e["event_seq"]))
    assert last["event"] == "gate_escaped"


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
    monkeypatch.setattr(gatehook, "_write_state", lambda path, state: False)
    assert session.stop() is None
    assert _failed() == []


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
