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
                        "hooks": [
                            _claude_entry(
                                "/opt/older/faildex hook --agent claude --store /data/store"
                                " --refresh-every 10",
                                7,  # an exact copy: same matcher and timeout too
                            )
                        ],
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
                        _session_entry(agent, f"faildex {session} --log /data/hook.jsonl"),
                    ]
                },
                **({"version": 1} if agent == "cursor" else {}),
            },
        )

    out = _link(capsys, rules)

    settings = json.loads(_settings(home).read_text())
    # The link hook leaves the group it shared for one of its own under matcher "*"; the
    # exact copy in the second group goes.
    assert settings["hooks"]["PostToolUseFailure"] == [
        {"matcher": "Bash", "hooks": [OTHER]},
        {
            "matcher": "*",
            "hooks": [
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
            "matcher": "*",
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


# (e) Only the backups link made and recorded are pruned, to the newest three; files
# merely named like backups, and backups an older faildex made without a record, stay.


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
    first = max(
        (p for p in folder.glob("settings.json.faildex-backup-*") if p.name[-1].isdigit()),
        key=lambda p: int(p.name.rsplit("-", 1)[1]),
    )
    assert f"{OLD} hook --agent claude" in first.read_text()  # the one just made
    for every in range(11, 15):  # four more changing runs: five backups made in all
        _link(capsys, rules, "--refresh-every", str(every))

    kept = sorted(
        p.name
        for p in folder.iterdir()
        if p.name.startswith("settings.json.faildex-backup-") and p.name.split("-")[-1].isdigit()
    )
    unrecorded = [f"settings.json.faildex-backup-{n}" for n in range(1000, 1005)]
    assert set(unrecorded) <= set(kept)  # made without a record: never pruned
    assert len(kept) == len(unrecorded) + 3  # of link's five, the newest three
    assert first.name not in kept
    assert all((folder / name).read_text() == "mine\n" for name in others)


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
    assert len(regular) == 5  # the four without a record stay, and the one just made


# Review r1: only exact copies go; hooks with other options all stay, with a warning.

ROWS = {"claude": "settings.json", "codex": ".codex", "cursor": ".cursor"}


def _place(home, agent, commands):
    """Put these faildex hook commands, in order, where `faildex link` puts its own."""
    if agent == "claude":
        hooks = [_claude_entry(command) for command in commands]
        _write(
            _settings(home),
            {"hooks": {"PostToolUseFailure": [{"matcher": "*", "hooks": hooks}]}},
        )
        return _settings(home), "PostToolUseFailure"
    entries = [_session_entry(agent, command) for command in commands]
    _write(_hooks_file(home, agent), {"hooks": {_event(agent): entries}})
    return _hooks_file(home, agent), _event(agent)


def _managed(agent, program, options=""):
    if agent == "claude":
        return f"{program} hook --agent claude{options}"
    return f"{program} hook --agent {agent} --event session-start --rules-encoded AAAA{options}"


def _rows(out, agent):
    return [line for line in out.splitlines() if "not managed" in line and ROWS[agent] in line]


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_a_hand_written_hook_beside_a_link_hook_keeps_its_options(env, capsys, agent):
    home, rules, program, encoded = env
    event_option = "" if agent == "claude" else " --event session-start"
    mine = f"{OLD} hook{event_option} --store /x/store --log /x/hook.jsonl --refresh-every 10"
    # a link hook with an option of its own: --adopt does not replace it (review r2)
    path, event = _place(home, agent, [_managed(agent, OLD, " --log /x/other"), mine])
    expected = _managed(agent, program, " --log /x/other").replace("AAAA", encoded)

    outs = []
    for options in ((), ("--adopt",)):
        outs.append(_link(capsys, rules, *options))
        assert _faildex_commands(path, event) == [expected, mine], options
    for out in outs:
        rows = _rows(out, agent)
        assert len(rows) == 1 and mine in rows[0]
        assert "faildex link --adopt takes it over" not in rows[0]


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_link_hooks_with_other_options_all_stay_with_one_warning(env, capsys, agent):
    home, rules, program, encoded = env
    path, event = _place(
        home, agent, [_managed(agent, OLD), _managed(agent, "/opt/older/faildex", " --log /x/l")]
    )
    out = _link(capsys, rules)
    first = _managed(agent, program).replace("AAAA", encoded)
    second = _managed(agent, program, " --log /x/l").replace("AAAA", encoded)
    assert _faildex_commands(path, event) == [first, second]
    rows = _rows(out, agent)
    assert len(rows) == 1 and second in rows[0]


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_exact_copies_of_a_link_hook_become_one(env, capsys, agent):
    home, rules, program, encoded = env
    path, event = _place(
        home,
        agent,
        [_managed(agent, OLD, " --log /x/l"), _managed(agent, "faildex", " --log /x/l")],
    )
    out = _link(capsys, rules)
    expected = _managed(agent, program, " --log /x/l").replace("AAAA", encoded)
    assert _faildex_commands(path, event) == [expected]
    assert _rows(out, agent) == []


# Review r1: moving and taking out go through the same check as updating.

BEFORE = {"claude": "PreToolUse", "codex": "PreToolUse", "cursor": "beforeShellExecution"}


def _pre_entries(agent, commands):
    if agent == "claude":
        return [{"matcher": "Bash", "hooks": [_claude_entry(c) for c in commands]}]
    if agent == "codex":
        return [{"matcher": "Bash", "hooks": [_claude_entry(c)]} for c in commands]
    return [{"command": c} for c in commands]


def _pre_hooks(agent):
    """(hand-written, link hook with an option link does not carry over, link hook) before
    a shell command."""
    if agent == "claude":
        return (
            f"{OLD} hook --store /x/pre",
            f"{OLD} hook --agent claude --colour pre",
            "faildex hook --agent claude",
        )
    return (
        f"{OLD} hook --event pre-shell --log /x/l",
        f"{OLD} hook --agent {agent} --event pre-shell --colour x",
        f"faildex hook --agent {agent} --event pre-shell",
    )


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_faildex_hooks_link_did_not_write_stay_before_a_shell_command(env, capsys, agent):
    home, rules, program, _ = env
    hand, odd, ours = _pre_hooks(agent)
    path = _settings(home) if agent == "claude" else _hooks_file(home, agent)
    _write(path, {"hooks": {BEFORE[agent]: _pre_entries(agent, [hand, odd, ours])}})

    out = _link(capsys, rules)

    assert _faildex_commands(path, BEFORE[agent]) == [hand, odd]  # the link hook went
    rows = _rows(out, agent)
    assert len(rows) == 2
    assert any(hand in r and BEFORE[agent] in r for r in rows)
    assert any(odd in r and "--colour" in r for r in rows)
    if agent == "claude":  # the link hook moved after a failure, as before
        assert _faildex_commands(path, "PostToolUseFailure") == [f"{program} hook --agent claude"]


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
@pytest.mark.parametrize("how", [["--remove"], ["--no-hooks"]])
def test_remove_and_no_hooks_keep_hooks_link_did_not_write(env, capsys, agent, how):
    home, rules, *_ = env
    event_option = "" if agent == "claude" else " --event session-start"
    hand = f"{OLD} hook{event_option} --store /x/s"
    odd = _managed(agent, OLD, " --colour x")
    path, event = _place(home, agent, [_managed(agent, OLD), hand, odd])
    pre_hand, pre_odd, pre_ours = _pre_hooks(agent)
    data = json.loads(path.read_text())
    data["hooks"][BEFORE[agent]] = _pre_entries(agent, [pre_hand, pre_odd, pre_ours])
    _write(path, data)

    out = _link(capsys, rules, *how)

    assert _faildex_commands(path, event) == [hand, odd]
    assert _faildex_commands(path, BEFORE[agent]) == [pre_hand, pre_odd]
    rows = _rows(out, agent)
    for command in (hand, odd, pre_hand, pre_odd):
        assert sum(command in r for r in rows) == 1, command


# Review r1: tests that were missing.


def test_link_refresh_every_sets_and_replaces_the_value_and_a_plain_link_keeps_it(env, capsys):
    home, rules, program, _ = env
    _link(capsys, rules, "--refresh-every", "10")
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
        f"{program} hook --agent claude --refresh-every 10"
    ]
    for old in ("--refresh-every 5", "--refresh-every=3"):
        _place(home, "claude", [f"{OLD} hook --agent claude --log /x/l {old}"])
        _link(capsys, rules, "--refresh-every", "7")
        assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
            f"{program} hook --agent claude --log /x/l --refresh-every 7"
        ], old
    _link(capsys, rules)
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
        f"{program} hook --agent claude --log /x/l --refresh-every 7"
    ]


