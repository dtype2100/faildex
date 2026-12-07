"""A failure key is cut at `normalize.MAX_SIG` characters, wherever that falls, and the cut
key stays as it is: the store, the index, the graph and the rules files are matched on it.
What people read (the notice after a failure, `faildex check`, the `--auto` list) ends such
a key at a word boundary with "…" instead of in the middle of a word (`expected o`).

Every store here is made from invented transcripts in a temporary folder.
"""

import json
from pathlib import Path

import pytest
from autolog import bash, claude, tool

from faildex.cli import main
from faildex.hook import respond
from faildex.insight import shown_sig
from faildex.normalize import MAX_SIG, error_signature

MCP_TOOL = "mcp__pages__act"
MCP_ERROR = (
    "Error executing tool act: invalid arguments for act: action: unknown field `action`, "
    "expected one of `page`, `kind`, `ref`"
)
CUT_KEY = "error executing tool act: invalid arguments for act: action: unknown field <s>, expected o"
SHOWN = "error executing tool act: invalid arguments for act: action: unknown field <s>, expected…"
TEST_COMMAND = "make test"
TEST_ERROR = (
    "error: the test runner could not reach the fixture service because its socket closed "
    "before the handshake finished"
)


def test_the_key_is_cut_as_before():
    """Index and graph compatibility: the key itself does not change."""
    assert error_signature(MCP_ERROR) == CUT_KEY
    assert len(CUT_KEY) == MAX_SIG


EMOJI = ("😀" * 10 + " ") * 8 + "ab"  # 90 code points, outside the BMP
# (name, key, shown): every key but the short one is MAX_SIG long, as a cut key is.
CASES = [
    ("mid-word", CUT_KEY, SHOWN),
    ("short", "z" * 80 + " abcdefgh", "z" * 80 + " abcdefgh"),  # 89: never cut, as it is
    ("mid-mask", "x" * 81 + " open <pa", "x" * 81 + " open…"),
    ("at-a-space", "x" * 85 + " end ", "x" * 85 + " end…"),
    ("punctuation-before", "x" * 78 + " a, b; cdefg", "x" * 78 + " a, b…"),
    ("korean", "오류: " + "가" * 86, "오류…"),
    ("emoji", EMOJI, ("😀" * 10 + " ") * 7 + "😀" * 10 + "…"),
    # No word boundary to end at: shown as it is, the cut word not made whole, nothing added.
    ("one-word", "y" * MAX_SIG, "y" * MAX_SIG),
    ("one-word-mask", "x" * 87 + "<pa", "x" * 87 + "<pa"),
    ("korean-one-word", "가" * MAX_SIG, "가" * MAX_SIG),
    ("only-punctuation-before", ".: " + "a" * 87, ".: " + "a" * 87),
    ("only-a-bracket-before", "[ " + "a" * 88, "[ " + "a" * 88),
    ("spaces", " " * MAX_SIG, " " * MAX_SIG),
]


@pytest.mark.parametrize(("name", "key", "shown"), CASES, ids=[c[0] for c in CASES])
def test_a_cut_key_is_shown_to_its_last_whole_word(name, key, shown):
    assert len(key) == (MAX_SIG - 1 if name == "short" else MAX_SIG)
    assert shown_sig(key) == shown


@pytest.mark.parametrize(("name", "key", "shown"), CASES, ids=[c[0] for c in CASES])
def test_what_is_shown_is_never_longer_than_the_key_nor_brings_the_cut_word_back(
    name, key, shown
):
    out = shown_sig(key)
    assert len(out) <= len(key) <= MAX_SIG
    if out != key:
        head = out[:-1]
        assert out.endswith("…") and key.startswith(head) and key[len(head)] in " .,;:(["


def test_the_site_shows_a_cut_key_as_python_does():
    """site/graph.js `shownSig`, run by Node, against `shown_sig` on every case."""
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("needs Node")
    graph = (Path(__file__).resolve().parents[1] / "site" / "graph.js").as_uri()
    code = (
        f"import {{ shownSig }} from {json.dumps(graph)};\n"
        'import { readFileSync } from "node:fs";\n'
        'const keys = JSON.parse(readFileSync(0, "utf8"));\n'
        "process.stdout.write(JSON.stringify(keys.map(shownSig)));\n"
    )
    keys = [key for _, key, _ in CASES]
    out = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        input=json.dumps(keys),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    assert json.loads(out.stdout) == [shown_sig(key) for key in keys]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    """The MCP error, and `make test`'s long error, in sessions a, b and c."""
    base = tmp_path_factory.mktemp("cut")
    logs = base / "logs"
    for name in ("a", "b", "c"):
        claude(
            logs / f"{name}.jsonl",
            f"sess-{name}",
            [tool(MCP_TOOL, MCP_ERROR, action="click"), bash(TEST_COMMAND, TEST_ERROR)],
        )
    out = base / "store"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(base))
        mp.setenv("USERPROFILE", str(base))
        mp.setenv("XDG_CACHE_HOME", str(base / "cache"))
        assert main(["ingest", "--claude", str(logs), "--store", str(out)]) == 0
    return out


def _notice(store: Path) -> dict:
    payload = {
        "session_id": "sess-me",
        "hook_event_name": "PostToolUseFailure",
        "tool_name": MCP_TOOL,
        "tool_input": {"action": "click"},
        "tool_use_id": "toolu_now",
        "error": MCP_ERROR,
        "is_interrupt": False,
    }
    return json.loads(respond(json.dumps(payload), store))


def test_the_notice_ends_at_a_whole_word(store):
    data = _notice(store)
    assert f"failed with `{SHOWN}` in 3 earlier sessions" in data["systemMessage"]
    assert "expected o`" not in data["systemMessage"]


