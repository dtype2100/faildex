import shutil
from pathlib import Path

import pytest

from faildex import build
from faildex.cli import main
from faildex.store import open_store

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A tiny stand-in for `.tmp/data`, laid out like the real datasets."""
    data = tmp_path / "data"
    shutil.copytree(FIXTURES / "claude_code", data / "wisp" / "transcripts" / "proj")
    (data / "codex-trajectories").mkdir()
    for name in ("trajectories.train.jsonl", "trajectories.eval.jsonl"):
        shutil.copy(
            FIXTURES / "codex" / "trajectories.sample.jsonl", data / "codex-trajectories" / name
        )
    return data


def _count(db, query: str) -> int:
    return next(iter(db.execute(query)))["n"]


def test_build_store_writes_sources_and_pointers(data_dir, tmp_path):
    out = tmp_path / "store"
    result = build.build_store(data_dir, out)

    assert result["counts"]["Source"] == 2
    assert result["counts"]["Call"] > 0
    assert result["bytes"] > 0

    db = open_store(out)
    sessions = _count(db, "MATCH (n:Session) RETURN count(n) AS n")
    assert _count(db, "MATCH (:Session)-[r:FROM]->(:Source) RETURN count(r) AS n") == sessions
    paths = [r["p"] for r in db.execute("MATCH (c:Call) RETURN DISTINCT c.source_path AS p")]
    assert paths and all(p.startswith(("wisp/", "codex-trajectories/")) for p in paths)
    assert not any(str(tmp_path) in p for p in paths)
    db.close()


def test_build_store_is_repeatable(data_dir, tmp_path):
    first = build.build_store(data_dir, tmp_path / "store")["counts"]
    second = build.build_store(data_dir, tmp_path / "store")["counts"]
    assert first == second


def test_store_opens_read_only_from_committed_files_alone(data_dir, tmp_path):
    out = tmp_path / "store"
    expected = build.build_store(data_dir, out)["counts"]["Call"]

    # What a fresh clone has: no lock files and no write-ahead log.
    clone = tmp_path / "clone"
    shutil.copytree(
        out, clone, ignore=shutil.ignore_patterns("*.lock", ".cypherlite.writer", "wal")
    )
    db = open_store(clone)
    assert _count(db, "MATCH (n:Call) RETURN count(n) AS n") == expected
    with pytest.raises(Exception, match="(?i)read.?only|write"):
        db.execute("CREATE (:Scratch)")
    db.close()


def test_open_store_without_a_store(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_store(tmp_path / "nothing")


def test_cli_build_store(data_dir, tmp_path, capsys):
    assert main(["build-store", "--data", str(data_dir), "--out", str(tmp_path / "s")]) == 0
    assert "Call" in capsys.readouterr().out
    assert (
        main(["build-store", "--data", str(tmp_path / "none"), "--out", str(tmp_path / "s")]) == 1
    )


def test_ingest_builds_a_private_store_that_grows_without_duplicates(tmp_path, capsys):
    store = tmp_path / "private" / "store"
    claude = ["--claude", str(FIXTURES / "claude_code")]
    assert main(["ingest", *claude, "--store", str(store)]) == 0
    first = capsys.readouterr().out
    assert "ingested 6 calls" in first

    codex_file = str(FIXTURES / "codex" / "trajectories.sample.jsonl")
    assert main(["ingest", *claude, "--codex", codex_file, "--store", str(store)]) == 0
    assert "calls 13" in capsys.readouterr().out

    db = open_store(store)
    agents = {r["a"] for r in db.execute("MATCH (s:Session) RETURN s.agent AS a")}
    assert len(agents) == 2
    db.close()
    assert main(["rules", "--store", str(store)]) == 0


def test_ingest_needs_an_existing_source(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "empty-home"))  # Windows
    assert main(["ingest", "--store", str(tmp_path / "s")]) == 1
    assert "no agent logs in the default folders" in capsys.readouterr().out
    assert main(["ingest", "--claude", str(tmp_path / "none"), "--store", str(tmp_path / "s")]) == 1


def test_default_store_order_env_local_private_then_public(tmp_path, monkeypatch):
    from faildex.store import default_store

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    # nothing of your own yet: the public store that ships with faildex
    assert default_store().is_relative_to(tmp_path / "cache")
    # after `faildex ingest`: your own store
    private = home / ".faildex" / "store"
    private.mkdir(parents=True)
    (private / "manifest.json").write_text("{}")
    assert default_store() == private
    # inside a checkout: its committed store
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "manifest.json").write_text("{}")
    assert default_store().name == "store" and not default_store().is_absolute()
    # named explicitly: that one
    monkeypatch.setenv("FAILDEX_STORE", str(tmp_path / "elsewhere"))
    assert default_store() == tmp_path / "elsewhere"


def test_ingest_without_sources_reads_the_default_folders(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    fixture = Path(__file__).parent / "fixtures" / "antigravity"
    shutil.copytree(fixture, home / ".gemini" / "antigravity-cli")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    assert main(["ingest", "--store", str(tmp_path / "s")]) == 0
    out = capsys.readouterr().out
    assert "antigravity-cli" in out and "ingested 4 calls" in out


def test_a_failed_rebuild_keeps_the_old_store(tmp_path):
    from faildex.store import open_store

    out = tmp_path / "store"
    shutil.copytree(Path(__file__).resolve().parents[1] / "store", out)
    with pytest.raises(FileNotFoundError):
        build.build_store(tmp_path / "no-such-data", out)
    db = open_store(out)
    try:
        assert build.counts(db)["Call"] > 0
    finally:
        db.close()
    assert not (tmp_path / ".store.building").exists()


# --- QA1 A01: build-store never deletes a folder that is not a store ------------------


def test_cli_build_store_refuses_a_folder_that_is_not_a_store(data_dir, tmp_path, capsys):
    """A project's own `store/` (the default --out) keeps its files; nothing is built in."""
    out = tmp_path / "shop" / "store"
    (out / "src").mkdir(parents=True)
    (out / "NOTES.md").write_text("my notes\n", encoding="utf-8")
    (out / "src" / "index.js").write_text("export const store = {}\n", encoding="utf-8")

    code = main(["build-store", "--data", str(data_dir), "--out", str(out)])

    assert code != 0
    said = capsys.readouterr().out
    assert "no store in it" in said and "--out" in said
    assert (out / "NOTES.md").read_text(encoding="utf-8") == "my notes\n"
    assert (out / "src" / "index.js").is_file()
    assert sorted(p.name for p in out.iterdir()) == ["NOTES.md", "src"]
    assert not any(p.name.startswith(".store") for p in out.parent.iterdir())


