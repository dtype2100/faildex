"""Writing a rules file (plan S9) and approving rules into it (S8, S10). Synthetic data only."""

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from autolog import FIELD, GLOB, REF, bash, claude, tool

from faildex import rulesfile
from faildex.cli import main
from faildex.locks import held

HEADER = "# Rules learned from recurring failures (faildex)\n\n"


def _entries(*names):
    return lambda text: [f"- rule {n}\n" for n in names if f"- rule {n}\n" not in text]


def _temps(folder):
    return [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]


def test_a_new_file_gets_the_header(tmp_path):
    path = tmp_path / "rules.md"
    assert rulesfile.append(path, _entries("a")) == ["- rule a\n"]
    assert path.read_text() == HEADER + "- rule a\n"


def test_an_existing_file_is_kept_and_ended_with_a_newline(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("# mine\nlast line without newline")
    rulesfile.append(path, _entries("a"))
    assert path.read_text() == "# mine\nlast line without newline\n- rule a\n"


def test_nothing_new_writes_nothing(tmp_path):
    path = tmp_path / "rules.md"
    path.write_bytes(b"- rule a\n")
    stamp = path.stat().st_mtime_ns
    assert rulesfile.append(path, _entries("a")) == []
    assert path.stat().st_mtime_ns == stamp
    assert rulesfile.append(tmp_path / "none.md", _entries()) == []
    assert not (tmp_path / "none.md").exists()


def test_a_file_with_crlf_lines_keeps_them(tmp_path):
    path = tmp_path / "rules.md"
    path.write_bytes(b"# mine\r\n- rule a\r\n")
    assert rulesfile.append(
        path, lambda text: [] if "- rule a\r\n" not in text else ["- rule b\n  Evidence: x\n"]
    )
    assert path.read_bytes() == b"# mine\r\n- rule a\r\n- rule b\r\n  Evidence: x\r\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_file_mode_is_kept(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("x\n")
    path.chmod(0o640)
    rulesfile.append(path, _entries("a"))
    assert path.stat().st_mode & 0o777 == 0o640


def test_a_file_changed_after_it_was_read_is_not_written(tmp_path, monkeypatch):
    path = tmp_path / "rules.md"
    path.write_text("original\n")
    real = rulesfile.stage

    def stage_then_edit(target, data):
        tmp = real(target, data)
        target.write_text("edited by someone else\n")  # between the read and the swap
        return tmp

    monkeypatch.setattr(rulesfile, "stage", stage_then_edit)
    with pytest.raises(rulesfile.Changed):
        rulesfile.append(path, _entries("a"))
    assert path.read_text() == "edited by someone else\n"
    assert _temps(tmp_path) == []


def test_a_failed_swap_leaves_the_original_and_no_temporary(tmp_path, monkeypatch):
    path = tmp_path / "rules.md"
    path.write_text("original\n")

    def broken(tmp, target, tries=20):
        raise OSError("swap refused")

    monkeypatch.setattr(rulesfile, "_replace", broken)
    with pytest.raises(OSError, match="swap refused"):
        rulesfile.append(path, _entries("a"))
    assert path.read_text() == "original\n"
    assert _temps(tmp_path) == []


def _link(tmp_path):
    real = tmp_path / "real" / "rules.md"
    real.parent.mkdir()
    real.write_text("")
    link = tmp_path / "link.md"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("no symlinks here")
    return real, link


WRITER = textwrap.dedent(
    """
    import sys
    from faildex import rulesfile
    path, name, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
    for n in range(count):
        line = f"- rule {name}{n}\\n"
        rulesfile.append(path, lambda text, line=line: [line] if line not in text else [])
    """
)


def test_two_processes_through_a_link_and_the_real_path_lose_nothing(tmp_path):
    real, link = _link(tmp_path)
    count = 15
    procs = [
        subprocess.Popen([sys.executable, "-c", WRITER, str(path), name, str(count)])
        for path, name in ((real, "r"), (link, "l"))
    ]
    assert [proc.wait(timeout=120) for proc in procs] == [0, 0]
    lines = real.read_text().splitlines()
    for name in ("r", "l"):
        assert all(f"- rule {name}{n}" in lines for n in range(count)), name
    assert link.is_symlink()  # the link still points at the file it was
    assert _temps(real.parent) == []
    assert rulesfile.lock_path(real) == real.parent / f".{real.name}.lock"


def test_a_writer_through_the_link_waits_for_the_real_paths_lock(tmp_path):
    real, link = _link(tmp_path)
    with held(rulesfile.lock_path(real)):
        proc = subprocess.Popen([sys.executable, "-c", WRITER, str(link), "w", "1"])
        time.sleep(1.0)
        assert proc.poll() is None  # still waiting
        assert real.read_text() == ""
    assert proc.wait(timeout=60) == 0
    assert "- rule w0" in real.read_text()


# --- approving through the command ------------------------------------------------


def _store(tmp_path):
    logs = tmp_path / "logs"
    for n, name in enumerate("abc"):
        claude(
            logs / f"{name}.jsonl",
            name,
            [bash("ls *.py", GLOB), tool("act", FIELD)],
            day=f"2026-11-2{n}",
        )
    for n, name in enumerate("de"):
        claude(logs / f"{name}.jsonl", name, [tool("act", REF)], day=f"2026-11-2{n + 3}")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    return store


def _run(capsys, *argv) -> tuple[int, str]:
    capsys.readouterr()
    code = main(list(argv))
    return code, capsys.readouterr().out


def _list_id(out):
    import re

    return re.search(r"--expect ([0-9a-f]{8})", out).group(1)


def test_auto_approve_writes_the_whole_list_once(tmp_path, capsys):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    _, preview = _run(capsys, "rules", "--auto", "--store", str(store), "--to", str(to))
    code, out = _run(capsys, "rules", "--auto", "--approve", "--store", str(store), "--to", str(to))
    assert code == 0 and "added 2 rule(s)" in out
    text = to.read_text()
    assert text.startswith(HEADER)
    assert text.count("\n- When ") == 2
    assert (
        "- When `zsh` fails with `no matches found: <glob>` (seen in 3 sessions, 3 calls): " in text
    )
    assert (
        "`act` rejected that field; the error listed the accepted fields: fields, kind, page, ref."
        in text
    )
    # The evidence goes to the record, not to the file an agent loads (plan F2).
    assert "Evidence" not in text
    from faildex.ruleviews import read_record

    recorded = read_record(to)
    assert len(recorded) == 2 and all(entry.evidence for entry in recorded)
    # Claude Code's logs: the tool rule reaches Claude Code, the glob rule every agent.
    assert sorted(entry.agents for entry in recorded) == [("all",), ("claude-code",)]
    # Written already: the list is empty now, and nothing more is written.
    code, out = _run(capsys, "rules", "--auto", "--approve", "--store", str(store), "--to", str(to))
    assert code == 0 and "added 0 rule(s)" in out and to.read_text() == text
    assert _list_id(preview) not in out


def test_expect_must_name_the_current_list(tmp_path, capsys):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    _, preview = _run(capsys, "rules", "--auto", "--store", str(store), "--to", str(to))
    base = ["rules", "--auto", "--approve", "--store", str(store), "--to", str(to)]
    code, out = _run(capsys, *base, "--expect", "00000000")
    assert code == 1 and "00000000" in out and not to.exists()
    code, out = _run(capsys, *base, "--expect", _list_id(preview))
    assert code == 0 and to.read_text().count("\n- When ") == 2
    # The same id again: the list has changed (its rules are written), so nothing is.
    before = to.read_text()
    code, _ = _run(capsys, *base, "--expect", _list_id(preview))
    assert code == 1 and to.read_text() == before


@pytest.mark.parametrize(
    "argv",
    [
        ["--auto", "--approve", "1"],
        ["--approve"],
        ["--expect", "abcd1234"],
        ["--auto", "--expect", "abcd1234"],
    ],
)
def test_usage_errors(tmp_path, capsys, argv):
    with pytest.raises(SystemExit) as stop:
        main(["rules", *argv, "--to", str(tmp_path / "rules.md")])
    assert stop.value.code == 2
    assert not (tmp_path / "rules.md").exists()


def test_auto_approve_reports_a_file_changed_while_writing(tmp_path, capsys, monkeypatch):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    to.write_text("# mine\n")
    real = rulesfile.stage

    def stage_then_edit(target, data):
        tmp = real(target, data)
        target.write_text("# edited\n")
        return tmp

    monkeypatch.setattr(rulesfile, "stage", stage_then_edit)
    code, out = _run(capsys, "rules", "--auto", "--approve", "--store", str(store), "--to", str(to))
    assert code == 1 and "changed" in out
    assert to.read_text() == "# edited\n"


def _number(out, needle):
    for line in out.splitlines():
        if needle in line and line.split(".")[0].isdigit():
            return line.split(".")[0]
    raise AssertionError(needle)


def test_manual_approve_writes_the_template_rule_whatever_the_thresholds(tmp_path, capsys):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    _, listing = _run(capsys, "rules", "--store", str(store))
    ref = _number(listing, "act failed: unknown ref")  # two conversations: below the auto bar
    code, out = _run(capsys, "rules", "--approve", ref, "--store", str(store), "--to", str(to))
    assert code == 0 and "added 1 rule(s)" in out
    text = to.read_text()
    assert "- When `act` fails with `act failed: unknown ref" in text
    assert (
        "(seen in 2 sessions, 2 calls): the page changed: take a new `snapshot` and use its refs."
        in text
    )


def test_manual_approve_without_a_unit_keeps_the_old_rule(tmp_path, capsys):
    logs = tmp_path / "logs"
    for name in "ab":
        claude(logs / f"{name}.jsonl", name, [bash("cat x", "cat: x: No such file or directory")])
    store, to = tmp_path / "store", tmp_path / "rules.md"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    code, _ = _run(capsys, "rules", "--approve", "1", "--store", str(store), "--to", str(to))
    assert code == 0
    assert "no recovery on record yet" in to.read_text()


def test_manual_approve_skips_a_rule_the_file_has_in_another_case(tmp_path, capsys):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    to.write_text(
        "- When `ls` FAILS WITH `NO MATCHES FOUND: <GLOB>` (seen in 1 sessions, 1 calls): x\n"
    )
    _, listing = _run(capsys, "rules", "--store", str(store))
    glob = _number(listing, "no matches found")
    code, out = _run(capsys, "rules", "--approve", glob, "--store", str(store), "--to", str(to))
    assert code == 1 and "added 0 rule(s)" in out


def test_manual_approve_never_mixes_hints_of_another_store(tmp_path, capsys, monkeypatch):
    from faildex import index

    store, to = _store(tmp_path), tmp_path / "rules.md"
    _, listing = _run(capsys, "rules", "--store", str(store))
    ref = _number(listing, "act failed: unknown ref")
    real = index.fingerprint
    calls = []

    def fingerprint(path):
        calls.append(path)
        return real(path) if len(calls) == 1 else "0" * 64

    monkeypatch.setattr(index, "fingerprint", fingerprint)
    code, out = _run(capsys, "rules", "--approve", ref, "--store", str(store), "--to", str(to))
    assert code == 1 and "full `faildex ingest" in out
    assert not to.exists()


def _two_key_store(tmp_path):
    """One unit, two failure keys: the same missing field, reported at the root and at
    the field itself (`(root)` either way, so one rule)."""
    logs = tmp_path / "logs"
    errors = {
        "ab": "invalid arguments for navigate: (root): missing field `url`",
        "cd": "invalid arguments for navigate: url: missing field `url`",
    }
    for names, error in errors.items():
        for name in names:
            claude(logs / f"{name}.jsonl", name, [tool("navigate", error)], day="2026-11-20")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    return store


def test_manual_approve_of_two_keys_of_one_unit_writes_one_rule(tmp_path, capsys):
    store, to = _two_key_store(tmp_path), tmp_path / "rules.md"
    _, listing = _run(capsys, "rules", "--store", str(store))
    root = _number(listing, "navigate: (root): missing field")
    named = _number(listing, "navigate: url: missing field")
    code, out = _run(
        capsys, "rules", "--approve", root, named, "--store", str(store), "--to", str(to)
    )
    assert code == 0 and "added 1 rule(s)" in out
    assert to.read_text().count("\n- When ") == 1
    assert "`navigate` requires field `url`." in to.read_text()


def test_manual_approve_of_another_key_of_a_written_unit_writes_nothing(tmp_path, capsys):
    store, to = _two_key_store(tmp_path), tmp_path / "rules.md"
    _, listing = _run(capsys, "rules", "--store", str(store))
    root = _number(listing, "navigate: (root): missing field")
    named = _number(listing, "navigate: url: missing field")
    assert _run(capsys, "rules", "--approve", root, "--store", str(store), "--to", str(to))[0] == 0
    before = to.read_text()
    code, out = _run(capsys, "rules", "--approve", named, "--store", str(store), "--to", str(to))
    assert code == 1 and "added 0 rule(s)" in out and to.read_text() == before


def test_a_missing_folder_is_made_only_when_something_is_written(tmp_path, capsys):
    store = _store(tmp_path)
    to = tmp_path / "new" / "deeper" / "rules.md"
    base = ["rules", "--auto", "--approve", "--store", str(store), "--to", str(to)]
    code, _ = _run(capsys, *base, "--expect", "00000000")
    assert code == 1 and not (tmp_path / "new").exists()
    code, out = _run(capsys, *base)
    assert code == 0 and "added 2 rule(s)" in out and to.is_file()


def test_nothing_to_add_makes_no_folder(tmp_path):
    to = tmp_path / "new" / "rules.md"
    assert rulesfile.append(to, lambda text: []) == []
    assert not (tmp_path / "new").exists()


# --- failure paths of manual and automatic approval (review r1) ---------------------


def test_manual_approve_reports_a_file_changed_while_writing(tmp_path, capsys, monkeypatch):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    to.write_text("# mine\n")
    _, listing = _run(capsys, "rules", "--store", str(store))
    ref = _number(listing, "act failed: unknown ref")
    real = rulesfile.stage

    def stage_then_edit(target, data):
        tmp = real(target, data)
        target.write_text("# edited\n")
        return tmp

    monkeypatch.setattr(rulesfile, "stage", stage_then_edit)
    code, out = _run(capsys, "rules", "--approve", ref, "--store", str(store), "--to", str(to))
    assert code == 1 and "changed" in out and to.read_text() == "# edited\n"
    assert _temps(tmp_path) == []


def test_manual_approve_with_a_failed_swap_keeps_the_file(tmp_path, capsys, monkeypatch):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    to.write_text("# mine\n")
    _, listing = _run(capsys, "rules", "--store", str(store))
    ref = _number(listing, "act failed: unknown ref")

    def broken(tmp, target, tries=20):
        raise OSError("swap refused")

    monkeypatch.setattr(rulesfile, "_replace", broken)
    code, out = _run(capsys, "rules", "--approve", ref, "--store", str(store), "--to", str(to))
    assert code == 1 and "swap refused" in out
    assert to.read_text() == "# mine\n" and _temps(tmp_path) == []


def _manual_store(tmp_path, errors: dict) -> Path:
    logs = tmp_path / "logs"
    for names, error in errors.items():
        for name in names:
            claude(logs / f"{name}.jsonl", name, [tool("navigate", error)], day="2026-11-20")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    return store


def test_manual_approve_of_a_conflict_writes_the_plain_rule(tmp_path, capsys):
    store = _manual_store(
        tmp_path,
        {
            "ab": "invalid arguments for navigate: (root): missing field `url`",
            "cd": "invalid arguments for navigate: (root): missing field `href`",
        },
    )
    to = tmp_path / "rules.md"
    code, _ = _run(capsys, "rules", "--approve", "1", "--store", str(store), "--to", str(to))
    text = to.read_text()
    assert code == 0 and "no recovery on record yet" in text and "requires field" not in text


def test_manual_approve_of_a_rule_over_600_bytes_writes_the_plain_rule(tmp_path, capsys):
    names = ", ".join(f"`{'n' * 30}{i:02d}`" for i in range(20))
    error = f"invalid arguments for navigate: (root): unknown field `x`, expected one of {names}"
    store = _manual_store(tmp_path, {"ab": error})
    to = tmp_path / "rules.md"
    code, _ = _run(capsys, "rules", "--approve", "1", "--store", str(store), "--to", str(to))
    text = to.read_text()
    assert code == 0 and "no recovery on record yet" in text and "rejected that field" not in text


@pytest.mark.parametrize("spoil", ["missing", "incomplete", "other store"])
def test_auto_approve_without_trusted_hints_writes_nothing(tmp_path, capsys, spoil):
    import json

    from faildex import hints

    store, to = _store(tmp_path), tmp_path / "rules.md"
    path = hints.beside(store)
    data = json.loads(path.read_text())
    if spoil == "missing":
        path.unlink()
    elif spoil == "incomplete":
        path.write_text(json.dumps({**data, "complete": False}))
    else:
        path.write_text(json.dumps({**data, "store_fp": "0" * 64}))
    code, out = _run(capsys, "rules", "--auto", "--approve", "--store", str(store), "--to", str(to))
    assert code == 1 and "full `faildex ingest" in out and not to.exists()


def test_a_conflict_stays_blocked_after_hints_failed_to_publish(tmp_path, capsys, monkeypatch):
    from faildex import hints

    logs = tmp_path / "logs"
    url = "invalid arguments for navigate: (root): missing field `url`"
    href = "invalid arguments for navigate: (root): missing field `href`"
    for name in "abc":
        claude(logs / f"{name}.jsonl", name, [tool("navigate", url)], day="2026-11-20")
    for name in "def":
        claude(logs / f"{name}.jsonl", name, [tool("navigate", href)], day="2026-11-20")
    store, to = tmp_path / "store", tmp_path / "rules.md"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    _, preview = _run(capsys, "rules", "--auto", "--store", str(store), "--to", str(to))
    assert "conflict 2" in preview

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    more = tmp_path / "more"
    claude(more / "g.jsonl", "g", [bash("ls *.py", GLOB)], day="2026-11-21")
    with monkeypatch.context() as patch:
        patch.setattr(hints, "write", broken)
        assert main(["ingest", "--store", str(store), "--claude", str(more)]) == 0
    # The `href` sessions read again, no longer failing that way: only `url` would be left.
    for name in "def":
        claude(logs / f"{name}.jsonl", name, [tool("navigate", None)], day="2026-11-22")
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    for argv in (["--auto"], ["--auto", "--approve"]):
        code, out = _run(capsys, "rules", *argv, "--store", str(store), "--to", str(to))
        assert code == 1 and "full `faildex ingest" in out
    assert not to.exists()
    # By number, the key gets the plain rule: the hints are not trusted.
    _, listing = _run(capsys, "rules", "--store", str(store))
    key = _number(listing, "navigate: (root): missing field")
    assert _run(capsys, "rules", "--approve", key, "--store", str(store), "--to", str(to))[0] == 0
    assert "requires field" not in to.read_text()


def test_a_refreshing_ingest_makes_incomplete_hints_whole(tmp_path):
    import json
    from pathlib import Path

    from faildex import hints, index

    projects = Path.home() / ".claude" / "projects"
    claude(projects / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store)]) == 0
    path = hints.beside(store)
    path.write_text(json.dumps({**json.loads(path.read_text()), "complete": False}))
    # What the hook leaves for the refresh it starts (`test_refresh`): its state folder.
    from faildex import refresh

    state, _ = refresh.paths(store)
    state.mkdir()
    (state / "lock").write_text(f"{os.getpid()} {time.time():.0f}\n")
    assert main(["ingest", "--store", str(store), "--refreshing"]) == 0
    data = json.loads(path.read_text())
    assert data["complete"] is True and data["store_fp"] == index.fingerprint(store)


