"""`faildex link` rewrites a hooks file with the permissions it had, and makes a new one
as any program would (`0o666 & ~umask`). Every test runs the real `faildex link` command
line in a temporary home (conftest); none touches the real one. Paths are invented."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from faildex.cli import main

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")

HAND = "faildex hook --log /x/hook.jsonl"  # a hand-written faildex hook: --adopt takes it


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Path(os.environ["HOME"])
    for folder in (".claude", ".codex", ".cursor"):
        (home / folder).mkdir()
    exe = tmp_path / "bin" / "faildex"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "argv", [str(exe), "link"])
    old = os.umask(0o027)  # not 022, so a new file's mode tells umask from a fixed 644
    yield home
    os.umask(old)


def _files(home) -> dict[str, Path]:
    return {
        "claude": home / ".claude" / "settings.json",
        "codex": home / ".codex" / "hooks.json",
        "cursor": home / ".cursor" / "hooks.json",
    }


def _hand(agent: str) -> dict:
    if agent == "claude":
        hook = {"type": "command", "command": HAND, "timeout": 5}
        return {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [hook]}]}}
    command = f"{HAND} --event session-start --rules-encoded abc"
    if agent == "codex":
        hook = {"type": "command", "command": command, "timeout": 5}
        return {"hooks": {"SessionStart": [{"hooks": [hook]}]}}
    return {"version": 1, "hooks": {"sessionStart": [{"command": command}]}}


def _link(tmp_path, capsys, *options) -> str:
    capsys.readouterr()
    assert main(["link", "--rules", str(tmp_path / "rules.md"), *options]) == 0
    return capsys.readouterr().out


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("mode", [0o644, 0o600])
@pytest.mark.parametrize("how", ["link", "adopt", "remove"])
def test_a_rewritten_hooks_file_keeps_its_mode(home, tmp_path, capsys, mode, how):
    files = _files(home)
    for agent, path in files.items():
        data = _hand(agent) if how == "adopt" else {"hooks": {}}
        path.write_text(json.dumps(data, indent=2) + "\n")
    if how == "remove":
        _link(tmp_path, capsys)  # faildex's hooks are there to take out
    before = {agent: path.read_text() for agent, path in files.items()}
    for path in files.values():
        path.chmod(mode)

    _link(tmp_path, capsys, *{"link": [], "adopt": ["--adopt"], "remove": ["--remove"]}[how])

    for agent, path in files.items():
        assert path.read_text() != before[agent], agent  # link did rewrite it
        assert oct(_mode(path)) == oct(mode), agent


def test_a_hooks_file_link_makes_gets_the_umask_mode(home, tmp_path, capsys):
    files = _files(home)
    for path in files.values():
        assert not path.exists()

    _link(tmp_path, capsys)

    for agent, path in files.items():
        assert path.exists(), agent
        assert oct(_mode(path)) == oct(0o666 & ~0o027), agent
