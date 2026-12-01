"""QA1: ingest edge cases (A06 read-only store, A07 waiting for another ingest, A08 a file
given for a folder)."""

import os
from pathlib import Path

import pytest

from faildex.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
CLAUDE = ["--claude", str(FIXTURES / "claude_code")]
NO_CHMOD = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)


def _chmod_tree(path: Path, mode_dir: int, mode_file: int) -> None:
    for root, dirs, files in os.walk(path):
        for name in files:
            os.chmod(os.path.join(root, name), mode_file)
        os.chmod(root, mode_dir)


@pytest.mark.skipif(NO_CHMOD, reason="chmod does not stop writes here")
def test_a_read_only_store_is_one_line_and_leaves_nothing(tmp_path, capsys):
    store = tmp_path / "private" / "store"
    assert main(["ingest", *CLAUDE, "--store", str(store)]) == 0
    capsys.readouterr()
    _chmod_tree(store, 0o555, 0o444)
    try:
        code = main(["ingest", *CLAUDE, "--store", str(store)])
        out = capsys.readouterr().out
    finally:
        _chmod_tree(store, 0o755, 0o644)
    assert code == 1
    assert out.startswith("error: could not write") and "Traceback" not in out
    assert sorted(p.name for p in store.parent.iterdir() if ".writing-" in p.name) == []


@pytest.mark.skipif(NO_CHMOD, reason="chmod does not stop writes here")
def test_a_read_only_folder_around_the_store_is_one_line(tmp_path, capsys):
    store = tmp_path / "private" / "store"
    assert main(["ingest", *CLAUDE, "--store", str(store)]) == 0
    capsys.readouterr()
    store.parent.chmod(0o555)
    try:
        code = main(["ingest", *CLAUDE, "--store", str(store)])
        out = capsys.readouterr().out
    finally:
        store.parent.chmod(0o755)
    assert code == 1 and out.startswith("error: could not write") and "Traceback" not in out


def test_an_ingest_that_waits_for_another_says_so(tmp_path, capsys):
    """A07: the second writer says on stderr that it waits, then does its work."""
    import threading
    import time

    from faildex.locks import held
    from faildex.store import _write_lock

    store = tmp_path / "private" / "store"
    store.parent.mkdir(parents=True)
    result = {}
    worker = threading.Thread(
        target=lambda: result.update(code=main(["ingest", *CLAUDE, "--store", str(store)]))
    )
    with held(_write_lock(store)):  # another ingest is writing
        worker.start()
        time.sleep(2)
        assert "code" not in result
        waiting = capsys.readouterr().err
    worker.join(60)
    assert "waiting for another faildex ingest or build-store" in waiting
    assert result["code"] == 0 and "ingested 6 calls" in capsys.readouterr().out


def test_an_ingest_that_does_not_wait_says_nothing_about_it(tmp_path, capsys):
    store = tmp_path / "private" / "store"
    assert main(["ingest", *CLAUDE, "--store", str(store)]) == 0
    assert "waiting" not in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--claude", "--codex-sessions", "--cursor", "--antigravity"])
def test_a_file_given_for_a_folder_option_is_refused(tmp_path, capsys, flag):
    """A08: a transcript file for a folder option was read as a folder with no logs:
    'ingested 0 calls', exit 0."""
    log = FIXTURES / "claude_code" / "sess-alpha.jsonl"
    store = tmp_path / "store"
    code = main(["ingest", flag, str(log), "--store", str(store)])
    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith("error: ") and "is a file" in out and str(log.parent) in out
    assert not store.exists()
