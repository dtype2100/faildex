"""QA1 A12: export-web that cannot write its output says so in one line."""

import os

import pytest

from faildex.cli import main


def test_export_web_to_a_folder_path_is_one_line(public_copy, tmp_path, capsys):
    code = main(["export-web", "--store", str(public_copy), "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1 and out.startswith("error: could not write") and "Traceback" not in out


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="chmod does not stop writes here")
def test_export_web_into_a_read_only_folder_is_one_line(public_copy, tmp_path, capsys):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        code = main(["export-web", "--store", str(public_copy), "--out", str(locked / "d.json")])
    finally:
        locked.chmod(0o755)
    out = capsys.readouterr().out
    assert code == 1 and out.startswith("error: could not write") and "Traceback" not in out
    assert list(locked.iterdir()) == []
