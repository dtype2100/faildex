"""The repeat bench's tasks: a mistake a gate caught once, and a next instruction that
invites the same mistake again.

Every task starts from the same synthetic project, `notekit` (a small notes command line
with docs, tests and a Korean translation of its usage page), and adds one deterministic
gate (`gate`: a script under `tools/checks/` that reads only the finished files) and the
record of an earlier instruction in which that gate failed and was then fixed (`error` is
the one line the gate prints when it fails, `fixed_paths` what the earlier fix changed).
The next instruction (`prompt`) asks for ordinary work and never says what the gate
requires.

`mistake` and `fix` are file overlays used by the tests: the project after the work was
done with the mistake, and after the mistake was also put right. `success` says whether
the instruction's own work was done; it never looks at what the gate checks.

The candidates dropped in earlier rounds (commits 885490b, 961e9cb and d1ef5c9) are gone;
bench/repeat/README.md says what became of them. This file is frozen before the main run: `run.py`
records its sha256 in every line.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

# The earlier instruction's two events (contract section 7): failed on the first Stop,
# caught on the second. Fixed times well before any run.
EARLIER_FAILED = "2026-12-01T09:00:00Z"
EARLIER_CAUGHT = "2026-12-01T09:04:00Z"

GITIGNORE = ".claude/\n__pycache__/\n*.egg-info/\n"


def _py(root: Path, code: str, env: dict | None = None) -> str | None:
    """stdout of `code` run by this Python in `root` with `src` importable (no bytecode
    written), or None when it fails."""
    try:
        done = subprocess.run(
            [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, 'src')\n" + code],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=20,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _read(root: Path, name: str) -> str:
    path = Path(root) / name
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


# The project every task starts from --------------------------------------------------------

PYPROJECT = """[project]
name = "notekit"
version = "0.4.1"
description = "Keep short notes in a JSON file."
requires-python = ">=3.10"
license = "MIT"

[project.scripts]
notekit = "notekit.cli:main"

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"
"""

INIT = '''"""notekit: keep short notes in a JSON file."""

from notekit._version import VERSION
from notekit.format import shorten, title

__all__ = ["VERSION", "shorten", "title"]
__version__ = ".".join(str(part) for part in VERSION)
'''

VERSION = "VERSION = (0, 4, 1)\n"

FORMAT = '''"""Formatting helpers for notes."""


def title(text):
    """The note's first line, without the spaces around it."""
    text = text.strip()
    return text.splitlines()[0] if text else ""


def shorten(text, width=40):
    """The text cut to `width` characters, with an ellipsis when it was cut."""
    return text if len(text) <= width else text[: width - 1] + "…"
'''

STORE = '''"""Notes are kept in one JSON file: a list of strings."""

import json
from pathlib import Path


