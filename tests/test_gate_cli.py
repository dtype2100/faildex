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


# Review round 1 -------------------------------------------------------------------------

posix_links = pytest.mark.skipif(os.name == "nt", reason="symbolic links")


def _snapshot(folder):
    return {
        path.relative_to(folder).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@posix_links
@pytest.mark.parametrize("link", [".claude", ".claude/settings.json", "gates", gates.GATES_FILE])
def test_init_writes_nothing_through_a_link_that_leaves_the_project(tmp_path, monkeypatch,
                                                                    capsys, link):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "settings.json").write_text('{"model": "mine"}\n', encoding="utf-8")
    (outside / "no_conflict_markers.py").write_text("# theirs\n", encoding="utf-8")
    if link == ".claude":
        (root / ".claude").symlink_to(outside)
    elif link == ".claude/settings.json":
        (root / ".claude").mkdir()
        (root / ".claude" / "settings.json").symlink_to(outside / "settings.json")
    elif link == "gates":
        (root / "gates").symlink_to(outside)
    else:
        (root / gates.GATES_FILE).symlink_to(outside / "gates.json")
    before = _snapshot(outside)
    inside = _snapshot(root)
    code, out = _run(capsys, "init", "--hooks", "project")
    assert code == 1 and "error:" in out and "outside" in out
    assert _snapshot(outside) == before and not (outside / "gates.json").exists()
    assert _snapshot(root) == inside  # nothing half written inside either


@posix_links
def test_init_writes_through_a_link_that_stays_inside(repo, capsys):
    (repo / "conf" / "claude").mkdir(parents=True)
    (repo / ".claude").symlink_to(repo / "conf" / "claude")
    assert _run(capsys, "init", "--hooks", "project")[0] == 0
    assert (repo / ".claude").is_symlink()
    assert json.loads((repo / "conf" / "claude" / "settings.json").read_text(encoding="utf-8"))[
        "hooks"]["Stop"]


def test_init_reports_a_write_that_fails(repo, capsys, monkeypatch):
    from pathlib import Path

    def refuse(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_text", refuse)
    monkeypatch.setattr(gatecli, "_write", lambda path, text: refuse(path))
    code, out = _run(capsys, "init")
    assert code == 1 and "error:" in out and "Traceback" not in out


def test_events_goes_with_trust_only(repo, capsys):
    write_gates(repo, [gate_entry("ok", "gates/ok.py")], {"gates/ok.py": PASS})
    with pytest.raises(SystemExit) as done:
        main(["gate", "list", "--events", "x.jsonl"])
    assert done.value.code == 2


def test_init_hooks_local_finds_faildex_exe(tmp_path, monkeypatch, capsys):
    program = tmp_path / "tools" / "FAILDEX.EXE"
    program.parent.mkdir()
    program.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(program), "gate"])
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    assert _run(capsys, "init", "--hooks", "local")[0] == 0
    command = _settings(root, "settings.local.json")["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert str(program) in command and command.endswith(" hook --agent claude")


def test_trust_takes_the_values_of_an_adoption(repo, tmp_path):
    write_gates(repo, [gate_entry("readme", "gates/r.py")], {"gates/r.py": README_CHECK})
    gate = gates.load(repo)[0]
    digest = gatecli.trust(
        repo, gate, replay="refs/faildex/findings/k/1", replayed=3, missing=1, adoption_id="a1"
    )
    entry = gates.read_trust()["projects"][project_hash(repo)]["readme"]
    assert entry["replay"] == "refs/faildex/findings/k/1" and entry["trust_sha256"] == digest
    (trusted,) = events()
    assert (trusted["replay"], trusted["replayed"], trusted["missing"], trusted["adoption_id"]) == (
        "refs/faildex/findings/k/1", 3, 1, "a1"
    )


@pytest.mark.parametrize("action", ["list", "trust"])
def test_a_repository_git_cannot_read_is_one_error_line(repo, capsys, monkeypatch, action):
    from faildex import fingerprint as fp

    write_gates(repo, [gate_entry("ok", "gates/ok.py")], {"gates/ok.py": PASS})
    monkeypatch.setattr(sys, "stdin", _Tty())

    def broken(*args, **kwargs):
        raise fp.FingerprintError("git rev-parse failed (broken)")

    monkeypatch.setattr(fp, "project_hash", broken)
    code, out = _run(capsys, action)
    assert code == 1 and out.startswith("error:") and len(out.strip().splitlines()) == 1


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="POSIX permissions, not as root")
def test_init_in_a_folder_it_cannot_write_is_one_error_line(repo, capsys):
    repo.chmod(0o555)
    try:
        code, out = _run(capsys, "init")
    finally:
        repo.chmod(0o755)
    assert code == 1 and "error:" in out and "Traceback" not in out
    assert not (repo / gates.GATES_FILE).exists()


# Review round 2 -------------------------------------------------------------------------


@posix_links
def test_init_stops_at_a_link_loop_before_writing_anything(repo, capsys):
    (repo / ".claude").symlink_to(".claude2")
    (repo / ".claude2").symlink_to(".claude")
    code, out = _run(capsys, "init", "--hooks", "project")
    assert code == 1 and "error:" in out
    assert not (repo / gates.GATES_FILE).exists() and not (repo / "gates").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_init_gives_project_files_the_usual_permissions(repo, capsys):
    import stat

    (repo / ".claude").mkdir()
    settings = repo / ".claude" / "settings.json"
    settings.write_text("{}\n", encoding="utf-8")
    settings.chmod(0o640)
    umask = os.umask(0o022)
    try:
        assert _run(capsys, "init", "--hooks", "project")[0] == 0
    finally:
        os.umask(umask)
    assert stat.S_IMODE(settings.stat().st_mode) == 0o640  # kept
    for made in (repo / gates.GATES_FILE, repo / gatecli.STARTER_SCRIPT):
        assert stat.S_IMODE(made.stat().st_mode) == 0o644  # 0o666 & ~umask


def test_init_checks_each_target_again_just_before_writing_it(repo, capsys, monkeypatch):
    real = gatecli.inside
    seen = []

    def moved(root, target):
        seen.append(target.name)
        if target.name == "settings.json" and seen.count("settings.json") > 1:
            return None  # its folder became a link out of the project meanwhile
        return real(root, target)

    monkeypatch.setattr(gatecli, "inside", moved)
    code, out = _run(capsys, "init", "--hooks", "project")
    assert code == 1 and "error:" in out
    assert seen.count("settings.json") == 2
    assert not (repo / ".claude" / "settings.json").exists()
