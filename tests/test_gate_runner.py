"""Running a gate: one run's outcome, the confirmed result, signatures, the environment (A2)."""

import os
import sys
import time

import pytest
from gatekit import (
    CLOCK,
    COUNTER,
    ENV_CHECK,
    PASS,
    README_CHECK,
    SILENT_FAIL,
    WRITES,
    commit_all,
    gate_entry,
    init_repo,
    write_gates,
)

from faildex import gate as gates
from faildex.cli import main


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _gate(root, gate_id, script, text, **extra):
    write_gates(root, [gate_entry(gate_id, script, **extra)], {script: text})
    return gates.load(root)[0]


def _check(capsys, *ids):
    code = main(["gate", "check", *ids])
    return code, capsys.readouterr().out


def test_the_same_state_gives_identical_results_twice(repo, capsys):
    write_gates(
        repo,
        [gate_entry("ok", "gates/ok.py"), gate_entry("readme", "gates/readme.py")],
        {"gates/ok.py": PASS, "gates/readme.py": README_CHECK},
    )
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    code, out = _check(capsys)
    assert code == 0
    assert "ok: pass, identical (2 runs)" in out
    assert "readme: fail, error: readme.md still says bad (exit 1), identical (2 runs)" in out


def test_a_gate_that_follows_the_clock_is_flaky_and_check_exits_1(repo, capsys):
    _gate(repo, "clock", "gates/clock.py", CLOCK)
    code, out = _check(capsys)
    assert code == 1
    assert "clock: flaky" in out


def test_the_clock_gate_is_flaky_however_long_the_runs_are_apart(repo, monkeypatch):
    """Follow-up G5: on a slow runner more than a second passed between the two runs and
    the old gate (the parity of the second) agreed with itself. Wait 1.2 s between them."""
    gate = _gate(repo, "clock", "gates/clock.py", CLOCK)
    run_once = gates.run_once

    def slow(*args, **kwargs):
        run = run_once(*args, **kwargs)
        time.sleep(1.2)
        return run

    monkeypatch.setattr(gates, "run_once", slow)
    result = gates.confirm(gate, repo, twice=True)
    assert result.verdict == "flaky"
    assert [run.outcome for run in result.runs] == ["fail", "fail"]
    assert result.runs[0].sig != result.runs[1].sig


def test_a_missing_program_and_a_timeout_are_errors(repo, tmp_path):
    write_gates(repo, [{"id": "nothing", "run": ["no-such-program-faildex"], "when": ["*"]}])
    result = gates.confirm(gates.load(repo)[0], repo)
    assert (result.verdict, result.kind) == ("error", "not_started")
    count = tmp_path / "count"
    gate = _gate(repo, "slow", "gates/c.py", COUNTER, timeout=1, args=(str(count), "s"))
    started = time.monotonic()
    result = gates.confirm(gate, repo)
    assert (result.verdict, result.kind) == ("error", "timeout")
    assert time.monotonic() - started < 15


def test_fail_then_a_timeout_is_an_error(repo, tmp_path):
    count = tmp_path / "count"
    gate = _gate(repo, "c", "gates/c.py", COUNTER, timeout=2, args=(str(count), "1s"))
    result = gates.confirm(gate, repo)
    assert [run.outcome for run in result.runs] == ["fail", "error"]
    assert (result.verdict, result.kind) == ("error", "timeout")


def test_fail_then_pass_is_flaky_and_two_equal_failures_are_a_fail(repo, tmp_path):
    gate = _gate(repo, "c", "gates/c.py", COUNTER, args=(str(tmp_path / "a"), "10"))
    assert gates.confirm(gate, repo).verdict == "flaky"
    # same exit code, a different signature (run 1 / run 2): flaky
    gate = _gate(repo, "c", "gates/c.py", COUNTER, args=(str(tmp_path / "b"), "1"))
    result = gates.confirm(gate, repo)
    assert result.verdict == "flaky" and result.runs[0].sig != result.runs[1].sig
    gate = _gate(repo, "r", "gates/r.py", README_CHECK)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    result = gates.confirm(gate, repo)
    assert result.verdict == "fail" and len(result.runs) == 2
    assert result.last.sig_kind == "text"


def test_pass_runs_once_except_in_check(repo):
    gate = _gate(repo, "ok", "gates/ok.py", PASS)
    assert len(gates.confirm(gate, repo).runs) == 1
    assert len(gates.confirm(gate, repo, twice=True).runs) == 2


