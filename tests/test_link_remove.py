"""`faildex link --remove` takes out faildex's entries and faildex's own copies (the skill,
the Antigravity plugin) and leaves every settings file and every backup in place, saying
what is left. Backup pruning removes only backups whose identity link recorded when it
made them. Every test runs in a temporary home (conftest); paths are invented."""

import json
import os
import sys
from pathlib import Path

import pytest

from faildex import agent_hooks
from faildex.cli import main
from faildex.link import link, unlink

POSIX = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
SETTINGS = (".claude/settings.json", ".codex/hooks.json", ".cursor/hooks.json")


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


def _run(capsys, *options) -> str:
    capsys.readouterr()
    assert main(["link", *options]) == 0
    return capsys.readouterr().out


def _backups(home: Path) -> set[str]:
    return {p.relative_to(home).as_posix() for p in home.rglob("*") if ".faildex-backup-" in p.name}


def test_remove_leaves_the_settings_files_and_every_backup_and_says_so(home, tmp_path, capsys):
    rules, other = tmp_path / "rules.md", tmp_path / "other.md"
    _run(capsys, "--rules", str(rules))
    _run(capsys, "--rules", str(other))  # rewrites the hooks files: a backup of each
    backups = _backups(home)
    assert len(backups) == 2  # Codex and Cursor: their hook names the rules file

    out = _run(capsys, "--remove", "--rules", str(other))
    # CLAUDE.md still imports the first rules file: take that out too
    out += _run(capsys, "--remove", "--rules", str(rules))

    for rel in SETTINGS:
        assert (home / rel).is_file(), rel
        assert "faildex hook" not in (home / rel).read_text(), rel
    claude = home / ".claude" / "CLAUDE.md"
    assert claude.is_file() and claude.read_text() == ""
    assert backups <= _backups(home)  # every backup stays (--remove makes its own too)
    assert "no faildex hooks remain; delete it if you do not need it" in out
    assert len({r.split()[0] for r in out.splitlines() if "no faildex hooks remain" in r}) == 3
    assert "CLAUDE.md is empty now; delete it if you do not need it" in out
    assert "backups kept" in out
    assert not (home / ".claude" / "skills" / "faildex").exists()  # faildex's own copy goes
    assert not (home / ".gemini" / "config" / "plugins" / "faildex-rules").exists()


def test_no_user_file_goes_in_the_reviewers_sequences(home, tmp_path):
    rules = tmp_path / "rules.md"
    codex = home / ".codex" / "hooks.json"
    # 1. The user replaces link's file with one of their own, then link, then --remove.
    link(rules, home)
    codex.unlink()
    codex.write_text('{"hooks": {}}\n')
    link(rules, home)
    unlink(rules, home)
    assert json.loads(codex.read_text()) == {"hooks": {}}
    # 2. --no-hooks, the user's file, --hooks, --remove.
    link(rules, home)
    link(rules, home, hooks_off={"codex"})
    codex.write_text('{"hooks": {}, "note": "mine"}\n')
    link(rules, home, hooks_off=set())
    unlink(rules, home)
    assert json.loads(codex.read_text()) == {"hooks": {}, "note": "mine"}
    for rel in SETTINGS:
        assert (home / rel).exists(), rel


def _record(home: Path) -> dict:
    return json.loads((home / ".faildex-link.json").read_text())


def _changing_runs(home, tmp_path, count, start=11):
    for every in range(start, start + count):
        link(tmp_path / "rules.md", home, refresh_every=every)


def test_pruning_keeps_three_backups_link_made_and_recorded(home, tmp_path):
    _changing_runs(home, tmp_path, 6)
    names = sorted(_backups(home))
    assert len(names) == 3
    recorded = _record(home)["backups"][".claude/settings.json"]
    assert {f".claude/{entry['name']}" for entry in recorded} == set(names)
    assert all({"name", "dev", "ino", "size", "mtime_ns"} <= set(entry) for entry in recorded)


def test_a_recorded_backup_the_user_replaced_is_not_pruned(home, tmp_path):
    _changing_runs(home, tmp_path, 3)
    oldest = min(_record(home)["backups"][".claude/settings.json"], key=lambda e: e["name"])
    path = home / ".claude" / oldest["name"]
    path.unlink()
    path.write_text("the user's own file, same name\n")  # a new file: another identity

    _changing_runs(home, tmp_path, 3, start=21)  # the oldest falls out of the newest three

    assert path.read_text() == "the user's own file, same name\n"
    assert oldest["name"] not in {
        e["name"] for e in _record(home)["backups"][".claude/settings.json"]
    }


