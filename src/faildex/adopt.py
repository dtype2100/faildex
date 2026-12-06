"""`faildex gate adopt`: check that a gate made from a finding catches it, before it is
trusted (contract section 9).

A gate from a finding (`origin: "finding"`) is adopted, not just trusted. The check:

1. In the working folder the gate's confirmed result is pass, twice.
2. Every state a `review` event recorded for that finding (`state_commit`, each commit
   once, used when at least one of its events is complete) gets the gate's current
   `files` put on top, and the gate runs on it: it must fail.
3. The working state, taken the same way, must pass, so a failure caused by something
   outside the repository (an ignored file, an installed tool) is not taken for a
   reproduction.

All pass: `reproduced`. A state that cannot be used (no commit, only incomplete events, a
commit this repository no longer has) is counted as missing. `--no-replay` skips 2 and 3
and is recorded as `none`.

Every state goes the same way: a tree; the gate's `files` put on top in a temporary index
(`update-index --cacheinfo`, never on disk, so no link is followed); a checkout in a new
repository of its own; the run; the folder removed at once. The working state's tree is
made as a failure state's is (failstate.snapshot), its new objects kept in a temporary
object folder. The temporary repositories read the project's objects through
`objects/info/alternates`, and the git that makes them runs without the user's global or
system configuration, hooks, filesystem monitor or line-ending conversion, so what comes
out depends only on the tree and its own `.gitattributes` (and never `git archive`, whose
export-ignore and export-subst would change it). The user's index, HEAD, branches,
objects and files are never touched. The whole check has a time budget.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from faildex import eventlog, failstate
from faildex import fingerprint as fp
from faildex import gate as gates
from faildex.store import remove_tree

BUDGET = 600.0  # seconds, for the whole check: git commands and gate runs together
_REGULAR = ("100644", "100755")
_SYMLINKS = "false" if os.name == "nt" else "true"


class Refused(Exception):
    """The check stops: `reason` (an i18n key under gate.adopt.why) and its values."""

    def __init__(self, reason: str, **values):
        super().__init__(reason)
        self.reason = reason
        self.values = values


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
    """What `adopt` found. `refusal` is (reason, values) when it may not be adopted.
    `trust` is the trust hash the check was made with: the one an approval records."""

    gate: gates.Gate
    trust: str
    now: gates.Confirmed
    replay: str | None = None  # reproduced or none, when it may be adopted
    states: list[StateRun] = field(default_factory=list)
    missing: int = 0
    current: gates.Confirmed | None = None
    refusal: tuple[str, dict] | None = None
    adoption_id: str | None = None


def _remove(path: Path) -> None:
    """Delete a temporary folder without following a link out of it (store.remove_tree:
    a folder is made writable before its entries, a link is never chmod-ed)."""
    remove_tree(Path(path))


def _objects(root: Path, deadline: float | None) -> Path:
    done = fp.git(root, "rev-parse", "--git-common-dir", deadline=deadline)
    common = Path(done.stdout.decode("utf-8", "surrogateescape").strip())
    common = common if common.is_absolute() else Path(root) / common
    return (common / "objects").resolve()


def _write_alternates(objects: Path, folders: list[Path]) -> None:
    info = objects / "info"
    info.mkdir(parents=True, exist_ok=True)
    # Bytes, not text: in text mode Windows ends each line with \r, which git reads as
    # part of the folder name, and then finds no objects there.
    text = "".join(folder.as_posix() + "\n" for folder in folders)
    (info / "alternates").write_bytes(text.encode("utf-8", "surrogateescape"))


class Workspace:
    """The temporary git context of one adoption check: an object folder that reads the
    project's objects, and the repositories states are checked out in. `close` removes it
    all."""

    def __init__(self, root: Path, deadline: float | None = None):
        self.root = Path(root)
        self.deadline = deadline
        self.base = Path(tempfile.mkdtemp(prefix="faildex-adopt-")).resolve()
        try:
            self.home = self.base / "home"  # no ~/.gitconfig, for a git that ignores
            self.hooks = self.base / "hooks"  # GIT_CONFIG_GLOBAL; and no hook
            self.home.mkdir()
            self.hooks.mkdir()
            self.project_objects = _objects(self.root, deadline)
            self.git_dir = self.base / "store.git"
            self.git(self.base, "init", "-q", "--bare", "--template=", str(self.git_dir))
            self.objects = self.git_dir / "objects"
            _write_alternates(self.objects, [self.project_objects])
        except BaseException:
            self.close()
            raise
        self._made = 0

    def close(self) -> None:
        _remove(self.base)

    def env(self, extra: dict | None = None) -> dict:
        """The environment of every git command in this workspace, the runner's
        fingerprint included: no global or system configuration (the repositories' own
        configuration turns hooks, the filesystem monitor and line-ending conversion
        off). Never the gate's own environment (gate.environment)."""
        return fp.git_env(
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.home),
                **(extra or {}),
            }
        )

    def git(self, cwd: Path, *args: str, extra: dict | None = None, check: bool = True):
        """git with no global or system configuration, no hook, no filesystem monitor and
        no line-ending conversion."""
        env = self.env(extra)
        control = [
            "-c", f"core.hooksPath={self.hooks.as_posix()}",
            "-c", "core.fsmonitor=false",
            "-c", "core.autocrlf=false",
            "-c", f"core.symlinks={_SYMLINKS}",
        ]  # fmt: skip
        return fp.git(cwd, *control, *args, env=env, deadline=self.deadline, check=check)

    def _store(self, *args: str, extra: dict | None = None, check: bool = True):
        return self.git(
            self.base, *args, extra={"GIT_DIR": str(self.git_dir), **(extra or {})}, check=check
        )

    def has_commit(self, commit: str) -> bool:
        done = self._store("cat-file", "-e", f"{commit}^{{commit}}", check=False)
        return done.returncode == 0

    def tree_of(self, commit: str) -> str:
        if commit == "HEAD":
            commit = fp.head(self.root, self.deadline) or "HEAD"
        return self._store("rev-parse", "--verify", f"{commit}^{{tree}}").stdout.decode().strip()

    def current(self, ts: str) -> tuple[str, bool]:
        """(the working state's tree, whether it is incomplete): failstate.snapshot with
        its objects in this workspace, so the project gets none."""
        state = failstate.snapshot(self.root, ts, self.deadline, objects=self.objects)
        return state["tree"], state["incomplete"]

    def entries(self, tree: str, paths) -> list[tuple[str, str, str]]:
        """(mode, blob, path) of each path in `tree`; Refused(`files`) for one that is
        not a regular file there."""
        found = []
        for path in sorted(paths):
            out = self._store("ls-tree", "-z", tree, "--", path).stdout
            meta, _, name = out.split(b"\0")[0].decode("utf-8", "surrogateescape").partition("\t")
            parts = meta.split()
            if name != path or len(parts) != 3 or parts[0] not in _REGULAR or parts[1] != "blob":
                raise Refused("files", path=path)
            found.append((parts[0], parts[2], path))
        return found

    def overlay(self, tree: str, entries: list[tuple[str, str, str]]) -> str:
        """`tree` with each entry put at its path, in a temporary index: what stood in
        the way there (a link, a folder, a link to a folder) is replaced in the index,
        never on disk."""
        index = self.base / f"index-{self._made}-{len(entries)}"
        self._made += 1
        extra = {"GIT_INDEX_FILE": str(index)}
        try:
            self._store("read-tree", tree, extra=extra)
            for mode, blob, path in entries:
                self._store(
                    "update-index", "--add", "--replace", "--cacheinfo", f"{mode},{blob},{path}",
                    extra=extra,
                )  # fmt: skip
            return self._store("write-tree", extra=extra).stdout.decode().strip()
        finally:
            if index.exists():
                index.unlink()

    def checkout(self, tree: str, name: str | None = None) -> Path:
        """`tree` checked out in a new repository of its own, whose index and HEAD are
        that tree (the runner's fingerprint starts clean). Its own configuration keeps
        hooks, the filesystem monitor and line-ending conversion off for any git the gate
        runs there too."""
        self._made += 1
        dest = self.base / (name or f"state-{self._made}")
        self.git(self.base, "init", "-q", "--template=", str(dest))
        _write_alternates(dest / ".git" / "objects", [self.project_objects, self.objects])
        for key, value in (
            ("core.hooksPath", self.hooks.as_posix()),
            ("core.fsmonitor", "false"),
            ("core.autocrlf", "false"),
            ("core.symlinks", _SYMLINKS),
        ):
            self.git(dest, "config", key, value)
        self.git(dest, "read-tree", tree)
        self.git(dest, "checkout-index", "-a", "-f")
        name_, email = failstate.AUTHOR
        stamp = {
            "GIT_AUTHOR_NAME": name_,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_AUTHOR_DATE": "1000000000 +0000",
            "GIT_COMMITTER_NAME": name_,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_COMMITTER_DATE": "1000000000 +0000",
        }
        made = self.git(dest, "commit-tree", "--no-gpg-sign", tree, "-m", failstate.MESSAGE,
                        extra=stamp)  # fmt: skip
        self.git(dest, "update-ref", "HEAD", made.stdout.decode().strip())
        self.git(dest, "update-index", "-q", "--refresh", check=False)
        return dest

    def run(self, gate: gates.Gate, tree: str) -> gates.Confirmed:
        """Check `tree` out, run the gate there (confirmed) and remove the folder."""
        dest = self.checkout(tree)
        try:
            return gates.confirm(gate, dest, deadline=self.deadline, git_env=self.env())
        finally:
            _remove(dest)