def test_the_agent_s_rule_and_a_rules_file_keep_the_key(store, tmp_path, capsys):
    """The rule text is the rules file's, which is read back by its key: it keeps it."""
    context = _notice(store)["hookSpecificOutput"]["additionalContext"]
    assert f"fails with `{CUT_KEY}`" in context
    rules = tmp_path / "rules.md"
    assert main(["rules", "--store", str(store), "--approve", "1", "2", "--to", str(rules)]) == 0
    written = rules.read_text(encoding="utf-8")
    assert f"fails with `{CUT_KEY}`" in written and "…" not in written
    # Approving again finds them there by their keys: nothing is added twice.
    main(["rules", "--store", str(store), "--approve", "1", "2", "--to", str(rules)])
    assert "already has a rule there" in capsys.readouterr().out
    assert rules.read_text(encoding="utf-8") == written


@pytest.mark.parametrize(("lang", "words"), [("en", "fails with"), ("ko", "오류로 실패할 때")])
def test_check_shows_a_cut_key_to_its_last_whole_word(store, capsys, lang, words):
    key = error_signature(TEST_ERROR)
    assert len(key) == MAX_SIG and not key.endswith(" ")
    assert main(["--lang", lang, "check", TEST_COMMAND, "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert f"`{shown_sig(key)}`" in out and f"`{key}`" not in out
    assert shown_sig(key).endswith("…") and words in out


def test_the_site_s_notice_cuts_at_the_same_length():
    """site/graph.js gives the hook's notice word for word (test_docs checks it on the
    public store): its limit is the key's."""
    graph = (Path(__file__).resolve().parents[1] / "site" / "graph.js").read_text(encoding="utf-8")
    assert f"export const MAX_SIG = {MAX_SIG};" in graph


def test_a_console_that_cannot_write_the_ellipsis_gets_three_dots(store, monkeypatch):
    """`faildex check` on an ASCII console (LANG=C): "..." for "…", never a crash."""
    import io
    import sys

    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="ascii", errors="strict")
    monkeypatch.setattr(sys, "stdout", console)
    assert main(["check", TEST_COMMAND, "--store", str(store)]) == 0
    console.flush()
    out = raw.getvalue().decode("ascii")
    assert f"`{shown_sig(error_signature(TEST_ERROR))[:-1]}...`" in out


def test_the_mcp_server_s_rule_keeps_the_key(store):
    """MCP answers carry the rule as rules files keep it: the key, not the shown text."""
    from faildex import mcp_server

    key = error_signature(TEST_ERROR)
    (found,) = mcp_server.preflight(store, TEST_COMMAND)["known_failures"]
    assert f"fails with `{key}`" in found["rule"] and "…" not in found["rule"]
    assert f"fails with `{key}`" in mcp_server.evidence(store, key)["rule"]
    rules = [item["rule"] for item in mcp_server.recurring(store)]
    assert any(f"fails with `{CUT_KEY}`" in rule for rule in rules)
    assert not any("…" in rule for rule in rules)


# `faildex rules --auto`: a tool argument error whose list of names is cut in the key ------

FIELD_NAMES = ["page", "kind", "ref", "frame", "timeout", "modifiers"]


def _field_error(names: list[str]) -> str:
    listed = ", ".join(f"`{name}`" for name in names)
    return f"invalid arguments for act: action: unknown field `action`, expected one of {listed}"


def _auto_store(base: Path, lists: list[list[str]]) -> Path:
    logs = base / "logs"
    for n, names in enumerate(lists):
        for name in ("a", "b", "c"):
            claude(
                logs / f"{name}{n}.jsonl",
                f"sess-{name}{n}",
                [tool("mcp__pages__act", _field_error(names), action="click")],
                day=f"2026-11-2{n}",
            )
    out = base / "store"
    assert main(["ingest", "--claude", str(logs), "--store", str(out)]) == 0
    return out


def test_the_auto_list_shows_a_cut_key_and_approves_the_key(tmp_path, capsys):
    import re

    key = error_signature(_field_error(FIELD_NAMES))
    assert len(key) == MAX_SIG and shown_sig(key) != key
    store = _auto_store(tmp_path, [FIELD_NAMES])
    rules = tmp_path / "rules.md"
    capsys.readouterr()
    assert main(["rules", "--auto", "--store", str(store), "--to", str(rules)]) == 0
    out = capsys.readouterr().out
    assert f"fails with `{shown_sig(key)}`" in out and f"`{key}`" not in out
    list_id = re.search(r"\(list ([0-9a-f]{8})\)", out).group(1)
    argv = ["rules", "--auto", "--approve", "--expect", list_id, "--store", str(store)]
    assert main([*argv, "--to", str(rules)]) == 0
    written = rules.read_text(encoding="utf-8")
    assert f"fails with `{key}`" in written and "…" not in written


def test_a_conflict_on_a_cut_key_is_shown_to_its_last_whole_word(tmp_path, capsys):
    """Two lists of names that the cut makes one key: a conflict, told as people read it."""
    longer = [*FIELD_NAMES, "button"]
    key = error_signature(_field_error(FIELD_NAMES))
    assert error_signature(_field_error(longer)) == key
    store = _auto_store(tmp_path, [FIELD_NAMES, longer])
    capsys.readouterr()
    main(["rules", "--auto", "--store", str(store), "--to", str(tmp_path / "rules.md")])
    out = capsys.readouterr().out
    conflicts = next(line for line in out.splitlines() if "`" + shown_sig(key) + "`" in line)
    assert f"`{key}`" not in out and "conflict" in conflicts.lower()

