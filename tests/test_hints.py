"""Template hints gathered beside the records, and the `<store>-hints.json` an ingest keeps
(plan S3). Synthetic logs only."""

import json
import sqlite3

import pytest
from autolog import EQUALS, FIELD, GLOB, MISSING, REF, bash, claude, tool

from faildex import hints, index
from faildex.adapters import antigravity, claude_code, codex, codex_local, cursor
from faildex.cli import main


def _session(tmp_path, name="s1"):
    return claude(
        tmp_path / f"{name}.jsonl",
        name,
        [
            bash("ls *.py", GLOB),
            tool("mcp__srv__act", FIELD, page=1, action="click"),
            tool("mcp__srv__act", REF, page=1, ref="e12"),
            tool("mcp__srv__navigate", MISSING),
            bash(
                "cat /srv/zeta/quokka.txt", "cat: /srv/zeta/quokka.txt: No such file or directory"
            ),
            tool("Read", None, path="/srv/zeta"),
        ],
    )


def test_claude_hints_are_filed_by_call_key(tmp_path):
    found: dict = {}
    records = claude_code.read_session(_session(tmp_path), found)
    assert records == claude_code.read_session(_session(tmp_path))  # records unchanged
    keys = {r.seq: r.call_key for r in records}
    assert set(found) == {keys[0], keys[1], keys[2], keys[3]}  # not the `cat` failure
    assert found[keys[0]] == {
        "template": "glob",
        "tool": "zsh",
        "location": "",
        "tokens": [],
        "conversation": "claude-code:s1",
        "ts": "2026-11-17T09:00:00.000Z",
    }
    assert found[keys[1]]["template"] == "field" and found[keys[1]]["tool"] == "act"
    assert found[keys[2]]["template"] == "ref"
    assert found[keys[3]]["tokens"] == ["url"]


def test_a_subagent_counts_with_its_conversation(tmp_path):
    found: dict = {}
    path = claude(tmp_path / "sub.jsonl", "parent", [bash("ls *.md", GLOB)], agent_id="a1")
    (record,) = claude_code.read_session(path, found)
    assert record.session_id == "parent/agent-a1"
    assert found[record.call_key]["conversation"] == "claude-code:parent"


def test_no_raw_text_in_hints(tmp_path):
    found: dict = {}
    claude_code.read_dir(tmp_path, found)  # a generator: nothing read until consumed
    assert found == {}
    _session(tmp_path)
    list(claude_code.read_dir(tmp_path, found))
    text = json.dumps(found)
    for word in ("quokka", "zeta", "click", "e12", "*.py", "srv__"):
        assert word not in text


def test_codex_local_shell_hint(tmp_path):
    rows = [
        {"type": "session_meta", "timestamp": "2026-11-01T00:00:00Z", "payload": {"id": "L"}},
        {
            "type": "event_msg",
            "timestamp": "2026-11-01T00:00:01Z",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "CommandExecution",
                    "command": ["/bin/zsh", "-lc", "echo ===="],
                    "exit_code": 1,
                    "status": "failed",
                    "aggregated_output": EQUALS + "\n",
                },
            },
        },
    ]
    path = tmp_path / "rollout.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    found: dict = {}
    (record,) = codex_local.read_session(path, found)
    assert found[record.call_key]["template"] == "equals"
    assert found[record.call_key]["conversation"] == "codex:L"


def test_codex_trajectory_shell_hint(tmp_path):
    row = {
        "session_id": "T",
        "timestamp": "2026-11-01T00:00:00Z",
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "function": {
                            "name": "shell_command",
                            "arguments": json.dumps({"command": "ls *.py"}),
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "Exit code: 1\n" + GLOB},
        ],
    }
    found: dict = {}
    (record,) = codex.read_rows([row], "x.jsonl", found)
    assert found[record.call_key]["template"] == "glob"


def test_cursor_hints(tmp_path):
    folder = tmp_path / "ws" / "chat"
    folder.mkdir(parents=True)
    path = folder / "store.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE blobs (id TEXT PRIMARY KEY, data BLOB)")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    meta = {"agentId": "chat-1", "createdAt": 1767225600000}
    con.execute("INSERT INTO meta VALUES ('0', ?)", (json.dumps(meta).encode().hex(),))
    parts = [
        ("c1", "Shell", "tool-call", {"command": "ls *.py"}),
        ("c1", "Shell", "tool-result", "Exit code: 1\n" + GLOB),
        ("c2", "act", "tool-call", {"page": 1}),
        ("c2", "act", "tool-result", "Error: " + FIELD),
    ]
    for n, (call_id, name, kind, body) in enumerate(parts):
        key = "args" if kind == "tool-call" else "result"
        part = {"type": kind, "toolCallId": call_id, "toolName": name, key: body}
        message = {"role": "assistant", "content": [part]}
        con.execute("INSERT INTO blobs VALUES (?, ?)", (f"b{n}", json.dumps(message).encode()))
    con.commit()
    con.close()
    found: dict = {}
    records = cursor.read_store(path, found)
    assert [found[r.call_key]["template"] for r in records] == ["glob", "field"]
    assert {found[r.call_key]["ts"] for r in records} == {"2026-01-01T00:00:00+00:00"}


