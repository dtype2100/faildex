"""QA1 A09: check and report say when they read the public demo store, as rules does."""

from pathlib import Path

from faildex.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


def test_check_on_the_public_store_says_it_is_demo_data(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no ./store, and the test home has no private store
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    assert main(["check", "git status"]) == 0
    out = capsys.readouterr()
    assert out.out.startswith("When `git status` fails") and out.out.count("\n") == 1
    assert "demo data" in out.err and "faildex ingest" in out.err


def test_report_on_the_public_store_says_it_is_demo_data(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    assert main(["report"]) == 0
    out = capsys.readouterr()
    assert "claude-code" in out.out
    assert "demo data" in out.err


def test_your_own_store_gets_no_note(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    assert main(["ingest", "--claude", str(FIXTURES / "claude_code")]) == 0
    capsys.readouterr()
    assert main(["check", "git status"]) == 0
    assert main(["report"]) == 0
    assert "demo data" not in capsys.readouterr().err
