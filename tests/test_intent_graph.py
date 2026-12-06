"""Events and transcripts into the graph (B3-B7): only failures make nodes, and the graph is
the same whatever the order, repetition or split of the event lines."""

import json
import random

import pytest
from autolog import bash, claude, prompt
from eventfix import (
    FINDING,
    GATE_KEY,
    OTHER_FINDING,
    OTHER_SIG,
    SESSION,
    SIG,
    caught,
    changed,
    error,
    escaped,
    failed,
    flaky,
    intent,
    nodes,
    notice,
    query,
    review,
    snapshot,
    trusted,
    write,
)

from faildex.cli import main

T = "2026-12-06T10:{:02d}:{:02d}Z"


def ts(minute: int, second: int = 0) -> str:
    return T.format(minute, second)


def _log(tmp_path):
    """A conversation: P1 has a failed call, P2 only succeeds, P3 fails in a subagent."""
    root = tmp_path / "logs"
    claude(
        root / f"{SESSION}.jsonl",
        SESSION,
        [
            prompt("first", "p1", mode="default"),
            bash("git status"),
            bash("cat missing.txt", "cat: missing.txt: No such file or directory"),
            prompt("second", "p2"),
            bash("ls"),
            prompt("third", "p3", mode="auto"),
            bash("git diff"),
        ],
        entrypoint="cli",
        day="2026-12-06",
    )
    claude(
        root / SESSION / "subagents" / "agent-a1.jsonl",
        SESSION,
        [bash("make lint", "make: *** No rule to make target 'lint'.  Stop.")],
        agent_id="a1",
        prompt_id="p3",
        day="2026-12-06",
    )
    return root


def _ingest(store, logs=None, events=None, *more):
    argv = ["ingest", "--store", str(store)]
    if logs is not None:
        argv += ["--claude", str(logs)]
    if events is not None:
        argv += ["--events", str(events)]
    assert main([*argv, *more]) == 0


# Every event of the contract, with intents that only succeeded or only got non-failures.
def _all_events():
    return [
        # p1: failed, then caught on the second Stop
        failed(1, ts(1), "p1", 1, 1),
        caught(2, ts(2), "p1", 2, 2),
        notice(3, ts(0, 30), "p1", f"toolu_{SESSION}-main-1"),
        # p4: three blocks, the fourth Stop fails at the cap: the escape is written second
        # in that Stop, in the same second, under a smaller event_id
        failed(4, ts(3), "p4", 1, 1),
        failed(5, ts(4), "p4", 2, 2),
        failed(6, ts(5), "p4", 3, 3, sig=OTHER_SIG),
        failed(8, ts(6), "p4", 4, 4, blocked=False, event_seq=1),
        escaped(7, ts(6), "p4", 4, "cap", event_seq=2),
        # p5: only events that are not failures
        flaky(9, ts(7), "p5", 1),
        error(10, ts(7), "p5", 1),
        changed(11, ts(7), "p5", 1),
        notice(12, ts(7), "p5", "toolu_nowhere"),
        # reviews and a gate adopted from a finding
        review(13, ts(8), "p1", "agent", "codex", [("0123456789abcdef", "no recovery shown", "P1")],
               model="gpt-x", round=1),
        review(14, ts(9), "p6", "human", "user", [("0123456789abcdef", "no recovery", "correction")],
               intent_ts=ts(8, 30), source="/home/someone/log.jsonl:12"),
        trusted(15, ts(10), gate="example-recovery", finding="0123456789abcdef", replay="reproduced"),
        trusted(16, ts(10, 5)),
    ]


def test_only_failed_instructions_and_their_failures_make_nodes(tmp_path):
    logs = _log(tmp_path)
    events = write(tmp_path / "events.jsonl", _all_events())
    store = tmp_path / "store"
    _ingest(store, logs, events)
    intents = nodes(store, "Intent")
    # p1: a failed call and a gate failure; p3: a subagent's failed call; p4: gate failures;
    # p6: a review. p2 only succeeded, p5 only had a notice, flaky, error and changed.
    assert set(intents) == {intent(p) for p in ("p1", "p3", "p4", "p6")}
    assert set(nodes(store, "GateFailure")) == {f"{intent('p1')}:{GATE_KEY}", f"{intent('p4')}:{GATE_KEY}"}
    assert set(nodes(store, "Gate")) == {GATE_KEY, "a1b2c3d4e5f6:example-recovery"}
    first = snapshot(store)
    _ingest(store, logs, events)
    assert snapshot(store) == first