# The states and the check -----------------------------------------------------------------


def recorded_states(events: list[dict], key: str) -> tuple[list[str], int]:
    """(the distinct commits the `review` events recorded for finding `key`, in review
    order, each with at least one complete event; how many could not be used: events with
    no commit, and commits whose every event was incomplete)."""
    order: list[str] = []
    complete: dict[str, bool] = {}
    missing = 0
    for event in eventlog.ordered(events):
        if event["event"] != "review" or key not in {f["key"] for f in event["findings"]}:
            continue
        commit = event.get("state_commit")
        if not commit:
            missing += 1
            continue
        if commit not in complete:
            order.append(commit)
        complete[commit] = complete.get(commit, False) or not event.get("incomplete")
    missing += sum(1 for commit in order if not complete[commit])
    return [commit for commit in order if complete[commit]], missing


def hash_now(root: Path, gate_id: str) -> str | None:
    """The trust hash of gate `gate_id` as the gate file defines it now (read again), or
    None when the file is gone or not valid, or no longer has that gate."""
    try:
        defined = gates.load(root)
    except (OSError, ValueError):
        return None
    found = next((gate for gate in defined if gate.id == gate_id), None)
    return gates.trust_hash(found, root) if found is not None else None


def adoption_id(trust: str, lines: list[str], current: str) -> str:
    text = f"{trust}\n" + "\n".join(sorted(lines)) + f"\ncurrent:{current}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _over_budget(confirmed: gates.Confirmed) -> bool:
    return confirmed.verdict == "error" and confirmed.kind == "budget"


