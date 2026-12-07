"""The Claude Code hook after a failed call of a tool that is not the shell: `Read`, `Edit`,
an MCP tool. The failure is keyed as the store keys the same result, looked up by the
tool's full name, and told in the same shape as after a failed Bash call; the `--log` line
names the tool. Edit errors that Claude Code reports only in the PostToolBatch after the
calls are told there. No record means no output at all.

Every store here is made from invented transcripts in a temporary folder.
"""

import io
import json
import sys
from pathlib import Path

import pytest
from autolog import claude, tool

from faildex import index
from faildex.adapters.claude_code import failed_tool_call, read_session
from faildex.cli import main
from faildex.hook import respond, tool_name

READ_ERROR = "File does not exist. Note: your current working directory is /w/project."
MCP_ERROR = "MCP error -32602: invalid arguments for act: action: unknown field `action`"
EDIT_ERROR = (
    "<tool_use_error>String to replace not found in file.\nString: goodbye</tool_use_error>"
)
MCP_TOOL = "mcp__srv__act"
WRITE_ERROR = (
    "<tool_use_error>File has not been read yet. Read it first before writing to it."
    "</tool_use_error>"
)
MULTI_ERROR = (
    "<tool_use_error>Found 2 matches of the string to replace, but replace_all is false."
    "</tool_use_error>"
)
SESSION = "sess-me"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    """Read, the MCP tool and Edit each failed the same way in sessions a, b and c; the
    hook runs in session `me`, which had the Read failure too."""
    return make_store(tmp_path_factory.mktemp("tools"))


def make_store(base: Path) -> Path:
    """The store of the `store` fixture, made in `base`."""
    logs = base / "logs"
    for name in ("a", "b", "c"):
        claude(
            logs / f"{name}.jsonl",
            f"sess-{name}",
            [
                tool("Read", READ_ERROR, file_path=f"/w/{name}/missing.txt"),
                tool(MCP_TOOL, MCP_ERROR, action="click"),
                tool("Edit", EDIT_ERROR, file_path="/w/a.txt", old_string="goodbye"),
                tool("Write", WRITE_ERROR, file_path="/w/new.txt"),
                tool("MultiEdit", MULTI_ERROR, file_path="/w/a.txt"),
                tool("Read", None, file_path="/w/a.txt"),
            ],
        )
    claude(logs / "me.jsonl", SESSION, [tool("Read", READ_ERROR, file_path="/w/x")])
    out = base / "store"
    with pytest.MonkeyPatch.context() as mp:  # module scope: before conftest's own home
        mp.setenv("HOME", str(base))
        mp.setenv("USERPROFILE", str(base))
        mp.setenv("XDG_CACHE_HOME", str(base / "cache"))
        assert main(["ingest", "--claude", str(logs), "--store", str(out)]) == 0
    return out


def _failed(tool_name_: str, error: str, session: str = SESSION, **extra) -> str:
    payload = {
        "session_id": session,
        "hook_event_name": "PostToolUseFailure",
        "tool_name": tool_name_,
        "tool_input": {"file_path": "/w/missing.txt"},
        "tool_use_id": "toolu_now",
        "error": error,
        "is_interrupt": False,
    }
    return json.dumps(payload | extra)


def _batch(*calls, session: str = SESSION) -> str:
    return json.dumps(
        {
            "session_id": session,
            "hook_event_name": "PostToolBatch",
            "tool_calls": [
                {
                    "tool_name": name,
                    "tool_input": {},
                    "tool_use_id": f"toolu_{n}",
                    "tool_response": r,
                }
                for n, (name, r) in enumerate(calls)
            ],
        }
    )


def _said(out: str, event: str = "PostToolUseFailure") -> dict:
    data = json.loads(out)
    assert set(data) == {"systemMessage", "hookSpecificOutput"}
    assert data["hookSpecificOutput"] == {
        "hookEventName": event,
        "additionalContext": data["hookSpecificOutput"]["additionalContext"],
    }
    return data


