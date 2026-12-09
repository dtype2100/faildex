"""The Stop controller with the real report gates of `faildex.reportgate` (PR #80), not a
stand-in: the trust hash in the events, the order project gates → report gates → the
requirement list, and the events as `eventlog` reads them (contract v5.3 U).

Every folder and file is the test's own; the report gate is the v1 example `summary-first`
(`reportgate.summary_first`), trusted through the library.
"""

import json
from pathlib import Path

import pytest
from gatekit import readme_repo

from faildex import asks, eventlog, gatehook
from faildex import reportgate as rg

SESSION = "sess-real"
LONG_ASK = (
    "Please do three things:\n"
    "- update the release notes\n"
    "- add a test for the parser\n"
    "- translate the summary into English\n"
)
PAD = "\n".join(f"- item {n}: the change and how it was checked." for n in range(12))
GOOD = "핵심요약\n- one\n- two\n- three\n\n" + PAD
BAD = "Here is the report.\n\n" + PAD


@pytest.fixture
def gate():
    """The starter report gate, trusted; the loaded gate."""
    path = rg.gates_path(Path.home())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rg.summary_first()), encoding="utf-8")
    rg.write_trust(Path.home(), rg.load(Path.home()).gates)
    (found,) = rg.load(Path.home()).gates
    assert found.trusted
    return found


