"""`faildex gate adopt`: a gate that came from a finding is trusted only after it passes now,
fails on the states the finding was recorded in, and passes on a clean copy of the working
folder; or, said out loud, with --no-replay (contract sections 3, 8 and 9).

Throwaway git repositories; gate scripts run with this Python. The terminal is faked by
swapping `sys.stdin.isatty`."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest
from gatekit import (
    CLOCK,
    README_CHECK,
    commit_all,
    events,
    gate_entry,
    git,
    hook,
    init_repo,
    payload,
    write_gates,
)

from faildex import adopt
from faildex import gate as gates
from faildex.cli import main
from faildex.fingerprint import project_hash
from faildex.review import finding_key

FINDING = "The readme still says BAD"
KEY = finding_key(FINDING)
INTENT = "claude-code:sess-old:p1"
NO_LINKS = os.name == "nt"


def finding_gate(gate_id="example", script="gates/example.py", **extra):
    return gate_entry(gate_id, script, origin="finding", finding=KEY, **extra)


def tty(monkeypatch, on=True):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: on, raising=False)


def run(capsys, *argv):
    code = main(list(argv))
    return code, capsys.readouterr().out


def record_review(capsys, *extra):
    code, out = run(capsys, "review", "add", "--human", "--intent", INTENT, "--finding", FINDING, *extra)
    assert code == 0, out


def trust_record() -> dict:
    return gates.read_trust()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """README says BAD when the finding is recorded, and is fixed now."""
    root = init_repo(tmp_path / "repo")
    write_gates(root, [finding_gate()], {"gates/example.py": README_CHECK})
    commit_all(root)
    monkeypatch.chdir(root)
    return root


def bad_then_fixed(root, capsys, *extra):
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys, *extra)
    (root / "README.md").write_text("good\n", encoding="utf-8")


# C5 --------------------------------------------------------------------------------------


def test_reproduced_preview_then_approval_in_a_terminal(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    commit = events()[-1]["state_commit"]
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0, out
    assert "reproduced" in out and commit[:12] in out
    assert "error: readme.md still says bad" in out  # the signature on the recorded state
    assert FINDING in out and KEY in out
    aid = re.search(r"Adoption id: ([0-9a-f]{8})", out).group(1)
    assert f"faildex gate adopt example --approve --expect {aid}" in out
    assert trust_record()["projects"] == {}  # a preview writes nothing
    assert [e["event"] for e in events()] == ["review"]

    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)
    assert code == 0, out
    entry = trust_record()["projects"][project_hash(repo)]["example"]
    gate = gates.load(repo)[0]
    assert entry["trust_sha256"] == gates.trust_hash(gate, repo)
    assert entry["replay"] == "reproduced" and entry["origin"] == "finding"
    assert entry["finding"] == KEY
    trusted = events()[-1]
    assert trusted["event"] == "gate_trusted" and trusted["replay"] == "reproduced"
    assert trusted["replayed"] == 1 and trusted["missing"] == 0
    assert trusted["adoption_id"] == aid and trusted["finding"] == KEY
    assert "session_id" not in trusted
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0 and "adopted already" in out


def test_the_adoption_id_follows_the_definition(repo, capsys):
    bad_then_fixed(repo, capsys)
    first = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    again = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    assert first == again
    (repo / "gates/example.py").write_text(README_CHECK + "# changed\n", encoding="utf-8")
    third = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    assert third != first


def test_states_are_counted_once_and_unusable_ones_as_missing(repo, capsys):
    bad_then_fixed(repo, capsys)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)  # the same tree at another second: maybe another commit
    record_review(capsys, "--no-snapshot")  # no state: missing
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0, out
    commits = {e["state_commit"] for e in events() if e.get("state_commit")}
    assert f"{len(commits)} replayed, 1 could not be used" in out


# C6 --------------------------------------------------------------------------------------


def test_a_gate_that_passes_on_the_recorded_state_is_refused(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    write_gates(repo, [finding_gate()], {"gates/example.py": "# gate: always passes\n"})
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "not adopted" in out and "passes on recorded state" in out
    assert "Adoption id" not in out
    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", "00000000")
    assert code == 1 and trust_record()["projects"] == {}


NEEDS_LOCAL = """# gate: fails unless local.cfg (ignored, never committed) is here, or README says BAD
import sys
from pathlib import Path

