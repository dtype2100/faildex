"""Appending to the event log: whole lines, under a lock, from several processes (A10)."""

import json
import subprocess
import sys

import pytest

from faildex import events as ev


def test_a_line_is_never_glued_to_a_cut_off_one(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"v":1,"event":"cut', encoding="utf-8")
    ev.append(ev.event("gate_trusted", gate="g"), path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == '{"v":1,"event":"cut'
    assert json.loads(lines[1])["gate"] == "g"
    assert (tmp_path / ".events.jsonl.lock").exists()


WRITER = """# appends events from another process
import sys
from pathlib import Path
from faildex import events as ev
for n in range(int(sys.argv[2])):
    ev.append(ev.event("gate_trusted", gate=sys.argv[3], n=n, pad="x" * 3000), Path(sys.argv[1]))
"""


def test_two_processes_writing_at_once_leave_whole_lines(tmp_path):
    path = tmp_path / "events.jsonl"
    script = tmp_path / "writer.py"
    script.write_text(WRITER, encoding="utf-8")
    writers = [
        subprocess.Popen([sys.executable, str(script), str(path), "200", name])
        for name in ("a", "b")
    ]
    assert [w.wait(timeout=120) for w in writers] == [0, 0]
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 400
    assert sorted(e["n"] for e in lines if e["gate"] == "a") == list(range(200))
    assert len({e["event_id"] for e in lines}) == 400


def test_a_busy_lock_gives_up_after_the_wait(tmp_path):
    from faildex.locks import held

    path = tmp_path / "events.jsonl"
    with held(ev.lock_beside(path)), pytest.raises(ev.LockBusy):
        ev.append(ev.event("gate_trusted"), path, wait=0.2)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_event_log_is_made_for_its_owner_only(tmp_path):
    import stat

    path = tmp_path / "events.jsonl"
    ev.append(ev.event("gate_trusted"), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