def test_a_gate_that_only_passed_leaves_nothing(tmp_path):
    logs = _log(tmp_path)
    store = tmp_path / "store"
    _ingest(store, logs, write(tmp_path / "events.jsonl", []))
    for label in ("Gate", "GateFailure", "AgentReview", "HumanReview", "Reviewer", "Finding"):
        assert nodes(store, label) == {}
    assert set(nodes(store, "Intent")) == {intent("p1"), intent("p3")}


ORDER_CASES = ["shuffled", "doubled", "broken tail", "unknown", "split"]


@pytest.mark.parametrize("case", ORDER_CASES)
def test_order_repeats_damage_and_splits_give_the_same_graph(tmp_path, case):
    logs = _log(tmp_path)
    events = _all_events()
    path = tmp_path / "events.jsonl"
    write(path, events)
    _ingest(tmp_path / "one", logs, path)
    want = snapshot(tmp_path / "one")
    store = tmp_path / "other"
    if case == "shuffled":
        mixed = events[:]
        random.Random(7).shuffle(mixed)
        write(path, mixed)
    elif case == "doubled":
        write(path, events + events[::2])
    elif case == "broken tail":
        write(path, events, tail='{"v":1,"event":"gate_fai')
    elif case == "unknown":
        extra = [
            {**events[0], "brand_new_field": {"x": 1}},  # the same event, one field more
            {"v": 1, "event": "gate_renamed", "event_id": "f" * 32, "ts": ts(1)},
            {"v": 2, "event": "gate_failed", "event_id": "e" * 32, "ts": ts(1)},
            ["not", "an", "object"],
        ]
        write(path, extra + events[1:])
    elif case == "split":
        later, earlier = events[6:], events[:6]  # the second half holds earlier events
        write(path, later)
        _ingest(store, logs, path)
        write(path, later + earlier)
    _ingest(store, logs, path)
    assert snapshot(store) == want


def _states(tmp_path, events):
    store = tmp_path / "store"
    _ingest(store, None, write(tmp_path / "events.jsonl", events))
    return {
        key.split(":")[2]: (gf["status"], gf["attempts"], gf.get("runs_to_pass"))
        for key, gf in nodes(store, "GateFailure").items()
    }, store


def test_the_six_orders_of_the_contract(tmp_path):
    states, store = _states(
        tmp_path,
        [
            failed(1, ts(1), "a", 1, 1),
            caught(2, ts(2), "a", 2, 2),
            failed(3, ts(1), "b", 1, 1),
            caught(4, ts(2), "b", 2, 2),
            failed(5, ts(3), "b", 3, 2),
            escaped(6, ts(4), "b", 4, "unchanged"),
            failed(7, ts(1), "c", 1, 1),
            failed(8, ts(2), "c", 2, 2),
            failed(9, ts(3), "c", 3, 3),
            # The cap: same second and Stop, a smaller event_id and an earlier line for the
            # escape; event_seq alone puts it after the failure.
            escaped(10, ts(4), "c", 4, "cap", event_seq=2),
            failed(11, ts(4), "c", 4, 4, blocked=False, event_seq=1),
            failed(12, ts(1), "d", 1, 1),
            escaped(13, ts(2), "d", 2, "unchanged"),
            caught(14, ts(3), "d", 3, 2),
            failed(15, ts(1), "e", 1, 1),
            changed(16, ts(2), "f", 1),
            # X fails, Y passes, back to X: the Stop runs the gate again and blocks.
            failed(17, ts(1), "g", 1, 1),
            caught(18, ts(2), "g", 2, 2),
            failed(19, ts(3), "g", 3, 2),
            # Times that disagree with the Stop order do not change it.
            failed(20, ts(9), "h", 1, 1),
            caught(21, ts(1), "h", 2, 2),
        ],
    )
    assert states == {
        "a": ("caught", 1, 2),
        "b": ("escaped", 2, None),
        "c": ("escaped", 4, None),
        "d": ("caught", 1, 2),
        "e": ("pending", 1, None),
        "g": ("pending", 2, None),
        "h": ("caught", 1, 2),
    }
    assert intent("f") not in nodes(store, "Intent")  # gate_changed is not a failure