if not Path("local.cfg").exists() or "BAD" in Path("README.md").read_text():
    print("error: local.cfg is missing or README.md says BAD", file=sys.stderr)
    sys.exit(1)
"""


def test_a_gate_that_fails_on_a_clean_copy_is_refused(repo, capsys):
    (repo / ".gitignore").write_text("local.cfg\n", encoding="utf-8")
    (repo / "local.cfg").write_text("x\n", encoding="utf-8")
    write_gates(repo, [finding_gate()], {"gates/example.py": NEEDS_LOCAL})
    commit_all(repo)
    bad_then_fixed(repo, capsys)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "clean copy" in out and "--no-replay" in out
    assert trust_record()["projects"] == {}


def test_a_gate_that_fails_now_is_refused_before_any_replay(repo, capsys):
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "does not pass in the working folder" in out
    assert "recorded state" not in out


def test_a_flaky_gate_is_refused(repo, capsys):
    bad_then_fixed(repo, capsys)
    write_gates(repo, [finding_gate()], {"gates/example.py": CLOCK})
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "flaky" in out and trust_record()["projects"] == {}


def test_a_wrong_expect_and_no_terminal_are_refused(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    out = run(capsys, "gate", "adopt", "example")[1]
    aid = re.search(r"Adoption id: (\w+)", out).group(1)
    tty(monkeypatch, False)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)
    assert code == 1 and "terminal" in out
    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", "deadbeef")
    assert code == 1 and aid in out and "deadbeef" in out
    assert trust_record()["projects"] == {}
    assert [e["event"] for e in events()] == ["review"]


def test_a_project_gate_is_not_adopted_and_options_are_checked(repo, capsys, monkeypatch):
    write_gates(
        repo,
        [finding_gate(), gate_entry("plain", "gates/example.py")],
        {"gates/example.py": README_CHECK},
    )
    code, out = run(capsys, "gate", "adopt", "plain")
    assert code == 1 and "faildex gate trust plain" in out
    for argv in (
        ["gate", "adopt"],
        ["gate", "adopt", "example", "plain"],
        ["gate", "adopt", "example", "--approve"],
        ["gate", "adopt", "example", "--expect", "abc"],
        ["gate", "run", "--no-replay"],
        ["gate", "trust", "--approve", "--expect", "abc"],
    ):
        with pytest.raises(SystemExit) as done:
            main(argv)
        assert done.value.code == 2, argv
        capsys.readouterr()
    tty(monkeypatch)
    code, out = run(capsys, "gate", "trust", "example")
    assert code == 1 and "faildex gate adopt example" in out


# C7 --------------------------------------------------------------------------------------


def test_no_usable_state_needs_no_replay(repo, capsys, monkeypatch):
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys, "--no-snapshot")
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "no recorded state can be replayed" in out
    assert "faildex gate adopt example --no-replay" in out
    code, out = run(capsys, "gate", "adopt", "example", "--no-replay")
    assert code == 0 and "Replay: none" in out
    aid = re.search(r"Adoption id: (\w+)", out).group(1)
    assert f"faildex gate adopt example --approve --expect {aid} --no-replay" in out
    tty(monkeypatch)
    assert run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)[0] == 1
    code, out = run(capsys, "gate", "adopt", "example", "--no-replay", "--approve", "--expect", aid)
    assert code == 0, out
    entry = trust_record()["projects"][project_hash(repo)]["example"]
    assert entry["replay"] == "none"
    last = events()[-1]
    assert last["replay"] == "none" and last["replayed"] == 0 and last["missing"] == 0


def test_an_incomplete_state_is_missing(repo, capsys):
    with open(repo / "big.bin", "wb") as out:
        out.truncate(5 * 1024 * 1024 + 1)
    bad_then_fixed(repo, capsys)
    assert events()[-1]["incomplete"] is True
    (repo / "big.bin").unlink()  # the working state itself must be whole
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "no recorded state can be replayed (1 could not be used)" in out


def test_a_state_whose_commit_is_gone_is_missing(repo, capsys, tmp_path):
    other = init_repo(tmp_path / "other")
    (other / "README.md").write_text("BAD\n", encoding="utf-8")
    log = Path.home() / ".faildex" / "events.jsonl"
    os.chdir(other)
    record_review(capsys)
    os.chdir(repo)
    assert events(log)[-1]["state_commit"]
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "1 could not be used" in out


# C8: never write outside the temporary folder ---------------------------------------------


def outside_file(tmp_path: Path, name: str = "outside.py") -> Path:
    outside = tmp_path / name
    outside.write_bytes(b"# outside, must stay\n")
    os.chmod(outside, 0o600)
    os.utime(outside, (1_000_000, 1_000_000))
    return outside


def unchanged(path: Path) -> bool:
    info = path.stat()
    return (
        path.read_bytes() == b"# outside, must stay\n"
        and info.st_mtime == 1_000_000
        and (os.name == "nt" or stat.S_IMODE(info.st_mode) == 0o600)
    )


@pytest.mark.skipif(NO_LINKS, reason="symbolic links need extra rights on Windows")
def test_a_past_file_link_to_outside_is_replaced_in_the_index(repo, capsys, tmp_path):
    outside = outside_file(tmp_path)
    script = repo / "gates/example.py"
    script.unlink()
    script.symlink_to(outside)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)
    script.unlink()
    script.write_text(README_CHECK, encoding="utf-8")
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert unchanged(outside)
    assert code == 0 and "reproduced" in out and "1 replayed, 0 could not be used" in out


@pytest.mark.skipif(NO_LINKS, reason="symbolic links need extra rights on Windows")
def test_a_past_folder_link_to_outside_is_replaced_in_the_index(repo, capsys, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    inside = outside_file(away, "example.py")
    git(repo, "rm", "-q", "-r", "--cached", "gates")
    (repo / "gates/example.py").unlink()
    (repo / "gates").rmdir()
    (repo / "gates").symlink_to(away, target_is_directory=True)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)
    (repo / "gates").unlink()
    (repo / "gates").mkdir()
    (repo / "gates/example.py").write_text(README_CHECK, encoding="utf-8")
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert unchanged(inside) and sorted(p.name for p in away.iterdir()) == ["example.py"]
    assert code == 0 and "1 replayed, 0 could not be used" in out


@pytest.mark.skipif(
    NO_LINKS or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="links and read-only folders behave differently here",
)
def test_cleaning_up_never_follows_a_link_out(tmp_path):
    """A temporary folder that will not go (a read-only folder holding a link to a file
    outside) is cleaned up without changing the file the link points at."""
    outside = outside_file(tmp_path)
    work = tmp_path / "work"
    (work / "locked").mkdir(parents=True)
    os.symlink(outside, work / "locked" / "link")
    os.chmod(work / "locked", 0o500)
    adopt._remove(work)
    assert unchanged(outside) and not work.exists()


# C9: what an export holds ----------------------------------------------------------------


def faithful_repo(root: Path) -> str:
    """A commit with export and content attributes, a Korean path, a runnable file and a
    link."""
    (root / ".gitattributes").write_bytes(
        b"kept.txt export-ignore\nsubst.txt export-subst\nident.txt ident\n"
        b"crlf.txt eol=crlf\nmarked.txt filter=mark\nenc.txt working-tree-encoding=UTF-16\n"
    )
    for name, data in (
        ("kept.txt", b"kept\n"),
        ("subst.txt", b"$Format:%H$\n"),
        ("ident.txt", b"$Id$\n"),
        ("crlf.txt", b"a\nb\n"),
        ("marked.txt", b"marked\n"),
        ("enc.txt", "text\n".encode("utf-16")),
        ("plain.txt", b"a\nb\n"),
        ("gone.txt", b"tracked, deleted later\n"),
    ):
        (root / name).write_bytes(data)
    (root / "한글").mkdir()
    (root / "한글/파일.txt").write_bytes("안녕\n".encode())
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(root / "run.sh", 0o755)
    if not NO_LINKS:
        os.symlink("kept.txt", root / "link")
    commit_all(root, "faithful")
    return git(root, "rev-parse", "HEAD").strip()


def user_config_with_a_smudge_filter(tmp_path: Path) -> Path:
    """The user's global git config: autocrlf on, and a smudge and a clean filter that
    leave a mark."""
    marker = tmp_path / "smudge-ran"
    script = tmp_path / "smudge.py"
    script.write_text(
        "# gate test filter: leaves a mark, passes the content through\n"
        f"import sys\nopen({str(marker)!r}, 'a').write('x')\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n",
        encoding="utf-8",
    )
    exe, path = Path(sys.executable).as_posix(), script.as_posix()
    (Path.home() / ".gitconfig").write_text(
        f'[core]\n\tautocrlf = true\n[filter "mark"]\n\tsmudge = "{exe}" "{path}"\n'
        f'\tclean = "{exe}" "{path}"\n',
        encoding="utf-8",
    )
    return marker


def tree_files(folder: Path) -> dict:
    found = {}
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if path.is_symlink():
            found[rel] = ("link", os.readlink(path))
        elif path.is_file():
            found[rel] = ("file", path.read_bytes(), bool(path.stat().st_mode & stat.S_IXUSR))
    return found


def test_a_past_export_follows_the_tree_not_the_users_git_config(tmp_path):
    root = init_repo(tmp_path / "repo")
    commit = faithful_repo(root)
    marker = user_config_with_a_smudge_filter(tmp_path)
    workspace = adopt.Workspace(root)
    try:
        tree = workspace.tree_of(commit)
        first = tree_files(workspace.checkout(tree, "first"))
        second = tree_files(workspace.checkout(tree, "second"))
    finally:
        workspace.close()
    assert first == second  # the same tree comes out the same
    assert not marker.exists()  # no filter command ran
    for name in ("kept.txt", "subst.txt", "marked.txt", "plain.txt", "gone.txt", "한글/파일.txt"):
        blob = subprocess_blob(root, commit, name)
        assert first[name][1] == blob, name  # autocrlf, export-* and the filter: none apply
    assert first["ident.txt"][1].startswith(b"$Id: ")  # the tree's own attributes do
    if os.name != "nt":
        assert first["run.sh"][2] and not first["plain.txt"][2]
    if not NO_LINKS:
        assert first["link"] == ("link", "kept.txt")


def subprocess_blob(root: Path, commit: str, name: str) -> bytes:
    import subprocess

    from faildex.fingerprint import git_env

    done = subprocess.run(
        ["git", "cat-file", "blob", f"{commit}:{name}"], cwd=str(root), capture_output=True,
        env=git_env(), check=True,
    )
    return done.stdout


def test_the_current_state_skips_deleted_files_and_keeps_new_ones(tmp_path):
    root = init_repo(tmp_path / "repo")
    faithful_repo(root)
    (root / "gone.txt").unlink()
    (root / "new.txt").write_bytes(b"untracked\n")
    (root / "kept.txt").write_bytes(b"changed\n")
    workspace = adopt.Workspace(root)
    try:
        tree, incomplete = workspace.current("2026-12-06T00:00:00Z")
        files = tree_files(workspace.checkout(tree, "now"))
    finally:
        workspace.close()
    assert incomplete is False and "gone.txt" not in files
    assert files["new.txt"][1] == b"untracked\n" and files["kept.txt"][1] == b"changed\n"
    assert files["한글/파일.txt"][1] == "안녕\n".encode()


def big_file(root: Path) -> None:
    with open(root / "big.bin", "wb") as out:
        out.truncate(5 * 1024 * 1024 + 1)


@pytest.mark.parametrize(
    "make",
    [
        big_file,
        lambda root: init_repo(root / "nested"),
    ],
    ids=["big untracked file", "nested repository"],
)
def test_a_current_state_that_cannot_be_kept_whole_is_incomplete(tmp_path, make):
    root = init_repo(tmp_path / "repo")
    make(root)
    workspace = adopt.Workspace(root)
    try:
        assert workspace.current("2026-12-06T00:00:00Z")[1] is True
    finally:
        workspace.close()


def test_the_export_reads_the_project_objects_through_one_clean_line(tmp_path):
    """Each alternates line ends in a bare newline on every system (a \\r would be read as
    part of the folder name, and the export would find no objects)."""
    root = init_repo(tmp_path / "repo")
    workspace = adopt.Workspace(root)
    try:
        dest = workspace.checkout(workspace.tree_of("HEAD"), "now")
        data = (dest / ".git" / "objects" / "info" / "alternates").read_bytes()
        assert b"\r" not in data and data.endswith(b"/objects\n")
        # exactly the blob (gatekit writes it in text mode, so on Windows it holds \r\n)
        assert (dest / "README.md").read_bytes() == subprocess_blob(root, "HEAD", "README.md")
    finally:
        workspace.close()


def test_adoption_leaves_the_repository_as_it_was(repo, capsys):
    from gatekit import repo_state

    bad_then_fixed(repo, capsys)
    before = repo_state(repo)
    assert run(capsys, "gate", "adopt", "example")[0] == 0
    assert repo_state(repo) == before  # no object, index, HEAD, branch or file changed


def test_a_big_untracked_file_now_refuses_the_replay(repo, capsys):
    bad_then_fixed(repo, capsys)
    big_file(repo)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "cannot be kept whole" in out and "--no-replay" in out


# M3: what is approved is what was checked -------------------------------------------------


def test_files_changed_between_check_and_writing_are_refused(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    aid = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    real = adopt.check

    def then_edit(*args, **kwargs):
        found = real(*args, **kwargs)
        (repo / "gates/example.py").write_text(README_CHECK + "# edited meanwhile\n")
        return found

    monkeypatch.setattr(adopt, "check", then_edit)
    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)
    assert code == 1 and "changed" in out
    assert trust_record()["projects"] == {} and [e["event"] for e in events()] == ["review"]


def test_files_changed_during_the_check_are_refused(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    real = adopt.Workspace.current

    def then_edit(self, ts):
        found = real(self, ts)
        (repo / "gates/example.py").write_text(README_CHECK + "# edited meanwhile\n")
        return found

    monkeypatch.setattr(adopt.Workspace, "current", then_edit)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "changed while" in out and "Adoption id" not in out


def test_what_is_recorded_is_the_hash_that_was_checked(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    out = run(capsys, "gate", "adopt", "example")[1]
    aid = re.search(r"Adoption id: (\w+)", out).group(1)
    checked = gates.trust_hash(gates.load(repo)[0], repo)
    tty(monkeypatch)
    assert run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)[0] == 0
    assert trust_record()["projects"][project_hash(repo)]["example"]["trust_sha256"] == checked
    assert events()[-1]["trust_sha256"] == checked


# M6 and M10 ------------------------------------------------------------------------------


def fixed_time(monkeypatch, ts="2026-12-06T01:02:03Z"):
    from faildex import events as ev

    monkeypatch.setattr(ev, "now", lambda: ts)


def test_two_reviews_of_one_state_replay_it_once(repo, capsys, monkeypatch):
    fixed_time(monkeypatch)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)
    record_review(capsys)
    reviews = events()
    assert reviews[0]["state_commit"] == reviews[1]["state_commit"]
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0 and "1 replayed, 0 could not be used" in out


def test_a_complete_review_of_a_commit_counts_even_after_an_incomplete_one(repo, capsys, monkeypatch):
    fixed_time(monkeypatch)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    with open(repo / "big.bin", "wb") as out:
        out.truncate(5 * 1024 * 1024 + 1)
    record_review(capsys)
    (repo / "big.bin").unlink()
    record_review(capsys)
    first, second = events()
    assert first["state_commit"] == second["state_commit"]
    assert (first["incomplete"], second["incomplete"]) == (True, False)
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0 and "1 replayed, 0 could not be used" in out


INVALID_WHEN_BAD = """# gate: writes into the working folder while README.md says BAD
from pathlib import Path

