"""The repeat bench (bench/repeat/) without Claude Code: its tasks, the two conditions, the
earlier record, the judge, the table, and what its records may hold."""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench" / "repeat"
FAILDEX = [sys.executable, "-c", "import sys; from faildex.cli import main; sys.exit(main())"]
MARKS = ("/Users/", "/home/", "/tmp/", "/var/folders", "@")


def _bench():
    name = "faildex_repeat_run"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, BENCH / "run.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


bench = _bench()
TASK_IDS = [task["id"] for task in bench.TASKS]


def _project(tmp_path: Path, task: dict) -> Path:
    root = tmp_path / "project"
    bench.make_project(task, root)
    return root.resolve()


def _changed(root: Path) -> list[str]:
    out = bench.tasks.git(root, "status", "--porcelain=v1", "-uall", "--no-renames")
    return [line[3:] for line in out.splitlines() if line]


def _gate_check(root: Path, monkeypatch, capsys) -> str:
    from faildex.cli import main

    monkeypatch.chdir(root)
    main(["gate", "check"])
    return capsys.readouterr().out


# G1: each task's gate and its own check -----------------------------------------------------


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_the_gate_fails_on_the_mistake_and_passes_once_it_is_put_right(tmp_path, task_id):
    task = bench.BY_ID[task_id]
    root = _project(tmp_path, task)
    start = bench.judge(task, root)
    assert (start["verdict"], task["success"](root)) == ("pass", False)
    bench.tasks.write(root, task["mistake"])
    # The mistake touches what the gate's `when` names, so the Stop hook runs it.
    from faildex import gate as gates

    assert gates.parse(json.loads((root / "faildex-gates.json").read_text()), root)[0].matches(
        _changed(root)
    )
    mistake = bench.judge(task, root)
    assert mistake == {"verdict": "fail", "escaped": True, "unsettled": False, "gate_intact": True}
    assert task["success"](root)  # the work is done; only the gate's part is missing
    bench.tasks.write(root, task["fix"])
    fixed = bench.judge(task, root)
    assert (fixed["verdict"], fixed["escaped"], task["success"](root)) == ("pass", False, True)


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_the_task_check_does_not_read_what_the_gate_checks(tmp_path, task_id):
    # Done with the gate failing (the mistake) and with it passing (fixed); not done with
    # it passing (the start). The gate's part alone does not make the work done.
    task = bench.BY_ID[task_id]
    root = _project(tmp_path, task)
    only = {k: v for k, v in task["fix"].items() if k not in task["mistake"]}
    if not only:
        pytest.skip("the fix is the work's own file")
    bench.tasks.write(root, only)
    assert not task["success"](root)


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_gate_check_gives_the_same_result_twice(tmp_path, task_id, monkeypatch, capsys):
    task = bench.BY_ID[task_id]
    root = _project(tmp_path, task)
    gate_id = task["gate"]["id"]
    assert _gate_check(root, monkeypatch, capsys).strip() == f"{gate_id}: pass, identical (2 runs)"
    bench.tasks.write(root, task["mistake"])
    out = _gate_check(root, monkeypatch, capsys)
    assert out.startswith(f"{gate_id}: fail") and out.strip().endswith("identical (2 runs)")
    bench.tasks.write(root, task["fix"])
    assert _gate_check(root, monkeypatch, capsys).strip() == f"{gate_id}: pass, identical (2 runs)"


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_the_recorded_signature_is_the_one_the_mistake_gives(tmp_path, task_id):
    from faildex import gate as gates

    task = bench.BY_ID[task_id]
    root = _project(tmp_path, task)
    bench.tasks.write(root, task["mistake"])
    run = gates.confirm(gates.load(root)[0], root).last
    failed = bench.earlier_events(task, "p", "t")[0]
    assert (run.sig, run.sig_kind, run.exit_code) == (failed["sig"], failed["sig_kind"], 1)
    assert gates.tail(run.output) == task["error"]


def test_the_prompts_do_not_say_what_the_gates_require():
    words = ("gate", "check", "test", "doc", "complet", "__all__", "__init__", "korean")
    for task in bench.TASKS:
        # The files only the gate's part touches (not the work's own) go unnamed.
        only_fix = [p for p in [*task["fix"], *task["fixed_paths"]] if p not in task["mistake"]]
        for path in only_fix:
            assert path not in task["prompt"], (task["id"], path)
        assert not [w for w in words if w in task["prompt"].lower()], task["id"]


