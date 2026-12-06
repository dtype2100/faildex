"""The state of a git working folder, read without writing anything: no git object, no
index refresh, no lock file.

A fingerprint is `{"head": <HEAD sha or None>, "dirty": {<POSIX path>: <mark>}}`, where the
paths are what `git status` shows (changed tracked files, untracked files not ignored) and
each mark says what is there now, read with `os.lstat` (a link is not followed):

    file:<x or ->:<sha256>   a regular file (`x`: the owner may run it; always `-` on Windows)
    link:<target>           a symbolic link
    deleted                 nothing there

A fingerprint is exact or there is none: a folder among those paths (a nested repository),
a special file, an unfinished merge, more than MAX_BYTES to hash or more than TIMEOUT
seconds raise FingerprintError, and the hook then checks nothing.

Every git command runs at the project root with the inherited `GIT_*` variables removed
(a hook may run inside another git command's environment) and `--no-optional-locks`.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import time
from pathlib import Path

# Untracked files over this many bytes are left out of a failure state (failstate.py).
BIG = 5 * 1024 * 1024
# The most bytes one fingerprint hashes.
MAX_BYTES = 64 * 1024 * 1024
# The longest one fingerprint may take, in seconds.
TIMEOUT = 15.0


class FingerprintError(Exception):
    """The state could not be read: why (`reason`) and where (`paths`, at most a few)."""

    def __init__(self, reason: str, paths: list[str] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.paths = list(paths or [])

    def describe(self) -> str:
        shown = ", ".join(self.paths[:3])
        return f"{self.reason}: {shown}" if shown else self.reason


def git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for a git command or a gate: the inherited one without `GIT_*`."""
    windows = os.name == "nt"
    env = {
        name: value
        for name, value in os.environ.items()
        if not (name.upper() if windows else name).startswith("GIT_")
    }
    env.update(extra or {})
    return env


