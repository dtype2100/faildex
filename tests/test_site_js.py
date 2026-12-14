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
    # The input goes on stdin: a long list would pass Windows' command-line limit.
    code = (
        "import * as g from " + json.dumps((SITE / "graph.js").as_uri()) + ";\n"
        'import { readFileSync } from "node:fs";\n'
        'const input = JSON.parse(readFileSync(0, "utf8"));\n' + script
    )
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code], input=json.dumps(payload),
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=60,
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
    # review S4 (Codex, agy)
    "git -C project status",
    "sudo --user root git status",
    "sudo -u root -- git status",
    'FOO="a b" git status',
    "FOO='a b' BAR=$(pwd) git status",
    "env -u HOME git status",
    "env -C /tmp git status",
    "stdbuf -o 0 git status",
    "stdbuf -oL git status",
    "nice -n 5 git status",
    "timeout -s KILL 5 git status",
    "export A=1 && git status",
    "ls |& grep x",
    "(cd x && git status)",
    "{ git status; }",
    "git status # look first",
    "echo hi && git status",
    "echo hi",
    "true",
    "npm run build",
    "uv run pytest -q",
    "python -m pytest -x",
    "python3 app.py",
    "git status | tee log.txt",
    "rg foo | wc -l",
    "cat <<EOF\nx\nEOF\ngit status",
    "git commit -m 'fix: a; b && c'",
    'echo "a && b" ; git push',
    "/usr/bin/git status",
    "git.exe status",
    "README.md",
    "if true; then git status; fi",
    # review 2 (Codex P2-3): Windows paths and function definitions
    r"C:\Tools\git.exe status",
    r"C:\Tools\git.exe -C D:\repo status",
    r'"C:\Program Files\Git\bin\git.exe" status',
    r"cd C:\work && git status",
    r"type C:\x\y.txt | findstr foo",
    "f() {\n  git status\n}",
    "f() { git status; }",
    "function f {\n git status\n}",
    "f()\n{\n git status\n}",
    "f() {\n git status\n}\nf",
    "function f\n{\n git status\n}",
    "if true; then\n  f()\n  {\n git status\n  }\nfi",
]


def test_the_notice_demo_reads_a_line_as_the_cli_does():
    """A16 and review S4: the page reads a line as normalize.command_templates does."""
    shown = _node(
        "console.log(JSON.stringify(input.map((l) => g.lineTemplates(l))));", LINES
    )
    for line, js in zip(LINES, shown):
        assert js == command_templates(line), line


# Lines the hero and Step 3 show, and lines that run several programs (the hook then names
# no next step), on top of LINES.
MORE_LINES = [
    "rg 'fetch('",
    "rg 'fetch(' src",
    "rg foo || true",
    "git status || git init",
    "rg x; echo done",
    "ls | xargs rg y",
    "rg 'a(' && git status",
]