def test_a_gate_that_changes_the_working_folder_is_invalid(repo, capsys):
    gate = _gate(repo, "writer", "gates/w.py", WRITES)
    commit_all(repo)
    result = gates.confirm(gate, repo)
    assert (result.verdict, result.kind) == ("invalid", "modified")
    (repo / "made-by-gate.txt").unlink()
    code, out = _check(capsys)
    assert code == 1 and "writer: invalid" in out


def test_no_output_or_no_signature_gives_the_exit_signature(repo):
    gate = _gate(repo, "quiet", "gates/q.py", SILENT_FAIL)
    run = gates.run_once(gate, repo)
    assert (run.outcome, run.sig, run.sig_kind, run.exit_code) == ("fail", "quiet exited 3", "exit", 3)
    assert gates.signature("g", "\n\n  \n", 2) == ("g exited 2", "exit")


def test_the_gate_gets_no_git_variable_and_the_fixed_environment(repo, monkeypatch):
    gate = _gate(repo, "env", "gates/env.py", ENV_CHECK)
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_AUTHOR_NAME"):
        monkeypatch.setenv(name, "/nowhere")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.setenv("TZ", "Asia/Seoul")
    result = gates.confirm(gate, repo)
    assert result.verdict == "pass", result.last.output
    env = gates.environment("x")
    assert not [name for name in env if name.startswith("GIT_")]
    assert env["FAILDEX_GATE_ID"] == "x"


def test_output_is_stderr_then_a_line_break_then_stdout(repo):
    script = "# both\nimport sys\nsys.stdout.buffer.write(b'out\\n')\nprint('err', end='', file=sys.stderr)\nsys.exit(1)\n"
    gate = _gate(repo, "both", "gates/b.py", script)
    assert gates.run_once(gate, repo).output == "err\nout\n"


def test_the_budget_is_checked_before_a_run(repo):
    gate = _gate(repo, "ok", "gates/ok.py", PASS, timeout=60)
    result = gates.confirm(gate, repo, deadline=time.monotonic() + 10)
    assert (result.verdict, result.kind) == ("error", "budget")


@pytest.mark.skipif(os.name == "nt", reason="process groups are POSIX; Windows uses taskkill")
def test_a_timeout_ends_what_the_gate_started(repo, tmp_path):
    mark = tmp_path / "late.txt"
    child = f"import time; time.sleep(1.5); open({str(mark)!r}, 'w').write('x')"
    script = (
        "# starts a child that would write later, then hangs\n"
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        "time.sleep(30)\n"
    )
    gate = _gate(repo, "hang", "gates/h.py", script, timeout=1)
    assert gates.run_once(gate, repo).kind == "timeout"
    time.sleep(2)
    assert not mark.exists()


def test_run_resolves_a_program_by_name_on_path(repo):
    write_gates(repo, [{"id": "py", "run": [os.path.basename(sys.executable), "-c", "pass"],
                        "when": ["*"]}])
    gate = gates.load(repo)[0]
    env = gates.environment("py")
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    assert gates.program(gate, repo, env)


# Review round 1 -------------------------------------------------------------------------


def test_a_gate_that_changes_files_and_then_times_out_is_invalid(repo):
    script = (
        "# changes a tracked file, then hangs\n"
        "import time\n"
        "open('README.md', 'a').write('more\\n')\n"
        "time.sleep(30)\n"
    )
    gate = _gate(repo, "w", "gates/w.py", script, timeout=1)
    result = gates.confirm(gate, repo)
    assert (result.verdict, result.kind) == ("invalid", "modified")


def test_the_fingerprints_of_a_run_keep_to_its_deadline(repo, monkeypatch):
    from faildex import fingerprint as fp

    gate = _gate(repo, "ok", "gates/ok.py", PASS, timeout=1)
    seen = []
    real = fp.fingerprint

    def spy(root, deadline=None):
        seen.append(deadline)
        return real(root, deadline)

    monkeypatch.setattr(fp, "fingerprint", spy)
    end = time.monotonic() + 60
    assert gates.run_once(gate, repo, deadline=end).outcome == "pass"
    assert seen and all(d is not None and d <= end for d in seen)


def test_a_timeout_ends_what_a_finished_parent_left_running(repo, tmp_path):
    """The gate's own process ends at once; a child it started keeps the output pipes
    open and would write later. The timeout ends the child too (a process group on
    POSIX, a job object on Windows)."""
    mark = tmp_path / "late.txt"
    child = f"import time; time.sleep(3); open({str(mark)!r}, 'w').write('x')"
    script = (
        "# starts a child that keeps the pipes, then ends\n"
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
    )
    gate = _gate(repo, "orphan", "gates/o.py", script, timeout=1)
    assert gates.run_once(gate, repo).kind == "timeout"
    time.sleep(4)
    assert not mark.exists()
