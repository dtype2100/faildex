"""The numbers in the documents are the numbers `make eval` prints."""

import re
from pathlib import Path

import pytest

from faildex.evaluate import evaluate
from faildex.store import open_store

ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def results(public_copy):
    db = open_store(public_copy)
    try:
        return evaluate(db)[-1], evaluate(db, kinds=("text",))[-1]
    finally:
        db.close()


def _row(result) -> str:
    return (
        f"| {result.later_failures} | {result.recurring} ({result.recurrence:.1%}) "
        f"| {result.warnable} ({result.warnable_share:.1%}) |"
    )


def test_readme_table_matches_the_committed_store(results):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    both, text_only = results
    assert f"| All failure keys {_row(both)}" in readme
    assert f"| Failure text only {_row(text_only)}" in readme
    assert f"{both.recurrence:.0%} of the failures" in readme
    assert f"same {both.recurring} of {both.later_failures}" in readme


def test_evaluation_doc_matches_the_committed_store(results):
    doc = (ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8")
    both, _ = results
    assert f"| All | {both.earlier_sessions} / {both.later_sessions} {_row(both)}" in doc
    assert f"{len(both.later_keys)} distinct failure keys" in doc
    assert f"same {both.recurring} of {both.later_failures}" in doc


def test_relate_webassembly_reaches_the_same_numbers(results, tmp_path):
    """The browser demo recomputes the evaluation in another build of the engine."""
    import json
    import shutil
    import subprocess

    site = ROOT / "site"
    if not shutil.which("node") or not (site / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (site / "data.json").is_file():
        pytest.skip("run `make site` first")
    out = subprocess.run(
        ["node", str(site / "check.mjs")],
        capture_output=True,
        text=True,
        encoding="utf-8",  # node writes UTF-8, whatever the locale (Windows)
        check=True,
        timeout=120,
    )
    total = json.loads(out.stdout)["scores"][-1]
    both, _ = results
    assert (total["failures"], total["recurring"], total["warnable"]) == (
        both.later_failures,
        both.recurring,
        both.warnable,
    )


def test_the_browser_demo_says_what_the_hook_says_after_a_failure(public_copy):
    """For every command with a failure seen in two or more sessions of the public store
    (and a few without), the demo's notice is the hook's own, word for word, from a
    session that is not in the store: no 3% share, the same branches of the wording."""
    import json
    import shutil
    import subprocess
    from types import SimpleNamespace

    from faildex.hook import _post_warning
    from faildex.insight import failures

    site = ROOT / "site"
    if not shutil.which("node") or not (site / "vendor" / "relate_bg.wasm").is_file():
        pytest.skip("run `make site` first (needs Node)")
    if not (site / "data.json").is_file():
        pytest.skip("run `make site` first")
    db = open_store(public_copy)
    try:
        rows = db.execute(
            "MATCH (k:Command)<-[:RAN]-(f:Call)-[:FAILED_WITH]->(:ErrorSig), "
            "(f)<-[:HAS_CALL]-(s:Session) RETURN DISTINCT k.template AS t"
        )
        commands = sorted({r["t"] for r in rows}) + ["ls", "npm test"]
        expected = {}
        for command in commands:
            said = {}
            for sig, item in failures(db, command).items():
                record = SimpleNamespace(
                    command=command,
                    failure=(sig, item.kind),
                    compound=False,
                    session_id="demo",
                    session_key="claude-code:demo",
                )
                found = _post_warning(db, record, 2)
                if found:
                    said[sig] = found[1]
            expected[command] = said
    finally:
        db.close()
    out = subprocess.run(
        ["node", str(site / "check.mjs"), *commands],
        capture_output=True,
        text=True,
        encoding="utf-8",  # node writes UTF-8, whatever the locale (Windows)
        check=True,
        timeout=300,
    )
    shown = {
        command: {item["known_failure"]: item["notice"] for item in items}
        for command, items in json.loads(out.stdout)["notices"].items()
    }
    assert shown == expected
    assert sum(map(len, expected.values())) > 0
    for command in ("Get-ChildItem", "rg", "git status"):  # under 3% of runs, or not
        assert expected[command], command


def test_every_test_named_in_the_evaluation_doc_exists():
    import re

    doc = (ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8")
    named = re.findall(r"`(test_\w+\.py)::(test_\w+)`", doc)
    assert len(named) >= 12
    for file, function in named:
        assert f"def {function}(" in (ROOT / "tests" / file).read_text(encoding="utf-8"), (
            f"{file}::{function}"
        )


# The hook replay ("Would the hook have spoken?")


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(scope="module")
def replayed(public_copy):
    from faildex.evaluate import replay

    db = open_store(public_copy)
    try:
        return replay(db)[-1]
    finally:
        db.close()


def test_the_hook_replay_in_the_documents_matches_the_committed_store(replayed):
    from faildex.evaluate import STAGES

    r = replayed
    funnel = dict(zip(STAGES, r.funnel))
    doc = _flat((ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8"))
    for row in (
        f"| Later-period failures with a key | {funnel['failure']} |",
        f"| made by a shell call | {funnel['shell']} |",
        f"| on a line with a stored command | {funnel['named']} |",
        f"| whose key the earlier period held | {funnel['known']} |",
        f"| held for that same command | {funnel['command']} |",
        f"| in 2 or more sessions | {funnel['sessions']} |",
        f"(the earlier hook spoke) | {funnel['rate']} |",
        (
            f"before {r.warned} of the {r.shell_calls:,} later shell calls "
            f"({r.warned / r.shell_calls:.1%})"
        ),
        (
            f"{r.warned_ok} of those calls succeeded, {r.came_true} failed with the failure it "
            f"named, and {r.other} ended another way"
        ),
        f"{funnel['shell'] - funnel['named']} of the {funnel['shell']} shell failures",
    ):
        assert row in doc, row
    assert funnel["cap"] == funnel["rate"]  # the 2-warning cap loses nothing here
    spoke = [o for o in r.rules if o.warned]
    lines = (ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8").splitlines()
    table = [line for line in lines if line.startswith("| `") and " runs, " in line]
    assert len(table) == len(spoke)
    for o in spoke:
        earlier = f"| {o.rule.calls} of {o.rule.runs} runs, {o.rule.sessions} sessions |"
        [row] = [x for x in table if x.startswith(f"| `{o.rule.command}` |") and earlier in x]
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        named, warned, came_true = cells[1], cells[-2], cells[-1]
        assert came_true == str(o.came_true), row
        assert warned in (str(o.warned), f"(same {o.warned})"), row
        shown = named.split("`")[1].removesuffix(" ...").removesuffix("...")
        assert o.rule.sig.startswith(shown) and len(shown) >= 15, row
    readme = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    assert (
        f"before {r.warned} of the {r.shell_calls:,} later shell calls "
        f"({r.warned / r.shell_calls:.1%}), and {r.came_true} of those calls" in readme
    )
    assert f"{r.came_true} of the {funnel['failure']}." in readme
    ko = _flat((ROOT / "README.ko.md").read_text(encoding="utf-8"))
    assert f"셸 호출 {r.shell_calls:,}개 중 {r.warned}개({r.warned / r.shell_calls:.1%})" in ko
    assert f"실패 {funnel['failure']}개 중 {r.came_true}개" in ko


def test_the_replay_claims_about_cuts_and_recoveries_hold(replayed, monkeypatch, public_copy):
    from faildex import evaluate as ev
    from faildex.normalize import shell_sig

    r = replayed
    doc = _flat((ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8"))
    readme = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    ko = _flat((ROOT / "README.ko.md").read_text(encoding="utf-8"))
    # "Nine of the ten are in one session. Without that session the count is 1."
    assert (r.came_true, len(r.came_true_sessions), r.came_true_sessions[0]) == (10, 2, 9)
    assert "Nine of the ten are in one session. Without that session the count is 1." in doc
    assert "Nine of the ten are in one session" in readme and "10개 중 9개가 한 세션" in ko

    db = open_store(public_copy)
    try:
        counts, recurrence = {}, []
        for share in (0.5, 0.6, 0.7, 0.8, 0.9):
            monkeypatch.setattr(ev, "EARLIER_SHARE", share)
            counts[share] = ev.replay(db)[-1].came_true
            recurrence.append(ev.evaluate(db)[-1].recurrence)
        monkeypatch.setattr(ev, "EARLIER_SHARE", 0.7)
        quoted = ", ".join(str(counts[s]) for s in (0.5, 0.6, 0.8))
        assert f"the count is {quoted} or {counts[0.9]}." in doc
        assert 0.66 <= min(recurrence) and max(recurrence) < 0.71
        assert "stays between 66% and 71%" in doc
        low, high = min(counts.values()), max(counts.values())
        assert f"between {low} and {high}" in readme and f"{low}~{high}개" in ko

        # None of the 48 with a recovery on record was warned: 43 under 3%, 5 in one session.
        stages = dict(ev.replay(db)[-1].stages)
        warnable, untold = [], set()
        for name in [row["name"] for row in db.execute(ev._SOURCES)]:
            rows = db.execute(ev._SESSIONS, {"source": name})
            earlier, later, cut = ev.split([(row["id"], row["started"]) for row in rows])
            params = {"earlier": earlier, "cut": cut}
            known = {row["sig"] for row in db.execute(ev._EARLIER_KEYS, params)}
            recovered = {(row["sig"], row["command"]) for row in db.execute(ev._RECOVERED, params)}
            warnable += [
                row["call"]
                for row in db.execute(ev._LATER, {"later": later})
                if row["kind"] in ("text", "exit")
                and row["sig"] in known
                and not row["compound"]
                and (row["sig"], row["command"]) in recovered
            ]
            for found in ev.hook_rules(db, earlier, cut).values():
                untold |= {(x.sig, x.command) for x in found if (x.sig, x.command) not in recovered}
        where = [stages[call] for call in warnable]
        assert (len(where), where.count("sessions"), where.count("command")) == (48, 43, 5)
        assert "None of the 48 failures with a recovery on record would have been warned: 43" in doc
        assert "None of the 48 failures with a recovery on record would have been warned" in readme
        assert "복구 기록이 있는 48개 중 훅이 경고했을 것은 없습니다" in ko
        # The rules that came true had no recovery on record in the earlier period.
        assert all((o.rule.sig, o.rule.command) in untold for o in r.rules if o.came_true)
        # No zsh glob or `=` failure in the public logs.
        sigs = [row["sig"] for row in db.execute("MATCH (e:ErrorSig) RETURN e.sig AS sig")]
        assert not any(shell_sig(sig) for sig in sigs)
    finally:
        db.close()


# The controlled bench ("Controlled bench")


def test_the_bench_table_in_the_documents_is_the_committed_runs():
    import importlib.util
    import json

    spec = importlib.util.spec_from_file_location("bench_run", ROOT / "bench" / "run.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    runs = ROOT / "bench" / "results" / "runs.jsonl"
    rows = [json.loads(line) for line in runs.read_text(encoding="utf-8").splitlines()]
    table = bench.summarize_rows(rows)
    assert (ROOT / "bench" / "results" / "summary.md").read_text(encoding="utf-8").strip() == (
        table.strip()
    )
    doc = (ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8")
    assert table.split("\n\n")[0] in doc

    def runs_with(condition, tasks=None):
        return [
            r for r in rows if r["condition"] == condition and (not tasks or r["task"] in tasks)
        ]

    # Each task and condition at least 5 times; one model; the hook absent where it should be.
    cells = {(r["task"], r["condition"]) for r in rows}
    assert all(sum(1 for r in rows if (r["task"], r["condition"]) == c) >= 5 for c in cells)
    assert len({r["model"] for r in rows}) == 1
    assert sum(r["pre_tool_hooks"] for r in runs_with("off")) == 0
    flat = _flat(doc)
    off, on = (runs_with(c) for c in ("off", "on"))
    assert {r["condition"] for r in rows} == {"off", "on"}
    hit = [sum(r["target_hit"] for r in group) for group in (off, on)]
    assert f"{hit[0]} of {len(off)} runs hit the failure with the hook off" in flat
    assert f"and {hit[1]} of {len(on)} with it on" in flat
    readme = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    ko = _flat((ROOT / "README.ko.md").read_text(encoding="utf-8"))
    assert hit[0] == hit[1] and f"{hit[0]} of {len(off)} runs either way" in readme
    assert f"어느 쪽이든 {len(off)}회 중 {hit[0]}회" in ko
    inside = {"changes-inside", "diff-inside"}
    spoke = sum(r["spoke"] for r in runs_with("on", inside))
    assert f"In the two tasks inside a repository it spoke {spoke} times" in flat
    assert f"warned before {spoke} calls" in readme and f"호출 {spoke}번 앞에서" in ko
    assert all(r["success"] for r in rows) and f"Every task was done in all {len(rows)}" in flat
    # The failure never came back in a later call; outside a repository it came every time.
    assert not any(r["target_calls"] > 1 for r in rows)
    assert "did the failure come back in a later call" in flat
    outside = [r for r in rows if r["task"] in ("changes-outside", "diff-outside")]
    assert all(r["target_hit"] for r in outside)
    zsh = [r for r in rows if r["task"] in ("banner", "cleanup", "count-py")]
    assert not any(r["target_hit"] for r in zsh)
    assert f"globs on its own in all {len(zsh)} runs" in flat
    assert f"{len(rows)} runs, {sum(r['seconds'] for r in rows) / 60:.0f} minutes" in flat
    # The published records name no home directory, temporary folder or e-mail address.
    text = runs.read_text(encoding="utf-8")
    assert not any(mark in text for mark in ("/Users/", "/home/", "/tmp/", "/var/folders", "@"))


def test_the_repeat_bench_table_in_the_documents_is_the_committed_runs():
    import importlib.util
    import json
    import statistics

    spec = importlib.util.spec_from_file_location(
        "repeat_run", ROOT / "bench" / "repeat" / "run.py"
    )
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    runs = ROOT / "bench" / "repeat" / "results" / "runs.jsonl"
    rows = [json.loads(line) for line in runs.read_text(encoding="utf-8").splitlines()]
    table = bench.summarize_rows(rows)
    summary = ROOT / "bench" / "repeat" / "results" / "summary.md"
    assert summary.read_text(encoding="utf-8").strip() == table.strip()
    doc = (ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8")
    assert table.split("\n\n")[0] in doc
    flat = _flat(doc)
    counted = bench.counted(rows)
    off = [r for r in counted if r["condition"] == "off"]
    on = [r for r in counted if r["condition"] == "on"]
    escaped = [sum(r["escaped"] for r in group) for group in (off, on)]
    assert (
        f"With the hooks off, the mistake reached the report in {escaped[0]} of {len(off)} "
        f"runs; with them on, in {escaped[1]} of {len(on)}."
    ) in flat
    blocks = sum(r["blocks"] for r in on)
    assert all(r["blocks"] == 1 for r in on) and "the Stop hook blocked once" in flat
    assert all(r["events"] == ["gate_failed", "gate_caught"] for r in on)
    assert f"{blocks} blocked Stops in {len(on)} runs" in flat
    assert all(r["success"] for r in counted)
    assert f"The task was done in all {len(counted)} runs" in flat
    turns = [statistics.median(r["turns"] for r in group) for group in (on, off)]
    assert f"the median number of turns was {turns[0]:.0f} against {turns[1]:.0f}" in flat
    minutes = sum(r["seconds"] for r in rows) / 60
    assert f"{len(counted)} runs, {minutes:.0f} minutes of agent time" in flat
    assert not any(r["error"] or r["unsettled"] for r in rows)
    assert "No run ended in an error or was unsettled" in flat
    # The frozen tasks, the hooks absent where they should be, one model.
    assert {r["tasks_sha256"] for r in rows} == {bench.tasks_sha256()}
    assert {r["model"] for r in rows} == {"claude-haiku-5-5"}
    assert all(r["hooks"] == [] and r["hook_runs"] == 0 for r in off)
    text = runs.read_text(encoding="utf-8")
    assert not any(mark in text for mark in ("/Users/", "/home/", "/tmp/", "/var/folders", "@"))


def test_the_bench_quotes_the_hook_command(tmp_path):
    import importlib.util
    import shlex

    spec = importlib.util.spec_from_file_location("bench_run", ROOT / "bench" / "run.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    exe = str(tmp_path / "faildex copy" / ".venv" / "bin" / "faildex")
    store, log = tmp_path / "bench run" / "store", tmp_path / "bench run" / "hook.jsonl"
    config = bench.settings("on", {"on": exe}, store, log)
    [entry] = config["hooks"]["PreToolUse"][0]["hooks"]
    assert shlex.split(entry["command"]) == [exe, "hook", "--store", str(store), "--log", str(log)]
    assert bench.settings("off", {"on": exe}, store, log) == {}


# Words that would offer a warning before a command again (faildex removed it). The
# evaluation record (docs/evaluation.md, the README's evaluation sections, the hook
# verification notes) keeps its history and is left out; elsewhere a line that says it
# is about the earlier, removed hook may name it.
PRE_RUN_GUIDANCE = (
    "pre-run",
    "--event pre-shell",
    "shell hook",
    "session and shell",
    "before a command",
    "before each command",
    "warns before",
    "warning before",
    "셸 훅",
    "세션·셸",
    "실행 전 경고",
    "명령 전 경고",
    "명령마다 미리",
    "before running a shell command",
    "실행 전에는",
)
EARLIER_HOOK = (
    "earlier hook",
    "earlier version",
    "removed hook",
    "is gone",
    "no longer",
    "이전 훅",
    "이전 버전",
    "지금은 없",
    "없어졌",
)
RECORD_SECTIONS = {
    "README.md": ("## Evaluation", "## Across agents, on real logs"),
    "README.ko.md": ("## 평가", "## 여러 에이전트에 걸쳐, 실제 기록에서"),
}


def _without(text: str, headings: tuple[str, ...]) -> str:
    parts = re.split(r"(?m)^(?=## )", text)
    return "".join(p for p in parts if not p.startswith(headings))


def test_nothing_offers_a_warning_before_a_command(capsys):
    from faildex.cli import main
    from faildex.guide import EXAMPLES, commands
    from faildex.i18n import CATALOG

    texts = {
        name: _without((ROOT / name).read_text(encoding="utf-8"), heads)
        for name, heads in RECORD_SECTIONS.items()
    }
    for name in (
        "docs/agent-hooks.md",
        "install.sh",
        "install.ps1",
        "bench/README.md",
        "site/index.html",
        "site/i18n.js",
        "src/faildex/mcp_server.py",  # the instructions an MCP client shows the agent
    ):
        texts[name] = (ROOT / name).read_text(encoding="utf-8")
    texts["i18n"] = "\n".join(
        f"{key}: {value}" for catalog in CATALOG.values() for key, value in catalog.items()
    )
    texts["examples"] = "\n".join([*commands(), *(c for ex in EXAMPLES.values() for c in ex)])
    for lang in ("en", "ko"):
        for argv in (["help"], ["help", "hook"], ["help", "link"]):
            assert main(["--lang", lang, *argv]) == 0
            texts[f"faildex --lang {lang} {' '.join(argv)}"] = capsys.readouterr().out
    found = [
        (name, phrase, line.strip()[:120])
        for name, text in texts.items()
        for line in text.splitlines()
        if not any(mark in line.lower() for mark in EARLIER_HOOK)
        for phrase in PRE_RUN_GUIDANCE
        if phrase.lower() in line.lower()
    ]
    assert found == []


def test_readme_says_demo_copies_the_public_store_into_the_cache():
    """QA1 A19: demo copies the shipped store into the cache folder on its first run."""
    for name, words in (("README.md", "into your cache folder"), ("README.ko.md", "캐시 폴더")):
        text = (ROOT / name).read_text(encoding="utf-8")
        step = text.split("**2. ", 1)[1].split("**3. ", 1)[0]  # First install, step 2: demo
        assert "faildex demo" in step and words in step, name
        # Review E-3: it also builds the synthetic scenario's store, and shows it.
        assert "store-<id>" in step and "scenario-<id>" in step, name


@pytest.mark.parametrize(("lang", "words", "stale"), [
    ("en", "cache folder", "Nothing is written; shows rules"),
    ("ko", "캐시 폴더", "아무것도 쓰지 않습니다. faildex에 들어 있는"),
])
def test_help_step_2_says_demo_copies_the_public_store(capsys, lang, words, stale):
    """Review S6: `faildex help` said demo writes nothing, as README did before A19."""
    from faildex.cli import main

    assert main(["--lang", lang, "help"]) == 0
    out = " ".join(capsys.readouterr().out.split())  # the help wraps its lines
    assert words in out and stale not in out
    step = out.split("2. ", 1)[1].split(" 3. ", 1)[0]
    assert ("synthetic scenario" if lang == "en" else "합성 시나리오") in step
    assert "the example at the top" not in out and "맨 위의 예" not in out  # review E-7


def test_readme_says_when_the_template_wording_applies_and_how_to_update_old_rules():
    """Review 1 of PR #63 (P2-2, P2-5): the template fix replaces 'no recovery on record'
    only when the store's hints can be used (after a full ingest), and a rule written in the
    old wording changes only when its line is deleted and approved again."""
    for name, hints, redo in (
        ("README.md", "hints", "then approve it again"),
        ("README.ko.md", "힌트", "지운 뒤 다시 승인"),
    ):
        text = (ROOT / name).read_text(encoding="utf-8")
        anchor = "gets that fix as its Action" if name == "README.md" else "기록된 복구가 없고"
        start = text.index(anchor)
        part = " ".join(text[start : start + 900].split())
        assert hints in part and redo in part, name


def test_readme_limits_the_template_wording_to_failures_without_a_recovery():
    """Review 2 of PR #63 (Codex P2-4): the template fix is the Action only for a failure
    with no recovery on record and exactly one template fix; a recorded recovery stays the
    Action; without hints the wording is what it was."""
    for name, needles in (
        ("README.md", ("no recovery on record, for which", "exactly one", "recovery on record keeps")),
        ("README.ko.md", ("기록된 복구가 없고", "하나뿐인", "기록된 복구가 있는 실패는")),
    ):
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        for needle in needles:
            assert needle in text, (name, needle)



# --- review round 2 of PR #78: Undo, the demo's caches, the gate id ----------------------

def _undo(text: str, head: str) -> str:
    return text.split(head, 1)[1].split("\n### ", 1)[0]


@pytest.mark.parametrize(("name", "head"), [("README.md", "### Undo"), ("README.ko.md", "### 되돌리기")])
def test_readme_undo_covers_the_gates_and_the_caches(name, head):
    undo = _undo((ROOT / name).read_text(encoding="utf-8"), head)
    for shown in ("UserPromptSubmit", "gate-trust.json", "refs/faildex/", "~/.cache/faildex",
                  "XDG_CACHE_HOME"):
        assert shown in undo, (name, shown)


@pytest.mark.parametrize("lang", ["en", "ko"])
def test_help_undo_covers_what_the_readme_undo_does(lang):
    from faildex.i18n import t

    out = t("help.undo", lang)
    for shown in ("UserPromptSubmit", "gate-trust.json", "refs/faildex/", "~/.cache/faildex"):
        assert shown in out, (lang, shown)


def test_gate_adopt_takes_a_gate_id_not_an_instruction_id():
    from faildex.guide import commands as all_commands

    commands = all_commands()
    assert "faildex gate adopt GATE_ID" in commands
    assert not any(c.startswith("faildex gate adopt ID") for c in commands)
    for name in ("README.md", "README.ko.md"):
        assert "faildex gate adopt GATE_ID" in (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(("lang", "words"), [("en", "synthetic scenario"), ("ko", "합성 시나리오")])
def test_the_demo_summary_and_step_10_say_the_scenario_has_a_cache(capsys, lang, words):
    from faildex.i18n import t

    assert words in t("cmd.demo", lang)
    assert "cache" in t("help.gates.10.change", lang) or "캐시" in t("help.gates.10.change", lang)


def test_the_readmes_repeat_bench_sentence_is_the_committed_runs():
    """Review F-7: every number of the README's repeat-bench sentence, in both languages,
    is counted from the committed runs (and the pilot that chose the tasks)."""
    import importlib.util
    import json
    import statistics

    spec = importlib.util.spec_from_file_location(
        "repeat_run", ROOT / "bench" / "repeat" / "run.py"
    )
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    results = ROOT / "bench" / "repeat" / "results"

    def read(name):
        return [json.loads(line) for line in
                (results / name).read_text(encoding="utf-8").splitlines()]

    rows, pilot = read("runs.jsonl"), read("pilot.jsonl")
    counted = bench.counted(rows)
    off = [r for r in counted if r["condition"] == "off"]
    on = [r for r in counted if r["condition"] == "on"]
    candidates = len({r["task"] for r in pilot})
    kept = len(bench.selected(pilot, bench.tasks_sha256()))
    # Review G-1: how many passed the bar in the round the tasks were frozen in (the bar is
    # what selected() applies; it keeps the FROZEN with the most of those).
    frozen = [r for r in bench.counted(pilot)
              if r["tasks_sha256"] == bench.tasks_sha256() and r["condition"] == "off"]
    passed = sum(
        1 for task in {r["task"] for r in frozen}
        if len([r for r in frozen if r["task"] == task]) == bench.PILOT_REPS
        and sum(r["escaped"] for r in frozen if r["task"] == task) >= bench.ESCAPE_BAR
    )
    assert passed >= kept == bench.FROZEN
    assert {r["task"] for r in counted} == set(bench.selected(pilot, bench.tasks_sha256()))
    reps = {len([r for r in off if r["task"] == task]) for task in {r["task"] for r in off}}
    assert len(reps) == 1
    n = reps.pop()
    escaped = [sum(r["escaped"] for r in group) for group in (off, on)]
    assert all(r["blocks"] == 1 for r in on) and all(r["success"] for r in counted)
    seconds = [statistics.median(r["seconds"] for r in group) for group in (on, off)]
    words = {
        "candidates": candidates, "kept": kept, "passed": passed, "bar": bench.ESCAPE_BAR,
        "pilot": bench.PILOT_REPS, "n": n, "off": escaped[0], "on": escaped[1],
        "runs": len(off), "total": len(counted),
        "slow": f"{seconds[0]:.0f}", "fast": f"{seconds[1]:.0f}",
    }
    en = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    ko = _flat((ROOT / "README.ko.md").read_text(encoding="utf-8"))
    for sentence in (
        ("Out of {candidates} candidate tasks, {passed} had their mistake reach the report in at "
         "least {bar} of {pilot} runs without the hooks in the last selection round, and the "
         "{kept} with the most were kept"),
        ("run {n} times each with the gate hooks off and on, the mistake reached the report in "
         "{off} of {runs} runs off and {on} of {runs} on"),
        "The task was done in all {total} runs",
        "the Stop hook blocked once in every run, and the median run took {slow} s against {fast} s",
    ):
        assert sentence.format(**words) in en, sentence
    for sentence in (
        ("후보 작업 {candidates}개 중 마지막 선별 회차에서 훅 없이 {pilot}번에 {bar}번 이상 실수가 "
         "보고까지 간 {passed}개 가운데 가장 많이 간 {kept}개를 골라"),
        ("게이트 훅을 끄고 켜서 각각 {n}번 돌렸더니 실수가 보고까지 간 것은 끈 쪽 {runs}회 중 {off}회, "
         "켠 쪽 {runs}회 중 {on}회였습니다"),
        "작업은 {total}회 모두 끝났고",
        "Stop 훅이 매번 한 번 막았으며 중앙 시간은 {slow}초 대 {fast}초였습니다",
    ):
        assert sentence.format(**words) in ko, sentence
    for text in (en, ko):
        assert "docs/evaluation.md#repeat-bench" in text
    doc = _flat((ROOT / "docs" / "evaluation.md").read_text(encoding="utf-8"))
    assert "({slow} s against {fast} s over each condition's {runs} runs)".format(**words) in doc


def test_the_readmes_say_which_commands_read_your_own_store_first():
    """Review G-2: report, intent and findings try ~/.faildex/store before ./store
    (cli.main), and the READMEs say so for all three."""
    import inspect

    from faildex import cli

    assert '("report", "intent", "findings")' in inspect.getsource(cli)
    en = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    ko = _flat((ROOT / "README.ko.md").read_text(encoding="utf-8"))
    assert "`report`, `intent` and `findings` try `~/.faildex/store` before `./store`" in en
    assert "`report`, `intent`, `findings`는 `./store`보다 `~/.faildex/store`를 먼저 찾고" in ko


def test_the_readmes_mcp_row_lists_every_tool():
    """Review G-3: the overview's faildex mcp row names every tool the server offers."""
    import inspect

    from faildex import mcp_server

    tools = set(re.findall(r'@server\.tool\(\s*name="(\w+)"', inspect.getsource(mcp_server)))
    assert tools == {"preflight", "evidence", "recurring", "intent"}
    for name in ("README.md", "README.ko.md"):
        row = next(line for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
                   if line.startswith("| `faildex mcp` |"))
        assert set(re.findall(r"`(\w+)`", row)) - {"faildex"} >= tools, name
