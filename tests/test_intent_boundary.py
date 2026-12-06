"""One bad line skips only itself (review round 2, H2, H3, H5, H6). Each bad event line
is put before one good event; each bad transcript value before one good call. The good
one is read and loaded, `faildex ingest` ends with 0, and no text the store holds carries
an unpaired surrogate or a NUL. Synthetic lines only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from autolog import bash, claude, prompt
from eventfix import FINDING, caught, failed, intent, nodes, query, review

from faildex import eventlog
from faildex.cli import main

GOOD = failed(1, "2026-12-06T10:02:00Z", "good", 1, 1)
GOOD_ID = f"{1:032x}"
SURROGATE = "a\ud800b"
FAR = "0001-01-01T00:00:00+01:00"  # a time UTC cannot hold


def _line(obj) -> str:
    return json.dumps(obj, sort_keys=True)  # ensure_ascii keeps a lone surrogate as \ud800


def _bad(eid, prompt_id="bad", **change) -> dict:
    return {**failed(eid, "2026-12-06T10:01:00Z", prompt_id, 1, 1), **change}


def _without_id(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "event_id"}


def _nested(depth: int) -> str:
    return "[" * depth + "]" * depth


_REVIEW = review(80, "2026-12-06T10:01:00Z", "bad", "human", "user", [(FINDING, "say why", "P1")])

# name -> (raw line, whether the bad line's own event is loaded: True, False or None
# when it makes no instruction either way)
EVENT_LINES = {
    "event is a list": (_line({**_bad(10), "event": []}), False),
    "event is an object": (_line({**_bad(11), "event": {"x": 1}}), False),
    "event is a number": (_line({**_bad(12), "event": 5}), False),
    "event is null": (_line({**_bad(13), "event": None}), False),
    "v is true": (_line(_bad(14, v=True)), False),
    "v is 1.0": (_line(_bad(15, v=1.0)), False),
    "v is a string": (_line(_bad(16, v="1")), False),
    "the line is a list": ("[1, 2]", None),
    "the line is a string": ('"gate_failed"', None),
    "the line is a number": ("3", None),
    "a blank line": ("", None),
    "a line of spaces": ("   \t ", None),
    "a line starting with a BOM": ("\ufeff" + _line(_bad(17)), None),
    "no event_id and a surrogate in an unknown field": (
        _line({**_without_id(_bad(18)), "extra": SURROGATE}), True),
    "a surrogate in session_id": (_line(_bad(19, session_id=SURROGATE)), False),
    "a surrogate in sig": (_line(_bad(20, sig=SURROGATE)), False),
    "a surrogate in reviewer": (_line({**_REVIEW, "event_id": "f" * 32, "reviewer": SURROGATE}), False),
    "a surrogate in a finding's text": (
        _line({**_REVIEW, "findings": [{"key": FINDING, "text": SURROGATE, "severity": "P1"}]}), True),
    "a NUL in sig": (_line(_bad(21, sig="a\x00b")), False),
    "a NUL in prompt_id": (_line(_bad(22, prompt_id="bad\x00")), None),
    "a NUL in event_id": (_line(_bad(f"{23:031x}\x00")), None),
    "an unknown field nested 600 deep": (_line(_bad(24))[:-1] + ', "extra": ' + _nested(600) + "}", True),
    "an unknown field nested 600 deep, no event_id": (
        _line(_without_id(_bad(25)))[:-1] + ', "extra": ' + _nested(600) + "}", True),
    "a 10**30 exit_code": (_line(_bad(26, exit_code=10**30)), True),
    "a 10**30 stop_seq": (_line(_bad(27, stop_seq=10**30)), False),
    "a 10**30 runs_to_pass": (
        _line({**caught(28, "2026-12-06T10:01:00Z", "bad", 2, 2), "runs_to_pass": 10**30}), None),
    "a 10**30 round": (
        _line(review(29, "2026-12-06T10:01:00Z", "bad", "agent", "codex", [(FINDING, "x", "P1")],
                     round=10**30)), False),
    "NaN in exit_code": (_line(_bad(30))[:-1] + ', "exit_code": NaN}', True),
    "Infinity in stop_seq": (_line(_without_id(_bad(31)))[:-1] + ', "stop_seq": Infinity}', False),
    "a negative stop_seq": (_line(_bad(32, stop_seq=-1)), False),
    "a negative attempt": (_line(_bad(33, attempt=-1)), True),
    "ts out of range": (_line(_bad(34, ts=FAR)), False),
    "intent_ts out of range": (_line({**_REVIEW, "event_id": "e" * 32, "intent_ts": FAR}), True),
    "findings is not a list": (_line({**_REVIEW, "findings": {"key": FINDING}}), False),
    "a finding is not an object": (_line({**_REVIEW, "findings": [FINDING]}), False),
    "a finding's text is not text": (
        _line({**_REVIEW, "findings": [{"key": FINDING, "text": 5, "severity": "P1"}]}), True),
    # An instruction id that does not split back into the same three parts (R2).
    "prompt_id ends in a colon": (_line(_bad(50, prompt_id="p:")), None),
    "prompt_id holds a colon": (_line(_bad(51, prompt_id="ba:d")), None),
    "agent holds a colon": (_line(_bad(52, agent="claude:code")), False),
    "fixed_paths is not a list": (
        _line({**caught(35, "2026-12-06T10:01:00Z", "bad", 2, 2), "fixed_paths": "README.md"}), None),
    "a fixed path is not text": (
        _line({**caught(36, "2026-12-06T10:01:00Z", "bad", 2, 2), "fixed_paths": [5]}), None),
}


def _clean(value) -> bool:
    """Text the store, the index and a terminal all take as it is."""
    if isinstance(value, str):
        return "\x00" not in value and "\ufffd" not in value
    if isinstance(value, list):
        return all(_clean(v) for v in value)
    return True


def _stored_text_is_clean(store: Path) -> None:
    for row in query(store, "MATCH (n) RETURN properties(n) AS p"):
        for key, value in row["p"].items():
            assert _clean(value), (key, value)


@pytest.mark.parametrize("case", sorted(EVENT_LINES))
def test_a_bad_event_line_skips_only_itself(tmp_path, case):
    raw, bad_loaded = EVENT_LINES[case]
    path = tmp_path / "events.jsonl"
    path.write_text(raw + "\n" + _line(GOOD) + "\n", encoding="utf-8", errors="surrogatepass")
    read = eventlog.read_events(path)
    assert GOOD_ID in {e["event_id"] for e in read}
    for event in read:  # what was read is text the store takes
        for value in event.values():
            if isinstance(value, str):
                value.encode("utf-8")
                assert "\x00" not in value
    store = tmp_path / "store"
    assert main(["ingest", "--events", str(path), "--store", str(store)]) == 0
    found = nodes(store, "Intent")
    assert intent("good") in found
    if bad_loaded is not None:
        assert (intent("bad") in found) is bad_loaded
    _stored_text_is_clean(store)


def test_a_finding_text_that_cannot_be_encoded_is_dropped_and_the_finding_kept(tmp_path):
    raw, _ = EVENT_LINES["a surrogate in a finding's text"]
    path = tmp_path / "events.jsonl"
    path.write_text(raw + "\n", encoding="utf-8")
    assert eventlog.finding_texts(path) == {}
    assert [e["findings"] for e in eventlog.read_events(path)] == [[{"key": FINDING, "severity": "P1"}]]


def test_finding_texts_gives_text_a_terminal_can_print():
    events = [{"event": "review", "event_id": "e1", "findings": [
        {"key": FINDING, "severity": "P1", "text": "keep\ud800this"}]}]
    text = eventlog.finding_texts(events)[("e1", FINDING)]
    text.encode("utf-8")
    assert text.startswith("keep") and text.endswith("this")


def test_whatever_reading_one_line_raises_skips_only_that_line(tmp_path, monkeypatch):
    real = eventlog.clean

    def clean(obj):
        if isinstance(obj, dict) and obj.get("prompt_id") == "bad":
            raise RecursionError("deeper than the stack")
        return real(obj)

    monkeypatch.setattr(eventlog, "clean", clean)
    path = tmp_path / "events.jsonl"
    path.write_text(_line(_bad(40)) + "\n" + _line(GOOD) + "\n", encoding="utf-8")
    assert [e["event_id"] for e in eventlog.read_events(path)] == [GOOD_ID]


def test_a_line_without_event_id_gets_the_same_id_each_time(tmp_path):
    line = _line({**_without_id(_bad(41)), "extra": SURROGATE})
    path = tmp_path / "events.jsonl"
    path.write_text(line + "\n" + line + "\n", encoding="utf-8")
    first = eventlog.read_events(path)
    assert len(first) == 1 and len(first[0]["event_id"]) == 32
    assert eventlog.read_events(path) == first


# --- the transcript side: a bad value of a field this PR reads ----------------------


def _transcript(root: Path, change, first=("cat a", "cat: a: No such file or directory")) -> Path:
    """p1: a failed call whose lines `change` spoils, then p2: a good failed call."""
    path = claude(
        root / "s.jsonl",
        "s",
        [
            prompt("first", "p1", mode="default"),
            bash(*first),
            prompt("second", "p2", mode="auto"),
            bash("cat b", "cat: b: No such file or directory"),
        ],
        entrypoint="cli",
    )
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    p2_mode = [n for n, line in enumerate(lines) if line.get("type") == "permission-mode"][1]
    for line in lines[:p2_mode]:
        change(line)
    path.write_text("".join(_line(line) + "\n" for line in lines), encoding="utf-8")
    return root


def _set(key, value, when=lambda line: True):
    def change(line):
        if key in line and when(line):
            line[key] = value
    return change


def _is_result(line) -> bool:
    content = line.get("message", {}).get("content")
    return isinstance(content, list) and any(b.get("type") == "tool_result" for b in content)


TRANSCRIPT_VALUES = {
    "a failed call's time out of range": _set("timestamp", FAR, _is_result),
    "promptId is not text": _set("promptId", 5),
    "promptId has a surrogate": _set("promptId", SURROGATE),
    "promptId has a NUL": _set("promptId", "p\x001"),
    "permissionMode is not text": _set("permissionMode", ["auto"]),
    "permissionMode has a surrogate": _set("permissionMode", SURROGATE),
    "entrypoint is not text": _set("entrypoint", {"x": 1}),
    "entrypoint has a surrogate": _set("entrypoint", SURROGATE),
    "entrypoint has a NUL": _set("entrypoint", "c\x00li"),
    "promptId ends in a colon": _set("promptId", "p:"),
    "promptId holds a colon": _set("promptId", "p:1"),
    # A hint faildex collects (a zsh glob) on a result whose time UTC cannot hold (R3).
    "a hinted failure's time out of range": _set("timestamp", FAR, _is_result),
}


@pytest.mark.parametrize("case", sorted(TRANSCRIPT_VALUES))
def test_a_bad_transcript_value_stops_nothing(tmp_path, case):
    first = ("ls *.py", "(eval):1: no matches found: *.py") if "hinted" in case else None
    logs = _transcript(tmp_path / "logs", TRANSCRIPT_VALUES[case], *([first] if first else []))
    events = tmp_path / "events.jsonl"
    good = {**failed(1, "2026-12-06T10:02:00Z", "p2", 1, 1), "session_id": "s"}
    events.write_text(_line(good) + "\n", encoding="utf-8")
    store = tmp_path / "store"
    assert main(["ingest", "--claude", str(logs), "--events", str(events), "--store", str(store)]) == 0
    calls = query(store, "MATCH (c:Call) WHERE c.ok = false RETURN c.id AS id ORDER BY id")
    assert len(calls) == 2  # the spoiled one and the good one after it
    p2 = nodes(store, "Intent")[intent("p2", session="s")]
    assert (p2["kind"], p2["permission_mode"], p2["entrypoint"]) == ("typed", "auto", "cli")
    _stored_text_is_clean(store)


def test_a_session_id_that_leaves_no_conversation_id_stops_nothing(tmp_path):
    # A sessionId like "/agent-x" gives an empty conversation id: its instructions have no
    # id that splits back (R2); the calls still load and nothing stops.
    logs = _transcript(tmp_path / "logs", lambda line: None)
    path = logs / "s.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for line in lines:
        if "sessionId" in line:
            line["sessionId"] = "/agent-x"
    path.write_text("".join(_line(line) + "\n" for line in lines), encoding="utf-8")
    store = tmp_path / "store"
    assert main(["ingest", "--claude", str(logs), "--store", str(store)]) == 0
    assert len(query(store, "MATCH (c:Call) WHERE c.ok = false RETURN c.id AS id")) == 2
    assert nodes(store, "Intent") == {}


def test_the_write_skips_an_instruction_id_that_does_not_split(tmp_path):
    import relate

    from faildex.projection import write as project

    db = relate.connect(str(tmp_path / "s"))
    bad = {**failed(1, "2026-12-06T10:01:00Z", "p:", 1, 1)}  # past the reader's check
    good = failed(2, "2026-12-06T10:02:00Z", "good", 1, 1)
    project(db, [], None, [eventlog.clean(good), {**eventlog.clean(good), **bad,
                                                   "event_id": "b" * 32, "ts": bad["ts"]}])
    db.commit()
    ids = {row["i"] for row in db.execute("MATCH (i:Intent) RETURN i.id AS i")}
    assert ids == {intent("good")}
