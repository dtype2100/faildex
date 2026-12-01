"""`faildex link --remove` deletes faildex's own copies (the skills, the Antigravity plugin's
rules copy, plugin.json and mcp_config.json) only while they are what faildex wrote,
byte for byte or, for the two JSON files, entry for entry. A copy the user changed
stays and is reported; mcp_config.json loses only faildex's server. The plugin's
manifest goes last, so a removal that left something behind can be run again.
Every test runs in a temporary home (conftest); paths are invented."""

import json
import os
import sys
from pathlib import Path

import pytest

from faildex import agent_hooks
from faildex.cli import main

POSIX = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
PLUGIN = Path(".gemini/config/plugins/faildex-rules")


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


def test_a_skill_the_user_changed_stays_and_an_unchanged_one_goes(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    mine = home / ".claude/skills/faildex/SKILL.md"
    mine.write_text(mine.read_text() + "\nMy own note: ask me first.\n")

    out = _run(capsys, "--remove", "--rules", rules)

    assert "My own note" in mine.read_text()
    line = next(r for r in out.splitlines() if "/.claude/skills/faildex/SKILL.md" in r)
    assert "changed since faildex wrote it; left alone" in line
    assert not (home / ".codex/skills/faildex/SKILL.md").exists()  # unchanged: gone
    assert not (home / ".cursor/skills/faildex/SKILL.md").exists()


def test_mcp_config_keeps_the_users_servers_through_link_and_remove(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    config = home / PLUGIN / "mcp_config.json"
    data = json.loads(config.read_text())
    data["mcpServers"]["mine"] = {"command": "/opt/mine", "args": []}
    config.write_text(json.dumps(data))

    _run(capsys, "--rules", rules, "--refresh-every", "5")  # link again: mine kept
    assert "mine" in json.loads(config.read_text())["mcpServers"]

    out = _run(capsys, "--remove", "--rules", rules)

    assert json.loads(config.read_text()) == {
        "mcpServers": {"mine": {"command": "/opt/mine", "args": []}}
    }
    assert "other MCP servers remain; left" in out
    assert (home / PLUGIN / "plugin.json").exists()  # the plugin still holds the user's server
    assert "rules, skill and MCP server" not in out


def test_a_plugin_json_the_user_changed_stays(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    manifest = home / PLUGIN / "plugin.json"
    data = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({**data, "author": "me"}))

    out = _run(capsys, "--remove", "--rules", rules)

    assert json.loads(manifest.read_text())["author"] == "me"
    assert "changed since faildex wrote it; left alone" in out
    assert not (home / PLUGIN / "mcp_config.json").exists()  # unchanged: gone


def test_an_untouched_plugin_goes_whole(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    out = _run(capsys, "--remove", "--rules", rules)
    assert not (home / PLUGIN).exists()
    assert "rules, skill and MCP server" in out


def _copy_mode(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise OSError("symlinks not allowed")

    monkeypatch.setattr(Path, "symlink_to", refuse)


def test_a_rules_copy_goes_only_while_it_is_byte_for_byte_faildexs(
    home, tmp_path, capsys, monkeypatch
):
    _copy_mode(monkeypatch)
    rules, other = tmp_path / "rules.md", tmp_path / "other.md"
    _run(capsys, "--rules", str(rules))
    copy = home / PLUGIN / "rules" / "AGENTS.md"
    assert not copy.is_symlink() and copy.exists()
    copy.write_text(copy.read_text() + "- my own rule\n")

    out = _run(capsys, "--remove", "--rules", str(rules))
    assert "- my own rule" in copy.read_text()
    assert "changed since faildex wrote it; left alone" in out
    assert (home / PLUGIN / "plugin.json").exists()  # kept, so --remove can come back

    out = _run(capsys, "--remove", "--rules", str(other))  # a copy of another rules file
    assert copy.exists() and "rules, skill and MCP server" not in out


@POSIX
def test_a_partial_removal_can_be_run_again(home, tmp_path, capsys):
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    skills = home / PLUGIN / "skills" / "faildex"
    skills.chmod(0o555)

    out = _run(capsys, "--remove", "--rules", rules)
    assert (home / PLUGIN / "plugin.json").exists()  # the manifest goes last
    assert "rules, skill and MCP server" not in out

    skills.chmod(0o755)
    out = _run(capsys, "--remove", "--rules", rules)
    assert not (home / PLUGIN).exists()


def test_duplicate_backup_records_do_not_prune_one_more(tmp_path):
    path = tmp_path / "hooks.json"
    path.write_text("{}\n")
    entries = []
    for n in range(1, 5):
        backup = tmp_path / f"hooks.json.faildex-backup-{n}"
        backup.write_text(f"{n}\n")
        found = backup.lstat()
        entries.append(
            {
                "name": backup.name,
                "dev": found.st_dev,
                "ino": found.st_ino,
                "size": found.st_size,
                "mtime_ns": found.st_mtime_ns,
            }
        )
    kept, failed = agent_hooks.prune_backups(path, entries + entries[-1:] * 3)
    assert failed == []
    assert sorted(e["name"] for e in kept) == [f"hooks.json.faildex-backup-{n}" for n in (2, 3, 4)]
    assert (tmp_path / "hooks.json.faildex-backup-2").exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_symlinked_settings_file_gets_no_left_line(home, tmp_path, capsys):
    target = tmp_path / "dotfiles-settings.json"
    target.write_text("{}\n")
    (home / ".claude" / "settings.json").symlink_to(target)
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    out = _run(capsys, "--remove", "--rules", rules)
    claude = [r for r in out.splitlines() if r.startswith("Claude Code") and " hooks " in r]
    assert claude and not any(r.split()[3] == "left" for r in claude)  # the status column