def test_one_gate_failure_per_instruction_and_gate_and_one_link_per_signature(tmp_path):
    _, store = _states(
        tmp_path,
        [
            failed(1, ts(1), "a", 1, 1),
            failed(2, ts(2), "a", 2, 2),
            failed(3, ts(3), "a", 3, 3, sig=OTHER_SIG),
            failed(4, ts(3), "a", 3, 1, gate="other-gate"),
        ],
    )
    assert len(nodes(store, "GateFailure")) == 2
    rows = query(
        store,
        "MATCH (f:GateFailure {id: $id})-[:FAILED_WITH]->(e:ErrorSig) RETURN e.sig AS sig, e.kind AS kind",
        id=f"{intent('a')}:{GATE_KEY}",
    )
    assert sorted((r["sig"], r["kind"]) for r in rows) == [(OTHER_SIG, "text"), (SIG, "text")]
    gf = nodes(store, "GateFailure")[f"{intent('a')}:{GATE_KEY}"]
    assert (gf["ts"], gf["state_commit"], gf["exit_code"], gf["trust_sha256"]) == (
        "2026-12-06T10:01:00Z", "c" * 40, 1, "7" * 64,
    )


def test_a_gate_failure_keeps_an_error_signatures_kind(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / "s.jsonl", "s", [bash("cat x", "cat: x: No such file or directory")])
    store = tmp_path / "store"
    _ingest(store, logs)
    from faildex.adapters.claude_code import result_failure

    sig = result_failure("Exit code 1\ncat: x: No such file or directory", True)[0]
    event = failed(1, ts(1), "a", 1, 1, sig=sig)
    event["sig_kind"] = "exit"
    _ingest(store, None, write(tmp_path / "events.jsonl", [event]))
    assert query(store, "MATCH (e:ErrorSig {sig: $sig}) RETURN e.kind AS k", sig=sig) == [{"k": "text"}]


def test_a_notice_marks_only_the_failed_call_it_names(tmp_path):
    logs = _log(tmp_path)
    store = tmp_path / "store"
    _ingest(store, logs)  # the logs first, the events alone later
    sub = f"toolu_{SESSION}-a1-0"
    _ingest(
        store,
        None,
        write(
            tmp_path / "events.jsonl",
            [
                notice(1, ts(1), "p1", f"toolu_{SESSION}-main-1"),
                notice(2, ts(2), "p3", sub),
                notice(3, ts(3), "p1", "toolu_missing"),
                notice(4, ts(4), "p1", f"toolu_{SESSION}-main-0"),  # a call that succeeded
            ],
        ),
    )
    rows = query(
        store,
        "MATCH (c:Call) RETURN c.ok AS ok, c.tool_use_id AS tid, c.noticed AS noticed ORDER BY c.id",
    )
    marked = {r["tid"] for r in rows if r["noticed"]}
    assert marked == {f"toolu_{SESSION}-main-1", sub}
    assert all(r["tid"] is None for r in rows if r["ok"])  # a call that succeeded has no id
    assert all(r["noticed"] is not True for r in rows if r["ok"])


def test_reviews_reviewers_and_findings(tmp_path):
    key, other = FINDING, OTHER_FINDING
    _, store = _states(
        tmp_path,
        [
            review(1, ts(1), "a", "agent", "codex", [(key, "the first wording", "P2")], round=1),
            review(2, ts(2), "a", "agent", "codex", [(other, "something else", "P1")], round=1,
                   model="gpt-y"),
            review(3, ts(3), "a", "human", "user", [(key, "same point by a person", "correction")]),
            review(4, ts(3), "a", "human", "user", [(key, "said again", "P0")]),
            trusted(5, ts(4), gate="example-recovery", finding=key, replay="reproduced"),
        ],
    )
    agents = nodes(store, "AgentReview")
    assert list(agents) == [f"{intent('a')}:agent:codex:1"]
    assert agents[f"{intent('a')}:agent:codex:1"]["model"] == "gpt-y"
    assert len(nodes(store, "HumanReview")) == 2  # same second, two events
    assert {k: v["kind"] for k, v in nodes(store, "Reviewer").items()} == {
        "agent:codex": "agent",
        "human:user": "human",
    }
    raised = query(
        store,
        "MATCH (r)-[:RAISED]->(f:Finding) MATCH (r)-[:BY]->(w:Reviewer) "
        "RETURN labels(r) AS l, w.kind AS kind, f.id AS key",
    )
    assert sorted((r["l"][0], r["kind"], r["key"]) for r in raised) == [
        ("AgentReview", "agent", key),
        ("AgentReview", "agent", other),
        ("HumanReview", "human", key),
        ("HumanReview", "human", key),
    ]
    finding = nodes(store, "Finding")[key]
    assert finding["severity"] == "P0"
    assert finding["first_event"] == f"{1:032x}"
    assert "source_path" not in finding  # the text and its place stay in the event log
    assert not any("wording" in json.dumps(v) for v in nodes(store, "Finding").values())
    promoted = query(store, "MATCH (f:Finding)-[:PROMOTED_TO]->(g:Gate) RETURN f.id AS f, g.id AS g")
    assert promoted == [{"f": key, "g": "a1b2c3d4e5f6:example-recovery"}]
    gate = nodes(store, "Gate")["a1b2c3d4e5f6:example-recovery"]
    assert (gate["origin"], gate["finding"], gate["replay"]) == ("finding", key, "reproduced")