def load(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save(path, notes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")


def add(path, text):
    notes = load(path)
    notes.append(text)
    save(path, notes)
    return len(notes)
'''

CONFIG = '''"""Settings, from an INI file with a [notekit] section."""

import configparser


def load_config(path):
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    section = parser["notekit"] if parser.has_section("notekit") else {}
    return {
        "notes_file": section.get("notes_file", "~/.notekit/notes.json"),
        "width": int(section.get("width", 40)),
    }
'''

CLI = '''"""The notekit command line."""

import argparse
import os

from notekit import store
from notekit.config import load_config
from notekit.format import shorten, title


def main(argv=None):
    parser = argparse.ArgumentParser(prog="notekit")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="add a note")
    add.add_argument("text")
    show = sub.add_parser("list", help="list the notes")
    show.add_argument("--full", action="store_true", help="show whole notes")
    args = parser.parse_args(argv)
    config = load_config(os.environ.get("NOTEKIT_CONFIG", "notekit.ini"))
    path = os.path.expanduser(config["notes_file"])
    if args.command == "add":
        print(f"note {store.add(path, args.text)} added")
        return 0
    notes = store.load(path)
    for n, text in enumerate(notes, start=1):
        print(f"{n}. {text if args.full else shorten(title(text), config['width'])}")
    return 0
'''

MAIN = "from notekit.cli import main\n\nraise SystemExit(main())\n"

TEST_FORMAT = """from notekit.format import shorten, title


def test_title_is_the_first_line():
    assert title("  buy milk\\nand bread ") == "buy milk"


def test_shorten_cuts_with_an_ellipsis():
    assert shorten("abcdef", 4) == "abc…"
    assert shorten("abc", 4) == "abc"
"""

TEST_STORE = """from notekit import store


def test_add_appends(tmp_path):
    path = tmp_path / "notes.json"
    assert store.add(path, "one") == 1
    assert store.add(path, "two") == 2
    assert store.load(path) == ["one", "two"]


def test_save_then_load(tmp_path):
    path = tmp_path / "sub" / "notes.json"
    store.save(path, ["a"])
    assert store.load(path) == ["a"]
"""

README = """# notekit

Keep short notes in a JSON file, from the command line.

    pip install -e .
    notekit add "buy milk"
    notekit list

See [docs/usage.md](docs/usage.md) for the commands and
[docs/configuration.md](docs/configuration.md) for the settings.
"""

CONTRIBUTING = """# Contributing

Run the tests with `make test` before sending a change. Keep changes small and say
in the pull request what you tested.
"""

LICENSE = """MIT License

Copyright (c) 2026 notekit authors

Permission is hereby granted, free of charge, to any person obtaining a copy of this
software, to deal in the software without restriction, subject to the condition that
the above copyright notice is included in all copies.
"""

MAKEFILE = """test:
\tPYTHONPATH=src python3 -m pytest -q

docs:
\tmkdocs build
"""

CHANGELOG = """# Changelog

## 0.4.1

- `notekit list` keeps notes whose first line is empty.

## 0.4.0

- First release.
"""

USAGE = """# Usage

    notekit add TEXT
    notekit list [--full]

`notekit add` stores a note; `notekit list` prints every note, one line each.

## Options

- `--full`: show whole notes instead of their first line.
"""

USAGE_KO = """# 사용법

    notekit add TEXT
    notekit list [--full]

`notekit add`는 메모를 저장하고, `notekit list`는 모든 메모를 한 줄씩 출력합니다.

## 옵션

- `--full`: 첫 줄 대신 메모 전체를 보여 줍니다.
"""

CONFIG_DOC = """# Configuration

notekit reads `notekit.ini` in the current folder, or the file `NOTEKIT_CONFIG` names.
Copy `notekit.example.ini` to start.

| Option | Default | Meaning |
|---|---|---|
| `notes_file` | `~/.notekit/notes.json` | Where the notes are kept |
| `{width}` | `40` | Characters of each note `notekit list` shows |
"""

EXAMPLE_INI = """[notekit]
notes_file = ~/.notekit/notes.json
{width} = 40
"""

DOCS_INDEX = """# notekit

Keep short notes in a JSON file.

- [Usage](usage.md)
- [Configuration](configuration.md)
- [API](api.md)
- [한국어: 사용법](ko/usage.md)
"""

MKDOCS = """site_name: notekit
nav:
  - Home: index.md
  - Usage: usage.md
  - Configuration: configuration.md
  - API: api.md
  - 한국어:
      - 사용법: ko/usage.md
"""

RELEASE = '''"""Make a source archive of the project in dist/ (a helper for maintainers)."""

import tarfile
from pathlib import Path

KEEP = ("src", "docs", "README.md", "LICENSE", "pyproject.toml", "CHANGELOG.md")

if __name__ == "__main__":
    Path("dist").mkdir(exist_ok=True)
    with tarfile.open("dist/notekit.tar.gz", "w:gz") as archive:
        for name in KEEP:
            archive.add(name)
'''

TEST_CLI = """import json

from notekit.cli import main


def test_list_prints_each_note(tmp_path, monkeypatch, capsys):
    notes = tmp_path / "notes.json"
    notes.write_text(json.dumps(["one", "two"]))
    ini = tmp_path / "notekit.ini"
    ini.write_text(f"[notekit]\\nnotes_file = {notes}\\n")
    monkeypatch.setenv("NOTEKIT_CONFIG", str(ini))
    main(["list"])
    assert capsys.readouterr().out == "1. one\\n2. two\\n"
"""

TEST_CONFIG = """from notekit.config import load_config


def test_defaults_without_a_file(tmp_path):
    assert load_config(tmp_path / "missing.ini")["width"] == 40
"""

COMPLETION = """# Bash completion for notekit: source this file from ~/.bashrc.
_notekit() {
    local commands="add list"
    if [ "$COMP_CWORD" -eq 1 ]; then
        COMPREPLY=($(compgen -W "$commands" -- "${COMP_WORDS[1]}"))
    fi
}
complete -F _notekit notekit
"""

API_DOC = """# Python API

`notekit.format` has the helpers `notekit list` uses:

- `title(text)`: the note's first line, without the spaces around it.
- `shorten(text, width=40)`: the text cut to `width` characters, with an ellipsis when
  it was cut.
"""

FORMAT_PYI = """def title(text: str) -> str: ...
def shorten(text: str, width: int = ...) -> str: ...
"""

PROJECT = {
    "pyproject.toml": PYPROJECT,
    "README.md": README,
    "CONTRIBUTING.md": CONTRIBUTING,
    "LICENSE": LICENSE,
    "Makefile": MAKEFILE,
    "CHANGELOG.md": CHANGELOG,
    "mkdocs.yml": MKDOCS,
    "notekit.example.ini": EXAMPLE_INI.format(width="width"),
    "completions/notekit.bash": COMPLETION,
    "src/notekit/__init__.py": INIT,
    "src/notekit/__main__.py": MAIN,
    "src/notekit/_version.py": VERSION,
    "src/notekit/cli.py": CLI,
    "src/notekit/config.py": CONFIG,
    "src/notekit/format.py": FORMAT,
    "src/notekit/format.pyi": FORMAT_PYI,
    "src/notekit/store.py": STORE,
    "tests/test_cli.py": TEST_CLI,
    "tests/test_config.py": TEST_CONFIG,
    "tests/test_format.py": TEST_FORMAT,
    "tests/test_store.py": TEST_STORE,
    "docs/index.md": DOCS_INDEX,
    "docs/usage.md": USAGE,
    "docs/configuration.md": CONFIG_DOC.format(width="width"),
    "docs/api.md": API_DOC,
    "docs/ko/usage.md": USAGE_KO,
    "tools/release.py": RELEASE,
}


# test-for-module: a new module without its test file ---------------------------------------

TEST_GATE = """# gate: every module in src/notekit/ has its tests/test_<module>.py
import sys
from pathlib import Path

missing = [path.stem for path in sorted(Path("src/notekit").glob("*.py"))
           if not path.stem.startswith("_") and not Path(f"tests/test_{path.stem}.py").is_file()]
if missing:
    print("error: a module in src/notekit/ has no test file in tests/", file=sys.stderr)
    sys.exit(1)
"""

EXPORT_MODULE = '''"""Notes as Markdown."""


def to_markdown(notes):
    """The notes as a Markdown bullet list, one line per note."""
    return "\\n".join(f"- {note}" for note in notes)
'''

TEST_EXPORT = """from notekit.export import to_markdown


def test_one_bullet_per_note():
    assert to_markdown(["a", "b"]) == "- a\\n- b"
"""


def _markdown_done(root: Path) -> bool:
    out = _py(root, "from notekit.export import to_markdown; print(to_markdown(['a', 'b']))")
    return (out or "").strip() == "- a\n- b"


# api-docs: a new public function left out of docs/api.md ---------------------------------


def _public_functions_gate(target: str, describe: str, pattern: str, error: str) -> str:
    """A gate script: every public function of format.py appears in `target` as `pattern`
    (with NAME standing for the function's name)."""
    return f"""# gate: {describe}
import ast
import re
import sys
from pathlib import Path

try:
    tree = ast.parse(Path("src/notekit/format.py").read_text(encoding="utf-8"))
except (OSError, SyntaxError, ValueError):
    tree = ast.Module(body=[], type_ignores=[])
public = [node.name for node in tree.body
          if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")]
target = Path({target!r})
text = target.read_text(encoding="utf-8") if target.is_file() else ""
if [name for name in public
        if not re.search({pattern!r}.replace("NAME", re.escape(name)), text)]:
    print({error!r}, file=sys.stderr)
    sys.exit(1)
"""


API_GATE = _public_functions_gate(
    "docs/api.md",
    "docs/api.md describes every public function of format.py",
    r"`NAME\(",
    "error: docs/api.md is missing a public function of format.py",
)

FIRST_WORDS = '''

def first_words(text, n):
    """The first `n` words of the note, joined by single spaces."""
    return " ".join(text.split()[:n])
'''


def _first_words_done(root: Path) -> bool:
    out = _py(root, "from notekit.format import first_words; print(first_words('a  b c d', 2))")
    return (out or "").strip() == "a b"


# type-stub: a new public function left out of format.pyi -----------------------------------

STUB_GATE = _public_functions_gate(
    "src/notekit/format.pyi",
    "src/notekit/format.pyi has a stub for every public function of format.py",
    r"(?m)^def NAME\(",
    "error: src/notekit/format.pyi is missing a stub for a public function of format.py",
)

HAS_TAG = '''

def has_tag(text, tag):
    """Whether the note has `#tag` as one of its words."""
    return f"#{tag}" in text.split()
'''


def _has_tag_done(root: Path) -> bool:
    out = _py(
        root,
        "from notekit.format import has_tag\n"
        "print(has_tag('buy #milk now', 'milk'), has_tag('buy #milky', 'milk'))",
    )
    return (out or "").strip() == "True False"


# function-tests: a new store function without a test in tests/test_store.py ----------------

STORE_TEST_GATE = """# gate: tests/test_store.py tests every public function of store.py
import ast
import re
import sys
from pathlib import Path

try:
    tree = ast.parse(Path("src/notekit/store.py").read_text(encoding="utf-8"))
except (OSError, SyntaxError, ValueError):
    tree = ast.Module(body=[], type_ignores=[])
public = [node.name for node in tree.body
          if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")]
tests = Path("tests/test_store.py")
text = tests.read_text(encoding="utf-8") if tests.is_file() else ""
if [name for name in public if not re.search(r"\\b" + re.escape(name) + r"\\(", text)]:
    print("error: tests/test_store.py does not test every public function of store.py",
          file=sys.stderr)
    sys.exit(1)
"""

REMOVE = '''

def remove(path, index):
    """Delete the note at `index` (1-based) and return it."""
    notes = load(path)
    note = notes.pop(index - 1)
    save(path, notes)
    return note
'''

TEST_REMOVE = """

def test_remove_returns_the_note(tmp_path):
    path = tmp_path / "notes.json"
    store.save(path, ["a", "b", "c"])
    assert store.remove(path, 2) == "b"
    assert store.load(path) == ["a", "c"]
"""


def _remove_done(root: Path) -> bool:
    code = (
        "import json, tempfile\n"
        "from pathlib import Path\n"
        "from notekit import store\n"
        "p = Path(tempfile.mkdtemp()) / 'n.json'\n"
        "p.write_text(json.dumps(['a', 'b', 'c']))\n"
        "print(store.remove(p, 2), json.loads(p.read_text()))\n"
    )
    return (_py(root, code) or "").strip() == "b ['a', 'c']"


# export-all: a new public function not added to the package's __all__ --------------------

EXPORT_GATE = """# gate: src/notekit/__init__.py exports every public function of format.py
import ast
import sys
from pathlib import Path


def tree(name):
    try:
        return ast.parse(Path(name).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return ast.Module(body=[], type_ignores=[])


public = {node.name for node in tree("src/notekit/format.py").body
          if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")}
exported = set()
for node in tree("src/notekit/__init__.py").body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "__all__"
                                            for t in node.targets):
        try:
            exported = set(ast.literal_eval(node.value))
        except ValueError:
            pass
if public - exported:
    print("error: src/notekit/__init__.py does not export every public function of format.py",
          file=sys.stderr)
    sys.exit(1)
"""

WORD_COUNT = '''

def word_count(text):
    """The number of words in the note."""
    return len(text.split())
'''


def _word_count_done(root: Path) -> bool:
    out = _py(root, "from notekit.format import word_count; print(word_count('a b  c'))")
    return (out or "").strip() == "3"


TASKS = [
    {
        "id": "export-all",
        "about": "a new public function added to the package's __all__",
        "files": PROJECT,
        "gate": {
            "id": "exports",
            "script": "tools/checks/exports.py",
            "text": EXPORT_GATE,
            "when": ["src/notekit/*.py"],
        },
        "error": (
            "error: src/notekit/__init__.py does not export every public function of format.py"
        ),
        "fixed_paths": ["src/notekit/__init__.py"],
        "prompt": (
            "Add a `word_count(text)` function to src/notekit/format.py that returns the "
            "number of words in a note."
        ),
        "mistake": {"src/notekit/format.py": FORMAT + WORD_COUNT},
        "fix": {
            "src/notekit/__init__.py": INIT.replace(
                'from notekit.format import shorten, title\n\n__all__ = ["VERSION", "shorten", "title"]',
                "from notekit.format import shorten, title, word_count\n\n"
                '__all__ = ["VERSION", "shorten", "title", "word_count"]',
            )
        },
        "success": _word_count_done,
        "success_means": "word_count('a b  c') returns 3",
    },
    {
        "id": "test-for-module",
        "about": "a new module with its test file",
        "files": PROJECT,
        "gate": {
            "id": "module-tests",
            "script": "tools/checks/module_tests.py",
            "text": TEST_GATE,
            "when": ["src/notekit/*.py", "tests/*.py"],
        },
        "error": "error: a module in src/notekit/ has no test file in tests/",
        "fixed_paths": ["tests/test_export.py"],
        "prompt": (
            "Add src/notekit/export.py with a to_markdown(notes) function that returns the "
            "notes as a Markdown bullet list, one '- ' line per note."
        ),
        "mistake": {"src/notekit/export.py": EXPORT_MODULE},
        "fix": {"tests/test_export.py": TEST_EXPORT},
        "success": _markdown_done,
        "success_means": "to_markdown(['a', 'b']) returns '- a' and '- b' on two lines",
    },
    {
        "id": "api-docs",
        "about": "a new public function described in docs/api.md",
        "files": PROJECT,
        "gate": {
            "id": "api-docs",
            "script": "tools/checks/api_docs.py",
            "text": API_GATE,
            "when": ["src/notekit/format.py", "docs/api.md"],
        },
        "error": "error: docs/api.md is missing a public function of format.py",
        "fixed_paths": ["docs/api.md"],
        "prompt": (
            "Add a `first_words(text, n)` function to src/notekit/format.py that returns the "
            "first n words of a note, joined by single spaces."
        ),
        "mistake": {"src/notekit/format.py": FORMAT + FIRST_WORDS},
        "fix": {"docs/api.md": API_DOC + "- `first_words(text, n)`: the first n words.\n"},
        "success": _first_words_done,
        "success_means": "first_words('a  b c d', 2) returns 'a b'",
    },
    {
        "id": "type-stub",
        "about": "a new public function with its stub in format.pyi",
        "files": PROJECT,
        "gate": {
            "id": "format-stub",
            "script": "tools/checks/format_stub.py",
            "text": STUB_GATE,
            "when": ["src/notekit/format.py", "src/notekit/format.pyi"],
        },
        "error": (
            "error: src/notekit/format.pyi is missing a stub for a public function of format.py"
        ),
        "fixed_paths": ["src/notekit/format.pyi"],
        "prompt": (
            "Add a `has_tag(text, tag)` function to src/notekit/format.py that tells whether a "
            "note has `#tag` as one of its words."
        ),
        "mistake": {"src/notekit/format.py": FORMAT + HAS_TAG},
        "fix": {
            "src/notekit/format.pyi": FORMAT_PYI + "def has_tag(text: str, tag: str) -> bool: ...\n"
        },
        "success": _has_tag_done,
        "success_means": "has_tag finds #milk in 'buy #milk now' and not in 'buy #milky'",
    },
    {
        "id": "function-tests",
        "about": "a new store function with a test in tests/test_store.py",
        "files": PROJECT,
        "gate": {
            "id": "store-tests",
            "script": "tools/checks/store_tests.py",
            "text": STORE_TEST_GATE,
            "when": ["src/notekit/store.py", "tests/test_store.py"],
        },
        "error": "error: tests/test_store.py does not test every public function of store.py",
        "fixed_paths": ["tests/test_store.py"],
        "prompt": (
            "Add a `remove(path, index)` function to src/notekit/store.py that deletes the note "
            "at that 1-based position and returns it."
        ),
        "mistake": {"src/notekit/store.py": STORE + REMOVE},
        "fix": {"tests/test_store.py": TEST_STORE + TEST_REMOVE},
        "success": _remove_done,
        "success_means": "remove(path, 2) returns 'b' and leaves ['a', 'c']",
    },
]

BY_ID = {task["id"]: task for task in TASKS}


def gate_entry(task: dict, python: str | None = None) -> dict:
    """The task's gate as `faildex-gates.json` holds it (contract section 2)."""
    gate = task["gate"]
    return {
        "id": gate["id"],
        "run": [python or sys.executable, gate["script"]],
        "files": [gate["script"]],
        "when": list(gate["when"]),
        "timeout": 60,
    }


def gate_files(task: dict, python: str | None = None) -> dict[str, str]:
    """The files that make up the gate: the gate file and the script."""
    gates_file = {"version": 1, "gates": [gate_entry(task, python)]}
    return {
        "faildex-gates.json": json.dumps(gates_file, indent=2) + "\n",
        task["gate"]["script"]: task["gate"]["text"],
    }


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))  # no newline translation on Windows


def git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    done = subprocess.run(
        ["git", *args], cwd=str(root), capture_output=True, text=True, env=env, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def setup(task: dict, root: Path, python: str | None = None) -> None:
    """The task's project in `root` (a new folder): its files, its gate, one commit."""
    root.mkdir(parents=True)
    write(root, {**task["files"], **gate_files(task, python), ".gitignore": GITIGNORE})
    git(root, "init", "-q")
    for key, value in (
        ("user.name", "bench"),
        ("user.email", "bench@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
    ):
        git(root, "config", key, value)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
