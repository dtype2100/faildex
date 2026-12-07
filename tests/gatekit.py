"""Helpers for the gate tests: a throwaway git repository, gate scripts, hook payloads.

Gate scripts run with this Python (`sys.executable`), so the tests need no `python3` on
PATH. Every script text starts with `#`, so the page's command-line parity test
(tests/test_site_js.py) takes it for prose, not a command line.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

from faildex import fingerprint as fp

SESSION = "sess-gate"
PROMPT = "prompt-1"

# Fails while README.md holds the word BAD (stderr names the file), passes otherwise.
README_CHECK = """# gate: README.md must not say BAD
import sys
from pathlib import Path

text = Path("README.md").read_text(encoding="utf-8") if Path("README.md").exists() else ""
if "BAD" in text:
    print("error: README.md still says BAD", file=sys.stderr)
    sys.exit(1)
"""
PASS = "# gate: always passes\n"
SILENT_FAIL = "# gate: fails with no output\nimport sys\nsys.exit(3)\n"
# Writes a file into the working folder: a gate must not.
WRITES = "# gate: changes the working folder\nopen('made-by-gate.txt', 'w').write('x')\n"
# Fails, then passes: a counter kept outside the repository (argv[1]).
COUNTER = """# gate: the n-th run's outcome comes from argv[2] (a string of 0s and 1s)
import sys
from pathlib import Path

count = Path(sys.argv[1])
n = int(count.read_text()) if count.exists() else 0
count.write_text(str(n + 1))
outcome = sys.argv[2][min(n, len(sys.argv[2]) - 1)]
if outcome == "s":
    import time
    time.sleep(30)
words = ["first", "second", "third", "fourth", "fifth", "sixth"]
word = words[min(n, len(words) - 1)]
print("error: the %s run failed" % word if outcome == "1" else "ok", file=sys.stderr)
sys.exit(int(outcome) if outcome in "01" else 0)
"""
# Each run waits for the next whole second and fails naming it: a run starts after the one
# before it ended, so it names a later second, however long the runner waits in between.
# The failure signatures differ (the second is spelled in g-p, letters no hex mask hides),
# so two runs always disagree, without the gate writing anything.
CLOCK = """# gate: the outcome follows the clock
import sys
import time

slot = int(time.time())
while int(time.time()) <= slot:
    time.sleep(0.01)
second = "".join("ghijklmnop"[int(d)] for d in str(int(time.time())))
print(f"AssertionError: the clock says {second}")
sys.exit(1)
"""
# Fails when any GIT_ variable reached it, or a fixed variable is not as faildex sets it.
ENV_CHECK = """# gate: the environment faildex gives a gate
import os
import sys

bad = sorted(name for name in os.environ if name.upper().startswith("GIT_"))
fixed = {"LC_ALL": "C", "LANG": "C", "TZ": "UTC", "NO_COLOR": "1", "TERM": "dumb",
         "PYTHONHASHSEED": "0", "FAILDEX_GATE": "1", "FAILDEX_GATE_ID": "env"}
bad += sorted(k for k, v in fixed.items() if os.environ.get(k) != v)
if bad:
    print("error: unexpected environment " + " ".join(bad), file=sys.stderr)
    sys.exit(1)
"""


def git(root: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        env=fp.git_env(),
        check=False,
    )
    if check and done.returncode != 0:
        raise AssertionError(done.stderr.decode("utf-8", "replace"))
    return done.stdout.decode("utf-8", "surrogateescape")


def init_repo(root: Path, commit: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
    ):
        git(root, "config", key, value)
    if commit:
        (root / "README.md").write_text("hello\n", encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "start")
    return root.resolve()


def gate_entry(gate_id: str, script: str, when=("README.md",), timeout: int = 60, args=(), **extra):
    return {
        "id": gate_id,
        "run": [sys.executable, script, *args],
        "files": [script],
        "when": list(when),
        "timeout": timeout,
        **extra,
    }


def write_gates(root: Path, entries: list[dict], scripts: dict[str, str] | None = None) -> None:
    from faildex import gate as gates

    for name, text in (scripts or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / gates.GATES_FILE).write_text(
        json.dumps({"version": 1, "gates": entries}, indent=1), encoding="utf-8"
    )


def trust_all(root: Path) -> None:
    """Trust every gate in the file as it is now (the library path, no terminal)."""
    from faildex import gate as gates
    from faildex.gatecli import trust

    for gate in gates.load(root):
        trust(root, gate)


def commit_all(root: Path, message: str = "gates") -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def readme_repo(tmp_path: Path, script: str = README_CHECK, trusted: bool = True) -> Path:
    """A repository with one committed gate `readme` (README_CHECK), trusted."""
    root = init_repo(tmp_path / "repo")
    write_gates(root, [gate_entry("readme", "gates/readme.py")], {"gates/readme.py": script})
    commit_all(root)
    if trusted:
        trust_all(root)
    return root


def payload(event: str, root: Path, prompt: str = PROMPT, session: str = SESSION, **extra) -> dict:
    found = {
        "session_id": session,
        "prompt_id": prompt,
        "hook_event_name": event,
        "cwd": str(root),
        "permission_mode": "default",
        "transcript_path": "/dev/null",
    }
    found.update(extra)
    return found


def hook(monkeypatch, capsys, data: dict | str, *args: str) -> tuple[int, str]:
    """Run `faildex hook --agent claude` with `data` on stdin: (exit code, stdout)."""
    from faildex.cli import main

    raw = data if isinstance(data, str) else json.dumps(data)
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    code = main(["hook", "--agent", "claude", *args])
    return code, capsys.readouterr().out


def events(path: Path | None = None) -> list[dict]:
    target = path or Path.home() / ".faildex" / "events.jsonl"
    if not target.exists():
        return []
    return [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines() if line]


def ordered(found: list[dict]) -> list[dict]:
    """Stop events in the order they happened: by (stop_seq, event_seq), never by line or
    event_id (contract section 5). The one place tests put events in order."""
    return sorted(found, key=lambda e: (e["stop_seq"], e["event_seq"]))


def gate_events(path: Path | None = None) -> list[tuple]:
    """(event, stop_seq, event_seq) of the Stop events, in their order."""
    found = ordered([e for e in events(path) if "stop_seq" in e])
    return [(e["event"], e["stop_seq"], e["event_seq"]) for e in found]


def faildex_refs(root: Path) -> list[str]:
    return [line for line in git(root, "for-each-ref", "--format=%(refname)", "refs/faildex/").splitlines() if line]


def object_count(root: Path) -> int:
    objects = Path(git(root, "rev-parse", "--git-common-dir").strip())
    objects = (objects if objects.is_absolute() else root / objects) / "objects"
    return sum(1 for _, _, files in os.walk(objects) for _ in files)


def repo_state(root: Path) -> tuple:
    """What a read-only look must leave as it was: objects, index bytes, HEAD, branches,
    the working tree's status."""
    index = Path(git(root, "rev-parse", "--git-path", "index").strip())
    index = index if index.is_absolute() else root / index
    return (
        object_count(root),
        index.read_bytes() if index.exists() else None,
        git(root, "rev-parse", "-q", "--verify", "HEAD", check=False),
        git(root, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/"),
        git(root, "status", "--porcelain=v1", "-uall"),
    )
