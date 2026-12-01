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
