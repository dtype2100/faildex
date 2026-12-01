"""`faildex link` after an upgrade: the hooks an earlier `faildex link` wrote are brought up
to date, hand-written faildex hooks stay and are reported, `--adopt` takes them over,
`--check` only looks, and old backups are pruned.

Every test runs the real `faildex link` command line in a temporary home (conftest);
none touches the real one. All paths and commands are invented.
"""

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from faildex.cli import main

OLD = "/opt/old/faildex"  # an earlier install that is gone
OTHER = {"type": "command", "command": "other-tool hook", "timeout": 3}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A home with Claude Code, Codex and Cursor, and the faildex that runs `faildex link`
    (by its path; Windows hooks call faildex by name)."""
    home = Path(os.environ["HOME"])
    for folder in (".claude", ".codex", ".cursor"):
        (home / folder).mkdir()
    exe = tmp_path / "new" / "bin" / "faildex"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "argv", [str(exe), "link"])
    rules = tmp_path / "rules.md"
    program = "faildex" if os.name == "nt" else str(exe)
    encoded = base64.urlsafe_b64encode(str(rules.resolve()).encode()).decode()
    return home, rules, program, encoded


def _link(capsys, rules, *options) -> str:
    capsys.readouterr()
    assert main(["link", "--rules", str(rules), *options]) == 0
    return capsys.readouterr().out


def _settings(home):
    return home / ".claude" / "settings.json"


def _hooks_file(home, agent):
    return home / f".{agent}" / "hooks.json"


def _event(agent):
    return "SessionStart" if agent == "codex" else "sessionStart"


def _write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def _claude_entry(command, timeout=5):
    return {"type": "command", "command": command, "timeout": timeout}


def _session_entry(agent, command):
    if agent == "codex":
        return {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
    return {"command": command}


def _commands(node) -> list[str]:
    """Every hook command in a hooks object, in order."""
    found = []
    if isinstance(node, dict):
        if isinstance(node.get("command"), str):
            found.append(node["command"])
        for value in node.values():
            found += _commands(value) if isinstance(value, (dict, list)) else []
    elif isinstance(node, list):
        for value in node:
            found += _commands(value)
    return found


def _faildex_commands(path, event) -> list[str]:
    hooks = json.loads(path.read_text())["hooks"].get(event, [])
    return [c for c in _commands(hooks) if " hook" in c and "faildex" in c.split(" hook")[0]]


def _digest(home) -> dict:
    return {
        p.relative_to(home).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(home.rglob("*"))
        if p.is_file()
    }


# (a) A hook an earlier `faildex link` wrote (it has `--agent`) is brought up to date.


def test_a_link_hook_by_an_old_path_is_updated_keeping_its_options_once(env, capsys):
    home, rules, program, encoded = env
    old_token = base64.urlsafe_b64encode(b"/old/rules.md").decode()
    _write(
        _settings(home),
        {
            "hooks": {
                "PostToolUseFailure": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            OTHER,
                            _claude_entry(
                                f"{OLD} hook --agent claude --store /data/store --refresh-every 10",
                                7,
                            ),
                        ],
                    },
                    {
                        "matcher": "Bash",
                        "hooks": [_claude_entry("/opt/older/faildex hook --agent claude")],
                    },
                ]
            }
        },
    )
    for agent in ("codex", "cursor"):
        session = f"hook --agent {agent} --event session-start --rules-encoded {old_token}"
        _write(
            _hooks_file(home, agent),
            {
                "hooks": {
                    _event(agent): [
                        _session_entry(agent, f"{OLD} {session} --log /data/hook.jsonl"),
                        _session_entry(agent, f"faildex {session}"),
                    ]
                },
                **({"version": 1} if agent == "cursor" else {}),
            },
        )

    out = _link(capsys, rules)

    settings = json.loads(_settings(home).read_text())
    assert settings["hooks"]["PostToolUseFailure"] == [
        {
            "matcher": "Bash",
            "hooks": [
                OTHER,
                _claude_entry(
                    f"{program} hook --agent claude --store /data/store --refresh-every 10", 7
                ),
            ],
        }
    ]
    for agent in ("codex", "cursor"):
        assert _faildex_commands(_hooks_file(home, agent), _event(agent)) == [
            (
                f"{program} hook --agent {agent} --event session-start --rules-encoded {encoded}"
                " --log /data/hook.jsonl"
            )
        ]
    assert "not managed" not in out
    before = _digest(home)
    _link(capsys, rules)
    assert _digest(home) == before  # a second run changes nothing


# (b) A hand-written faildex hook (no `--agent`) stays, and link says so.


def test_a_hand_written_hook_stays_and_is_reported_with_its_missing_program(env, capsys):
    home, rules, *_ = env
    mine = f"{OLD} hook --store /x/store --log /x/hook.jsonl --refresh-every 10"
    _write(
        _settings(home),
        {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [_claude_entry(mine)]}]}},
    )
    codex_mine = f"{OLD} hook --event session-start --log /x/hook.jsonl"
    _write(
        _hooks_file(home, "codex"),
        {"hooks": {"SessionStart": [_session_entry("codex", codex_mine)]}},
    )

    out = _link(capsys, rules)

    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [mine]  # none added
    assert _faildex_commands(_hooks_file(home, "codex"), "SessionStart")[0] == codex_mine
    claude_rows = [
        line for line in out.splitlines() if "not managed" in line and "settings.json" in line
    ]
    codex_rows = [line for line in out.splitlines() if "not managed" in line and ".codex" in line]
    assert len(claude_rows) == 1 and len(codex_rows) == 1
    for row, command in ((claude_rows[0], mine), (codex_rows[0], codex_mine)):
        assert command in row
        assert f"{OLD} does not exist" in row
        assert "faildex link --adopt" in row


# (c) `--adopt` takes a hand-written hook over, keeping its options.


def test_adopt_makes_a_hand_written_hook_a_link_hook_keeping_its_options(env, capsys):
    home, rules, program, _ = env
    mine = f"{OLD} hook --store /x/store --log /x/hook.jsonl --refresh-every 10"
    _write(
        _settings(home),
        {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [_claude_entry(mine, 9)]}]}},
    )
    before = _digest(home)
    out = _link(capsys, rules, "--adopt", "--dry-run")
    assert _digest(home) == before and "would update" in out

    out = _link(capsys, rules, "--adopt")

    settings = json.loads(_settings(home).read_text())
    assert settings["hooks"]["PostToolUseFailure"] == [
        {
            "matcher": "Bash",
            "hooks": [
                _claude_entry(
                    f"{program} hook --agent claude --store /x/store --log /x/hook.jsonl"
                    " --refresh-every 10",
                    9,
                )
            ],
        }
    ]
    assert "not managed" not in out
    out = _link(capsys, rules)  # a later plain link keeps it as it is
    assert "not managed" not in out
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
        f"{program} hook --agent claude --store /x/store --log /x/hook.jsonl --refresh-every 10"
    ]


# (d) `--check` writes nothing.


def test_check_lists_what_is_there_and_writes_nothing(env, capsys):
    home, rules, *_ = env
    mine = f"{OLD} hook --store /x/store"
    _write(
        _settings(home),
        {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [_claude_entry(mine)]}]}},
    )
    old_codex = f"{OLD} hook --agent codex --event session-start --rules-encoded AAAA"
    _write(
        _hooks_file(home, "codex"),
        {"hooks": {"SessionStart": [_session_entry("codex", old_codex)]}},
    )
    (home / ".claude" / "settings.json.faildex-backup-1").write_text("{}\n")
    before = _digest(home)

    out = _link(capsys, rules, "--check")

    assert _digest(home) == before
    assert not rules.exists() and not (home / ".faildex-link.json").exists()
    rows = out.splitlines()
    assert any("not managed" in r and mine in r and f"{OLD} does not exist" in r for r in rows)
    assert any("managed" in r and "not managed" not in r and old_codex in r for r in rows)
    assert any("backups" in r and "settings.json" in r and "(1)" in r for r in rows)


# (e) Only the backups link made are pruned, to the newest three.


def test_link_keeps_only_its_three_newest_backups(env, capsys):
    home, rules, *_ = env
    settings = _settings(home)
    _write(
        settings,
        {
            "hooks": {
                "PostToolUseFailure": [{"hooks": [_claude_entry(f"{OLD} hook --agent claude")]}]
            }
        },
    )
    folder = settings.parent
    for n in range(1000, 1005):
        (folder / f"settings.json.faildex-backup-{n}").write_text("{}\n")
    others = [
        "settings.json.bak",
        "settings.json.faildex-backup-notes",
        "settings.json.faildex-backup-9.txt",
    ]
    for name in others:
        (folder / name).write_text("mine\n")

    _link(capsys, rules)

    kept = sorted(
        p.name
        for p in folder.iterdir()
        if p.name.startswith("settings.json.faildex-backup-") and p.name.split("-")[-1].isdigit()
    )
    assert len(kept) == 3
    assert (
        "settings.json.faildex-backup-1004" in kept and "settings.json.faildex-backup-1003" in kept
    )
    assert all((folder / name).read_text() == "mine\n" for name in others)
    newest = max(kept, key=lambda name: int(name.rsplit("-", 1)[1]))
    assert f"{OLD} hook --agent claude" in (folder / newest).read_text()  # the one just made


# (f) A link hook with an option link does not carry over stays, with a warning.


def test_a_link_hook_with_an_unknown_option_stays_with_a_warning(env, capsys):
    home, rules, *_ = env
    claude_cmd = f"{OLD} hook --agent claude --colour always"
    _write(
        _settings(home),
        {
            "hooks": {
                "PostToolUseFailure": [{"matcher": "Bash", "hooks": [_claude_entry(claude_cmd)]}]
            }
        },
    )
    codex_cmd = (
        f"{OLD} hook --agent codex --event session-start --rules-encoded AAAA --min-sessions 3"
    )
    _write(
        _hooks_file(home, "codex"),
        {"hooks": {"SessionStart": [_session_entry("codex", codex_cmd)]}},
    )

    out = _link(capsys, rules)

    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [claude_cmd]
    assert _faildex_commands(_hooks_file(home, "codex"), "SessionStart")[0] == codex_cmd
    rows = [line for line in out.splitlines() if "not managed" in line]
    assert any(claude_cmd in r and "--colour" in r for r in rows)
    assert any(codex_cmd in r and "--min-sessions" in r for r in rows)
    out = _link(capsys, rules, "--adopt")  # --adopt does not take it over either
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [claude_cmd]


# Review r1: a symlink named like a backup is never pruned, nor counted.


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_symlink_named_like_a_backup_is_neither_pruned_nor_counted(env, capsys):
    home, rules, *_ = env
    settings = _settings(home)
    _write(
        settings,
        {
            "hooks": {
                "PostToolUseFailure": [{"hooks": [_claude_entry(f"{OLD} hook --agent claude")]}]
            }
        },
    )
    folder = settings.parent
    target = folder / "mine.json"
    target.write_text("{}\n")
    link_name = folder / "settings.json.faildex-backup-1"  # the oldest name
    link_name.symlink_to(target)
    for n in range(1000, 1004):
        (folder / f"settings.json.faildex-backup-{n}").write_text("{}\n")

    _link(capsys, rules)

    assert link_name.is_symlink() and target.read_text() == "{}\n"
    regular = [
        p
        for p in folder.glob("settings.json.faildex-backup-*")
        if not p.is_symlink() and p.name.rsplit("-", 1)[1].isdigit()
    ]
    assert len(regular) == 3
    assert "settings.json.faildex-backup-1003" in {p.name for p in regular}
