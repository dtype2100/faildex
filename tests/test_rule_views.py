"""Slim always-loaded rules (plan F2): no `Evidence:` lines in the file an agent loads at
every session start, the evidence kept in a record under ~/.faildex with a stable rule
id, and each tool rule only in the copy of the agents whose sessions produced it.

Every input here is synthetic; nothing is read from a real home folder."""

import json
from collections import Counter
from pathlib import Path

import relate

from faildex import ruleviews
from faildex.cli import main
from faildex.hook import respond
from faildex.insight import Failure, approve
from faildex.link import link, unlink
from faildex.schema import CallRecord, ingest

HEADER = "# Rules learned from recurring failures (faildex)\n\n"
CLAUDE_LOG = "/h/.claude/projects/p/a.jsonl"
AG_LOG = "/h/.gemini/antigravity-cli/brain/b/transcript_full.jsonl"
CODEX_LOG = "/h/.codex/sessions/c.jsonl"

GLOB = (
    "- When `zsh` fails with `no matches found: <glob>` (seen in 3 sessions, 4 calls): "
    "quote the glob.\n"
)
AG_TOOL = (
    "- When `tabs` fails with `invalid arguments for tabs: action: unknown variant <s>` "
    "(seen in 2 sessions, 2 calls): use a listed action.\n"
)
CLAUDE_TOOL = (
    "- When `Edit` fails with `old_string not found` (seen in 2 sessions, 2 calls): "
    "read the file first.\n"
)
CODEX_TOOL = (
    "- When `apply_patch` fails with `patch rejected` (seen in 2 sessions, 2 calls): "
    "read the file first.\n"
)


def _legacy() -> str:
    return (
        HEADER
        + GLOB
        + f"  Evidence: {AG_LOG}:1, {CLAUDE_LOG}:2\n"
        + AG_TOOL
        + f"  Evidence: {AG_LOG}:3, {AG_LOG}:4\n"
        + "  Fix: send `action` as one of list, new.\n"
        + CLAUDE_TOOL
        + f"  Evidence: {CLAUDE_LOG}:5\n"
        + "  Fix: Read before Edit.\n"
        + CODEX_TOOL
        + f"  Evidence: {CODEX_LOG}:6\n"
    )


def _rules(home: Path) -> Path:
    path = home / "faildex-rules.md"
    path.write_text(_legacy(), encoding="utf-8")
    return path


GIT_PUSH = (
    "- When `git push` fails with `rejected: non-fast-forward` (seen in 2 sessions, 2 calls): "
    "pull first.\n"
)
PYTEST = (
    "- When `pytest` fails with `ModuleNotFoundError: No module named 'demo'` "
    "(seen in 2 sessions, 2 calls): install the package first.\n"
)


def _failed(agent, session, tool, sig, command=None) -> CallRecord:
    return CallRecord(
        agent, session, 0, tool, False, "2026-01-01T00:00:00Z", command=command, error_sig=sig
    )


def _store(tmp_path: Path) -> Path:
    """A store with the failures of the rules above: each tool rule's failure in calls
    that ran no command, in its own agent's sessions; the shell rules' in shell commands."""
    store = tmp_path / "store"
    db = relate.connect(str(store))
    ingest(
        db,
        [
            _failed("antigravity", "a1", "tabs", "invalid arguments for tabs: action: unknown variant <s>"),
            _failed("claude-code", "c1", "Edit", "old_string not found"),
            _failed("codex", "x1", "apply_patch", "patch rejected"),
            _failed("claude-code", "c2", "Bash", "rejected: non-fast-forward", "git push"),
            _failed(
                "codex", "x2", "shell_command", "ModuleNotFoundError: No module named 'demo'", "pytest"
            ),
        ],
    )
    db.commit()
    db.flush()
    db.close()
    return store


def _slim(rules: Path, store: Path) -> int:
    return main(["rules", "--slim", "--to", str(rules), "--store", str(store)])


# The record and the ids