def test_the_finding_text_is_found_in_the_event_log(tmp_path):
    from faildex.eventlog import finding_text

    key = FINDING
    path = write(tmp_path / "events.jsonl", [review(1, ts(1), "a", "human", "user", [(key, "say it", "P1")])])
    assert finding_text(path, f"{1:032x}", key) == "say it"
    assert finding_text(path, f"{2:032x}", key) is None
    assert finding_text(tmp_path / "nope.jsonl", f"{1:032x}", key) is None


def test_no_raw_text_enters_the_graph(tmp_path):
    logs = _log(tmp_path)
    events = _all_events()
    store = tmp_path / "store"
    _ingest(store, logs, write(tmp_path / "events.jsonl", events))
    from faildex.projection import LABELS

    new = [n for n in snapshot(store)["nodes"] if any(f'"{label}"' in n[:40] for label in LABELS)]
    dumped = json.dumps(new).replace("first_event", "").replace("first_seen", "")
    for word in ("first", "second", "third", "no recovery", "missing.txt"):
        assert word not in dumped
    assert "/home/someone" in dumped  # a person's review keeps where its message is, privately


def test_the_instruction_node_carries_its_evidence(tmp_path):
    logs = _log(tmp_path)
    store = tmp_path / "store"
    _ingest(store, logs, write(tmp_path / "events.jsonl", _all_events()))
    p1 = nodes(store, "Intent")[intent("p1")]
    assert (p1["kind"], p1["permission_mode"], p1["entrypoint"], p1["loop_rule"]) == (
        "typed", "default", "cli", "v1",
    )
    assert p1["prefix_match"] is False and p1["sidechain"] is False
    assert len(p1["prompt_sha256"]) == 64 and p1["source_line"] == 2
    loops = query(store, "MATCH (i:Intent)-[:WORKED_IN]->(l:LoopStyle) RETURN i.id AS i, l.id AS l")
    assert {r["i"]: r["l"] for r in loops} == {
        intent("p1"): "in", intent("p3"): "on", intent("p4"): "in", intent("p6"): "unknown",
    }
    p6 = nodes(store, "Intent")[intent("p6")]
    assert (p6["kind"], p6["ts"]) == ("unknown", "2026-12-06T10:08:30Z")
    has = query(store, "MATCH (s:Session)-[:HAS_INTENT]->(i:Intent) RETURN i.id AS i")
    assert {r["i"] for r in has} == {intent(p) for p in ("p1", "p3", "p4", "p6")}
    during = query(store, "MATCH (c:Call)-[:DURING]->(i:Intent) RETURN c.ok AS ok, i.id AS i")
    assert sorted(r["i"] for r in during) == [intent("p1"), intent("p3")]
    assert all(r["ok"] is False for r in during)


def test_every_call_gets_its_loop_and_a_new_config_reclassifies(tmp_path):
    logs = _log(tmp_path)
    store = tmp_path / "store"
    _ingest(store, logs)
    rows = query(store, "MATCH (c:Call) RETURN c.id AS id, c.ok AS ok, c.loop AS loop ORDER BY id")
    # The subagent's call sorts first; p2 had no mode record of its own and keeps default.
    assert [r["loop"] for r in rows] == ["out", "in", "in", "in", "on"]
    _ingest(store, logs, None, "--agent-prompt-prefix", "fir")
    p1 = nodes(store, "Intent")[intent("p1")]
    assert p1["prefix_match"] is True
    loops = query(store, "MATCH (i:Intent {id: $id})-[:WORKED_IN]->(l) RETURN l.id AS l", id=intent("p1"))
    assert loops == [{"l": "out"}]
    rows = query(store, "MATCH (c:Call) RETURN c.loop AS loop ORDER BY c.id")
    assert [r["loop"] for r in rows] == ["out", "out", "out", "in", "on"]


