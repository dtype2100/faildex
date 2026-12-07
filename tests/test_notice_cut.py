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


@pytest.mark.parametrize(
    ("key", "shown"),
    [
        (CUT_KEY, SHOWN),
        ("a short key that was never cut", "a short key that was never cut"),
        ("x" * (MAX_SIG - 9) + " open <pa", "x" * (MAX_SIG - 9) + " open…"),  # a mask cut in half
        ("x" * (MAX_SIG - 5) + " end ", "x" * (MAX_SIG - 5) + " end…"),  # cut at a space
        ("y" * MAX_SIG, "y" * MAX_SIG + "…"),  # one word: kept whole
    ],
    ids=["mid-word", "short", "mid-mask", "at-a-space", "one-word"],
)
def test_a_cut_key_is_shown_to_its_last_whole_word(key, shown):
    assert shown_sig(key) == shown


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


@pytest.mark.parametrize(("lang", "words"), [("en", "fails with"), ("ko", "")])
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