def test_cli_build_store_refuses_a_file(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    out.write_text("not a folder\n", encoding="utf-8")

    assert main(["build-store", "--data", str(data_dir), "--out", str(out)]) != 0
    assert out.read_text(encoding="utf-8") == "not a folder\n"


def test_build_store_replaces_an_existing_store_and_fills_an_empty_folder(data_dir, tmp_path):
    out = tmp_path / "store"
    out.mkdir()
    build.build_store(data_dir, out)  # an empty folder is fine
    build.build_store(data_dir, out)  # and so is a store
    db = open_store(out)
    assert _count(db, "MATCH (n:Source) RETURN count(n) AS n") == 2
    db.close()


# --- QA1 A05: build-store takes the store's write lock, as every other writer does --------


def test_build_store_waits_for_the_write_lock(data_dir, tmp_path):
    import threading
    import time

    from faildex.locks import held
    from faildex.store import _write_lock

    out = tmp_path / "store"
    done = threading.Event()
    worker = threading.Thread(target=lambda: (build.build_store(data_dir, out), done.set()))
    with held(_write_lock(out)):  # an ingest, or another build-store, is writing
        worker.start()
        time.sleep(2)
        assert not done.is_set() and not (out / "manifest.json").exists()
    worker.join(60)
    assert done.is_set()
    db = open_store(out)
    assert _count(db, "MATCH (n:Source) RETURN count(n) AS n") == 2
    db.close()


def test_two_build_stores_at_once_leave_a_store_that_opens(data_dir, tmp_path):
    import subprocess
    import sys

    out = tmp_path / "store"
    argv = [sys.executable, "-m", "faildex.cli", "build-store", "--data", str(data_dir)]
    runs = [subprocess.Popen([*argv, "--out", str(out)], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True) for _ in range(3)]
    outputs = [run.communicate(timeout=120)[0] for run in runs]
    assert [run.returncode for run in runs] == [0, 0, 0], outputs
    db = open_store(out)
    assert _count(db, "MATCH (n:Source) RETURN count(n) AS n") == 2
    db.close()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".store")) == [
        ".store.write-lock"
    ]


# --- PR #61 review S1: replace only a folder faildex made, or one of Relate's files only ---


def _relate_lookalike(folder: Path) -> None:
    """A minimal Relate manifest (empty parts): Relate's format, nobody's store."""
    import json

    folder.mkdir(parents=True)
    manifest = {"format_version": 5, "node_parts": [], "rel_parts": []}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_a_relate_manifest_beside_user_files_is_refused(data_dir, tmp_path, capsys):
    out = tmp_path / "shop" / "store"
    _relate_lookalike(out)
    (out / "NOTES.md").write_text("mine\n", encoding="utf-8")

    assert main(["build-store", "--data", str(data_dir), "--out", str(out)]) == 1
    assert "no store in it" in capsys.readouterr().out
    assert (out / "NOTES.md").read_text(encoding="utf-8") == "mine\n"
    assert sorted(p.name for p in out.iterdir()) == ["NOTES.md", "manifest.json"]