# --- review round 1 ----------------------------------------------------------------

BAD_LINES = {
    "event is a list": {"v": 1, "event": [], "event_id": "a" * 32, "ts": ts(1)},
    "event is an object": {"v": 1, "event": {"x": 1}, "event_id": "b" * 32, "ts": ts(1)},
    "v is true": {**failed(90, ts(1), "bad", 1, 1), "v": True},
    "gate id ends in a newline": {**failed(91, ts(1), "bad2", 1, 1), "gate": "readme-ko\n"},
    "time out of range": {**failed(92, ts(1), "bad3", 1, 1), "ts": "0001-01-01T00:00:00+01:00"},
    "review intent_ts out of range": review(
        93, ts(1), "bad4", "human", "user", [(FINDING, "x", "P1")],
        intent_ts="0001-01-01T00:00:00+01:00",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_LINES))
def test_a_well_formed_line_of_the_wrong_shape_skips_only_itself(tmp_path, case):
    path = write(tmp_path / "events.jsonl", [BAD_LINES[case], failed(1, ts(2), "good", 1, 1)])
    store = tmp_path / "store"
    _ingest(store, None, path)
    found = set(nodes(store, "Intent"))
    assert intent("good") in found
    assert not found & {intent(p) for p in ("bad", "bad2", "bad3")}


def test_a_failed_call_with_an_unreadable_time_stops_nothing(tmp_path):
    logs = tmp_path / "logs"
    claude(
        logs / "s.jsonl",
        "s",
        [
            prompt("go", "p1"),
            bash("cat a", "cat: a: No such file or directory", ts="not a time"),
            bash("cat b", "cat: b: No such file or directory", ts="2026-12-06T09:00:00.000Z"),
        ],
    )
    store = tmp_path / "store"
    _ingest(store, logs)
    assert intent("p1", session="s") in nodes(store, "Intent")


def test_the_projection_does_not_depend_on_the_order_it_is_given(tmp_path):
    from faildex.eventlog import read_events
    from faildex.projection import project_events

    events = read_events(write(tmp_path / "e.jsonl", _all_events()))
    want = project_events(events)
    for seed in range(5):
        mixed = events[:]
        random.Random(seed).shuffle(mixed)
        assert project_events(mixed) == want


def test_a_failure_caught_then_failing_again_keeps_no_pass_details(tmp_path):
    _, store = _states(
        tmp_path,
        [
            failed(1, ts(1), "g", 1, 1),
            caught(2, ts(2), "g", 2, 2),
            failed(3, ts(3), "g", 3, 2),
            failed(4, ts(1), "k", 1, 1),
            caught(5, ts(2), "k", 2, 2, fixed_paths=()),
        ],
    )
    found = nodes(store, "GateFailure")
    again = found[f"{intent('g')}:{GATE_KEY}"]
    assert again["status"] == "pending"
    assert "runs_to_pass" not in again and "fixed_paths" not in again
    empty = found[f"{intent('k')}:{GATE_KEY}"]
    assert empty["status"] == "caught" and empty["runs_to_pass"] == 2
    assert "fixed_paths" not in empty  # nothing changed on record: null, not ""


@pytest.mark.parametrize("source", ["C:/data/x/log.jsonl", "C:\\x\\log.jsonl:4", "/abs/log.jsonl:3"])
def test_a_persons_review_source_is_checked_whole_for_a_shared_store(tmp_path, source):
    import relate

    from faildex.eventlog import read_events
    from faildex.projection import write as project

    events = read_events(
        write(tmp_path / "e.jsonl", [review(1, ts(1), "a", "human", "user", [(FINDING, "x", "P1")],
                                            source=source)])
    )
    db = relate.connect(str(tmp_path / "shared"))
    with pytest.raises(ValueError, match="local path"):
        project(db, [], None, events)


