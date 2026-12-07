"""K3 (PR #82 round 3, agy P2-2): the small files of faildex's own that the prompt and
Stop hooks read (repeat.json, config.json, report-gates.json, the requirement list) are
read as `gate.read_json` reads: never more than their limit, and a FIFO in their place
makes no hook wait. The sweep of old lists stops at its deadline.

Every file is in the test's own home.
"""

import json
import os
import threading
import time
from pathlib import Path

import pytest

from faildex import asks, repeat

FINDING = "0123456789abcdef"


def _home() -> Path:
    folder = Path.home() / ".faildex"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _soon(call):
    """`call()` in a thread that may not finish (a FIFO read blocks): its result, or a
    failure when it is still waiting after 5 seconds."""
    got = {}
    thread = threading.Thread(target=lambda: got.setdefault("v", call()), daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "it waited on the FIFO"
    return got["v"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs here")
def test_a_fifo_in_place_of_each_file_makes_no_hook_wait(tmp_path):
    home = _home()
    for name in ("repeat.json", "config.json", "report-gates.json"):
        os.mkfifo(home / name)
    listed = tmp_path / "list.json"
    os.mkfifo(listed)
    assert _soon(repeat.settings) == {"ignore": [], "confirmed": {}}
    assert _soon(repeat.agent_prefixes) == ()
    assert _soon(lambda: repeat.gap_gate(FINDING, None)) is None
    assert _soon(lambda: asks.read_items(listed)) is None
    assert _soon(lambda: asks.digest(listed)) is None


def test_a_report_gate_file_past_the_limit_names_no_gate():
    home = _home()
    gates = {"gates": [{"id": "summary-first", "finding": FINDING}]}
    (home / "report-gates.json").write_text(json.dumps(gates), encoding="utf-8")
    assert repeat.gap_gate(FINDING, None) == "user:summary-first"
    padded = json.dumps(gates)[:-1] + ', "pad": "' + "x" * repeat.CONFIG_LIMIT + '"}'
    (home / "report-gates.json").write_text(padded, encoding="utf-8")
    assert repeat.gap_gate(FINDING, None) is None


def test_a_bom_and_the_limits_still_read_as_before(tmp_path):
    home = _home()
    (home / "repeat.json").write_text(
        json.dumps({"ignore": ["x"], "confirmed": {}}), encoding="utf-8-sig"
    )
    assert repeat.settings()["ignore"] == ["x"]
    listed = tmp_path / "list.json"
    listed.write_text(json.dumps({"items": [{"id": "R1"}]}), encoding="utf-8-sig")
    assert asks.read_items(listed) == [{"id": "R1"}]
    listed.write_bytes(b" " * (asks.LIST_LIMIT + 1))
    assert asks.digest(listed) == "too-big" and asks.read_items(listed) is None


def test_the_sweep_stops_at_its_deadline():
    old = time.time() - (asks.KEEP_DAYS + 1) * 86400
    for n in range(3):
        path = asks.list_path(f"s-{n}", "p-1")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (old, old))
    assert asks.sweep(deadline=time.monotonic() - 1) == 0  # past it: nothing done
    assert asks.sweep(deadline=time.monotonic() + 60) == 3
