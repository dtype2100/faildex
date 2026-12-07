"""`faildex link` gives Grok Build the rules: `<grok home>/rules/faildex-rules.md` (the grok
home is $GROK_HOME, else ~/.grok) becomes a link to the rules file, which Grok loads as a
global rule in every folder. Where links cannot be made it gets a copy, and says so. A
file of the user's there is never replaced; `--remove` takes out only what link made (a
copy only while it is as link wrote it). What link made is recorded in the `grok` entry
of ~/.faildex-link.json, apart from the home-relative `files`.

Every test works in a temporary home; none touches the real one.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest

from faildex.cli import main
from faildex.link import check, link, unlink


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GROK_HOME", raising=False)
    return home


@pytest.fixture
def rules(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("# Rules learned from recurring failures (faildex)\n\n- a rule\n")
    return path


def _grok(steps):
    (step,) = [s for s in steps if s.agent == "Grok"]
    return step


def _target(grok_home: Path) -> Path:
    return grok_home / "rules" / "faildex-rules.md"


def _record(home: Path) -> dict:
    return json.loads((home / ".faildex-link.json").read_text())


def _links(tmp_path: Path) -> None:
    """Skip where this file system makes no symbolic links (Windows without the right)."""
    probe = tmp_path / "probe-link"
    try:
        probe.symlink_to(tmp_path)
    except OSError:
        pytest.skip("symlinks unavailable")
    probe.unlink()


def _no_links(monkeypatch):
    def refuse(self, target, target_is_directory=False):
        raise OSError("symbolic links are not allowed here")

    monkeypatch.setattr(Path, "symlink_to", refuse)


def test_no_grok_folder_gets_nothing(home, rules):
    step = _grok(link(rules, home))
    assert step.status == "skipped" and "Grok" in step.note
    assert not (home / ".grok").exists()
    assert "grok" not in _record(home)


def test_a_link_is_made_and_recorded(home, rules, tmp_path):
    _links(tmp_path)
    (home / ".grok").mkdir()
    step = _grok(link(rules, home))
    target = _target(home / ".grok")
    assert step.status == "linked" and step.where == target
    assert target.is_symlink() and target.resolve() == rules.resolve()
    assert _record(home)["grok"] == {"path": str(target), "mode": "link", "made_dir": True}
    assert _grok(link(rules, home)).status == "already"


def test_grok_home_names_the_folder_even_outside_home(home, rules, tmp_path, monkeypatch):
    _links(tmp_path)
    elsewhere = tmp_path / "grok-elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("GROK_HOME", str(elsewhere))
    assert _grok(link(rules, home)).status == "linked"
    assert _target(elsewhere).is_symlink() and not (home / ".grok").exists()
    assert _record(home)["grok"]["path"] == str(_target(elsewhere))
    assert _grok(check(rules, home)).status == "present"
    assert _grok(unlink(rules, home)).status == "removed"
    assert not _target(elsewhere).exists() and not _target(elsewhere).is_symlink()


def test_a_user_file_there_is_not_replaced(home, rules):
    target = _target(home / ".grok")
    target.parent.mkdir(parents=True)
    target.write_text("my own rules\n")
    step = _grok(link(rules, home))
    assert step.status == "skipped" and "not replaced" in step.note
    assert target.read_text() == "my own rules\n"
    assert _grok(unlink(rules, home)).status == "skipped"
    assert target.read_text() == "my own rules\n"


def test_someone_elses_link_there_is_not_replaced(home, rules, tmp_path):
    _links(tmp_path)
    target = _target(home / ".grok")
    target.parent.mkdir(parents=True)
    other = tmp_path / "other.md"
    other.write_text("x\n")
    target.symlink_to(other)
    assert _grok(link(rules, home)).status == "skipped"
    assert target.resolve() == other.resolve()
    assert _grok(unlink(rules, home)).status == "skipped" and target.is_symlink()


def test_remove_takes_the_link_out(home, rules, tmp_path):
    _links(tmp_path)
    (home / ".grok").mkdir()
    link(rules, home)
    assert _grok(unlink(rules, home, dry_run=True)).status == "would remove"
    assert _target(home / ".grok").is_symlink()
    assert _grok(unlink(rules, home)).status == "removed"
    assert not _target(home / ".grok").is_symlink()
    assert (home / ".grok").is_dir()
    assert _grok(unlink(rules, home)).status == "absent"


def test_without_links_a_copy_is_made_said_and_recorded(home, rules, monkeypatch):
    (home / ".grok").mkdir()
    _no_links(monkeypatch)
    step = _grok(link(rules, home))
    target = _target(home / ".grok")
    assert step.status == "copied" and "copy" in step.note
    assert not target.is_symlink() and "- a rule" in target.read_text()
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    assert _record(home)["grok"] == {
        "path": str(target),
        "mode": "copy",
        "hash": digest,
        "made_dir": True,
    }
    # Approved rules reach the copy on the next link, while it is as link wrote it.
    rules.write_text(rules.read_text() + "- another rule\n")
    assert _grok(link(rules, home)).status == "copied"
    assert "- another rule" in target.read_text()
    assert _grok(unlink(rules, home)).status == "removed" and not target.exists()


def test_an_edited_copy_is_neither_refreshed_nor_removed(home, rules, monkeypatch, capsys):
    (home / ".grok").mkdir()
    _no_links(monkeypatch)
    link(rules, home)
    target = _target(home / ".grok")
    target.write_text(target.read_text() + "my note\n")
    step = _grok(link(rules, home))
    assert step.status == "skipped" and "changed by you" in step.note
    assert target.read_text().endswith("my note\n")
    step = _grok(unlink(rules, home))
    assert step.status == "skipped" and target.exists()
    assert _record(home)["grok"]["mode"] == "copy"  # kept, so --remove can still tell it


def test_a_dry_run_writes_nothing(home, rules):
    (home / ".grok").mkdir()
    assert _grok(link(rules, home, dry_run=True)).status == "would link"
    assert not (home / ".grok" / "rules").exists()


def test_a_symlinked_folder_on_the_way_is_left_alone(home, rules, tmp_path):
    _links(tmp_path)
    (home / ".grok").mkdir()
    real = tmp_path / "real-rules"
    real.mkdir()
    (home / ".grok" / "rules").symlink_to(real, target_is_directory=True)
    step = _grok(link(rules, home))
    assert step.status == "skipped" and "symlink" in step.note
    assert list(real.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="a POSIX root")
def test_the_folder_check_stops_at_the_file_system_root(home, rules, monkeypatch):
    """$GROK_HOME may be anywhere: the walk up from the target ends at the grok home or at
    the root, never looping (contract v5.2 Q)."""
    from faildex.link import _under_symlink

    assert _under_symlink(Path("/a/b/c/faildex-rules.md"), Path("/x/y")) is False
    assert _under_symlink(Path("/"), Path("/x")) is False


def test_check_reports_it(home, rules, tmp_path):
    _links(tmp_path)
    assert _grok(check(rules, home)).status == "skipped"  # no grok folder
    (home / ".grok").mkdir()
    assert _grok(check(rules, home)).status == "absent"
    link(rules, home)
    assert _grok(check(rules, home)).status == "present"


def test_a_damaged_grok_record_is_refused(home, rules):
    (home / ".faildex-link.json").write_text(
        json.dumps({"files": [], "dirs": [], "grok": {"path": 3, "mode": "link"}})
    )
    with pytest.raises(ValueError):
        link(rules, home)


def test_the_command_line_says_it(home, rules, tmp_path, capsys):
    _links(tmp_path)
    (home / ".grok").mkdir()
    assert main(["link", "--rules", str(rules)]) == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("Grok"))
    assert "linked" in line and "faildex-rules.md" in line
    assert main(["--lang", "ko", "link", "--remove", "--rules", str(rules)]) == 0
    assert not _target(home / ".grok").is_symlink()


def test_a_grok_record_outlives_a_run_that_finds_no_grok(home, rules, tmp_path, monkeypatch):
    """A copy made under one $GROK_HOME stays removable after a link run without it
    (review r1 P2-5): the record is kept while its file is still there."""
    elsewhere = tmp_path / "grok-elsewhere"
    elsewhere.mkdir()
    _no_links(monkeypatch)
    monkeypatch.setenv("GROK_HOME", str(elsewhere))
    assert _grok(link(rules, home)).status == "copied"
    entry = _record(home)["grok"]
    monkeypatch.delenv("GROK_HOME")
    assert _grok(link(rules, home)).status == "skipped"  # no ~/.grok
    assert _record(home)["grok"] == entry
    monkeypatch.setenv("GROK_HOME", str(elsewhere))
    assert _grok(unlink(rules, home)).status == "removed"
    assert not _target(elsewhere).exists()


def test_a_grok_record_whose_file_is_gone_is_dropped(home, rules, tmp_path, monkeypatch):
    elsewhere = tmp_path / "grok-elsewhere"
    elsewhere.mkdir()
    _no_links(monkeypatch)
    monkeypatch.setenv("GROK_HOME", str(elsewhere))
    link(rules, home)
    _target(elsewhere).unlink()
    monkeypatch.delenv("GROK_HOME")
    link(rules, home)
    assert "grok" not in _record(home)


def test_remove_takes_out_the_rules_folder_link_made_when_empty(home, rules, monkeypatch):
    (home / ".grok").mkdir()
    _no_links(monkeypatch)
    link(rules, home)
    assert _record(home)["grok"]["made_dir"] is True
    assert _grok(unlink(rules, home)).status == "removed"
    assert not (home / ".grok" / "rules").exists() and (home / ".grok").is_dir()


def test_a_rules_folder_that_was_there_or_holds_more_stays(home, rules, monkeypatch):
    _no_links(monkeypatch)
    (home / ".grok" / "rules").mkdir(parents=True)
    link(rules, home)
    assert "made_dir" not in _record(home)["grok"]
    unlink(rules, home)
    assert (home / ".grok" / "rules").is_dir()  # it was there before link
    (home / ".grok" / "rules").rmdir()
    link(rules, home)
    (home / ".grok" / "rules" / "mine.md").write_text("x\n")
    unlink(rules, home)
    assert (home / ".grok" / "rules" / "mine.md").exists()


def test_copies_under_two_grok_homes_are_each_removable(home, rules, tmp_path, monkeypatch):
    """GROK_HOME g1, then g2, both copies (no links): each is recorded, and --remove under
    each grok home takes out its own (review r2 P2-4)."""
    _no_links(monkeypatch)
    g1, g2 = tmp_path / "g1", tmp_path / "g2"
    g1.mkdir()
    g2.mkdir()
    monkeypatch.setenv("GROK_HOME", str(g1))
    assert _grok(link(rules, home)).status == "copied"
    monkeypatch.setenv("GROK_HOME", str(g2))
    assert _grok(link(rules, home)).status == "copied"
    paths = sorted(entry["path"] for entry in _record(home)["grok"])
    assert paths == sorted([str(_target(g1)), str(_target(g2))])
    assert _grok(link(rules, home)).status == "already"  # a second run keeps both
    assert len(_record(home)["grok"]) == 2
    monkeypatch.setenv("GROK_HOME", str(g1))
    assert _grok(unlink(rules, home)).status == "removed"
    assert not _target(g1).exists() and _target(g2).exists()
    assert _record(home)["grok"]["path"] == str(_target(g2))
    monkeypatch.setenv("GROK_HOME", str(g2))
    assert _grok(unlink(rules, home)).status == "removed"
    assert not _target(g2).exists()


def test_a_damaged_entry_in_a_grok_list_is_refused(home, rules):
    good = {"path": "/g/rules/faildex-rules.md", "mode": "link"}
    (home / ".faildex-link.json").write_text(
        json.dumps({"files": [], "dirs": [], "grok": [good, {"path": "/h", "mode": "copy"}]})
    )
    with pytest.raises(ValueError):
        link(rules, home)


# What a dry run and --check say of a copy, and of a file that is not faildex's (r3 P2-4) --


def test_a_dry_run_says_a_copy_would_be_updated_and_writes_nothing(home, rules, monkeypatch):
    (home / ".grok").mkdir()
    _no_links(monkeypatch)
    link(rules, home)
    target = _target(home / ".grok")
    before = target.read_bytes()
    rules.write_text(rules.read_text() + "- another rule\n")
    assert _grok(link(rules, home, dry_run=True)).status == "would update"
    assert target.read_bytes() == before and "another rule" not in target.read_text()


def test_check_tells_a_copy_from_an_edited_one(home, rules, monkeypatch):
    (home / ".grok").mkdir()
    _no_links(monkeypatch)
    link(rules, home)
    target = _target(home / ".grok")
    assert _grok(check(rules, home)).status == "present"
    rules.write_text(rules.read_text() + "- another rule\n")
    assert _grok(check(rules, home)).status == "differs"  # link would refresh it
    link(rules, home)
    assert _grok(check(rules, home)).status == "present"
    target.write_text(target.read_text() + "my note\n")
    assert _grok(check(rules, home)).status == "differs"


def test_check_says_someone_elses_link_differs(home, rules, tmp_path):
    _links(tmp_path)
    target = _target(home / ".grok")
    target.parent.mkdir(parents=True)
    other = tmp_path / "other.md"
    other.write_text("x\n")
    target.symlink_to(other)
    step = _grok(check(rules, home))
    assert step.status == "differs" and str(other.resolve()) in step.note

