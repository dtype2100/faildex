"""`faildex gate init|list|check|run|trust` (A12, and the trust rules of A7)."""

import json
import os
import shlex
import sys

import pytest
from gatekit import (
    PASS,
    README_CHECK,
    commit_all,
    events,
    gate_entry,
    git,
    init_repo,
    readme_repo,
    write_gates,
)

from faildex import gate as gates
from faildex import gatecli
from faildex.cli import main
from faildex.fingerprint import project_hash

OTHER_HOOK = {"type": "command", "command": "my-own-check", "timeout": 5}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _run(capsys, *argv):
    code = main(["gate", *argv])
    return code, capsys.readouterr().out


def _settings(root, name="settings.json"):
    return json.loads((root / ".claude" / name).read_text(encoding="utf-8"))


def test_init_writes_a_starter_gate_that_passes_and_prints_the_hooks(repo, capsys):
    code, out = _run(capsys, "init")
    assert code == 0
    assert "Wrote" in out and gatecli.STARTER_ID in out
    printed = json.loads(out[out.index("{\n") : out.rindex("}") + 1])
    assert printed == gatecli.hooks_json("faildex hook --agent claude")
    assert printed["hooks"]["Stop"][0]["hooks"][0]["timeout"] == 600
    assert printed["hooks"]["UserPromptSubmit"][0]["hooks"][0]["timeout"] == 30
    (gate,) = gates.load(repo)
    assert gate.files == (gatecli.STARTER_SCRIPT,) and gatecli.STARTER_SCRIPT in gate.run
    assert not (repo / ".claude").exists()
    # the starter check runs as written (with this Python) and passes, then catches a marker
    runnable = gates.Gate(gate.id, (sys.executable, *gate.run[1:]), gate.when)
    assert gates.confirm(runnable, repo).verdict == "pass"
    (repo / "notes.txt").write_text("<" * 7 + " HEAD\n", encoding="utf-8")
    assert gates.confirm(runnable, repo).verdict == "fail"
    code, out = _run(capsys, "init")  # again: the gate file is kept
    assert code == 0 and "left as it is" in out


def test_init_hooks_project_keeps_other_hooks_and_adds_once(repo, capsys):
    (repo / ".claude").mkdir()
    before = {"model": "x", "hooks": {"Stop": [{"hooks": [OTHER_HOOK]}],
                                      "PostToolUseFailure": [{"matcher": "Bash", "hooks": []}]}}
    (repo / ".claude" / "settings.json").write_text(json.dumps(before), encoding="utf-8")
    assert _run(capsys, "init", "--hooks", "project")[0] == 0
    first = _settings(repo)
    assert first["model"] == "x" and first["hooks"]["PostToolUseFailure"] == before["hooks"][
        "PostToolUseFailure"]
    assert first["hooks"]["Stop"][0] == {"hooks": [OTHER_HOOK]}
    ours = {"type": "command", "command": "faildex hook --agent claude", "timeout": 600}
    assert first["hooks"]["Stop"][1] == {"hooks": [ours]}
    assert first["hooks"]["UserPromptSubmit"] == [
        {"hooks": [{**ours, "timeout": 30}]}
    ]
    code, out = _run(capsys, "init", "--hooks", "project")
    assert code == 0 and "already" in out
    assert _settings(repo) == first


def test_init_refuses_to_overwrite_broken_settings(repo, capsys):
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text("{ not json", encoding="utf-8")
    code, out = _run(capsys, "init", "--hooks", "project")
    assert code == 1 and "error:" in out
    assert (repo / ".claude" / "settings.json").read_text(encoding="utf-8") == "{ not json"
    (repo / ".claude" / "settings.json").write_text('{"hooks": []}', encoding="utf-8")
    assert _run(capsys, "init", "--hooks", "project")[0] == 1
    assert (repo / ".claude" / "settings.json").read_text(encoding="utf-8") == '{"hooks": []}'


def test_init_hooks_local_quotes_a_path_with_a_space(tmp_path, monkeypatch, capsys):
    program = tmp_path / "my tools" / "faildex"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(program), "gate"])
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    assert _run(capsys, "init", "--hooks", "local")[0] == 0
    command = _settings(root, "settings.local.json")["hooks"]["Stop"][0]["hooks"][0]["command"]
    if os.name == "nt":
        assert command == f'"{program}" hook --agent claude'
    else:
        assert shlex.split(command) == [str(program), "hook", "--agent", "claude"]
    assert not (root / ".claude" / "settings.json").exists()


