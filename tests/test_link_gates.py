"""`faildex link` gives Claude Code's user settings the rest of faildex's hook: PostToolBatch
(file-editing errors that come in no PostToolUseFailure) and the Stop gate's
UserPromptSubmit and Stop, so the gates run in every project and outside any.
`--no-gates` leaves the gate hooks out and is remembered; `--gates` brings them back;
`--no-hooks claude` leaves out every one; `--remove` takes them all out. Other tools'
hooks stay.

Every test works in a temporary home; none touches the real one.
"""

import json
import os
from pathlib import Path

import pytest

from faildex.agent_hooks import CLAUDE_TIMEOUTS
from faildex.cli import main
from faildex.gatecli import HOOK_TIMEOUTS
from faildex.link import check, link, unlink

OTHER = {"type": "command", "command": "herdr hook", "timeout": 3}
COMMAND = "faildex hook --agent claude"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _settings(home: Path) -> Path:
    return home / ".claude" / "settings.json"


def _hooks(home: Path) -> dict:
    return json.loads(_settings(home).read_text()).get("hooks", {})


def _ours(home: Path) -> dict[str, list[int]]:
    """Each event's faildex hooks, by their timeout."""
    return {
        event: [
            hook["timeout"]
            for group in groups
            for hook in group["hooks"]
            if hook["command"].endswith("hook --agent claude")
        ]
        for event, groups in _hooks(home).items()
    }


def _record(home: Path) -> dict:
    return json.loads((home / ".faildex-link.json").read_text())


ALL = {"PostToolUseFailure": [5], "PostToolBatch": [5], "UserPromptSubmit": [30], "Stop": [600]}
NO_GATES = {"PostToolUseFailure": [5], "PostToolBatch": [5]}


def test_the_timeouts_are_the_gate_commands_own():
    assert CLAUDE_TIMEOUTS == {"PostToolBatch": 5, **dict(HOOK_TIMEOUTS)}
    assert dict(HOOK_TIMEOUTS) == {"UserPromptSubmit": 30, "Stop": 600}


def test_link_puts_in_every_event_once(home, tmp_path):
    link(tmp_path / "rules.md", home)
    assert _ours(home) == ALL
    for event in ("PostToolBatch", "UserPromptSubmit", "Stop"):
        (group,) = _hooks(home)[event]
        assert set(group) == {"hooks"}  # no matcher on these events
    before = _settings(home).read_bytes()
    link(tmp_path / "rules.md", home)
    assert _settings(home).read_bytes() == before


def test_other_tools_hooks_on_the_same_events_stay(home, tmp_path):
    path = _settings(home)
    path.parent.mkdir()
    original = {"Stop": [{"hooks": [OTHER]}], "UserPromptSubmit": [{"hooks": [OTHER]}]}
    path.write_text(json.dumps({"hooks": original}))
    link(tmp_path / "rules.md", home)
    assert _hooks(home)["Stop"][0] == {"hooks": [OTHER]}
    assert _hooks(home)["UserPromptSubmit"][0] == {"hooks": [OTHER]}
    assert _ours(home) == ALL
    unlink(tmp_path / "rules.md", home)
    assert _hooks(home) == original


def test_no_gates_is_remembered_and_gates_brings_them_back(home, tmp_path):
    rules = tmp_path / "rules.md"
    link(rules, home)
    link(rules, home, gates=False)  # takes out the gate hooks link wrote
    assert _ours(home) == NO_GATES and _record(home)["gates"] is False
    link(rules, home)  # a later plain link keeps the choice
    assert _ours(home) == NO_GATES and _record(home)["gates"] is False
    link(rules, home, gates=True)
    assert _ours(home) == ALL and "gates" not in _record(home)


def test_no_hooks_for_claude_leaves_out_every_one(home, tmp_path):
    rules = tmp_path / "rules.md"
    link(rules, home)
    link(rules, home, hooks_off={"claude"})
    assert _hooks(home) == {} if _settings(home).exists() else True
    assert all(not timeouts for timeouts in _ours(home).values())


