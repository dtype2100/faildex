"""README walk-through (2026-12-02): before you have a store of your own, `faildex rules`
reads the public demo logs. A rule approved there would go into the rules file that
`faildex link` gives every agent, so nothing is written from them unless that store is
named with `--store`; the list and `--auto` point to `faildex ingest` instead."""

import shutil
from pathlib import Path

from faildex.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


def _no_store_of_your_own(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no ./store, and the test home has no private store
    monkeypatch.delenv("FAILDEX_STORE", raising=False)


def test_approve_writes_nothing_from_the_public_demo_logs(tmp_path, monkeypatch, capsys):
    _no_store_of_your_own(monkeypatch, tmp_path)
    to = tmp_path / "rules.md"
    assert main(["rules", "--approve", "1", "3", "--to", str(to)]) == 1
    out = capsys.readouterr().out
    assert not to.exists()
    assert "public demo logs" in out and "nothing written" in out
    assert "faildex ingest" in out


def test_auto_approve_writes_nothing_from_the_public_demo_logs(tmp_path, monkeypatch, capsys):
    _no_store_of_your_own(monkeypatch, tmp_path)
    to = tmp_path / "rules.md"
    assert main(["rules", "--auto", "--approve", "--to", str(to)]) == 1
    out = capsys.readouterr().out
    assert not to.exists()
    assert "public demo logs" in out and "faildex ingest" in out
    assert "older than the store" not in out  # a full ingest cannot make demo hints


def test_auto_on_the_public_demo_logs_asks_for_your_own(tmp_path, monkeypatch, capsys):
    _no_store_of_your_own(monkeypatch, tmp_path)
    assert main(["rules", "--auto", "--to", str(tmp_path / "rules.md")]) == 1
    out = capsys.readouterr().out
    assert "public demo logs" in out and "faildex ingest" in out
    assert "older than the store" not in out


def test_the_demo_list_suggests_an_ingest_not_an_approve(tmp_path, monkeypatch, capsys):
    _no_store_of_your_own(monkeypatch, tmp_path)
    assert main(["rules"]) == 0
    out = capsys.readouterr().out
    assert "demo data" in out and "faildex ingest" in out
    assert "--approve" not in out


def test_the_demo_store_named_with_store_can_still_be_approved_from(public_copy, tmp_path, capsys):
    to = tmp_path / "rules.md"
    assert main(["rules", "--store", str(public_copy), "--approve", "1", "--to", str(to)]) == 0
    assert to.is_file()
    assert main(["rules", "--store", str(public_copy), "--top", "1"]) == 0
    assert "--approve 1 --store" in capsys.readouterr().out


def test_inside_a_checkout_approve_points_to_your_own_store(
    public_copy, tmp_path, monkeypatch, capsys
):
    # A checkout's ./store holds the public logs; yours is at ~/.faildex/store.
    _no_store_of_your_own(monkeypatch, tmp_path)
    assert main(["ingest", "--claude", str(FIXTURES / "claude_code")]) == 0
    shutil.copytree(public_copy, tmp_path / "store")
    capsys.readouterr()
    to = tmp_path / "rules.md"
    assert main(["rules", "--approve", "1", "--to", str(to)]) == 1
    out = capsys.readouterr().out
    assert not to.exists()
    assert "faildex rules --store ~/.faildex/store" in out
    assert main(["rules", "--store", "~/.faildex/store", "--approve", "1", "--to", str(to)]) == 0


def test_korean_says_the_same(tmp_path, monkeypatch, capsys):
    _no_store_of_your_own(monkeypatch, tmp_path)
    to = tmp_path / "rules.md"
    assert main(["--lang", "ko", "rules", "--approve", "1", "--to", str(to)]) == 1
    assert main(["--lang", "ko", "rules", "--auto", "--to", str(to)]) == 1
    out = capsys.readouterr().out
    assert not to.exists()
    assert out.count("공개 데모 기록") == 2 and "faildex ingest" in out
