"""K9: `faildex link` lets Claude Code write the requirement lists without asking: with the
gate hooks it adds `Edit` and `Read` rules for `~/.faildex/asks` to `permissions.allow`
in ~/.claude/settings.json, records them in ~/.faildex-link.json, and takes out only
those (`--no-gates`, `--no-hooks claude`, `--remove`). A rule of the same text the user
wrote stays theirs.

Every test works in a temporary home; none touches the real one.
"""

import json
import os
from pathlib import Path

import pytest

from faildex.link import ALLOW_KEY, ALLOW_UNDONE, ASKS_LINK, _rule_path, asks_rules, link, unlink


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _settings(home: Path) -> dict:
    return json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))


def _write(home: Path, data: dict) -> None:
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _record(home: Path) -> dict:
    path = home / ".faildex-link.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _allow(home: Path) -> list:
    return _settings(home).get("permissions", {}).get("allow", [])


def test_link_adds_edit_and_read_on_the_list_folder_and_records_them(home, tmp_path):
    link(tmp_path / "rules.md", home)
    expected = _rule_path(os.path.realpath(home / ".faildex" / "asks"))  # //c/... on Windows
    assert expected.startswith("//") and expected.endswith("/.faildex/asks/**")
    assert f"Edit({expected})" in _allow(home) and f"Read({expected})" in _allow(home)
    assert _allow(home) == asks_rules(home)
    assert _record(home)[ALLOW_KEY] == asks_rules(home)
    before = (home / ".claude" / "settings.json").read_bytes()
    link(tmp_path / "rules.md", home)  # again: nothing twice
    assert (home / ".claude" / "settings.json").read_bytes() == before


def test_remove_takes_out_only_the_rules_link_added(home, tmp_path):
    _write(home, {"permissions": {"allow": ["Bash(ls:*)"], "deny": ["Read(./.env)"]}})
    link(tmp_path / "rules.md", home)
    assert _allow(home) == ["Bash(ls:*)", *asks_rules(home)]
    unlink(tmp_path / "rules.md", home)
    assert _settings(home)["permissions"] == {"allow": ["Bash(ls:*)"], "deny": ["Read(./.env)"]}
    assert ALLOW_KEY not in _record(home)


def test_remove_leaves_no_empty_permissions_behind(home, tmp_path):
    link(tmp_path / "rules.md", home)
    unlink(tmp_path / "rules.md", home)
    assert "permissions" not in _settings(home)


def test_a_rule_the_user_wrote_stays_theirs(home, tmp_path):
    mine = asks_rules(home)[0]
    _write(home, {"permissions": {"allow": [mine]}})
    link(tmp_path / "rules.md", home)
    assert _allow(home) == [mine, *asks_rules(home)[1:]]  # not added twice
    assert mine not in _record(home)[ALLOW_KEY]
    unlink(tmp_path / "rules.md", home)
    assert _allow(home) == [mine]  # link did not add it: it stays


def test_no_gates_adds_none_and_takes_out_those_link_added(home, tmp_path):
    link(tmp_path / "rules.md", home, gates=False)
    assert "permissions" not in _settings(home) and ALLOW_KEY not in _record(home)
    link(tmp_path / "rules.md", home, gates=True)
    assert _allow(home) == asks_rules(home)
    link(tmp_path / "rules.md", home, gates=False)
    assert "permissions" not in _settings(home) and ALLOW_KEY not in _record(home)
    link(tmp_path / "rules.md", home)  # remembered: still none
    assert "permissions" not in _settings(home)


def test_no_hooks_for_claude_takes_them_out(home, tmp_path):
    link(tmp_path / "rules.md", home)
    link(tmp_path / "rules.md", home, hooks_off={"claude"})
    assert "permissions" not in _settings(home) and ALLOW_KEY not in _record(home)


def test_a_dry_run_writes_no_rule(home, tmp_path):
    link(tmp_path / "rules.md", home, dry_run=True)
    assert not (home / ".claude" / "settings.json").exists()


def test_permissions_of_another_shape_are_left_alone(home, tmp_path):
    _write(home, {"permissions": {"allow": "Bash"}})
    link(tmp_path / "rules.md", home)
    data = _settings(home)
    assert data["permissions"] == {"allow": "Bash"}
    assert "Stop" in data["hooks"]  # the hooks still go in
    assert ALLOW_KEY not in _record(home)


def test_a_moved_folder_gets_new_rules_and_the_old_ones_go(home, tmp_path):
    link(tmp_path / "rules.md", home)
    old = [rule.replace("/home/", "/old-home/") for rule in asks_rules(home)]
    record = _record(home)
    record[ALLOW_KEY] = old  # as an earlier link wrote them for another place
    (home / ".faildex-link.json").write_text(json.dumps(record), encoding="utf-8")
    _write(home, {**_settings(home), "permissions": {"allow": old}})
    link(tmp_path / "rules.md", home)
    assert _allow(home) == asks_rules(home)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_home_behind_a_symlink_gets_rules_for_both_paths(tmp_path, monkeypatch):
    real = tmp_path / "real"
    (real / ".faildex" / "asks").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    monkeypatch.setenv("HOME", str(alias))
    rules = asks_rules(alias)
    for path in (f"//{str(alias).lstrip('/')}", f"//{os.path.realpath(real).lstrip('/')}"):
        assert f"Edit({path}/.faildex/asks/**)" in rules and f"Read({path}/.faildex/asks/**)" in rules


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        ("/Users/a/.faildex/asks", "//Users/a/.faildex/asks/**"),
        ("C:\\Users\\a\\.faildex\\asks", "//c/Users/a/.faildex/asks/**"),
        ("D:/x/asks/", "//d/x/asks/**"),
        ("/home/Finance (2024)/asks", "//home/Finance (2024)/asks/**"),
        ("/home/a*b/asks", None),
        ("/home/[x]/asks", None),
        ("\\\\server\\share\\asks", None),
        ("relative/asks", None),
    ],
)
def test_the_rule_path(path, rule):
    assert _rule_path(path) == rule