def test_a_damaged_record_never_prunes_a_file_by_its_name(home, tmp_path):
    _changing_runs(home, tmp_path, 1)
    notes = home / ".claude" / "notes.txt"
    notes.write_text("mine\n")
    found = notes.lstat()
    record = _record(home)
    record["backups"][".claude/settings.json"] = [
        # not a backup name, with the file's own identity
        {
            "name": "notes.txt",
            "dev": found.st_dev,
            "ino": found.st_ino,
            "size": found.st_size,
            "mtime_ns": found.st_mtime_ns,
        },
    ] + [{"name": f"settings.json.faildex-backup-{n}"} for n in range(1, 5)]  # no identity
    for n in range(1, 5):
        (home / ".claude" / f"settings.json.faildex-backup-{n}").write_text("{}\n")
    (home / ".faildex-link.json").write_text(json.dumps(record))

    _changing_runs(home, tmp_path, 4, start=31)

    assert notes.read_text() == "mine\n"
    assert all(
        (home / ".claude" / f"settings.json.faildex-backup-{n}").exists() for n in range(1, 5)
    )


def test_a_backup_that_cannot_be_deleted_stays_recorded_and_is_reported(
    home, tmp_path, capsys, monkeypatch
):
    rules = str(tmp_path / "rules.md")
    for every in range(11, 15):  # the first installs: three backups from the other three
        _run(capsys, "--rules", rules, "--refresh-every", str(every))
    real = Path.unlink

    def refuse(self, *args, **kwargs):
        if ".faildex-backup-" in self.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    out = _run(capsys, "--rules", rules, "--refresh-every", "15")  # a fourth: one to prune
    monkeypatch.setattr(Path, "unlink", real)

    assert "could not delete this old backup; kept" in out
    assert len(_record(home)["backups"][".claude/settings.json"]) == 4
    _run(capsys, "--rules", rules, "--refresh-every", "16")  # it can go now
    assert len(_record(home)["backups"][".claude/settings.json"]) == 3


@POSIX
def test_a_read_only_claude_md_keeps_its_joined_record_for_a_later_remove(home, tmp_path, capsys):
    claude = home / ".claude" / "CLAUDE.md"
    original = b"# My rules\r\nno end"
    claude.write_bytes(original)
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    claude.chmod(0o444)
    out = _run(capsys, "--remove", "--rules", rules)
    assert "read-only" in out
    claude.chmod(0o644)
    _run(capsys, "--remove", "--rules", rules)
    assert claude.read_bytes() == original


def test_an_import_line_removed_by_hand_keeps_the_users_line_end(home, tmp_path):
    claude = home / ".claude" / "CLAUDE.md"
    claude.write_bytes(b"# My rules\nno end")
    rules = tmp_path / "rules.md"
    link(rules, home)
    claude.write_bytes(b"# My rules\nno end\n")  # the user took the line out, kept the end
    link(rules, home)
    unlink(rules, home)
    assert claude.read_bytes() == b"# My rules\nno end\n"


def test_a_broken_antigravity_copy_does_not_stop_codex_and_cursor(home, tmp_path, capsys):
    target = home / ".gemini/config/plugins/faildex-rules/rules/AGENTS.md"
    target.parent.mkdir(parents=True)
    (target.parent.parent / "plugin.json").write_text('{"name": "faildex-rules"}\n')
    target.write_bytes(b"<!-- faildex link: copy of x -->\n\xff\xfe\n")
    out = _run(capsys, "--rules", str(tmp_path / "rules.md"))
    assert "installed" in next(
        r for r in out.splitlines() if r.startswith("Codex") and " hooks " in r
    )
    out = _run(capsys, "--remove", "--rules", str(tmp_path / "rules.md"))
    assert "removed" in next(
        r for r in out.splitlines() if r.startswith("Cursor") and " hooks " in r
    )


@POSIX
def test_a_plugin_that_cannot_be_removed_is_skipped_and_the_rest_goes_on(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    plugin = home / ".gemini/config/plugins/faildex-rules"
    for folder in (plugin, plugin / "rules"):
        folder.chmod(0o555)
    out = _run(capsys, "--remove", "--rules", rules)
    assert "could not remove this Antigravity plugin file; left alone" in out
    assert not (home / ".claude" / "skills" / "faildex").exists()
    assert "faildex hook" not in (home / ".codex" / "hooks.json").read_text()


def test_backup_names_are_checked_against_the_hooks_file(tmp_path):
    path = tmp_path / "hooks.json"
    path.write_text("{}\n")
    other = tmp_path / "settings.json.faildex-backup-1"
    other.write_text("{}\n")
    found = other.lstat()
    entry = {
        "name": other.name,
        "dev": found.st_dev,
        "ino": found.st_ino,
        "size": found.st_size,
        "mtime_ns": found.st_mtime_ns,
    }
    kept, _ = agent_hooks.prune_backups(path, [entry] * 1, keep=0)
    assert other.exists() and kept == []
