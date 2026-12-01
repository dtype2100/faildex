"""`faildex rules --approved --to FILE`: the rules a file holds, with what the store knows of
each (plan S11). Synthetic data only."""

import pytest
from autolog import GLOB, REF, bash, claude, tool

from faildex.cli import main


@pytest.fixture
def store(tmp_path):
    logs = tmp_path / "logs"
    claude(logs / "a.jsonl", "a", [bash("ls *.py", GLOB)], day="2026-11-20")
    claude(logs / "b.jsonl", "b", [bash("ls *.md", GLOB)], day="2026-11-22")
    claude(logs / "b-sub.jsonl", "b", [bash("ls *.txt", GLOB)], agent_id="x", day="2026-11-23")
    claude(logs / "c.jsonl", "c", [tool("act", REF)], day="2026-11-21")
    path = tmp_path / "store"
    assert main(["ingest", "--store", str(path), "--claude", str(logs)]) == 0
    return path


def _run(capsys, store, to) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["rules", "--approved", "--store", str(store), "--to", str(to)])
    return code, capsys.readouterr().out


def test_a_missing_file_is_named_not_counted(store, tmp_path, capsys):
    """QA1 A10: a missing file (a typo in --to, say) was listed as '0 rules', exit 0."""
    code, out = _run(capsys, store, tmp_path / "none.md")
    assert code == 1 and out.startswith("error: no rules file at")
    assert not (tmp_path / "none.md").exists()


