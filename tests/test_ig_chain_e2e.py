"""End to end across the gate hook and the event loader: what the Stop hook writes becomes
the graph and the hook index, and the next instruction's block text reads it back.

PM integration check (trial merge of the two branches); synthetic repository only.
"""

import json
from pathlib import Path

from autolog import bash, claude
from eventfix import nodes, query
from gatekit import events, hook, payload, readme_repo

from faildex.cli import main

SESSION = "sess-gate"


class Session:
    def __init__(self, root, monkeypatch, capsys, *args):
        self.root, self.mp, self.cap, self.args = root, monkeypatch, capsys, args

    def send(self, event, prompt_id, **extra):
        code, out = hook(self.mp, self.cap, payload(event, self.root, prompt_id, **extra), *self.args)
        assert code == 0
        return json.loads(out) if out else None

    def readme(self, text):
        (self.root / "README.md").write_text(text, encoding="utf-8")


def test_hook_events_reach_the_graph_and_come_back_on_record(tmp_path, monkeypatch, capsys):
    root = readme_repo(tmp_path)  # one trusted gate `readme`: README.md must not say BAD
    monkeypatch.chdir(root)
    store = tmp_path / "store"
    log = Path.home() / ".faildex" / "events.jsonl"
    run = Session(root, monkeypatch, capsys, "--store", str(store))

    # Instruction 1: the mistake, blocked once, fixed, passes.
    assert run.send("UserPromptSubmit", "p1") is None
    run.readme("BAD\n")
    first = run.send("Stop", "p1")
    assert first["decision"] == "block" and "On record" not in first["reason"]
    run.readme("good\n")
    assert run.send("Stop", "p1") is None
    names = [e["event"] for e in events(log)]
    assert names == ["gate_trusted", "gate_failed", "gate_caught"]

    # The loader reads every line the hook wrote, and the graph holds the failure as caught.
    assert main(["ingest", "--events", str(log), "--store", str(store)]) == 0
    capsys.readouterr()
    iid = f"claude-code:{SESSION}:p1"
    intents = nodes(store, "Intent")
    assert set(intents) == {iid} and intents[iid]["ts_source"] == "event"
    failures = nodes(store, "GateFailure")
    assert len(failures) == 1
    failure = next(iter(failures.values()))
    assert failure["status"] == "caught" and failure["attempts"] == 1
    assert failure["runs_to_pass"] == 2 and failure["fixed_paths"] == "README.md"
    chain = query(
        store,
        "MATCH (i:Intent {id: $id})<-[:FOR]-(f:GateFailure)-[:OF]->(g:Gate), "
        "(f)-[:FAILED_WITH]->(e:ErrorSig) RETURN g.name AS gate, e.sig AS sig, g.trusted_at AS at",
        id=iid,
    )
    assert [row["gate"] for row in chain] == ["readme"] and chain[0]["at"]

    # Instruction 2, later: the same mistake; the block text counts instruction 1.
    assert run.send("UserPromptSubmit", "p2") is None
    run.readme("BAD again\n")
    second = run.send("Stop", "p2")
    assert second["decision"] == "block"
    assert (
        "On record: this gate failed the same way in 1 earlier instruction(s); 1 got past it "
        "before the report, on attempt 2, by changing: README.md."
    ) in second["reason"]
    # Nothing changed since the block: released, recorded as escaped.
    released = run.send("Stop", "p2")
    assert "still fails; left as escaped (unchanged)" in released["systemMessage"]

    assert main(["ingest", "--events", str(log), "--store", str(store)]) == 0
    capsys.readouterr()
    status = {f["id"].split(":")[2]: f["status"] for f in nodes(store, "GateFailure").values()}
    assert status == {"p1": "caught", "p2": "escaped"}


def test_a_notice_links_the_failed_call_to_the_instruction(tmp_path, monkeypatch, capsys):
    """PostToolUseFailure's notice event marks the failed Call that the transcript holds,
    and that Call hangs on the instruction (DURING)."""
    store = tmp_path / "store"
    logs = tmp_path / "logs"
    error = "cat: missing.txt: No such file or directory"
    # Three earlier sessions failed the same way, so the hook has something to say.
    for n in range(3):
        claude(logs / f"old{n}.jsonl", f"old-{n}", [bash("cat missing.txt", error), bash("ls")],
               day=f"2026-12-0{n + 1}")
    assert main(["ingest", "--claude", str(logs), "--store", str(store)]) == 0
    capsys.readouterr()

    data = {
        "session_id": "live-1", "prompt_id": "p9", "hook_event_name": "PostToolUseFailure",
        "cwd": str(tmp_path), "permission_mode": "auto", "transcript_path": "/dev/null",
        "tool_name": "Bash", "tool_input": {"command": "cat missing.txt"},
        "tool_use_id": "toolu_live_1", "error": error,
    }
    code, out = hook(monkeypatch, capsys, data, "--store", str(store))
    assert code == 0 and "faildex" in out
    log = Path.home() / ".faildex" / "events.jsonl"
    notices = [e for e in events(log) if e["event"] == "notice"]
    assert [e["tool_use_id"] for e in notices] == ["toolu_live_1"]


