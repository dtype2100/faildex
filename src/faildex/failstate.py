"""The working state at a gate failure, kept as a commit under `refs/faildex/` (the only
place faildex makes git objects).

It is made once per (instruction, gate), when the gate's failure is first confirmed, so a
later rerun can judge the very same files. A passing instruction makes nothing.

How: a copy of the real index in a temporary file (`GIT_INDEX_FILE`), `git add -u` into
it, then the untracked files that are regular and at most `fingerprint.BIG` bytes
(`git update-index --add`; links and nested repositories are left out and the state is
then `incomplete`), `git write-tree` and `git commit-tree` with a fixed author and the
event's time, so the same tree at the same time is the same commit. The real index,
HEAD, branches and working tree are never touched. The ref is created only when it does
not exist yet, and only the newest KEEP refs of each kind are kept.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from faildex import fingerprint as fp

FAILURES = "refs/faildex/failures/"
FINDINGS = "refs/faildex/findings/"
KEEP = 200
LOCK = Path("~/.faildex/gate-state/.lock")
LOCK_WAIT = 5.0
AUTHOR = ("faildex", "faildex@localhost")
MESSAGE = "faildex failure state"


def ref_part(text: str) -> str:
    """`text` as one part of a ref name: characters outside `[A-Za-z0-9._-]` as `%XX`."""
    return re.sub(
        r"[^A-Za-z0-9._-]",
        lambda m: "".join(f"%{byte:02X}" for byte in m.group(0).encode("utf-8")),
        text,
    )


def failure_ref(session_id: str, prompt_id: str, gate_id: str) -> str:
    return FAILURES + "/".join(ref_part(p) for p in (session_id, prompt_id, gate_id))


def _epoch(ts: str) -> int:
    when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return int(when.timestamp())


def _git_path(root: Path, name: str, deadline: float | None) -> Path:
    done = fp.git(root, "rev-parse", "--git-path", name, deadline=deadline)
    path = Path(done.stdout.decode("utf-8", "surrogateescape").strip())
    return path if path.is_absolute() else Path(root) / path


def snapshot(
    root: Path, ts: str, deadline: float | None = None, *, objects: Path | None = None
) -> dict:
    """Commit the working state of `root` (see the module docstring) without a ref.
    With `objects`, every new object goes in that folder and the repository's own are
    only read (`gate adopt` replays a state without writing in the user's repository).
    Returns {"state_commit", "tree", "incomplete"}; raises fingerprint.FingerprintError."""
    root = Path(root)
    where: dict[str, str] = {}
    if objects is not None:
        where = {
            "GIT_OBJECT_DIRECTORY": str(Path(objects).resolve()),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(_git_path(root, "objects", deadline).resolve()),
        }
    handle, index = tempfile.mkstemp(prefix="faildex-index-")
    try:
        os.close(handle)
        real = _git_path(root, "index", deadline)
        if real.is_file():
            shutil.copyfile(real, index)
        else:
            os.unlink(index)  # git starts an empty index where none exists
        env = fp.git_env({"GIT_INDEX_FILE": index, **where})
        fp.git(root, "add", "-u", env=env, deadline=deadline)
        done = fp.git(
            root, "ls-files", "-z", "--others", "--exclude-standard", env=env, deadline=deadline
        )
        incomplete = False
        regular = []
        for raw in done.stdout.split(b"\0"):
            if not raw:
                continue
            name = raw.decode("utf-8", "surrogateescape")
            try:
                info = os.lstat(root / name)
            except OSError:
                incomplete = True
                continue
            if (stat.S_ISREG(info.st_mode) and info.st_size <= fp.BIG) or stat.S_ISLNK(
                info.st_mode
            ):
                regular.append(raw)  # a link goes in as the link itself
            else:
                incomplete = True  # a big file, a folder (nested repository), a special file
        if regular:
            fp.git(
                root,
                "update-index",
                "--add",
                "-z",
                "--stdin",
                input=b"\0".join(regular) + b"\0",
                env=env,
                deadline=deadline,
            )
        tree = fp.git(root, "write-tree", env=env, deadline=deadline).stdout.decode().strip()
    finally:
        if os.path.exists(index):
            os.unlink(index)
    when = f"{_epoch(ts)} +0000"
    name, email = AUTHOR
    stamp = {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": when,
    }
    parent = fp.head(root, deadline)
    args = ["commit-tree", "--no-gpg-sign", tree, "-m", MESSAGE]
    if parent:
        args[3:3] = ["-p", parent]
    commit = fp.git(root, *args, env=fp.git_env({**stamp, **where}), deadline=deadline)
    return {
        "state_commit": commit.stdout.decode().strip(),
        "tree": tree,
        "incomplete": incomplete,
    }


def lock_path(lock: Path | None = None) -> Path:
    """The lock failure refs are made and pruned under (`lock`, else LOCK), its folder made."""
    path = (lock or LOCK).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def exposed(root: Path, paths: list[Path], deadline: float | None = None) -> list[str]:
    """The `paths` (faildex's own files: the event log, the state) that lie in the working
    tree of `root` and that git does not ignore: a failure state would take them in."""
    try:
        top = Path(root).resolve()
    except (OSError, RuntimeError):
        return []
    found = []
    for path in paths:
        try:
            real = Path(path).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if top not in real.parents:
            continue
        name = real.relative_to(top).as_posix()
        done = fp.git(root, "check-ignore", "-q", "--", name, deadline=deadline, check=False)
        if done.returncode != 0:  # 1: not ignored; 128: git could not tell
            found.append(name)
    return found


def create_ref(root: Path, ref: str, commit: str, deadline: float | None = None) -> bool:
    """Create `ref` at `commit` only if it does not exist yet; whether it was created."""
    done = fp.git(root, "update-ref", ref, commit, "", deadline=deadline, check=False)
    return done.returncode == 0


def prune(root: Path, prefix: str, keep: int = KEEP, deadline: float | None = None) -> list[str]:
    """Delete all but the `keep` refs under `prefix` whose commits are newest (ties: the
    greater name stays); returns the deleted names."""
    done = fp.git(
        root,
        "for-each-ref",
        "--format=%(committerdate:unix) %(refname)",
        prefix,
        deadline=deadline,
    )
    found = []
    for line in done.stdout.decode("utf-8", "surrogateescape").splitlines():
        stamp, _, name = line.partition(" ")
        if name:
            found.append((int(stamp) if stamp.isdigit() else 0, name))
    old = [name for _, name in sorted(found, reverse=True)[keep:]]
    if old:
        fp.git(
            root,
            "update-ref",
            "--stdin",
            input="".join(f"delete {name}\n" for name in old).encode("utf-8", "surrogateescape"),
            deadline=deadline,
        )
    return old


def record_failure(
    root: Path,
    ref: str,
    ts: str,
    *,
    lock: Path | None = None,
    deadline: float | None = None,
) -> dict:
    """Keep the working state of `root` at a gate failure under `ref` (made only if it
    does not exist) and prune the oldest failure refs past KEEP, all under the lock.
    Returns {"state_commit", "tree", "ref", "incomplete"}; all None (incomplete False)
    when the lock is not had within LOCK_WAIT seconds (or before `deadline`) or git fails."""
    from faildex.events import LockBusy, locked

    nothing = {"state_commit": None, "tree": None, "ref": None, "incomplete": False}
    wait = LOCK_WAIT if deadline is None else max(0.0, min(LOCK_WAIT, deadline - time.monotonic()))
    try:
        with locked(lock_path(lock), wait):
            state = snapshot(root, ts, deadline)
            made = create_ref(root, ref, state["state_commit"], deadline)
            prune(root, FAILURES, KEEP, deadline)
    except (LockBusy, fp.FingerprintError, OSError, ValueError):
        return nothing
    return {**state, "ref": ref if made else None}
