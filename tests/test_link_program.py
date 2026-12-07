"""Hook commands call faildex by its path, so an agent started without the user's shell PATH
(the Codex and Claude desktop apps on macOS get launchd's PATH, without ~/.local/bin) still
finds it, and the Antigravity plugin starts faildex's MCP server the same way.

Every test works in a temporary home; none touches the real one.
"""

import json
import os
import sys
from pathlib import Path

import pytest

from faildex.agent_hooks import configure_claude, hook_program
from faildex.cli import main
from faildex.link import link, unlink

PROGRAM = "/opt/fx/bin/faildex"
posix_paths = pytest.mark.skipif(os.name == "nt", reason="POSIX paths; Windows keeps the name")


def _exe(folder: Path, name: str = "faildex") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n")
    return str(path)


def _hooks_step(steps, agent):
    """The hooks step; a hand-written faildex hook adds a "not managed" one after it."""
    (step,) = [
        s for s in steps if s.agent == agent and s.what == "hooks" and s.status != "not managed"
    ]
    return step


# Which program the hook commands start with.


@posix_paths
def test_the_running_faildex_is_used_by_its_path(tmp_path):
    exe = _exe(tmp_path / "bin")
    assert hook_program(exe, None, windows=False) == (exe, None)


@posix_paths
def test_a_relative_launcher_path_becomes_absolute(tmp_path, monkeypatch):
    exe = _exe(tmp_path / "venv" / "bin")
    monkeypatch.chdir(tmp_path)
    program, reason = hook_program(os.path.join("venv", "bin", "faildex"), None, windows=False)
    assert os.path.isabs(program) and os.path.samefile(program, exe) and reason is None


@posix_paths
def test_another_launcher_falls_back_to_the_faildex_on_path(tmp_path):
    found = _exe(tmp_path / "bin")
    assert hook_program(str(tmp_path / "pytest"), found, windows=False) == (found, None)


def test_without_any_faildex_the_name_stays(tmp_path):
    assert hook_program(str(tmp_path / "pytest"), None, windows=False) == ("faildex", "missing")


@posix_paths
def test_a_path_a_shell_would_split_keeps_the_name(tmp_path):
    exe = _exe(tmp_path / "My Tools")
    assert hook_program(exe, None, windows=False) == ("faildex", "unsafe")


def test_windows_keeps_the_name(tmp_path):
    exe = _exe(tmp_path / "bin", "faildex.exe")
    assert hook_program(exe, exe, windows=True) == ("faildex", None)


# Codex and Cursor: the session-start hook.


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_the_session_start_hook_calls_faildex_by_path(tmp_path, agent):
    home = tmp_path / "home"
    (home / f".{agent}").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    first = _hooks_step(link(rules, home, program=PROGRAM), agent.capitalize())
    text = (home / f".{agent}" / "hooks.json").read_text()
    assert first.status == "installed"
    assert f'"{PROGRAM} hook --agent {agent} --event session-start --rules-encoded ' in text
    assert _hooks_step(link(rules, home, program=PROGRAM), agent.capitalize()).status == "already"


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_relink_points_a_hook_by_name_at_the_path_and_keeps_others(tmp_path, agent):
    home = tmp_path / "home"
    (home / f".{agent}").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    link(rules, home)  # what an earlier faildex wrote: the name alone
    path = home / f".{agent}" / "hooks.json"
    data = json.loads(path.read_text())
    (event,) = data["hooks"]
    other = (
        {"hooks": [{"type": "command", "command": "other-tool hook"}]}
        if agent == "codex"
        else {"command": "other-tool hook"}
    )
    data["hooks"][event].insert(0, other)
    path.write_text(json.dumps(data))

    step = _hooks_step(link(rules, home, program=PROGRAM), agent.capitalize())
    assert step.status == "updated"
    hooks = json.loads(path.read_text())["hooks"][event]
    assert hooks[0] == other and len(hooks) == 2
    assert f"{PROGRAM} hook --agent {agent} --event session-start" in json.dumps(hooks[1])

    unlink(rules, home)
    assert json.loads(path.read_text())["hooks"][event] == [other]


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_a_session_start_hook_written_by_hand_stays(tmp_path, agent):
    home = tmp_path / "home"
    (home / f".{agent}").mkdir(parents=True)
    path = home / f".{agent}" / "hooks.json"
    mine = (
        f"/opt/x/faildex hook --agent {agent} --event session-start --rules /team/rules.md --log /l"
    )
    entry = (
        {"hooks": [{"type": "command", "command": mine}]} if agent == "codex" else {"command": mine}
    )
    event = "SessionStart" if agent == "codex" else "sessionStart"
    path.write_text(json.dumps({"hooks": {event: [entry]}}))
    step = _hooks_step(link(tmp_path / "rules.md", home, program=PROGRAM), agent.capitalize())
    assert step.status == "installed"
    hooks = json.loads(path.read_text())["hooks"][event]
    assert hooks[0] == entry and len(hooks) == 2
    assert f"{PROGRAM} hook --agent {agent} --event session-start --rules-encoded " in json.dumps(
        hooks[1]
    )