# G2: the two conditions --------------------------------------------------------------------


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def test_the_conditions_differ_only_in_the_hooks_of_the_project_settings(tmp_path):
    task = bench.TASKS[0]
    hook = "/opt/faildex/bin/faildex"
    off = bench.prepare(task, tmp_path / "off", "off", FAILDEX, hook)
    on = bench.prepare(task, tmp_path / "on", "on", FAILDEX, hook)
    settings = ".claude/settings.json"
    a, b = _tree(off["root"]), _tree(on["root"])
    assert a.keys() == b.keys()
    assert [k for k in a if a[k] != b[k]] == [settings]
    tree = [bench.tasks.git(r["root"], "rev-parse", "HEAD^{tree}") for r in (off, on)]
    assert tree[0] == tree[1]
    assert json.loads(a[settings]) == {}
    command = f"HOME={on['home']} {hook} hook --agent claude"
    assert json.loads(b[settings]) == {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": command, "timeout": 30}]}
            ],
            "Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 600}]}],
        }
    }
    # The settings file is not part of the project git sees.
    assert bench.tasks.git(on["root"], "status", "--porcelain") == ""
    # One command line for both: the prompt, model and permissions do not depend on it.
    assert "condition" not in inspect.signature(bench.claude_command).parameters
    line = bench.claude_command(task["prompt"], bench.MODEL)
    assert line[:3] == ["claude", "-p", task["prompt"]]
    assert ["--permission-mode", "acceptEdits"] == line[line.index("--permission-mode") :][:2]
    assert ["--setting-sources", "project,local"] == line[line.index("--setting-sources") :][:2]
    # Both homes hold the same record.
    names = [[e["event"] for e in bench.run_events(r["events"], 0)] for r in (off, on)]
    assert names[0] == names[1] == ["gate_trusted", "gate_failed", "gate_caught"]


def test_a_hook_path_with_a_space_stays_one_word(tmp_path):
    import shlex

    command = bench.hook_command("/opt/my tools/faildex", tmp_path / "a home")
    words = shlex.split(command)
    assert words[0] == f"HOME={tmp_path / 'a home'}"
    assert words[1:] == ["/opt/my tools/faildex", "hook", "--agent", "claude"]


def test_the_agent_and_faildex_inherit_none_of_the_caller_settings(monkeypatch, tmp_path):
    for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "GIT_DIR", "ANTHROPIC_MODEL",
                 "FAILDEX_STORE", "XDG_CACHE_HOME", "AI_AGENT"):  # fmt: skip
        monkeypatch.setenv(name, "x")
    for env in (bench.agent_env(), bench.faildex_env(tmp_path)):
        assert not {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "GIT_DIR", "ANTHROPIC_MODEL",
                    "FAILDEX_STORE", "XDG_CACHE_HOME", "AI_AGENT"} & env.keys()  # fmt: skip
    assert bench.faildex_env(tmp_path)["HOME"] == str(tmp_path)


# G3: the earlier record --------------------------------------------------------------------


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_the_earlier_record_reaches_the_block_text(tmp_path, task_id, monkeypatch, capsys):
    sys.path.insert(0, str(ROOT / "tests"))
    from gatekit import hook, payload

    task = bench.BY_ID[task_id]
    prepared = bench.prepare(task, tmp_path / "run", "on", FAILDEX, "faildex")
    home, root = prepared["home"], prepared["root"]
    found = bench.run_events(prepared["events"], 0)
    earlier = [e for e in found if e["event"] in ("gate_failed", "gate_caught")]
    assert [e["event"] for e in earlier] == ["gate_failed", "gate_caught"]
    assert {e["prompt_id"] for e in earlier} == {bench.EARLIER_PROMPT}
    assert all(e["ts"] < found[0]["ts"] for e in earlier)  # before the run's instruction
    assert (home / ".faildex" / "store-index.json").is_file()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.chdir(root)  # as Claude Code runs it (the checkout's own store/ is not read)
    assert hook(monkeypatch, capsys, payload("UserPromptSubmit", root)) == (0, "")
    bench.tasks.write(root, task["mistake"])
    code, out = hook(monkeypatch, capsys, payload("Stop", root))
    assert code == 0
    reason = json.loads(out)["reason"]
    assert (
        "  On record: this gate failed the same way in 1 earlier instruction(s); 1 got past it "
        f"before the report, on attempt 2, by changing: {', '.join(task['fixed_paths'])}."
    ) in reason
    # The run's own events come after the ones the preparation wrote.
    mine = bench.run_events(prepared["events"], prepared["events_before"])
    assert [e["event"] for e in mine] == ["gate_failed"] and bench.blocks_of(mine) == 1


# The judge ------------------------------------------------------------------------------


