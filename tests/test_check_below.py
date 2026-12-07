"""`faildex check` and the MCP preflight say so when a command's failures are on record but
below the warning rule, instead of printing nothing; with no record at all they still
print nothing, and a failure that warns is told as before. The exit code never changes.

Every store here is made from invented transcripts in a temporary folder.
"""

import pytest
from autolog import bash, claude

from faildex import mcp_server
from faildex.cli import main
from faildex.insight import Below

STATUS_ERROR = "fatal: not a git repository (or any of the parent directories): .git"
PUSH_ERROR = "fatal: the current branch has no upstream branch"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    """`git status` failed once, in session a, among 40 runs; `git push` failed in three
    sessions out of four runs (it warns); `ls` never failed."""
    base = tmp_path_factory.mktemp("below")
    logs = base / "logs"
    claude(logs / "a.jsonl", "sess-a", [bash("git status", STATUS_ERROR)] + [bash("ls")])
    claude(logs / "b.jsonl", "sess-b", [bash("git status")] * 39)
    for name in ("c", "d", "e"):
        claude(logs / f"{name}.jsonl", f"sess-{name}", [bash("git push", PUSH_ERROR)])
    claude(logs / "f.jsonl", "sess-f", [bash("git push")])
    out = base / "store"
    with pytest.MonkeyPatch.context() as mp:  # module scope: before conftest's own home
        mp.setenv("HOME", str(base))
        mp.setenv("USERPROFILE", str(base))
        mp.setenv("XDG_CACHE_HOME", str(base / "cache"))
        assert main(["ingest", "--claude", str(logs), "--store", str(out)]) == 0
    return out


def _check(capsys, store, line, *options):
    assert main([*options, "check", line, "--store", str(store)]) == 0
    return capsys.readouterr().out


def test_no_record_prints_nothing(store, capsys):
    assert _check(capsys, store, "ls -la") == ""


def test_a_record_below_the_rule_gets_one_line(store, capsys):
    out = _check(capsys, store, "git status")
    assert out == (
        "No warning: 1 past failure(s) on record, below the warning rule "
        "(needs 2+ sessions and 3%+ of runs; now 1 session(s), 2.5%).\n"
    )


def test_the_line_is_in_the_persons_language(store, capsys):
    out = _check(capsys, store, "git status", "--lang", "ko")
    assert out.count("\n") == 1 and "1" in out and "2.5%" in out and "경고" in out
    assert not out.startswith("No warning")


def test_the_rule_moves_with_min_sessions(store, capsys):
    out = _check(capsys, store, "git status", "--lang", "en")
    assert "needs 2+ sessions" in out
    assert main(["check", "git status", "--store", str(store), "--min-sessions", "1"]) == 0
    out = capsys.readouterr().out
    assert "needs 1+ sessions and 3%+ of runs; now 1 session(s), 2.5%" in out  # still rare


def test_a_warning_is_told_as_before_with_no_extra_line(store, capsys):
    out = _check(capsys, store, "git push origin main")
    assert out and "No warning" not in out and "(seen in 3 sessions" in out


def test_each_part_of_a_compound_line_is_counted_on_its_own(store, capsys):
    out = _check(capsys, store, "ls && git status")
    assert out.count("\n") == 1 and "1 past failure(s)" in out and "2.5%" in out


def test_a_warning_anywhere_on_the_line_leaves_out_the_line(store, capsys):
    out = _check(capsys, store, "git status && git push")
    assert "No warning" not in out and "(seen in 3 sessions" in out


def test_a_rate_with_no_runs_is_not_given():
    below = Below("x", failures=1, sessions=1, runs=0)
    assert below.rate is None and below.shown_rate == "n/a"
    assert Below("x", failures=1, sessions=1, runs=3).shown_rate == "33.3%"


def test_the_preflight_says_the_same(store):
    found = mcp_server.preflight(store, "git status")
    assert found["known_failures"] == []
    assert found["below_threshold"] == {"failures": 1, "sessions": 1, "rate": 2.5}
    assert "below_threshold" not in mcp_server.preflight(store, "ls")
    assert "below_threshold" not in mcp_server.preflight(store, "git push")