def test_relink_keeps_the_codex_hook_where_it_was(tmp_path):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    link(rules, home)
    path = home / ".codex" / "hooks.json"
    (ours,) = json.loads(path.read_text())["hooks"]["SessionStart"][0]["hooks"]
    other = {"type": "command", "command": "other-tool hook"}
    group = {"matcher": "startup", "timeout": 9, "hooks": [{**ours, "timeout": 9}, other]}
    path.write_text(json.dumps({"hooks": {"SessionStart": [group]}}))
    assert _hooks_step(link(rules, home, program=PROGRAM), "Codex").status == "updated"
    (after,) = json.loads(path.read_text())["hooks"]["SessionStart"]
    assert after["matcher"] == "startup" and after["timeout"] == 9
    assert after["hooks"][0]["timeout"] == 9 and after["hooks"][1] == other
    assert after["hooks"][0]["command"].startswith(f"{PROGRAM} hook --agent codex --event ")


def test_relink_keeps_the_cursor_hook_where_it_was(tmp_path):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    link(rules, home)
    path = home / ".cursor" / "hooks.json"
    data = json.loads(path.read_text())
    data["hooks"]["sessionStart"].append({"command": "other-tool hook"})
    path.write_text(json.dumps(data))
    assert _hooks_step(link(rules, home, program=PROGRAM), "Cursor").status == "updated"
    hooks = json.loads(path.read_text())["hooks"]["sessionStart"]
    assert hooks[0]["command"].startswith(f"{PROGRAM} hook --agent cursor --event ")
    assert hooks[1] == {"command": "other-tool hook"}


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_a_second_copy_of_the_link_hook_goes(tmp_path, agent):
    home = tmp_path / "home"
    (home / f".{agent}").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    link(rules, home)
    path = home / f".{agent}" / "hooks.json"
    data = json.loads(path.read_text())
    (event,) = data["hooks"]
    data["hooks"][event] = data["hooks"][event] * 2
    path.write_text(json.dumps(data))
    assert _hooks_step(link(rules, home, program=PROGRAM), agent.capitalize()).status == "updated"
    assert path.read_text().count("hook --agent") == 1


# Claude Code: the hook after a failed shell call.

BY_NAME = {"type": "command", "command": "faildex hook --agent claude", "timeout": 5}
BY_PATH = {"type": "command", "command": f"{PROGRAM} hook --agent claude", "timeout": 5}
OTHER = {"type": "command", "command": "other-tool hook", "timeout": 3}


def test_the_claude_code_hook_calls_faildex_by_path(tmp_path):
    path = tmp_path / "settings.json"
    assert configure_claude(path, False, False, program=PROGRAM)[0] == "installed"
    assert json.loads(path.read_text()) == {
        "hooks": {"PostToolUseFailure": [{"matcher": "*", "hooks": [BY_PATH]}]}
    }


def test_relink_points_the_claude_code_hook_by_name_at_the_path_in_place(tmp_path):
    path = tmp_path / "settings.json"
    group = {"matcher": "Bash", "hooks": [OTHER, BY_NAME]}
    path.write_text(json.dumps({"model": "opus", "hooks": {"PostToolUseFailure": [group]}}))
    status, note = configure_claude(path, False, False, program=PROGRAM)
    assert status == "updated" and "/hooks" in note
    assert json.loads(path.read_text()) == {
        "model": "opus",
        "hooks": {
            "PostToolUseFailure": [
                {"matcher": "Bash", "hooks": [OTHER]},
                {"matcher": "*", "hooks": [BY_PATH]},
            ]
        },
    }
    assert len(list(tmp_path.glob("settings.json.faildex-backup-*"))) == 1
    assert configure_claude(path, False, False, program=PROGRAM) == ("already", "")


