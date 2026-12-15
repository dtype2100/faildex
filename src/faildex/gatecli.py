"""`faildex gate init|list|check|run|trust|adopt`: the project's deterministic gates from
the command line. See gate.py for the gate file and the trust record, adopt.py for adopting
a gate made from a finding, docs/gates.md for use. With --report, init, list, check and
trust work on the user's report gates instead (reportgate.py), in or out of a repository,
and replay runs those over past Claude Code sessions (gatereplay.py).

Exit codes: 0 when done (check: every gate gave the same result twice; run: every gate
passed; adopt: the gate may be adopted, or was), 1 on an error or a gate that did not pass
(run), was not identical (check), may not be adopted (adopt) or did not finish (replay),
2 on wrong options.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

from faildex import events as ev
from faildex import fingerprint as fp
from faildex import gate as gates
from faildex.i18n import t

ACTIONS = ("init", "list", "check", "run", "trust", "adopt", "replay")
REPORT_ACTIONS = ("init", "list", "check", "trust", "replay")
REPLAY_DAYS = 30
HOOK_TIMEOUTS = (("UserPromptSubmit", 30), ("Stop", 600))
STARTER_ID = "no-conflict-markers"
STARTER_SCRIPT = "gates/no_conflict_markers.py"
STARTER = '''"""A starter faildex gate: no merge conflict markers left in the project's files.