def test_the_notice_demo_gives_the_hook_s_notice_for_a_line(public_copy):
    """Review S4: not only the templates, the notice itself. For each line the page shows
    the notice of the first command of the line with a recurring failure, as the hook
    words it (from a session not in the store); a line with none gets none. Core review r1
    (agy #8): the context the agent receives too (the rule sentence between the hook's
    header and OBSERVED), word for word, and both for a line that runs several programs,
    where the hook names no next step (normalize.is_compound)."""
    from types import SimpleNamespace

    from faildex.hook import _post_warning
    from faildex.insight import failures
    from faildex.normalize import is_compound

    site = SITE
    if not shutil.which("node") or not (site / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (site / "data.json").is_file():
        pytest.skip("run `make site` first")
    lines = LINES + MORE_LINES
    db = open_store(public_copy)
    try:
        def said(command, compound=False):
            out = {}
            for sig, item in failures(db, command).items():
                record = SimpleNamespace(command=command, failure=(sig, item.kind), compound=compound,
                                         session_id="demo", session_key="claude-code:demo")
                found = _post_warning(db, record, 2)
                if found:
                    out[sig] = found
            return out

        expected = {}
        for line in lines:
            looked = command_templates(line)
            speaking = next((c for c in looked if said(c)), looked[0] if looked else None)
            expected[line] = {
                "template": speaking,
                "notices": said(speaking, is_compound(line)) if speaking else {},
            }
    finally:
        db.close()
    out = subprocess.run(["node", str(site / "check.mjs"), "--lines", *lines],
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=300)
    shown = json.loads(out.stdout)["lines"]
    timeout = "command timed out after <n> milliseconds"
    for line in lines:
        got = shown[line]
        assert got["template"] == expected[line]["template"], line
        assert got["compound"] == is_compound(line), line
        notices = {n["known_failure"]: (n["context"], n["notice"]) for n in got["notices"]}
        assert notices == expected[line]["notices"], line
        # The one exception, explicit (core review r2 #2): Codex's own timeout text is worded
        # as the hook words it (compared above), but the page shows silence for it, since in
        # Claude Code a command that runs out of time is stopped with exit 143 and the hook
        # says nothing for a call stopped from outside (hook.STOPPED).
        for n in got["notices"]:
            assert n["shown"] is (n["known_failure"] != timeout), line
    assert any(n["known_failure"] == timeout for v in shown.values() for n in v["notices"])
    assert sum(1 for v in expected.values() if v["notices"]) >= 10
    assert sum(1 for line in lines if expected[line]["notices"] and is_compound(line)) >= 3
    regex = next(n for n in shown["rg 'fetch('"]["notices"] if n["known_failure"] == "rg: regex parse error:")
    assert regex["notice"].endswith(
        "in 8 earlier sessions; a later, changed call worked, so fix the cause before running it again."
    )
    assert regex["rule"].endswith(
        "(seen in 8 sessions, 12 calls): fix the cause, then run it again; a later, changed call "
        "of the same command worked (8 of 10 recoveries)."
    )


def test_the_page_shows_the_rule_approving_the_failure_writes(public_copy, tmp_path):
    """Core review r1: the page's rules block shows the rg regex rule as `faildex rules
    --approve` writes it into a rules file."""
    from faildex.insight import approve, proposals

    if not shutil.which("node") or not (SITE / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (SITE / "data.json").is_file():
        pytest.skip("run `make site` first")
    sig = "rg: regex parse error:"
    db = open_store(public_copy)
    try:
        items = proposals(db)
        number = next(i for i, item in enumerate(items, 1) if item.key == sig)
        written = approve(items, [number], tmp_path / "rules.md")
    finally:
        db.close()
    out = subprocess.run(["node", str(SITE / "check.mjs"), "rg"], capture_output=True, text=True, encoding="utf-8",
                         check=True, timeout=300)
    shown = next(n for n in json.loads(out.stdout)["notices"]["rg"] if n["known_failure"] == sig)
    assert written == [shown["rule"]]
    text = (tmp_path / "rules.md").read_text(encoding="utf-8")
    # intent-v3 F2: the rules file holds the rule's line only; its evidence goes to the
    # record (rules-evidence.md), which no agent loads.
    assert f"\n- {shown['rule']}\n" in text
    assert "Evidence:" not in text


def test_the_page_lists_each_way_out_with_its_real_number_of_calls(public_copy):
    """Core review r1 #1 (P0): the page merged a same-command success two calls later into
    "next call" (rg regex showed 8 for 7 + 1). Each way out keeps its real number of calls,
    and the rows are the CLI's own recoveries (insight._RECOVERIES)."""
    from collections import Counter

    from faildex.insight import _ALL, _RECOVERIES

    if not shutil.which("node") or not (SITE / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (SITE / "data.json").is_file():
        pytest.skip("run `make site` first")
    keys = ["rg: regex parse error:", "command timed out after <n> milliseconds",
            "rg: <path>: the filename, directory name, or volume label syntax is incorrect. (os error <"]
    db = open_store(public_copy)
    try:
        rows = list(db.execute(_ALL + _RECOVERIES, {}))
    finally:
        db.close()
    out = subprocess.run(["node", str(SITE / "check.mjs"), "--paths", *keys], capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=300)
    shown = json.loads(out.stdout)["paths"]
    for key in keys:
        cli = Counter(
            (r["command"], r["hops"], None if r["hops"] == 1 else (r["step"] or r["tool"]))
            for r in rows if r["sig"] == key
        )
        page = Counter({(p["command"], p["calls_until_it_worked"], p["first_step_after_failure"]): p["times"]
                        for p in shown[key]})
        assert page == Counter(dict(cli.most_common(10))), key
    regex = {(p["calls_until_it_worked"], p["first_step_after_failure"]): p["times"]
             for p in shown["rg: regex parse error:"]}
    assert regex == {(1, None): 7, (2, "rg"): 1, (4, "Get-Content"): 1, (4, "Get-ChildItem"): 1}


def test_check_mjs_reads_the_cli_s_command_counts(public_copy):
    """Review S4: site/check.mjs also reports export-web's failure_commands."""
    if not shutil.which("node") or not (SITE / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (SITE / "data.json").is_file():
        pytest.skip("run `make site` first")
    db = open_store(public_copy)
    try:
        data = export(db)
    finally:
        db.close()
    out = subprocess.run(["node", str(SITE / "check.mjs")], capture_output=True, text=True, encoding="utf-8",
                         check=True, timeout=300)
    assert json.loads(out.stdout)["failure_commands"] == data["failure_commands"]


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


def test_the_page_reads_every_command_line_the_tests_hold_as_the_cli_does():
    """Review 2 (Codex P2-3): beyond the lines above, every command-like string in the
    test suite (the normalize tests' corner cases: Windows paths, function definitions,
    PowerShell scripts and here-strings, ANSI-C strings, arithmetic over lines) gives the
    same templates in the page as normalize.command_templates, and (core review r1) the
    same answer to whether the line runs several programs as normalize.is_compound."""
    import ast

    from faildex.normalize import is_compound

    lines = set()
    for path in Path(__file__).parent.glob("test_*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
                commandlike = any(w in text for w in (" ", "|", "&&", ";", "\n"))
                prose = text.startswith(("When", "-", "#", "{", "["))
                if 0 < len(text) < 300 and commandlike and not prose:
                    lines.add(text)
    lines = sorted(lines)
    assert len(lines) > 1000
    shown = _node("console.log(JSON.stringify(input.map((l) => g.lineTemplates(l))));", lines)
    wrong = [(line, js, command_templates(line)) for line, js in zip(lines, shown)
             if js != command_templates(line)]
    assert wrong == [], wrong[:10]
    compound = _node("console.log(JSON.stringify(input.map((l) => g.isCompound(l))));", lines)
    wrong = [(line, js) for line, js in zip(lines, compound) if js != is_compound(line)]
    assert wrong == [], wrong[:10]
    assert sum(compound) >= 100


def test_the_query_console_says_when_it_shows_only_the_first_rows():
    """R11-02: a query with 1,000 rows showed 200 in the table and said only "1000 rows"."""
    cut = _node(
        "console.log(JSON.stringify([input.big, input.small].map((rows) => {"
        " const s = g.shownRows(rows); return [s.rows.length, s.rows[s.rows.length - 1], s.cut]; })));",
        {"big": list(range(1, 1001)), "small": list(range(1, 11))},
    )
    assert cut == [[200, 200, 800], [10, 10, 0]]


def test_the_page_asks_the_server_for_data_json_on_every_load():
    """R11-03: after `make site` rewrote data.json, a reload still showed the old numbers:
    the browser reused its copy without asking the server. `no-cache` makes it ask first
    (a 304 when nothing changed)."""
    html = (SITE / "index.html").read_text(encoding="utf-8")
    assert 'fetch("./data.json", { cache: "no-cache" })' in html