@pytest.mark.parametrize("value", ["0", "-1", "ten"])
def test_link_refresh_every_refuses_a_value_that_is_not_a_whole_number_of_1_or_more(
    env, capsys, value
):
    home, rules, *_ = env
    before = _digest(home)
    with pytest.raises(SystemExit) as stop:
        main(["link", "--rules", str(rules), f"--refresh-every={value}"])
    assert stop.value.code == 2 and _digest(home) == before


@pytest.mark.parametrize(
    "options",
    [
        ["--check", "--dry-run"],
        ["--check", "--adopt"],
        ["--check", "--remove"],
        ["--check", "--refresh-every", "5"],
        ["--check", "--no-hooks"],
        ["--check", "--hooks"],
        ["--remove", "--adopt"],
        ["--remove", "--refresh-every", "5"],
        ["--remove", "--no-hooks", "cursor"],
        ["--remove", "--hooks"],
        ["--hooks", "--no-hooks"],
    ],
)
def test_link_options_that_do_not_go_together_are_refused(env, capsys, options):
    home, rules, *_ = env
    before = _digest(home)
    with pytest.raises(SystemExit) as stop:
        main(["link", "--rules", str(rules), *options])
    assert stop.value.code == 2 and _digest(home) == before
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize("agent", ["codex", "cursor"])
def test_adopt_takes_over_a_hand_written_session_start_hook(env, capsys, agent):
    home, rules, program, encoded = env
    mine = f"{OLD} hook --event session-start --log /x/l --store /x/s"
    path, event = _place(home, agent, [mine])
    before = _digest(home)
    out = _link(capsys, rules, "--adopt", "--dry-run")
    assert _digest(home) == before and "would update" in out

    out = _link(capsys, rules, "--adopt")

    expected = (
        f"{program} hook --agent {agent} --event session-start --rules-encoded {encoded}"
        " --log /x/l --store /x/s"
    )
    assert _faildex_commands(path, event) == [expected]
    assert _rows(out, agent) == []
    after = _digest(home)
    _link(capsys, rules)
    assert _digest(home) == after


