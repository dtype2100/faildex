"""QA1 A16-A18: the browser demo reads command lines, shows query values and counts a
failure's commands the way the CLI does. The page's logic lives in site/graph.js and runs
under Node here."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from faildex.cli import main
from faildex.export import export
from faildex.normalize import command_templates
from faildex.store import open_store

SITE = Path(__file__).resolve().parents[1] / "site"


def _node(script: str, payload) -> object:
    if not shutil.which("node"):
        pytest.skip("needs Node")
    code = (
        "import * as g from " + json.dumps((SITE / "graph.js").as_uri()) + ";\n"
        "const input = JSON.parse(process.argv[1]);\n" + script
    )
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code, json.dumps(payload)],
        capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(out.stdout)


LINES = [
    "git status",
    "git status --short",
    "cd x && git status",
    "FOO=1 git status",
    "sudo git status",
    "env A=1 git status --short",
    "time git status",
    "nohup rg foo",
    "ls | grep x && git status",
    "git status; npm test",
    "git status 2>&1 | head",
    "cd web",
    "Get-ChildItem -Recurse",
    "git diff\ngit status",
]


def test_the_notice_demo_reads_a_line_as_the_cli_does(public_copy):
    """A16: the page looked up only the first word ('cd', 'sudo', 'FOO=1')."""
    db = open_store(public_copy)
    try:
        known = sorted(r["t"] for r in db.execute("MATCH (k:Command) RETURN k.template AS t"))
    finally:
        db.close()
    shown = _node(
        "console.log(JSON.stringify(input.lines.map((l) => g.lineTemplates(l, input.known))));",
        {"lines": LINES, "known": known},
    )
    for line, js in zip(LINES, shown):
        expected = [t for t in command_templates(line) if t in known]
        assert [t for t in js if t in known] == expected, line
    assert shown[LINES.index("cd x && git status")][0] == "git status"


def test_query_values_that_are_objects_are_shown_as_json():
    """A17: nodes, paths and maps showed as [object Object]."""
    node = {"id": 3, "labels": ["Session"], "properties": {"agent": "codex"}}
    shown = _node(
        "console.log(JSON.stringify(input.map(g.cellText)));",
        [node, [node, node], {"a": 1}, [1, 2, 3], "text", 5, None],
    )
    assert all("[object Object]" not in s for s in shown)
    assert "Session" in shown[0] and "codex" in shown[0]
    assert shown[2] == '{"a":1}' and shown[3] == "1, 2, 3"
    assert shown[4:] == ["text", "5", ""]


def test_the_page_counts_a_failure_s_commands_as_the_cli_does(public_copy, capsys):
    """A18: the page said 'Get-ChildItem (+5 more)' where the CLI says '+4 more commands':
    it counted the unparsed shell block too. export-web now carries the CLI's count."""
    db = open_store(public_copy)
    try:
        data = export(db)
    finally:
        db.close()
    timed_out = "command timed out after <n> milliseconds"
    assert data["failure_commands"][timed_out] == 5
    assert main(["rules", "--store", str(public_copy), "--top", "1"]) == 0
    assert "+4 more commands" in capsys.readouterr().out
    label = _node(
        "console.log(JSON.stringify(g.commandLabel(input.list, input.count, (n) => `+${n} more`)));",
        {
            "list": [{"label": name} for name in
                     ["Get-ChildItem", "rg", "Unparsed shell block", "Get-Content", "New-Item",
                      "Inline script"]],
            "count": data["failure_commands"][timed_out],
        },
    )
    assert label == "Get-ChildItem (+4 more)"
