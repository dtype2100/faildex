"""`faildex link` and `faildex link --remove` with files and folders the user made
read-only: what cannot be written is reported and left alone, and the other agents are
still linked. Every test runs in a temporary home (conftest); paths are invented."""

import json
import os
import sys
from pathlib import Path

import pytest

from faildex.cli import main

pytestmark = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Path(os.environ["HOME"])
    for folder in (".claude", ".codex", ".cursor", ".gemini/antigravity"):
        (home / folder).mkdir(parents=True)
    exe = tmp_path / "bin" / "faildex"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "argv", [str(exe), "link"])
    yield home
    for path in home.rglob("*"):  # let pytest clean up
        if not path.is_symlink():
            path.chmod(0o755 if path.is_dir() else 0o644)


def _link(tmp_path, capsys, *options) -> str:
    capsys.readouterr()
    assert main(["link", "--rules", str(tmp_path / "rules.md"), *options]) == 0
    return capsys.readouterr().out


def _line(out: str, agent: str, what: str) -> str:
    return next(line for line in out.splitlines() if line.startswith(agent) and f" {what} " in line)


def test_a_read_only_claude_md_is_left_alone_and_the_rest_is_linked(home, tmp_path, capsys):
    claude = home / ".claude" / "CLAUDE.md"
    claude.write_text("# my own rules\n")
    claude.chmod(0o444)

    out = _link(tmp_path, capsys)

    assert "CLAUDE.md is read-only; left alone" in _line(out, "Claude Code", "rules")
    assert "skipped" in _line(out, "Claude Code", "rules")
    assert claude.read_text() == "# my own rules\n"
    assert "installed" in _line(out, "Claude Code", "hooks")
    assert "installed" in _line(out, "Codex", "hooks")
    assert "installed" in _line(out, "Cursor", "skill")
    assert "linked" in _line(out, "Antigravity", "rules")


def test_a_read_only_claude_folder_is_reported_not_a_traceback(home, tmp_path, capsys):
    (home / ".claude").chmod(0o555)

    out = _link(tmp_path, capsys)

    assert "skipped" in _line(out, "Claude Code", "rules")
    assert "skipped" in _line(out, "Claude Code", "skill")
    assert "skipped" in _line(out, "Claude Code", "hooks")
    assert "installed" in _line(out, "Codex", "hooks")
    assert "linked" in _line(out, "Antigravity", "rules")


def test_remove_leaves_a_read_only_claude_md_alone_and_takes_out_the_rest(home, tmp_path, capsys):
    _link(tmp_path, capsys)
    claude = home / ".claude" / "CLAUDE.md"
    before = claude.read_text()
    claude.chmod(0o444)

    out = _link(tmp_path, capsys, "--remove")

    assert "CLAUDE.md is read-only; left alone" in _line(out, "Claude Code", "rules")
    assert claude.read_text() == before
    assert "removed" in _line(out, "Codex", "hooks")
    settings = home / ".claude" / "settings.json"
    assert not settings.exists() or not json.loads(settings.read_text()).get("hooks")


def test_read_only_hooks_files_are_left_alone(home, tmp_path, capsys):
    files = {
        "Claude Code": home / ".claude" / "settings.json",
        "Codex": home / ".codex" / "hooks.json",
    }
    files["Claude Code"].write_text('{"model": "opus"}\n')
    files["Codex"].write_text('{"hooks": {}}\n')
    for path in files.values():
        path.chmod(0o444)
    before = {agent: path.read_text() for agent, path in files.items()}

    out = _link(tmp_path, capsys)

    assert "settings.json is read-only; left alone" in _line(out, "Claude Code", "hooks")
    assert "hooks.json is read-only; left alone" in _line(out, "Codex", "hooks")
    for agent, path in files.items():
        assert "skipped" in _line(out, agent, "hooks")
        assert path.read_text() == before[agent]
        assert not list(path.parent.glob("*.faildex-backup-*"))
    assert "installed" in _line(out, "Cursor", "hooks")