faildex runs it in the project's top folder with stdin closed; exit 0 passes, anything
else fails. It reads the files git lists (tracked, and untracked ones not ignored) and
changes nothing. Replace it with the checks your project needs, then trust the new
definition in a terminal: faildex gate trust
"""

import subprocess
import sys

MARKS = (b"<" * 7 + b" ", b">" * 7 + b" ")

listed = subprocess.run(
    ["git", "ls-files", "-z", "-co", "--exclude-standard"], capture_output=True, check=True
).stdout
found = []
for raw in sorted(name for name in listed.split(b"\\0") if name):
    try:
        with open(raw, "rb") as source:
            data = source.read(1 << 20)
    except OSError:
        continue
    if b"\\0" in data:
        continue  # binary
    for number, line in enumerate(data.splitlines(), start=1):
        if line.startswith(MARKS):
            found.append(f"{raw.decode('utf-8', 'replace')}:{number}: conflict marker")
if found:
    print("\\n".join(found[:50]))
    sys.exit(1)
'''


def add_parser(add) -> argparse.ArgumentParser:
    """The `gate` command's parser, made with cli.build_parser's `add`."""
    from faildex.cli import _path, _positive

    sub = add("gate")
    sub.add_argument(
        "action", choices=ACTIONS, metavar="{" + ",".join(ACTIONS) + "}", help=t("opt.gate.action")
    )
    sub.add_argument("ids", nargs="*", metavar="ID", help=t("opt.gate.ids"))
    sub.add_argument(
        "--hooks", choices=("print", "project", "local"), default=None, help=t("opt.gate.hooks")
    )
    sub.add_argument("--json", action="store_true", help=t("opt.gate.json"))
    sub.add_argument("--all", action="store_true", help=t("opt.gate.all"))
    sub.add_argument("--no-replay", action="store_true", help=t("opt.gate.no_replay"))
    sub.add_argument("--approve", action="store_true", help=t("opt.gate.approve"))
    sub.add_argument("--expect", metavar="AID", default=None, help=t("opt.gate.expect"))
    sub.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.gate.events")
    )
    sub.add_argument("--report", action="store_true", help=t("opt.gate.report"))
    sub.add_argument(
        "--message-file", type=_path, default=None, metavar="FILE", help=t("opt.gate.message_file")
    )
    sub.add_argument("--claude", type=_path, default=None, metavar="DIR", help=t("opt.gate.claude"))
    sub.add_argument("--days", type=_positive, default=None, metavar="N", help=t("opt.gate.days"))
    sub.set_defaults(run=run, gate_parser=sub)
    return sub


def _check_options(args) -> None:
    parser = args.gate_parser
    wrong = []
    if args.hooks is not None and args.action != "init":
        wrong.append("--hooks")
    if args.json and args.action not in ("list", "replay"):
        wrong.append("--json")
    if args.all and args.action != "run":
        wrong.append("--all")
    if args.ids and args.action in ("init", "list"):
        wrong.append("ID")
    if args.all and args.ids:
        wrong.append("--all ID")
    if args.events is not None and args.action not in ("trust", "adopt"):
        wrong.append("--events")
    for flag, given in (
        ("--no-replay", args.no_replay),
        ("--approve", args.approve),
        ("--expect", args.expect is not None),
    ):
        if given and args.action != "adopt":
            wrong.append(flag)
    if args.report and args.action not in REPORT_ACTIONS:
        wrong.append("--report")
    if args.report and args.hooks is not None and "--hooks" not in wrong:
        wrong.append("--hooks")
    report_events = args.report and args.events is not None and args.action != "trust"
    if report_events and "--events" not in wrong:
        wrong.append("--events")
    if args.message_file is not None and not (args.report and args.action == "check"):
        wrong.append("--message-file")
    for flag, value in (("--claude", args.claude), ("--days", args.days)):
        if value is not None and args.action != "replay":
            wrong.append(flag)
    if wrong:
        parser.error(t("gate.err.option", options=", ".join(wrong), action=args.action))
    if args.report and args.action == "check" and args.message_file is None:
        parser.error(t("gate.report.needs_file"))
    if args.action == "replay":
        from faildex.reviewcli import SCAN_MAX_DAYS

        if not args.report:
            parser.error(t("gate.replay.needs_report"))
        if args.days is not None and args.days > SCAN_MAX_DAYS:
            parser.error(t("corrections.err_days", most=SCAN_MAX_DAYS))
    if args.action == "adopt":
        if len(args.ids) != 1:
            parser.error(t("gate.adopt.one"))
        if args.approve != (args.expect is not None):
            parser.error(t("gate.adopt.needs"))


def run(args) -> int:
    _check_options(args)
    if args.report:
        return report(args)
    root = fp.toplevel(Path.cwd())
    if root is None:
        print(t("err.prefix", message=t("gate.err.no_repo", path=Path.cwd())))
        return 1
    if args.action == "init":
        return _init(root, args.hooks or "print")
    try:
        defined = gates.load(root)
    except FileNotFoundError:
        print(t("err.prefix", message=t("gate.err.no_file", file=gates.GATES_FILE, root=root)))
        return 1
    except (gates.GateFileError, OSError) as err:
        print(t("err.prefix", message=t("gate.err.invalid", file=gates.GATES_FILE, error=err)))
        return 1
    chosen = _chosen(defined, args.ids)
    if chosen is None:
        return 1
    try:
        if args.action == "list":
            return _list(root, defined, args.json)
        if args.action == "trust":
            return _trust(root, chosen, explicit=bool(args.ids), events=args.events)
    except fp.FingerprintError as err:  # git could not read the repository
        print(t("err.prefix", message=t("gate.err.fingerprint", reason=err.describe())))
        return 1
    if args.action == "check":
        return _check(root, chosen)
    if args.action == "run":
        if not args.ids and not args.all:
            chosen = _matching(root, defined)
            if chosen is None:
                return 1
            if not chosen:
                print(t("gate.run.none"))
                return 0
        return _run(root, chosen)
    if args.action == "adopt":
        return _adopt(root, chosen[0], args)
    return 1  # not reached: argparse allows only the actions above


def _chosen(defined: list, ids: list[str]) -> list | None:
    by_id = {gate.id: gate for gate in defined}
    missing = [gate_id for gate_id in ids if gate_id not in by_id]
    if missing:
        print(
            t(
                "err.prefix",
                message=t("gate.err.unknown", ids=", ".join(missing), file=gates.GATES_FILE),
            )
        )
        return None
    return [by_id[gate_id] for gate_id in dict.fromkeys(ids)] if ids else list(defined)


def _matching(root: Path, defined: list) -> list | None:
    """The gates whose `when` matches a path changed since HEAD (what Stop would pick
    for an instruction that started at HEAD)."""
    try:
        now = fp.fingerprint(root)
        paths = fp.changed_paths(root, {"head": now["head"], "dirty": {}}, now)
    except fp.FingerprintError as err:
        print(t("err.prefix", message=t("gate.err.fingerprint", reason=err.describe())))
        return None
    return [gate for gate in defined if gate.matches(paths)]


# init -------------------------------------------------------------------------------------


def _starter() -> dict:
    return {
        "version": 1,
        "gates": [
            {
                "id": STARTER_ID,
                "run": [gates.python_word(), STARTER_SCRIPT],
                "files": [STARTER_SCRIPT],
                "when": ["*"],
                "timeout": gates.DEFAULT_TIMEOUT,
            }
        ],
    }


def hook_command(where: str) -> str:
    """The hook command `gate init --hooks` writes: `faildex` by name for the shared
    project settings, this faildex's full path (quoted for a shell) for local settings."""
    if where != "local":
        return "faildex hook --agent claude"
    import shutil

    found = find_faildex(sys.argv[0], shutil.which("faildex")) or "faildex"
    if os.name == "nt":
        shown = f'"{found}"' if any(ch.isspace() or ch in "&|<>^()" for ch in found) else found
    else:
        import shlex

        shown = shlex.quote(found)
    return f"{shown} hook --agent claude"