if "BAD" in Path("README.md").read_text():
    Path("made-by-gate.txt").write_text("x")
"""
SLOW_WHEN_BAD = """# gate: runs past its time limit while README.md says BAD
import time
from pathlib import Path

if "BAD" in Path("README.md").read_text():
    time.sleep(10)
"""
INVALID_ON_A_CLEAN_COPY = """# gate: fails on BAD; where local.cfg (ignored) is missing it writes a file
import sys
from pathlib import Path

if "BAD" in Path("README.md").read_text():
    print("error: README.md says BAD", file=sys.stderr)
    sys.exit(1)
if not Path("local.cfg").exists():
    Path("made-by-gate.txt").write_text("made")
"""


@pytest.mark.parametrize(
    "script, extra, words",
    [
        (INVALID_WHEN_BAD, {}, "invalid"),
        (SLOW_WHEN_BAD, {"timeout": 2}, "error (timeout)"),
    ],
)
def test_an_unsettled_result_on_a_recorded_state_is_refused(repo, capsys, script, extra, words):
    bad_then_fixed(repo, capsys)
    write_gates(repo, [finding_gate(**extra)], {"gates/example.py": script})
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and words in out and "on recorded state" in out


def test_an_unsettled_result_on_the_clean_copy_is_refused(repo, capsys):
    (repo / ".gitignore").write_text("local.cfg\n", encoding="utf-8")
    (repo / "local.cfg").write_text("x\n", encoding="utf-8")
    write_gates(repo, [finding_gate()], {"gates/example.py": INVALID_ON_A_CLEAN_COPY})
    commit_all(repo)
    bad_then_fixed(repo, capsys)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "clean copy" in out and "invalid" in out


def test_a_files_entry_that_is_not_a_regular_file_now_is_refused(repo, capsys):
    bad_then_fixed(repo, capsys)
    entry = finding_gate()
    entry["files"] = ["gates/example.py", "gates/helper.py"]  # helper.py is not there
    write_gates(repo, [entry], {"gates/example.py": README_CHECK})
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "gates/helper.py" in out and "not a regular file" in out


def test_an_old_adoption_id_after_the_files_changed_is_refused(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    aid = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    (repo / "gates/example.py").write_text(README_CHECK + "# changed after the preview\n")
    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)
    assert code == 1 and aid in out and trust_record()["projects"] == {}


# The Stop hook runs a finding gate only once it is adopted --------------------------------


def test_an_unadopted_finding_gate_never_runs_in_the_stop_hook(repo, capsys, monkeypatch):
    marker = repo.parent / "ran.txt"
    script = f"# gate: leaves a mark outside, then fails\nopen({str(marker)!r}, 'a').write('x')\nraise SystemExit(1)\n"
    write_gates(repo, [finding_gate(when=["*"])], {"gates/example.py": script})
    commit_all(repo)
    assert hook(monkeypatch, capsys, payload("UserPromptSubmit", repo))[1] == ""
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    code, out = hook(monkeypatch, capsys, payload("Stop", repo))
    assert code == 0 and out == "" and not marker.exists()
    assert json.dumps(events()).count("gate_failed") == 0


# Q1: the runner's own git (its fingerprint) reads no user configuration either ------------

TOUCH_MARKED = """# gate: gives marked.txt another time, so git status must read it again
import os