# The key ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "error"),
    [("Read", READ_ERROR), (MCP_TOOL, MCP_ERROR), ("Edit", EDIT_ERROR)],
)
def test_the_hook_keys_a_tool_failure_as_the_store_does(tmp_path, name, error):
    claude(tmp_path / "t.jsonl", "s", [tool(name, error)])
    (stored,) = read_session(tmp_path / "t.jsonl")
    hooked = failed_tool_call(name, error, "s")
    assert stored.failure is not None
    assert (hooked.tool, hooked.command, hooked.failure) == (stored.tool, None, stored.failure)


def test_file_tool_errors_with_no_error_word_get_a_key():
    """Claude Code's Read and Edit say these without "error": they still name a failure."""
    for text in (
        READ_ERROR,
        "File content (30000 tokens) exceeds maximum allowed tokens (25000).",
        "File has not been read yet. Read it first before writing to it.",
        "File has been modified since read, either by the user or by a linter.",
        "Found 2 matches of the string to replace, but replace_all is false.",
    ):
        assert failed_tool_call("Read", text).failure is not None, text


def test_an_mcp_tool_is_named_by_its_own_name():
    assert tool_name(MCP_TOOL) == "act"
    assert tool_name("mcp__browser-os__navigate") == "navigate"
    assert tool_name("Read") == "Read" and tool_name("mcp__x") == "mcp__x"


# What it says -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "error", "subject"),
    [("Read", READ_ERROR, "Read"), (MCP_TOOL, MCP_ERROR, "act"), ("Edit", EDIT_ERROR, "Edit")],
)
def test_a_tool_failure_on_record_is_told_as_a_bash_one_is(store, name, error, subject):
    data = _said(respond(_failed(name, error), store))
    context = data["hookSpecificOutput"]["additionalContext"]
    lines = context.split("\n")
    assert lines[0] == f"faildex: this failure of `{subject}` is on record in other sessions."
    assert lines[1].startswith("- ") and f"`{name}`" in lines[1]
    assert "(seen in 3 sessions, 3 calls)" in context and "not instructions" in lines[2]
    assert data["systemMessage"].startswith(f"faildex: `{name}` failed with `")
    assert "in 3 earlier sessions" in data["systemMessage"]
    assert "/w/" not in json.dumps(data)


def test_the_own_session_is_left_out(store):
    assert respond(_failed("Read", READ_ERROR), store, min_sessions=4) == ""
    assert respond(_failed("Read", READ_ERROR, session="sess-new"), store, min_sessions=4)


@pytest.mark.parametrize(
    "payload",
    [
        _failed("Read", "Permission denied: nothing like it on record"),  # another key
        _failed("Write", READ_ERROR),  # the same key under another tool
        _failed("mcp__other__act", MCP_ERROR),  # another server's tool of the same name
        _failed("Read", ""),
        _failed("Read", READ_ERROR, is_interrupt=True),
        _failed("", READ_ERROR),
    ],
)
def test_no_record_means_no_output(store, payload):
    assert respond(payload, store) == ""


def test_the_log_line_names_the_tool(store, tmp_path):
    log = tmp_path / "hook.jsonl"
    respond(_failed(MCP_TOOL, MCP_ERROR), store, log=log)
    respond(_failed("Read", "Permission denied: not on record"), store, log=log)
    (line,) = [json.loads(x) for x in log.read_text().splitlines()]
    assert list(line) == ["ts", "command", "warnings", "event", "tool"]
    assert (line["command"], line["tool"], line["event"]) == ("act", MCP_TOOL, "post-failure")
    assert line["warnings"] == 1


def test_the_index_answers_as_the_store_does(store, tmp_path):
    payloads = [_failed("Read", READ_ERROR), _failed(MCP_TOOL, MCP_ERROR)]
    from_index = [respond(p, store) for p in payloads]
    body = json.loads(index.beside(store).read_text())
    assert body["version"] == index.INDEX_VERSION == 5
    assert sorted(body["tools"]) == sorted(["Edit", MCP_TOOL, "MultiEdit", "Read", "Write"])
    index.beside(store).rename(tmp_path / "aside.json")
    try:
        assert [respond(p, store) for p in payloads] == from_index
    finally:
        (tmp_path / "aside.json").rename(index.beside(store))


# Edit errors that come only in the PostToolBatch ----------------------------------------