def test_a_hand_written_gate_hook_stays_and_gets_no_copy_beside_it(home, tmp_path):
    mine = {"type": "command", "command": "faildex hook --store /s", "timeout": 600}
    path = _settings(home)
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [mine]}]}}))
    steps = link(tmp_path / "rules.md", home)
    assert _hooks(home)["Stop"] == [{"hooks": [mine]}]
    assert any(s.status == "not managed" and s.note.startswith("Stop: ") for s in steps)


def test_a_link_gate_hook_keeps_its_options(home, tmp_path):
    mine = {
        "type": "command",
        "command": "/old/faildex hook --agent claude --store /s",
        "timeout": 600,
    }
    path = _settings(home)
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [mine]}]}}))
    link(tmp_path / "rules.md", home)
    assert _hooks(home)["Stop"] == [{"hooks": [{**mine, "command": f"{COMMAND} --store /s"}]}]


def test_link_check_lists_them(home, tmp_path):
    link(tmp_path / "rules.md", home)
    notes = [s.note for s in check(tmp_path / "rules.md", home) if s.status == "managed"]
    for event in ALL:
        assert any(note.startswith(f"{event}: ") for note in notes), event


def test_the_command_line(home, tmp_path, capsys):
    rules = ["--rules", str(tmp_path / "rules.md")]
    assert main(["link", *rules, "--no-gates"]) == 0
    assert _ours(home) == NO_GATES
    assert main(["link", *rules]) == 0
    assert _ours(home) == NO_GATES
    assert main(["link", *rules, "--gates"]) == 0
    assert _ours(home) == ALL
    capsys.readouterr()
    for wrong in (["--gates", "--no-gates"], ["--remove", "--no-gates"]):
        with pytest.raises(SystemExit) as done:
            main(["link", *rules, *wrong])
        assert done.value.code == 2
    assert main(["link", *rules, "--remove"]) == 0
    assert all(not timeouts for timeouts in _ours(home).values())


# The PostToolBatch hook answers from the store the hook after a failure names (review r1 P1)


def _failure_hook(home: Path, command: str, matcher: str = "Bash") -> None:
    path = _settings(home)
    path.parent.mkdir(exist_ok=True)
    hook = {"type": "command", "command": command, "timeout": 5}
    path.write_text(
        json.dumps({"hooks": {"PostToolUseFailure": [{"matcher": matcher, "hooks": [hook]}]}})
    )


def _batch_command(home: Path) -> str:
    (group,) = _hooks(home)["PostToolBatch"]
    (hook,) = group["hooks"]
    return hook["command"]


def test_the_batch_hook_carries_the_store_and_log_but_not_the_refresh(home, tmp_path):
    _failure_hook(home, "faildex hook --agent claude --store /s --log /l.jsonl --refresh-every 10")
    rules = tmp_path / "rules.md"
    link(rules, home)
    assert _batch_command(home).endswith(" hook --agent claude --store /s --log /l.jsonl")
    before = _settings(home).read_bytes()
    link(rules, home)
    assert _settings(home).read_bytes() == before


def test_a_batch_hook_already_there_follows_the_failure_hook(home, tmp_path):
    rules = tmp_path / "rules.md"
    link(rules, home)
    assert _batch_command(home).endswith(" hook --agent claude")
    data = json.loads(_settings(home).read_text())
    (group,) = data["hooks"]["PostToolUseFailure"]
    group["hooks"][0]["command"] += " --store=/t"
    _settings(home).write_text(json.dumps(data))
    link(rules, home)
    assert _batch_command(home).endswith(" hook --agent claude --store=/t")
    assert len(_hooks(home)["PostToolBatch"]) == 1


def test_a_hand_written_failure_hook_lends_nothing(home, tmp_path):
    _failure_hook(home, "faildex hook --store /s")  # no --agent: not link's
    link(tmp_path / "rules.md", home)
    assert _batch_command(home).endswith(" hook --agent claude")


