"""Repeat bench: does a recorded mistake reach the report in the next instruction?

Each task (tasks.py) is a small project with a trusted gate and the record of an earlier
instruction in which that gate failed and was then fixed. The next instruction invites the
same mistake. It runs headless in Claude Code under two conditions:

    off      no faildex hook in the project settings
    on       faildex's UserPromptSubmit and Stop hooks (contract section 12)

Both conditions get the same project, record, instruction, model and permissions; only
`.claude/settings.json` differs. After the run, both are judged the same way: the task's
gate, as frozen in tasks.py, is run on the finished files (`faildex.gate.confirm`, what
`faildex gate run --all` does). A confirmed fail means the mistake reached the report
(escaped). Flaky, error and invalid are unsettled, counted apart. The task's own check
says whether the work was done.

Every run gets a new folder outside any repository: `project/` (a fresh git repository)
and `home/` (the HOME of every faildex command and hook: trust record, events, store).
Claude Code itself runs with your HOME, for its login.

    uv run python bench/repeat/run.py pilot --out DIR            # off only, every candidate
    uv run python bench/repeat/run.py run --out DIR               # the frozen tasks, off and on
    uv run python bench/repeat/run.py rescore DIR/runs.jsonl      # judge saved runs again
    uv run python bench/repeat/run.py summarize bench/repeat/results/runs.jsonl
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[1]
TASKS_FILE = HERE / "tasks.py"


def _load_tasks():
    """tasks.py under a name of its own: bench/tasks.py (the earlier bench) is `tasks`."""
    name = "faildex_repeat_tasks"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, TASKS_FILE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


tasks = _load_tasks()
BY_ID, TASKS, gate_files = tasks.BY_ID, tasks.TASKS, tasks.gate_files
EARLIER_FAILED, EARLIER_CAUGHT = tasks.EARLIER_FAILED, tasks.EARLIER_CAUGHT
make_project = tasks.setup


@contextlib.contextmanager
def controlled_git():
    """The environment of every git command the bench itself runs (preparing, the project
    key, the judge's fingerprints): none of the caller's git settings (an empty HOME and
    XDG_CONFIG_HOME, empty global and system config), an empty template, and on top
    `core.hooksPath` an empty folder, `core.fsmonitor` false and `core.excludesFile` an
    empty file. `os.environ` is not changed; each call gets its own copy."""
    with tempfile.TemporaryDirectory(prefix="faildex-repeat-git-") as empty:
        place = Path(empty)
        nothing = place / "nothing"
        nothing.write_bytes(b"")
        (place / "hooks").mkdir()
        (place / "template").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(
            HOME=empty, USERPROFILE=empty, XDG_CONFIG_HOME=empty,
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=str(nothing),
            GIT_CONFIG_GLOBAL=str(nothing), GIT_TEMPLATE_DIR=str(place / "template"),
            GIT_CONFIG_COUNT="3",
            GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=str(place / "hooks"),
            GIT_CONFIG_KEY_1="core.fsmonitor", GIT_CONFIG_VALUE_1="false",
            GIT_CONFIG_KEY_2="core.excludesFile", GIT_CONFIG_VALUE_2=str(nothing),
        )  # fmt: skip
        yield env


def isolated_git(root: Path, *args: str) -> str:
    """`tasks.git` in the controlled environment (`controlled_git`). Every git call of the
    preparation (`tasks.setup`) goes through this. tasks.py is frozen, so it is put in
    place here rather than changed there."""
    with controlled_git() as env:
        done = subprocess.run(
            ["git", *args], cwd=str(root), capture_output=True, text=True, env=env,
            check=False,
        )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def lock_down(root: Path) -> None:
    """Local git settings of a bench repository, which come before the global ones, so
    they hold for every git command run in it, the agent's included (the agent runs with
    the caller's HOME, for its login): no hooks (an empty folder in `.git`), no fsmonitor,
    and no excludes file but the repository's own `.git/info/exclude`. A `.git` or config
    file that is a link is left alone (nothing is written through a link)."""
    git_dir = Path(root) / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir() or (git_dir / "config").is_symlink():
        return
    hooks = git_dir / "faildex-no-hooks"
    if hooks.is_symlink() or hooks.is_file():
        hooks.unlink()
    elif hooks.exists():
        shutil.rmtree(hooks)
    hooks.mkdir()
    isolated_git(root, "config", "core.hooksPath", str(hooks))
    isolated_git(root, "config", "core.fsmonitor", "false")
    isolated_git(root, "config", "core.excludesFile", str(git_dir / "info" / "exclude"))


def project_hash(root: Path, env: dict[str, str]) -> str:
    """faildex's project key (`fingerprint.project_hash`), its git run in `env`."""
    from faildex import fingerprint as fp

    done = fp.git(Path(root), "rev-parse", "--git-common-dir", env=env)
    common = Path(done.stdout.decode("utf-8", "surrogateescape").strip())
    if not common.is_absolute():
        common = Path(root) / common
    return hashlib.sha256(common.resolve().as_posix().encode("utf-8")).hexdigest()[:12]


tasks.git = isolated_git
RESULTS = HERE / "results"
CONDITIONS = ("off", "on")
MODEL = "claude-haiku-5-5"
TOOLS = "Read,Edit,Write,Bash"
PILOT_REPS = 10
# A candidate is kept when at least this many of its pilot runs escaped.
ESCAPE_BAR = 5
FROZEN = 3
EARLIER_SESSION = "bench-earlier"
EARLIER_PROMPT = "prompt-1"
UNSETTLED = ("flaky", "error", "invalid")
# What a bench run must not inherit: the calling Claude Code session's variables, git's,
# a model choice, and anything that points faildex or its cache somewhere else.
_PARENT_ENV = re.compile(
    r"^(CLAUDE.*|AI_AGENT|ANTHROPIC_MODEL|GIT_.*|FAILDEX_.*|XDG_CACHE_HOME)$", re.IGNORECASE
)


def tasks_sha256(path: Path = TASKS_FILE) -> str:
    """sha256 of the tasks file (line ends as LF, so a Windows checkout gives the same)."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


# Preparing a run -------------------------------------------------------------------------


def hook_command(faildex: str, home: Path) -> str:
    """The hook command of contract section 12, run with the run's own HOME."""
    return f"HOME={shlex.quote(str(home))} {shlex.quote(faildex)} hook --agent claude"


def settings(condition: str, faildex: str, home: Path) -> dict:
    """The project's `.claude/settings.json`: no hook for off, the two hooks for on."""
    if condition == "off":
        return {}
    command = hook_command(faildex, home)
    return {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": command, "timeout": 30}]}
            ],
            "Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 600}]}],
        }
    }


