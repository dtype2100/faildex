"""`faildex link --remove` and faildex's own copies (the skills, the Antigravity plugin's
rules copy, plugin.json and mcp_config.json).

A whole file goes only when its bytes are what this faildex writes with this --rules, or
match the SHA-256 link recorded when it wrote the file. Otherwise mcp_config.json loses
only faildex's server entry, when that entry is exactly the one this faildex writes (or
the one link recorded), and the file stays; every other file stays as it is, reported
`left (changed by you; left alone)`. plugin.json goes last, and only when nothing else of
the plugin stays. `--dry-run` judges the same way. `link` itself installs and updates as
before. Every test runs in a temporary home (conftest); paths are invented."""

import json
import os
import sys
from pathlib import Path

import pytest

from faildex import agent_hooks, rulesfile
from faildex.cli import main

POSIX = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
PLUGIN = Path(".gemini") / "config" / "plugins" / "faildex-rules"
CHANGED = "changed by you; left alone"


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


def _row(out: str, agent: str, *parts: str) -> str:
    """The output row of `agent` whose path holds every one of `parts` (any separator)."""
    rows = [r for r in out.splitlines() if r.startswith(agent) and all(p in r for p in parts)]
    assert rows, (agent, parts, out)
    return rows[0]


def _status(row: str, agent: str) -> str:
    words = row[len(agent) :].split()  # what, status (one or two words), path...
    return " ".join(words[1:3]) if words[1] == "would" else words[1]


def _mcp(home: Path) -> Path:
    return home / PLUGIN / "mcp_config.json"


def _linked(capsys, tmp_path) -> str:
    rules = str(tmp_path / "rules.md")
    _run(capsys, "--rules", rules)
    return rules


# mcp_config.json -----------------------------------------------------------------------