def test_ingest_refuses_the_same_folder(tmp_path, capsys):
    out = tmp_path / "store"
    _relate_lookalike(out)
    (out / "NOTES.md").write_text("mine\n", encoding="utf-8")
    claude = ["--claude", str(FIXTURES / "claude_code")]
    assert main(["ingest", *claude, "--store", str(out)]) == 1
    assert (out / "NOTES.md").is_file()


def test_stores_faildex_makes_carry_its_mark(data_dir, tmp_path):
    from faildex.store import STORE_MARK

    built = tmp_path / "built"
    build.build_store(data_dir, built)
    assert (built / STORE_MARK).is_file()
    ingested = tmp_path / "ingested"
    assert main(["ingest", "--claude", str(FIXTURES / "claude_code"), "--store", str(ingested)]) == 0
    assert (ingested / STORE_MARK).is_file()


def test_a_marked_store_and_an_unmarked_old_one_are_replaced(data_dir, tmp_path):
    from faildex.store import STORE_MARK

    marked = tmp_path / "marked"
    build.build_store(data_dir, marked)
    build.build_store(data_dir, marked)  # (1) faildex's mark
    old = tmp_path / "old"
    build.build_store(data_dir, old)
    (old / STORE_MARK).unlink()  # a store from before the mark: Relate's files only
    build.build_store(data_dir, old)  # (2)
    assert (old / STORE_MARK).is_file()


def test_the_committed_public_store_is_replaced_and_keeps_no_mark_in_git(data_dir, tmp_path):
    """`make build-store` on a checkout: store/ as committed (no mark) is Relate's files only."""
    out = tmp_path / "store"
    shutil.copytree(Path(__file__).resolve().parents[1] / "store", out)
    build.build_store(data_dir, out)
    gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert ".faildex-store" in gitignore


def test_build_store_counts_and_sizes_its_store_inside_the_lock(data_dir, tmp_path, monkeypatch):
    """Review S3: the counts were read after the lock was let go, racing the next build."""
    from contextlib import contextmanager

    from faildex import locks

    state = {"held": False, "checked": []}
    real = locks.held_saying

    @contextmanager
    def watched(path, waiting):
        with real(path, waiting) as got:
            state["held"] = True
            try:
                yield got
            finally:
                state["held"] = False

    def counted(db):
        state["checked"].append(("counts", state["held"]))
        return real_counts(db)

    def sized(path):
        state["checked"].append(("size", state["held"]))
        return real_size(path)

    real_counts, real_size = build.counts, build._size
    monkeypatch.setattr(locks, "held_saying", watched)
    monkeypatch.setattr(build, "counts", counted)
    monkeypatch.setattr(build, "_size", sized)
    result = build.build_store(data_dir, tmp_path / "store")
    assert result["counts"]["Source"] == 2
    assert state["checked"] and all(held for _, held in state["checked"]), state["checked"]


# --- review S5: --out . and symlinks, a swap that fails, errors in one line ---------------


def test_out_dot_builds_in_the_current_folder(data_dir, tmp_path, monkeypatch, capsys):
    import os

    here = tmp_path / "empty"
    here.mkdir()
    monkeypatch.chdir(here)
    code = main(["build-store", "--data", str(data_dir), "--out", "."])
    monkeypatch.chdir(tmp_path)
    left = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("."))
    assert left == [".empty.write-lock"]  # no work folder left, inside or beside
    if os.name == "nt":
        # Windows will not rename the folder a process is in: one line, the folder kept.
        out = capsys.readouterr().out
        assert code == 1 and out.startswith("error: could not rebuild") and here.is_dir()
        return
    assert code == 0 and (here / "manifest.json").is_file()


def test_a_symlinked_out_is_built_where_it_points(data_dir, tmp_path):
    real = tmp_path / "real" / "store"
    build.build_store(data_dir, real)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    build.build_store(data_dir, link)
    assert link.is_symlink() and (real / "manifest.json").is_file()


def test_a_swap_that_fails_puts_the_old_store_back(data_dir, tmp_path, monkeypatch, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    before = sorted(p.name for p in (out / "nodes").iterdir())
    real_rename = Path.rename

    def rename(self, target):
        if ".building-" in self.name:
            raise OSError(16, "Device or resource busy")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    code = main(["build-store", "--data", str(data_dir), "--out", str(out)])
    out_text = capsys.readouterr().out
    assert code == 1 and out_text.startswith("error: ") and "Traceback" not in out_text
    assert sorted(p.name for p in (out / "nodes").iterdir()) == before
    assert [p.name for p in tmp_path.iterdir() if ".building-" in p.name or ".old-" in p.name] == []


def test_a_build_store_os_error_is_one_line(data_dir, tmp_path, capsys):
    import os

    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        return
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        code = main(["build-store", "--data", str(data_dir), "--out", str(locked / "store")])
    finally:
        locked.chmod(0o755)
    out = capsys.readouterr().out
    assert code == 1 and out.startswith("error: could not") and "Traceback" not in out
