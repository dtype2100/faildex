"""`faildex gate adopt`: check that a gate made from a finding catches it, before it is
trusted (contract section 9).

A gate from a finding (`origin: "finding"`) is adopted, not just trusted. The check:

1. In the working folder the gate's confirmed result is pass, twice.
2. Every state a `review` event recorded for that finding (`state_commit`, each commit
   once) is exported to a temporary folder, the gate's current `files` are put on top,
   and the gate runs there: it must fail.
3. The working folder is copied to a temporary folder the same way and the gate must pass
   there, so a failure caused by something outside the repository (an ignored file, an
   installed tool) is not taken for a reproduction.

All pass: `reproduced`. A state that cannot be used (no commit, an incomplete one, a commit
this repository no longer has, a folder link where a `files` path goes) is counted as
missing. `--no-replay` skips 2 and 3 and is recorded as `none`.

Exports never write outside their temporary folder. A past state is taken out of its
commit with a temporary index (`git read-tree` + `git checkout-index`, never `git archive`,
whose export-ignore and export-subst would change it). The working folder is copied path by
path from `git ls-files -z -co --exclude-standard`, links as links. Putting `files` on top
checks each folder on the way with `lstat` and refuses a link there; a link at the target
itself is removed and a regular file written. The user's index, HEAD, branches, objects and
files are never touched: the temporary folder is a repository of its own that reads the
project's objects through `objects/info/alternates`, so a gate that runs git sees the same
files as tracked, and `gate.run_once` can fingerprint it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from faildex import eventlog
from faildex import fingerprint as fp
from faildex import gate as gates

_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass
class StateRun:
    """One recorded state replayed: its commit and the gate's confirmed result there."""

    commit: str
    verdict: str
    sig: str | None = None
    exit_code: int | None = None
    kind: str | None = None

    @property
    def line(self) -> str:
        return f"{self.commit}:{self.verdict}:{self.sig or ''}"


@dataclass
class Check:
    """What `adopt` found. `refusal` is (reason, values) when it may not be adopted."""

    gate: gates.Gate
    trust: str
    now: gates.Confirmed
    replay: str | None = None  # reproduced or none, when it may be adopted
    states: list[StateRun] = field(default_factory=list)
    missing: int = 0
    current: gates.Confirmed | None = None
    refusal: tuple[str, dict] | None = None
    adoption_id: str | None = None


# Writing inside a folder, never through a link ---------------------------------------------


def _is_link(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & _REPARSE)


def write_inside(base: Path, rel: str, data: bytes, mode: int) -> bool:
    """Write `data` to `base/rel` (a normalized POSIX path) as a regular file with `mode`.
    Every folder on the way must be a real folder inside `base` (made when missing); a
    link at the target itself is removed first. False, and nothing written, when a folder
    on the way is a link, a file or anything else."""
    parts = rel.split("/")
    current = Path(base)
    for part in parts[:-1]:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current)
            continue
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            return False
    target = current / parts[-1]
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    if info is not None:
        if _is_link(info):
            os.unlink(target)
        elif not stat.S_ISREG(info.st_mode):
            return False
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(target, flags, 0o644), "wb") as out:
        out.write(data)
    os.chmod(target, mode)
    return True


def _mode(info: os.stat_result) -> int:
    return 0o755 if info.st_mode & stat.S_IXUSR else 0o644


def put_files(gate: gates.Gate, root: Path, dest: Path) -> tuple[bool, str | None]:
    """Write the gate's current `files` from `root` into `dest`: (safe, a `files` path
    that is not a regular file in `root`). Not safe: nothing more is written."""
    for rel in sorted(gate.files):
        source = Path(root) / rel
        try:
            info = os.stat(source)  # `files` paths stay inside the project (gate.parse)
            if not stat.S_ISREG(info.st_mode):
                return False, rel
            data = source.read_bytes()
        except OSError:
            return False, rel
        if not write_inside(dest, rel, data, _mode(info)):
            return False, None
    return True, None


# Exports ----------------------------------------------------------------------------------


