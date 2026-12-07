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
BAD_REVISION = "fatal: bad revision 'nope'"
BAD_OPTION = "error: unknown option `frobnicate'"


def _line(failures: int, sessions: int, rate: str, min_sessions: int = 2) -> str:
    return (
        f"No warning: no single failure on record reaches the rule ({min_sessions}+ sessions "
        f"and 3%+ of runs). All failures of this command: {failures} failure(s), "
        f"{sessions} session(s), {rate}.\n"
    )


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    """`git status` failed once, in session a, among 40 runs; `git push` failed in three
    sessions out of four runs (it warns); `ls` never failed. `git log` failed two ways, in
    sessions g and h, one way each, among 10 runs; `git diff` failed the same two ways in
    session k alone, among 4 runs: neither warns, since no one failure reaches 2 sessions."""
    base = tmp_path_factory.mktemp("below")
    logs = base / "logs"
    claude(logs / "a.jsonl", "sess-a", [bash("git status", STATUS_ERROR)] + [bash("ls")])
    claude(logs / "b.jsonl", "sess-b", [bash("git status")] * 39)
    for name in ("c", "d", "e"):
        claude(logs / f"{name}.jsonl", f"sess-{name}", [bash("git push", PUSH_ERROR)])
    claude(logs / "f.jsonl", "sess-f", [bash("git push")])
    claude(logs / "g.jsonl", "sess-g", [bash("git log", BAD_REVISION)] + [bash("git log")] * 4)
    claude(logs / "h.jsonl", "sess-h", [bash("git log", BAD_OPTION)] + [bash("git log")] * 4)
    diff = [bash("git diff", BAD_REVISION), bash("git diff", BAD_OPTION)]
    claude(logs / "k.jsonl", "sess-k", [*diff, bash("git diff"), bash("git diff")])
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
    assert _check(capsys, store, "git status") == _line(1, 1, "2.5%")


def test_the_line_is_in_the_persons_language(store, capsys):
    out = _check(capsys, store, "git status", "--lang", "ko")
    assert out.count("\n") == 1 and "1" in out and "2.5%" in out and "경고" in out
    assert not out.startswith("No warning")


def test_the_rule_moves_with_min_sessions(store, capsys):
    assert _check(capsys, store, "git status", "--lang", "en") == _line(1, 1, "2.5%")
    assert main(["check", "git status", "--store", str(store), "--min-sessions", "1"]) == 0
    assert capsys.readouterr().out == _line(1, 1, "2.5%", min_sessions=1)  # still rare


def test_a_warning_is_told_as_before_with_no_extra_line(store, capsys):
    out = _check(capsys, store, "git push origin main")
    assert out and "No warning" not in out and "(seen in 3 sessions" in out


def test_each_part_of_a_compound_line_is_counted_on_its_own(store, capsys):
    assert _check(capsys, store, "ls && git status") == "`git status`: " + _line(1, 1, "2.5%")


def test_a_warning_anywhere_on_the_line_leaves_out_the_line(store, capsys):
    out = _check(capsys, store, "git status && git push")
    assert "No warning" not in out and "(seen in 3 sessions" in out


def test_a_rate_with_no_runs_is_not_given():
    below = Below("x", failures=1, sessions=1, runs=0)
    assert below.rate is None and below.shown_rate == "n/a"
    assert Below("x", failures=1, sessions=1, runs=3).shown_rate == "33.3%"


# The count of a command (contract R, C10): failed calls summed over its failures, sessions
# as a union, the rate of all its runs; the rule itself is one failure's (review r1 P2-1).
TABLE = [
    ("git status", 1, 1, 2.5),
    ("git log", 2, 2, 20.0),  # two failures, one session each: none warns, the sum would
    ("git diff", 2, 1, 50.0),  # two failures in the same session: counted once
]


@pytest.mark.parametrize(("line", "failures", "sessions", "rate"), TABLE)
def test_a_command_s_failures_are_counted_together(store, capsys, line, failures, sessions, rate):
    assert _check(capsys, store, line) == _line(failures, sessions, f"{rate}%")
    found = mcp_server.preflight(store, line)
    assert found["known_failures"] == []
    assert found["below_threshold"] == [
        {"command": line, "failures": failures, "sessions": sessions, "rate": rate}
    ]


def test_a_compound_line_gets_a_line_and_an_entry_for_each_command(store, capsys):
    """Each line of a compound line names its command (r3 P2-3); one command stays as is."""
    out = _check(capsys, store, "git log && git diff")
    assert out == "`git log`: " + _line(2, 2, "20.0%") + "`git diff`: " + _line(2, 1, "50.0%")
    found = mcp_server.preflight(store, "git log && git diff")
    assert [entry["command"] for entry in found["below_threshold"]] == ["git log", "git diff"]


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_with_no_runs_on_record_the_rate_is_n_a(store, capsys, monkeypatch, lang):
    from faildex import insight

    monkeypatch.setattr(insight, "runs_of", lambda db, command: 0)
    out = _check(capsys, store, "git status", "--lang", lang)
    assert out.count("\n") == 1 and "n/a" in out and "n/a%" not in out
    (entry,) = mcp_server.preflight(store, "git status")["below_threshold"]
    assert entry["rate"] == "n/a"


def test_the_preflight_says_the_same(store):
    found = mcp_server.preflight(store, "git status")
    assert found["known_failures"] == []
    assert found["below_threshold"] == [
        {"command": "git status", "failures": 1, "sessions": 1, "rate": 2.5}
    ]
    assert "below_threshold" not in mcp_server.preflight(store, "ls")
    assert "below_threshold" not in mcp_server.preflight(store, "git push")


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_a_compound_line_with_one_command_on_record_still_names_it(store, capsys, lang):
    out = _check(capsys, store, "ls && git status", "--lang", lang)
    assert out.startswith("`git status`: ") and out.count("\n") == 1
