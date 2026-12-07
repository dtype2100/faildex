"""Deterministic gates: the project's `faildex-gates.json`, the trust record, and running one.

A gate is a program run without a shell in the project's top folder (`run`), with a fixed
environment, stdin closed, and nothing else as input: no list of changed paths is handed
to it, so the Stop hook, `faildex gate check`, `faildex gate run` and a rerun of an
earlier state judge from the same input. `when` only picks whether it runs.

A gate runs arbitrary commands, so the Stop hook runs only a definition that is trusted:
`~/.faildex/gate-trust.json` (outside the repository) holds, per project and gate id, the
trust hash a person accepted with `faildex gate trust` in a terminal. The trust hash
covers the definition and the content of the files it lists in `files` (the check's own
code); a file only named in `run` (perhaps the file under check) is not part of it.

One run gives pass (exit 0), fail (any other exit), error (`not_started`, `timeout`,
`budget`) or invalid (the working folder's fingerprint differs after the run: the gate
changed files). A confirmed result (`confirm`) runs a failing gate a second time and
blocks only on two equal failures; a different second result is flaky.

The format is fixed in docs/gates.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from faildex import fingerprint as fp

GATES_FILE = "faildex-gates.json"
TRUST = Path("~/.faildex/gate-trust.json")
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
# The largest gate file read, in bytes.
MAX_FILE = 1024 * 1024
# The largest trust record read, in bytes.
TRUST_LIMIT = 16 * 1024 * 1024
# The least time a cleanup after a timeout gets, even past the deadline (seconds).
CLEANUP_FLOOR = 1.0
_WINDOWS = os.name == "nt"
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_FINDING = re.compile(r"^[0-9a-f]{16}$")
_GATE_KEYS = frozenset(["id", "run", "when", "timeout", "files", "origin", "finding"])
_FILE_KEYS = frozenset(["version", "gates"])
# What every gate runs with, over the inherited environment minus GIT_*.
FIXED_ENV = {
    "LC_ALL": "C",
    "LANG": "C",
    "TZ": "UTC",
    "NO_COLOR": "1",
    "TERM": "dumb",
    "PYTHONHASHSEED": "0",
    "FAILDEX_GATE": "1",
}
# Lines and characters of a failing gate's output shown to the agent (never stored).
TAIL_LINES = 20
TAIL_CHARS = 2000


class GateFileError(ValueError):
    """The gate file is not valid; the message says where."""


class Unreadable(ValueError):
    """A small JSON file faildex reads (gate file, trust record, state, hook index) could
    not be read or parsed, whatever the reason; the message says why."""


def _size(limit: int) -> str:
    return f"{limit // (1024 * 1024)} MiB" if limit >= 1024 * 1024 else f"{limit} bytes"


def read_json(path: Path, limit: int = MAX_FILE):
    """The parsed JSON of a regular file of at most `limit` bytes. FileNotFoundError when
    it is not there; Unreadable for anything else (not a regular file, too large, not
    UTF-8, not JSON, nested too deep). Opened without blocking first, so a FIFO put in
    its place makes no reader wait."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as err:
        raise Unreadable(f"cannot be read ({err})") from err
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Unreadable("not a regular file")
        if info.st_size > limit:
            raise Unreadable(f"larger than {_size(limit)}")
        chunks, size = [], 0
        while size <= limit:
            block = os.read(fd, min(1 << 20, limit + 1 - size))
            if not block:
                break
            chunks.append(block)
            size += len(block)
    except OSError as err:
        raise Unreadable(f"cannot be read ({err})") from err
    finally:
        os.close(fd)
    if size > limit:
        raise Unreadable(f"larger than {_size(limit)}")
    try:
        return json.loads(b"".join(chunks).decode("utf-8"))
    except UnicodeDecodeError as err:
        raise Unreadable("not UTF-8 text") from err
    except (ValueError, RecursionError) as err:
        raise Unreadable(f"not valid JSON: {err}") from err


@dataclass(frozen=True)
class Gate:
    id: str
    run: tuple[str, ...]
    when: tuple[str, ...]
    timeout: int = DEFAULT_TIMEOUT
    files: tuple[str, ...] = ()
    origin: str = "project"
    finding: str | None = None

    def spec(self) -> dict:
        return {
            "id": self.id,
            "run": list(self.run),
            "when": list(self.when),
            "timeout": self.timeout,
            "files": sorted(self.files),
            "origin": self.origin,
            "finding": self.finding,
        }

    def matches(self, paths) -> bool:
        """Whether any of the changed `paths` (POSIX, project-relative) is one `when` names.
        `*` matches any characters, `/` included."""
        import fnmatch

        return any(fnmatch.fnmatchcase(path, pattern) for path in paths for pattern in self.when)