# --- manual approval writes the key that was chosen (review r2) -----------------------

A_KEY = "invalid arguments for navigate: (root): missing field <s>"
B_KEY = "invalid arguments for navigate: url: missing field <s>"


def _shared_key_store(tmp_path):
    """Unit U (`url` needed) has key A three times and key B twice; unit V (`href`
    needed) has key A too. A is a conflict; B belongs to U alone."""
    logs = tmp_path / "logs"
    errors = {
        "abc": "invalid arguments for navigate: (root): missing field `url`",
        "de": "invalid arguments for navigate: url: missing field `url`",
        "fg": "invalid arguments for navigate: (root): missing field `href`",
    }
    for names, error in errors.items():
        for name in names:
            claude(logs / f"{name}.jsonl", name, [tool("navigate", error)], day="2026-11-20")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    return store


def _rules_of(path):
    return sorted(line for line in path.read_text().splitlines() if line.startswith("- When "))


def test_manual_approve_writes_the_chosen_key_never_a_conflicting_one(tmp_path, capsys):
    store = _shared_key_store(tmp_path)
    _, listing = _run(capsys, "rules", "--store", str(store))
    a, b = _number(listing, A_KEY), _number(listing, B_KEY)
    to_b = tmp_path / "b.md"
    assert _run(capsys, "rules", "--approve", b, "--store", str(store), "--to", str(to_b))[0] == 0
    (rule,) = _rules_of(to_b)
    assert f"fails with `{B_KEY}` (seen in 2 sessions, 2 calls)" in rule
    assert rule.endswith("`navigate` requires field `url`.")
    to_a = tmp_path / "a.md"
    assert _run(capsys, "rules", "--approve", a, "--store", str(store), "--to", str(to_a))[0] == 0
    (rule,) = _rules_of(to_a)
    assert f"fails with `{A_KEY}`" in rule and "requires field" not in rule