def test_antigravity_hints(tmp_path):
    logs = tmp_path / "brain" / "conv" / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    steps = [
        {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "act", "args": {"page": 1}}]},
        {
            "type": "GENERIC",
            "status": "ERROR",
            "created_at": "2026-11-01T00:00:00Z",
            "error": FIELD,
        },
        {
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls *.py"}}],
        },
        {
            "type": "GENERIC",
            "created_at": "2026-11-01T00:00:01Z",
            "content": "The command exited with code 1.\nOutput:\n" + GLOB,
        },
    ]
    (logs / "transcript_full.jsonl").write_text(
        "\n".join(json.dumps(s) for s in steps), encoding="utf-8"
    )
    found: dict = {}
    records = antigravity.read_session(tmp_path / "brain" / "conv", found)
    assert [found[r.call_key]["template"] for r in records] == ["field", "glob"]


# --- the hints file an ingest keeps -------------------------------------------------


def _ingest(store, *roots) -> int:
    argv = ["ingest", "--store", str(store)]
    for root in roots:
        argv += ["--claude", str(root)]
    return main(argv)


def _file(store) -> dict:
    return json.loads(hints.beside(store).read_text(encoding="utf-8"))


def test_full_ingest_rebuilds_and_partial_ingest_carries_over(tmp_path):
    from pathlib import Path

    home = Path.home()  # the test's own home (conftest)
    projects = home / ".claude" / "projects"
    claude(projects / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store)]) == 0
    data = _file(store)
    assert data["complete"] is True and data["store_fp"] == index.fingerprint(store)
    assert list(data["hints"]) == ["claude-code:a:0"]
    assert hints.usable(store, index.fingerprint(store)) == data["hints"]

    # A named source adds to the store and to the hints.
    extra = tmp_path / "extra"
    claude(extra / "b.jsonl", "b", [tool("act", REF)])
    assert _ingest(store, extra) == 0
    data = _file(store)
    assert data["complete"] is True and data["store_fp"] == index.fingerprint(store)
    assert sorted(data["hints"]) == ["claude-code:a:0", "claude-code:b:0"]

    # A call read again replaces its hint, or loses it when it no longer qualifies.
    claude(extra / "b.jsonl", "b", [tool("act", "act failed: something else entirely")])
    assert _ingest(store, extra) == 0
    assert sorted(_file(store)["hints"]) == ["claude-code:a:0"]
    assert _file(store)["complete"] is True


def test_partial_ingest_over_hints_for_another_store_is_incomplete(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert _ingest(store, logs) == 0  # the first ingest into a new store is complete
    assert _file(store)["complete"] is True
    path = hints.beside(store)
    path.write_text(json.dumps({**_file(store), "store_fp": "0" * 64}), encoding="utf-8")
    assert hints.usable(store, index.fingerprint(store)) is None
    claude(logs / "b.jsonl", "b", [bash("ls *.md", GLOB)])
    assert _ingest(store, logs) == 0
    data = _file(store)
    assert data["complete"] is False and data["store_fp"] == index.fingerprint(store)
    assert hints.usable(store, index.fingerprint(store)) is None


def test_hints_that_fail_to_publish_leave_the_next_partial_ingest_incomplete(
    tmp_path, monkeypatch, capsys
):
    from pathlib import Path

    projects = Path.home() / ".claude" / "projects"
    claude(projects / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store)]) == 0

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    logs = tmp_path / "logs"
    claude(logs / "b.jsonl", "b", [bash("ls *.md", GLOB)])
    with monkeypatch.context() as patch:
        patch.setattr(hints, "write", broken)
        assert _ingest(store, logs) == 0
    assert "disk full" in capsys.readouterr().out
    assert (
        hints.usable(store, index.fingerprint(store)) is None
    )  # the file is for the store before this ingest

    claude(logs / "c.jsonl", "c", [bash("ls *.txt", GLOB)])
    assert _ingest(store, logs) == 0
    assert _file(store)["complete"] is False

    # A full ingest makes them whole again.
    assert main(["ingest", "--store", str(store)]) == 0
    assert _file(store)["complete"] is True
    assert hints.usable(store, index.fingerprint(store)) is not None


@pytest.mark.parametrize(
    "spoil",
    [
        lambda path: path.write_text("{not json"),
        lambda path: path.write_text(json.dumps({"version": 99})),
        lambda path: path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "store_fp": "x",
                    "complete": True,
                    "hints": {"k": {"template": "poem"}},
                }
            )
        ),
    ],
)
def test_a_damaged_hints_file_is_not_used(tmp_path, spoil):
    logs = tmp_path / "logs"
    claude(logs / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert _ingest(store, logs) == 0
    spoil(hints.beside(store))
    assert hints.load(store) is None and hints.usable(store, index.fingerprint(store)) is None
    claude(logs / "b.jsonl", "b", [bash("ls *.md", GLOB)])
    assert _ingest(store, logs) == 0
    assert _file(store)["complete"] is False


@pytest.mark.parametrize(
    "ts, kept",
    [
        ("2026-11-20T09:00:00.000Z", "2026-11-20T09:00:00.000Z"),
        ("2026-11-20T09:00:00+09:00", "2026-11-20T09:00:00+09:00"),
        ("ran at noon, see /home/someone/notes", None),
        ("", None),
        (None, None),
    ],
)
def test_a_hint_keeps_only_a_real_time(ts, kept):
    from faildex.autorule import keep
    from faildex.schema import CallRecord

    record = CallRecord(agent="claude-code", session_id="s", seq=0, tool="act", ok=False, ts=ts)
    found: dict = {}
    keep(found, record, {"template": "ref", "tool": "act", "location": "", "tokens": []})
    assert found[record.call_key]["ts"] == kept
