"""PR #61 review S8: edge cases of the QA1 fixes."""

import io
import os
import stat
import sys
from pathlib import Path

import pytest

from faildex import i18n, store
from faildex.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
NO_CHMOD = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)


@pytest.mark.skipif(NO_CHMOD, reason="chmod does not stop reads here")
def test_ingest_into_a_store_folder_it_cannot_read_is_one_line(tmp_path, capsys):
    target = tmp_path / "store"
    target.mkdir()
    (target / "x").write_text("x")
    target.chmod(0)
    try:
        code = main(["ingest", "--claude", str(FIXTURES / "claude_code"), "--store", str(target)])
    finally:
        target.chmod(0o755)
    out = capsys.readouterr().out
    assert code == 1 and out.startswith("error: ") and "Traceback" not in out


def test_codex_given_a_folder_is_refused(tmp_path, capsys):
    code = main(["ingest", "--codex", str(FIXTURES / "codex"), "--store", str(tmp_path / "s")])
    out = capsys.readouterr().out
    assert code == 1 and "is a folder" in out and "--codex" in out


def test_removal_retry_makes_a_read_only_file_writable_first(tmp_path):
    """On Windows a read-only file refuses to be deleted; the retry clears that first."""
    folder = tmp_path / "copy"
    folder.mkdir()
    file = folder / "part.parquet"
    file.write_text("x")
    file.chmod(stat.S_IRUSR)
    seen = []

    def remove(name):
        seen.append(os.access(name, os.W_OK))
        os.chmod(name, stat.S_IRUSR | stat.S_IWUSR)
        os.remove(name)

    store._retry_removal(remove, str(file), None)
    assert seen == [True] and not file.exists()


def test_the_waiting_note_shows_on_an_ascii_console(monkeypatch):
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="ascii", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stderr", console)
    store.say_waiting("~/.faildex/store")
    console.flush()
    text = raw.getvalue().decode("ascii")
    assert "waiting for another faildex ingest or build-store" in text and text.endswith("...\n")


def test_an_unreadable_rules_file_names_the_reason_even_without_strerror(
    public_copy, tmp_path, capsys, monkeypatch
):
    to = tmp_path / "rules.md"
    to.write_text("- When x\n", encoding="utf-8")
    real = Path.read_bytes

    def read_bytes(self):
        if self == to.resolve():
            raise OSError("the disk went away")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    code = main(["rules", "--store", str(public_copy), "--approved", "--to", str(to)])
    out = capsys.readouterr().out
    assert code == 1 and "the disk went away" in out and "None" not in out


def test_korean_messages_carry_no_english_tail():
    for key in ("err.approved_not_text", "err.config"):
        text = i18n.KO[key]
        assert "(not UTF-8 text)" not in text and "(fix or delete)" not in text, key


# --- review 2, T3 ---------------------------------------------------------------------


def test_the_waiting_note_survives_a_console_encoding_python_does_not_know(monkeypatch):
    class Console(io.StringIO):
        encoding = "no-such-encoding"

    console = Console()
    monkeypatch.setattr(sys, "stderr", console)
    store.say_waiting("~/.faildex/store")
    assert console.getvalue().startswith("waiting for another faildex ingest or build-store")


@pytest.mark.skipif(NO_CHMOD, reason="chmod does not stop writes here")
def test_a_store_with_read_only_folders_is_rebuilt_with_nothing_left(tmp_path, capsys):
    from faildex import build

    data = tmp_path / "data"
    import shutil

    shutil.copytree(FIXTURES / "claude_code", data / "wisp" / "transcripts" / "proj")
    (data / "codex-trajectories").mkdir()
    for name in ("trajectories.train.jsonl", "trajectories.eval.jsonl"):
        shutil.copy(FIXTURES / "codex" / "trajectories.sample.jsonl", data / "codex-trajectories" / name)
    out = tmp_path / "store"
    build.build_store(data, out)
    for folder in ("nodes", "relationships", "wal", ".cypherlite/schema", ".cypherlite"):
        (out / folder).chmod(0o555)
    build.build_store(data, out)
    left = [p.name for p in tmp_path.iterdir() if ".old-" in p.name]
    for p in tmp_path.rglob("*"):
        if p.is_dir():
            p.chmod(0o755)
    assert left == []
    assert "kept" not in capsys.readouterr().err


def test_readme_names_no_stale_size_for_the_install_scripts():
    root = Path(__file__).resolve().parents[1]
    assert "about thirty lines" not in (root / "README.md").read_text(encoding="utf-8")
    assert "30줄 정도" not in (root / "README.ko.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_help_says_to_open_a_new_terminal_after_update_shell(capsys, lang):
    assert main(["--lang", lang, "help"]) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert ("new terminal" if lang == "en" else "새 터미널") in text.split("2.", 1)[0]


# --- A20-3: the kept-folder note survives any console ------------------------------------


@pytest.mark.parametrize("encoding", ["ascii", "no-such-encoding"])
def test_the_kept_note_shows_a_non_ascii_path_on_any_console(monkeypatch, encoding):
    raw = io.BytesIO()

    class Unknown(io.StringIO):
        pass

    Unknown.encoding = encoding
    if encoding == "ascii":
        console = io.TextIOWrapper(raw, encoding="ascii", errors="strict", newline="\n")
    else:
        console = Unknown()
    monkeypatch.setattr(sys, "stderr", console)
    store.say_kept(Path("/tmp/내 폴더/.store.old-1"), ["메모.txt"])
    console.flush()
    text = raw.getvalue().decode("ascii") if encoding == "ascii" else console.getvalue()
    assert text.startswith("kept ") and ".store.old-1" in text and "faildex did not write" in text