# PR #86 round 1 ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "C:\\", "c:/", "D:"])
def test_a_root_is_no_rule_path(path):
    """agy P2: the root of a file system or a drive would make `//**` or `//c/**`."""
    assert _rule_path(path) is None


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("where", ["root", "home", "faildex", "elsewhere"])
def test_a_list_folder_that_is_a_symlink_gets_no_rule(home, tmp_path, where):
    """Codex and agy P1: a symlink at ~/.faildex/asks to `/`, the home, ~/.faildex or any
    other folder would let the agent write there; link adds no rule and says why."""
    (home / ".faildex").mkdir()
    target = {
        "root": Path("/"),
        "home": home,
        "faildex": home / ".faildex",
        "elsewhere": tmp_path / "lists",
    }[where]
    target.mkdir(exist_ok=True)
    (home / ".faildex" / "asks").symlink_to(target)
    assert asks_rules(home) == []
    steps = link(tmp_path / "rules.md", home)
    assert "permissions" not in _settings(home) and ALLOW_KEY not in _record(home)
    assert "Stop" in _settings(home)["hooks"]  # the gates still go in
    (step,) = [step for step in steps if step.note == ASKS_LINK]
    assert step.status == "skipped" and step.where == home / ".faildex" / "asks"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_rules_an_earlier_link_added_go_once_the_folder_is_a_symlink(home, tmp_path):
    link(tmp_path / "rules.md", home)
    assert _allow(home) == asks_rules(home)
    folder = home / ".faildex" / "asks"
    if folder.exists():
        folder.rmdir()
    folder.parent.mkdir(exist_ok=True)
    folder.symlink_to(home)
    link(tmp_path / "rules.md", home)
    assert "permissions" not in _settings(home) and ALLOW_KEY not in _record(home)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_faildex_folder_behind_a_symlink_still_gets_its_rules(home, tmp_path):
    """Only the list folder itself must not be a symlink: ~/.faildex may lead elsewhere,
    and the list folder in it gets rules for both paths."""
    store = tmp_path / "store"
    (store / "asks").mkdir(parents=True)
    (home / ".faildex").symlink_to(store)
    rules = asks_rules(home)
    real = _rule_path(os.path.realpath(store / "asks"))
    assert f"Edit({real})" in rules and f"Edit({_rule_path(str(home / '.faildex' / 'asks'))})" in rules


def _failing_record(monkeypatch):
    real = Path.write_text

    def write_text(self, *args, **kwargs):
        if self.name == ".faildex-link.json":
            raise PermissionError(13, "denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)


def test_rules_added_are_taken_back_when_the_record_cannot_be_written(home, tmp_path, monkeypatch):
    """Codex P1: settings.json got the rules but ~/.faildex-link.json could not record
    them; a later --no-gates or --remove would take them for the user's and leave them."""
    _write(home, {"permissions": {"allow": ["Bash(ls:*)"]}})
    _failing_record(monkeypatch)
    steps = link(tmp_path / "rules.md", home)
    assert _settings(home)["permissions"] == {"allow": ["Bash(ls:*)"]}
    assert "Stop" in _settings(home)["hooks"]
    assert any(step.note == ALLOW_UNDONE for step in steps)


def test_rules_already_recorded_stay_when_the_record_cannot_be_written(home, tmp_path, monkeypatch):
    link(tmp_path / "rules.md", home)
    _failing_record(monkeypatch)
    steps = link(tmp_path / "rules.md", home)
    assert _allow(home) == asks_rules(home)  # still recorded by the earlier link
    assert not any(step.note == ALLOW_UNDONE for step in steps)


@pytest.mark.parametrize(
    "run",
    [
        lambda rules, home: unlink(rules, home),
        lambda rules, home: link(rules, home, hooks_off={"claude"}),
    ],
    ids=["remove", "no-hooks-claude"],
)
def test_no_settings_file_clears_the_rules_link_owned(home, tmp_path, run):
    """agy P1: with settings.json gone, --remove and --no-hooks claude kept
    `claude_allow`, and a later run took out the same rule the user then wrote."""
    link(tmp_path / "rules.md", home)
    (home / ".claude" / "settings.json").unlink()
    run(tmp_path / "rules.md", home)
    assert ALLOW_KEY not in _record(home)
    mine = asks_rules(home)
    _write(home, {"permissions": {"allow": mine}})
    unlink(tmp_path / "rules.md", home)
    assert _allow(home) == mine


@pytest.mark.parametrize("value", [None, 3, "Edit(//x/**)", [1], {"a": "b"}])
def test_an_ownership_record_with_rules_of_another_shape_is_refused(home, tmp_path, value):
    """agy P1: `claude_allow` must be a list of strings, as every other key is checked."""
    link(tmp_path / "rules.md", home)
    record = _record(home)
    record[ALLOW_KEY] = value
    (home / ".faildex-link.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid faildex link ownership file"):
        link(tmp_path / "rules.md", home)