def _strings(value, what: str, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise GateFileError(f"{what} must be a list of strings")
    if not empty and (not value or not all(value)):
        raise GateFileError(f"{what} must be a list of non-empty strings")
    return tuple(value)


def _file_path(root: Path, path: str, gate_id: str) -> str:
    where = f"gate `{gate_id}`: files entry {path!r}"
    if (
        not path
        or path.endswith("/")
        or "\\" in path
        or PurePosixPath(path).is_absolute()
        or PureWindowsPath(path).is_absolute()
        or PureWindowsPath(path).drive
        or posixpath.normpath(path) != path
        or path == "."
        or ".." in PurePosixPath(path).parts
    ):
        raise GateFileError(f"{where} must be a normalized path inside the project")
    try:
        top = Path(root).resolve()
        real = (top / path).resolve()
        folder = real.is_dir()
        os.stat(top / path)  # resolve() lets a link loop pass on Python 3.13
    except FileNotFoundError:
        folder = False  # a file not there yet: its trust hash says `missing`
    except (OSError, RuntimeError, ValueError) as err:  # a link loop, among others
        raise GateFileError(f"{where} cannot be resolved ({err})") from err
    if real != top and top not in real.parents:
        raise GateFileError(f"{where} leads outside the project")
    if folder:
        raise GateFileError(f"{where} is a folder")
    return path


def parse(data: object, root: Path) -> list[Gate]:
    """The gates of a gate file's parsed JSON; GateFileError if anything is wrong,
    whatever it is (the Stop hook takes a gate file it cannot read as a changed one)."""
    try:
        return _parse(data, root)
    except GateFileError:
        raise
    except Exception as err:
        raise GateFileError(f"cannot be read ({type(err).__name__}: {err})") from err


def _parse(data: object, root: Path) -> list[Gate]:
    if not isinstance(data, dict):
        raise GateFileError("the file must hold a JSON object")
    unknown = set(data) - _FILE_KEYS
    if unknown:
        raise GateFileError(f"unknown key(s): {', '.join(sorted(unknown))}")
    if data.get("version") != 1 or isinstance(data.get("version"), bool):
        raise GateFileError("version must be 1")
    raw = data.get("gates")
    if not isinstance(raw, list):
        raise GateFileError("gates must be a list")
    gates, seen = [], set()
    for number, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise GateFileError(f"gate {number} must be an object")
        gate_id = entry.get("id")
        if not isinstance(gate_id, str) or not _ID.fullmatch(gate_id):
            raise GateFileError(f"gate {number}: id must match {_ID.pattern}")
        if gate_id in seen:
            raise GateFileError(f"gate `{gate_id}` is defined twice")
        seen.add(gate_id)
        unknown = set(entry) - _GATE_KEYS
        if unknown:
            raise GateFileError(f"gate `{gate_id}`: unknown key(s): {', '.join(sorted(unknown))}")
        run = _strings(entry.get("run"), f"gate `{gate_id}`: run")
        when = _strings(entry.get("when"), f"gate `{gate_id}`: when")
        timeout = entry.get("timeout", DEFAULT_TIMEOUT)
        if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
            raise GateFileError(f"gate `{gate_id}`: timeout must be a whole number 1-{MAX_TIMEOUT}")
        files = _strings(entry.get("files", []), f"gate `{gate_id}`: files", empty=True)
        if not all(files):
            raise GateFileError(f"gate `{gate_id}`: files must not hold an empty path")
        if len(set(files)) != len(files):
            raise GateFileError(f"gate `{gate_id}`: files lists a path twice")
        files = tuple(_file_path(root, path, gate_id) for path in files)
        origin = entry.get("origin", "project")
        finding = entry.get("finding")
        if origin == "project":
            if finding is not None:
                raise GateFileError(f'gate `{gate_id}`: finding goes with origin "finding" only')
        elif origin == "finding":
            if not isinstance(finding, str) or not _FINDING.fullmatch(finding):
                raise GateFileError(f'gate `{gate_id}`: origin "finding" needs a finding key')
        else:
            raise GateFileError(f'gate `{gate_id}`: origin must be "project" or "finding"')
        gates.append(Gate(gate_id, run, when, timeout, files, origin, finding))
    return gates


def load(root: Path) -> list[Gate]:
    """The gates of `<root>/faildex-gates.json`. FileNotFoundError when there is none,
    GateFileError when it cannot be read or is not valid, whatever the reason."""
    path = Path(root) / GATES_FILE
    try:
        data = read_json(path, MAX_FILE)
    except FileNotFoundError:
        raise
    except Unreadable as err:
        raise GateFileError(str(err)) from err
    return parse(data, root)


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def spec_hash(gate: Gate) -> str:
    """sha256 of the definition (defaults filled, `files` sorted), key order aside."""
    return hashlib.sha256(_canonical(gate.spec())).hexdigest()


def trust_hash(gate: Gate, root: Path, deadline: float | None = None) -> str:
    """sha256 of the definition and of each file `files` lists (`missing` when absent or
    unreadable). Past `deadline` (time.monotonic): fingerprint.FingerprintError."""
    text = spec_hash(gate)
    meter = fp.Meter(deadline)
    for path in sorted(gate.files):
        meter.check()
        target = Path(root) / path
        try:
            digest = fp.sha256_file(target, meter) if target.is_file() else "missing"
        except (OSError, RuntimeError, ValueError):
            digest = "missing"
        text += f"\n{path}\0{digest}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gate_key(project: str, gate_id: str) -> str:
    return f"{project}:{gate_id}"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The trust record -------------------------------------------------------------------------


def trust_path(path: Path | None = None) -> Path:
    return (path or TRUST).expanduser()


def read_trust(path: Path | None = None) -> dict:
    """The trust record (`{"version": 1, "projects": {...}}`); empty when missing or damaged.
    Every other top-level key (the report gates' `report_gates`, reportgate.py) is kept as
    it is, and `projects` is filled with `{}` when it is missing or not an object, so a
    writer that replaces the file whole keeps the other part."""
    try:
        data = read_json(trust_path(path), TRUST_LIMIT)
    except (OSError, Unreadable):
        return {"version": 1, "projects": {}}
    if not isinstance(data, dict):
        return {"version": 1, "projects": {}}
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    return data


def trusted_hash(record: dict, project: str, gate_id: str) -> str | None:
    entry = record.get("projects", {}).get(project, {})
    entry = entry.get(gate_id) if isinstance(entry, dict) else None
    value = entry.get("trust_sha256") if isinstance(entry, dict) else None
    return value if isinstance(value, str) else None


def is_trusted(record: dict, project: str, gate: Gate, root: Path) -> bool:
    return trusted_hash(record, project, gate.id) == trust_hash(gate, root)


def write_trust(
    project: str,
    gate: Gate,
    trust_sha256: str,
    *,
    path: Path | None = None,
    replay: str | None = None,
    at: str | None = None,
    wait: float | None = None,
) -> dict:
    """Record `trust_sha256` as trusted for (project, gate): no terminal check. `faildex gate
    trust` checks the terminal first; a bench or a test sets up a temporary home with this.
    The file is replaced whole (written aside, then renamed), under a lock."""
    target = trust_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "trust_sha256": trust_sha256,
        "at": at or now(),
        "origin": gate.origin,
        "finding": gate.finding,
        "replay": replay,
    }
    from faildex.events import LOCK_WAIT, lock_beside, locked

    with locked(lock_beside(target), LOCK_WAIT if wait is None else wait):
        record = read_trust(target)
        record["version"] = 1
        if not isinstance(record["projects"].get(project), dict):
            record["projects"][project] = {}  # damaged: this project's part starts again
        record["projects"][project][gate.id] = entry
        replace_json(target, record)
    return entry