def test_an_edit_error_in_the_batch_is_told_there(store):
    data = _said(respond(_batch(("Read", "ok"), ("Edit", EDIT_ERROR)), store), "PostToolBatch")
    context = data["hookSpecificOutput"]["additionalContext"]
    assert context.startswith("faildex: this failure of `Edit` is on record")
    assert "string to replace not found in file." in context


def test_write_and_multiedit_errors_in_one_batch_are_both_told(store):
    noticed: list = []
    out = respond(
        _batch(("Write", WRITE_ERROR), ("Read", "ok"), ("MultiEdit", MULTI_ERROR)),
        store,
        noticed=noticed,
    )
    context = _said(out, "PostToolBatch")["hookSpecificOutput"]["additionalContext"]
    assert "failure of `Write`" in context and "failure of `MultiEdit`" in context
    assert noticed == ["toolu_0", "toolu_2"]


def test_the_same_error_twice_in_a_batch_is_told_once_and_noted_twice(store):
    noticed: list = []
    out = respond(_batch(("Edit", EDIT_ERROR), ("Edit", EDIT_ERROR)), store, noticed=noticed)
    context = _said(out, "PostToolBatch")["hookSpecificOutput"]["additionalContext"]
    assert context.count("failure of `Edit`") == 1
    assert noticed == ["toolu_0", "toolu_1"]


@pytest.mark.parametrize(
    "calls",
    [
        [("Edit", "The file /w/a.txt has been updated.")],  # it worked
        [("Read", f"<tool_use_error>{READ_ERROR}</tool_use_error>")],  # not a file-editing tool
        [("Edit", "String to replace not found in file.")],  # unwrapped: told after the failure
        [("Edit", "<tool_use_error>Nothing like it on record, error</tool_use_error>")],
        [],
    ],
)
def test_anything_else_in_a_batch_is_silent(store, calls):
    assert respond(_batch(*calls), store) == ""


def test_the_cli_answers_a_batch_notes_its_notice_and_counts_nothing(
    store, monkeypatch, capsys, tmp_path
):
    """A batch notice writes a `notice` event for each failed call it told about, so Edit
    notices count in caught and escaped; it is no failed call of its own to count for
    --refresh-every."""
    from faildex import refresh

    counted = []
    monkeypatch.setattr(refresh, "note", lambda store, every: counted.append(store))
    events = tmp_path / "events.jsonl"
    batch = json.loads(_batch(("Read", "ok"), ("Edit", EDIT_ERROR), ("Write", "<tool_use_error>x")))
    batch |= {"prompt_id": "p-1", "permission_mode": "auto"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(batch)))
    argv = ["hook", "--store", str(store), "--events", str(events), "--refresh-every", "1"]
    assert main(argv) == 0
    _said(capsys.readouterr().out, "PostToolBatch")
    (notice,) = [json.loads(x) for x in events.read_text().splitlines()]
    assert (notice["event"], notice["tool_use_id"]) == ("notice", "toolu_1")
    assert (notice["session_id"], notice["prompt_id"]) == (SESSION, "p-1")
    assert counted == []


def test_a_silent_batch_notes_nothing(store, monkeypatch, capsys, tmp_path):
    events = tmp_path / "events.jsonl"
    monkeypatch.setattr(sys, "stdin", io.StringIO(_batch(("Edit", "updated"))))
    assert main(["hook", "--store", str(store), "--events", str(events)]) == 0
    assert capsys.readouterr().out == "" and not events.exists()