@pytest.mark.skipif(os.name == "nt", reason="Windows hooks call faildex by name")
def test_check_says_when_a_hook_runs_another_faildex(env, capsys, tmp_path):
    home, rules, *_ = env
    other = tmp_path / "other" / "bin" / "faildex"
    other.parent.mkdir(parents=True)
    other.write_text("#!/bin/sh\n")
    _place(home, "claude", [f"{other} hook --agent claude"])
    out = _link(capsys, rules, "--check")
    (row,) = [line for line in out.splitlines() if "settings.json" in line and "managed" in line]
    assert f"it runs {other}, not this faildex" in row


def test_check_speaks_korean_when_asked(env, capsys, tmp_path):
    from faildex.link import COPY

    home, rules, *_ = env
    _settings(home).write_text("{ not json\n")
    plugin = home / ".gemini" / "config" / "plugins" / "faildex-rules"
    (plugin / "rules").mkdir(parents=True)
    (plugin / "plugin.json").write_text('{"name": "faildex-rules"}\n')
    (plugin / "rules" / "AGENTS.md").write_text(COPY.format(rules.resolve()) + "# rules\n")
    capsys.readouterr()
    assert main(["--lang", "ko", "link", "--rules", str(rules), "--check"]) == 0
    out = capsys.readouterr().out
    assert "could not read it as hooks" not in out and "rules copy" not in out
    assert "훅 파일로 읽을 수 없습니다" in out and "규칙 사본" in out


# Review r2: an exact copy has the same command, the same other fields and the same
# group conditions (matcher); any difference keeps both, with a warning.


