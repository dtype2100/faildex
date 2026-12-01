"""QA1 A02: `faildex rules --approve N` reads N in the list the reader saw, and says so when
a number is not in it, instead of writing nothing with exit 0."""

import pytest

from faildex.cli import main


def _run(capsys, *argv):
    code = main(list(argv))
    return code, capsys.readouterr().out


def test_a_number_past_the_default_list_asks_for_top(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approve", "12", "--to", str(to))
    assert code == 2
    assert "12 is not in the list of 10" in out and "--top 25" in out
    assert not to.exists()


def test_the_same_number_with_its_top_is_written(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    argv = ["rules", "--store", str(public_copy), "--top", "25", "--approve", "12", "--to", str(to)]
    code, out = _run(capsys, *argv)
    assert code == 0 and "added 1 rule(s)" in out


@pytest.mark.parametrize("number", ["0", "-1", "99"])
def test_numbers_outside_every_list_are_refused(public_copy, tmp_path, capsys, number):
    to = tmp_path / "rules.md"
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approve", number, "--to", str(to))
    assert code == 2 and f"{number} is not" in out
    assert not to.exists()


def test_one_bad_number_writes_none_of_the_others(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    code, _ = _run(capsys, "rules", "--store", str(public_copy), "--approve", "1", "12", "--to", str(to))
    assert code == 2 and not to.exists()


def test_a_number_given_twice_is_refused(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approve", "1", "1", "--to", str(to))
    assert code == 2 and "1 is given twice" in out
    assert not to.exists()


def test_writing_no_rule_is_not_a_success(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    assert _run(capsys, "rules", "--store", str(public_copy), "--approve", "1", "--to", str(to))[0] == 0
    before = to.read_text(encoding="utf-8")
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approve", "1", "--to", str(to))
    assert code == 1 and "added 0 rule(s)" in out and "already" in out
    assert to.read_text(encoding="utf-8") == before


# --- QA1 A10: --approved on a file that is not there, a folder or not text ------------------


def test_approved_on_a_missing_file_says_so(public_copy, tmp_path, capsys):
    to = tmp_path / "faildex-rulez.md"
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approved", "--to", str(to))
    assert code == 1 and out.startswith("error: no rules file at")


def test_approved_on_a_folder_says_so(public_copy, tmp_path, capsys):
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approved", "--to", str(tmp_path))
    assert code == 1 and "is a folder" in out


@pytest.mark.parametrize("data", ["﻿rules".encode("utf-16"), b"\x00\x01\x02binary"])
def test_approved_on_a_file_that_is_not_utf8_text_says_so(public_copy, tmp_path, capsys, data):
    to = tmp_path / "rules.md"
    to.write_bytes(data)
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approved", "--to", str(to))
    assert code == 1 and "not UTF-8 text" in out


def test_approved_on_an_empty_file_is_zero_rules(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text("", encoding="utf-8")
    code, out = _run(capsys, "rules", "--store", str(public_copy), "--approved", "--to", str(to))
    assert code == 0 and out.startswith("0 rules in")


def test_approve_on_a_store_with_no_recurring_failure_says_so(tmp_path, capsys):
    """Review S7: it pointed at 'faildex rules --top 0', which --top refuses."""
    from pathlib import Path

    from faildex.cli import main as run

    store = tmp_path / "store"
    log = Path(__file__).parent / "fixtures" / "codex_local"
    assert run(["ingest", "--codex-sessions", str(log), "--store", str(store)]) == 0
    capsys.readouterr()
    to = tmp_path / "rules.md"
    code, out = _run(capsys, "rules", "--store", str(store), "--approve", "1", "--to", str(to))
    assert code == 2 and "--top 0" not in out
    assert "no failure has recurred" in out and not to.exists()