def test_manual_approve_together_or_apart_gives_the_same_rules(tmp_path, capsys):
    store = _shared_key_store(tmp_path)
    _, listing = _run(capsys, "rules", "--store", str(store))
    a, b = _number(listing, A_KEY), _number(listing, B_KEY)
    results = []
    for name, batches in (
        ("together", [[a, b]]),
        ("a-then-b", [[a], [b]]),
        ("b-then-a", [[b], [a]]),
    ):
        to = tmp_path / f"{name}.md"
        for numbers in batches:
            assert (
                _run(
                    capsys, "rules", "--approve", *numbers, "--store", str(store), "--to", str(to)
                )[0]
                == 0
            )
        results.append(_rules_of(to))
    assert len(results[0]) == 2
    assert results[0] == results[1] == results[2]


def _length_boundary_store(tmp_path):
    """One unit, two keys: A (two sessions) at the root, B (ten sessions) at the unknown
    field itself. The listed names fit A's template rule in 599 bytes; B's sessions and
    calls take two digits each, so its template rule is 601 bytes and B gets the plain
    rule."""
    names = [f"{'n' * 20}{i:02d}" for i in range(15)]
    names[0] += "x" * 17
    listed = ", ".join(f"`{name}`" for name in names)
    rest = f"unknown field `abcdef`, expected one of {listed}"
    logs = tmp_path / "logs"
    for name in ("a1", "a2"):
        error = f"invalid arguments for navigate: (root): {rest}"
        claude(logs / f"{name}.jsonl", name, [tool("navigate", error)], day="2026-11-20")
    for n in range(10):
        error = f"invalid arguments for navigate: abcdef: {rest}"
        claude(logs / f"b{n}.jsonl", f"b{n}", [tool("navigate", error)], day="2026-11-20")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    return store