def test_rule_id_is_stable_and_short():
    sentence = GLOB[2:].rstrip("\n")
    assert ruleviews.rule_id(sentence) == ruleviews.rule_id(sentence)
    assert len(ruleviews.rule_id(sentence)) == 8
    assert ruleviews.rule_id(sentence) != ruleviews.rule_id(AG_TOOL[2:].rstrip("\n"))


def test_a_record_entry_reads_back_as_written():
    entry = ruleviews.Entry(
        "When `tabs` fails with `x` (seen in 2 sessions, 2 calls): y",
        ("antigravity",),
        [f"{AG_LOG}:3"],
        ["  Fix: z\n"],
    )
    (back,) = ruleviews.parse_record(HEADER + entry.block())
    assert back == entry and back.id == entry.id
    assert entry.reaches("antigravity") and not entry.reaches("claude-code")
    assert "Evidence" not in entry.rule_text() and "Fix: z" in entry.rule_text()


def test_the_default_rules_file_keeps_its_record_in_the_faildex_home(tmp_path):
    home = tmp_path
    default = home / "faildex-rules.md"
    assert ruleviews.record_path(default, home) == home / ".faildex" / "rules-evidence.md"
    other = ruleviews.record_path(tmp_path / "x" / "rules.md", home)
    assert other.parent == home / ".faildex" and other.name.startswith("rules-evidence-")


# faildex rules --slim


def test_slim_moves_evidence_out_and_keeps_only_claude_rules(tmp_path, capsys):
    home = Path.home()
    rules = _rules(home)
    before = rules.stat().st_size
    assert _slim(rules, _store(tmp_path)) == 0
    out = capsys.readouterr().out
    text = rules.read_text(encoding="utf-8")
    assert "Evidence" not in text
    # The shell rule reaches every agent, Claude Code's own tool rule stays with its Fix.
    assert text == HEADER + GLOB + CLAUDE_TOOL + "  Fix: Read before Edit.\n"
    assert rules.stat().st_size < before
    record = (home / ".faildex" / "rules-evidence.md").read_text(encoding="utf-8")
    entries = ruleviews.parse_record(record)
    assert [e.agents for e in entries] == [
        ("all",),
        ("antigravity",),
        ("claude-code",),
        ("codex",),
    ]
    assert entries[1].evidence == [f"{AG_LOG}:3", f"{AG_LOG}:4"]
    assert entries[1].body == ["  Fix: send `action` as one of list, new.\n"]
    assert str(before) in out and "rules-evidence.md" in out
    # Antigravity's copy: the shell rule and its own tool rule, no evidence.
    view = (home / ".faildex" / "rules-antigravity.md").read_text(encoding="utf-8")
    assert view == HEADER + GLOB + AG_TOOL + "  Fix: send `action` as one of list, new.\n"


def test_slim_twice_changes_nothing(tmp_path, capsys):
    rules = _rules(Path.home())
    store = _store(tmp_path)
    assert _slim(rules, store) == 0
    first = rules.read_bytes()
    record = Path.home() / ".faildex" / "rules-evidence.md"
    kept = record.read_bytes()
    assert _slim(rules, store) == 0
    assert rules.read_bytes() == first and record.read_bytes() == kept


def test_slim_keeps_hand_written_lines(tmp_path):
    rules = Path.home() / "faildex-rules.md"
    rules.write_text(_legacy() + "\nMy own note.\n", encoding="utf-8")
    assert _slim(rules, _store(tmp_path)) == 0
    assert rules.read_text(encoding="utf-8").endswith("\nMy own note.\n")


def test_slim_needs_to(capsys):
    try:
        main(["rules", "--slim"])
    except SystemExit as stop:
        assert stop.code == 2


# faildex rules --evidence ID


def test_evidence_of_one_rule_by_its_id(tmp_path, capsys):
    rules = _rules(Path.home())
    main(["rules", "--slim", "--to", str(rules)])
    capsys.readouterr()
    rule = AG_TOOL[2:].rstrip("\n")
    assert main(["rules", "--evidence", ruleviews.rule_id(rule), "--to", str(rules)]) == 0
    out = capsys.readouterr().out
    assert rule in out and f"{AG_LOG}:3" in out and "antigravity" in out
    assert main(["rules", "--evidence", "0000ffff", "--to", str(rules)]) == 1