def test_a_faildex_hook_written_by_hand_is_left_as_it_is(tmp_path):
    path = tmp_path / "settings.json"
    mine = {"hooks": {"PostToolUseFailure": [{"hooks": [{"command": "faildex hook --store /s"}]}]}}
    path.write_text(json.dumps(mine))
    assert configure_claude(path, False, False, program=PROGRAM) == ("already", "")
    assert json.loads(path.read_text()) == mine


def test_a_pre_tool_use_hook_by_name_moves_and_points_at_the_path(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [BY_NAME]}]}})
    )
    assert configure_claude(path, False, False, program=PROGRAM)[0] == "moved"
    assert json.loads(path.read_text()) == {
        "hooks": {"PostToolUseFailure": [{"matcher": "*", "hooks": [BY_PATH]}]}
    }


def test_unlink_takes_out_every_hook_written_by_path(tmp_path):
    home = tmp_path / "home"
    for folder in (".claude", ".codex", ".cursor"):
        (home / folder).mkdir(parents=True)
    rules = tmp_path / "rules.md"
    link(rules, home, program=PROGRAM)
    unlink(rules, home)
    for name in (".codex/hooks.json", ".cursor/hooks.json", ".claude/settings.json"):
        assert PROGRAM not in (home / name).read_text()  # the files stay, without the hooks


# Antigravity: the plugin starts faildex's MCP server.

MCP = Path(".gemini/config/plugins/faildex-rules/mcp_config.json")


def _antigravity_home(tmp_path):
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    return home


def test_the_antigravity_plugin_starts_faildex_mcp_by_path(tmp_path):
    home = _antigravity_home(tmp_path)
    rules = tmp_path / "rules.md"
    steps = link(rules, home, program=PROGRAM)
    (step,) = [s for s in steps if s.agent == "Antigravity" and s.what == "mcp"]
    assert step.status == "installed"
    expected = {"mcpServers": {"faildex": {"command": PROGRAM, "args": ["mcp"]}}}
    assert json.loads((home / MCP).read_text()) == expected
    again = link(rules, home, program=PROGRAM)
    assert [s.status for s in again if s.what == "mcp"] == ["already"]
    unlink(rules, home)
    assert not (home / MCP).exists()
    assert not (home / ".gemini/config/plugins/faildex-rules").exists()


def test_relink_points_the_mcp_server_at_a_new_path(tmp_path):
    home = _antigravity_home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home)
    assert json.loads((home / MCP).read_text())["mcpServers"]["faildex"]["command"] == "faildex"
    steps = link(rules, home, program=PROGRAM)
    assert [s.status for s in steps if s.what == "mcp"] == ["updated"]
    assert json.loads((home / MCP).read_text())["mcpServers"]["faildex"]["command"] == PROGRAM


def test_dry_run_writes_no_mcp_config(tmp_path):
    home = _antigravity_home(tmp_path)
    steps = link(tmp_path / "rules.md", home, dry_run=True, program=PROGRAM)
    assert [s.status for s in steps if s.what == "mcp"] == ["would install"]
    assert not (home / MCP).exists()


def test_a_gemini_folder_without_antigravity_is_named_in_the_skip_note(tmp_path):
    home = tmp_path / "home"
    (home / ".gemini").mkdir(parents=True)  # Gemini CLI alone
    steps = link(tmp_path / "rules.md", home)
    (step,) = [s for s in steps if s.agent == "Antigravity"]
    assert step.status == "skipped"
    assert step.note == (
        "Antigravity is not installed (no antigravity, antigravity-cli or config folder in ~/.gemini)"
    )


# The command line: `faildex link` uses the faildex that runs it.


@posix_paths
def test_faildex_link_writes_the_path_of_the_running_faildex(tmp_path, monkeypatch, capsys):
    exe = _exe(tmp_path / "tools" / "bin")
    monkeypatch.setattr(sys, "argv", [exe, "link"])
    assert main(["link"]) == 0
    home = Path(os.environ["HOME"])
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    (group,) = settings["hooks"]["PostToolUseFailure"]
    assert group["hooks"][0]["command"] == f"{exe} hook --agent claude"
    assert "by name" not in capsys.readouterr().out


@posix_paths
def test_a_path_a_shell_would_split_is_reported_and_the_name_is_used(tmp_path, monkeypatch, capsys):
    exe = _exe(tmp_path / "My Tools" / "bin")
    monkeypatch.setattr(sys, "argv", [exe, "link"])
    assert main(["link"]) == 0
    home = Path(os.environ["HOME"])
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    (group,) = settings["hooks"]["PostToolUseFailure"]
    assert group["hooks"][0]["command"] == "faildex hook --agent claude"
    out = capsys.readouterr().out
    assert "by name" in out and exe in out
