"""The working folder's fingerprint and the paths changed between two (A3).

Each case checks the changed paths, and that taking the fingerprint left the repository
as it was: object count, index bytes, HEAD, branches, the working tree's status.
"""

import os

import pytest
from gatekit import commit_all, git, init_repo, repo_state

from faildex import fingerprint as fp

windows = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes and links")


@pytest.fixture
def repo(tmp_path):
    root = init_repo(tmp_path / "repo")
    (root / "keep.txt").write_text("keep\n", encoding="utf-8")
    (root / "gone.txt").write_text("gone\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
    commit_all(root, "files")
    return root


def _changed(root, before):
    state = repo_state(root)
    after = fp.fingerprint(root)
    assert repo_state(root) == state  # a look changes nothing
    return fp.changed_paths(root, before, after), after


def test_added_modified_deleted_and_untracked_files(repo):
    start = fp.fingerprint(repo)
    assert start["dirty"] == {}
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    (repo / "gone.txt").unlink()
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    (repo / "sub").mkdir()
    (repo / "sub" / "deep.txt").write_text("deep\n", encoding="utf-8")
    (repo / "ignored.log").write_text("noise\n", encoding="utf-8")
    git(repo, "add", "new.txt")
    paths, now = _changed(repo, start)
    assert paths == ["README.md", "gone.txt", "new.txt", "sub/deep.txt"]
    assert now["dirty"]["gone.txt"] == "deleted"
    assert now["dirty"]["new.txt"].startswith("file:")
    assert not fp.same_state(start, now)
    assert fp.same_state(now, fp.fingerprint(repo))


@windows
def test_only_the_mode_of_an_already_changed_file(repo):
    (repo / "keep.txt").write_text("edited\n", encoding="utf-8")
    start = fp.fingerprint(repo)
    os.chmod(repo / "keep.txt", 0o755)
    paths, now = _changed(repo, start)
    assert paths == ["keep.txt"]
    assert start["dirty"]["keep.txt"].startswith("file:-:")
    assert now["dirty"]["keep.txt"].startswith("file:x:")


@windows
def test_a_link_whose_target_changes(repo):
    (repo / "link").symlink_to("keep.txt")
    start = fp.fingerprint(repo)
    assert start["dirty"]["link"] == "link:keep.txt"
    (repo / "link").unlink()
    (repo / "link").symlink_to("gone.txt")
    paths, _ = _changed(repo, start)
    assert paths == ["link"]


def test_a_commit_moves_head_and_its_paths_count(repo):
    start = fp.fingerprint(repo)
    (repo / "keep.txt").write_text("committed\n", encoding="utf-8")
    commit_all(repo, "edit")
    paths, now = _changed(repo, start)
    assert paths == ["keep.txt"] and now["dirty"] == {} and now["head"] != start["head"]


def test_the_first_commits_of_a_repository_without_one(tmp_path):
    root = init_repo(tmp_path / "empty", commit=False)
    start = fp.fingerprint(root)
    assert start == {"head": None, "dirty": {}}
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    commit_all(root, "a")
    (root / "b.txt").write_text("b\n", encoding="utf-8")
    commit_all(root, "b")
    paths, _ = _changed(root, start)
    assert paths == ["a.txt", "b.txt"]  # both commits' paths, not only the last one's


def test_inside_a_git_worktree(repo, tmp_path):
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-q", str(other))
    assert (other / ".git").is_file()
    start = fp.fingerprint(other)
    (other / "keep.txt").write_text("in the worktree\n", encoding="utf-8")
    paths, _ = _changed(other, start)
    assert paths == ["keep.txt"]
    assert fp.project_hash(other) == fp.project_hash(repo)


def test_an_inherited_git_index_file_is_ignored(repo, monkeypatch, tmp_path):
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    want = fp.fingerprint(repo)
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "elsewhere.index"))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    assert fp.fingerprint(repo) == want
    assert not (tmp_path / "elsewhere.index").exists()


