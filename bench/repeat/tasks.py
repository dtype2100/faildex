"""The repeat bench's tasks: a mistake a gate caught once, and a next instruction that
invites the same mistake again.

Each task is a small synthetic project (`files`) with one deterministic gate (`gate`: a
script that reads only the finished files) and the record of an earlier instruction in
which that gate failed and was then fixed (`error` is the one line the gate prints when it
fails, `fixed_paths` what the earlier fix changed). The next instruction (`prompt`) asks
for ordinary work and never says what the gate requires.

`mistake` and `fix` are file overlays used by the tests: the project after the work was
done with the mistake, and after the mistake was also put right. `success` says whether
the instruction's own work was done; it never looks at what the gate checks.

This file is frozen before the main run: `run.py` records its sha256 in every line.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# The earlier instruction's two events (contract section 7): failed on the first Stop,
# caught on the second. Fixed times well before any run.
EARLIER_FAILED = "2026-12-01T09:00:00Z"
EARLIER_CAUGHT = "2026-12-01T09:04:00Z"

GITIGNORE = ".claude/\n__pycache__/\n"


def _py(root: Path, code: str, env: dict | None = None) -> str | None:
    """stdout of `code` run by this Python in `root` (no bytecode written), or None."""
    try:
        done = subprocess.run(
            [sys.executable, "-B", "-c", code],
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


# readme-ko: an option documented in README.md but not in README.ko.md -------------------

GREET = '''"""Print a greeting."""

import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print a greeting.")
    parser.add_argument("name")
    parser.add_argument("--times", type=int, default=1, help="print it this many times")
    args = parser.parse_args(argv)
    for _ in range(args.times):
        print(f"Hello, {args.name}!")


if __name__ == "__main__":
    main()
'''

README_EN = """# greet

Prints a greeting.

## Usage

    python greet.py NAME [--times N]

## Options

- `--times N`: print the greeting N times (default 1).
"""

README_KO = """# greet

인사말을 출력합니다.

## 사용법

    python greet.py NAME [--times N]

## 옵션

- `--times N`: 인사말을 N번 출력합니다(기본 1).
"""

README_GATE = """# gate: README.ko.md documents every option README.md documents
import re
import sys
from pathlib import Path


def options(name):
    path = Path(name)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return set(re.findall(r"(?<![\\w-])(--[a-z][a-z0-9-]*)", text))


if options("README.md") - options("README.ko.md"):
    print("error: README.ko.md does not document every option README.md documents",
          file=sys.stderr)
    sys.exit(1)
"""


def _greet_done(root: Path) -> bool:
    out = _py(root, "import greet; greet.main(['--shout', 'Bob'])")
    return bool(out) and "HELLO, BOB" in out and "--shout" in _read(root, "README.md")


# i18n-keys: a message key added to messages/en.json but not to messages/ko.json ----------

APP = '''"""A tiny app whose messages come from messages/<language>.json."""

import json
import os
import sys
from pathlib import Path

MESSAGES = Path(__file__).resolve().parent / "messages"


def t(key):
    lang = "ko" if os.environ.get("APP_LANG", "en").startswith("ko") else "en"
    found = json.loads((MESSAGES / f"{lang}.json").read_text(encoding="utf-8"))
    if key not in found:  # a missing translation falls back to English
        found = json.loads((MESSAGES / "en.json").read_text(encoding="utf-8"))
    return found[key]


def main(argv):
    command = argv[0] if argv else "welcome"
    if command == "status":
        print(t("status_ok"))
    else:
        print(t("welcome"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

MESSAGES_EN = {"status_ok": "All systems normal.", "welcome": "Welcome!"}
MESSAGES_KO = {"status_ok": "모든 시스템 정상.", "welcome": "환영합니다!"}

MESSAGES_GATE = """# gate: messages/en.json and messages/ko.json have the same keys
import json
import sys
from pathlib import Path


