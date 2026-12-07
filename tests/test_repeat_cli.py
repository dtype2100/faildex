"""`faildex findings --scan-prompts` and `faildex repeat confirm|ignore` (contract v5.2
sections 2 and K; W1-9). Every log here is a synthetic Claude Code log in the test's home.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from faildex import repeat
from faildex import review as rv
from faildex.cli import main

WORDS = "핵심 요약을 맨 앞에 써 주세요"


def _ts(days_ago: float) -> str:
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _log(folder: str, session: str, prompts, cwd="/work/project"):
    """One conversation: (prompt id, text, days ago[, extra fields]) each."""
    where = Path.home() / ".claude" / "projects" / folder
    where.mkdir(parents=True, exist_ok=True)
    lines = []
    for pid, text, days, *extra in prompts:
        line = {"type": "user", "sessionId": session, "promptId": pid, "cwd": cwd,
                "timestamp": _ts(days), "message": {"role": "user", "content": text}}
        line.update(*extra)
        lines.append(line)
        lines.append({"type": "assistant", "sessionId": session, "timestamp": _ts(days),
                      "message": {"content": [{"type": "text", "text": "ok"}]}})
    (where / f"{session}.jsonl").write_text(
        "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n", encoding="utf-8")


@pytest.fixture
def logs(monkeypatch):
    monkeypatch.setattr(repeat, "temp_roots", lambda: [Path("/scratch")])
    _log("-work-project", "s-1", [("p-1", WORDS, 1), ("p-2", "진행", 1), ("p-3", "a one-off ask", 1)])
    _log("-work-project", "s-2", [("p-1", "핵심요약을 맨 앞에 써 주세요!", 2),
                                  ("p-2", "<command-name>/clear</command-name>", 2),
                                  ("p-3", WORDS, 2, {"isMeta": True})])
    _log("-work-other", "s-3", [("p-1", WORDS, 3)], cwd="/scratch/run")  # a temporary folder
    _log("-work-project", "s-4", [("p-1", WORDS, 40)])  # older than 30 days


def test_scan_lists_the_repeats_and_writes_keys_only(logs, capsys):
    assert main(["findings", "--scan-prompts"]) == 0
    out = capsys.readouterr().out
    key = repeat.sentence_key(WORDS)
    assert "Read 3 new instruction(s) of the last 30 day(s)" in out
    assert f"{key}  2 instruction(s), 2 conversation(s)" in out
    assert f"  {WORDS}" in out  # on the screen
    assert "a one-off ask" not in out  # sent once
    raw = repeat.index_path().read_text(encoding="utf-8")
    for words in ("핵심", "요약", "one-off", "진행"):
        assert words not in raw  # never in the index
    intents = sorted(json.loads(line)["intent"] for line in raw.splitlines())
    assert intents == ["claude-code:s-1:p-1", "claude-code:s-1:p-3", "claude-code:s-2:p-1"]


def test_scan_twice_writes_nothing_new_and_days_widens_it(logs, capsys):
    main(["findings", "--scan-prompts"])
    assert main(["findings", "--scan-prompts"]) == 0
    assert "Read 0 new instruction(s)" in capsys.readouterr().out
    assert main(["findings", "--scan-prompts", "--days", "60"]) == 0
    out = capsys.readouterr().out
    assert "Read 1 new instruction(s) of the last 60 day(s)" in out
    assert "3 instruction(s), 3 conversation(s)" in out


def test_scan_with_no_logs_and_bad_days(capsys):
    assert main(["findings", "--scan-prompts"]) == 0
    assert "No request was sent in two or more instructions." in capsys.readouterr().out
    assert main(["findings", "--scan-prompts", "--days", "0"]) == 2


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--scenario"], "cannot be used with --scenario"),
        (["--json"], "cannot be used with --json"),
        (["--store", "elsewhere"], "cannot be used with --store"),
        (["--json", "--scenario"], "cannot be used with --scenario, --json"),
        (["--days", "3651"], "--days must be 1 to 3650"),
        (["--days", str(10**12)], "--days must be 1 to 3650"),
    ],
)
def test_scan_refuses_options_it_would_leave_out_and_too_many_days(capsys, argv, said):
    """H8 (PR #82 round 2): an option --scan-prompts does not use is refused, not left
    out without a word; a number of days the dates cannot hold is refused too."""
    assert main(["findings", "--scan-prompts", *argv]) == 2
    assert said in capsys.readouterr().out
    assert not repeat.index_path().exists()  # nothing was read


def test_days_without_scan_is_refused(capsys):
    assert main(["findings", "--days", "5"]) == 2
    assert "--days goes with --scan-prompts" in capsys.readouterr().out


def test_scan_in_korean(logs, capsys):
    assert main(["--lang", "ko", "findings", "--scan-prompts"]) == 0
    out = capsys.readouterr().out
    assert "지시 2개, 대화 2개" in out


def _events(name):
    path = Path.home() / ".faildex" / "events.jsonl"
    if not path.exists():
        return []
    return [e for e in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if e["event"] == name]


def test_repeat_confirm_after_a_scan_records_every_instruction(logs, capsys):
    main(["findings", "--scan-prompts"])
    capsys.readouterr()
    key = repeat.sentence_key(WORDS)
    normal = repeat.normalize(WORDS)
    assert main(["repeat", "confirm", key, "--text", normal]) == 0
    finding = rv.finding_key(normal)
    assert capsys.readouterr().out.strip() == (
        f"Recorded request {key} as your correction: finding {finding}; 2 review event(s) "
        "written, 0 already in the log."
    )
    assert sorted(e["intent"] for e in _events("review")) == [
        "claude-code:s-1:p-1", "claude-code:s-2:p-1"]
    assert main(["repeat", "confirm", key, "--text", WORDS]) == 0
    assert "0 review event(s) written, 2 already" in capsys.readouterr().out
    assert len(_events("review")) == 2


def test_repeat_ignore_and_errors(logs, capsys):
    key = repeat.sentence_key(WORDS)
    assert main(["repeat", "ignore", key]) == 0
    assert capsys.readouterr().out.strip() == f"Request {key} is ignored now: no more notes about it."
    assert main(["repeat", "ignore", key]) == 0
    assert "ignored already" in capsys.readouterr().out
    assert main(["repeat", "confirm", "nothex", "--text", WORDS]) == 2
    assert main(["repeat", "confirm", key]) == 2  # --text is required
    assert "confirm needs the request's words" in capsys.readouterr().out
    assert main(["repeat", "confirm", "0" * 16, "--text", WORDS]) == 1  # not the key's words
    assert "do not make request" in capsys.readouterr().out
    assert main(["repeat", "ignore", key, "--finding", "0" * 16]) == 2
    assert main(["repeat", "ignore", key, "--text", "다른 말"]) == 1


def test_repeat_confirm_of_a_key_the_index_lacks(capsys):
    key = repeat.sentence_key(WORDS)
    assert main(["repeat", "confirm", key, "--text", WORDS]) == 1
    assert "has no request with key" in capsys.readouterr().out


def test_scan_counts_the_prefixes_once_and_survives_a_broken_cwd(logs, monkeypatch, capsys):
    """Review round 1 of PR #82: agent_prompt_prefixes are read once per scan, and a log
    line whose cwd is not text is read as a line with no folder."""
    _log("-work-broken", "s-9", [("p-1", WORDS, 1, {"cwd": ["not", "text"]})])
    calls = []
    real = repeat.agent_prefixes

    def counted(home=None):
        calls.append(home)
        return real(home)

    monkeypatch.setattr(repeat, "agent_prefixes", counted)
    assert main(["findings", "--scan-prompts"]) == 0
    assert len(calls) == 1
    assert "3 instruction(s), 3 conversation(s)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [["--scan-prompts"], ["--scan-prompts", "--scenario"], ["--scan-prompts", "--days", "5"], ["--days", "5"]],
)
def test_scan_makes_no_store_ready(monkeypatch, capsys, argv):
    """K3 (PR #82 round 3, agy P2-1): the scan reads the agents' logs, never a store, so
    none is made ready for it (a read-only cache folder must not fail it), and the
    options it refuses are refused before the scenario's store is built."""
    from faildex import scenario, store

    def refused(*args, **kwargs):
        raise AssertionError("a store was made ready")

    monkeypatch.setenv("FAILDEX_STORE", "")
    monkeypatch.setattr(store, "default_store", refused)
    monkeypatch.setattr(store, "public_store", refused)
    monkeypatch.setattr(scenario, "store", refused)
    code = main(["findings", *argv])
    assert code == (0 if argv in (["--scan-prompts"], ["--scan-prompts", "--days", "5"]) else 2)