def test_a_key_over_600_bytes_is_left_out_of_its_units_keys(tmp_path, capsys):
    """Approving A and B in any order, together or apart, writes A's template rule and
    B's plain rule: B, whose template rule is too long, never counts as written by A's."""
    from faildex import hints, index
    from faildex.autorule import own_keys, rule_bytes, store_rows, units
    from faildex.store import open_store

    store = _length_boundary_store(tmp_path)
    _, listing = _run(capsys, "rules", "--store", str(store))
    a = _number(listing, "navigate: (root): unknown field")
    b = _number(listing, "navigate: abcdef: unknown field")
    db = open_store(store)
    try:
        found = units(store_rows(db)[0], hints.usable(store, index.fingerprint(store)))
    finally:
        db.close()
    (unit,) = found
    a_key, b_key = sorted(unit.sigs, key=lambda sig: unit.sigs[sig])
    assert (rule_bytes(unit, a_key), rule_bytes(unit, b_key)) == (599, 601)

    results = {}
    for name, batches in (
        ("together a-b", [[a, b]]),
        ("together b-a", [[b, a]]),
        ("apart a-b", [[a], [b]]),
        ("apart b-a", [[b], [a]]),
    ):
        to = tmp_path / f"{name}.md"
        for numbers in batches:
            argv = ("rules", "--approve", *numbers, "--store", str(store), "--to", str(to))
            assert _run(capsys, *argv)[0] == 0
        results[name] = _rules_of(to)
    kinds = {
        name: sorted(
            ("A template" if rule == f"- {unit.rule(sig=a_key)}" else "A other")
            if a_key in rule
            else ("B plain" if b_key in rule and "no recovery on record yet" in rule else "B other")
            for rule in rules
        )
        for name, rules in results.items()
    }
    assert kinds == {name: ["A template", "B plain"] for name in results}
    assert len(set(map(tuple, results.values()))) == 1
    assert own_keys(found, unit) == {a_key}


