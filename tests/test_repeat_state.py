"""The repeat state under one lock, its outbox and its recovery (contract v5.3 T; C2).

A process stopped at a save point is played by `repeat._boundary` raising Killed (not an
Exception, so nothing in faildex catches it, as nothing catches a kill). The next process
that takes `repeat.lock` must finish the work: the index line, the events, the change to
repeat.json. Two processes at once are real processes of this Python, in the test's home.
Every prompt is invented.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from faildex import eventlog, repeat
from faildex import events as ev
from faildex import review as rv

SUMMARY = "핵심 요약."
KEY = repeat.sentence_key(SUMMARY)
FINDING = rv.finding_key("핵심요약")


@pytest.fixture(autouse=True)
def _note_on(monkeypatch):
    """These cases test the note and its ask step, off by default since intent-v3 F3
    (test_corrections.py covers the default): turned on as `repeat_note` "ask" does."""
    monkeypatch.setenv("FAILDEX_REPEAT_NOTE", "ask")


class Killed(BaseException):
    pass


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def ups(cwd, text, session="sess-a", prompt="p-1"):
    return {"session_id": session, "prompt_id": prompt, "hook_event_name": "UserPromptSubmit",
            "cwd": str(cwd), "prompt": text}


def log_path():
    return Path.home() / ".faildex" / "events.jsonl"


def loaded(name):
    """The events of a kind as the log reader loads them: one per event id, and only
    those that pass its checks (contract v5.3 U)."""
    return [e for e in eventlog.read_events(log_path()) if e["event"] == name]


def intents():
    rows = repeat.read_index()
    return sorted(row["intent"] for row in rows)


def kill_at(monkeypatch, point):
    def stop(where):
        if where == point:
            raise Killed(where)

    monkeypatch.setattr(repeat, "_boundary", stop)


def revive(monkeypatch):
    monkeypatch.setattr(repeat, "_boundary", lambda where: None)


# The hook stopped at each save point --------------------------------------------------------


@pytest.mark.parametrize("point", ["outbox", "index", "unlocked", "sent"])
def test_a_hook_stopped_at_a_save_point_is_finished_by_the_next(work, monkeypatch, point):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    kill_at(monkeypatch, point)
    with pytest.raises(Killed):
        repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    revive(monkeypatch)
    assert repeat.outbox_path().exists()  # the entry waits there
    repeat.on_prompt(ups(work, "다른 지시", prompt="p-3"))  # the next instruction replays it
    assert intents() == ["claude-code:sess-a:p-1", "claude-code:sess-a:p-2", "claude-code:sess-a:p-3"]
    (event,) = loaded("prompt_repeat")
    assert event["intent"] == "claude-code:sess-a:p-2"
    assert not repeat.outbox_path().exists()


def test_the_same_instruction_after_a_stop_is_not_noted_twice(work, monkeypatch):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    kill_at(monkeypatch, "index")
    with pytest.raises(Killed):
        repeat.on_prompt(ups(work, SUMMARY, prompt="p-2"))
    revive(monkeypatch)
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")) == ""  # the hook called again
    assert len(loaded("prompt_repeat")) == 1
    assert intents().count("claude-code:sess-a:p-2") == 1


def test_an_outbox_entry_cut_short_is_skipped(work):
    repeat.outbox_path().parent.mkdir(parents=True, exist_ok=True)
    repeat.outbox_path().write_bytes(b'{"v": 1, "id": "abc", "index": [{"key"')  # a torn line
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")).startswith("[faildex repeat]")
    assert len(loaded("prompt_repeat")) == 1
    assert not repeat.outbox_path().exists()


def test_an_index_line_cut_short_is_skipped(work):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    with repeat.index_path().open("ab") as handle:
        handle.write(b'{"v": 1, "key": "0123')  # a kill in the middle of a write
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")).startswith("[faildex repeat]")
    assert intents() == ["claude-code:sess-a:p-1", "claude-code:sess-a:p-2"]


# confirm and ignore stopped at each save point ----------------------------------------------


@pytest.mark.parametrize("point", ["outbox", "settings", "unlocked", "sent"])
def test_a_confirm_stopped_at_a_save_point_is_finished_by_the_next(work, monkeypatch, point):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    repeat.on_prompt(ups(work, SUMMARY, session="sess-b", prompt="p-1"))
    kill_at(monkeypatch, point)
    with pytest.raises(Killed):
        repeat.confirm(KEY, "핵심요약")
    revive(monkeypatch)
    repeat.on_prompt(ups(work, "다른 지시", prompt="p-9"))
    assert repeat.settings()["confirmed"] == {KEY: FINDING}
    assert sorted(e["intent"] for e in loaded("review")) == [
        "claude-code:sess-a:p-1", "claude-code:sess-b:p-1"]
    assert not repeat.outbox_path().exists()
    # and the next instruction of the key gets its review at once
    repeat.on_prompt(ups(work, SUMMARY, session="sess-c", prompt="p-1"))
    assert len(loaded("review")) == 3


@pytest.mark.parametrize("point", ["outbox", "settings"])
def test_an_ignore_stopped_at_a_save_point_is_finished_by_the_next(work, monkeypatch, point):
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    kill_at(monkeypatch, point)
    with pytest.raises(Killed):
        repeat.ignore(KEY)
    revive(monkeypatch)
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")) == ""  # replayed first
    assert repeat.settings()["ignore"] == [KEY]
    assert loaded("prompt_repeat") == []


def test_changes_to_repeat_json_are_replayed_in_their_order(work, monkeypatch):
    """A confirm whose reviews wait (the log is busy) and an ignore after it: the ignore
    stays in the outbox behind it, so a replay ends ignored, not confirmed."""
    repeat.on_prompt(ups(work, SUMMARY, prompt="p-1"))
    log_path().parent.mkdir(parents=True, exist_ok=True)
    with ev.locked(ev.lock_beside(log_path()), 30), monkeypatch.context() as short:
        short.setattr(ev, "LOCK_WAIT", 0.05)  # (never monkeypatch.undo(): it gives HOME back)
        done = repeat.confirm(KEY, "핵심요약")
        assert (done.written, done.waiting) == (0, 1)
        assert repeat.ignore(KEY) is True
    kinds = [sorted(e) for e in map(json.loads, repeat.outbox_path().read_text().splitlines())]
    assert kinds == [["events", "id", "settings", "v"], ["id", "settings", "v"]]
    assert repeat.on_prompt(ups(work, SUMMARY, prompt="p-2")) == ""  # replay, then ignored
    data = repeat.settings()
    assert (data["ignore"], data["confirmed"]) == ([KEY], {})
    assert len(loaded("review")) == 1  # the confirm's review was still sent
    assert not repeat.outbox_path().exists()


# Two processes at once ---------------------------------------------------------------------

RUN = textwrap.dedent(
    """
    import json, sys
    from faildex import repeat
    repeat.LOCK_WAIT = 20.0
    job = json.loads(sys.argv[1])
    if job["do"] == "prompts":
        for prompt in job["prompts"]:
            repeat.on_prompt(prompt, budget=60.0)
    else:
        repeat.confirm(job["key"], job["text"])
    """
)


def _together(jobs):
    env = {**os.environ, "FAILDEX_REPEAT": "1", "PYTHONIOENCODING": "utf-8"}
    procs = [
        subprocess.Popen([sys.executable, "-c", RUN, json.dumps(job, ensure_ascii=False)], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for job in jobs
    ]
    for proc in procs:
        _out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err.decode("utf-8", "replace")


def test_two_sessions_at_once_index_every_instruction_once(work):
    jobs = [
        {"do": "prompts", "prompts": [ups(work, SUMMARY, session=s, prompt=f"p-{n}") for n in range(8)]}
        for s in ("sess-a", "sess-b")
    ]
    _together(jobs)
    assert len(intents()) == 16 and len(set(intents())) == 16
    assert len(loaded("prompt_repeat")) == 15  # every instruction but the very first
    assert not repeat.outbox_path().exists()


def test_two_confirms_at_once_write_each_review_once(work):
    for n in range(5):
        repeat.on_prompt(ups(work, SUMMARY, session=f"sess-{n % 2}", prompt=f"p-{n}"))
    job = {"do": "confirm", "key": KEY, "text": "핵심요약"}
    _together([job, job])
    reviews = loaded("review")
    assert len(reviews) == 5 and len({e["intent"] for e in reviews}) == 5
    assert repeat.settings()["confirmed"] == {KEY: FINDING}
    json.loads(repeat.settings_path().read_text(encoding="utf-8"))  # whole JSON
    assert not repeat.outbox_path().exists()
