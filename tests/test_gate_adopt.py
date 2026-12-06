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


@pytest.mark.skipif(NO_LINKS, reason="symbolic links need extra rights on Windows")
def test_a_past_file_link_to_outside_is_replaced_not_followed(repo, capsys, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("# outside, must stay\n", encoding="utf-8")
    os.utime(outside, (1_000_000, 1_000_000))
    script = repo / "gates/example.py"
    script.unlink()
    script.symlink_to(outside)
    (repo / "README.md").write_text("BAD\n", encoding="utf-8")
    record_review(capsys)
    script.unlink()
    script.write_text(README_CHECK, encoding="utf-8")
    (repo / "README.md").write_text("good\n", encoding="utf-8")
    code, out = run(capsys, "gate", "adopt", "example")
    assert outside.read_text(encoding="utf-8") == "# outside, must stay\n"
    assert outside.stat().st_mtime == 1_000_000
    assert code == 0 and "reproduced" in out and "1 replayed, 0 could not be used" in out


@pytest.mark.skipif(NO_LINKS, reason="symbolic links need extra rights on Windows")
def test_a_past_folder_link_to_outside_makes_the_state_missing(repo, capsys, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    (away / "example.py").write_text("# outside, must stay\n", encoding="utf-8")
    os.utime(away / "example.py", (1_000_000, 1_000_000))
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
    assert (away / "example.py").read_text(encoding="utf-8") == "# outside, must stay\n"
    assert (away / "example.py").stat().st_mtime == 1_000_000
    assert sorted(p.name for p in away.iterdir()) == ["example.py"]
    assert code == 1 and "1 could not be used" in out


def test_write_inside_refuses_every_way_out(tmp_path):
    base = (tmp_path / "base").resolve()
    base.mkdir()
    assert adopt.write_inside(base, "a/b/c.txt", b"x", 0o644)
    assert (base / "a/b/c.txt").read_bytes() == b"x"
    (base / "file").write_text("x")
    assert not adopt.write_inside(base, "file/c.txt", b"x", 0o644)  # a file as a folder
    (base / "dir").mkdir()
    assert not adopt.write_inside(base, "dir", b"x", 0o644)  # a folder as the target


# C9: what an export holds ----------------------------------------------------------------


def faithful_repo(root: Path) -> str:
    """A commit with export attributes, a Korean path, a runnable file and a link."""
    (root / ".gitattributes").write_text("kept.txt export-ignore\nsubst.txt export-subst\n")
    (root / "kept.txt").write_text("kept\n")
    (root / "subst.txt").write_text("$Format:%H$\n")
    (root / "한글").mkdir()
    (root / "한글/파일.txt").write_text("안녕\n", encoding="utf-8")
    (root / "run.sh").write_text("#!/bin/sh\n")
    os.chmod(root / "run.sh", 0o755)
    (root / "gone.txt").write_text("tracked, deleted later\n")
    if not NO_LINKS:
        os.symlink("kept.txt", root / "link")
    commit_all(root, "faithful")
    return git(root, "rev-parse", "HEAD").strip()


def test_a_past_export_is_the_commit_itself(tmp_path):
    root = init_repo(tmp_path / "repo")
    commit = faithful_repo(root)
    dest = (tmp_path / "out").resolve()
    adopt.export_past(root, commit, dest)
    listed = git(root, "ls-tree", "-r", "-z", "--name-only", commit).split("\0")
    for name in filter(None, listed):
        path = dest / name
        mode = git(root, "ls-tree", commit, "--", name).split()[0]
        if mode == "120000":
            assert os.readlink(path) == git(root, "cat-file", "blob", f"{commit}:{name}")
            continue
        blob = git(root, "cat-file", "blob", f"{commit}:{name}")
        assert path.read_bytes() == blob.encode("utf-8", "surrogateescape"), name
        if os.name != "nt":
            assert bool(path.stat().st_mode & stat.S_IXUSR) == (mode == "100755"), name
    assert (dest / "kept.txt").exists()  # export-ignore does not apply
    assert (dest / "subst.txt").read_text() == "$Format:%H$\n"  # export-subst neither


def test_a_current_export_copies_the_working_folder(tmp_path):
    root = init_repo(tmp_path / "repo")
    faithful_repo(root)
    (root / "gone.txt").unlink()
    (root / "new.txt").write_text("untracked\n")
    (root / "kept.txt").write_text("changed\n")
    dest = (tmp_path / "out").resolve()
    assert adopt.export_current(root, dest) is None
    assert not (dest / "gone.txt").exists()
    assert (dest / "new.txt").read_text() == "untracked\n"
    assert (dest / "kept.txt").read_text() == "changed\n"
    assert (dest / "한글/파일.txt").read_text(encoding="utf-8") == "안녕\n"
    if os.name != "nt":
        assert (dest / "run.sh").stat().st_mode & stat.S_IXUSR
    if not NO_LINKS:
        assert os.readlink(dest / "link") == "kept.txt"


def test_the_export_reads_the_project_objects_through_one_clean_line(tmp_path):
    """The alternates line ends in a bare newline on every system (a \\r would be read as
    part of the folder name, and the export would find no objects)."""
    root = init_repo(tmp_path / "repo")
    dest = (tmp_path / "out").resolve()
    assert adopt.export_current(root, dest) is None
    data = (dest / ".git" / "objects" / "info" / "alternates").read_bytes()
    assert data.endswith(b"/objects\n") and b"\r" not in data
    assert git(dest, "rev-parse", "HEAD").strip() == git(root, "rev-parse", "HEAD").strip()


def test_a_current_export_with_a_big_untracked_file_is_incomplete(tmp_path):
    root = init_repo(tmp_path / "repo")
    with open(root / "big.bin", "wb") as out:
        out.truncate(5 * 1024 * 1024 + 1)
    assert adopt.export_current(root, (tmp_path / "out").resolve()) is not None


def test_adoption_leaves_the_repository_as_it_was(repo, capsys):
    from gatekit import repo_state

    bad_then_fixed(repo, capsys)
    before = repo_state(repo)
    assert run(capsys, "gate", "adopt", "example")[0] == 0
    assert repo_state(repo) == before  # no object, index, HEAD, branch or file changed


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