def test_a_faildex_server_whose_command_the_user_changed_stays(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    data = json.loads(_mcp(home).read_text())
    data["mcpServers"]["faildex"]["command"] = "/opt/my-faildex"
    _mcp(home).write_text(json.dumps(data))
    before = _mcp(home).read_bytes()

    out = _run(capsys, "--remove", "--rules", rules)

    assert _mcp(home).read_bytes() == before
    assert CHANGED in _row(out, "Antigravity", "mcp_config.json")
    assert (home / PLUGIN / "plugin.json").exists()


def test_an_mcp_file_the_user_emptied_stays(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    _mcp(home).write_bytes(b'{"mcpServers": {}}\n')  # bytes: the same on every system

    _run(capsys, "--remove", "--rules", rules)

    assert _mcp(home).read_bytes() == b'{"mcpServers": {}}\n'
    assert (home / PLUGIN / "plugin.json").exists()


def test_only_faildexs_server_leaves_an_mcp_file_with_the_users_server(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    data = json.loads(_mcp(home).read_text())
    data["mcpServers"]["mine"] = {"command": "/opt/mine", "args": ["--name", "메모"]}
    _mcp(home).write_text(json.dumps(data))

    out = _run(capsys, "--remove", "--rules", rules)

    expected = {"mcpServers": {"mine": {"command": "/opt/mine", "args": ["--name", "메모"]}}}
    assert _mcp(home).read_bytes() == (
        json.dumps(expected, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    assert CHANGED in _row(out, "Antigravity", "mcp_config.json")
    assert (home / PLUGIN / "plugin.json").exists()


def test_a_failed_mcp_write_leaves_the_original_bytes(home, tmp_path, capsys, monkeypatch):
    rules = _linked(capsys, tmp_path)
    data = json.loads(_mcp(home).read_text())
    data["mcpServers"]["mine"] = {"command": "/opt/mine", "args": []}
    _mcp(home).write_text(json.dumps(data))
    before = _mcp(home).read_bytes()

    def fail(tmp, path, tries=20):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rulesfile, "_replace", fail)
    out = _run(capsys, "--remove", "--rules", rules)

    assert _mcp(home).read_bytes() == before
    assert not [p for p in _mcp(home).parent.iterdir() if p.name.endswith(".tmp")]
    assert "skipped" in _row(out, "Antigravity", "mcp_config.json")


# Text copies and the manifest ----------------------------------------------------------


def test_changed_copies_stay_and_keep_the_manifest(home, tmp_path, capsys, monkeypatch):
    def refuse(self, *args, **kwargs):  # rules copied, as where symlinks are not allowed
        raise OSError("symlinks not allowed")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    rules = _linked(capsys, tmp_path)
    skill = home / ".claude" / "skills" / "faildex" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nMy own note.\n")
    copy = home / PLUGIN / "rules" / "AGENTS.md"
    copy.write_bytes(copy.read_bytes() + b"- my own rule\n")

    out = _run(capsys, "--remove", "--rules", rules)

    assert skill.read_bytes().endswith(b"My own note.\n")
    assert copy.read_bytes().endswith(b"- my own rule\n")
    assert CHANGED in _row(out, "Claude Code", "SKILL.md")
    assert CHANGED in _row(out, "Antigravity", "AGENTS.md")
    assert (home / PLUGIN / "plugin.json").exists()
    assert not (home / ".codex" / "skills" / "faildex" / "SKILL.md").exists()  # same bytes: gone
    assert not (home / PLUGIN / "skills" / "faildex" / "SKILL.md").exists()
    assert not _mcp(home).exists()


def test_a_manifest_whose_description_the_user_changed_stays(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    manifest = home / PLUGIN / "plugin.json"
    data = json.loads(manifest.read_text())
    data["description"] = data["description"].replace("approved rules", "my rules")
    manifest.write_text(json.dumps(data, indent=2) + "\n")
    before = manifest.read_bytes()

    out = _run(capsys, "--remove", "--rules", rules)

    assert manifest.read_bytes() == before
    assert CHANGED in _row(out, "Antigravity", "plugin.json")
    assert not _mcp(home).exists()  # same bytes: gone


def test_an_untouched_plugin_goes_whole(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    out = _run(capsys, "--remove", "--rules", rules)
    assert not (home / PLUGIN).exists()
    assert "rules, skill and MCP server" in out


def test_copies_recorded_by_sha256_go_even_with_another_rules_file(home, tmp_path, capsys):
    """plugin.json names the rules file; with another --rules its bytes differ from what
    this run would write, but they match what link recorded when it wrote them."""
    _linked(capsys, tmp_path)
    _run(capsys, "--remove", "--rules", str(tmp_path / "other.md"))
    assert not (home / PLUGIN / "plugin.json").exists()


def test_a_copy_an_older_link_made_is_still_updated_by_link(home, tmp_path, capsys, monkeypatch):
    """link installs and updates as before: a rules copy recorded by an older faildex (no
    SHA-256 in the record) is refreshed when the rules file changes."""

    def refuse(self, *args, **kwargs):
        raise OSError("symlinks not allowed")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    rules = tmp_path / "rules.md"
    _run(capsys, "--rules", str(rules))
    state = home / ".faildex-link.json"
    record = json.loads(state.read_text())
    record.pop("hashes", None)
    record.pop("mcp_server", None)
    state.write_text(json.dumps(record))
    rules.write_text(rules.read_text() + "- When `x` fails: a new rule.\n")

    _run(capsys, "--rules", str(rules))

    assert "a new rule" in (home / PLUGIN / "rules" / "AGENTS.md").read_text()


# Dry run -------------------------------------------------------------------------------


def test_a_dry_run_judges_each_file_as_the_removal_does(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    skill = home / ".claude" / "skills" / "faildex" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nMy own note.\n")
    data = json.loads(_mcp(home).read_text())
    data["mcpServers"]["mine"] = {"command": "/opt/mine", "args": []}
    _mcp(home).write_text(json.dumps(data))

    dry = _run(capsys, "--remove", "--dry-run", "--rules", rules)
    assert _status(_row(dry, "Claude Code", "SKILL.md"), "Claude Code") == "would leave"
    assert _status(_row(dry, "Codex", "SKILL.md"), "Codex") == "would remove"
    assert _status(_row(dry, "Antigravity", "mcp_config.json"), "Antigravity") == "would leave"
    assert _status(_row(dry, "Antigravity", "plugin.json"), "Antigravity") == "would leave"

    out = _run(capsys, "--remove", "--rules", rules)
    assert skill.exists() and _mcp(home).exists() and (home / PLUGIN / "plugin.json").exists()
    assert not (home / ".codex" / "skills" / "faildex" / "SKILL.md").exists()
    assert _status(_row(out, "Claude Code", "SKILL.md"), "Claude Code") == "left"


# Retry, backups, symlinks ----------------------------------------------------------------


@POSIX
def test_a_partial_removal_can_be_run_again(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    skills = home / PLUGIN / "skills" / "faildex"
    skills.chmod(0o555)

    out = _run(capsys, "--remove", "--rules", rules)
    assert (home / PLUGIN / "plugin.json").exists()  # the manifest goes last
    assert "rules, skill and MCP server" not in out

    skills.chmod(0o755)
    _run(capsys, "--remove", "--rules", rules)
    assert not (home / PLUGIN).exists()


def _entry(path: Path) -> dict:
    found = path.lstat()
    return {
        "name": path.name,
        "dev": found.st_dev,
        "ino": found.st_ino,
        "size": found.st_size,
        "mtime_ns": found.st_mtime_ns,
    }


def test_duplicate_backup_records_do_not_prune_one_more(tmp_path):
    path = tmp_path / "hooks.json"
    path.write_text("{}\n")
    entries = []
    for n in range(1, 5):
        backup = tmp_path / f"hooks.json.faildex-backup-{n}"
        backup.write_text(f"{n}\n")
        entries.append(_entry(backup))
    kept, failed = agent_hooks.prune_backups(path, entries + entries[-1:] * 3)
    assert failed == []
    assert sorted(e["name"] for e in kept) == [f"hooks.json.faildex-backup-{n}" for n in (2, 3, 4)]


def test_an_invalid_duplicate_does_not_hide_the_valid_record(tmp_path):
    """The first record of a name has no identity, the second has: the second counts."""
    path = tmp_path / "hooks.json"
    path.write_text("{}\n")
    entries = []
    for n in range(1, 5):
        backup = tmp_path / f"hooks.json.faildex-backup-{n}"
        backup.write_text(f"{n}\n")
        entries += [{"name": backup.name}, _entry(backup)]
    kept, _ = agent_hooks.prune_backups(path, entries)
    assert len(kept) == 3 and not (tmp_path / "hooks.json.faildex-backup-1").exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_symlinked_settings_file_gets_no_left_line(home, tmp_path, capsys):
    target = tmp_path / "dotfiles-settings.json"
    target.write_text("{}\n")
    (home / ".claude" / "settings.json").symlink_to(target)
    rules = _linked(capsys, tmp_path)
    out = _run(capsys, "--remove", "--rules", rules)
    claude = [r for r in out.splitlines() if r.startswith("Claude Code") and " hooks " in r]
    assert claude and not any(_status(r, "Claude Code") == "left" for r in claude)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_symlinked_mcp_file_keeps_the_manifest(home, tmp_path, capsys):
    rules = _linked(capsys, tmp_path)
    elsewhere = tmp_path / "my-mcp.json"
    elsewhere.write_bytes(_mcp(home).read_bytes())
    _mcp(home).unlink()
    _mcp(home).symlink_to(elsewhere)

    out = _run(capsys, "--remove", "--rules", rules)

    assert _mcp(home).is_symlink() and (home / PLUGIN / "plugin.json").exists()
    assert "rules, skill and MCP server" not in out
