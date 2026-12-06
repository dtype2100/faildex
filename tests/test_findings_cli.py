"""`faildex findings`: every Finding in the store with its words (from the event log only),
how many instructions people raised it in, agent reviews, and its gate (contract section 10).
Hand-written events in the contract's shape; invented data only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from eventfix import FINDING as KEY
from eventfix import GATE, PROJECT, review, snapshot, trusted, write
from eventfix import OTHER_FINDING as OTHER
from gatekit import gate_entry, init_repo, write_gates

from faildex.cli import main

WORDS = "Quokka-lantern: the example has no recovery"


def ingest(tmp_path, capsys, events: list) -> tuple[Path, Path]:
    log = write(tmp_path / "events.jsonl", events)
    store = tmp_path / "store"
    assert main(["ingest", "--events", str(log), "--store", str(store)]) == 0
    capsys.readouterr()
    return log, store


def findings(capsys, store: Path, log: Path, *extra: str) -> tuple[int, str]:
    code = main(["findings", "--store", str(store), "--events", str(log), *extra])
    return code, capsys.readouterr().out


def as_json(capsys, store, log) -> dict:
    code, out = findings(capsys, store, log, "--json")
    assert code == 0
    return {row["key"]: row for row in json.loads(out)["findings"]}


def human(n: int, day: int, key: str = KEY, text: str | None = WORDS, severity="correction"):
    ts = f"2026-12-0{day}T10:00:00Z"
    return review(n, ts, f"p{n}", "human", "user", [(key, text, severity)])


def test_one_instruction_is_not_a_candidate_and_the_words_come_from_the_log(tmp_path, capsys):
    log, store = ingest(tmp_path, capsys, [human(1, 1)])
    row = as_json(capsys, store, log)[KEY]
    assert row["text"] == WORDS and row["human_instructions"] == 1 and row["agent_reviews"] == 0
    assert not row["candidate"] and not row["gap"] and row["gate"]["state"] == "none"
    assert row["first_seen"] == row["last_seen"] == "2026-12-01T10:00:00Z"
    assert "Quokka" not in json.dumps(snapshot(store))  # the graph holds the key, not the words
    code, out = findings(capsys, store, log)
    assert code == 0 and WORDS in out and "gate candidate" not in out


def test_two_instructions_make_a_candidate(tmp_path, capsys):
    log, store = ingest(tmp_path, capsys, [human(1, 1), human(2, 3, severity="P1")])
    row = as_json(capsys, store, log)[KEY]
    assert row["human_instructions"] == 2 and row["candidate"] and not row["gap"]
    assert row["severity"] == "P1"
    assert row["first_seen"] == "2026-12-01T10:00:00Z" and row["last_seen"] == "2026-12-03T10:00:00Z"
    out = findings(capsys, store, log)[1]
    assert "[gate candidate]" in out and f"finding {KEY}" in out


def test_agent_reviews_alone_make_no_candidate(tmp_path, capsys):
    events = [
        review(1, "2026-12-01T10:00:00Z", "p1", "agent", "codex", [(KEY, WORDS, "P1")], round=1),
        review(2, "2026-12-02T10:00:00Z", "p2", "agent", "codex", [(KEY, None, "P1")], round=1),
        review(3, "2026-12-02T11:00:00Z", "p2", "agent", "codex", [(KEY, None, "P1")], round=2),
    ]
    log, store = ingest(tmp_path, capsys, events)
    row = as_json(capsys, store, log)[KEY]
    assert row["agent_reviews"] == 3 and row["human_instructions"] == 0
    assert not row["candidate"] and row["text"] == WORDS


def test_a_finding_raised_again_after_adoption_is_a_gap(tmp_path, capsys):
    adopted = trusted(9, "2026-12-03T12:00:00Z", gate="example", finding=KEY, replay="reproduced")
    before = [human(1, 1), human(2, 2), adopted]
    log, store = ingest(tmp_path, capsys, before)
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"] == {
        "state": "adopted",
        "gates": ["example"],
        "replay": "reproduced",
        "adopted_at": "2026-12-03T12:00:00Z",
        "checked": False,  # run outside the gate's project: shown from the record
    }
    assert not row["candidate"] and not row["gap"]

    log, store = ingest(tmp_path, capsys, [*before, human(3, 4)])
    row = as_json(capsys, store, log)[KEY]
    assert row["gap"] and not row["candidate"] and row["human_instructions"] == 3
    out = findings(capsys, store, log)[1]
    assert "[gate gap]" in out and "adopt it again" in out


def test_gaps_and_candidates_come_first(tmp_path, capsys):
    events = [human(1, 1, key=OTHER, text="Something else"), human(2, 1), human(3, 2)]
    log, store = ingest(tmp_path, capsys, events)
    out = findings(capsys, store, log, "--json")[1]
    assert [row["key"] for row in json.loads(out)["findings"]] == [KEY, OTHER]


def test_a_gate_in_the_gate_file_that_is_not_trusted_is_proposed(tmp_path, capsys, monkeypatch):
    root = init_repo(tmp_path / "repo")
    write_gates(
        root,
        [gate_entry("example", "gates/example.py", origin="finding", finding=KEY)],
        {"gates/example.py": "# gate: always passes\n"},
    )
    monkeypatch.chdir(root)
    log, store = ingest(tmp_path, capsys, [human(1, 1)])
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "proposed" and row["gate"]["gates"] == ["example"]
    out = findings(capsys, store, log)[1]
    assert "proposed (example)" in out


def test_without_the_event_log_only_the_key_shows(tmp_path, capsys):
    store = ingest(tmp_path, capsys, [human(1, 1)])[1]
    code, out = findings(capsys, store, tmp_path / "gone.jsonl")
    assert code == 0 and KEY in out and "no longer has its words" in out


def test_a_store_without_findings_and_no_store(tmp_path, capsys):
    other = trusted(1, "2026-12-01T10:00:00Z", gate=GATE)
    log, store = ingest(tmp_path, capsys, [other])
    code, out = findings(capsys, store, log)
    assert code == 0 and "No findings" in out
    code, out = findings(capsys, tmp_path / "nothing", log)
    assert code == 1 and out.startswith("error: ")


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_both_languages_print(tmp_path, capsys, lang):
    log, store = ingest(tmp_path, capsys, [human(1, 1), human(2, 2)])
    code = main(["--lang", lang, "findings", "--store", str(store), "--events", str(log)])
    out = capsys.readouterr().out
    mark = "gate candidate" if lang == "en" else "게이트 후보"
    assert code == 0 and KEY in out and f"[{mark}]" in out and PROJECT not in out


# M5: an adopted gate counts only while it is trusted as it is now ------------------------


def adopted_repo(tmp_path, monkeypatch, capsys):
    """A repository whose finding gate for KEY was adopted (library path), two people's
    findings in the default event log, and a store that holds them all."""
    from faildex import events as ev
    from faildex import gate as gates
    from faildex.gatecli import trust

    root = init_repo(tmp_path / "repo")
    write_gates(
        root,
        [gate_entry("example", "gates/example.py", origin="finding", finding=KEY)],
        {"gates/example.py": "# gate: always passes\n"},
    )
    monkeypatch.chdir(root)
    log = Path.home() / ".faildex" / "events.jsonl"
    for event in (human(1, 1), human(2, 2)):
        ev.append(event, log)
    trust(root, gates.load(root)[0], replay="reproduced", replayed=1, adoption_id="0badf00d")
    store = tmp_path / "store"
    assert main(["ingest", "--events", str(log), "--store", str(store)]) == 0
    capsys.readouterr()
    return root, log, store


def test_an_adopted_gate_whose_files_changed_is_not_counted_as_adopted(tmp_path, capsys, monkeypatch):
    root, log, store = adopted_repo(tmp_path, monkeypatch, capsys)
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "adopted" and not row["candidate"]
    (root / "gates/example.py").write_text("# gate: always passes, edited\n", encoding="utf-8")
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "changed" and row["gate"]["gates"] == ["example"]
    assert row["candidate"] and not row["gap"]
    out = findings(capsys, store, log)[1]
    assert "changed since adoption" in out and "faildex gate adopt example" in out


def test_outside_the_project_the_adoption_on_record_is_shown_unchecked(tmp_path, capsys, monkeypatch):
    _, log, store = adopted_repo(tmp_path, monkeypatch, capsys)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "adopted" and row["gate"]["checked"] is False
    assert "not checked" in findings(capsys, store, log)[1]


# M9: which words are shown ---------------------------------------------------------------


def test_the_words_shown_are_the_earliest_reviews_not_the_smallest_id(tmp_path, capsys):
    early = review("f" * 32, "2026-12-01T10:00:00Z", "p1", "human", "user", [(KEY, "Early words", "correction")])
    late = review("0" * 32, "2026-12-02T10:00:00Z", "p2", "human", "user", [(KEY, "late words", "correction")])
    log, store = ingest(tmp_path, capsys, [late, early])
    assert as_json(capsys, store, log)[KEY]["text"] == "Early words"


def test_without_the_first_events_words_the_earliest_remaining_ones_show(tmp_path, capsys):
    first = review("f" * 32, "2026-12-01T10:00:00Z", "p1", "human", "user", [(KEY, None, "correction")])
    second = review("e" * 32, "2026-12-02T10:00:00Z", "p2", "human", "user", [(KEY, "Second words", "correction")])
    third = review("0" * 32, "2026-12-03T10:00:00Z", "p3", "human", "user", [(KEY, "third words", "correction")])
    log, store = ingest(tmp_path, capsys, [third, second, first])
    assert as_json(capsys, store, log)[KEY]["text"] == "Second words"


def test_gate_adopt_shows_the_same_words_as_findings(tmp_path, capsys, monkeypatch):
    early = review("f" * 32, "2026-12-01T10:00:00Z", "p1", "human", "user", [(KEY, "Early words", "correction")])
    late = review("0" * 32, "2026-12-02T10:00:00Z", "p2", "human", "user", [(KEY, "late words", "correction")])
    log = write(Path.home() / ".faildex" / "events.jsonl", [late, early])
    root = init_repo(tmp_path / "repo")
    write_gates(
        root,
        [gate_entry("example", "gates/example.py", origin="finding", finding=KEY)],
        {"gates/example.py": "# gate: always passes\n"},
    )
    monkeypatch.chdir(root)
    main(["gate", "adopt", "example", "--events", str(log)])
    assert f"from finding {KEY}: Early words" in capsys.readouterr().out


# Q3: in its own repository, a gate file that is gone or broken means no gate runs ---------


@pytest.mark.parametrize("damage", ["deleted", "broken"])
def test_an_adopted_gate_whose_gate_file_is_gone_or_broken_is_changed(
    tmp_path, capsys, monkeypatch, damage
):
    from faildex import gate as gates

    root, log, store = adopted_repo(tmp_path, monkeypatch, capsys)
    target = root / gates.GATES_FILE
    if damage == "deleted":
        target.unlink()
    else:
        target.write_text("{not json", encoding="utf-8")
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "changed" and row["gate"]["checked"] is True
    assert row["candidate"] and not row["gap"]
    assert "changed since adoption" in findings(capsys, store, log)[1]


# A console that cannot show a finding's words ----------------------------------------------


def test_findings_on_a_console_that_cannot_show_the_words(tmp_path, capsys, monkeypatch):
    import io
    import sys

    log, store = ingest(tmp_path, capsys, [human(1, 1, text="한글 지적"), human(2, 2)])
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    assert main(["findings", "--store", str(store), "--events", str(log)]) == 0
    assert main(["findings", "--store", str(store), "--events", str(log), "--json"]) == 0
    out.flush()
    text = out.buffer.getvalue().decode("cp1252")
    shown, _, raw = text.partition("{")
    assert KEY in shown
    rows = json.loads("{" + raw)["findings"]  # still JSON, and the words come back whole
    assert rows[0]["text"] == "한글 지적"


@pytest.mark.parametrize(
    "encoding, words",
    [("shift_jis", "値段は¥100"), ("cp932", "波ダッシュ〜")],
    ids=["shift_jis yen", "cp932 wave dash"],
)
def test_findings_json_on_a_console_that_is_not_utf8_keeps_the_words_exact(
    tmp_path, capsys, monkeypatch, encoding, words
):
    """These consoles can encode the words, but not back to the same characters (¥ is
    the backslash byte in Shift_JIS; 〜 comes back as ～ in CP932): JSON escapes them."""
    import io
    import sys

    log, store = ingest(tmp_path, capsys, [human(1, 1, text=words)])
    out = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    monkeypatch.setattr(sys, "stdout", out)
    assert main(["findings", "--store", str(store), "--events", str(log), "--json"]) == 0
    out.flush()
    raw = out.buffer.getvalue()
    assert raw.isascii()  # only \u escapes: the same in every encoding
    assert json.loads(raw.decode(encoding))["findings"][0]["text"] == words


# An adopted gate that no longer comes from the finding ------------------------------------


def test_a_gate_turned_into_a_project_gate_is_no_longer_the_findings(tmp_path, capsys, monkeypatch):
    from faildex import gate as gates
    from faildex.gatecli import trust

    root, log, store = adopted_repo(tmp_path, monkeypatch, capsys)
    write_gates(
        root,
        [gate_entry("example", "gates/example.py")],  # same id, origin project now
        {"gates/example.py": "# gate: always passes\n"},
    )
    trust(root, gates.load(root)[0])  # trusted as a project gate; the store is not reloaded
    capsys.readouterr()
    row = as_json(capsys, store, log)[KEY]
    assert row["gate"]["state"] == "changed" and row["candidate"]