def test_evidence_without_to_reads_the_default_record(tmp_path, capsys):
    rules = _rules(Path.home())
    main(["rules", "--slim", "--to", str(rules)])
    capsys.readouterr()
    rule = GLOB[2:].rstrip("\n")
    assert main(["rules", "--evidence", ruleviews.rule_id(rule)]) == 0
    assert f"{CLAUDE_LOG}:2" in capsys.readouterr().out


# Session start of Codex and Cursor


def test_codex_gets_shell_and_its_own_tool_rules_only(tmp_path, public_copy):
    rules = _rules(Path.home())
    _slim(rules, _store(tmp_path))
    out = json.loads(respond("{}", public_copy, agent="codex", event="session-start", rules=rules))
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "no matches found" in context and "apply_patch" in context
    assert "`tabs`" not in context and "`Edit`" not in context
    assert "Evidence" not in context


# Approving rules


def _tool_failure(tool: str, sig: str, agent: str, log: str) -> Failure:
    return Failure(
        sig,
        "text",
        calls=2,
        sessions={"s1", "s2"},
        agents={agent},
        tools=Counter({tool: 2}),
        evidence=[f"{log}:1", f"{log}:2"],
    )


def test_approve_writes_no_evidence_and_keeps_tool_rules_with_their_agent(tmp_path):
    rules = Path.home() / "faildex-rules.md"
    items = [
        _tool_failure("tabs", "invalid arguments for tabs: x", "antigravity", AG_LOG),
        _tool_failure("Edit", "old_string not found", "claude-code", CLAUDE_LOG),
    ]
    added = approve(items, [1, 2], rules)
    assert len(added) == 2
    text = rules.read_text(encoding="utf-8")
    assert "Evidence" not in text and "`Edit`" in text and "`tabs`" not in text
    entries = ruleviews.parse_record(
        (Path.home() / ".faildex" / "rules-evidence.md").read_text(encoding="utf-8")
    )
    assert [(e.agents, e.evidence) for e in entries] == [
        (("antigravity",), [f"{AG_LOG}:1", f"{AG_LOG}:2"]),
        (("claude-code",), [f"{CLAUDE_LOG}:1", f"{CLAUDE_LOG}:2"]),
    ]
    view = (Path.home() / ".faildex" / "rules-antigravity.md").read_text(encoding="utf-8")
    assert "`tabs`" in view and "`Edit`" not in view
    # Approved once: neither is written again, though one is not in the Claude file.
    assert approve(items, [1, 2], rules) == []


def test_a_new_rule_is_appended_after_the_slimmed_ones(tmp_path):
    rules = _rules(Path.home())
    _slim(rules, _store(tmp_path))
    before = rules.read_bytes()
    approve([_tool_failure("Edit", "file too large", "claude-code", CLAUDE_LOG)], [1], rules)
    after = rules.read_bytes()
    assert after.startswith(before) and b"file too large" in after[len(before) :]


# Antigravity's plugin