def replace_json(target: Path, data: dict, deadline: float | None = None) -> None:
    """Write `data` to a file beside `target`, then rename it over `target`. The file is
    the owner's only (mkstemp makes it 0o600)."""
    import tempfile

    handle, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, sort_keys=True, indent=1)
            out.write("\n")
        for attempt in range(20):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:  # Windows: a reader has it open for a moment
                late = deadline is not None and time.monotonic() >= deadline
                if attempt == 19 or late:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# Running a gate ---------------------------------------------------------------------------


@dataclass
class Run:
    """One run of a gate. `output` (stderr, then stdout) is shown, never stored."""

    outcome: str  # pass, fail, error, invalid
    exit_code: int | None = None
    sig: str | None = None
    sig_kind: str | None = None
    kind: str | None = None  # error: not_started, timeout, budget; invalid: modified
    output: str = ""
    seconds: float = 0.0

    @property
    def key(self) -> tuple:
        return (self.outcome, self.exit_code, self.sig)


@dataclass
class Confirmed:
    """A gate's confirmed result: pass, fail, flaky, error or invalid, and its runs."""

    verdict: str
    runs: list[Run] = field(default_factory=list)

    @property
    def last(self) -> Run:
        return self.runs[-1]

    @property
    def kind(self) -> str | None:
        return next((run.kind for run in self.runs if run.kind), None)


