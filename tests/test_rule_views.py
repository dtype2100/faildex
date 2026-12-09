"""Slim always-loaded rules (plan F2): no `Evidence:` lines in the file an agent loads at
every session start, the evidence kept in a record under ~/.faildex with a stable rule
id, and each tool rule only in the copy of the agents whose sessions produced it.

Every input here is synthetic; nothing is read from a real home folder."""

import json
from collections import Counter
from pathlib import Path

from faildex import ruleviews
from faildex.cli import main
from faildex.hook import respond
from faildex.insight import Failure, approve
from faildex.link import link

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
    assert main(["rules", "--slim", "--to", str(rules)]) == 0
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
    assert main(["rules", "--slim", "--to", str(rules)]) == 0
    first = rules.read_bytes()
    record = Path.home() / ".faildex" / "rules-evidence.md"
    kept = record.read_bytes()
    assert main(["rules", "--slim", "--to", str(rules)]) == 0
    assert rules.read_bytes() == first and record.read_bytes() == kept


def test_slim_keeps_hand_written_lines(tmp_path):
    rules = Path.home() / "faildex-rules.md"
    rules.write_text(_legacy() + "\nMy own note.\n", encoding="utf-8")
    assert main(["rules", "--slim", "--to", str(rules)]) == 0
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
    main(["rules", "--slim", "--to", str(rules)])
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
    main(["rules", "--slim", "--to", str(rules)])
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
    ruleviews.slim(rules, home)
    steps = {s.agent: s.status for s in link(rules, home) if s.what == "rules"}
    assert steps["Antigravity"] == "updated"
    view = home / ".faildex" / "rules-antigravity.md"
    assert agents.resolve() == view.resolve()
    assert "`tabs`" in agents.read_text(encoding="utf-8")
    again = {s.agent: s.status for s in link(rules, home) if s.what == "rules"}
    assert again["Antigravity"] == "already"


def test_approved_lists_rules_recorded_for_other_agents_with_their_ids(tmp_path, capsys):
    rules = _rules(Path.home())
    main(["rules", "--slim", "--to", str(rules)])
    capsys.readouterr()
    assert main(["rules", "--approved", "--to", str(rules)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("4 rules in")
    assert f"id {ruleviews.rule_id(AG_TOOL[2:].rstrip())}" in out