def test_a_parents_instruction_line_wins_over_the_subagents(tmp_path):
    root = tmp_path / "logs"
    parent = claude(root / f"{SESSION}.jsonl", SESSION,
                    [prompt("from the person", "p1", mode="default"), bash("ls")], entrypoint="cli")
    claude(
        root / SESSION / "subagents" / "agent-a1.jsonl",
        SESSION,
        [prompt("the task the main agent gave", "p1"), bash("make lint", "make: *** No rule to make target 'lint'.  Stop.")],
        agent_id="a1",
    )
    store = tmp_path / "store"
    _ingest(store, root)
    found = nodes(store, "Intent")[intent("p1")]
    assert (found["source_path"], found["sidechain"]) == (str(parent), False)


def test_the_way_of_working_stays_the_instructions_and_calls_follow_the_mode(tmp_path):
    from autolog import permission_mode

    from faildex.loop import config_hash

    logs = tmp_path / "logs"
    claude(
        logs / "s.jsonl",
        "s",
        [
            prompt("go", "p1", mode="default"),
            bash("git status"),
            permission_mode("acceptEdits"),
            bash("cat a", "cat: a: No such file or directory"),
        ],
    )
    store = tmp_path / "store"
    _ingest(store, logs)
    p1 = intent("p1", session="s")
    assert nodes(store, "Intent")[p1]["loop_config"] == config_hash(())
    loops = query(store, "MATCH (i:Intent)-[:WORKED_IN]->(l) RETURN l.id AS l")
    assert loops == [{"l": "in"}]  # the mode when the instruction started
    calls = query(store, "MATCH (c:Call) RETURN c.loop AS loop ORDER BY c.seq")
    assert [c["loop"] for c in calls] == ["in", "on"]
    _ingest(store, logs, None, "--agent-prompt-prefix", "[PM")
    assert nodes(store, "Intent")[p1]["loop_config"] == config_hash(("[PM",))


def test_a_headless_instruction_is_out_of_the_loop(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / "s.jsonl", "s", [prompt("go", "p1", mode="default"),
                                   bash("cat a", "cat: a: No such file or directory")],
           entrypoint="sdk-cli")
    store = tmp_path / "store"
    _ingest(store, logs)
    assert query(store, "MATCH (:Intent)-[:WORKED_IN]->(l) RETURN l.id AS l") == [{"l": "out"}]


def test_trusting_a_finding_gate_twice_leaves_one_promotion(tmp_path):
    _, store = _states(
        tmp_path,
        [
            trusted(1, ts(1), gate="example-recovery", finding=FINDING, replay="reproduced"),
            trusted(2, ts(2), gate="example-recovery", finding=FINDING, replay="none"),
        ],
    )
    rows = query(store, "MATCH (f:Finding)-[r:PROMOTED_TO]->(g:Gate) RETURN f.id AS f, g.id AS g")
    assert rows == [{"f": FINDING, "g": "a1b2c3d4e5f6:example-recovery"}]
    assert nodes(store, "Gate")["a1b2c3d4e5f6:example-recovery"]["replay"] == "none"


def test_many_finding_texts_are_found_in_one_read(tmp_path):
    from faildex.eventlog import finding_texts, read_events

    path = write(
        tmp_path / "events.jsonl",
        [
            review(1, ts(1), "a", "human", "user", [(FINDING, "first\tone\x07", "P1")]),
            review(2, ts(2), "b", "agent", "codex", [(FINDING, "again", "P2"),
                                                     (OTHER_FINDING, "other", "P0")]),
        ],
    )
    want = {
        (f"{1:032x}", FINDING): "first one",
        (f"{2:032x}", FINDING): "again",
        (f"{2:032x}", OTHER_FINDING): "other",
    }
    assert finding_texts(path) == want
    assert finding_texts(read_events(path)) == want


def test_finding_texts_reads_the_file_once(tmp_path, monkeypatch):
    # Review round 2 (U3).
    import builtins

    from faildex import eventlog

    path = write(
        tmp_path / "events.jsonl",
        [review(n, ts(n), f"p{n}", "human", "user", [(FINDING, f"text {n}", "P1")]) for n in range(1, 6)],
    )
    opened = []

    def counting(file, *args, **kwargs):
        opened.append(str(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(eventlog, "open", counting, raising=False)
    assert len(eventlog.finding_texts(path)) == 5
    assert opened == [str(path)]