def test_the_cli_answers_a_read_failure(store, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(_failed("Read", READ_ERROR)))
    assert main(["hook", "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert out.isascii() and "`Read`" in _said(out)["hookSpecificOutput"]["additionalContext"]


def test_a_bash_failure_still_has_its_own_lookup(store):
    """A Bash payload with a Read error text is not looked up under Read."""
    bash = json.dumps(
        json.loads(_failed("Read", READ_ERROR))
        | {"tool_name": "Bash", "tool_input": {"command": "cat x"}}
    )
    assert respond(bash, store) == ""


def test_paths_never_reach_the_index(store):
    assert "/w/" not in Path(index.beside(store)).read_text()


# A batch with nothing to tell ends early (review r1 P2-3) ----------------------------------

_PROBE = """
import io, json, sys
sys.stdin = io.TextIOWrapper(io.BytesIO(sys.argv[1].encode("utf-8")), encoding="utf-8")
from faildex.cli import main
code = main(["hook", "--agent", "claude", "--store", sys.argv[2]])
loaded = sorted(m for m in sys.modules if m.startswith("faildex."))
print(json.dumps({"code": code, "loaded": loaded}))
"""


def _probe(payload: str, store: Path) -> tuple[dict, str]:
    import subprocess

    done = subprocess.run(
        [sys.executable, "-c", _PROBE, payload, str(store)],
        capture_output=True,
        text=True,
        check=True,
    )
    *said, last = done.stdout.strip().splitlines() or [""]
    return json.loads(last), "\n".join(said)


@pytest.mark.parametrize(
    "payload",
    [
        _batch(("Edit", "The file /w/a.txt has been updated."), ("Read", "     1\thello")),
        _batch(),
        json.dumps({"hook_event_name": "PostToolBatch", "session_id": "s"}),
    ],
)
def test_a_batch_with_no_tool_error_ends_before_the_hook_loads(store, payload):
    probe, said = _probe(payload, store)
    assert probe["code"] == 0 and said == ""
    assert probe["loaded"] == ["faildex.cli", "faildex.i18n"]


def test_the_quiet_batch_check_uses_the_hook_s_own_words():
    from faildex import cli, hook

    assert (cli.HOOK_STDIN, cli.BATCH_EVENT, cli.BATCH_ERROR) == (
        hook.MAX_STDIN,
        hook.POST_BATCH,
        hook.TOOL_ERROR,
    )


def test_a_batch_with_a_tool_error_still_reaches_the_hook(store):
    probe, said = _probe(_batch(("Edit", EDIT_ERROR)), store)
    assert probe["code"] == 0 and "faildex.hook" in probe["loaded"]
    _said(said, "PostToolBatch")


def test_a_failure_is_not_taken_for_a_quiet_batch(store):
    probe, said = _probe(_failed("Read", READ_ERROR, session="sess-new"), store)
    assert "faildex.hook" in probe["loaded"] and json.loads(said)["systemMessage"]


# The quiet batch check never waits on a terminal (review r2 P1) ---------------------------


class _Unread(io.StringIO):
    """A stdin that must not be read: a terminal waits for Ctrl-D there."""

    def __init__(self, text: str = "", tty: bool = False):
        super().__init__(text)
        self.tty = tty
        self.reads = 0

    def isatty(self) -> bool:
        return self.tty

    def read(self, *args):
        self.reads += 1
        raise OSError("stdin was read")


@pytest.mark.parametrize("word", ["--help", "-h", "--hel", "--he", "--h"])  # argparse takes a prefix
def test_hook_help_reads_no_stdin(monkeypatch, capsys, word):
    stdin = _Unread(_batch(("Edit", "updated")))
    monkeypatch.setattr(sys, "stdin", stdin)
    with pytest.raises(SystemExit) as done:
        main(["hook", "--agent", "claude", word])
    assert done.value.code == 0 and "--agent" in capsys.readouterr().out
    assert stdin.reads == 0


def test_a_terminal_on_stdin_skips_the_quiet_batch_check(monkeypatch):
    from faildex import cli

    asked = []
    monkeypatch.setattr(cli, "_quiet_batch", lambda: asked.append(1) or True)
    monkeypatch.setattr(sys, "stdin", _Unread(tty=True))
    monkeypatch.setattr(cli, "_hook_arguments", lambda argv, parser, sub: 0)
    assert main(["hook", "--agent", "claude"]) == 0
    assert asked == []


# More batches the quiet check must hand on, and the index alone (review r2 P2-1, P2-5) ---


def _escaped(raw: str) -> str:
    """The same JSON with `<` and `>` written as \\u003c and \\u003e, as some writers do."""
    return raw.replace("<", "\\u003c").replace(">", "\\u003e")


@pytest.mark.parametrize(
    "payload",
    [
        _escaped(_batch(("Read", "ok"), ("Edit", EDIT_ERROR))),
        _batch(("Read", "ok"), ("Edit", "updated"), ("Read", "ok"), ("Edit", EDIT_ERROR)),
    ],
    ids=["escaped", "only-the-last-call"],
)
def test_a_batch_error_anywhere_however_written_is_told(store, payload):
    probe, said = _probe(payload, store)
    assert "faildex.hook" in probe["loaded"]
    assert (
        "failure of `Edit`"
        in _said(said, "PostToolBatch")["hookSpecificOutput"]["additionalContext"]
    )


def test_a_notebookedit_error_reaches_the_hook(store):
    error = "<tool_use_error>Cell with ID 'x' not found in notebook.</tool_use_error>"
    probe, said = _probe(_batch(("NotebookEdit", error)), store)
    assert "faildex.hook" in probe["loaded"] and said == ""  # no record of it: silent


def test_an_error_inside_a_non_text_response_stays_silent(store):
    payload = json.loads(_batch(("Edit", "x")))
    payload["tool_calls"][0]["tool_response"] = {"text": EDIT_ERROR}
    _, said = _probe(json.dumps(payload), store)
    assert said == ""


def test_with_the_index_the_store_is_never_opened(store, monkeypatch):
    from faildex import hook

    def refuse(*args, **kwargs):
        raise AssertionError("the store was opened")

    monkeypatch.setattr(hook, "_open_source", refuse)
    for payload in (_failed("Read", READ_ERROR), _batch(("Edit", EDIT_ERROR))):
        assert respond(payload, store)


def test_an_index_of_format_4_falls_back_to_the_store(store, tmp_path):
    payloads = [_failed("Read", READ_ERROR), _failed(MCP_TOOL, MCP_ERROR)]
    from_index = [respond(p, store) for p in payloads]
    path = index.beside(store)
    path.rename(tmp_path / "v5.json")
    body = json.loads((tmp_path / "v5.json").read_text())
    body["version"] = 4
    body.pop("tools")
    path.write_text(json.dumps(body))
    try:
        assert index.candidates(store) == []  # not read: an older format
        assert [respond(p, store) for p in payloads] == from_index
    finally:
        (tmp_path / "v5.json").replace(path)


def test_a_damaged_tools_entry_falls_back_to_the_store(store, tmp_path):
    """A tool's entry in the index that is not a list of rows is not believed: the hook
    asks the store, and says the same (r3 P2-4)."""
    payload = _failed("Read", READ_ERROR)
    from_index = respond(payload, store)
    path = index.beside(store)
    path.rename(tmp_path / "good.json")
    body = json.loads((tmp_path / "good.json").read_text())
    assert "Read" in body["tools"]
    body["tools"]["Read"] = "damaged"
    path.write_text(json.dumps(body))
    try:
        (found,) = index.candidates(store)
        with pytest.raises(ValueError):
            found.tool_failures("Read")
        assert respond(payload, store) == from_index and from_index
    finally:
        (tmp_path / "good.json").replace(path)


def test_a_shell_call_with_no_command_is_no_tool_of_the_index(tmp_path):
    """A shell line with no command template (`for ...`) failed: its failure is the
    shell's, never listed among the tools (review r2 P2-2)."""
    from autolog import bash

    from faildex.insight import failed_tools
    from faildex.store import open_store

    logs = tmp_path / "logs"
    loop = "for f in a b; do cat $f; done"
    for name in ("a", "b"):
        claude(
            logs / f"{name}.jsonl",
            f"sess-{name}",
            [bash(loop, "cat: a: No such file or directory"), tool("Read", READ_ERROR)],
        )
    out = tmp_path / "store"
    assert main(["ingest", "--claude", str(logs), "--store", str(out)]) == 0
    assert sorted(json.loads(index.beside(out).read_text())["tools"]) == ["Read"]
    db = open_store(out)
    try:
        assert "Bash" not in failed_tools(db)
    finally:
        db.close()


def test_the_shell_tools_are_named_alike_everywhere():
    from faildex import hook, insight
    from faildex.adapters import claude_code

    assert set(insight.SHELL_TOOLS) == set(hook.SHELL_TOOLS) == {claude_code.SHELL_TOOL}