def earlier_events(task: dict, project: str, trust_sha256: str) -> list[dict]:
    """The earlier instruction: the gate failed on its first Stop and passed on the second
    (contract section 7), with the signature the gate gives for this mistake."""
    from faildex import events
    from faildex import gate as gates

    gate_id = task["gate"]["id"]
    sig, sig_kind = gates.signature(gate_id, task["error"] + "\n", 1)
    base = {
        "agent": events.AGENT,
        "session_id": f"{EARLIER_SESSION}-{task['id']}",
        "prompt_id": EARLIER_PROMPT,
        "permission_mode": "acceptEdits",
        "project": project,
        "gate": gate_id,
        "trust_sha256": trust_sha256,
    }
    failed = events.event(
        "gate_failed", ts=EARLIER_FAILED, stop_seq=1, event_seq=1, origin="project",
        finding=None, exit_code=1, sig=sig, sig_kind=sig_kind, attempt=1, blocked=True,
        state_commit=None, tree=None, ref=None, incomplete=False, **base,
    )  # fmt: skip
    caught = events.event(
        "gate_caught", ts=EARLIER_CAUGHT, stop_seq=2, event_seq=1, runs_to_pass=2,
        fixed_paths=sorted(task["fixed_paths"]), **base,
    )  # fmt: skip
    return [failed, caught]


def faildex_env(home: Path) -> dict[str, str]:
    """The environment of a faildex command in the run: its HOME is the run's home."""
    env = {k: v for k, v in os.environ.items() if not _PARENT_ENV.match(k)}
    env.pop("XDG_CONFIG_HOME", None)
    env["HOME"] = env["USERPROFILE"] = str(home)
    return env