os.utime("marked.txt", (1_000_000, 1_000_000))
"""


def test_running_a_state_runs_no_filter_from_the_users_git_config(tmp_path):
    root = init_repo(tmp_path / "repo")
    (root / ".gitattributes").write_bytes(b"marked.txt filter=mark\n")
    (root / "marked.txt").write_bytes(b"marked\n")
    write_gates(root, [gate_entry("touch", "gates/touch.py")], {"gates/touch.py": TOUCH_MARKED})
    commit_all(root)
    marker = user_config_with_a_smudge_filter(tmp_path)
    gate = gates.load(root)[0]
    workspace = adopt.Workspace(root)
    try:
        result = workspace.run(gate, workspace.tree_of("HEAD"))
    finally:
        workspace.close()
    assert result.verdict == "pass", result
    assert not marker.exists()  # neither the checkout nor the runner's git status ran it


# Q2: the gate file is read again at each point -----------------------------------------------


def edit_gate_file(root: Path, how: str) -> None:
    target = root / gates.GATES_FILE
    if how == "broken":
        target.write_text("{not json", encoding="utf-8")
        return
    data = json.loads(target.read_text(encoding="utf-8"))
    if how == "removed":
        data["gates"] = []
    elif how == "when":
        data["gates"][0]["when"] = ["docs/**"]
    elif how == "timeout":
        data["gates"][0]["timeout"] = 30
    target.write_text(json.dumps(data, indent=1), encoding="utf-8")


@pytest.mark.parametrize("how", ["when", "removed", "broken"])
def test_a_gate_file_changed_during_the_check_is_refused(repo, capsys, monkeypatch, how):
    bad_then_fixed(repo, capsys)
    real = adopt.Workspace.current

    def then_edit(self, ts):
        found = real(self, ts)
        edit_gate_file(repo, how)
        return found

    monkeypatch.setattr(adopt.Workspace, "current", then_edit)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 1 and "changed while" in out and "Adoption id" not in out


@pytest.mark.parametrize("how", ["timeout", "removed", "broken"])
def test_a_gate_file_changed_before_writing_is_refused(repo, capsys, monkeypatch, how):
    bad_then_fixed(repo, capsys)
    aid = re.search(r"Adoption id: (\w+)", run(capsys, "gate", "adopt", "example")[1]).group(1)
    real = adopt.check

    def then_edit(*args, **kwargs):
        found = real(*args, **kwargs)
        edit_gate_file(repo, how)
        return found

    monkeypatch.setattr(adopt, "check", then_edit)
    tty(monkeypatch)
    code, out = run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)
    assert code == 1 and "changed" in out
    assert trust_record()["projects"] == {} and [e["event"] for e in events()] == ["review"]


# Q5: an untracked special file git does not list is not part of the state -----------------


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_an_untracked_special_file_is_left_out_and_the_state_is_whole(repo, capsys):
    os.mkfifo(repo / "pipe")
    workspace = adopt.Workspace(repo)
    try:
        tree, incomplete = workspace.current("2026-12-06T00:00:00Z")
        assert incomplete is False and "pipe" not in tree_files(workspace.checkout(tree, "now"))
    finally:
        workspace.close()
    bad_then_fixed(repo, capsys)
    assert events()[-1]["incomplete"] is False
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0 and "reproduced" in out


# Q6: the user's repository is left exactly as it was, preview and approval -----------------


def whole_repo_state(root: Path) -> dict:
    """Every ref, the config and index bytes, HEAD, the names of all objects (loose and
    packed) and every working file."""
    from gatekit import git as run_git

    git_dir = root / ".git"
    names = run_git(root, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if path.is_symlink():
            files[rel] = ("link", os.readlink(path))
        elif path.is_file():
            files[rel] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return {
        "refs": run_git(root, "for-each-ref", "--format=%(refname) %(objectname)"),
        "config": (git_dir / "config").read_bytes(),
        "index": (git_dir / "index").read_bytes(),
        "head": (git_dir / "HEAD").read_bytes(),
        "objects": set(names.split()),
        "files": files,
    }


def test_preview_and_approval_leave_the_whole_repository_as_it_was(repo, capsys, monkeypatch):
    bad_then_fixed(repo, capsys)
    before = whole_repo_state(repo)
    code, out = run(capsys, "gate", "adopt", "example")
    assert code == 0
    assert whole_repo_state(repo) == before
    aid = re.search(r"Adoption id: (\w+)", out).group(1)
    tty(monkeypatch)
    assert run(capsys, "gate", "adopt", "example", "--approve", "--expect", aid)[0] == 0
    assert whole_repo_state(repo) == before


# A console that cannot show the finding's words ------------------------------------------


def test_gate_adopt_on_a_console_that_cannot_show_the_words(repo, capsys, monkeypatch):
    import io

    bad_then_fixed(repo, capsys)
    events_file = Path.home() / ".faildex" / "events.jsonl"
    rows = [json.loads(x) for x in events_file.read_text(encoding="utf-8").splitlines() if x]
    rows[0]["findings"][0]["text"] = "한글 지적"  # words the console cannot show
    events_file.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    assert main(["gate", "adopt", "example"]) == 0
    out.flush()
    assert "Adoption id" in out.buffer.getvalue().decode("cp1252")
