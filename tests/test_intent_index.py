"""The hook index's `gates` (B9, contract section 11): per gate and signature, the
instructions where that gate failed that way. Synthetic logs and events only."""

import json

import pytest
from eventfix import GATE_KEY, SIG, failed, intent, write
from test_intent_ingest import _events, _ingest, _logs

from faildex import index


def test_the_index_lists_gate_failures_by_signature(tmp_path):
    store = tmp_path / "s"
    _ingest("--claude", _logs(tmp_path / "logs"), "--events", _events(tmp_path / "e.jsonl"),
            "--store", store)
    data = json.loads(index.beside(store).read_text(encoding="utf-8"))
    assert data["version"] == 5  # 5 added `tools`
    rows = data["gates"][GATE_KEY][SIG]
    assert rows == [
        {"intent": intent("p1"), "ts": "2026-12-06T08:00:00Z", "status": "caught",
         "runs_to_pass": 2, "fixed_paths": ["README.ko.md", "docs/a.md"]},
        {"intent": intent("p2"), "ts": "2026-12-06T08:06:00Z", "status": "escaped",
         "runs_to_pass": None, "fixed_paths": []},
        {"intent": intent("p9"), "ts": "2026-12-06T10:05:00Z", "status": "pending",
         "runs_to_pass": None, "fixed_paths": []},
    ]
    loaded = index.load(store)
    assert loaded.gate_records(GATE_KEY, SIG) == rows
    assert loaded.gate_records(GATE_KEY, "nothing like it") == []


def test_an_index_of_version_3_is_stale(tmp_path):
    store = tmp_path / "s"
    _ingest("--claude", _logs(tmp_path / "logs"), "--store", store)
    path = index.beside(store)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["gates"] == {}
    assert index.load(store) is not None
    data["version"] = 3
    del data["gates"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert index.load(store) is None


def test_the_index_keeps_the_50_latest_per_signature(tmp_path):
    events = [failed(n, f"2026-12-0{1 + n % 5}T10:00:00Z", f"q{n:03d}", 1, 1) for n in range(1, 61)]
    store = tmp_path / "s"
    _ingest("--events", write(tmp_path / "e.jsonl", events), "--store", store)
    rows = json.loads(index.beside(store).read_text(encoding="utf-8"))["gates"][GATE_KEY][SIG]
    assert len(rows) == 50
    keys = [(r["ts"], r["intent"]) for r in rows]
    assert keys == sorted(keys)
    every = sorted((e["ts"], intent(e["prompt_id"])) for e in events)
    assert keys == every[-50:]




@pytest.mark.parametrize(
    "gates",
    [
        {GATE_KEY: []},
        {GATE_KEY: {SIG: {"not": "a list"}}},
        {GATE_KEY: {SIG: [{"intent": "x"}]}},
        {GATE_KEY: {SIG: [{"intent": "x", "ts": 3, "status": "caught", "runs_to_pass": 2,
                           "fixed_paths": []}]}},
        {GATE_KEY: {SIG: [{"intent": "x", "ts": None, "status": "caught", "runs_to_pass": "2",
                           "fixed_paths": []}]}},
        {GATE_KEY: {SIG: [{"intent": "x", "ts": None, "status": "caught", "runs_to_pass": 2,
                           "fixed_paths": "README.md"}]}},
        # A key that may be null must still be there (review round 2, H4).
        {GATE_KEY: {SIG: [{"intent": "x", "status": "caught", "runs_to_pass": 2, "fixed_paths": []}]}},
        {GATE_KEY: {SIG: [{"intent": "x", "ts": None, "status": "caught", "fixed_paths": []}]}},
    ],
)
def test_a_damaged_gates_entry_says_so_one_way(gates):
    loaded = index.Index({"commands": {}, "shell": {}, "gates": gates})
    with pytest.raises(ValueError, match="damaged index entry"):
        loaded.gate_records(GATE_KEY, SIG)