def check(gate: gates.Gate, root: Path, events: list[dict], replay: bool = True) -> Check:
    """Run the adoption check of `gate` (an `origin: "finding"` gate) in `root`."""
    root = Path(root)
    deadline = time.monotonic() + BUDGET
    trust = gates.trust_hash(gate, root)
    now = gates.confirm(gate, root, twice=True, deadline=deadline)
    found = Check(gate, trust, now)
    try:
        # The gate file is read again here, after the tree is made (_replay_in) and
        # before writing (gatecli): a definition changed or removed meanwhile is refused.
        if hash_now(root, gate.id) != trust:
            raise Refused("changed_during")
        if _over_budget(now):
            raise Refused("budget")
        if now.verdict != "pass":
            raise Refused("now", result=now)
        if replay:
            _replay(found, root, events, deadline)
    except Refused as stop:
        found.refusal = (stop.reason, stop.values)
        return found
    found.replay = "reproduced" if replay else "none"
    lines = [state.line for state in found.states]
    found.adoption_id = adoption_id(trust, lines, found.current.verdict if replay else now.verdict)
    return found


def _replay(found: Check, root: Path, events: list[dict], deadline: float) -> None:
    workspace = None
    try:
        workspace = Workspace(root, deadline)
        _replay_in(found, workspace, events)
    except fp.FingerprintError as err:
        late = time.monotonic() >= deadline
        raise Refused("budget" if late else "git", error=str(err)) from None
    finally:
        if workspace is not None:
            workspace.close()


def _replay_in(found: Check, workspace: Workspace, events: list[dict]) -> None:
    gate = found.gate
    tree, incomplete = workspace.current(gates.now())
    if hash_now(workspace.root, gate.id) != found.trust:
        raise Refused("changed_during")
    if incomplete:
        raise Refused("incomplete")
    entries = workspace.entries(tree, gate.files)
    commits, found.missing = recorded_states(events, gate.finding or "")
    for commit in commits:
        if not workspace.has_commit(commit):
            found.missing += 1
            continue
        result = workspace.run(gate, workspace.overlay(workspace.tree_of(commit), entries))
        if _over_budget(result):
            raise Refused("budget")
        last = result.last
        found.states.append(StateRun(commit, result.verdict, last.sig, last.exit_code, result.kind))
    if not found.states:
        raise Refused("no_state", missing=found.missing)
    for state in found.states:
        if state.verdict == "pass":
            raise Refused("passes", commit=state.commit[:12])
        if state.verdict != "fail":
            raise Refused("unsettled", commit=state.commit[:12], state=state)
    found.current = workspace.run(gate, workspace.overlay(tree, entries))
    if _over_budget(found.current):
        raise Refused("budget")
    if found.current.verdict != "pass":
        raise Refused("clean", result=found.current)
