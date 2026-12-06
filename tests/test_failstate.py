"""The working state at a gate failure, as a commit and a ref under refs/faildex/ (A4)."""

import io
import os
import tarfile
from pathlib import Path

import pytest
from gatekit import commit_all, git, init_repo, repo_state

from faildex import failstate
from faildex import fingerprint as fp

TS = "2026-12-06T01:02:03Z"


@pytest.fixture
def repo(tmp_path):
    root = init_repo(tmp_path / "repo")
    (root / "keep.txt").write_text("keep\n", encoding="utf-8")
    (root / "gone.txt").write_text("gone\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    commit_all(root, "files")
    (root / "keep.txt").write_bytes(b"edited\n")
    (root / "gone.txt").unlink()
    (root / "새 파일.txt").write_bytes(b"untracked\n")
    (root / "noise.log").write_text("ignored\n", encoding="utf-8")
    if os.name != "nt":
        (root / "link").symlink_to("keep.txt")
    return root


def _ref(n: str = "g") -> str:
    return failstate.failure_ref("sess", "prompt", n)


def _untouched(root):
    """Everything a failure state must leave as it was, objects aside."""
    _, *rest = repo_state(root)
    return rest


def test_the_state_commit_holds_the_working_state_and_nothing_real_changes(repo):
    before = _untouched(repo)
    kept = failstate.record_failure(repo, _ref(), TS)
    assert _untouched(repo) == before
    assert kept["ref"] == _ref() and kept["incomplete"] is False
    assert git(repo, "rev-parse", _ref()).strip() == kept["state_commit"]
    data = git(repo, "archive", "--format=tar", kept["state_commit"])
    names = {}
    with tarfile.open(fileobj=io.BytesIO(data.encode("utf-8", "surrogateescape"))) as tar:
        for member in tar.getmembers():
            if member.isfile():
                names[member.name] = tar.extractfile(member).read()
            elif member.issym():
                names[member.name] = ("link", member.linkname)
    assert names["keep.txt"] == b"edited\n"
    assert names["새 파일.txt"] == b"untracked\n"
    assert "gone.txt" not in names and "noise.log" not in names
    if os.name != "nt":
        assert names["link"] == ("link", "keep.txt")  # a link goes in as the link
    log = git(repo, "log", "-1", "--format=%an <%ae>|%cn|%ct|%s", kept["state_commit"])
    assert log.strip() == "faildex <faildex@localhost>|faildex|1796518923|faildex failure state"
    parent = git(repo, "rev-parse", f"{kept['state_commit']}^").strip()
    assert parent == git(repo, "rev-parse", "HEAD").strip()


def test_the_same_tree_and_time_give_the_same_commit(repo):
    first = failstate.snapshot(repo, TS)
    assert failstate.snapshot(repo, TS) == first
    assert failstate.snapshot(repo, "2026-12-06T01:02:04Z")["state_commit"] != first["state_commit"]


def test_an_existing_failure_ref_is_not_replaced(repo):
    first = failstate.record_failure(repo, _ref(), TS)
    (repo / "keep.txt").write_text("again\n", encoding="utf-8")
    second = failstate.record_failure(repo, _ref(), "2026-12-06T02:00:00Z")
    assert second["ref"] is None and second["state_commit"] != first["state_commit"]
    assert git(repo, "rev-parse", _ref()).strip() == first["state_commit"]


def test_the_oldest_ref_goes_when_there_are_more_than_200(repo):
    tree = git(repo, "write-tree").strip()
    stream = []
    for n in range(200):  # 200 old failure states, one git process
        ref = failstate.failure_ref("s", f"p{n:03d}", "g")
        stream.append(
            f"commit {ref}\ncommitter old <old@example.invalid> {1700000000 + n} +0000\n"
            f"data 3\nold\nM 040000 {tree} \"\"\n\n"
        )
    import subprocess

    subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=str(repo),
        input="".join(stream).encode(),
        env=fp.git_env(),
        check=True,
    )
    assert len(_refs(repo)) == 200
    failstate.record_failure(repo, _ref(), TS)
    refs = _refs(repo)
    assert len(refs) == 200
    assert failstate.failure_ref("s", "p000", "g") not in refs
    assert failstate.failure_ref("s", "p001", "g") in refs and _ref() in refs