def environment(gate_id: str) -> dict[str, str]:
    """The inherited environment without GIT_*, with FIXED_ENV and FAILDEX_GATE_ID."""
    return fp.git_env({**FIXED_ENV, "FAILDEX_GATE_ID": gate_id})


def program(gate: Gate, root: Path, env: dict[str, str]) -> str | None:
    """The program `run` starts: a path is taken from the project root, a name from PATH."""
    first = gate.run[0]
    if "/" in first or "\\" in first:
        path = Path(first) if Path(first).is_absolute() else Path(root) / first
        if path.is_file():
            return str(path)
        if _WINDOWS and not path.suffix:  # `gates/check` names gates/check.cmd there
            for suffix in (env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";"):
                candidate = path.with_name(path.name + suffix.lower()) if suffix else None
                if candidate is not None and candidate.is_file():
                    return str(candidate)
        return None
    return shutil.which(first, path=env.get("PATH"))


def signature(gate_id: str, output: str, code: int) -> tuple[str, str]:
    """(signature, kind): the error signature of the output, else `<id> exited <code>`."""
    from faildex.normalize import error_signature

    found = error_signature(output) if output.strip() else None
    if found:
        return found, "text"
    return f"{gate_id} exited {code}", "exit"


def cleanup_wait(deadline: float | None, most: float) -> float:
    """How long a cleanup after a timeout may wait: `most`, or what is left before the
    deadline, but at least CLEANUP_FLOOR (ending the gate matters more than the budget)."""
    if deadline is None:
        return most
    return max(CLEANUP_FLOOR, min(most, deadline - time.monotonic()))


def _kill(process: subprocess.Popen, job=None, wait: float = 30) -> None:
    """End the gate and everything it started: its own process group on POSIX, its job
    object on Windows (which holds what it started even after the gate itself ended)."""
    try:
        if os.name == "nt":
            if job is not None:
                job.terminate()
            else:  # no job object: the tree under the gate, if the gate still runs
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                    capture_output=True,
                    check=False,
                    timeout=wait,
                )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


class _Job:
    """A Windows job object the gate runs in, made to end every process in it when it is
    closed (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE): a process the gate started goes with it
    even when the gate has already ended. The gate starts before it joins the job, so a
    process it starts in its first instant can escape; a gate's interpreter takes far
    longer than that to start anything."""

    def __init__(self, process: subprocess.Popen):
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class Counters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in ("Read", "Write", "Other", "ReadBytes", "WriteBytes", "OtherBytes")
            ]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", Basic),
                ("IoInfo", Counters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel.SetInformationJobObject(
            self.handle,
            9,
            ctypes.byref(info),
            ctypes.sizeof(info),  # 9: extended limits
        ) and kernel.AssignProcessToJobObject(self.handle, int(process._handle))
        if not ok:
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "the job object could not hold the gate")

    def terminate(self) -> None:
        if self.handle:
            self.kernel.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        """Close the job: whatever still runs in it ends (KILL_ON_JOB_CLOSE)."""
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _joined(stderr: bytes, stdout: bytes) -> str:
    """stderr, a line break, stdout."""
    return stderr.decode("utf-8", "replace") + "\n" + stdout.decode("utf-8", "replace")


def _fingerprint(root: Path, deadline: float | None, git_env: dict[str, str] | None) -> dict:
    """fp.fingerprint, with `git_env` only when one is given (the call is unchanged
    otherwise)."""
    if git_env is None:
        return fp.fingerprint(root, deadline)
    return fp.fingerprint(root, deadline, env=git_env)


