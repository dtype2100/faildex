"""faildex's Claude Code hook runs after any failed tool call (matcher "*"), not only after
a failed shell call: a fresh `faildex link`, one over an install with matcher "Bash", a
second run and a settings file with other tools' hooks all end with one faildex entry under
matcher "*", everything else kept.

Every test works in a temporary home; none touches the real one.
"""

import json
from pathlib import Path

import pytest

from faildex.agent_hooks import CLAUDE_MATCHER, configure_claude
from faildex.guide import CLAUDE_HOOK

OURS = {"type": "command", "command": "faildex hook --agent claude", "timeout": 5}
OTHER = {"type": "command", "command": "herdr hook", "timeout": 3}


def _settings(tmp_path: Path, data=None) -> Path:
    path = tmp_path / "settings.json"
    if data is not None:
        path.write_text(json.dumps(data, indent=2) + "\n")
    return path


def _post(path: Path) -> list:
    return json.loads(path.read_text())["hooks"]["PostToolUseFailure"]


def _ours(groups: list) -> list[tuple[str, dict]]:
    """(matcher, hook) of every faildex hook in these groups."""
    return [
        (group.get("matcher"), hook)
        for group in groups
        for hook in group.get("hooks", [])
        if "faildex" in hook.get("command", "")
    ]


def test_the_matcher_is_every_tool():
    assert CLAUDE_MATCHER == "*"
    assert json.loads(CLAUDE_HOOK)["hooks"]["PostToolUseFailure"][0]["matcher"] == "*"


def test_a_fresh_install_runs_after_every_tool(tmp_path):
    path = _settings(tmp_path)
    assert configure_claude(path, False, False)[0] == "installed"
    assert _post(path) == [{"matcher": "*", "hooks": [OURS]}]


def test_an_install_with_matcher_bash_becomes_every_tool(tmp_path):
    path = _settings(
        tmp_path, {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [OURS]}]}}
    )
    assert configure_claude(path, False, False)[0] == "updated"
    assert _post(path) == [{"matcher": "*", "hooks": [OURS]}]


def test_a_second_run_changes_nothing(tmp_path):
    path = _settings(
        tmp_path, {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [OURS]}]}}
    )
    configure_claude(path, False, False)
    after = path.read_bytes()
    assert configure_claude(path, False, False)[0] == "already"
    assert path.read_bytes() == after
    assert _ours(_post(path)) == [("*", OURS)]


def test_bash_and_every_tool_copies_become_one(tmp_path):
    path = _settings(
        tmp_path,
        {
            "hooks": {
                "PostToolUseFailure": [
                    {"matcher": "*", "hooks": [OURS]},
                    {"matcher": "Bash", "hooks": [OURS]},
                ]
            }
        },
    )
    configure_claude(path, False, False)
    assert _post(path) == [{"matcher": "*", "hooks": [OURS]}]


def test_other_tools_hooks_stay_where_they_are(tmp_path):
    """A group with another tool's hook keeps it under matcher "Bash"; only faildex's hook
    moves, to a group of its own right after it. Groups with other matchers stay."""
    original = {
        "model": "opus",
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [OTHER]}],
            "PostToolUseFailure": [
                {"matcher": "Edit", "hooks": [OTHER]},
                {"matcher": "Bash", "hooks": [OTHER, OURS]},
            ],
            "Stop": [{"hooks": [OTHER]}],
        },
    }
    path = _settings(tmp_path, original)
    assert configure_claude(path, False, False)[0] == "updated"
    data = json.loads(path.read_text())
    assert data["hooks"]["PostToolUseFailure"] == [
        {"matcher": "Edit", "hooks": [OTHER]},
        {"matcher": "Bash", "hooks": [OTHER]},
        {"matcher": "*", "hooks": [OURS]},
    ]
    for event in ("PreToolUse", "Stop"):
        assert data["hooks"][event] == original["hooks"][event]
    assert data["model"] == "opus"


def test_kept_options_move_with_the_hook(tmp_path):
    mine = {**OURS, "command": "faildex hook --agent claude --log /x/hook.jsonl"}
    path = _settings(
        tmp_path, {"hooks": {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [mine]}]}}
    )
    configure_claude(path, False, False)
    assert _post(path) == [{"matcher": "*", "hooks": [mine]}]