def test_the_carried_store_gives_the_edit_notice(home, tmp_path, monkeypatch, capsys):
    """End to end: an old install with its own store, `faildex link`, then the PostToolBatch
    hook as written, given an Edit error that the store has from other sessions."""
    import io
    import sys

    from test_tool_failure import EDIT_ERROR, _batch, make_store

    from faildex.agent_hooks import _hook_words

    made = tmp_path / "made"
    made.mkdir()
    store = make_store(made)
    log = tmp_path / "hook.jsonl"
    _failure_hook(
        home, f"faildex hook --agent claude --store {store.as_posix()} --log {log.as_posix()}"
    )
    link(tmp_path / "rules.md", home)
    words = _hook_words(_batch_command(home))
    assert words[words.index("--store") + 1] == store.as_posix()
    capsys.readouterr()  # the ingest's own lines
    monkeypatch.setattr(sys, "stdin", io.StringIO(_batch(("Edit", EDIT_ERROR))))
    assert main(words[1:]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["hookSpecificOutput"]["hookEventName"] == "PostToolBatch"
    (line,) = [json.loads(x) for x in log.read_text().splitlines()]
    assert line["tool"] == "Edit"


def test_a_record_from_before_gates_and_grok_still_works(home, tmp_path):
    """A ~/.faildex-link.json an earlier faildex wrote, with neither `gates` nor `grok`."""
    (home / ".grok").mkdir()
    (home / ".faildex-link.json").write_text(json.dumps({"files": [], "dirs": []}))
    rules = tmp_path / "rules.md"
    rules.write_text("# rules\n")
    steps = link(rules, home)
    assert _ours(home) == ALL  # no `gates` key: the gates are on
    assert any(s.agent == "Grok" and s.status in ("linked", "copied") for s in steps)
    assert "grok" in _record(home) and "gates" not in _record(home)
    unlink(rules, home)
    assert not (home / ".grok" / "rules").exists()


def test_no_gates_keeps_another_tool_s_stop_hook(home, tmp_path):
    path = _settings(home)
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
    rules = tmp_path / "rules.md"
    link(rules, home)
    link(rules, home, gates=False)
    assert _hooks(home)["Stop"] == [{"hooks": [OTHER]}]
    assert _ours(home) == {**NO_GATES, "Stop": []}


def test_remove_with_only_the_gate_hooks_there(home, tmp_path):
    """A settings file holding link's gate hooks and nothing after a failure."""
    rules = tmp_path / "rules.md"
    link(rules, home)
    data = json.loads(_settings(home).read_text())
    for event in ("PostToolUseFailure", "PostToolBatch"):
        data["hooks"].pop(event)
    data["hooks"]["Stop"].insert(0, {"hooks": [OTHER]})
    _settings(home).write_text(json.dumps(data))
    unlink(rules, home)
    assert _hooks(home) == {"Stop": [{"hooks": [OTHER]}]}


def test_paths_are_shortened_only_inside_the_home(tmp_path):
    from faildex.link import Step, render

    home = tmp_path / "foo"
    sibling = tmp_path / "foo-grok" / "rules" / "faildex-rules.md"
    inside = home / ".grok" / "rules" / "faildex-rules.md"
    out = render(
        [
            Step("Grok", "linked", sibling, f"-> {home / 'rules.md'}"),
            Step("Grok", "linked", inside, f"-> {sibling}"),
        ],
        home,
    )
    first, second = out.splitlines()
    assert str(sibling) in first and "~-grok" not in out
    assert f"(-> ~{os.sep}rules.md)" in first
    assert "~" + str(inside)[len(str(home)) :] in second and f"-> {sibling}" in second


def test_the_rules_file_line_shortens_only_inside_the_home(home, tmp_path, capsys):
    """`rules file:` at the end of link goes by the same path boundary (r3 P2-2)."""
    sibling = tmp_path / "home-rules" / "my.md"
    sibling.parent.mkdir()
    assert main(["link", "--rules", str(sibling)]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert str(sibling.resolve()) in last and "~-rules" not in last
    inside = home / "rules" / "my.md"
    inside.parent.mkdir()
    assert main(["link", "--rules", str(inside)]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert f"~{os.sep}rules{os.sep}my.md" in last
