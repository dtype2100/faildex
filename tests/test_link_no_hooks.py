"""`faildex link --no-hooks` links the rules and the skill without faildex's hooks and
remembers it: a later `faildex link` keeps them off until `faildex link --hooks`.

Every test works in a temporary home; none touches the real one.
"""

import json
import os
from pathlib import Path

import pytest

from faildex.agent_hooks import configure_claude
from faildex.cli import main
from faildex.link import link, unlink

ALL = {"claude", "codex", "cursor"}
FILES = (".claude/settings.json", ".codex/hooks.json", ".cursor/hooks.json")
CODEX_OTHER = {
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "other-tool hook"}]}]}
}
CURSOR_OTHER = {"version": 1, "hooks": {"sessionStart": [{"command": "other-tool hook"}]}}


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    for folder in (".claude", ".codex", ".cursor"):
        (home / folder).mkdir(parents=True)
    (home / ".codex" / "hooks.json").write_text(json.dumps(CODEX_OTHER))
    (home / ".cursor" / "hooks.json").write_text(json.dumps(CURSOR_OTHER))
    return home


# faildex link's Claude Code hooks: after a failed call (PostToolUseFailure, PostToolBatch)
# and the Stop gate's (UserPromptSubmit, Stop); one session-start hook for Codex and Cursor.
ON = {FILES[0]: 4, FILES[1]: 1, FILES[2]: 1}


def _ours(home: Path) -> dict[str, int]:
    """How many faildex hooks each hook file holds."""
    return {
        name: (home / name).read_text().count("hook --agent") if (home / name).exists() else 0
        for name in FILES
    }


def _hook_steps(steps) -> dict[str, tuple[str, str]]:
    return {s.agent: (s.status, s.note) for s in steps if s.what == "hooks"}


def test_no_hooks_links_the_rules_and_the_skill_and_no_hook(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    steps = link(rules, home, hooks_off=ALL)
    assert set(_ours(home).values()) == {0}
    assert json.loads((home / ".codex/hooks.json").read_text()) == CODEX_OTHER
    assert json.loads((home / ".cursor/hooks.json").read_text()) == CURSOR_OTHER
    hooks = _hook_steps(steps)
    assert {status for status, _ in hooks.values()} == {"off"}
    assert "no notice after a failed tool call, no gates" in hooks["Claude Code"][1]
    assert "rules are not loaded at session start" in hooks["Codex"][1]
    assert "rules are not loaded at session start" in hooks["Cursor"][1]
    assert (home / ".claude/skills/faildex/SKILL.md").is_file()
    assert f"@{rules.resolve()}" in (home / ".claude/CLAUDE.md").read_text()


def test_a_later_link_keeps_the_hooks_off(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home, hooks_off=ALL)
    steps = link(rules, home)
    assert set(_ours(home).values()) == {0}
    assert {status for status, _ in _hook_steps(steps).values()} == {"off"}


def test_hooks_turns_them_back_on_and_they_stay_on(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home, hooks_off=ALL)
    steps = link(rules, home, hooks_off=set())
    assert _ours(home) == ON
    assert {status for status, _ in _hook_steps(steps).values()} == {"installed"}
    link(rules, home)
    assert _ours(home) == ON


def test_no_hooks_for_one_agent_leaves_the_others(tmp_path):
    home = _home(tmp_path)
    link(tmp_path / "rules.md", home, hooks_off={"cursor"})
    assert _ours(home) == {FILES[0]: 4, FILES[1]: 1, FILES[2]: 0}


def test_no_hooks_after_a_link_takes_ours_out_and_keeps_the_others(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home)
    steps = link(rules, home, hooks_off=ALL)
    assert set(_ours(home).values()) == {0}
    assert {status for status, _ in _hook_steps(steps).values()} == {"removed"}
    assert json.loads((home / ".codex/hooks.json").read_text()) == CODEX_OTHER
    assert json.loads((home / ".cursor/hooks.json").read_text()) == CURSOR_OTHER
    # link made it for its hook alone; it stays, without that hook
    assert json.loads((home / ".claude/settings.json").read_text()) == {}


def test_remove_forgets_hooks_off(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home, hooks_off={"codex"})
    unlink(rules, home)
    assert not (home / ".faildex-link.json").exists()
    link(rules, home)
    assert _ours(home)[".codex/hooks.json"] == 1


def test_dry_run_neither_writes_nor_remembers(tmp_path):
    home = _home(tmp_path)
    rules = tmp_path / "rules.md"
    link(rules, home)
    names = (*FILES, ".faildex-link.json")
    before = {name: (home / name).read_bytes() for name in names}
    steps = link(rules, home, dry_run=True, hooks_off=ALL)
    assert {status for status, _ in _hook_steps(steps).values()} == {"would remove"}
    assert {name: (home / name).read_bytes() for name in names} == before


def test_an_unknown_agent_in_the_record_is_rejected(tmp_path):
    home = _home(tmp_path)
    (home / ".faildex-link.json").write_text('{"files": [], "dirs": [], "hooks_off": ["vim"]}')
    with pytest.raises(ValueError):
        link(tmp_path / "rules.md", home)


def test_taking_the_claude_code_hook_out_leaves_no_empty_hooks_object(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus"}\n')
    configure_claude(path, False, False)
    configure_claude(path, True, False)
    assert json.loads(path.read_text()) == {"model": "opus"}


def test_the_command_line(capsys):
    home = Path(os.environ["HOME"])
    for folder in (".claude", ".codex", ".cursor"):
        (home / folder).mkdir(parents=True)
    assert main(["link", "--no-hooks"]) == 0
    out = capsys.readouterr().out
    assert "faildex link --hooks" in out
    assert set(_ours(home).values()) == {0}
    assert main(["link", "--no-hooks", "cursor"]) == 0
    assert _ours(home) == {FILES[0]: 4, FILES[1]: 1, FILES[2]: 0}
    assert main(["link"]) == 0
    assert _ours(home)[FILES[2]] == 0
    assert main(["link", "--hooks"]) == 0
    assert _ours(home) == ON


def test_hooks_and_no_hooks_together_are_refused():
    with pytest.raises(SystemExit):
        main(["link", "--hooks", "--no-hooks"])


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080", "https://example.invalid"])
def test_link_says_when_cursor_will_ignore_its_hooks_file(tmp_path, url):
    """Cursor ignores a whole hooks.json while any command in it holds a URL, so faildex's
    session-start hook there never runs; link says so (another tool's entry, left alone)."""
    home = _home(tmp_path)
    path = home / ".cursor" / "hooks.json"
    other = {"command": f"other-tool hook --server-url {url}"}
    path.write_text(json.dumps({"version": 1, "hooks": {"sessionStart": [other]}}))
    steps = link(tmp_path / "rules.md", home)
    status, note = _hook_steps(steps)["Cursor"]
    assert status == "installed"
    assert "URL" in note and "Cursor ignores" in note
    assert json.loads(path.read_text())["hooks"]["sessionStart"][0] == other


def test_no_url_note_without_a_url(tmp_path):
    home = _home(tmp_path)
    steps = link(tmp_path / "rules.md", home)
    assert "URL" not in _hook_steps(steps)["Cursor"][1]
