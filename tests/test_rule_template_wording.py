"""A21: a failure faildex has an exact fix for (an automatic rule's template) is never also
described as having no fix ('no recovery on record yet; stop and check before retrying'),
in any place that words it: the rules list, the automatic preview, the file --approve
writes, faildex check, and the MCP tools. A failure without such a fix keeps its wording."""

import os

import pytest
from autolog import FIELD, GLOB, bash, claude, tool

from faildex.cli import main

NONE_EN = "no recovery on record yet; stop and check before retrying"
NONE_ACTION = "stop and check before retrying; no recovery on record yet"
FIX = "the error listed the accepted fields: fields, kind, page, ref"
NPM = 'npm error Missing script: "test"'


@pytest.fixture
def store(tmp_path, capsys):
    logs = tmp_path / "logs"
    for n in range(3):
        claude(logs / f"s{n}.jsonl", f"s{n}", [
            tool("mcp__browser__act", FIELD, action="click"),
            bash("ls *.py", GLOB),
            bash("npm test", NPM),
        ], day="2026-11-30")
    store = tmp_path / "store"
    assert main(["ingest", "--claude", str(logs), "--store", str(store)]) == 0
    capsys.readouterr()
    return store


def _out(capsys, *argv):
    assert main(list(argv)) == 0
    return " ".join(capsys.readouterr().out.split())


def test_the_rules_list_gives_the_template_fix_as_the_action(store, capsys):
    out = _out(capsys, "rules", "--store", str(store))
    block = out.split("mcp__browser__act", 1)[1].split("evidence", 1)[0]
    assert FIX in block and NONE_ACTION not in block
    npm = out.split("npm test", 1)[1].split("evidence", 1)[0]
    assert NONE_ACTION in npm  # no template: as before


def test_the_rules_list_in_korean_too(store, capsys):
    out = _out(capsys, "--lang", "ko", "rules", "--store", str(store))
    block = out.split("mcp__browser__act", 1)[1].split("근거", 1)[0]
    assert "accepted fields" in block or "fields, kind, page, ref" in block
    assert "아직 복구 기록이 없습니다" not in block


def test_the_automatic_preview_and_the_written_file_say_the_fix_only(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    preview = _out(capsys, "rules", "--auto", "--store", str(store), "--to", str(to))
    assert FIX in preview and NONE_EN not in preview
    assert main(["rules", "--auto", "--approve", "--store", str(store), "--to", str(to)]) == 0
    text = to.read_text(encoding="utf-8")
    assert FIX in text and NONE_EN not in text


def test_approving_by_number_writes_the_fix_and_keeps_plain_rules_plain(store, tmp_path, capsys):
    listing = _out(capsys, "rules", "--store", str(store))
    numbers = {name: listing.split(name)[0].rsplit(". `", 1)[0].split()[-1]
               for name in ("mcp__browser__act", "npm test")}
    to = tmp_path / "rules.md"
    argv = ["rules", "--store", str(store), "--approve", numbers["mcp__browser__act"],
            numbers["npm test"], "--to", str(to)]
    assert main(argv) == 0
    lines = [line for line in to.read_text(encoding="utf-8").splitlines() if line.startswith("- When")]
    act = next(line for line in lines if "unknown field" in line)
    npm = next(line for line in lines if "missing script" in line)
    assert FIX in act and NONE_EN not in act
    assert NONE_EN in npm


def test_mcp_tools_word_the_rule_with_the_template_fix(store):
    from faildex import mcp_server

    rules = {r["failure"]: r["rule"] for r in mcp_server.recurring(store, 10)}
    act = next(rule for sig, rule in rules.items() if "unknown field" in sig)
    npm = next(rule for sig, rule in rules.items() if "missing script" in sig)
    assert FIX in act and NONE_EN not in act
    assert NONE_EN in npm
    seen = mcp_server.evidence(store, next(sig for sig in rules if "unknown field" in sig))
    assert FIX in seen["rule"] and NONE_EN not in seen["rule"]


def test_check_keeps_its_wording_for_shell_failures(store, capsys):
    glob = _out(capsys, "check", "ls *.py", "--store", str(store))
    assert "quote the glob" in glob and NONE_EN not in glob
    npm = _out(capsys, "check", "npm test", "--store", str(store))
    assert NONE_EN in npm


def test_without_hints_the_wording_is_as_before(store, capsys):
    (store.parent / f"{store.name}-hints.json").unlink()
    out = _out(capsys, "rules", "--store", str(store))
    block = out.split("mcp__browser__act", 1)[1].split("evidence", 1)[0]
    assert NONE_ACTION in block  # no template known: nothing claims one


def test_attaching_to_no_failure_reads_nothing(store, monkeypatch):
    """Review 1 of PR #63 (agy P2): a check of a command with no known failure does not
    read the hints and every row of the store for nothing."""
    from faildex import autorule
    from faildex.insight import attach_templates

    monkeypatch.setattr(autorule, "template_units", lambda db, found: 1 / 0)
    attach_templates(None, store, [], ("fp", {"calls": {}}))



# --- review 2 of PR #63 (Codex P1): never a template from another generation of the store --


def _swap_in_between(store, tmp_path, monkeypatch, module):
    """Make an ingest replace the store and its hints after the store was opened and its
    failures read, before templates are attached: the hints are then of another generation."""
    logs = tmp_path / "more"
    claude(logs / "x.jsonl", "x", [bash("git status", "fatal: not a git repository")], day="2026-12-01")
    real = module.proposals

    def proposals_then_ingest(db, *args, **kwargs):
        found = real(db, *args, **kwargs)
        if os.name == "nt":
            # Windows does not let an ingest swap a store that is open ("in use"): only
            # the fingerprint read again can tell, so it is made to see another one.
            from faildex import index

            monkeypatch.setattr(index, "fingerprint", lambda path: "another generation")
        else:
            assert main(["ingest", "--claude", str(logs), "--store", str(store)]) == 0
        return found

    monkeypatch.setattr(module, "proposals", proposals_then_ingest)


def test_the_rules_list_attaches_no_template_across_a_swap(store, tmp_path, capsys, monkeypatch):
    from faildex import insight

    _swap_in_between(store, tmp_path, monkeypatch, insight)
    out = _out(capsys, "rules", "--store", str(store))
    block = out.split("mcp__browser__act", 1)[1].split("evidence", 1)[0]
    assert FIX not in block and NONE_ACTION in block


def test_mcp_recurring_attaches_no_template_across_a_swap(store, tmp_path, monkeypatch):
    from faildex import mcp_server

    _swap_in_between(store, tmp_path, monkeypatch, mcp_server)
    rules = {r["failure"]: r["rule"] for r in mcp_server.recurring(store, 10)}
    act = next(rule for sig, rule in rules.items() if "unknown field" in sig)
    assert FIX not in act and NONE_EN in act


def test_attaching_reads_nothing_when_every_failure_has_a_recovery(store, monkeypatch):
    """agy review 2 of PR #63 (P2-2): a template words only a failure with no recovery on
    record, so failures that all have one need neither the hints' units nor the rows."""
    from collections import Counter

    from faildex import autorule
    from faildex.insight import Failure, attach_templates

    item = Failure(sig="x failed", kind="text", fixes=Counter({"y": 2}), recovered=2)
    monkeypatch.setattr(autorule, "template_units", lambda db, found: 1 / 0)
    attach_templates(None, store, [item], ("fp", {"calls": {}}))
    assert item.template is None

