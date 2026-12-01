"""`faildex rules --auto`: the preview of the automatic rules, and its approval (plan S8-S10).
Synthetic logs only; every store is a fresh one in the test's folder."""

import hashlib
import json
import re

import pytest
from autolog import FIELD, GLOB, MISSING, REF, bash, claude, tool

from faildex import hints, index
from faildex.cli import main

GLOB_SIG = "no matches found: <glob>"
DAY = "2026-11-2{}"


def _logs(root):
    """Glob and field units in three conversations each; a ref unit in two; a `missing`
    unit in three, but its key also has another unit (a conflict); a recurring key that
    is no known wording."""
    other = "invalid arguments for navigate: (root): missing field `href`"
    for n, name in enumerate(["a", "b", "c"]):
        claude(
            root / f"{name}.jsonl",
            name,
            [
                bash("ls *.py", GLOB),
                tool("mcp__srv__act", FIELD, page=1, action="click"),
                tool("mcp__srv__navigate", MISSING),
                bash("cat x", "cat: x: No such file or directory"),
            ],
            day=DAY.format(n),
        )
    claude(root / "d.jsonl", "d", [tool("act", REF), tool("navigate", other)], day=DAY.format(3))
    claude(root / "e.jsonl", "e", [tool("act", REF)], day=DAY.format(4))


@pytest.fixture
def store(tmp_path):
    logs = tmp_path / "logs"
    _logs(logs)
    path = tmp_path / "store"
    assert main(["ingest", "--store", str(path), "--claude", str(logs)]) == 0
    return path


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _preview(store, to, capsys, *extra) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["rules", "--auto", "--store", str(store), "--to", str(to), *extra])
    return code, capsys.readouterr().out


def test_preview_lists_the_rules_reasons_and_the_command(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    code, out = _preview(store, to, capsys)
    assert code == 0
    assert "fails with `no matches found: <glob>`" in out
    assert (
        "`act` rejected that field; the error listed the accepted fields: fields, kind, page, ref."
        in out
    )
    assert "3 sessions, 3 calls" in out
    list_id = re.search(r"\(list ([0-9a-f]{8})\)", out).group(1)
    assert f"faildex rules --auto --approve --expect {list_id} --store " in out
    assert f"--to {to}" in out
    # Left out: the `missing` unit and the other one on its key conflict; the ref unit
    # is seen in two conversations.
    assert "conflict 2" in out and "under 3 sessions 1" in out
    assert "not a known wording 1" in out
    assert "invalid arguments for navigate: (root): missing field <s>" in out  # the conflict
    assert not to.exists()


def test_preview_never_writes_the_rules_file(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text("# mine\n- When `x` fails with `y` (seen in 1 sessions, 1 calls): z\n")
    before = _sha(to)
    assert _preview(store, to, capsys)[0] == 0
    assert _sha(to) == before


def test_preview_leaves_out_what_the_file_already_has(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    to.write_text(f"- When `ls` fails with `{GLOB_SIG}` (seen in 9 sessions, 9 calls): x\n")
    code, out = _preview(store, to, capsys)
    assert code == 0
    assert "already a rule 1" in out
    assert "fails with `no matches found: <glob>`" not in out.split("Left out")[0]


def test_top_and_min_sessions_do_not_apply(store, tmp_path, capsys):
    to = tmp_path / "rules.md"
    _, plain = _preview(store, to, capsys)
    _, other = _preview(store, to, capsys, "--top", "1", "--min-sessions", "9")
    assert plain == other


def test_auto_without_to_is_a_usage_error(store, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["rules", "--auto", "--store", str(store)])
    assert stop.value.code == 2
    assert "--to" in capsys.readouterr().err


@pytest.mark.parametrize(
    "spoil",
    [
        lambda path: path.unlink(),
        lambda path: path.write_text(
            json.dumps({**json.loads(path.read_text()), "complete": False})
        ),
        lambda path: path.write_text(
            json.dumps({**json.loads(path.read_text()), "store_fp": "0" * 64})
        ),
    ],
)
def test_preview_asks_for_a_full_ingest_when_hints_cannot_be_trusted(
    store, tmp_path, capsys, spoil
):
    spoil(hints.beside(store))
    to = tmp_path / "rules.md"
    code, out = _preview(store, to, capsys)
    assert code == 1
    assert "full `faildex ingest" in out
    assert not to.exists()


def test_preview_with_nothing_to_write(tmp_path, capsys):
    logs = tmp_path / "logs"
    claude(logs / "a.jsonl", "a", [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    code, out = _preview(store, tmp_path / "rules.md", capsys)
    assert code == 0
    assert "No rule to write automatically" in out
    assert "--approve" not in out


def test_preview_in_korean_keeps_the_rule_text_english(store, tmp_path, capsys):
    capsys.readouterr()
    to = tmp_path / "rules.md"
    assert main(["rules", "--auto", "--lang", "ko", "--store", str(store), "--to", str(to)]) == 0
    out = capsys.readouterr().out
    assert "자동 규칙" in out
    assert "fails with `no matches found: <glob>`" in out


def test_hints_fingerprint_is_the_store_fingerprint(store):
    assert json.loads(hints.beside(store).read_text())["store_fp"] == index.fingerprint(store)


def _swap_after_first_fingerprint(monkeypatch):
    """The store's fingerprint as read before the hints are checked, then as if an ingest
    swapped in a new store right after that check."""
    real = index.fingerprint
    calls = []

    def fingerprint(store):
        calls.append(store)
        return real(store) if len(calls) == 1 else "0" * 64

    monkeypatch.setattr(index, "fingerprint", fingerprint)


@pytest.mark.parametrize("approve", [False, True])
def test_hints_of_one_store_never_mix_with_another(store, tmp_path, capsys, monkeypatch, approve):
    to = tmp_path / "rules.md"
    _swap_after_first_fingerprint(monkeypatch)
    extra = ["--approve"] if approve else []
    code, out = _preview(store, to, capsys, *extra)
    assert code == 1 and "full `faildex ingest" in out
    assert "fails with" not in out and not to.exists()


def test_preview_says_nothing_was_left_out(tmp_path, capsys):
    logs = tmp_path / "logs"
    for name in "abc":
        claude(logs / f"{name}.jsonl", name, [bash("ls *.py", GLOB)])
    store = tmp_path / "store"
    assert main(["ingest", "--store", str(store), "--claude", str(logs)]) == 0
    code, out = _preview(store, tmp_path / "rules.md", capsys)
    assert code == 0 and "Left out: nothing" in out and "not a known wording" not in out