@pytest.mark.parametrize(
    "group",
    [
        {"matcher": "Edit", "hooks": [OURS]},  # the user's own condition
        {"matcher": "Bash", "if": "x", "hooks": [OURS]},  # more than a matcher
        {"matcher": "Bash", "hooks": [{**OURS, "command": "faildex hook --log /x/l"}]},  # by hand
    ],
)
def test_a_hook_under_another_condition_or_by_hand_is_left(tmp_path, group):
    path = _settings(tmp_path, {"hooks": {"PostToolUseFailure": [group]}})
    configure_claude(path, False, False)
    assert _post(path)[0] == group


def test_remove_takes_out_the_every_tool_hook(tmp_path):
    path = _settings(
        tmp_path, {"hooks": {"PostToolUseFailure": [{"matcher": "*", "hooks": [OTHER, OURS]}]}}
    )
    assert configure_claude(path, True, False)[0] == "removed"
    assert _post(path) == [{"matcher": "*", "hooks": [OTHER]}]


# `faildex link --check` (review r1 P2-1, P2-4) ------------------------------------------


def _home_with(tmp_path: Path, hooks: dict) -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": hooks}))
    return home


def test_check_says_an_install_under_the_old_matcher_needs_a_link(tmp_path, monkeypatch, capsys):
    from faildex.cli import main
    from faildex.link import OLD_MATCHER_NOTE, check, link

    home = _home_with(tmp_path, {"PostToolUseFailure": [{"matcher": "Bash", "hooks": [OURS]}]})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    rules = tmp_path / "rules.md"
    old = [s for s in check(rules, home) if s.note == OLD_MATCHER_NOTE]
    assert [(s.agent, s.status) for s in old] == [("Claude Code", "differs")]
    assert "run faildex link" in OLD_MATCHER_NOTE
    assert main(["--lang", "ko", "link", "--check", "--rules", str(rules)]) == 0
    assert "예전 matcher Bash" in capsys.readouterr().out
    link(rules, home)
    assert not [s for s in check(rules, home) if s.note == OLD_MATCHER_NOTE]


@pytest.mark.parametrize("event", ["Stop", "UserPromptSubmit", "PostToolBatch"])
def test_check_shows_a_second_link_hook_as_it_is_on_disk(tmp_path, event):
    from faildex.agent_hooks import CLAUDE_TIMEOUTS, inventory

    timeout = CLAUDE_TIMEOUTS[event]
    first = {"type": "command", "command": "faildex hook --agent claude", "timeout": timeout}
    second = {**first, "command": "/gone/faildex hook --agent claude --store /b"}
    path = _settings(tmp_path, {"hooks": {event: [{"hooks": [first, second]}]}})
    found = {command: item for name, command, item in inventory("claude", path) if name == event}
    assert set(found) == {first["command"], second["command"]}
    item = found[second["command"]]
    assert (item.reason, item.command, item.program) == (
        "several",
        second["command"],
        "/gone/faildex",
    )


# What help says matches the hooks link installs (review r2 P2-3) ----------------------------


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_help_tells_of_every_tool_the_batch_the_gates_and_grok(lang):
    from faildex.i18n import CATALOG

    text = CATALOG[lang]
    for key in ("help.first.6.change", "about.hook", "about.link"):
        assert "Read" in text[key] or "PostToolBatch" in text[key], key
        for stale in (
            "MCP tools and file tools get nothing",
            "파일 도구에는 뜨지",
            "셸 명령이 실패한 직후",
        ):
            assert stale not in text[key], key
    for key in ("about.link", "help.undo", "help.first.5.change"):
        assert "Grok" in text[key] and "UserPromptSubmit" in text[key], key
    assert "PostToolBatch" in text["help.undo"] and "PostToolBatch" in text["about.link"]


# The summary of link names Grok Build, as its help does (review r3 P2-1) ------------------------


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_the_link_summary_names_grok_build(lang):
    from faildex.i18n import CATALOG

    assert "Grok Build" in CATALOG[lang]["cmd.link"]
