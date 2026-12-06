import asyncio
import sys
from pathlib import Path

import relate
from test_insight import REJECTED, _records

from faildex import mcp_server
from faildex.schema import ingest


def _store(tmp_path):
    store = tmp_path / "store"
    db = relate.connect(str(store))
    ingest(db, _records())
    db.commit()
    db.flush()
    db.close()
    return store


def test_preflight_evidence_and_recurring(tmp_path):
    store = _store(tmp_path)
    known = mcp_server.preflight(store, "git push origin main")
    assert known["command"] == "git push"
    assert known["known_failures"][0]["usual_fix"] == "git pull"
    assert mcp_server.preflight(store, "ls -la")["known_failures"] == []

    seen = mcp_server.evidence(store, REJECTED)
    assert seen["found"] and seen["sessions"] == 3
    assert seen["evidence"][0] == "demo/s1.jsonl:1"
    assert mcp_server.evidence(store, "never seen")["found"] is False

    assert [r["failure"] for r in mcp_server.recurring(store)] == [REJECTED, "linker not found"]


def test_server_answers_a_real_mcp_client(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    store = _store(tmp_path)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "faildex.cli", "mcp", "--store", str(store)]
    )

    async def ask():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = sorted(tool.name for tool in (await session.list_tools()).tools)
            result = await session.call_tool("preflight", {"command": "git push"})
            return tools, result

    tools, result = asyncio.run(ask())
    assert tools == ["evidence", "intent", "preflight", "recurring"]
    assert "git pull" in str(result)


def test_preflight_warns_for_pooled_zsh_glob_even_without_top_level_template(tmp_path):
    from faildex.schema import CallRecord

    store = tmp_path / "globstore"
    db = relate.connect(str(store))
    ingest(
        db,
        [
            CallRecord(
                "claude-code",
                "g1",
                0,
                "Bash",
                False,
                command="ls",
                error_sig="no matches found: <glob>",
            ),
            CallRecord(
                "claude-code",
                "g2",
                0,
                "Bash",
                False,
                command="rg",
                error_sig="no matches found: <glob>",
            ),
        ],
    )
    db.commit()
    db.flush()
    db.close()

    res = mcp_server.preflight(store, "for f in *.x; do ls README*; done")
    assert res["command"] == "zsh"
    assert res["known_failures"][0]["failure"] == "no matches found: <glob>"
    assert mcp_server.preflight(store, "ls '*.x'")["known_failures"] == []


def test_evidence_resolves_legacy_nomatch_signature_keys(tmp_path):
    from faildex.schema import CallRecord

    store = tmp_path / "legacystore"
    db = relate.connect(str(store))
    ingest(
        db,
        [
            CallRecord(
                "claude-code",
                "g1",
                0,
                "Bash",
                False,
                command="ls",
                error_sig="(eval):<n>: no matches found: *.py",
            ),
            CallRecord(
                "claude-code",
                "g2",
                0,
                "Bash",
                False,
                command="rg",
                error_sig="zsh:<n>: no matches found: <path>*",
            ),
        ],
    )
    db.commit()
    db.flush()
    db.close()

    ev = mcp_server.evidence(store, "zsh:<n>: no matches found: *.py")
    assert ev["found"] is True
    assert ev["failure"] == "no matches found: <glob>"
    assert ev["sessions"] == 2
    assert ev["calls"] == 2


def test_the_skill_names_every_mcp_tool():
    """An agent whose shell sandbox may refuse to run faildex (Antigravity) works through the
    MCP server, so the skill names the tool for each thing it would otherwise run the CLI for."""
    from pathlib import Path

    skill = (Path(__file__).resolve().parents[1] / "skills/faildex/SKILL.md").read_text()
    for tool in ("preflight", "evidence", "recurring", "intent"):
        assert f"`{tool}`" in skill, tool


# --- QA1 A13: bounds, a missing store and the version, through a real client ------------


def _ask(store, calls):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable, args=["-m", "faildex.cli", "mcp", "--store", str(store)]
    )

    async def ask():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            info = await session.initialize()
            answers = [await session.call_tool(name, args) for name, args in calls]
            return info, answers

    return asyncio.run(ask())


def _text(result) -> str:
    return " ".join(getattr(part, "text", "") for part in result.content)


def test_recurring_never_counts_from_the_end(tmp_path):
    store = _store(tmp_path)
    assert mcp_server.recurring(store, -1) == []
    _, (negative, zero) = _ask(store, [("recurring", {"top": -1}), ("recurring", {"top": 0})])
    assert negative.is_error and "top" in _text(negative)
    assert not zero.is_error and _text(zero) == ""


def test_a_missing_store_says_why(tmp_path):
    missing = tmp_path / "nowhere"
    _, answers = _ask(missing, [("preflight", {"command": "git status"}), ("recurring", {})])
    for result in answers:
        assert result.is_error and "no store at" in _text(result)


def test_the_server_reports_faildex_s_version(tmp_path):
    from faildex import __version__

    info, _ = _ask(_store(tmp_path), [])
    assert info.server_info.name == "faildex" and info.server_info.version == __version__


def test_the_intent_tool_gives_the_chain_without_any_finding_s_text(tmp_path):
    """The MCP tool reads the same chain as `faildex intent show`, as JSON, but a finding's
    text stays in the person's event log: the agent gets its key and severity only."""
    import json as _json
    import shutil as _shutil

    from eventfix import FINDING, intent
    from test_intent_query import _chain_store

    from faildex import mcp_server

    store, events = _chain_store(tmp_path)
    home_log = Path.home() / ".faildex" / "events.jsonl"
    home_log.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copy(events, home_log)  # the text is there to be found, and must not be
    found = mcp_server.intent(store, intent("p1"))
    text = _json.dumps(found)
    assert "say why" not in text and "check the totals" not in text
    assert found["found"] is True and found["loop"] == "in"
    assert [g["status"] for g in found["gates"]] == ["caught"]
    findings = {f["key"]: f for r in found["reviews"] for f in r["findings"]}
    assert set(findings[FINDING]) == {"key", "severity", "first_event", "adopted"}
    assert found["adopted"] == [{"gate": "example-recovery", "gate_key": "a1b2c3d4e5f6:example-recovery",
                                 "project": "a1b2c3d4e5f6", "finding": FINDING}]
    assert mcp_server.intent(store, "claude-code:nope:nope") == {"intent": "claude-code:nope:nope",
                                                                 "found": False}
    _, (answer,) = _ask(store, [("intent", {"id": intent("p1")})])
    assert not answer.is_error
    assert FINDING in _text(answer) and "say why" not in _text(answer)


def test_the_intent_tool_and_the_skill_say_where_the_text_is():
    from pathlib import Path as _Path

    skill = (_Path(__file__).resolve().parents[1] / "skills/faildex/SKILL.md").read_text()
    assert "faildex intent show" in skill
    assert "faildex intent show" in mcp_server.INTENT_DESCRIPTION
