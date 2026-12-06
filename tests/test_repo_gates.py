"""This repository's own gates (faildex-gates.json): readme-parity and message-keys.

Each script runs in the project's top folder and changes nothing. The tests run them on
the repository as it is (they pass), on copies with one side changed (they fail), and
through `faildex gate check` (two runs, the same result).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faildex import gate
from faildex.cli import main

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = {"readme-parity": "gates/readme_parity.py", "message-keys": "gates/message_keys.py"}


def _run(script: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / script)], cwd=cwd, capture_output=True, text=True,
        timeout=30, check=False,
    )


def _copy(tmp_path: Path) -> Path:
    for rel in ("README.md", "README.ko.md", "src/faildex/i18n.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, tmp_path / rel)
    return tmp_path


def test_the_gate_file_names_both_gates_and_their_scripts():
    found = {g.id: g for g in gate.load(ROOT)}
    assert set(found) == set(SCRIPTS)
    for gate_id, script in SCRIPTS.items():
        assert found[gate_id].files == (script,) and found[gate_id].run[-1] == script
        assert found[gate_id].origin == "project"


@pytest.mark.parametrize("script", sorted(SCRIPTS.values()))
def test_each_gate_passes_on_the_repository_within_five_seconds(script):
    started = time.monotonic()
    done = _run(script, ROOT)
    assert (done.returncode, done.stdout) == (0, "")
    assert time.monotonic() - started < 5


def test_readme_parity_fails_when_only_the_english_readme_gains_a_heading(tmp_path):
    copy = _copy(tmp_path)
    with open(copy / "README.md", "a", encoding="utf-8") as readme:
        readme.write("\n## One more section\n")
    done = _run(SCRIPTS["readme-parity"], copy)
    assert done.returncode == 1 and "headings" in done.stdout


def test_readme_parity_fails_when_a_code_block_differs(tmp_path):
    copy = _copy(tmp_path)
    text = (copy / "README.ko.md").read_text(encoding="utf-8")
    (copy / "README.ko.md").write_text(text.replace("```bash\n", "```bash\n# changed\n", 1),
                                       encoding="utf-8")
    done = _run(SCRIPTS["readme-parity"], copy)
    assert done.returncode == 1 and "code block" in done.stdout


def test_message_keys_fails_when_one_table_lacks_a_key(tmp_path):
    copy = _copy(tmp_path)
    path = copy / "src/faildex/i18n.py"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("EN = {\n", 'EN = {\n    "only.english": "x",\n', 1),
                    encoding="utf-8")
    done = _run(SCRIPTS["message-keys"], copy)
    assert done.returncode == 1
    assert "the KO table lacks 1 key(s)" in done.stdout and "only.english" in done.stdout


def test_gate_check_on_the_repository_gives_identical_runs(capsys, monkeypatch):
    """Every OS, Windows included: with python3 on PATH both gates are identical; without
    it each says in one line that it did not start (review E-5), and nothing blocks."""
    monkeypatch.chdir(ROOT)
    code = main(["gate", "check"])
    lines = sorted(capsys.readouterr().out.splitlines())
    if shutil.which("python3") is None:
        assert (code, lines) == (1, NOT_STARTED)
    else:
        assert (code, lines) == (0, [
            "message-keys: pass, identical (2 runs)",
            "readme-parity: pass, identical (2 runs)",
        ])


NOT_STARTED = ["message-keys: error (not_started)", "readme-parity: error (not_started)"]


def test_without_python3_on_path_the_gates_say_they_did_not_start(capsys, monkeypatch):
    from faildex import gate

    real = gate.program
    monkeypatch.setattr(
        gate, "program", lambda g, root, env: None if g.run[0] == "python3" else real(g, root, env)
    )
    monkeypatch.chdir(ROOT)
    code = main(["gate", "check"])
    captured = capsys.readouterr()
    assert (code, sorted(captured.out.splitlines())) == (1, NOT_STARTED)
    assert "Traceback" not in captured.err