# --- left from review r1 (review r2) ------------------------------------------------

APPROVER = textwrap.dedent(
    """
    import sys
    from faildex.cli import main
    raise SystemExit(main(["rules", "--auto", "--approve", "--store", sys.argv[1], "--to", sys.argv[2]]))
    """
)


def test_two_processes_auto_approving_at_once_write_each_rule_once(tmp_path):
    store, to = _store(tmp_path), tmp_path / "rules.md"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", APPROVER, str(store), str(to)],
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [proc.communicate(timeout=120)[0] for proc in procs]
    assert [proc.returncode for proc in procs] == [0, 0]
    rules = _rules_of(to)
    assert len(rules) == 2 and len(set(rules)) == 2  # nothing lost, nothing twice
    added = sorted(int(out.split("added ")[1].split(" ")[0]) for out in outs)
    assert sum(added) == 2
    assert (tmp_path / ".rules.md.lock").exists()  # the two took turns on the hidden lock
    assert not (tmp_path / "rules.md.lock").exists()


def test_a_store_swap_that_fails_keeps_the_hints_valid(tmp_path, monkeypatch, capsys):
    from faildex import hints, index
    from faildex import store as store_module

    store = _store(tmp_path)
    before = hints.beside(store).read_bytes()
    found = hints.usable(store, index.fingerprint(store))
    assert found
    monkeypatch.setattr(store_module, "_swap", lambda *args: False)
    more = tmp_path / "more"
    claude(more / "z.jsonl", "z", [bash("ls *.md", GLOB)], day="2026-11-29")
    assert main(["ingest", "--store", str(store), "--claude", str(more)]) == 1
    assert hints.beside(store).read_bytes() == before
    assert hints.usable(store, index.fingerprint(store)) == found