def test_each_rule_with_its_sessions_and_last_failure(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text(
        "# Rules learned from recurring failures (faildex)\n\n"
        "- When `zsh` fails with `no matches found: <glob>` (seen in 9 sessions, 9 calls): x\n"
        "  Evidence: /l:1\n"
        "- When `act` fails with `act failed: unknown ref e<n>; take a new snapshot.` "
        "(seen in 1 sessions, 1 calls): y\n"
    )
    code, out = _run(capsys, store, to)
    assert code == 0 and "2 rules" in out
    glob = next(line for line in out.splitlines() if "no matches found: <glob>" in line)
    # Three failed calls in two conversations (the subagent counts with `b`).
    assert "`zsh`" in glob and "2 sessions" in glob and "2026-11-23" in glob
    ref = next(line for line in out.splitlines() if "unknown ref" in line)
    assert "`act`" in ref and "1 sessions" in ref and "2026-11-21" in ref


def test_a_rule_the_store_never_saw_has_zero_sessions(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text(
        "- When `git` fails with `fatal: nothing here` (seen in 3 sessions, 3 calls): x\n"
    )
    code, out = _run(capsys, store, to)
    line = next(line for line in out.splitlines() if "fatal: nothing here" in line)
    assert code == 0 and "0 sessions" in line and line.rstrip().endswith("-")


def test_an_older_raw_shell_key_counts_as_the_pooled_one(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text(
        "- When `ls` fails with `(eval):1: no matches found: *.py` (seen in 1 sessions, 1 calls): x\n"
    )
    code, out = _run(capsys, store, to)
    line = next(line for line in out.splitlines() if "no matches found" in line)
    assert code == 0 and "`no matches found: <glob>`" in line and "2 sessions" in line


def test_a_failure_without_any_time_shows_a_dash(tmp_path, capsys):
    import json

    logs = tmp_path / "logs"
    path = claude(logs / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    for line in lines:
        line.pop("timestamp")
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    to = tmp_path / "rules.md"
    to.write_text(
        "- When `zsh` fails with `no matches found: <glob>` (seen in 1 sessions, 1 calls): x\n"
    )
    code, out = _run(capsys, store, to)
    line = next(line for line in out.splitlines() if "no matches found" in line)
    assert code == 0 and "1 sessions" in line and line.rstrip().endswith("-")


def test_exit_rules_and_unreadable_lines(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text(
        "- When `make` exits with code 2 and prints nothing useful (seen in 2 sessions, 2 calls): x\n"
        "- When something I wrote by hand\n"
        "- When `zsh` fails with a broken line\n"
        "- a note that is not a rule\n"
    )
    code, out = _run(capsys, store, to)
    assert code == 0 and "1 rules" in out
    assert "`make exited 2`" in out
    assert "2 lines" in out  # the two `- When` lines that could not be read


@pytest.mark.parametrize(
    "argv",
    [["--approved"], ["--approved", "--auto"], ["--approved", "--approve", "1"]],
)
def test_usage_errors(tmp_path, argv):
    to = [] if argv == ["--approved"] else ["--to", str(tmp_path / "r.md")]
    with pytest.raises(SystemExit) as stop:
        main(["rules", *argv, *to])
    assert stop.value.code == 2


# An automatic rule counts as it was written: over every key of its unit (`Unit.rule`).

FIELD_K1 = (
    "invalid arguments for act: action: unknown field `action`, "
    "expected one of `page`, `kind`, `ref`, `fields`"
)
FIELD_K2 = FIELD_K1.replace("action", "mode")  # another key, the same unit


@pytest.fixture
def unit_store(tmp_path):
    """One unit with two failure keys: K1 in one conversation (the newest), K2 in five
    others."""
    logs = tmp_path / "logs"
    for n, name in enumerate("abcde"):
        claude(logs / f"{name}.jsonl", name, [tool("act", FIELD_K2)], day=f"2026-11-2{n}")
    claude(logs / "f.jsonl", "f", [tool("act", FIELD_K1)], day="2026-11-26")
    path = tmp_path / "store"
    assert main(["ingest", "--store", str(path), "--claude", str(logs)]) == 0
    return path


def _auto(capsys, store, to, *extra) -> str:
    capsys.readouterr()
    assert main(["rules", "--auto", "--store", str(store), "--to", str(to), *extra]) == 0
    return capsys.readouterr().out


def test_an_automatic_rule_counts_every_key_of_its_unit(unit_store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    preview = _auto(capsys, unit_store, to)
    assert "6 sessions, 6 calls" in preview
    _auto(capsys, unit_store, to, "--approve")
    assert "(seen in 6 sessions, 6 calls)" in to.read_text()

    code, out = _run(capsys, unit_store, to)

    (line,) = [line for line in out.splitlines() if "unknown field" in line]
    assert code == 0 and "6 sessions" in line and "2026-11-26" in line
    assert "faildex ingest" not in out


def test_a_plain_rule_on_a_unit_key_counts_that_key_only(unit_store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    _auto(capsys, unit_store, to, "--approve")
    held = to.read_text().split("(seen in")[0]  # "- When `act` fails with `<K2>` "
    to.write_text(f"{held}(seen in 5 sessions, 5 calls): my own words, not the template\n")

    code, out = _run(capsys, unit_store, to)

    (line,) = [line for line in out.splitlines() if "unknown field" in line]
    assert code == 0 and "5 sessions" in line and "2026-11-24" in line


def test_without_hints_a_rule_counts_its_key_and_says_so(unit_store, tmp_path, capsys):
    from faildex import hints

    to = tmp_path / "rules.md"
    _auto(capsys, unit_store, to, "--approve")
    hints.beside(unit_store).unlink()

    code, out = _run(capsys, unit_store, to)

    (line,) = [line for line in out.splitlines() if "unknown field" in line]
    assert code == 0 and "5 sessions" in line
    assert sum("faildex ingest" in line for line in out.splitlines()) == 1


def test_the_last_failure_of_a_unit_is_a_utc_day(tmp_path, capsys):
    """A log time with an offset counts on its UTC day, as the store keeps it."""
    logs = tmp_path / "logs"
    for n, name in enumerate("abc"):
        claude(logs / f"{name}.jsonl", name, [tool("act", FIELD_K2)], day=f"2026-11-2{n}")
    late = "2026-11-26T23:30:00-05:00"  # 2026-11-27 04:30 UTC
    claude(logs / "d.jsonl", "d", [tool("act", FIELD_K1, ts=late)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    to = tmp_path / "rules.md"
    _auto(capsys, store, to, "--approve")
    assert "(seen in 4 sessions, 4 calls)" in to.read_text()

    code, out = _run(capsys, store, to)

    (line,) = [line for line in out.splitlines() if "unknown field" in line]
    assert code == 0 and "4 sessions" in line and "2026-11-27" in line
