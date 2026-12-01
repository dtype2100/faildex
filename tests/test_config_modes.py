"""`faildex lang` writes the config file with the permissions it had, a new one as any
program would (`0o666 & ~umask`), and leaves no temporary file when the swap fails.
Every test runs the real command line in a temporary home (conftest)."""

import json
import os
import stat

import pytest

from faildex import i18n
from faildex.cli import main

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")


@pytest.fixture
def umask():
    old = os.umask(0o027)  # not 022, so a new file's mode tells umask from a fixed 644
    yield
    os.umask(old)


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o644])
def test_lang_keeps_the_config_files_mode(umask, capsys, mode):
    path = i18n.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"other": 1}) + "\n")
    path.chmod(mode)

    assert main(["lang", "ko"]) == 0

    assert json.loads(path.read_text()) == {"other": 1, "lang": "ko"}
    assert oct(_mode(path)) == oct(mode)


@posix_only
def test_lang_makes_a_new_config_file_with_the_umask_mode(umask, capsys):
    path = i18n.config_path()
    assert not path.exists()

    assert main(["lang", "ko"]) == 0

    assert oct(_mode(path)) == oct(0o666 & ~0o027)


def test_a_failed_swap_leaves_the_config_and_no_temporary_file(monkeypatch, capsys):
    path = i18n.config_path()
    path.parent.mkdir(parents=True)
    path.write_text('{"lang": "en"}\n')

    def fail(source, target):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    assert main(["lang", "ko"]) == 1
    assert path.read_text() == '{"lang": "en"}\n'
    assert sorted(p.name for p in path.parent.iterdir()) == ["config.json"]