def find_faildex(argv0: str, on_path: str | None) -> str | None:
    """The path of the faildex running now (`argv0`), else of the one on PATH (`on_path`),
    made absolute: `faildex`, or `faildex.exe` on Windows (any case). agent_hooks has its
    own for `faildex link`, which stays as it is."""
    for candidate in (argv0, on_path):
        if candidate:
            path = os.path.abspath(candidate)
            if os.path.basename(path).lower() in ("faildex", "faildex.exe") and os.path.isfile(
                path
            ):
                return path
    return None


def hooks_json(command: str) -> dict:
    return {
        "hooks": {
            event: [{"hooks": [{"type": "command", "command": command, "timeout": timeout}]}]
            for event, timeout in HOOK_TIMEOUTS
        }
    }


def merge_hooks(settings: dict, command: str) -> bool:
    """Add the gate hooks to Claude Code settings, keeping everything there; whether
    anything was added. TypeError when the settings are not shaped as Claude Code reads."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise TypeError("hooks is not an object")
    added = False
    for event, timeout in HOOK_TIMEOUTS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise TypeError(f"hooks.{event} is not a list")
        present = any(
            isinstance(group, dict)
            and isinstance(group.get("hooks"), list)
            and any(
                isinstance(hook, dict) and hook.get("command") == command for hook in group["hooks"]
            )
            for group in groups
        )
        if not present:
            groups.append({"hooks": [{"type": "command", "command": command, "timeout": timeout}]})
            added = True
    return added


def inside(root: Path, target: Path) -> Path | None:
    """Where writing `target` really lands, links followed (its own and its folders'),
    when that is inside the project `root`; None when it leaves it or cannot be told."""
    try:
        top = Path(root).resolve()
        real = Path(target).resolve()
        os.stat(target)  # a link loop on the way: resolve() lets it pass on Python 3.13
    except FileNotFoundError:
        pass  # not there yet: it will be made
    except (OSError, RuntimeError, ValueError):
        return None
    return real if real == top or top in real.parents else None


def _write(path: Path, text: str) -> None:
    """Write `text` to `path` whole (aside first, then renamed over it) with the usual
    permissions of a project file: the file's own when it is there, else `0o666 &
    ~umask`, as rulesfile.write gives them."""
    from faildex.rulesfile import write

    write(path, text.encode("utf-8"))


def _init(root: Path, hooks: str) -> int:
    """Write the starter gate and (with --hooks project|local) the hook settings. Every
    target is checked before anything is written: one whose real path (links followed)
    leaves the project stops it all, with nothing written."""
    gate_file = root / gates.GATES_FILE
    script = root / STARTER_SCRIPT
    settings_path = None
    if hooks != "print":
        name = "settings.json" if hooks == "project" else "settings.local.json"
        settings_path = root / ".claude" / name
    plan: dict[str, Path] = {}
    for key, target in (("gates", gate_file), ("script", script), ("settings", settings_path)):
        if target is None:
            continue
        real = inside(root, target)
        if real is None:
            print(t("err.prefix", message=t("gate.init.outside", path=target)))
            return 1
        plan[key] = real
    writes: list[tuple[Path, Path, str, str]] = []  # (target, where, text, what to say)
    if gate_file.exists():
        print(t("gate.init.kept", path=gate_file))
    else:
        if not script.exists():
            writes.append((script, plan["script"], STARTER, t("gate.init.wrote", path=script)))
        text = json.dumps(_starter(), indent=2) + "\n"
        said = t("gate.init.made", path=gate_file, id=STARTER_ID)
        writes.append((gate_file, plan["gates"], text, said))
    command = hook_command(hooks)
    hooks_said = None
    if settings_path is not None:
        try:
            real = plan["settings"]
            settings = json.loads(real.read_text(encoding="utf-8")) if real.exists() else {}
            if not isinstance(settings, dict):
                raise TypeError("not a JSON object")
            added = merge_hooks(settings, command)
        except (ValueError, TypeError, OSError) as err:
            print(t("err.prefix", message=t("gate.init.broken", path=settings_path, error=err)))
            return 1
        if added:
            text = json.dumps(settings, indent=2) + "\n"
            writes.append((settings_path, real, text, t("gate.init.hooks", path=settings_path)))
        else:
            hooks_said = t("gate.init.hooks_there", path=settings_path)
    for target, where, text, said in writes:
        if inside(root, target) != where:  # checked again: a folder may have moved since
            print(t("err.prefix", message=t("gate.init.outside", path=target)))
            return 1
        try:
            _write(where, text)
        except OSError as err:
            print(t("err.prefix", message=t("gate.init.failed", path=where, error=err)))
            return 1
        print(said)
    if hooks == "print":
        print()
        print(t("gate.init.print"))
        print(json.dumps(hooks_json(command), indent=2))
    elif hooks_said:
        print(hooks_said)
    print()
    print(t("gate.init.next"))
    return 0


# list -------------------------------------------------------------------------------------


def _state(record: dict, project: str, gate, root: Path) -> tuple[str, str]:
    """(trust state, trust hash now): trusted, untrusted, or changed (trusted before)."""
    digest = gates.trust_hash(gate, root)
    known = gates.trusted_hash(record, project, gate.id)
    if known == digest:
        return "trusted", digest
    return ("changed" if known else "untrusted"), digest


def _list(root: Path, defined: list, as_json: bool) -> int:
    project = fp.project_hash(root)
    record = gates.read_trust()
    rows = []
    for gate in defined:
        state, digest = _state(record, project, gate, root)
        rows.append(
            {
                **gate.spec(),
                "spec_sha256": gates.spec_hash(gate),
                "trust_sha256": digest,
                "trust": state,
            }
        )
    if as_json:
        print(json.dumps({"project": project, "gates": rows}, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print(t("gate.list.none", file=gates.GATES_FILE))
        return 0
    for row in rows:
        line = f"{row['id']}  {t('gate.trust.' + row['trust'])}"
        if row["origin"] == "finding":
            line += "  " + t("gate.list.finding", key=row["finding"])
        print(line)
        print("  " + t("gate.list.when", when=", ".join(row["when"])))
        print("  " + t("gate.list.run", run=" ".join(row["run"])))
    return 0


# check and run ----------------------------------------------------------------------------


def _fail_text(run) -> str:
    return t("gate.result.fail", sig=run.sig, code=run.exit_code)


def _check(root: Path, chosen: list) -> int:
    worst = 0
    for gate in chosen:
        try:
            result = gates.confirm(gate, root, twice=True)
        except fp.FingerprintError as err:
            print(t("err.prefix", message=t("gate.err.fingerprint", reason=err.describe())))
            return 1
        if result.verdict in ("pass", "fail"):
            detail = t("gate.result.pass") if result.verdict == "pass" else _fail_text(result.last)
            print(t("gate.check.identical", id=gate.id, result=detail))
        else:
            worst = 1
            print(_unsettled(gate.id, result))
    return worst


def _unsettled(gate_id: str, result) -> str:
    if result.verdict == "flaky":
        shown = [
            t("gate.result.pass") if run.outcome == "pass" else _fail_text(run)
            for run in result.runs
        ]
        return t("gate.check.flaky", id=gate_id, first=shown[0], second=shown[1])
    if result.verdict == "invalid":
        return t("gate.check.invalid", id=gate_id)
    return t("gate.check.error", id=gate_id, kind=result.kind)


def _run(root: Path, chosen: list) -> int:
    worst = 0
    for gate in chosen:
        try:
            result = gates.confirm(gate, root)
        except fp.FingerprintError as err:
            print(t("err.prefix", message=t("gate.err.fingerprint", reason=err.describe())))
            return 1
        if result.verdict == "pass":
            print(t("gate.run.pass", id=gate.id, seconds=f"{result.last.seconds:.1f}"))
            continue
        worst = 1
        if result.verdict == "fail":
            print(t("gate.run.fail", id=gate.id, result=_fail_text(result.last)))
        else:
            print(_unsettled(gate.id, result))
        output = gates.tail(result.last.output)
        if output.strip():
            print("  " + t("gate.run.output", lines=gates.TAIL_LINES))
            for line in output.splitlines():
                print(f"    {line}")
    return worst


# trust ------------------------------------------------------------------------------------


def trust(
    root: Path,
    gate,
    *,
    project: str | None = None,
    trust_file: Path | None = None,
    events: Path | None = None,
    replay: str | None = None,
    replayed: int = 0,
    missing: int = 0,
    adoption_id: str | None = None,
) -> str:
    """Trust `gate` as it is now, without the terminal check `faildex gate trust` makes:
    write the trust record and a `gate_trusted` event. For setting up a bench or a test
    session in a temporary home, and for `faildex gate adopt`, which passes what its
    replay found (`replay`: the ref replayed, `replayed`, `missing`, `adoption_id`).
    Returns the trust hash."""
    project = project or fp.project_hash(root)
    digest = gates.trust_hash(gate, root)
    entry = gates.write_trust(project, gate, digest, path=trust_file, replay=replay)
    ev.append(
        ev.event(
            "gate_trusted",
            ts=entry["at"],
            project=project,
            gate=gate.id,
            trust_sha256=digest,
            origin=gate.origin,
            finding=gate.finding,
            replay=replay,
            replayed=replayed,
            missing=missing,
            adoption_id=adoption_id,
        ),
        events,
    )
    return digest


def _trust(root: Path, chosen: list, *, explicit: bool, events: Path | None) -> int:
    if not sys.stdin.isatty():
        print(t("err.prefix", message=t("gate.trust.tty")))
        return 1
    refused = [gate for gate in chosen if gate.origin != "project"]
    for gate in refused:
        text = t("gate.trust.finding", id=gate.id)
        print(t("err.prefix", message=text) if explicit else text)
    if refused and explicit:
        return 1
    project = fp.project_hash(root)
    record = gates.read_trust()
    for gate in chosen:
        if gate.origin != "project":
            continue
        state, digest = _state(record, project, gate, root)
        if state == "trusted":
            print(t("gate.trust.already", id=gate.id))
            continue
        try:
            trust(root, gate, project=project, events=events)
        except OSError as err:
            print(t("err.prefix", message=err))
            return 1
        print(t("gate.trust.done", id=gate.id, hash=digest[:12], run=" ".join(gate.run)))
    return 0


# adopt ------------------------------------------------------------------------------------


def _result(confirmed) -> str:
    """A confirmed result in a few words: pass, fail with its signature, flaky, ..."""
    if confirmed is None:
        return "-"
    if confirmed.verdict == "pass":
        return t("gate.result.pass")
    if confirmed.verdict == "fail":
        return _fail_text(confirmed.last)
    if confirmed.verdict == "error":
        return t("gate.result.error", kind=confirmed.kind)
    return t(f"gate.result.{confirmed.verdict}")


def _state_result(state) -> str:
    if state.verdict == "pass":
        return t("gate.result.pass")
    if state.verdict == "fail":
        return t("gate.result.fail", sig=state.sig, code=state.exit_code)
    if state.verdict == "error":
        return t("gate.result.error", kind=state.kind)
    return t(f"gate.result.{state.verdict}")


# Refusals that come before any state is replayed: the states line is not shown.
_BEFORE_REPLAY = frozenset({"now", "budget", "changed_during", "incomplete", "files", "git"})


def _reason(gate, reason: str, values: dict) -> str:
    if reason == "now":
        return t("gate.adopt.why.now", result=_result(values["result"]))
    if reason == "clean":
        return t("gate.adopt.why.clean", result=_result(values["result"]))
    if reason == "unsettled":
        state = values["state"]
        return t("gate.adopt.why.unsettled", result=_state_result(state), commit=values["commit"])
    if reason == "no_state":
        return t("gate.adopt.why.no_state", missing=values["missing"], id=gate.id)
    return t(f"gate.adopt.why.{reason}", **values)


def _approve_line(args, aid: str) -> str:
    line = f"faildex gate adopt {args.ids[0]} --approve --expect {aid}"
    if args.no_replay:
        line += " --no-replay"
    if args.events is not None:
        import shlex

        shown = str(args.events)
        line += " --events " + (f'"{shown}"' if os.name == "nt" else shlex.quote(shown))
    return line


def _adopt(root: Path, gate, args) -> int:
    from faildex import adopt
    from faildex import review as rv
    from faildex.eventlog import default_path, pick_text, read_events
    from faildex.reviewcli import say  # words the console cannot show: replaced

    if gate.origin != "finding":
        say(t("err.prefix", message=t("gate.adopt.project", id=gate.id)))
        return 1
    if args.approve and not sys.stdin.isatty():
        say(t("err.prefix", message=t("gate.adopt.tty")))
        return 1
    project = fp.project_hash(root)
    if _state(gates.read_trust(), project, gate, root)[0] == "trusted":
        say(t("gate.adopt.already", id=gate.id))
        return 0
    found_events = read_events(args.events or default_path())
    texts = rv.shown_texts(found_events)
    text = pick_text(texts, None, gate.finding or "") or t("gate.adopt.no_text")
    try:
        result = adopt.check(gate, root, found_events, replay=not args.no_replay)
    except fp.FingerprintError as err:
        say(t("err.prefix", message=t("gate.err.fingerprint", reason=err.describe())))
        return 1
    say(t("gate.adopt.head", id=gate.id, key=gate.finding, text=text))
    say(t("gate.adopt.hash", hash=result.trust[:12]))
    say(t("gate.adopt.now", result=_result(result.now)))
    reason = result.refusal[0] if result.refusal else None
    if reason in _BEFORE_REPLAY:
        pass
    elif args.no_replay:
        say(t("gate.adopt.skipped"))
    else:
        say(t("gate.adopt.states", count=len(result.states), missing=result.missing))
        for state in result.states:
            say(t("gate.adopt.state", commit=state.commit[:12], result=_state_result(state)))
        if result.current is not None:
            say(t("gate.adopt.clean", result=_result(result.current)))
    if result.refusal is not None:
        reason, values = result.refusal
        say(t("err.prefix", message=t("gate.adopt.refused", reason=_reason(gate, reason, values))))
        return 1
    say(t(f"gate.adopt.{result.replay}"))
    say(t("gate.adopt.id", aid=result.adoption_id))
    if not args.approve:
        say()
        say(t("gate.adopt.approve"))
        say(f"  {_approve_line(args, result.adoption_id)}")
        return 0
    if result.adoption_id != args.expect:
        message = t("gate.adopt.expect", aid=result.adoption_id, expect=args.expect)
        say(t("err.prefix", message=message))
        return 1
    # What is recorded is the hash the check was made with, never one taken again: files
    # changed since then (by an agent working alongside) would be trusted unseen.
    if adopt.hash_now(root, gate.id) != result.trust:  # the gate file is read again
        say(t("err.prefix", message=t("gate.adopt.changed")))
        return 1
    digest = result.trust
    try:
        entry = gates.write_trust(project, gate, digest, replay=result.replay)
        ev.append(
            ev.event(
                "gate_trusted",
                ts=entry["at"],
                project=project,
                gate=gate.id,
                trust_sha256=digest,
                origin=gate.origin,
                finding=gate.finding,
                replay=result.replay,
                replayed=len(result.states),
                missing=result.missing,
                adoption_id=result.adoption_id,
            ),
            args.events,
        )
    except OSError as err:
        say(t("err.prefix", message=err))
        return 1
    say(t("gate.adopt.done", id=gate.id, replay=result.replay, hash=digest[:12],
            run=" ".join(gate.run)))
    return 0


# report gates -----------------------------------------------------------------------------


def report(args) -> int:
    """`gate init|list|check|trust|replay --report`: the report gates in
    ~/.faildex/report-gates.json. No git repository is needed."""
    from faildex import reportgate as rg

    home = Path.home()
    if args.action == "init":
        return _report_init(rg.gates_path(home))
    loaded = rg.load(home)
    if loaded.error is not None:
        print(t("err.prefix", message=t("gate.err.invalid", file=loaded.path, error=loaded.error)))
        return 1
    if not loaded.found:
        print(t("err.prefix", message=t("gate.report.no_file", path=loaded.path)))
        return 1
    by_id = {gate.id: gate for gate in loaded.gates}
    missing = [gate_id for gate_id in args.ids if gate_id not in by_id]
    if missing:
        message = t("gate.err.unknown", ids=", ".join(missing), file=loaded.path)
        print(t("err.prefix", message=message))
        return 1
    chosen = [by_id[gate_id] for gate_id in dict.fromkeys(args.ids)] if args.ids else loaded.gates
    if args.action == "list":
        return _report_list(loaded, args.json)
    if args.action == "trust":
        return _report_trust(home, chosen, args.events)
    if args.action == "replay":
        return _report_replay(home, loaded.path, chosen, args)
    return _report_check(chosen, args.message_file)


def _report_init(path: Path) -> int:
    from faildex import reportgate as rg

    if path.exists() or path.is_symlink():
        print(t("gate.init.kept", path=path))
        return 0
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, rg.dumps(rg.starter()))
    except OSError as err:
        print(t("err.prefix", message=t("gate.init.failed", path=path, error=err)))
        return 1
    print(t("gate.report.made", path=path, ids=", ".join(rg.STARTER_IDS)))
    print(t("gate.report.korean", status=rg.STATUS_SUMMARY, ko=rg.LANG_KO))
    print()
    print(t("gate.report.next"))
    return 0


def _report_list(loaded, as_json: bool) -> int:
    from faildex import eventlog
    from faildex import reportgate as rg

    counts = eventlog.would_block(eventlog.read_events(eventlog.default_path()))
    none = {"instructions": 0, "reasons": {}, "first": None, "last": None}
    if as_json:
        rows = []
        for gate in loaded.gates:
            row = {**gate.spec(), "spec_sha256": rg.spec_hash(gate), "trust": gate.trust}
            if gate.template is not None:
                row["effective"] = gate.effective()
            row["would_block"] = counts.get(gate.key, none)
            rows.append(row)
        print(json.dumps({"file": str(loaded.path), "gates": rows}, indent=2, ensure_ascii=False))
        return 0
    if not loaded.gates:
        print(t("gate.report.none", path=loaded.path))
        return 0
    for gate in loaded.gates:
        print(f"{gate.id}  {t('gate.trust.' + gate.trust)}")
        if gate.template is not None:
            print("  " + t("gate.report.template", template=gate.template))
            print("  " + t("gate.report.template_min", min=gate.min_chars))
        else:
            flags = f" ({', '.join(gate.flags)})" if gate.flags else ""
            print("  " + t("gate.report.pattern", pattern=gate.pattern, flags=flags))
            where = (
                t("gate.report.head", chars=gate.head_chars)
                if gate.scope == "head"
                else t("gate.report.all", chars=f"{rg.ALL_CHARS:,}")
            )
            print("  " + t("gate.report.must." + gate.must, where=where, min=gate.min_chars))
        print("  " + t("gate.report.message", message=gate.message))
        if gate.shadow:
            print("  " + t("gate.report.mode.shadow"))
        found = counts.get(gate.key)
        if found is not None:
            reasons = ", ".join(f"{code} {n}" for code, n in found["reasons"].items())
            print("  " + t("gate.report.would_block", count=found["instructions"],
                           reasons=reasons, first=found["first"], last=found["last"]))  # fmt: skip
        if gate.sessions == "human":
            env = ", ".join(gate.agent_env) or "-"
            print("  " + t("gate.report.sessions.human", env=env))
    return 0


def _checks(gate) -> str:
    """What a report gate checks, for the trust line: its pattern or its template."""
    return gate.pattern if gate.template is None else f"template {gate.template}"


def report_trust(home: Path, gates: list, *, events: Path | None = None) -> list:
    """Trust the report `gates` as they are now in `home`'s trust record, without the
    terminal check `faildex gate trust --report` makes, and append a `gate_trusted` event
    (gate `user:<id>`, project null) for each. Returns the entries written."""
    from faildex import reportgate as rg

    written = rg.write_trust(home, gates)
    for gate, entry in zip(gates, written):
        ev.append(
            ev.event(
                "gate_trusted",
                ts=entry["trusted_at"],
                project=None,
                gate=gate.key,
                trust_sha256=entry["spec_hash"],
                origin="user",
                finding=gate.finding,
                replay=None,
                replayed=0,
                missing=0,
                adoption_id=None,
            ),
            events,
        )
    return written


def _report_trust(home: Path, chosen: list, events: Path | None) -> int:
    from faildex import reportgate as rg

    if not sys.stdin.isatty():
        print(t("err.prefix", message=t("gate.report.tty")))
        return 1
    fresh = []
    for gate in chosen:
        if gate.trusted:
            print(t("gate.trust.already", id=gate.id))
        else:
            fresh.append(gate)
    if not fresh:
        return 0
    try:
        report_trust(home, fresh, events=events)
    except OSError as err:
        print(t("err.prefix", message=err))
        return 1
    for gate in fresh:
        digest = rg.spec_hash(gate)[:12]
        print(t("gate.report.trusted", id=gate.id, hash=digest, pattern=_checks(gate)))
    return 0


def _report_check(chosen: list, message_file: Path) -> int:
    from faildex import reportgate as rg

    try:
        answer = message_file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as err:
        print(t("err.prefix", message=t("gate.report.unreadable", path=message_file, error=err)))
        return 1
    by_id = {gate.id: gate for gate in chosen}
    worst = 0
    for result in rg.check(answer, chosen, include_untrusted=True):
        gate = by_id[result.id]
        if result.skipped and result.reason == rg.SHORT:
            line = t("gate.report.short", id=gate.id, min=gate.min_chars)
        elif result.skipped:
            line = t("gate.report.not_run", id=gate.id, reason=result.reason)
        elif result.passed:
            line = t("gate.report.pass", id=gate.id)
        else:
            worst = 1
            if result.code:
                line = t("gate.report.fail_code", id=gate.id, code=result.code, message=result.reason)
            else:
                line = t("gate.report.fail", id=gate.id, message=result.reason)
            if gate.shadow:
                line += " " + t("gate.report.shadow")
        if not gate.trusted:
            line += " " + t("gate.report.skipped", state=t("gate.trust." + gate.trust))
        print(line)
    return worst


def _report_replay(home: Path, path: Path, chosen: list, args) -> int:
    """`gate replay --report`: the gates over past Claude Code sessions (gatereplay.py)."""
    from faildex import gatereplay

    if not chosen:
        if args.json:
            print(json.dumps({"file": str(path), "gates": []}, indent=2))
        else:
            print(t("gate.report.none", path=path))
        return 0
    root = home / ".claude" / "projects" if args.claude is None else args.claude
    problem = None
    if not root.exists():
        problem = t("err.not_found", paths=root)
    elif not root.is_dir():
        problem = t("err.not_a_folder", path=root, flag="--claude", folder=root.parent)
    found = None
    if problem is None:
        found = gatereplay.replay(root, chosen, home, args.days or REPLAY_DAYS)
        if found is None:
            problem = t("gate.replay.empty", path=root)
    if problem is not None:
        print(t("err.prefix", message=problem))
        return 1
    if args.json:  # ASCII: a path any console can show
        print(json.dumps({"file": str(path), **found}, indent=2))
    else:
        print("\n".join(_replay_lines(found)))
    return 1 if any(gate["would_block"] is None for gate in found["gates"]) else 0


def _replay_lines(found: dict) -> list[str]:
    """The replay as text, from the dict --json prints."""
    from faildex.insight import tilde_path

    def line(key: str, **values) -> str:
        return t(f"gate.replay.{key}", **values)

    def rate(part: int, whole: int) -> str:
        return f"{part / whole:.0%}" if whole else "-"

    def up(number: float) -> str:
        return f"{math.ceil(number):,}"

    lines = [
        line("head", claude=tilde_path(found["claude"]), instructions=f"{found['instructions']:,}",
             first=found["first"][:10], last=found["last"][:10], answered=f"{found['answered']:,}")
    ]  # fmt: skip
    if found["unreadable"]:
        lines.append(line("unreadable", count=found["unreadable"], files=f"{found['files']:,}"))
    for gate in found["gates"]:
        lines += ["", f"{gate['id']}  {t('gate.trust.' + gate['trust'])}"]
        blocked = gate["would_block"]
        if blocked is None:
            lines.append("  " + line("gave_up", count=gate["gave_up"]))
            continue
        count, judged = blocked["instructions"], gate["judged"]
        reasons = ", ".join(f"{code} {n}" for code, n in blocked["reasons"].items()) or "-"
        lines.append("  " + line("would_block", count=f"{count:,}", judged=f"{judged:,}",
                                 rate=rate(count, judged), reasons=reasons))  # fmt: skip
        if not count:
            continue
        cost = gate["cost"]
        if cost["every"] is not None:
            shares = {name: f"{cost[name]:.2%}" for name in ("every", "kept")}
            lines.append("  " + line("cost", **shares))
        if cost["unpriced"]:
            lines.append("  " + line("unpriced", count=f"{cost['unpriced']:,}"))
        after = {}
        for name, group in (("failed", "after_failing"), ("other", "after_others")):
            number, of = gate["next"][group]["corrections"], gate["next"][group]["instructions"]
            after |= {
                name: f"{number:,}",
                f"{name}_all": f"{of:,}",
                f"{name}_rate": rate(number, of),
            }
        lines.append("  " + line("next", **after))
        if gate["needed"] is not None:
            needed = {name: up(number) for name, number in gate["needed"].items()}
            lines.append("  " + line("needed", share=f"{gate['corrections_cost']:.2%}", **needed))
    if any(gate.get("corrections") for gate in found["gates"]):
        lines += ["", line("foot")]
    return lines