def _timed(agent, command, timeout, matcher=None):
    """A hook entry with this timeout (and, for Claude Code and Codex, this matcher)."""
    hook = {"type": "command", "command": command, "timeout": timeout}
    if agent == "cursor":
        return {"command": command, "timeout": timeout}
    group = {"hooks": [hook]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


def _write_entries(home, agent, entries):
    if agent == "claude":
        _write(_settings(home), {"hooks": {"PostToolUseFailure": entries}})
        return _settings(home), "PostToolUseFailure"
    _write(_hooks_file(home, agent), {"hooks": {_event(agent): entries}})
    return _hooks_file(home, agent), _event(agent)


@pytest.mark.parametrize(
    ("agent", "second"),
    [
        ("claude", {"timeout": 9}),
        ("claude", {"matcher": "Edit"}),
        ("codex", {"timeout": 9}),
        ("codex", {"matcher": "startup"}),
        ("cursor", {"timeout": 9}),
    ],
)
def test_the_same_command_with_another_timeout_or_matcher_is_kept(env, capsys, agent, second):
    home, rules, program, encoded = env
    command = _managed(agent, OLD, " --log /x/l")
    entries = [
        _timed(agent, command, 5, "Bash" if agent == "claude" else None),
        _timed(
            agent,
            command,
            second.get("timeout", 5),
            second.get("matcher", "Bash" if agent == "claude" else None),
        ),
    ]
    path, event = _write_entries(home, agent, entries)

    out = _link(capsys, rules)

    new = _managed(agent, program, " --log /x/l").replace("AAAA", encoded)
    assert _faildex_commands(path, event) == [new, new]
    hooks = json.loads(path.read_text())["hooks"][event]
    assert len(hooks) == 2
    assert len(_rows(out, agent)) == 1


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_adopt_keeps_a_hand_written_hook_that_differs_only_in_its_timeout(env, capsys, agent):
    home, rules, program, encoded = env
    event_option = "" if agent == "claude" else " --event session-start"
    mine = f"{OLD} hook{event_option} --log /x/l"
    entries = [
        _timed(
            agent, _managed(agent, OLD, " --log /x/l"), 5, "Bash" if agent == "claude" else None
        ),
        _timed(agent, mine, 9, "Bash" if agent == "claude" else None),
    ]
    path, event = _write_entries(home, agent, entries)

    out = _link(capsys, rules, "--adopt")

    new = _managed(agent, program, " --log /x/l").replace("AAAA", encoded)
    assert _faildex_commands(path, event) == [new, mine]
    assert len(_rows(out, agent)) == 1


# Review r2: a link hook under Claude Code's PreToolUse goes, when one is already after
# a failure, only as an exact copy of it; otherwise it stays, with a warning.


def test_a_pre_tool_use_link_hook_with_other_options_stays_beside_the_one_after_failure(
    env, capsys
):
    home, rules, program, _ = env
    pre = [{"matcher": "Bash", "hooks": [_claude_entry("faildex hook --agent claude --log /x/l")]}]
    post = [{"matcher": "Bash", "hooks": [_claude_entry(f"{OLD} hook --agent claude")]}]
    _write(_settings(home), {"hooks": {"PreToolUse": pre, "PostToolUseFailure": post}})

    out = _link(capsys, rules)

    data = json.loads(_settings(home).read_text())
    assert data["hooks"]["PreToolUse"] == pre
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
        f"{program} hook --agent claude"
    ]
    rows = _rows(out, "claude")
    assert len(rows) == 1 and "PreToolUse" in rows[0] and "--log /x/l" in rows[0]


def test_a_pre_tool_use_link_hook_that_is_an_exact_copy_goes(env, capsys):
    home, rules, program, _ = env
    pre = [{"matcher": "Bash", "hooks": [_claude_entry("faildex hook --agent claude --log /x/l")]}]
    post = [{"matcher": "Bash", "hooks": [_claude_entry(f"{OLD} hook --agent claude --log /x/l")]}]
    _write(_settings(home), {"hooks": {"PreToolUse": pre, "PostToolUseFailure": post}})

    out = _link(capsys, rules)

    data = json.loads(_settings(home).read_text())
    assert "PreToolUse" not in data["hooks"]
    assert _faildex_commands(_settings(home), "PostToolUseFailure") == [
        f"{program} hook --agent claude --log /x/l"
    ]
    assert _rows(out, "claude") == []