def test_a_finding_said_twice_becomes_an_adopted_gate_that_blocks_the_third_time(
    tmp_path, monkeypatch, capsys
):
    """C10: two instructions make the same mistake and a person says so each time
    (review add --human); ingest shows a gate candidate; a gate written for it is adopted
    (reproduced on both recorded states) and approved in a terminal; the third instruction
    makes the mistake again, Stop blocks, the fix passes, and the graph holds it all."""
    import re
    import sys

    from autolog import prompt
    from gatekit import README_CHECK, gate_entry, init_repo, write_gates

    from faildex.review import transcript_folder

    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    store = tmp_path / "store"
    log = Path.home() / ".faildex" / "events.jsonl"
    run = Session(root, monkeypatch, capsys, "--store", str(store))
    logs = transcript_folder(Path.cwd())
    words = "The readme says BAD again"

    def say(*argv):
        code = main(list(argv))
        out = capsys.readouterr().out
        assert code == 0, out
        return out

    def held_here(path):
        """Claude Code writes the working folder (`cwd`) on each message line."""
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
        for row in rows:
            if row.get("type") in ("user", "assistant"):
                row["cwd"] = str(root)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    # Instructions 1 and 2: no gate yet, so the hooks say nothing; the person corrects both.
    lines = [prompt("update the readme", "p1", ts="2026-12-01T09:00:00.000Z"), bash("ls")]
    held_here(claude(logs / f"{SESSION}.jsonl", SESSION, lines))
    assert run.send("UserPromptSubmit", "p1") is None
    run.readme("BAD\n")
    assert run.send("Stop", "p1") is None
    out = say("review", "add", "--human", "--current", "--finding", words)
    assert f"claude-code:{SESSION}:p1" in out and "2026-12-01T09:00:00Z" in out
    run.readme("fixed\n")

    lines += [prompt("now the intro", "p2", ts="2026-12-02T09:00:00.000Z"), bash("ls")]
    held_here(claude(logs / f"{SESSION}.jsonl", SESSION, lines))
    assert run.send("UserPromptSubmit", "p2") is None
    run.readme("BAD once more\n")
    assert run.send("Stop", "p2") is None
    out = say("review", "add", "--human", "--current", "--finding", words.lower() + ".")
    assert f"claude-code:{SESSION}:p2" in out
    run.readme("fixed\n")
    reviews = [e for e in events(log) if e["event"] == "review"]
    assert len(reviews) == 2 and all(e["state_commit"] for e in reviews)
    key = reviews[0]["findings"][0]["key"]
    assert reviews[1]["findings"][0]["key"] == key  # case and the full stop do not matter

    # The store shows a gate candidate; the words come from the event log.
    say("ingest", "--events", str(log), "--claude", str(logs), "--store", str(store))
    found = json.loads(say("findings", "--json", "--store", str(store)))["findings"]
    assert [(f["key"], f["human_instructions"], f["candidate"]) for f in found] == [(key, 2, True)]
    assert found[0]["text"] == words

    # A gate for the finding: adopted only after it reproduces on both recorded states.
    write_gates(
        root,
        [gate_entry("readme-bad", "gates/readme.py", origin="finding", finding=key)],
        {"gates/readme.py": README_CHECK},
    )
    preview = say("gate", "adopt", "readme-bad")
    assert "Replay: reproduced" in preview and "2 replayed, 0 could not be used" in preview
    aid = re.search(r"--expect ([0-9a-f]{8})", preview).group(1)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    say("gate", "adopt", "readme-bad", "--approve", "--expect", aid)
    trusted = [e for e in events(log) if e["event"] == "gate_trusted"]
    assert [(e["gate"], e["replay"], e["replayed"], e["finding"]) for e in trusted] == [
        ("readme-bad", "reproduced", 2, key)
    ]

    # Instruction 3: the same mistake is blocked before the report, then fixed.
    assert run.send("UserPromptSubmit", "p3") is None
    run.readme("BAD for the third time\n")
    blocked = run.send("Stop", "p3")
    assert blocked["decision"] == "block" and "gate `readme-bad` failed" in blocked["reason"]
    run.readme("fixed for good\n")
    assert run.send("Stop", "p3") is None
    stops = [e["event"] for e in events(log) if e.get("prompt_id") == "p3"]
    assert stops == ["gate_failed", "gate_caught"]

    # The graph: the finding points at its gate, the gate's failure was caught, no gap.
    say("ingest", "--events", str(log), "--claude", str(logs), "--store", str(store))
    chain = query(
        store,
        "MATCH (f:Finding {id: $key})-[:PROMOTED_TO]->(g:Gate)<-[:OF]-(x:GateFailure) "
        "RETURN g.name AS gate, g.replay AS replay, x.status AS status",
        key=key,
    )
    assert chain == [{"gate": "readme-bad", "replay": "reproduced", "status": "caught"}]
    found = json.loads(say("findings", "--json", "--store", str(store)))["findings"]
    assert found[0]["gate"]["state"] == "adopted"
    assert not found[0]["candidate"] and not found[0]["gap"]
