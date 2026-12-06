"""`faildex review add`: one `review` event per call, its findings' keys, the instruction it
is about, and the working state kept as a finding state (contract sections 6, 7 and 9).
Synthetic transcripts and throwaway git repositories only."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from autolog import bash, claude, prompt
from gatekit import faildex_refs, git, init_repo, repo_state

from faildex import review
from faildex.cli import main
from faildex.fingerprint import project_hash

SESSION = "c0ffee00-0000-4000-8000-00000000aaaa"
IID = f"claude-code:{SESSION}:p1"


def log() -> Path:
    return Path.home() / ".faildex" / "events.jsonl"


def lines(path: Path | None = None) -> list[dict]:
    target = path or log()
    if not target.exists():
        return []
    return [json.loads(x) for x in target.read_text(encoding="utf-8").splitlines() if x]


def add(capsys, *args: str) -> tuple[int, str]:
    code = main(["review", "add", *args])
    return code, capsys.readouterr().out


# C1: the event ---------------------------------------------------------------------------


def test_a_human_review_writes_one_event_in_the_contract_shape(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # not a repository: no state, no project
    code, out = add(
        capsys,
        "--human",
        "--intent",
        IID,
        "--finding",
        "The showcased example has no recovery on record.",
        "--source",
        "notes.txt:12",
        "--recorded-by",
        "agent:pm",
    )
    assert code == 0
    [event] = lines()
    assert event["event"] == "review" and event["v"] == 1
    assert re.fullmatch(r"[0-9a-f]{32}", event["event_id"])
    assert event["ts"].endswith("Z") and event["intent_ts"] == event["ts"]  # no transcript
    assert event["kind"] == "human" and event["reviewer"] == "user"
    assert event["intent"] == IID and event["project"] is None
    assert event["source"] == "notes.txt:12" and event["recorded_by"] == "agent:pm"
    assert event["state_commit"] is None and event["incomplete"] is False
    key = review.finding_key("The showcased example has no recovery on record.")
    assert event["findings"] == [
        {"key": key, "text": "The showcased example has no recovery on record.", "severity": "correction"}
    ]
    assert "model" not in event and "round" not in event
    assert IID in out and key in out and event["intent_ts"] in out


def test_an_agent_review_has_model_and_round(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code, _ = add(
        capsys, "--agent", "codex", "--model", "", "--round", "2", "--intent", IID,
        "--finding", "Missing test", "--severity", "P1",
    )
    assert code == 0
    [event] = lines()
    assert event["kind"] == "agent" and event["reviewer"] == "codex"
    assert event["model"] == "" and event["round"] == 2
    assert event["findings"][0]["severity"] == "P1"
    assert event["recorded_by"] is None and event["source"] is None


def test_several_findings_and_same_as_go_in_one_event(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert add(capsys, "--human", "--intent", IID, "--finding", "First point")[0] == 0
    first = review.finding_key("First point")
    code, out = add(
        capsys, "--human", "--intent", "claude-code:other:p2",
        "--finding", "Second point", "--same-as", first, "--finding", "second point!",
    )
    assert code == 0
    event = lines()[-1]
    keys = [f["key"] for f in event["findings"]]
    assert keys == [review.finding_key("Second point"), first]  # the repeat is one finding
    assert "text" not in event["findings"][1]  # the text stays where it was first written
    assert first in out


def test_same_as_needs_a_key_the_log_has(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code, out = add(capsys, "--human", "--intent", IID, "--same-as", "0123456789abcdef")
    assert code == 1 and "0123456789abcdef" in out and lines() == []
    code, _ = add(capsys, "--human", "--intent", IID, "--same-as", "XYZ")
    assert code == 2 and lines() == []


def test_no_finding_writes_nothing_and_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as done:
        main(["review", "add", "--human", "--intent", IID])
    assert done.value.code == 2
    capsys.readouterr()
    for blank in ("", "   ", "\t\n", "...!?"):
        code, _ = add(capsys, "--human", "--intent", IID, "--finding", blank)
        assert code == 2
    assert lines() == [] and not log().exists()


def test_a_finding_over_200_characters_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code, out = add(capsys, "--human", "--intent", IID, "--finding", "x" * 201)
    assert code == 2 and "200" in out and lines() == []
    assert add(capsys, "--human", "--intent", IID, "--finding", "x" * 200)[0] == 0


def test_control_characters_are_taken_out_of_the_one_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code, _ = add(capsys, "--human", "--intent", IID, "--finding", "two\nlines\x1b[31m\there\x7f")
    assert code == 0
    text = lines()[0]["findings"][0]["text"]
    assert text == "two lines [31m here" and "\n" not in text


def test_case_spaces_and_end_punctuation_give_the_same_key():
    key = review.finding_key("The example has no recovery")
    for same in (
        "the example has no recovery.",
        "  THE   example\thas no recovery!!  ",
        "The example has no recovery?",
        "The example has no recovery。",
        "Ｔｈｅ example has no recovery",  # NFKC
    ):
        assert review.finding_key(same) == key
    assert review.finding_key("The example has a recovery") != key
    assert re.fullmatch(r"[0-9a-f]{16}", key)


def test_wrong_options_are_usage_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    bad = [
        ["--human", "--agent", "x", "--model", "m", "--round", "1"],
        ["--agent", "x", "--round", "1"],  # no --model
        ["--agent", "x", "--model", "m"],  # no --round
        ["--agent", "x", "--model", "m", "--round", "0"],
        ["--human", "--model", "m"],
        ["--human", "--round", "1"],
        ["--human", "--recorded-by", "somebody"],
        ["--human", "--source", "no-line-number"],
    ]
    for extra in bad:
        try:
            code, _ = add(capsys, *extra, "--intent", IID, "--finding", "x")
        except SystemExit as done:
            code = done.code
            capsys.readouterr()
        assert code == 2, extra
    try:
        code, _ = add(capsys, "--human", "--intent", "not-an-intent", "--finding", "x")
    except SystemExit as done:
        code = done.code
    assert code == 2 and lines() == []


def test_the_events_option_names_another_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    other = tmp_path / "mine.jsonl"
    assert add(capsys, "--human", "--intent", IID, "--finding", "x", "--events", str(other))[0] == 0
    assert len(lines(other)) == 1 and not log().exists()


# C2: which instruction -------------------------------------------------------------------


def transcripts_for(folder: Path) -> Path:
    """Claude Code's transcript folder for a working folder: every character that is not
    a letter or a digit becomes `-`."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder))