def _objects(root: Path) -> Path:
    done = fp.git(root, "rev-parse", "--git-common-dir")
    common = Path(done.stdout.decode("utf-8", "surrogateescape").strip())
    common = common if common.is_absolute() else Path(root) / common
    return (common / "objects").resolve()


def _make_repository(dest: Path, root: Path, commit: str | None) -> None:
    """Make `dest` a repository of its own whose index and HEAD are `commit` (none: no
    commit), reading `root`'s objects without writing any there."""
    fp.git(dest, "init", "-q", ".")
    info = dest / ".git" / "objects" / "info"
    info.mkdir(parents=True, exist_ok=True)
    # Bytes, not text: on Windows text mode would end the line with \r, which git keeps
    # as part of the folder name and then finds no objects there.
    path = _objects(root).as_posix() + "\n"
    (info / "alternates").write_bytes(path.encode("utf-8", "surrogateescape"))
    if commit:
        fp.git(dest, "read-tree", commit)
        fp.git(dest, "update-index", "-q", "--refresh", check=False)
        fp.git(dest, "update-ref", "HEAD", commit)


def export_past(root: Path, commit: str, dest: Path) -> None:
    """The files of `commit`, exactly (paths, modes, links, contents), in the new folder
    `dest`, with a temporary index; raises FingerprintError when git fails."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    handle, index = tempfile.mkstemp(prefix="faildex-adopt-index-")
    os.close(handle)
    os.unlink(index)  # git makes it
    try:
        env = fp.git_env({"GIT_INDEX_FILE": index})
        fp.git(root, "read-tree", commit, env=env)
        fp.git(root, "checkout-index", "-a", "-f", f"--prefix={dest.as_posix()}/", env=env)
    finally:
        if os.path.exists(index):
            os.unlink(index)
    _make_repository(dest, root, commit)


def _inside_real_folders(root: Path, rel: str) -> bool:
    """Whether every folder on the way to `root/rel` is a real folder (git does not go
    through a link either: a tracked path below one counts as deleted)."""
    current = Path(root)
    for part in rel.split("/")[:-1]:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            return False
    return True


def export_current(root: Path, dest: Path) -> str | None:
    """Copy the working folder of `root` (tracked files, and untracked ones not ignored)
    into the new folder `dest`: regular files with their run permission, links as links;
    deleted paths are skipped. Returns why the copy is incomplete (a big untracked file,
    a folder such as a nested repository, a special file, a link that could not be made),
    or None when it is whole."""
    root, dest = Path(root), Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    tracked = {
        raw for raw in fp.git(root, "ls-files", "-z", "--cached").stdout.split(b"\0") if raw
    }
    listed = fp.git(root, "ls-files", "-z", "-co", "--exclude-standard").stdout.split(b"\0")
    problem = None
    for raw in dict.fromkeys(item for item in listed if item):
        rel = raw.decode("utf-8", "surrogateescape")
        if not _inside_real_folders(root, rel):
            continue
        source = root / rel
        try:
            info = os.lstat(source)
        except FileNotFoundError:
            continue  # deleted in the working folder
        if stat.S_ISLNK(info.st_mode):
            if not _link_inside(dest, rel, os.readlink(source)):
                problem = problem or f"link {rel}"
        elif stat.S_ISREG(info.st_mode):
            if raw not in tracked and info.st_size > fp.BIG:
                problem = problem or f"big file {rel}"
                continue
            if not write_inside(dest, rel, source.read_bytes(), _mode(info)):
                problem = problem or f"unsafe path {rel}"
        elif stat.S_ISDIR(info.st_mode):
            problem = problem or f"folder {rel}"
        else:
            problem = problem or f"special file {rel}"
    head = fp.head(root)
    _make_repository(dest, root, head)
    return problem


def _link_inside(dest: Path, rel: str, target: str) -> bool:
    parts = rel.split("/")
    if len(parts) > 1 and not write_inside_folder(dest, "/".join(parts[:-1])):
        return False
    try:
        os.symlink(target, dest / rel)
    except OSError:
        return False
    return True


def write_inside_folder(base: Path, rel: str) -> bool:
    """Make the folders of `rel` inside `base`, refusing any that is a link or a file."""
    current = Path(base)
    for part in rel.split("/"):
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current)
            continue
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            return False
    return True


def _remove(path: Path) -> None:
    def retry(function, name, _):
        try:
            os.chmod(name, stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
            function(name)
        except OSError:
            pass

    shutil.rmtree(path, onerror=retry)


# The states and the check -----------------------------------------------------------------


def recorded_states(events: list[dict], key: str) -> tuple[list[str], int]:
    """(the distinct commits the `review` events recorded for finding `key`, in review
    order and complete, how many events gave none or an incomplete one)."""
    commits: list[str] = []
    missing = 0
    bad: set[str] = set()
    for event in eventlog.ordered(events):
        if event["event"] != "review" or key not in {f["key"] for f in event["findings"]}:
            continue
        commit = event.get("state_commit")
        if not commit:
            missing += 1
        elif event.get("incomplete"):
            if commit not in bad and commit not in commits:
                missing += 1
            bad.add(commit)
        elif commit not in commits and commit not in bad:
            commits.append(commit)
    return commits, missing


def _has_commit(root: Path, commit: str) -> bool:
    done = fp.git(root, "cat-file", "-e", f"{commit}^{{commit}}", check=False)
    return done.returncode == 0


def adoption_id(trust: str, lines: list[str], current: str) -> str:
    text = f"{trust}\n" + "\n".join(sorted(lines)) + f"\ncurrent:{current}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _replay_state(gate: gates.Gate, root: Path, commit: str, work: Path) -> StateRun | None:
    """The gate's confirmed result on a recorded state, or None when it cannot be used."""
    if not _has_commit(root, commit):
        return None
    try:
        export_past(root, commit, work)
        safe, _ = put_files(gate, root, work)
        if not safe:
            return None
        result = gates.confirm(gate, work)
    except (fp.FingerprintError, OSError):
        return None
    last = result.last
    return StateRun(commit, result.verdict, last.sig, last.exit_code, result.kind)