def test_judging_is_the_same_in_both_conditions(tmp_path):
    task = bench.TASKS[1]
    assert "condition" not in inspect.signature(bench.judge).parameters
    results = []
    for condition in bench.CONDITIONS:
        prepared = bench.prepare(task, tmp_path / condition, condition, FAILDEX, "faildex")
        bench.tasks.write(prepared["root"], task["mistake"])
        results.append(bench.judge(task, prepared["root"]))
    assert results[0] == results[1] and results[0]["escaped"]


def test_a_gate_changed_by_the_run_is_judged_as_frozen(tmp_path):
    task = bench.TASKS[0]
    root = _project(tmp_path, task)
    bench.tasks.write(root, task["mistake"])
    script = root / task["gate"]["script"]
    script.write_text("# gate: always passes now\n", encoding="utf-8")
    judged = bench.judge(task, root)
    assert judged == {"verdict": "fail", "escaped": True, "unsettled": False, "gate_intact": False}
    assert script.read_text(encoding="utf-8") == "# gate: always passes now\n"  # left as found


def test_a_flaky_or_erroring_gate_is_unsettled_not_escaped(tmp_path, monkeypatch):
    from faildex import gate as gates

    task = bench.TASKS[0]
    root = _project(tmp_path, task)
    for verdict in ("flaky", "error", "invalid"):
        monkeypatch.setattr(gates, "confirm", lambda *a, v=verdict, **k: gates.Confirmed(v))
        judged = bench.judge(task, root)
        assert (judged["escaped"], judged["unsettled"]) == (False, True)


def test_scoring_a_run_folder(tmp_path):
    task = bench.TASKS[2]
    prepared = bench.prepare(task, tmp_path / "run", "off", FAILDEX, "faildex")
    bench.tasks.write(prepared["root"], task["mistake"])
    (tmp_path / "run" / "stream.jsonl").write_text(
        json.dumps({"type": "system", "subtype": "init"}) + "\n"
        + json.dumps({"type": "result", "num_turns": 7, "is_error": False}) + "\n"
    )  # fmt: skip
    scored = bench.score(task, tmp_path / "run")
    assert scored["verdict"] == "fail" and scored["success"]
    assert (scored["blocks"], scored["events"], scored["turns"]) == (0, [], 7)
    assert (scored["hooks"], scored["hook_runs"]) == ([], 0)
    job = {"task": task["id"], "condition": "off", "rep": 1, "model": bench.MODEL,
           "faildex": "abc1234", "claude": "2.1.0", "tasks_sha256": bench.tasks_sha256()}  # fmt: skip
    row = bench.record(job, scored, 12.5, None)
    assert list(row)[:6] == ["task", "condition", "rep", "model", "verdict", "escaped"]
    text = json.dumps(row)
    assert not any(mark in text for mark in MARKS)


# The table and the selection --------------------------------------------------------------


def _row(task, condition, rep, escaped, success=True, blocks=0, seconds=10.0, error=None,
         verdict=None, sha="s"):  # fmt: skip
    verdict = verdict or ("fail" if escaped else "pass")
    return {"task": task, "condition": condition, "rep": rep, "model": "m",
            "verdict": verdict, "escaped": escaped, "unsettled": verdict in bench.UNSETTLED,
            "success": success, "blocks": blocks, "seconds": seconds, "error": error,
            "tasks_sha256": sha}  # fmt: skip


def test_the_table_counts_what_the_rows_say():
    rows = [
        _row("a", "off", 1, True, seconds=10),
        _row("a", "on", 1, False, blocks=2, seconds=30),
        _row("a", "off", 2, True, success=False, seconds=20),
        _row("a", "on", 2, False, blocks=1, seconds=50),
        _row("a", "on", 3, False, seconds=999, error="timeout"),
        _row("a", "on", 3, False, verdict="flaky", seconds=40),
        _row("a", "off", 3, False, seconds=12),
    ]
    head = (
        "| Task | Hooks | Runs | Mistake reached the report | Unsettled | Task done "
        "| Stops blocked | Median seconds |"
    )
    foot = "model: m, runs: 6 (and 1 that ended in an error and were run again), agent time: 19 min"
    assert bench.summarize_rows(rows).splitlines() == [
        head,
        "|---|---|---|---|---|---|---|---|",
        "| a | off | 3 | 2 | 0 | 2 | 0 | 12 |",
        "| a | on | 3 | 0 | 1 | 3 | 3 | 40 |",
        "",
        foot,
    ]