@pytest.fixture
def plain(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    return folder


def hook(cwd, event, message=None, prompt="p-1", mode="default", text=LONG_ASK):
    data = {"session_id": SESSION, "prompt_id": prompt, "hook_event_name": event,
            "cwd": str(cwd), "permission_mode": mode, "transcript_path": "/dev/null"}
    if event == "UserPromptSubmit":
        data["prompt"] = text
    else:
        data["last_assistant_message"] = message
    out = gatehook.respond(data)
    if event == "Stop":
        return json.loads(out) if out else None
    return out


def loaded(name=None):
    """The events as eventlog reads them: one that does not pass its checks is dropped."""
    path = Path.home() / ".faildex" / "events.jsonl"
    found = eventlog.read_events(path)
    return [e for e in found if name is None or e["event"] == name]


def raw(name):
    path = Path.home() / ".faildex" / "events.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [e for e in map(json.loads, lines) if e["event"] == name]


def test_the_controller_uses_the_real_module():
    assert gatehook.report_module() is rg


def test_a_report_gate_fails_is_caught_and_carries_its_trust_hash(plain, gate):
    hook(plain, "UserPromptSubmit", text="write the report")
    out = hook(plain, "Stop", BAD)
    assert out["decision"] == "block"
    assert "report gate `summary-first` failed" in out["reason"]
    assert hook(plain, "Stop", GOOD) is None
    (failed,) = loaded("gate_failed")
    assert failed["gate"] == "user:summary-first" == gate.key
    assert failed["trust_sha256"] == rg.trust_hash(gate)
    assert (failed["project"], failed["origin"], failed["sig_kind"]) == (None, "user", "report")
    assert failed["sig"] == "summary-first" and failed["blocked"] is True
    (caught,) = loaded("gate_caught")
    assert caught["gate"] == "user:summary-first" and caught["runs_to_pass"] == 2
    assert caught["trust_sha256"] == rg.trust_hash(gate)
    assert len(raw("gate_failed")) == len(loaded("gate_failed"))  # none dropped


def test_the_same_answer_again_is_let_go_as_unchanged(plain, gate):
    hook(plain, "UserPromptSubmit", text="write the report")
    assert hook(plain, "Stop", BAD)["decision"] == "block"
    out = hook(plain, "Stop", BAD)
    assert out == {"systemMessage": "faildex: report gate `user:summary-first` still fails; left as escaped (unchanged)."}
    (escaped,) = loaded("gate_escaped")
    assert escaped["reason"] == "unchanged" and escaped["trust_sha256"] == rg.trust_hash(gate)


def test_a_gate_changed_after_it_was_trusted_does_not_run(plain, gate):
    data = rg.summary_first()
    data["gates"][0]["min_chars"] = 10
    rg.gates_path(Path.home()).write_text(json.dumps(data), encoding="utf-8")
    hook(plain, "UserPromptSubmit", text="write the report")
    assert hook(plain, "Stop", BAD) is None
    assert loaded("gate_failed") == []


def test_project_then_report_then_the_list_in_one_block(tmp_path, gate, monkeypatch):
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    assert hook(root, "UserPromptSubmit").startswith("[faildex asks]")
    path = asks.list_path(SESSION, "p-1")
    path.write_text(json.dumps({"items": [{"id": "R1", "text": "notes", "status": "todo"}]}),
                    encoding="utf-8")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    out = hook(root, "Stop", BAD)
    reason = out["reason"]
    places = [reason.index(word) for word in ("`readme`", "summary-first", "asks_open")]
    assert places == sorted(places)  # project gates, then report gates, then the list
    kinds = [(e["event"], e.get("gate")) for e in loaded() if "stop_seq" in e]
    assert kinds == [("gate_failed", "readme"), ("gate_failed", "user:summary-first"),
                     ("asks_blocked", None)]
    # all three fixed: each caught, in the same order
    (root / "README.md").write_text("good\n", encoding="utf-8")
    path.write_text(json.dumps({"items": [{"id": "R1", "text": "notes", "status": "done"}]}),
                    encoding="utf-8")
    assert hook(root, "Stop", GOOD) is None
    caught = [(e["event"], e.get("gate")) for e in loaded() if e["event"].endswith("_caught")]
    assert caught == [("gate_caught", "readme"), ("gate_caught", "user:summary-first"),
                      ("asks_caught", None)]
    for name in ("gate_failed", "gate_caught", "asks_blocked", "asks_caught"):
        assert len(raw(name)) == len(loaded(name)), name  # eventlog took every one


def test_plan_mode_skips_the_report_gate_and_the_list_but_not_the_project(tmp_path, gate, monkeypatch):
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    hook(root, "UserPromptSubmit")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    out = hook(root, "Stop", BAD, mode="plan")
    assert out["decision"] == "block" and "`readme`" in out["reason"]
    assert "summary-first" not in out["reason"] and "asks_" not in out["reason"]


def test_a_project_gate_let_go_is_not_blocked_again_on_the_same_tree(tmp_path, gate, monkeypatch):
    """H1 (PR #82 round 2): a project gate let go as unchanged while a report gate goes on
    blocking is not run and blocked again at the next Stop on the same tree; a changed
    tree is checked again."""
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    hook(root, "UserPromptSubmit", text="write the report")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    first = hook(root, "Stop", BAD)
    assert first["reason"].startswith("[faildex gate 1/3]")
    assert "`readme`" in first["reason"] and "summary-first" in first["reason"]
    second = hook(root, "Stop", BAD + "\nanother try")  # the tree as it was
    assert second["reason"].startswith("[faildex gate 2/3]")
    assert "`readme`" not in second["reason"].split("\n\n")[0]  # not blocked for it
    assert "`readme` still fails; left as escaped (unchanged)" in second["reason"]
    third = hook(root, "Stop", GOOD)  # only the report fixed, the tree as it was
    assert third is None or "decision" not in third
    readme = [(e["event"], e.get("reason"), e.get("blocked")) for e in loaded()
              if e.get("gate") == "readme" and "stop_seq" in e]  # fmt: skip
    assert readme == [("gate_failed", None, True), ("gate_escaped", "unchanged", None)]
    # the tree changes: the gate runs again, and blocks again since it still fails
    (root / "README.md").write_text("BAD again\n", encoding="utf-8")
    fourth = hook(root, "Stop", GOOD)
    assert fourth["decision"] == "block" and "`readme`" in fourth["reason"]


def test_a_stop_that_cannot_fingerprint_keeps_the_tree_last_blocked(tmp_path, gate, monkeypatch):
    """K1 (PR #82 round 3, Claude P2-1): a Stop between two others that cannot read the
    tree (a time-out, a git error) skips the project's gates but keeps the tree they last
    blocked: the next Stop on that same tree lets the gate go, not blocks it again."""
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    hook(root, "UserPromptSubmit", text="write the report")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    first = hook(root, "Stop", BAD)
    assert "`readme`" in first["reason"] and "summary-first" in first["reason"]

    real = gatehook.fp.fingerprint

    def broken(*args, **kwargs):
        raise gatehook.fp.FingerprintError("timeout")

    monkeypatch.setattr(gatehook.fp, "fingerprint", broken)
    second = hook(root, "Stop", BAD + "\nanother try")  # the project skipped, the report blocks
    assert second["reason"].startswith("[faildex gate 2/3]")
    assert "`readme`" not in second["reason"].split("\n\n")[0]
    monkeypatch.setattr(gatehook.fp, "fingerprint", real)

    third = hook(root, "Stop", GOOD)  # the report fixed, the tree as the first Stop saw it
    assert third is None or "decision" not in third
    readme = [(e["event"], e.get("reason"), e.get("blocked")) for e in loaded()
              if e.get("gate") == "readme" and "stop_seq" in e]  # fmt: skip
    assert readme == [("gate_failed", None, True), ("gate_escaped", "unchanged", None)]


def test_an_exempt_answer_closes_nothing_while_the_project_still_blocks(tmp_path, gate, monkeypatch):
    """K2 (PR #82 round 3, Claude P2-3): a question as the answer while a project gate
    blocks the same Stop does not close the report gate as exempt: the instruction goes
    on. Once a Stop blocks nothing, the question closes it."""
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    hook(root, "UserPromptSubmit", text="write the report")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    first = hook(root, "Stop", BAD)
    assert "`readme`" in first["reason"] and "summary-first" in first["reason"]
    (root / "README.md").write_text("BAD still\n", encoding="utf-8")  # a new tree, still failing
    second = hook(root, "Stop", "Should I keep the old heading?")
    assert second["reason"].startswith("[faildex gate 2/3]") and "`readme`" in second["reason"]
    assert "exempt" not in second["reason"]
    assert raw("gate_escaped") == []
    (root / "README.md").write_text("good\n", encoding="utf-8")
    third = hook(root, "Stop", "Should I keep the old heading?")
    assert "decision" not in third
    assert "report gate `user:summary-first` blocked earlier; left as escaped (exempt)." in third["systemMessage"]
    (escaped,) = loaded("gate_escaped")
    assert (escaped["gate"], escaped["reason"]) == ("user:summary-first", "exempt")


def test_a_question_while_the_project_blocks_keeps_the_answer_fingerprint(tmp_path, gate, monkeypatch):
    """PR #86 round 1, Codex P2: report A blocked, then a question while a project gate
    still blocks, then report A again. The question checks nothing and keeps what A was
    when it was blocked, so the third Stop lets A go as unchanged instead of blocking it
    again."""
    root = readme_repo(tmp_path)
    monkeypatch.chdir(root)
    hook(root, "UserPromptSubmit", text="write the report")
    (root / "README.md").write_text("BAD\n", encoding="utf-8")
    first = hook(root, "Stop", BAD)
    assert "`readme`" in first["reason"] and "summary-first" in first["reason"]
    (root / "README.md").write_text("BAD still\n", encoding="utf-8")
    second = hook(root, "Stop", "Should I keep the old heading?")
    assert "`readme`" in second["reason"] and "summary-first" not in second["reason"]
    (root / "README.md").write_text("good\n", encoding="utf-8")
    third = hook(root, "Stop", BAD)
    assert third == {"systemMessage": "faildex: report gate `user:summary-first` still fails; left as escaped (unchanged)."}
    (escaped,) = loaded("gate_escaped")
    assert (escaped["gate"], escaped["reason"]) == ("user:summary-first", "unchanged")