def run_once(
    gate: Gate,
    root: Path,
    *,
    before: dict | None = None,
    deadline: float | None = None,
    git_env: dict[str, str] | None = None,
) -> Run:
    """Run `gate` once in `root`. `before` is the fingerprint just taken (taken here if
    None); a different one after the run makes it invalid, even after a timeout
    (invalid > error). `deadline` (time.monotonic) is the whole budget: a gate whose
    timeout does not fit in it is an error (`budget`), and the fingerprints keep to it
    (fingerprint.FingerprintError past it). `git_env` is the environment of the
    fingerprints' git commands (never the gate's)."""
    root = Path(root)
    if deadline is not None and deadline - time.monotonic() < gate.timeout:
        return Run("error", kind="budget")
    if before is None:
        before = _fingerprint(root, deadline, git_env)
    env = environment(gate.id)
    found = program(gate, root, env)
    if found is None:
        return Run("error", kind="not_started")
    started = time.monotonic()
    options: dict = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    try:
        process = subprocess.Popen(
            [found, *gate.run[1:]],
            cwd=str(root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **options,
        )
    except OSError:
        return Run("error", kind="not_started")
    job = None
    if os.name == "nt":
        try:
            job = _Job(process)
        except (OSError, AttributeError, ValueError):
            job = None  # taskkill then, for what still runs under the gate
    timed_out = False
    stdout = stderr = b""
    try:
        stdout, stderr = process.communicate(timeout=gate.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill(process, job, cleanup_wait(deadline, 30))
        try:
            process.communicate(timeout=cleanup_wait(deadline, 5))
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
    finally:
        if os.name != "nt":
            try:  # whatever the gate left running in its group goes with it
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        elif job is not None:
            job.close()  # the same on Windows: what is left in the job ends
    seconds = time.monotonic() - started
    after = _fingerprint(root, deadline, git_env)
    if after != before:
        output = "" if timed_out else _joined(stderr, stdout)
        code = None if timed_out else process.returncode
        return Run("invalid", code, kind="modified", output=output, seconds=seconds)
    if timed_out:
        return Run("error", kind="timeout", seconds=seconds)
    output = _joined(stderr, stdout)
    if process.returncode == 0:
        return Run("pass", 0, output=output, seconds=seconds)
    sig, sig_kind = signature(gate.id, output, process.returncode)
    return Run("fail", process.returncode, sig, sig_kind, output=output, seconds=seconds)


def combine(runs: list[Run]) -> str:
    """The verdict of one or two runs: invalid > error > flaky > fail > pass."""
    outcomes = [run.outcome for run in runs]
    if "invalid" in outcomes:
        return "invalid"
    if "error" in outcomes:
        return "error"
    if len(runs) == 2 and runs[0].key != runs[1].key:
        return "flaky"
    return outcomes[0]


def confirm(
    gate: Gate,
    root: Path,
    *,
    before: dict | None = None,
    deadline: float | None = None,
    twice: bool = False,
    ready=None,
    git_env: dict[str, str] | None = None,
) -> Confirmed:
    """Run once; run again when the first run failed (or always, with `twice`, as
    `faildex gate check` does), and combine. `ready`, when given, is asked just before
    each run whether the gate's check is still the trusted one: when it says no, the
    gate does not run and the verdict is `changed`. `git_env`: see run_once."""
    runs: list[Run] = []
    if ready is not None and not ready():
        return Confirmed("changed", runs)
    first = run_once(gate, root, before=before, deadline=deadline, git_env=git_env)
    runs.append(first)
    if first.outcome == "fail" or (twice and first.outcome == "pass"):
        if ready is not None and not ready():
            return Confirmed("changed", runs)
        runs.append(run_once(gate, root, before=before, deadline=deadline, git_env=git_env))
    return Confirmed(combine(runs), runs)


def tail(output: str, lines: int = TAIL_LINES, chars: int = TAIL_CHARS) -> str:
    """The end of a gate's output: its last `lines` lines, at most `chars` characters."""
    text = "\n".join(output.rstrip("\n").splitlines()[-lines:])
    return text if len(text) <= chars else text[-chars:]


def python_word() -> str:
    """How a starter gate file names Python: `python` on Windows, else `python3`."""
    return "python" if sys.platform == "win32" else "python3"