def git(
    root: Path,
    *args: str,
    input: bytes | None = None,
    env: dict[str, str] | None = None,
    deadline: float | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    """Run `git --no-optional-locks <args>` in `root`; bytes out. Raises FingerprintError
    when git is missing, fails (with `check`) or passes the deadline."""
    timeout = None if deadline is None else deadline - time.monotonic()
    if timeout is not None and timeout <= 0:
        raise FingerprintError("too slow")
    try:
        done = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=str(root),
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            capture_output=True,
            env=env if env is not None else git_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise FingerprintError("too slow") from err
    except OSError as err:
        raise FingerprintError(f"git {args[0]} did not start") from err
    if check and done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise FingerprintError(
            f"git {args[0]} failed ({message[-1] if message else done.returncode})"
        )
    return done


def _text(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def _paths(data: bytes) -> list[str]:
    return [_text(part) for part in data.split(b"\0") if part]


def toplevel(cwd: Path, deadline: float | None = None) -> Path | None:
    """The top folder of the git working tree `cwd` is in, or None outside one."""
    try:
        done = git(Path(cwd), "rev-parse", "--show-toplevel", deadline=deadline)
    except (FingerprintError, OSError):
        return None
    line = _text(done.stdout).strip()
    return Path(line) if line else None


def project_hash(root: Path, deadline: float | None = None) -> str:
    """The project's key: sha256 of the real path of its common git folder, first 12
    characters. Every worktree of one repository has the same key."""
    done = git(root, "rev-parse", "--git-common-dir", deadline=deadline)
    common = Path(_text(done.stdout).strip())
    if not common.is_absolute():
        common = Path(root) / common
    return hashlib.sha256(common.resolve().as_posix().encode("utf-8")).hexdigest()[:12]


def head(root: Path, deadline: float | None = None, env: dict[str, str] | None = None) -> str | None:
    """The commit HEAD names, or None in a repository with no commit yet."""
    done = git(
        root, "rev-parse", "-q", "--verify", "HEAD^{commit}", env=env, deadline=deadline,
        check=False,
    )
    sha = _text(done.stdout).strip()
    return sha if done.returncode == 0 and sha else None


def _merging(root: Path, deadline: float | None, env: dict[str, str] | None = None) -> bool:
    done = git(root, "rev-parse", "--git-path", "MERGE_HEAD", env=env, deadline=deadline)
    path = Path(_text(done.stdout).strip())
    return (path if path.is_absolute() else Path(root) / path).exists()


class Meter:
    """What hashing may still spend: time until `deadline` (time.monotonic) and `limit`
    bytes in all. Checked at every block read, so a file that grows while it is read
    still stops at the limit."""

    def __init__(self, deadline: float | None = None, limit: int | None = None):
        self.deadline = deadline
        self.left = limit

    def check(self) -> None:
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise FingerprintError("too slow")

    def take(self, size: int) -> None:
        self.check()
        if self.left is not None:
            self.left -= size
            if self.left < 0:
                raise FingerprintError(f"more than {MAX_BYTES // (1024 * 1024)} MB to hash")


def sha256_file(path: Path, meter: Meter | None = None) -> str:
    """sha256 of a file's bytes; with `meter`, FingerprintError once it runs out."""
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        if meter is not None:
            meter.check()
        for block in iter(lambda: source.read(1 << 20), b""):
            if meter is not None:
                meter.take(len(block))
            digest.update(block)
    return digest.hexdigest()


def mark(path: Path, meter: Meter | None = None) -> str:
    """What is at `path` now (see the module docstring); the link itself, not its target.
    Raises FingerprintError for a folder or a special file, or when `meter` runs out."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "deleted"
    if stat.S_ISLNK(info.st_mode):
        return f"link:{os.readlink(path)}"
    if stat.S_ISDIR(info.st_mode):
        raise FingerprintError("a folder (nested repository)")
    if not stat.S_ISREG(info.st_mode):
        raise FingerprintError("a special file")
    run = "x" if os.name != "nt" and info.st_mode & stat.S_IXUSR else "-"
    return f"file:{run}:{sha256_file(path, meter)}"


def _status(root: Path, deadline: float | None, env: dict[str, str] | None = None) -> list[str]:
    done = git(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "-uall",
        "--no-renames",
        "--ignore-submodules=none",
        env=env,
        deadline=deadline,
    )
    paths = []
    for entry in done.stdout.split(b"\0"):
        if not entry:
            continue
        code, path = entry[:2].decode("ascii", "replace"), entry[3:]
        if "U" in code or code in ("AA", "DD"):
            raise FingerprintError("a merge is not finished", [_text(path)])
        text = _text(path)
        paths.append(text.removesuffix("/"))
    return paths


def fingerprint(
    root: Path, deadline: float | None = None, env: dict[str, str] | None = None
) -> dict:
    """The state of the working folder at `root` (see the module docstring). Takes at most
    TIMEOUT seconds unless `deadline` (time.monotonic) is sooner; raises FingerprintError.
    `env` is the environment of its git commands (git_env() when None)."""
    limit = time.monotonic() + TIMEOUT
    deadline = limit if deadline is None else min(deadline, limit)
    root = Path(root)
    if _merging(root, deadline, env):
        raise FingerprintError("a merge is in progress")
    paths = _status(root, deadline, env)
    sizes, problems = {}, {}
    for path in paths:
        try:
            info = os.lstat(root / path)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode):
            problems.setdefault("a folder (nested repository)", []).append(path)
        elif not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            problems.setdefault("a special file", []).append(path)
        elif stat.S_ISREG(info.st_mode):
            sizes[path] = info.st_size
    for reason, found in problems.items():
        raise FingerprintError(reason, sorted(found))
    if sum(sizes.values()) > MAX_BYTES:
        largest = sorted(sizes, key=lambda path: (-sizes[path], path))
        raise FingerprintError(f"more than {MAX_BYTES // (1024 * 1024)} MB to hash", largest[:3])
    meter = Meter(deadline, MAX_BYTES)  # the sizes above may grow while they are read
    dirty = {}
    for path in paths:
        meter.check()
        try:
            dirty[path] = mark(root / path, meter)
        except FingerprintError as err:
            raise FingerprintError(err.reason, [path]) from err
        except OSError as err:
            raise FingerprintError(f"unreadable ({err.strerror})", [path]) from err
    return {"head": head(root, deadline, env), "dirty": dirty}


def same_state(a: dict | None, b: dict | None) -> bool:
    """Whether two fingerprints show the same state."""
    return a is not None and b is not None and a == b


def _tree_paths(root: Path, commit: str, deadline: float | None) -> set[str]:
    done = git(root, "ls-tree", "-r", "--name-only", "-z", commit, deadline=deadline)
    return set(_paths(done.stdout))


def changed_paths(root: Path, old: dict, new: dict, deadline: float | None = None) -> list[str]:
    """The paths that changed between two fingerprints, sorted: those whose mark differs,
    and, when HEAD moved, those the commits changed (every path of the tree when one side
    has no commit)."""
    before, after = old.get("dirty", {}), new.get("dirty", {})
    found = {path for path in set(before) | set(after) if before.get(path) != after.get(path)}
    a, b = old.get("head"), new.get("head")
    if a != b:
        if a and b:
            done = git(
                root, "diff", "-z", "--name-only", "--no-renames", a, b, "--", deadline=deadline
            )
            found |= set(_paths(done.stdout))
        else:
            found |= _tree_paths(root, a or b, deadline)
    return sorted(found)