# Review r2: --adopt replaces the plain link hook (no option of its own, the shape link
# writes) that a plain `faildex link` put beside a hand-written one.


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_link_then_adopt_replaces_the_plain_link_hook(env, capsys, agent):
    home, rules, program, encoded = env
    event_option = "" if agent == "claude" else " --event session-start"
    mine = f"{OLD} hook{event_option} --store /x/s --log /x/l"
    path, event = _place(home, agent, [mine])

    out = _link(capsys, rules)
    (row,) = _rows(out, agent)
    assert "faildex link --adopt takes it over" in row
    out = _link(capsys, rules, "--adopt")

    expected = _managed(agent, program, " --store /x/s --log /x/l").replace("AAAA", encoded)
    assert _faildex_commands(path, event) == [expected]
    assert _rows(out, agent) == []


# Review r2: --check shows each hook as it is on disk, and checks each one's program.


@pytest.mark.parametrize("agent", ["claude", "codex", "cursor"])
def test_check_shows_the_commands_on_disk_and_each_missing_program(env, capsys, agent):
    home, rules, *_ = env
    first = _managed(agent, OLD)
    second = _managed(agent, "/opt/gone/faildex", " --log /x/l")
    _place(home, agent, [first, second])

    out = _link(capsys, rules, "--check")

    rows = [line for line in out.splitlines() if ROWS[agent] in line and "managed" in line]
    assert any(first in r and f"{OLD} does not exist" in r for r in rows)
    assert any(second in r and "/opt/gone/faildex does not exist" in r for r in rows)
    assert "token" not in out


# Review r2: a hook that calls faildex by name runs this faildex when PATH finds it.


@pytest.mark.skipif(os.name == "nt", reason="Windows hooks call faildex by name")
def test_a_hook_by_name_that_path_finds_as_this_faildex_is_not_flagged(env, capsys, monkeypatch):
    home, rules, program, _ = env
    Path(program).chmod(0o755)
    monkeypatch.setenv("PATH", f"{Path(program).parent}{os.pathsep}{os.environ['PATH']}")
    _place(home, "claude", ["faildex hook --agent claude --log /x/l"])
    out = _link(capsys, rules, "--check")
    (row,) = [line for line in out.splitlines() if "settings.json" in line and "managed" in line]
    assert "not this faildex" not in row and "does not exist" not in row


@pytest.mark.skipif(os.name == "nt", reason="Windows hooks call faildex by name")
def test_a_hook_by_name_that_path_finds_elsewhere_is_flagged(env, capsys, monkeypatch, tmp_path):
    home, rules, *_ = env
    other = tmp_path / "elsewhere" / "faildex"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setenv("PATH", f"{other.parent}{os.pathsep}{os.environ['PATH']}")
    _place(home, "claude", ["faildex hook --agent claude --log /x/l"])
    out = _link(capsys, rules, "--check")
    (row,) = [line for line in out.splitlines() if "settings.json" in line and "managed" in line]
    assert "it runs faildex, not this faildex" in row


# Review r2: the READMEs and help say link moves or takes out only its own hooks.

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("where", "old"),
    [
        ("README.md", "took any `faildex hook` out of `PreToolUse`"),
        ("README.md", "It also takes the `faildex hook` entries out of"),
        ("README.ko.md", "`PreToolUse`에 있던 `faildex hook`은 지웠고"),
        ("README.ko.md", "`PreToolUse`에서 `faildex hook` 항목도 빼고"),
        ("help.first.6.where", "took any faildex hook out of PreToolUse"),
        ("help.undo", "that includes the faildex hook entries"),
    ],
)
def test_no_document_says_link_takes_out_every_faildex_hook(where, old):
    from faildex.i18n import CATALOG

    if where.startswith("README"):
        text = (ROOT / where).read_text(encoding="utf-8")
    else:
        text = CATALOG["en"][where] + CATALOG["ko"][where]
    assert old not in text