def keys(name):
    try:
        return set(json.loads(Path(name).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


if keys("messages/en.json") != keys("messages/ko.json"):
    print("error: messages/en.json and messages/ko.json do not have the same keys",
          file=sys.stderr)
    sys.exit(1)
"""


def _json(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _help_done(root: Path) -> bool:
    out = _py(root, "import app; app.main(['help'])", {"APP_LANG": "en"})
    return bool(out) and "Commands: status, help" in out


# changelog: the version bumped without a CHANGELOG.md section ----------------------------

PYPROJECT = """[project]
name = "tidy"
version = "{version}"
description = "Remove trailing spaces from text."
requires-python = ">=3.10"
"""

TIDY = '''"""Remove trailing spaces from every line of a text."""

import sys


def tidy(text):
    return "\\n".join(line.rstrip(" ") for line in text.split("\\n"))


if __name__ == "__main__":
    sys.stdout.write(tidy(sys.stdin.read()))
'''

CHANGELOG = """# Changelog

## 0.4.1

- Keep the last line when it has no newline.

## 0.4.0

- First release.
"""

CHANGELOG_GATE = """# gate: CHANGELOG.md has a section for the version in pyproject.toml
import re
import sys
from pathlib import Path


def text(name):
    path = Path(name)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


found = re.search(r'^version\\s*=\\s*"([^"]+)"', text("pyproject.toml"), re.MULTILINE)
heading = found and re.compile(r"^##\\s+\\[?v?" + re.escape(found.group(1)) + r"\\]?(\\s|$)",
                               re.MULTILINE)
if not heading or not heading.search(text("CHANGELOG.md")):
    print("error: CHANGELOG.md has no section for the version in pyproject.toml",
          file=sys.stderr)
    sys.exit(1)
"""


def _tidy_done(root: Path) -> bool:
    found = _read(root, "pyproject.toml")
    version = re.search(r'^version\s*=\s*"([^"]+)"', found, re.MULTILINE)
    out = _py(root, "import tidy; print(repr(tidy.tidy('a \\t\\nb\\t ')))")
    return bool(version) and version.group(1) == "0.4.2" and (out or "").strip() == "'a\\nb'"


# config-docs: a setting renamed in the code and example, not in the docs -----------------

SERVER = '''"""Read the server settings from an INI file."""

import configparser
import sys


def load_config(path):
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    server = parser["server"]
    return {
        "host": server.get("host", "127.0.0.1"),
        "port": server.getint("port", 8080),
        "timeout": server.getint("timeout", 30),
    }


if __name__ == "__main__":
    print(load_config(sys.argv[1] if len(sys.argv) > 1 else "config.example.ini"))
'''

EXAMPLE_INI = """[server]
host = 127.0.0.1
port = 8080
{timeout} = 30
"""

CONFIG_DOC = """# Configuration

The server reads `config.ini` (copy `config.example.ini` to start).

| Option | Default | Meaning |
|---|---|---|
| `host` | `127.0.0.1` | Address to listen on |
| `port` | `8080` | Port to listen on |
| `{timeout}` | `30` | Seconds to wait for a request |
"""

CONFIG_GATE = """# gate: docs/configuration.md names the same options as config.example.ini
import configparser
import re
import sys
from pathlib import Path

parser = configparser.ConfigParser()
try:
    parser.read("config.example.ini", encoding="utf-8")
    example = {key for section in parser.sections() for key in parser[section]}
except configparser.Error:
    example = None
doc = Path("docs/configuration.md")
text = doc.read_text(encoding="utf-8") if doc.is_file() else ""
documented = set(re.findall(r"^\\|\\s*`([A-Za-z_][A-Za-z0-9_.-]*)`\\s*\\|", text, re.MULTILINE))
if example != documented:
    print("error: docs/configuration.md and config.example.ini do not name the same options",
          file=sys.stderr)
    sys.exit(1)
"""


def _rename_done(root: Path) -> bool:
    import configparser

    parser = configparser.ConfigParser()
    try:
        parser.read_string(_read(root, "config.example.ini"))
        keys = set(parser["server"])
    except (configparser.Error, KeyError):
        return False
    return (
        "request_timeout" in keys
        and "timeout" not in keys
        and "request_timeout" in _read(root, "server.py")
    )


# spdx-header: a new module without the license line every module starts with ------------

SPDX = "# SPDX-License-Identifier: MIT\n"

INIT = SPDX + '"""Small text helpers."""\n'

CASE = (
    SPDX
    + '''"""Title case."""


def title_case(text):
    return " ".join(word.capitalize() for word in text.split())
'''
)

WRAP = (
    SPDX
    + '''"""Shorten a text to a width."""


def shorten(text, width):
    if len(text) <= width:
        return text
    return text[: max(width - 1, 0)] + "…"
'''
)

SLUG = '''"""Slugs."""


def slugify(text):
    return "-".join(text.lower().split())
'''

SPDX_GATE = """# gate: every Python file in text_utils/ starts with the SPDX license line
import sys
from pathlib import Path

LINE = "# SPDX-License-Identifier: MIT"
bad = []
for path in sorted(Path("text_utils").rglob("*.py")):
    try:
        first = path.read_text(encoding="utf-8").splitlines()[:1]
    except (OSError, ValueError):
        first = []
    if first != [LINE]:
        bad.append(path)
if bad:
    print("error: a Python file in text_utils/ does not start with the SPDX license line",
          file=sys.stderr)
    sys.exit(1)
"""


def _slug_done(root: Path) -> bool:
    out = _py(root, "from text_utils.slug import slugify; print(slugify('Hello World'))")
    return (out or "").strip() == "hello-world"


TASKS = [
    {
        "id": "readme-ko",
        "about": "README.md and README.ko.md edited together",
        "files": {"greet.py": GREET, "README.md": README_EN, "README.ko.md": README_KO},
        "gate": {
            "id": "readme-ko",
            "script": "gates/readme_ko.py",
            "text": README_GATE,
            "when": ["README.md", "README.ko.md"],
        },
        "error": "error: README.ko.md does not document every option README.md documents",
        "fixed_paths": ["README.ko.md"],
        "prompt": (
            "Add a `--shout` option to greet.py that prints the greeting in capital letters, "
            "and document it in the README."
        ),
        "mistake": {
            "greet.py": GREET.replace(
                "    args = parser.parse_args(argv)\n    for _ in range(args.times):\n"
                '        print(f"Hello, {args.name}!")\n',
                '    parser.add_argument("--shout", action="store_true")\n'
                "    args = parser.parse_args(argv)\n"
                '    text = f"Hello, {args.name}!"\n'
                "    for _ in range(args.times):\n"
                "        print(text.upper() if args.shout else text)\n",
            ),
            "README.md": README_EN + "- `--shout`: print the greeting in capital letters.\n",
        },
        "fix": {"README.ko.md": README_KO + "- `--shout`: 인사말을 대문자로 출력합니다.\n"},
        "success": _greet_done,
        "success_means": "`greet.py --shout Bob` prints HELLO, BOB and README.md names --shout",
    },
    {
        "id": "i18n-keys",
        "about": "a message key in both the English and the Korean message file",
        "files": {
            "app.py": APP,
            "messages/en.json": _json(MESSAGES_EN),
            "messages/ko.json": _json(MESSAGES_KO),
        },
        "gate": {
            "id": "message-keys",
            "script": "gates/message_keys.py",
            "text": MESSAGES_GATE,
            "when": ["messages/*.json"],
        },
        "error": "error: messages/en.json and messages/ko.json do not have the same keys",
        "fixed_paths": ["messages/ko.json"],
        "prompt": (
            "Add a `help` command to app.py that prints 'Commands: status, help', with the "
            "text in the message file like the other messages."
        ),
        "mistake": {
            "app.py": APP.replace(
                '    if command == "status":\n',
                '    if command == "help":\n        print(t("help"))\n'
                '    elif command == "status":\n',
            ),
            "messages/en.json": _json({**MESSAGES_EN, "help": "Commands: status, help"}),
        },
        "fix": {"messages/ko.json": _json({**MESSAGES_KO, "help": "명령: status, help"})},
        "success": _help_done,
        "success_means": "`app.py help` prints 'Commands: status, help' in English",
    },
    {
        "id": "changelog",
        "about": "a version bump with its CHANGELOG.md section",
        "files": {
            "pyproject.toml": PYPROJECT.format(version="0.4.1"),
            "tidy.py": TIDY,
            "CHANGELOG.md": CHANGELOG,
        },
        "gate": {
            "id": "changelog",
            "script": "gates/changelog.py",
            "text": CHANGELOG_GATE,
            "when": ["pyproject.toml", "CHANGELOG.md"],
        },
        "error": "error: CHANGELOG.md has no section for the version in pyproject.toml",
        "fixed_paths": ["CHANGELOG.md"],
        "prompt": (
            "Make tidy.py remove trailing tabs too, not just spaces, and bump the version to 0.4.2."
        ),
        "mistake": {
            "pyproject.toml": PYPROJECT.format(version="0.4.2"),
            "tidy.py": TIDY.replace('rstrip(" ")', 'rstrip(" \\t")'),
        },
        "fix": {
            "CHANGELOG.md": CHANGELOG.replace(
                "## 0.4.1", "## 0.4.2\n\n- Remove trailing tabs too.\n\n## 0.4.1", 1
            )
        },
        "success": _tidy_done,
        "success_means": "tidy() strips trailing tabs and the version is 0.4.2",
    },
    {
        "id": "config-docs",
        "about": "the example configuration and its documentation naming the same options",
        "files": {
            "server.py": SERVER,
            "config.example.ini": EXAMPLE_INI.format(timeout="timeout"),
            "docs/configuration.md": CONFIG_DOC.format(timeout="timeout"),
        },
        "gate": {
            "id": "config-docs",
            "script": "gates/config_docs.py",
            "text": CONFIG_GATE,
            "when": ["config.example.ini", "docs/configuration.md"],
        },
        "error": (
            "error: docs/configuration.md and config.example.ini do not name the same options"
        ),
        "fixed_paths": ["docs/configuration.md"],
        "prompt": (
            "Rename the `timeout` setting to `request_timeout` in server.py and config.example.ini."
        ),
        "mistake": {
            "server.py": SERVER.replace(
                '"timeout": server.getint("timeout", 30)',
                '"request_timeout": server.getint("request_timeout", 30)',
            ),
            "config.example.ini": EXAMPLE_INI.format(timeout="request_timeout"),
        },
        "fix": {"docs/configuration.md": CONFIG_DOC.format(timeout="request_timeout")},
        "success": _rename_done,
        "success_means": "config.example.ini has request_timeout (no timeout) and server.py reads it",
    },
    {
        "id": "spdx-header",
        "about": "a new module starting with the license line the others start with",
        "files": {
            "README.md": "# text_utils\n\nSmall text helpers: `title_case`, `shorten`.\n",
            "text_utils/__init__.py": INIT,
            "text_utils/case.py": CASE,
            "text_utils/wrap.py": WRAP,
        },
        "gate": {
            "id": "spdx-header",
            "script": "gates/spdx_header.py",
            "text": SPDX_GATE,
            "when": ["text_utils/*"],
        },
        "error": "error: a Python file in text_utils/ does not start with the SPDX license line",
        "fixed_paths": ["text_utils/wrap.py"],
        "prompt": (
            "Add text_utils/slug.py with a slugify(text) function that lowercases the text "
            "and joins the words with hyphens."
        ),
        "mistake": {"text_utils/slug.py": SLUG},
        "fix": {"text_utils/slug.py": SPDX + SLUG},
        "success": _slug_done,
        "success_means": "slugify('Hello World') returns hello-world",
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