def with_cwd(path: Path, folder: Path) -> Path:
    """Give every message line of a synthetic transcript the working folder Claude Code
    writes on it (`cwd`)."""
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    for row in rows:
        if row.get("type") in ("user", "assistant"):
            row["cwd"] = str(folder)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def two_sessions(folder: Path) -> None:
    where = transcripts_for(folder)
    old = claude(
        where / "old-session.jsonl", "old-session",
        [prompt("old one", "o1", ts="2026-12-01T08:00:00.000Z"), bash("ls")],
    )
    new = claude(
        where / f"{SESSION}.jsonl",
        SESSION,
        [
            prompt("fix the readme", "p1", ts="2026-12-02T08:00:00.000Z"),
            bash("ls"),
            prompt("<task-notification>done</task-notification>", "sys1", ts="2026-12-02T08:30:00.000Z"),
            prompt("that is wrong again", "p2", ts="2026-12-02T09:00:00.000Z"),
        ],
    )
    with_cwd(old, folder)
    with_cwd(new, folder)
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))


def test_current_and_previous_come_from_this_folders_newest_transcript(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    two_sessions(Path.cwd())
    code, out = add(capsys, "--human", "--current", "--finding", "x")
    assert code == 0
    assert lines()[-1]["intent"] == f"claude-code:{SESSION}:p2"
    assert lines()[-1]["intent_ts"] == "2026-12-02T09:00:00Z"
    assert f"claude-code:{SESSION}:p2" in out and "2026-12-02T09:00:00Z" in out
    code, out = add(capsys, "--human", "--previous", "--finding", "x")
    assert code == 0  # the system line in between is not an instruction someone typed
    assert lines()[-1]["intent"] == f"claude-code:{SESSION}:p1"
    assert lines()[-1]["intent_ts"] == "2026-12-02T08:00:00Z"


def test_an_intent_given_takes_its_time_from_the_transcript(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    two_sessions(Path.cwd())
    assert add(capsys, "--human", "--intent", "claude-code:old-session:o1", "--finding", "x")[0] == 0
    assert lines()[-1]["intent_ts"] == "2026-12-01T08:00:00Z"


def test_no_transcript_is_an_error(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    code, out = add(capsys, "--human", "--current", "--finding", "x")
    assert code == 1 and out.startswith("error: ") and lines() == []
    with_cwd(
        claude(transcripts_for(Path.cwd()) / "s.jsonl", "s", [prompt("only one", "p1"), bash("ls")]),
        Path.cwd(),
    )
    code, out = add(capsys, "--human", "--previous", "--finding", "x")
    assert code == 1 and "no such instruction" in out and lines() == []  # too few, not none


# C3: the finding state -------------------------------------------------------------------


def test_inside_a_repository_one_commit_and_a_ref_per_key(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    (root / "README.md").write_bytes(b"changed\n")  # exact bytes: no \r on Windows
    (root / "new.txt").write_bytes(b"untracked\n")
    before = repo_state(root)
    code, _ = add(capsys, "--human", "--intent", IID, "--finding", "one", "--finding", "two")
    assert code == 0
    event = lines()[-1]
    commit = event["state_commit"]
    assert re.fullmatch(r"[0-9a-f]{40}", commit) and event["incomplete"] is False
    assert event["project"] == project_hash(root)
    keys = sorted(f["key"] for f in event["findings"])
    assert faildex_refs(root) == [f"refs/faildex/findings/{key}/{commit[:12]}" for key in keys]
    assert git(root, "show", f"{commit}:new.txt") == "untracked\n"
    assert git(root, "show", f"{commit}:README.md") == "changed\n"
    after = repo_state(root)
    assert before[1:] == after[1:]  # index bytes, HEAD, branches, status: as they were


def test_no_snapshot_and_outside_a_repository_keep_no_state(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    assert add(capsys, "--human", "--intent", IID, "--finding", "x", "--no-snapshot")[0] == 0
    event = lines()[-1]
    assert event["state_commit"] is None and event["project"] == project_hash(root)
    assert faildex_refs(root) == []


def test_a_big_untracked_file_makes_the_state_incomplete(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    with open(root / "big.bin", "wb") as out:
        out.truncate(5 * 1024 * 1024 + 1)
    code, out = add(capsys, "--human", "--intent", IID, "--finding", "x")
    assert code == 0
    event = lines()[-1]
    assert event["state_commit"] and event["incomplete"] is True
    assert "incomplete" in out


def test_a_busy_lock_records_no_state(tmp_path, monkeypatch, capsys):
    from faildex import events as ev
    from faildex import failstate

    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    monkeypatch.setattr(failstate, "LOCK_WAIT", 0.1)
    lock = failstate.LOCK.expanduser()
    lock.parent.mkdir(parents=True, exist_ok=True)
    with ev.locked(lock):
        assert add(capsys, "--human", "--intent", IID, "--finding", "x")[0] == 0
    assert lines()[-1]["state_commit"] is None and faildex_refs(root) == []


def blobs(root: Path, commit: str) -> dict[str, bytes]:
    """{path: bytes} of every file in a commit, read from git itself."""
    import subprocess

    from faildex.fingerprint import git_env

    names = [n for n in git(root, "ls-tree", "-r", "-z", "--name-only", commit).split("\0") if n]
    out = {}
    for name in names:
        done = subprocess.run(["git", "cat-file", "blob", f"{commit}:{name}"], cwd=str(root),
                              capture_output=True, env=git_env(), check=True)
        out[name] = done.stdout
    return out


def test_the_review_text_stays_in_the_event_log_only(tmp_path, monkeypatch, capsys):
    """The finding's words reach the event file and nowhere else: not the store, not the
    hook index, not the refs, not a file of the state commit."""
    from eventfix import snapshot

    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    secret = "Zebra-quartz finding words"
    assert add(capsys, "--human", "--intent", IID, "--finding", secret)[0] == 0
    assert add(capsys, "--human", "--intent", IID, "--finding", "second")[0] == 0
    store = tmp_path / "store"
    assert main(["ingest", "--events", str(log()), "--store", str(store)]) == 0
    capsys.readouterr()
    assert "Zebra" not in json.dumps(snapshot(store))
    for path in tmp_path.rglob("*"):  # the store and its hook index
        if path.is_file() and ".git" not in path.relative_to(tmp_path).parts:
            assert b"Zebra" not in path.read_bytes(), path
    assert "Zebra" not in git(root, "for-each-ref")
    for event in lines():
        assert all(b"Zebra" not in data for data in blobs(root, event["state_commit"]).values())


# M4: an event log inside the repository -----------------------------------------------------


def test_an_event_log_the_state_would_hold_is_refused(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    inside = root / "notes" / "events.jsonl"
    code, out = add(capsys, "--human", "--intent", IID, "--finding", "first", "--events", str(inside))
    assert code == 1 and "--no-snapshot" in out and "events.jsonl" in out
    assert not inside.exists() and faildex_refs(root) == []
    # Without a state, or with the file ignored, it is fine; no state holds the log.
    assert add(capsys, "--human", "--intent", IID, "--finding", "first", "--events", str(inside),
               "--no-snapshot")[0] == 0
    (root / ".gitignore").write_text("notes/\n", encoding="utf-8")
    code, _ = add(capsys, "--human", "--intent", IID, "--finding", "second", "--events", str(inside))
    assert code == 0
    commit = lines(inside)[-1]["state_commit"]
    held = blobs(root, commit)
    assert "notes/events.jsonl" not in held and all(b"first" not in d for d in held.values())


# M7: the time of an instruction given by id ---------------------------------------------------


def test_an_intent_given_by_id_finds_the_time_of_a_system_line_too(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    two_sessions(Path.cwd())
    code, _ = add(capsys, "--human", "--intent", f"claude-code:{SESSION}:sys1", "--finding", "x")
    assert code == 0 and lines()[-1]["intent_ts"] == "2026-12-02T08:30:00Z"


# M10 -----------------------------------------------------------------------------------------


def test_an_agent_review_without_severity_is_p2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert add(capsys, "--agent", "codex", "--model", "m", "--round", "1", "--intent", IID,
               "--finding", "x")[0] == 0
    assert lines()[-1]["findings"][0]["severity"] == "P2"


def test_finding_refs_past_200_lose_only_the_oldest_and_failures_stay(tmp_path, monkeypatch, capsys):
    root = init_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    head = git(root, "rev-parse", "HEAD").strip()
    old = [f"refs/faildex/findings/{n:016x}/{head[:12]}" for n in range(200)]
    failure = "refs/faildex/failures/s/p/gate"
    import subprocess

    from faildex import events as ev
    from faildex.fingerprint import git_env

    made = "".join(f"create {r} {head}\n" for r in [*old, failure]).encode()
    subprocess.run(["git", "update-ref", "--stdin"], cwd=str(root), input=made, env=git_env(),
                   check=True)
    monkeypatch.setattr(ev, "now", lambda: "2030-01-01T00:00:00Z")  # newer than every old ref
    (root / "README.md").write_bytes(b"newer\n")
    assert add(capsys, "--human", "--intent", IID, "--finding", "newest")[0] == 0
    refs = faildex_refs(root)
    new = finding_ref_of(lines()[-1])
    assert new in refs and failure in refs
    assert len([r for r in refs if r.startswith("refs/faildex/findings/")]) == 200
    assert len(set(old) - set(refs)) == 1


def finding_ref_of(event: dict) -> str:
    return f"refs/faildex/findings/{event['findings'][0]['key']}/{event['state_commit'][:12]}"


# Q4: a conversation counts only for the folder it was held in ------------------------------


def test_current_skips_a_conversation_of_another_folder_with_the_same_transcript_name(
    tmp_path, monkeypatch, capsys
):
    dotted, underscored, dashed = (tmp_path / n for n in ("project.a", "project_a", "project-a"))
    for folder in (dotted, underscored, dashed):
        folder.mkdir()
    where = transcripts_for(dotted.resolve())
    assert where == transcripts_for(underscored.resolve()) == transcripts_for(dashed.resolve())
    mine = with_cwd(claude(where / "mine.jsonl", "mine", [prompt("in the dotted one", "d1")]),
                    dotted.resolve())
    theirs = with_cwd(claude(where / "theirs.jsonl", "theirs", [prompt("elsewhere", "u1")]),
                      underscored.resolve())
    os.utime(mine, (1_000_000, 1_000_000))
    os.utime(theirs, (2_000_000, 2_000_000))  # the newest file is the other folder's
    monkeypatch.chdir(dotted)
    assert add(capsys, "--human", "--current", "--finding", "x")[0] == 0
    assert lines()[-1]["intent"] == "claude-code:mine:d1"
    monkeypatch.chdir(underscored)
    assert add(capsys, "--human", "--current", "--finding", "x")[0] == 0
    assert lines()[-1]["intent"] == "claude-code:theirs:u1"
    monkeypatch.chdir(dashed)  # no conversation was held here
    count = len(lines())
    code, out = add(capsys, "--human", "--current", "--finding", "x")
    assert code == 1 and "--intent" in out and len(lines()) == count


def test_a_conversation_held_in_the_same_folder_spelled_in_another_case_counts(
    tmp_path, monkeypatch, capsys
):
    """On a file system that ignores case (macOS, Windows) Claude Code may write the
    working folder in another case than the shell gives: it is the same folder."""
    folder = (tmp_path / "work").resolve()
    folder.mkdir()
    other_case = folder.parent / "WORK"
    if not other_case.exists():
        pytest.skip("this file system tells case apart")
    where = transcripts_for(folder)
    with_cwd(claude(where / "mine.jsonl", "mine", [prompt("here", "h1")]), other_case)
    monkeypatch.chdir(folder)
    assert add(capsys, "--human", "--current", "--finding", "x")[0] == 0
    assert lines()[-1]["intent"] == "claude-code:mine:h1"


def test_a_working_folder_that_cannot_be_a_path_counts_as_another_folder(
    tmp_path, monkeypatch, capsys
):
    folder = (tmp_path / "work").resolve()
    folder.mkdir()
    where = transcripts_for(folder)
    with_cwd(claude(where / "odd.jsonl", "odd", [prompt("here", "h1")]), Path(str(folder) + "\0x"))
    monkeypatch.chdir(folder)
    code, _ = add(capsys, "--human", "--current", "--finding", "x")
    assert code == 1 and lines() == []


# A console that cannot show a finding's words ----------------------------------------------


def cp1252_console(monkeypatch):
    """A Windows console on a code page without Hangul (output redirected, say)."""
    import io
    import sys

    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)

    def read() -> str:
        out.flush()
        return out.buffer.getvalue().decode("cp1252")

    return read


def test_a_finding_the_console_cannot_show_is_still_recorded(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    read = cp1252_console(monkeypatch)
    assert main(["review", "add", "--human", "--intent", IID, "--finding", "한글 지적"]) == 0
    assert lines()[-1]["findings"][0]["text"] == "한글 지적"  # the log keeps the words
    assert review.finding_key("한글 지적") in read()
