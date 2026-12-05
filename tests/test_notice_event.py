"""The `notice` event: written only when a notice after a failed call went out (A9)."""

import io
import json
import sys
from pathlib import Path

from test_post_failure import SPEAKS, _failed, seeded  # noqa: F401 - seeded is a fixture

from faildex import refresh
from faildex.cli import main


def _hook(monkeypatch, capsys, raw, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert main(["hook", *args]) == 0
    return capsys.readouterr().out


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_a_notice_given_adds_one_notice_event(seeded, monkeypatch, capsys, tmp_path):  # noqa: F811
    log = tmp_path / "hook.jsonl"
    log_off = tmp_path / "hook-off.jsonl"
    events = tmp_path / "events.jsonl"
    raw = json.dumps({**json.loads(SPEAKS), "prompt_id": "p-1", "permission_mode": "auto"})
    noted = []
    monkeypatch.setattr(refresh, "note", lambda store, every: noted.append(store))
    with_event = _hook(
        monkeypatch, capsys, raw, "--store", str(seeded), "--log", str(log),
        "--events", str(events), "--refresh-every", "200",
    )
    # the same call writing its event nowhere (a folder is not a file): same stdout
    without = _hook(
        monkeypatch, capsys, raw, "--store", str(seeded), "--log", str(log_off),
        "--events", str(tmp_path), "--refresh-every", "200",
    )
    assert with_event and with_event == without
    strip = [{k: v for k, v in e.items() if k != "ts"} for e in _lines(log)]
    assert strip == [{k: v for k, v in e.items() if k != "ts"} for e in _lines(log_off)]
    assert set(_lines(log)[0]) == {"ts", "command", "warnings", "event"}
    (notice,) = _lines(events)
    assert set(notice) == {"v", "event", "event_id", "ts", "agent", "session_id", "prompt_id",
                           "permission_mode", "tool_use_id"}
    assert (notice["event"], notice["tool_use_id"], notice["prompt_id"]) == ("notice", "toolu_now", "p-1")
    assert notice["agent"] == "claude-code" and notice["permission_mode"] == "auto"
    assert len(notice["event_id"]) == 32
    assert noted == [seeded, seeded]  # --refresh-every still counts the failures only


def test_no_notice_no_event(seeded, monkeypatch, capsys, tmp_path):  # noqa: F811
    events = tmp_path / "events.jsonl"
    quiet = _failed("ls", "ls: cannot access 'x': No such file or directory")
    assert _hook(monkeypatch, capsys, quiet, "--store", str(seeded), "--events", str(events)) == ""
    raw = json.dumps({k: v for k, v in json.loads(SPEAKS).items() if k != "tool_use_id"})
    assert _hook(monkeypatch, capsys, raw, "--store", str(seeded), "--events", str(events))
    assert not events.exists()  # a notice, but no tool_use_id to tie it to


def test_the_default_event_log_is_in_the_home_folder(seeded, monkeypatch, capsys):  # noqa: F811
    assert _hook(monkeypatch, capsys, SPEAKS, "--store", str(seeded))
    assert [e["event"] for e in _lines(Path.home() / ".faildex" / "events.jsonl")] == ["notice"]