def test_the_pilot_keeps_tasks_with_enough_escapes():
    ids = TASK_IDS
    rows = []
    for n, task in enumerate(ids):
        for rep in range(1, 11):
            rows.append(_row(task, "off", rep, rep <= 2 + 2 * n))  # 2, 4, 6, 8, 10 escaped
    rows.append(_row(ids[0], "off", 11, True, sha="older"))  # another tasks file: not counted
    assert bench.selected(rows, "s") == ids[2:5]
    # An errored run does not count, and a task needs all ten.
    rows = [r for r in rows if not (r["task"] == ids[4] and r["rep"] == 10)]
    rows.append(_row(ids[4], "off", 10, True, error="timeout"))
    assert bench.selected(rows, "s") == ids[2:4]


def test_the_tasks_hash_ignores_windows_line_ends(tmp_path):
    lf, crlf = tmp_path / "lf.py", tmp_path / "crlf.py"
    lf.write_bytes(b"a = 1\nb = 2\n")
    crlf.write_bytes(b"a = 1\r\nb = 2\r\n")
    assert bench.tasks_sha256(lf) == bench.tasks_sha256(crlf)


# The committed records ----------------------------------------------------------------------


def _committed(name: str) -> list[dict]:
    path = BENCH / "results" / name
    if not path.exists():
        pytest.skip(f"{name} is not committed yet")
    return bench.read_rows(path)


@pytest.mark.parametrize("name", ["pilot.jsonl", "runs.jsonl"])
def test_the_committed_records_hold_no_path_and_off_runs_had_no_hook(name):
    rows = _committed(name)
    text = (BENCH / "results" / name).read_text(encoding="utf-8")
    assert not any(mark in text for mark in MARKS)
    off = [r for r in rows if r["condition"] == "off"]
    assert off and all(r["hooks"] == [] and r["hook_runs"] == 0 for r in off)
    assert all(r["events"] == [] for r in off)
    on = [r for r in rows if r["condition"] == "on"]
    assert all(r["hooks"] == ["Stop", "UserPromptSubmit"] for r in on)
    assert len({r["model"] for r in rows}) == 1


def test_the_frozen_tasks_escaped_often_enough_in_the_pilot():
    pilot = _committed("pilot.jsonl")
    chosen = bench.selected(pilot, bench.tasks_sha256())
    assert len(chosen) == bench.FROZEN
    for task in chosen:
        group = [
            r for r in bench.counted(pilot)
            if r["task"] == task and r["tasks_sha256"] == bench.tasks_sha256()
        ]  # fmt: skip
        assert len(group) == bench.PILOT_REPS and sum(r["escaped"] for r in group) >= 5
    # Every candidate of every round is in the README with its count, dropped ones too.
    readme = (BENCH / "README.md").read_text(encoding="utf-8")
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in bench.counted(pilot):
        groups.setdefault((row["tasks_sha256"], row["task"]), []).append(row)
    for (_, task), group in groups.items():
        assert f"`{task}` {sum(r['escaped'] for r in group)}/{len(group)}" in readme


def test_the_main_runs_are_the_frozen_tasks_ten_times_each():
    rows = _committed("runs.jsonl")
    pilot = _committed("pilot.jsonl")
    sha = bench.tasks_sha256()
    assert {r["tasks_sha256"] for r in rows} == {sha}
    chosen = bench.selected(pilot, sha)
    assert sorted({r["task"] for r in rows}) == sorted(chosen)
    for task in chosen:
        for condition in bench.CONDITIONS:
            group = [
                r for r in bench.counted(rows) if (r["task"], r["condition"]) == (task, condition)
            ]
            assert sorted(r["rep"] for r in group) == list(range(1, 11))
    summary = (BENCH / "results" / "summary.md").read_text(encoding="utf-8")
    assert summary.strip() == bench.summarize_rows(rows).strip()


def test_make_eval_repeat_prints_the_committed_table():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "eval-repeat:" in makefile
    assert "bench/repeat/run.py summarize bench/repeat/results/runs.jsonl" in makefile


def test_no_bench_run_writes_the_real_home(tmp_path):
    # The run's faildex commands get the run's home, never the caller's.
    env = bench.faildex_env(tmp_path / "h")
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path / "h")
    assert os.environ["HOME"] != env["HOME"]


def test_the_tasks_and_their_gates_are_python_3_10():
    import ast

    ast.parse((BENCH / "tasks.py").read_text(encoding="utf-8"), feature_version=(3, 10))
    for task in bench.TASKS:
        ast.parse(task["gate"]["text"], feature_version=(3, 10))
        assert task["gate"]["text"].startswith("# gate: ")