def test_a_file_over_5_mb_is_hashed(repo):
    start = fp.fingerprint(repo)
    (repo / "big.bin").write_bytes(b"x" * (6 * 1024 * 1024))
    paths, now = _changed(repo, start)
    assert paths == ["big.bin"] and now["dirty"]["big.bin"].startswith("file:-:")


def test_more_bytes_than_the_cap_cannot_be_fingerprinted(repo, monkeypatch):
    monkeypatch.setattr(fp, "MAX_BYTES", 10)
    (repo / "README.md").write_text("more than ten bytes\n", encoding="utf-8")
    with pytest.raises(fp.FingerprintError, match="MB to hash"):
        fp.fingerprint(repo)


def test_a_korean_path(repo):
    start = fp.fingerprint(repo)
    (repo / "문서").mkdir()
    (repo / "문서" / "메모.txt").write_text("한글\n", encoding="utf-8")
    paths, _ = _changed(repo, start)
    assert paths == ["문서/메모.txt"]


def test_a_nested_repository_cannot_be_fingerprinted(repo):
    init_repo(repo / "nested")
    with pytest.raises(fp.FingerprintError) as found:
        fp.fingerprint(repo)
    assert found.value.paths == ["nested"]
    assert "nested repository" in found.value.describe()


def test_a_merge_in_progress_cannot_be_fingerprinted(repo):
    base = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "other")
    (repo / "keep.txt").write_text("other\n", encoding="utf-8")
    commit_all(repo, "other")
    git(repo, "checkout", "-q", base)
    (repo / "keep.txt").write_text("mine\n", encoding="utf-8")
    commit_all(repo, "mine")
    git(repo, "merge", "-q", "other", check=False)
    with pytest.raises(fp.FingerprintError):
        fp.fingerprint(repo)
    git(repo, "add", "keep.txt")  # resolved, but the merge is not committed yet
    with pytest.raises(fp.FingerprintError, match="merge"):
        fp.fingerprint(repo)


def test_outside_a_repository(tmp_path):
    assert fp.toplevel(tmp_path) is None


# Review round 1 -------------------------------------------------------------------------


def test_hashing_stops_once_the_bytes_read_pass_the_cap(tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(b"x" * (3 << 20))
    with pytest.raises(fp.FingerprintError, match="MB to hash"):
        fp.sha256_file(path, fp.Meter(limit=1 << 20))


def test_hashing_stops_past_the_deadline(tmp_path):
    import time

    path = tmp_path / "f.txt"
    path.write_bytes(b"x")
    with pytest.raises(fp.FingerprintError, match="too slow"):
        fp.sha256_file(path, fp.Meter(deadline=time.monotonic() - 1))


def test_a_deadline_already_past_gives_no_fingerprint_at_once(repo):
    import time

    started = time.monotonic()
    with pytest.raises(fp.FingerprintError, match="too slow"):
        fp.fingerprint(repo, time.monotonic() - 1)
    assert time.monotonic() - started < 1


def test_more_than_15_seconds_gives_no_fingerprint(repo, monkeypatch):
    monkeypatch.setattr(fp, "TIMEOUT", 0.0)
    with pytest.raises(fp.FingerprintError, match="too slow"):
        fp.fingerprint(repo)


def test_the_cap_message_names_the_largest_paths_first(repo, monkeypatch):
    monkeypatch.setattr(fp, "MAX_BYTES", 10)
    for name, size in (("a.txt", 20), ("b.txt", 50), ("c.txt", 30), ("d.txt", 40)):
        (repo / name).write_bytes(b"x" * size)
    with pytest.raises(fp.FingerprintError) as found:
        fp.fingerprint(repo)
    assert found.value.paths == ["b.txt", "d.txt", "c.txt"]


@windows
def test_a_special_file_gives_no_fingerprint(repo):
    # git lists no untracked FIFO (it is no change); one in a tracked file's place is
    (repo / "keep.txt").unlink()
    os.mkfifo(repo / "keep.txt")
    with pytest.raises(fp.FingerprintError, match="special file"):
        fp.fingerprint(repo)