def test_a_passing_permission_error_on_the_swap_is_retried(tmp_path, monkeypatch):
    path = tmp_path / "rules.md"
    path.write_bytes(b"# mine\n")
    real = os.replace
    tries = []

    def flaky(src, dst):
        tries.append(dst)
        if len(tries) == 1:
            raise PermissionError("in use")  # what Windows says while a reader has it open
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    assert rulesfile.append(path, _entries("a")) == ["- rule a\n"]
    assert len(tries) == 2
    assert path.read_bytes() == b"# mine\n- rule a\n" and _temps(tmp_path) == []


# --- the lock is a hidden file beside the rules file -------------------------------


def test_the_lock_is_a_hidden_file_beside_the_rules_file(tmp_path, capsys):
    path = tmp_path / "rules.md"
    rulesfile.append(path, _entries("a"))
    assert sorted(p.name for p in tmp_path.iterdir()) == [".rules.md.lock", "rules.md"]

    store, to = _store(tmp_path / "s"), tmp_path / "approved.md"
    code, _ = _run(capsys, "rules", "--auto", "--approve", "--store", str(store), "--to", str(to))
    assert code == 0 and to.exists()
    assert (tmp_path / ".approved.md.lock").exists()
    assert not [
        p.name for p in tmp_path.iterdir() if p.name.endswith(".md.lock") and p.name[0] != "."
    ]


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
@pytest.mark.parametrize("auto", [False, True])
def test_a_read_only_rules_file_is_not_written(tmp_path, capsys, auto):
    """The user took write permission off the rules file: nothing is written, the reason
    and what to do are printed, and the exit code says it failed."""
    store, to = _store(tmp_path), tmp_path / "rules.md"
    to.write_text("# My rules (frozen)\n")
    to.chmod(0o444)
    try:
        approve = ["--auto", "--approve"] if auto else ["--approve", "1"]
        code, out = _run(capsys, "rules", *approve, "--store", str(store), "--to", str(to))
        assert code == 1
        assert to.read_text() == "# My rules (frozen)\n"
        assert "is read-only: nothing written" in out
        assert "make it writable or write to another file with --to" in out
        assert not _temps(tmp_path)
    finally:
        to.chmod(0o644)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
def test_append_refuses_a_read_only_file(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("x\n")
    path.chmod(0o444)
    try:
        with pytest.raises(rulesfile.ReadOnly):
            rulesfile.append(path, _entries("a"))
        assert path.read_text() == "x\n"
    finally:
        path.chmod(0o644)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions; root writes read-only files anyway",
)
def test_a_read_only_folder_as_the_rules_file_is_not_called_a_read_only_file(tmp_path, capsys):
    """`--to` names a folder (here a read-only one): the usual could-not-write error, not
    the read-only file message."""
    store, to = _store(tmp_path), tmp_path / "locked"
    to.mkdir()
    to.chmod(0o555)
    try:
        code, out = _run(capsys, "rules", "--approve", "1", "--store", str(store), "--to", str(to))
        assert code == 1
        assert "is read-only" not in out and "could not write" in out
    finally:
        to.chmod(0o755)