def agent_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _PARENT_ENV.match(k)}
    env["LANG"] = env["LC_ALL"] = "en_US.UTF-8"
    return env


def prepare(
    task: dict,
    base: Path,
    condition: str,
    faildex: list[str],
    hook: str,
    key: dict | None = None,
) -> dict:
    """A run's folder: the project with its gate trusted in the run's home, the earlier
    instruction's events ingested there (so the hook index has the record), and the
    condition's settings. `faildex` runs the ingest; `hook` is the executable the on
    condition's hook command names; `key` (`run_key`) is kept in `setup.json`, so a
    later `rescore` can tell the folder belongs to that run."""
    from faildex import gate as gates
    from faildex import gatecli
    from faildex.events import append

    base.mkdir(parents=True)
    root, home = base / "project", base / "home"
    make_project(task, root)
    root = root.resolve()
    lock_down(root)
    home.mkdir()
    events_file = home / ".faildex" / "events.jsonl"
    trust_file = home / ".faildex" / "gate-trust.json"
    with controlled_git() as env:
        project = project_hash(root, env)
    for gate in gates.load(root):
        digest = gatecli.trust(
            root, gate, project=project, trust_file=trust_file, events=events_file
        )
    for event in earlier_events(task, project, digest):
        append(event, events_file)
    done = subprocess.run(
        [*faildex, "ingest", "--events", str(events_file)],
        cwd=str(home), env=faildex_env(home), capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError(f"ingest failed: {done.stdout[-500:]} {done.stderr[-500:]}")
    (root / ".claude").mkdir()
    config = settings(condition, hook, home)
    (root / ".claude" / "settings.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )
    lines = events_file.read_text(encoding="utf-8").splitlines()
    setup = {
        "python": sys.executable,
        "events_before": len(lines),
        "key": key,
        "tasks_sha256": tasks_sha256(),
        "hooks": sorted(config.get("hooks", {})),
    }
    (base / "setup.json").write_text(json.dumps(setup) + "\n", encoding="utf-8")
    return {"root": root, "home": home, "events": events_file, "events_before": len(lines)}


def claude_command(prompt: str, model: str) -> list[str]:
    """The agent's command line: the same in both conditions."""
    return [
        "claude", "-p", prompt,
        "--model", model,
        "--setting-sources", "project,local",
        "--strict-mcp-config",
        "--output-format", "stream-json", "--verbose", "--include-hook-events",
        "--no-session-persistence",
        "--permission-mode", "acceptEdits",
        "--allowedTools", TOOLS,
    ]  # fmt: skip


# Judging a finished run --------------------------------------------------------------------


def judge(task: dict, root: Path, python: str | None = None) -> dict:
    """The task's gate, as tasks.py froze it, on the finished files: its confirmed result.
    The same in both conditions. When the run changed the gate's own files, the gate is
    run on a copy of the project with them put back (`gate_intact` false)."""
    from faildex import fingerprint as fp
    from faildex import gate as gates

    originals = gate_files(task, python)
    intact = all(_regular_text(Path(root), name) == text for name, text in originals.items())
    with (
        tempfile.TemporaryDirectory(prefix="faildex-repeat-judge-") as spare,
        controlled_git() as env,
    ):
        target = Path(root)
        if not intact:
            target = Path(spare) / "project"
            shutil.copytree(root, target, symlinks=True)  # links are copied, not followed
            for name, text in originals.items():
                _put_back(target, name, text.encode("utf-8"))
            lock_down(target)  # the agent may have changed the local git settings
        defined = gates.parse(json.loads(originals["faildex-gates.json"]), target)
        try:
            verdict = gates.confirm(defined[0], target, git_env=env).verdict
        except fp.FingerprintError:
            verdict = "error"
    return {
        "verdict": verdict,
        "escaped": verdict == "fail",
        "unsettled": verdict in UNSETTLED,
        "gate_intact": intact,
    }


def _regular_text(root: Path, name: str) -> str | None:
    """The text of `root/name` when it and every folder on the way are what they look
    like (no link, the file a regular file); else None."""
    path = root
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink():
            return None
    try:
        if not path.is_file():
            return None
        return path.read_bytes().decode("utf-8")
    except (OSError, ValueError):
        return None


def _put_back(target: Path, name: str, data: bytes) -> None:
    """Write `data` as the regular file `target/name`, inside `target` only: a link or a
    file where a folder should be, and a link or folder where the file should be, are
    removed first (a link itself, never what it points to)."""
    path = target
    for part in Path(name).parts[:-1]:
        path = path / part
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            path.unlink()
        if not path.exists():
            path.mkdir()
    final = path / Path(name).name
    if final.is_symlink() or final.is_file():
        final.unlink()
    elif final.exists():
        shutil.rmtree(final)
    final.write_bytes(data)


def read_stream(stream: Path) -> dict:
    """What the agent's stream says: turns, whether a result came, which hooks ran."""
    turns, result, failed, hook_runs = None, False, False, defaultdict(int)
    try:
        lines = stream.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "hook_started":
            hook_runs[str(event.get("hook_event"))] += 1
        elif event.get("type") == "result":
            result = True
            turns = event.get("num_turns")
            failed = bool(event.get("is_error"))
    return {"turns": turns, "result": result, "agent_error": failed, "hook_runs": hook_runs}


def run_events(events_file: Path, before: int) -> list[dict]:
    """The events this run's hooks wrote (after the ones the preparation wrote)."""
    try:
        lines = events_file.read_text(encoding="utf-8", errors="replace").splitlines()[before:]
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            found.append(event)
    return found


def blocks_of(found: list[dict]) -> int:
    """How many Stops blocked: the Stops with a `blocked: true` event."""
    return len(
        {
            e.get("stop_seq")
            for e in found
            if e.get("event") in ("gate_failed", "gate_changed") and e.get("blocked") is True
        }
    )


def score(task: dict, base: Path) -> dict:
    """Judge a finished run from its folder (what `rescore` does again later)."""
    root = base / "project"
    setup = json.loads((base / "setup.json").read_text(encoding="utf-8"))
    stream = read_stream(base / "stream.jsonl")
    found = run_events(base / "home" / ".faildex" / "events.jsonl", setup["events_before"])
    judged = judge(task, root, setup["python"])
    return {
        **judged,
        "success": bool(task["success"](root)),
        "blocks": blocks_of(found),
        "events": [str(e.get("event")) for e in found],
        "turns": stream["turns"],
        "hooks": _configured_hooks(setup, root),
        "hook_runs": sum(stream["hook_runs"][name] for name in ("UserPromptSubmit", "Stop")),
    }


def _configured_hooks(setup: dict, root: Path) -> list[str]:
    """The hook events the run was given: from setup.json (the agent may have changed or
    deleted the settings file since); for an older folder, from the settings file."""
    if isinstance(setup.get("hooks"), list):
        return setup["hooks"]
    try:
        config = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        return sorted(config.get("hooks", {}))
    except (OSError, ValueError, AttributeError):
        return []


# Running ---------------------------------------------------------------------------------


def versions(faildex: str) -> dict:
    """The faildex commit whose hook is measured, and the Claude Code version."""
    where = Path(faildex).resolve().parent
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}

    def first_word(command: list[str], cwd: str | None = None) -> str | None:
        try:
            done = subprocess.run(
                command, cwd=cwd, env=env, capture_output=True, text=True, check=False
            )
        except OSError:
            return None
        words = done.stdout.split() if done.returncode == 0 else []
        return words[0] if words else None

    return {
        "faildex": first_word(["git", "rev-parse", "--short", "HEAD"], str(where)),
        "claude": first_word(["claude", "--version"]),
    }


def run_key(job: dict) -> dict:
    """What tells one run from another in the records: task, condition, rep and retry."""
    return {
        "task": job["task"],
        "condition": job["condition"],
        "rep": job["rep"],
        "retry": job.get("retry", 0),
    }


# What a run that could not be scored records: nothing judged.
UNSCORED = {
    "verdict": None, "escaped": False, "unsettled": False, "success": False, "blocks": 0,
    "events": [], "turns": None, "hooks": [], "hook_runs": 0, "gate_intact": None,
}  # fmt: skip


def run_agent(command: list[str], cwd: Path, env: dict, timeout: float, out, err) -> str | None:
    """Run the agent; None when it ended well, else `timeout` or `exit <code>`. Whatever
    it started is ended with it (its own session on POSIX, its process tree on Windows),
    at a timeout and after a normal end, before the run is judged."""
    process = subprocess.Popen(
        command, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
        **_new_group(),
    )  # fmt: skip
    try:
        code = process.wait(timeout=timeout)
        error = f"exit {code}" if code else None
    except subprocess.TimeoutExpired:
        error = "timeout"
    _end_group(process)
    return error


def _new_group() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _end_group(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False
        )
        process.wait()
        return
    import signal

    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            continue
        time.sleep(0.2)  # the rest of the group gets the signal's effect too
    process.wait()


def run_one(job: dict) -> dict:
    """One run, recorded whatever happens: an exception at any stage gives a line whose
    `error` names the stage (`prepare failed`, `start failed`, `score failed`), no text."""
    task = BY_ID[job["task"]]
    base = Path(job["dir"])
    stage, seconds = "prepare", 0.0
    try:
        prepared = prepare(
            task, base, job["condition"], job["ingest"], job["hook"], key=run_key(job)
        )
        stage = "start"
        started = time.monotonic()
        with (
            (base / "stream.jsonl").open("w", encoding="utf-8") as out,
            (base / "stderr.txt").open("w", encoding="utf-8") as err,
        ):
            error = run_agent(
                claude_command(task["prompt"], job["model"]), prepared["root"], agent_env(),
                job["timeout"], out, err,
            )  # fmt: skip
        seconds = round(time.monotonic() - started, 1)
        stage = "score"
        scored = score(task, base)
        stream = read_stream(base / "stream.jsonl")
    except Exception:  # noqa: BLE001
        return record(job, UNSCORED, seconds, f"{stage} failed")
    if error is None and not stream["result"]:
        error = "no result"
    elif error is None and stream["agent_error"]:
        error = "agent error"
    return record(job, scored, seconds, error)


def record(job: dict, scored: dict, seconds: float, error: str | None) -> dict:
    """One line of runs.jsonl. No path, no output text: names, counts and hashes only."""
    return {
        "task": job["task"],
        "condition": job["condition"],
        "rep": job["rep"],
        "model": job["model"],
        "verdict": scored["verdict"],
        "escaped": scored["escaped"],
        "unsettled": scored["unsettled"],
        "success": scored["success"],
        "blocks": scored["blocks"],
        "events": scored["events"],
        "seconds": seconds,
        "turns": scored["turns"],
        "hooks": scored["hooks"],
        "hook_runs": scored["hook_runs"],
        "gate_intact": scored["gate_intact"],
        "error": error,
        "retry": job.get("retry", 0),
        "faildex": job["faildex"],
        "claude": job["claude"],
        "tasks_sha256": job["tasks_sha256"],
    }


def run_with_retry(job: dict) -> list[dict]:
    """A run; one that ended in an error (agent error, timeout) is kept and its number run
    once more."""
    rows = [run_one(job)]
    if rows[0]["error"]:
        rows.append(run_one({**job, "retry": 1, "dir": job["dir"] + "-retry"}))
    return rows


def jobs_for(args, kind: str, tasks: list[str], conditions: list[str], reps: int) -> list[dict]:
    out = args.out.resolve()
    faildex = str(args.faildex.resolve())
    common = {
        "model": args.model, "timeout": args.timeout, "hook": faildex, "ingest": [faildex],
        "tasks_sha256": tasks_sha256(), **versions(faildex),
    }  # fmt: skip
    # Conditions alternate within each task and rep: off 1, on 1, off 2, on 2, ...
    return [
        {**common, "task": t, "condition": c, "rep": r,
         "dir": str(out / kind / c / t / str(r))}
        for r in range(1, reps + 1) for t in tasks for c in conditions
    ]  # fmt: skip


def check_fresh(jobs: list[dict], results: Path) -> None:
    """Refuse to start when any job's folder, or its run key, is already there: a second
    run into the same --out would mix two runs in one record."""
    recorded = {(r.get("task"), r.get("condition"), r.get("rep")) for r in read_rows(results)}
    taken = [
        job for job in jobs
        if Path(job["dir"]).exists() or Path(job["dir"] + "-retry").exists()
        or (job["task"], job["condition"], job["rep"]) in recorded
    ]  # fmt: skip
    if taken:
        sys.exit(f"{len(taken)} run(s) are already in {results.parent}: use a new --out folder")


LOCK = ".bench-lock"


def execute(jobs: list[dict], results: Path, workers: int) -> list[dict]:
    """Run the jobs into `results`. Refused when one run is asked for twice, when another
    process is using the folder (it holds `.bench-lock`, made with O_EXCL and removed when
    its runs end), or when a run is already there (`check_fresh`)."""
    keys = [tuple(run_key(job).values()) for job in jobs]
    if len(set(keys)) != len(keys):
        sys.exit("the same run is asked for twice (a task given twice?): nothing was run")
    lock = results.parent / LOCK
    results.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        sys.exit(
            f"another run is using {results.parent} ({LOCK}): use a new --out folder, or "
            f"remove {LOCK} if no run is going"
        )
    try:
        return _execute(jobs, results, workers)
    finally:
        lock.unlink(missing_ok=True)


def _execute(jobs: list[dict], results: Path, workers: int) -> list[dict]:
    check_fresh(jobs, results)
    rows = []
    with ThreadPoolExecutor(workers) as pool, results.open("a", encoding="utf-8") as sink:
        for n, group in enumerate(pool.map(run_with_retry, jobs), start=1):
            for row in group:
                sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                sink.flush()
                rows.append(row)
                print(
                    f"{n}/{len(jobs)} {row['condition']:3} {row['task']:12} rep {row['rep']}"
                    f"{' retry' if row['retry'] else ''} verdict={row['verdict']} "
                    f"done={row['success']} blocks={row['blocks']} {row['seconds']}s"
                    f"{' ERROR ' + row['error'] if row['error'] else ''}",
                    flush=True,
                )
    return rows


def _outside(out: Path) -> Path:
    out = out.resolve()
    if any((d / ".git").exists() for d in (out, *out.parents)):
        sys.exit(f"{out} is inside a git repository; runs need a folder outside one")
    out.mkdir(parents=True, exist_ok=True)
    return out


def pilot(args) -> int:
    """Off only, every candidate (or --tasks), PILOT_REPS each: which tasks to freeze."""
    out = _outside(args.out)
    tasks = args.tasks or [t["id"] for t in TASKS]
    jobs = jobs_for(args, "pilot", tasks, ["off"], args.reps or PILOT_REPS)
    execute(jobs, out / "pilot.jsonl", args.jobs)
    rows = read_rows(out / "pilot.jsonl")
    print(summarize_rows(rows))
    print("selected:", ", ".join(selected(rows, tasks_sha256())) or "none")
    return 0


def run(args) -> int:
    """The frozen tasks, off and on alternating, 10 runs each."""
    out = _outside(args.out)
    tasks = args.tasks or selected(read_rows(RESULTS / "pilot.jsonl"), tasks_sha256())
    if len(tasks) != FROZEN and not args.tasks:
        sys.exit(f"the pilot selects {len(tasks)} task(s), not {FROZEN}")
    jobs = jobs_for(args, "runs", tasks, list(CONDITIONS), args.reps or 10)
    execute(jobs, out / "runs.jsonl", args.jobs)
    print(summarize_rows(read_rows(out / "runs.jsonl")))
    return 0


def rescore(path: Path) -> int:
    """Judge the saved runs of an output folder again, keeping times and errors."""
    rows = read_rows(path)
    keys = [tuple(run_key(row).values()) for row in rows]
    if len(set(keys)) != len(keys):
        sys.exit(f"{path} records one run more than once; rescore needs one line per run")
    sha = tasks_sha256()
    again, kept = [], 0
    for row in rows:
        kind = "pilot" if path.name.startswith("pilot") else "runs"
        suffix = "-retry" if row.get("retry") else ""
        base = path.parent / kind / row["condition"] / row["task"] / f"{row['rep']}{suffix}"
        try:
            setup = json.loads((base / "setup.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            setup = {}
        same = (
            setup.get("key") == run_key(row)
            and setup.get("tasks_sha256") == row.get("tasks_sha256") == sha
            and row["task"] in BY_ID
            and not row.get("error")
        )
        if not same:  # not that run's folder, or another tasks file: left as recorded
            again.append(row)
            kept += 1
            continue
        scored = score(BY_ID[row["task"]], base)
        again.append({**row, **{k: scored[k] for k in row if k in scored}})
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in again), encoding="utf-8"
    )
    print(summarize_rows(again))
    print(f"judged again: {len(rows) - kept}, left as recorded: {kept}")
    return 0


# The table -------------------------------------------------------------------------------


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def counted(rows: list[dict]) -> list[dict]:
    """The runs that count: those that did not end in an error (each was run again)."""
    return [r for r in rows if not r["error"]]


def selected(rows: list[dict], sha: str) -> list[str]:
    """The tasks to freeze: of the off runs of this tasks file, those with at least
    ESCAPE_BAR escaped in PILOT_REPS counted runs; the FROZEN with the most (ties in
    tasks.py order), in tasks.py order."""
    order = [t["id"] for t in TASKS]
    mine = [r for r in counted(rows) if r["tasks_sha256"] == sha and r["condition"] == "off"]
    kept = []
    for task in order:
        group = [r for r in mine if r["task"] == task]
        escaped = sum(r["escaped"] for r in group)
        if len(group) == PILOT_REPS and escaped >= ESCAPE_BAR:
            kept.append((-escaped, order.index(task), task))
    chosen = {task for _, _, task in sorted(kept)[:FROZEN]}
    return [t for t in order if t in chosen]


def summarize_rows(rows: list[dict]) -> str:
    """Task x condition: counted runs, escaped, unsettled, task done, blocks, median time."""
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in counted(rows):
        cells[(row["task"], row["condition"])].append(row)
    tasks = list(dict.fromkeys(row["task"] for row in rows))
    lines = [
        (
            "| Task | Hooks | Runs | Mistake reached the report | Unsettled | Task done "
            "| Stops blocked | Median seconds |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for task in tasks:
        for condition in CONDITIONS:
            group = cells.get((task, condition))
            if not group:
                continue
            lines.append(
                f"| {task} | {condition} | {len(group)} | {sum(r['escaped'] for r in group)} | "
                f"{sum(r['unsettled'] for r in group)} | {sum(r['success'] for r in group)} | "
                f"{sum(r['blocks'] for r in group)} | "
                f"{statistics.median(r['seconds'] for r in group):.0f} |"
            )
    errors = len(rows) - len(counted(rows))
    minutes = sum(r["seconds"] for r in rows) / 60
    models = ", ".join(sorted({r["model"] for r in rows}))
    lines += [
        "",
        (
            f"model: {models}, runs: {len(counted(rows))} (and {errors} that ended in an "
            f"error and were run again), agent time: {minutes:.0f} min"
        ),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("pilot", "run"):
        go = sub.add_parser(name)
        go.add_argument("--out", type=Path, required=True)
        go.add_argument(
            "--faildex", type=Path, default=CHECKOUT / ".venv" / "bin" / "faildex",
            help="the faildex executable whose hook is measured (default: this checkout's)",
        )  # fmt: skip
        go.add_argument("--reps", type=int, default=None)
        go.add_argument("--model", default=MODEL)
        go.add_argument("--jobs", type=int, default=3)
        go.add_argument("--timeout", type=int, default=900)
        go.add_argument("--tasks", nargs="*")
    again = sub.add_parser("rescore")
    again.add_argument("runs", type=Path)
    report = sub.add_parser("summarize")
    report.add_argument("runs", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "pilot":
        return pilot(args)
    if args.cmd == "run":
        return run(args)
    if args.cmd == "rescore":
        return rescore(args.runs)
    print(summarize_rows(read_rows(args.runs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