def test_list_shows_trust_and_json(repo, capsys):
    write_gates(repo, [gate_entry("readme", "gates/r.py"), gate_entry("ok", "gates/ok.py")],
                {"gates/r.py": README_CHECK, "gates/ok.py": PASS})
    gate = gates.load(repo)[0]
    gates.write_trust(project_hash(repo), gate, gates.trust_hash(gate, repo))
    code, out = _run(capsys, "list")
    assert code == 0
    assert "readme  trusted" in out and "ok  not trusted" in out
    (repo / "gates" / "r.py").write_text(PASS, encoding="utf-8")
    code, out = _run(capsys, "list", "--json")
    data = json.loads(out)
    found = {row["id"]: row["trust"] for row in data["gates"]}
    assert found == {"readme": "changed", "ok": "untrusted"}
    assert data["project"] == project_hash(repo)
    code, out = main(["--lang", "ko", "gate", "list"]), capsys.readouterr().out
    assert "신뢰한 뒤 바뀜" in out and "신뢰되지 않음" in out


def test_run_exit_codes_and_what_it_picks(repo, capsys):
    write_gates(repo, [gate_entry("readme", "gates/r.py"), gate_entry("ok", "gates/ok.py",
                                                                       when=["src/*"])],
                {"gates/r.py": README_CHECK, "gates/ok.py": PASS})
    commit_all(repo)
    code, out = _run(capsys, "run")
    assert code == 0 and "No gate's when matches" in out
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    code, out = _run(capsys, "run")
    assert code == 1
    assert "readme: fail, error: readme.md still says bad (exit 1)" in out
    assert "error: README.md still says BAD" in out and "ok:" not in out
    code, out = _run(capsys, "run", "ok")
    assert code == 0 and "ok: pass" in out
    code, out = _run(capsys, "run", "--all")
    assert code == 1 and "ok: pass" in out
    code, out = main(["--lang", "ko", "gate", "run", "ok"]), capsys.readouterr().out
    assert code == 0 and "ok: 통과" in out
    assert events() == []  # gate run keeps no record


def test_errors_and_usage(repo, capsys, tmp_path, monkeypatch):
    code, out = _run(capsys, "list")
    assert code == 1 and "no faildex-gates.json" in out
    (repo / gates.GATES_FILE).write_text('{"version": 1, "gates": [{"id": "x"}]}', encoding="utf-8")
    code, out = _run(capsys, "check")
    assert code == 1 and "not valid" in out
    write_gates(repo, [gate_entry("ok", "gates/ok.py")], {"gates/ok.py": PASS})
    code, out = _run(capsys, "run", "nope")
    assert code == 1 and "no gate named nope" in out
    with pytest.raises(SystemExit) as done:
        main(["gate", "list", "--all"])
    assert done.value.code == 2
    capsys.readouterr()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plain").mkdir()
    monkeypatch.chdir(tmp_path / "plain")
    code, out = _run(capsys, "list")
    assert code == 1 and "not inside a git repository" in out


def test_trust_only_in_a_terminal_and_only_project_gates(repo, capsys, monkeypatch):
    write_gates(
        repo,
        [gate_entry("readme", "gates/r.py"),
         gate_entry("found", "gates/r.py", origin="finding", finding="0123456789abcdef")],
        {"gates/r.py": README_CHECK},
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    code, out = _run(capsys, "trust", "readme")
    assert code == 1 and "terminal" in out
    assert not gates.trust_path().exists() and events() == []
    monkeypatch.setattr(sys, "stdin", _Tty())
    code, out = _run(capsys, "trust", "found")
    assert code == 1 and "faildex gate adopt found" in out
    assert not gates.trust_path().exists()
    code, out = _run(capsys, "trust")
    assert code == 0 and "readme: trusted" in out and "gate adopt found" in out
    record = gates.read_trust()
    project = project_hash(repo)
    assert set(record["projects"][project]) == {"readme"}
    entry = record["projects"][project]["readme"]
    assert entry["trust_sha256"] == gates.trust_hash(gates.load(repo)[0], repo)
    assert (entry["origin"], entry["finding"], entry["replay"]) == ("project", None, None)
    (trusted,) = events()
    assert trusted["event"] == "gate_trusted" and trusted["gate"] == "readme"
    assert (trusted["replayed"], trusted["missing"], trusted["adoption_id"]) == (0, 0, None)
    assert "session_id" not in trusted
    assert (gates.trust_path().parent / ".gate-trust.json.lock").exists()
    code, out = _run(capsys, "trust", "readme")
    assert code == 0 and "trusted already" in out


def test_the_trust_record_is_shared_by_worktrees(repo, tmp_path):
    write_gates(repo, [gate_entry("readme", "gates/r.py")], {"gates/r.py": README_CHECK})
    commit_all(repo)
    gatecli.trust(repo, gates.load(repo)[0])
    other = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(other))
    record = gates.read_trust()
    assert gates.is_trusted(record, project_hash(other), gates.load(other)[0], other)


class _Tty:
    def isatty(self):
        return True

    def read(self, *args):
        return ""


def test_readme_repo_helper_is_trusted(tmp_path):
    root = readme_repo(tmp_path)
    assert gates.is_trusted(gates.read_trust(), project_hash(root), gates.load(root)[0], root)