# Review r2: more on backups.


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_symlink_in_the_newest_backup_slot_is_kept_and_not_counted(env, capsys):
    home, rules, *_ = env
    folder = _settings(home).parent
    _place(home, "claude", [f"{OLD} hook --agent claude"])
    target = folder / "mine.json"
    target.write_text("{}\n")
    newest = folder / f"settings.json.faildex-backup-{10**30}"
    newest.symlink_to(target)
    for n in range(1000, 1004):
        (folder / f"settings.json.faildex-backup-{n}").write_text("{}\n")
    out = _link(capsys, rules, "--check")
    assert any("backups" in r and "settings.json" in r and "(4)" in r for r in out.splitlines())

    _link(capsys, rules)

    assert newest.is_symlink()
    regular = [p for p in folder.glob("settings.json.faildex-backup-*") if not p.is_symlink()]
    assert len(regular) == 5  # the four without a record stay, and the one just made


@pytest.mark.parametrize("how", [[], ["--remove"]])
def test_backups_without_a_record_stay_even_when_nothing_changes(env, capsys, how):
    """Backups an older faildex made (no record of them) are never pruned."""
    home, rules, *_ = env
    _link(capsys, rules)  # installed: a later link has nothing to change
    for agent in ("codex", "cursor"):
        if how:  # nothing for --remove to take out either
            _write(_hooks_file(home, agent), {"hooks": {}})
    folder = _settings(home).parent
    for n in range(1000, 1006):
        (folder / f"settings.json.faildex-backup-{n}").write_text("{}\n")
    _settings(home).write_text(json.dumps({"hooks": {}}) if how else _settings(home).read_text())

    _link(capsys, rules, *how)

    names = sorted(p.name for p in folder.glob("settings.json.faildex-backup-*"))
    old = [f"settings.json.faildex-backup-{n}" for n in range(1000, 1006)]
    assert set(old) <= set(names)


# Review r3: --check judges each hook before a call on its own, as link does.


def test_check_judges_each_pre_tool_hook_as_link_does(env, capsys):
    home, rules, program, _ = env
    ours = _claude_entry(f"{program} hook --agent claude")
    _write(
        _settings(home),
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [dict(ours)]},
                    {"matcher": "Edit", "hooks": [dict(ours)]},
                ],
                "PostToolUseFailure": [{"matcher": "Bash", "hooks": [dict(ours)]}],
            }
        },
    )

    out = _link(capsys, rules, "--check")

    rows = [line for line in out.splitlines() if "settings.json" in line]
    stays = [r for r in rows if "differs from the one under PostToolUseFailure" in r]
    goes = [r for r in rows if "PreToolUse: " in r and "takes this out" in r]
    assert len(stays) == 1 and len(goes) == 1, rows

    _link(capsys, rules)

    pre = json.loads(_settings(home).read_text())["hooks"]["PreToolUse"]
    assert pre == [{"matcher": "Edit", "hooks": [ours]}]


# Review r3: no docstring, help text or document says link takes out any faildex hook
# but its own (spacing and line breaks do not matter).

OLD_WORDINGS = [
    "take every faildex hook out",
    "takes every faildex hook",
    "every faildex hook, by name or by path",
    "removal deletes only faildex hook entries",
    "an earlier version installed there is taken out",
    "from an earlier version is taken out",
    "takes out the faildex ones that earlier versions installed",
    "takes out the ones earlier versions installed",
    "It takes faildex's hooks out of",
    "theirs are taken out",
    "faildex ones from earlier versions are taken out",
    "이전 버전이 넣은",
    "제거 시 faildex 항목만",
]


def _texts() -> dict[str, str]:
    """Every docstring of faildex's modules, every help text, and the documents, each with
    its spacing made single."""
    import ast

    from faildex.i18n import CATALOG

    texts = {}
    for path in sorted((ROOT / "src" / "faildex").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
                doc = ast.get_docstring(node)
                if doc:
                    texts[f"{path.name}:{getattr(node, 'name', '')}"] = doc
    for lang, catalog in CATALOG.items():
        texts |= {f"{lang}:{key}": value for key, value in catalog.items()}
    for name in ("README.md", "README.ko.md", "docs/agent-hooks.md"):
        texts[name] = (ROOT / name).read_text(encoding="utf-8")
    return {where: " ".join(text.split()) for where, text in texts.items()}


def test_no_docstring_or_document_says_link_takes_out_any_faildex_hook():
    stale = [
        (where, old) for where, text in _texts().items() for old in OLD_WORDINGS if old in text
    ]
    assert stale == []
