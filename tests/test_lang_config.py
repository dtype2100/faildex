"""QA1 A14: a config.json faildex cannot read is named, not taken for 'the default'."""

import os
from pathlib import Path

import pytest

from faildex.cli import main


def _config(text: str) -> Path:
    path = Path.home() / ".faildex" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("text", ['{"lang": "ko",}\n', "[1, 2]\n", '{"lang": "fr"}\n'])
def test_lang_names_a_config_file_it_cannot_use(capsys, text):
    _config(text)
    assert main(["lang"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("language: en (the default")
    assert "config.json" in out and "could not be used" in out


def test_saving_over_a_broken_config_says_what_to_do(capsys):
    path = _config('{"lang": "ko",}\n')
    assert main(["lang", "ko"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("error: could not save the language")
    assert "config.json" in out and "fix or delete" in out
    assert path.read_text(encoding="utf-8") == '{"lang": "ko",}\n'  # left as it was


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="chmod does not stop reads here")
def test_an_unreadable_config_is_named(capsys):
    path = _config('{"lang": "ko"}\n')
    path.chmod(0o000)
    try:
        assert main(["lang"]) == 0
        out = capsys.readouterr().out
    finally:
        path.chmod(0o600)
    assert "could not be used" in out


def test_a_good_config_and_no_config_say_nothing_more(capsys):
    assert main(["lang"]) == 0
    assert "could not" not in capsys.readouterr().out
    _config('{"lang": "ko"}\n')
    assert main(["lang"]) == 0
    assert "could not" not in capsys.readouterr().out