def test_link_points_antigravity_at_its_own_copy(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    rules = home / "faildex-rules.md"
    rules.write_text(_legacy(), encoding="utf-8")
    agents = home / ".gemini/config/plugins/faildex-rules/rules/AGENTS.md"
    # An earlier link made the plugin's rules a link to the rules file itself.
    agents.parent.mkdir(parents=True)
    (agents.parent.parent / "plugin.json").write_text('{"name": "faildex-rules"}\n')
    agents.symlink_to(rules)
    ruleviews.slim(rules, home, ruleviews.tool_keys_of(_store(tmp_path)))
    steps = {s.agent: s.status for s in link(rules, home) if s.what == "rules"}
    assert steps["Antigravity"] == "updated"
    view = home / ".faildex" / "rules-antigravity.md"
    assert agents.resolve() == view.resolve()
    assert "`tabs`" in agents.read_text(encoding="utf-8")
    again = {s.agent: s.status for s in link(rules, home) if s.what == "rules"}
    assert again["Antigravity"] == "already"


def test_approved_lists_rules_recorded_for_other_agents_with_their_ids(tmp_path, capsys):
    rules = _rules(Path.home())
    _slim(rules, _store(tmp_path))
    capsys.readouterr()
    assert main(["rules", "--approved", "--to", str(rules)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("4 rules in")
    assert f"id {ruleviews.rule_id(AG_TOOL[2:].rstrip())}" in out


# Who a slimmed rule reaches: only a failure the store has from tools alone is narrowed


def test_slim_gives_every_shell_command_rule_to_all_agents(tmp_path, capsys):
    rules = Path.home() / "faildex-rules.md"
    rules.write_text(
        HEADER
        + GIT_PUSH
        + f"  Evidence: {CLAUDE_LOG}:1, {CLAUDE_LOG}:2\n"
        + PYTEST
        + f"  Evidence: {CODEX_LOG}:1\n",
        encoding="utf-8",
    )
    assert _slim(rules, _store(tmp_path)) == 0
    entries = ruleviews.read_record(rules)
    assert [e.agents for e in entries] == [("all",), ("all",)]
    # Neither leaves the Claude Code file, and Antigravity's copy has both.
    text = rules.read_text(encoding="utf-8")
    assert "`git push`" in text and "`pytest`" in text and "Evidence" not in text
    view = (Path.home() / ".faildex" / "rules-antigravity.md").read_text(encoding="utf-8")
    assert "`git push`" in view and "`pytest`" in view


def test_slim_without_a_readable_store_keeps_every_rule_for_every_agent(tmp_path, capsys):
    rules = _rules(Path.home())
    assert _slim(rules, tmp_path / "no-store") == 0
    out = capsys.readouterr().out
    assert {e.agents for e in ruleviews.read_record(rules)} == {("all",)}
    text = rules.read_text(encoding="utf-8")
    assert "Evidence" not in text and "`tabs`" in text and "`apply_patch`" in text
    assert "no-store" in out  # says why nothing was narrowed


def test_legacy_entries_narrow_only_keys_the_store_has_from_tools_alone():
    text = (
        HEADER
        + GIT_PUSH
        + f"  Evidence: {CLAUDE_LOG}:1\n"
        + AG_TOOL
        + f"  Evidence: {AG_LOG}:3\n"
    )
    assert [e.agents for e in ruleviews.legacy_entries(text)] == [("all",), ("all",)]
    tools = {"invalid arguments for tabs: action: unknown variant <s>": {"antigravity"}}
    assert [e.agents for e in ruleviews.legacy_entries(text, tools)] == [
        ("all",),
        ("antigravity",),
    ]


def test_tool_keys_leave_out_failures_of_shell_calls(tmp_path):
    keys = ruleviews.tool_keys_of(_store(tmp_path))
    assert keys == {
        "invalid arguments for tabs: action: unknown variant <s>": {"antigravity"},
        "old_string not found": {"claude-code"},
        "patch rejected": {"codex"},
    }


def test_a_shell_call_with_no_command_is_a_shell_rule_on_approve():
    item = Failure(
        "syntax error near unexpected token",
        "text",
        calls=2,
        sessions={"s1", "s2"},
        agents={"claude-code"},
        tools=Counter({"Bash": 2}),
        evidence=[f"{CLAUDE_LOG}:1"],
    )
    assert item.entry().agents == ("all",)


# A rule recorded for some agents reaches more once another agent's failure is approved


def test_approving_a_held_tool_rule_for_a_new_agent_widens_it(tmp_path):
    rules = Path.home() / "faildex-rules.md"
    rules.write_text(HEADER, encoding="utf-8")
    sig = "invalid arguments for navigate: pageid: unknown field <s>"
    ag = _tool_failure("navigate", sig, "antigravity", AG_LOG)
    assert len(approve([ag], [1], rules)) == 1
    assert "`navigate`" not in rules.read_text(encoding="utf-8")
    before = rules.read_bytes()
    claude = _tool_failure("navigate", sig, "claude-code", CLAUDE_LOG)
    assert len(approve([claude], [1], rules)) == 1
    after = rules.read_bytes()
    assert after.startswith(before) and b"`navigate`" in after[len(before) :]
    (entry,) = ruleviews.read_record(rules)
    assert entry.agents == ("antigravity", "claude-code")
    assert f"{CLAUDE_LOG}:1" in entry.evidence and f"{AG_LOG}:1" in entry.evidence
    # Once wide enough, approving again changes nothing.
    assert approve([claude], [1], rules) == []
    assert rules.read_bytes() == after


# The other agents' copies keep their prefix when a line is written by hand


def test_a_hand_written_line_goes_after_the_rules_already_in_a_copy(tmp_path):
    rules = _rules(Path.home())
    _slim(rules, _store(tmp_path))
    view = Path.home() / ".faildex" / "rules-antigravity.md"
    before = view.read_bytes()
    with rules.open("a", encoding="utf-8") as out:
        out.write("- My own rule, written by hand.\n")
    ruleviews.refresh_views(rules)
    after = view.read_bytes()
    assert after.startswith(before) and after[len(before) :] == b"- My own rule, written by hand.\n"


def test_a_copy_keeps_the_order_of_the_rules_file():
    entries = [
        ruleviews.Entry("A", ("all",)),
        ruleviews.Entry("F", ("antigravity",)),
        ruleviews.Entry("B", ("all",)),
    ]
    text = HEADER + "- A\n" + "- H by hand\n" + "- B\n"
    assert ruleviews.view("antigravity", text, entries) == (
        HEADER + "- A\n" + "- H by hand\n" + "- F\n" + "- B\n"
    )


# faildex rules: --evidence ID only shows


def test_evidence_id_does_not_go_with_writing_options(tmp_path, capsys):
    rules = str(Path.home() / "faildex-rules.md")
    for extra in (["--approve", "1"], ["--auto"], ["--approved"], ["--slim"]):
        try:
            main(["rules", "--evidence", "abc", "--to", rules, *extra])
        except SystemExit as stop:
            assert stop.code == 2, extra
        else:
            raise AssertionError(f"--evidence ID with {extra} was not refused")
        assert "--evidence" in capsys.readouterr().err


# When the record cannot be written after the rules file was


def test_the_error_says_the_rules_file_was_written_when_the_record_was_not(
    tmp_path, capsys, monkeypatch
):
    rules = Path.home() / "faildex-rules.md"

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ruleviews, "record", broken)
    item = _tool_failure("Edit", "old_string not found", "claude-code", CLAUDE_LOG)
    try:
        approve([item], [1], rules)
    except ruleviews.RecordFailed as err:
        assert err.written == 1 and "disk full" in str(err.reason)
    else:
        raise AssertionError("no RecordFailed")
    assert "`Edit`" in rules.read_text(encoding="utf-8")


# faildex link takes over an earlier link's symlink, and records it as its own


def test_link_records_the_antigravity_link_it_took_over(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    rules = home / "faildex-rules.md"
    rules.write_text(_legacy(), encoding="utf-8")
    agents = home / ".gemini/config/plugins/faildex-rules/rules/AGENTS.md"
    agents.parent.mkdir(parents=True)
    (agents.parent.parent / "plugin.json").write_text('{"name": "faildex-rules"}\n')
    agents.symlink_to(rules)
    ruleviews.slim(rules, home, ruleviews.tool_keys_of(_store(tmp_path)))
    link(rules, home)
    owned = json.loads((home / ".faildex-link.json").read_text(encoding="utf-8"))
    assert ".gemini/config/plugins/faildex-rules/rules/AGENTS.md" in owned["files"]
    steps = unlink(rules, home, dry_run=True)
    assert not [s for s in steps if s.where == agents and "left alone" in s.note]
    assert any(s.status == "would remove" for s in steps if s.agent == "Antigravity")


def test_the_record_failed_message_says_what_was_written(tmp_path):
    from faildex.cli import _record_failed

    rules = Path.home() / "faildex-rules.md"
    message = _record_failed(rules, ruleviews.RecordFailed(2, OSError("disk full")))
    assert "2 rule line(s) went to" in message and "rules-evidence.md" in message
    assert "disk full" in message and "nothing written" not in message