def test_an_incomplete_state(repo):
    (repo / "big.bin").write_bytes(b"x" * (fp.BIG + 1))
    kept = failstate.record_failure(repo, _ref(), TS)
    assert kept["incomplete"] is True and kept["state_commit"]
    files = git(repo, "ls-tree", "-r", "--name-only", kept["state_commit"]).split("\n")
    assert "big.bin" not in files


def test_a_busy_lock_makes_nothing(repo, tmp_path):
    from faildex.locks import held

    lock = tmp_path / "busy.lock"
    count = len(_refs(repo))
    failstate.LOCK_WAIT, wait = 0.2, failstate.LOCK_WAIT
    try:
        with held(lock):
            kept = failstate.record_failure(repo, _ref(), TS, lock=lock)
    finally:
        failstate.LOCK_WAIT = wait
    assert kept["state_commit"] is None and len(_refs(repo)) == count


def test_ref_parts_escape_other_characters():
    assert failstate.ref_part("abc-1.2_x") == "abc-1.2_x"
    assert failstate.ref_part("a/b c") == "a%2Fb%20c"
    assert failstate.ref_part("한") == "%ED%95%9C"


def _refs(root):
    out = git(root, "for-each-ref", "--format=%(refname)", failstate.FAILURES)
    return [line for line in out.splitlines() if line]


# Review round 1: the gaps both reviewers named ---------------------------------------------


def test_a_repository_without_a_commit(tmp_path):
    root = init_repo(tmp_path / "empty", commit=False)
    (root / "first.txt").write_bytes(b"first\n")
    kept = failstate.record_failure(root, _ref(), TS)
    assert kept["ref"] == _ref() and kept["state_commit"]
    assert git(root, "rev-list", "--parents", "-n", "1", kept["state_commit"]).split() == [
        kept["state_commit"]
    ]  # no parent: HEAD names no commit yet
    assert git(root, "show", f"{kept['state_commit']}:first.txt") == "first\n"
    assert git(root, "rev-parse", "-q", "--verify", "HEAD", check=False) == ""


def test_inside_a_worktree(repo, tmp_path):
    other = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(other))
    (other / "keep.txt").write_bytes(b"in the worktree\n")
    kept = failstate.record_failure(other, _ref(), TS)
    assert kept["ref"] == _ref()
    assert git(repo, "show", f"{_ref()}:keep.txt") == "in the worktree\n"  # one ref store
    assert git(other, "status", "--porcelain=v1").strip() == "M keep.txt"


def test_an_interrupted_snapshot_leaves_no_temporary_index(repo, monkeypatch):
    import tempfile

    real = fp.git

    def interrupted(root, *args, **kwargs):
        if args and args[0] == "write-tree":
            raise KeyboardInterrupt
        return real(root, *args, **kwargs)

    monkeypatch.setattr(fp, "git", interrupted)
    folder = Path(tempfile.gettempdir())
    with pytest.raises(KeyboardInterrupt):
        failstate.snapshot(repo, TS)
    assert list(folder.glob("faildex-index-*")) == []


def test_the_lock_path_is_public(tmp_path):
    assert failstate.lock_path() == Path.home() / ".faildex" / "gate-state" / ".lock"
    assert failstate.lock_path(tmp_path / "x.lock") == tmp_path / "x.lock"


# Review round 2 ----------------------------------------------------------------------------


def test_a_snapshot_into_other_objects_makes_none_in_the_repository(repo, tmp_path):
    from gatekit import object_count

    objects = tmp_path / "objects"
    objects.mkdir()
    before = object_count(repo)
    state = failstate.snapshot(repo, TS, objects=objects)
    assert object_count(repo) == before
    assert sum(1 for p in objects.rglob("*") if p.is_file()) > 0
    env = fp.git_env({
        "GIT_OBJECT_DIRECTORY": str(objects),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(_objects_dir(repo)),
    })
    out = fp.git(repo, "ls-tree", "-r", "-z", "--name-only", state["tree"], env=env).stdout
    names = out.decode("utf-8").split("\0")
    assert "keep.txt" in names and "새 파일.txt" in names


def _objects_dir(root):
    path = Path(git(root, "rev-parse", "--git-path", "objects").strip())
    return path if path.is_absolute() else root / path