def test_remove_leaves_read_only_hooks_files_alone(home, tmp_path, capsys):
    _link(tmp_path, capsys)
    files = [home / ".claude" / "settings.json", home / ".cursor" / "hooks.json"]
    for path in files:
        path.chmod(0o444)
    before = [path.read_text() for path in files]

    out = _link(tmp_path, capsys, "--remove")

    assert "settings.json is read-only; left alone" in _line(out, "Claude Code", "hooks")
    assert "hooks.json is read-only; left alone" in _line(out, "Cursor", "hooks")
    assert [path.read_text() for path in files] == before
    assert "removed" in _line(out, "Codex", "hooks")


def test_dry_run_tells_a_read_only_claude_md_as_the_real_run_does(home, tmp_path, capsys):
    claude = home / ".claude" / "CLAUDE.md"
    claude.write_text("# my own rules\n")
    claude.chmod(0o444)
    out = _link(tmp_path, capsys, "--dry-run")
    assert "skipped" in _line(out, "Claude Code", "rules")
    assert "CLAUDE.md is read-only; left alone" in _line(out, "Claude Code", "rules")

    claude.chmod(0o644)
    _link(tmp_path, capsys)
    claude.chmod(0o444)
    out = _link(tmp_path, capsys, "--remove", "--dry-run")
    assert "CLAUDE.md is read-only; left alone" in _line(out, "Claude Code", "rules")


def test_a_hooks_file_left_alone_while_read_only_is_cleaned_up_later(home, tmp_path, capsys):
    """--remove skips a read-only hooks file link made and keeps its record, so once the
    user makes it writable again, another --remove deletes it and link's backups."""
    _link(tmp_path, capsys)
    _link(tmp_path, capsys, "--rules", str(tmp_path / "other-rules.md"))  # a backup of each
    path = home / ".codex" / "hooks.json"
    path.chmod(0o444)
    out = _link(tmp_path, capsys, "--remove", "--rules", str(tmp_path / "other-rules.md"))
    assert "read-only" in _line(out, "Codex", "hooks") and path.exists()

    path.chmod(0o644)
    _link(tmp_path, capsys, "--remove", "--rules", str(tmp_path / "other-rules.md"))

    assert sorted(p.name for p in (home / ".codex").iterdir() if p.is_file()) == []


@pytest.mark.parametrize("how", ["unreadable", "not UTF-8"])
def test_a_claude_md_that_cannot_be_read_is_left_alone(home, tmp_path, capsys, how):
    claude = home / ".claude" / "CLAUDE.md"
    claude.write_bytes(b"# mine \xff\xfe\n")
    if how == "unreadable":
        claude.chmod(0o000)
    out = _link(tmp_path, capsys)
    assert "skipped" in _line(out, "Claude Code", "rules")
    assert "installed" in _line(out, "Codex", "hooks")
    claude.chmod(0o644)
    assert claude.read_bytes() == b"# mine \xff\xfe\n"
    out = _link(tmp_path, capsys, "--remove")
    assert "absent" in _line(out, "Claude Code", "rules") or "skipped" in _line(
        out, "Claude Code", "rules"
    )


def test_a_skill_that_cannot_be_read_is_left_alone(home, tmp_path, capsys):
    skill = home / ".claude" / "skills" / "faildex" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b"---\nname: faildex\n---\n\xff\xfe\n")
    out = _link(tmp_path, capsys)
    assert "skipped" in _line(out, "Claude Code", "skill")
    assert "installed" in _line(out, "Codex", "hooks")
    assert skill.read_bytes() == b"---\nname: faildex\n---\n\xff\xfe\n"


def test_an_antigravity_folder_that_cannot_be_written_is_left_alone(home, tmp_path, capsys):
    config = home / ".gemini" / "config"
    config.mkdir()
    config.chmod(0o555)
    out = _link(tmp_path, capsys)
    assert "skipped" in _line(out, "Antigravity", "rules")
    assert "installed" in _line(out, "Codex", "hooks")
    assert "installed" in _line(out, "Cursor", "skill")


def test_a_record_that_cannot_be_written_is_reported(home, tmp_path, capsys):
    _link(tmp_path, capsys)
    state = home / ".faildex-link.json"
    state.chmod(0o444)
    out = _link(tmp_path, capsys, "--no-hooks", "codex")
    assert "could not write ~/.faildex-link.json" in out
    out = _link(tmp_path, capsys, "--remove")
    assert "could not write ~/.faildex-link.json" in out