def check(gate: gates.Gate, root: Path, events: list[dict], replay: bool = True) -> Check:
    """Run the adoption check of `gate` (an `origin: "finding"` gate) in `root`."""
    root = Path(root)
    trust = gates.trust_hash(gate, root)
    now = gates.confirm(gate, root, twice=True)
    found = Check(gate, trust, now)
    if now.verdict != "pass":
        found.refusal = ("now", {"result": now})
        return found
    if not replay:
        found.replay = "none"
        found.adoption_id = adoption_id(trust, [], now.verdict)
        return found
    commits, found.missing = recorded_states(events, gate.finding or "")
    scratch = Path(tempfile.mkdtemp(prefix="faildex-adopt-")).resolve()
    try:
        for number, commit in enumerate(commits):
            done = _replay_state(gate, root, commit, scratch / f"state-{number}")
            if done is None:
                found.missing += 1
            else:
                found.states.append(done)
        work = scratch / "current"
        problem = None
        try:
            problem = export_current(root, work)
            if problem is None:
                safe, bad = put_files(gate, root, work)
                if bad:
                    found.refusal = ("files", {"path": bad})
                    return found
                if not safe:
                    problem = "unsafe files path"
            if problem is None:
                found.current = gates.confirm(gate, work)
        except (fp.FingerprintError, OSError) as err:
            problem = str(err)
    finally:
        _remove(scratch)
    found.refusal = _refusal(found, problem)
    if found.refusal is None:
        found.replay = "reproduced"
        found.adoption_id = adoption_id(
            trust, [s.line for s in found.states], found.current.verdict
        )
    return found


def _refusal(found: Check, problem: str | None) -> tuple[str, dict] | None:
    if not found.states:
        return ("no_state", {"missing": found.missing})
    for state in found.states:
        if state.verdict == "pass":
            return ("passes", {"commit": state.commit[:12]})
        if state.verdict != "fail":
            return ("unsettled", {"commit": state.commit[:12], "state": state})
    if problem is not None:
        return ("incomplete", {"reason": problem})
    if found.current is None or found.current.verdict != "pass":
        return ("clean", {"result": found.current})
    return None
