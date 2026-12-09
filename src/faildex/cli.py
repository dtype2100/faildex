"""faildex: find the failures coding agents keep repeating."""

import argparse
import base64
import time
from pathlib import Path

# When the current command began, as (time.monotonic(), time.time()), set by main: the
# Stop gate tells a Stop hook that overlapped another of the same conversation by it.
STARTED = (time.monotonic(), time.time())

from faildex import __version__
from faildex.i18n import t


def _build_store(args: argparse.Namespace) -> int:
    import relate

    from faildex.build import build_store, report
    from faildex.store import ForeignSwapMark, NotAStore

    where = _display_store_path(args.out)
    try:
        result = build_store(args.data, args.out)
    except NotAStore:
        print(t("err.prefix", message=t("err.build_not_a_store", where=where)))
        return 1
    except ForeignSwapMark as err:
        print(t("err.prefix", message=t("err.foreign_swap_mark", path=err.args[0])))
        return 1
    except FileNotFoundError as err:
        print(t("err.prefix", message=err))
        return 1
    except (OSError, relate.OperationalError) as err:
        reason = getattr(err, "strerror", None) or err
        print(t("err.prefix", message=t("err.build_failed", where=where, reason=reason)))
        return 1
    print(report(result, args.out))
    return 0


def _eval(args: argparse.Namespace) -> int:
    from faildex.evaluate import report
    from faildex.store import open_store

    try:
        db = open_store(args.store)
    except FileNotFoundError as err:
        print(t("err.prefix", message=err))
        return 1
    command = "faildex report"
    if getattr(args, "store_given", False):
        command += f" --store {_shell_path(args.store)}"
    print(report(db, command))
    db.close()
    return 0


def _open(args: argparse.Namespace):
    from faildex.store import open_store

    try:
        return open_store(args.store)
    except FileNotFoundError as err:
        print(t("err.prefix", message=err))
        return None


def _display_store_path(store: Path) -> str:
    from faildex.insight import tilde_path

    return tilde_path(store)


def _shell_path(store: Path) -> str:
    """A store path the reader can paste back into a shell, `~` kept unquoted."""
    import os
    import shlex

    if os.name == "nt":
        # cmd.exe expands neither `~` nor single quotes, so keep the path and use double quotes.
        raw = str(store)
        return f'"{raw}"' if any(ch.isspace() or ch in "&|<>^()" for ch in raw) else raw
    shown = _display_store_path(store)
    if shown.startswith("~/"):
        return "~/" + shlex.quote(shown[2:])
    return shlex.quote(shown)


def _store_overview(db, store_path: Path) -> tuple[str, bool, int, int]:
    """(human label for store, is_public, session count, failed call count)."""

    from faildex.store import PRIVATE_STORE, _cache_roots, _shipped_store

    sessions = next(iter(db.execute("MATCH (s:Session) RETURN count(s) AS n")))["n"]
    failed = next(iter(db.execute("MATCH (c:Call) WHERE c.ok = false RETURN count(c) AS n")))["n"]
    sources = next(iter(db.execute("MATCH (d:Source) RETURN count(d) AS n")))["n"]

    resolved = store_path.expanduser().resolve()
    private_resolved = PRIVATE_STORE.expanduser().resolve()
    if resolved == private_resolved:
        return t("rules.label.yours"), False, sessions, failed

    shipped = _shipped_store()
    cache_roots = [root.expanduser().resolve() for root in _cache_roots()]
    is_cached_public = resolved.parent in cache_roots and resolved.name.startswith("store-")
    is_public = bool(
        sources or is_cached_public or (shipped is not None and resolved == shipped.resolve())
    )
    if is_public:
        if is_cached_public:
            where = t("rules.label.builtin")
        elif store_path == Path("store"):
            where = "./store"
        else:
            where = _display_store_path(store_path)
        return t("rules.label.public", where=where), True, sessions, failed
    return t("rules.label.store", path=_display_store_path(store_path)), False, sessions, failed


def _demo_hint(store_path: Path) -> str:
    """What to run instead of reading the public demo store: your own store when there
    is one (and this is not it), else an ingest."""
    from faildex.store import PRIVATE_STORE

    private = PRIVATE_STORE.expanduser()
    if (private / "manifest.json").is_file() and store_path.expanduser().resolve() != (
        private.resolve()
    ):
        return t("rules.hint.yours")
    return t("rules.hint.ingest")


def _note_if_public(db, store_path: Path) -> None:
    """On stderr, so the answer on stdout stays as it is: this is the public demo store,
    not your own logs (`faildex rules` says the same at the top of its list)."""
    import sys

    if _store_overview(db, store_path)[1]:
        print(t("rules.demo_note", hint=_demo_hint(store_path)), file=sys.stderr)


def _demo_refusal(key: str, store_path: Path) -> str:
    """Why nothing is written from the public demo logs (`err.demo_approve`,
    `err.demo_auto`), with what to run for your own logs instead (`_demo_hint`)."""
    return t("err.prefix", message=t(key, hint=_demo_hint(store_path)))


def _reads_demo_logs(args: argparse.Namespace) -> bool:
    """Whether the store in use holds the public demo logs (`_store_overview`); False when
    it cannot be opened, so that the caller's own message stands."""
    from faildex.store import open_store

    try:
        db = open_store(args.store)
    except Exception:  # noqa: BLE001 - only decides which message to print
        return False
    try:
        return _store_overview(db, args.store)[1]
    finally:
        db.close()


def _check_rules_options(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Usage errors of `faildex rules` (exit code 2), before anything is read."""
    if args.slim and args.to is None:
        parser.error(t("err.slim_needs_to"))
    if args.slim and (args.auto or args.approved or args.approve is not None):
        parser.error(t("err.slim_alone"))
    if isinstance(args.evidence, str) and (
        args.slim or args.auto or args.approved or args.approve is not None
    ):
        parser.error(t("err.evidence_alone"))
    if isinstance(args.evidence, str) and args.to is None:
        args.to = Path("~/faildex-rules.md").expanduser()  # the record of the default file
    if args.approved and args.to is None:
        parser.error(t("err.approved_needs_to"))
    if args.approved and (args.auto or args.approve is not None):
        parser.error(t("err.approved_alone"))
    if args.auto and args.to is None:
        parser.error(t("err.auto_needs_to"))
    if args.auto and args.approve:
        parser.error(t("err.auto_numbers"))
    if not args.auto and args.approve == []:
        parser.error(t("err.approve_numbers"))
    if args.expect is not None and not (args.auto and args.approve is not None):
        parser.error(t("err.expect_needs_auto"))
    if args.to is None:
        args.to = Path("faildex-rules.md")


def _need_ingest(args: argparse.Namespace) -> str:
    """The message that asks for a full ingest of this store."""
    store_suffix = f" --store {_shell_path(args.store)}" if args.store_given else ""
    message = t("err.auto_need_ingest", command=f"faildex ingest{store_suffix}")
    return t("err.prefix", message=message)


def _auto_rules(args: argparse.Namespace) -> int:
    """`faildex rules --auto`: the rules faildex can write an exact Fix for, picked by
    `autorule.select` from the store and its hints; nothing is written."""
    import sys

    from faildex import hints, index
    from faildex.autorule import REASONS, select, store_rows
    from faildex.insight import safe_console_text

    store_suffix = f" --store {_shell_path(args.store)}" if args.store_given else ""
    # One generation: the fingerprint, then the hints made for it, then the store, then
    # the fingerprint again (`hints.usable`).
    fingerprint = index.fingerprint(args.store)
    found = hints.usable(args.store, fingerprint)
    if found is None:
        # The public demo logs have no hints, and an ingest cannot make them any.
        demo = _reads_demo_logs(args)
        print(_demo_refusal("err.demo_auto", args.store) if demo else _need_ingest(args))
        return 1
    db = _open(args)
    if db is None:
        return 1
    try:
        rows, latest = store_rows(db)
        label = _store_overview(db, args.store)[0]
    finally:
        db.close()
    if index.fingerprint(args.store) != fingerprint:
        print(_need_ingest(args))  # an ingest came in while reading
        return 1
    if args.approve is not None:
        return _auto_approve(args, rows, found, latest)
    from faildex.ruleviews import held_text, read_record

    target = Path(args.to).resolve()
    rules = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else ""
    picks = select(rows, found, held_text(rules, read_record(target)), latest)

    from faildex.autorule import MAX_PICKS, MIN_CONVERSATIONS, RECENT_DAYS
    from faildex.insight import shown_sig

    lines = []
    if picks.picked:
        lines.append(t("auto.head", label=label, count=len(picks.picked), id=picks.list_id))
    else:
        lines.append(t("auto.none", label=label))
    for number, unit in enumerate(picks.picked, start=1):
        counts = t("auto.counts", sessions=len(unit.conversations), calls=unit.calls)
        lines.append("")
        lines.append(f"{number}. `{unit.tool}` fails with `{shown_sig(unit.sig)}` — {counts}")
        lines.append(f"   {t('auto.fix')} {unit.fix()}")
    reasons = [
        t(
            f"auto.reason.{name}",
            count=picks.excluded[name],
            days=RECENT_DAYS,
            sessions=MIN_CONVERSATIONS,
            cap=MAX_PICKS,
        )
        for name in REASONS
        if picks.excluded[name]
    ]
    if picks.not_template:
        reasons.append(t("auto.not_template", count=picks.not_template))
    if not reasons:
        reasons.append(t("auto.nothing_left_out"))
    lines.append("")
    lines.append(t("auto.left_out", reasons=", ".join(reasons)))
    if picks.conflicts:
        shown = "; ".join(f"`{shown_sig(sig)}`" for sig in picks.conflicts)
        lines.append(t("auto.conflicts", sigs=shown))
    if picks.picked:
        command = (
            f"faildex rules --auto --approve --expect {picks.list_id}{store_suffix}"
            f" --to {_shell_path(args.to)}"
        )
        lines.append(t("auto.write", count=len(picks.picked), command=command))
    print(safe_console_text("\n".join(lines), sys.stdout))
    return 0


def _approve_numbers_problem(numbers: list[int], shown: int, total: int) -> str | None:
    """Why `--approve` numbers cannot be read in the list of `shown` proposals (the first
    `--top` of `total`), or None. Numbers are those of the list as `faildex rules` with the
    same `--top` prints it; one that is not there writes nothing at all, never a part."""
    if total == 0:
        return t("err.approve_nothing")
    seen: set[int] = set()
    for number in numbers:
        if number in seen:
            return t("err.approve_twice", number=number)
        seen.add(number)
        if number < 1 or number > total:
            return t("err.approve_none", number=number, total=total)
        if number > shown:
            return t("err.approve_top", number=number, shown=shown, total=total)
    return None


def _approve(args: argparse.Namespace, db, items: list, fingerprint: str | None) -> int:
    """`faildex rules --approve N...`: the chosen proposals, each as the exact template rule
    when the store's hints give its key exactly one unit (`autorule.unit_for`).

    `fingerprint` is the store's, read before the store was opened: hints and proposals
    must come from that one generation of the store, or nothing is written."""
    from faildex import hints, index
    from faildex.autorule import store_rows, units
    from faildex.insight import approve
    from faildex.rulesfile import Changed, ReadOnly
    from faildex.ruleviews import RecordFailed

    found = hints.usable(args.store, fingerprint)
    found_units = units(store_rows(db)[0], found) if found else None
    if index.fingerprint(args.store) != fingerprint:
        print(_need_ingest(args))  # an ingest came in while reading
        return 1
    try:
        added = approve(items, args.approve, args.to, found_units)
    except RecordFailed as err:
        print(_record_failed(args.to, err))
        return 1
    except Changed:
        print(t("err.prefix", message=t("err.rules_changed", path=args.to)))
        return 1
    except ReadOnly:
        print(t("err.prefix", message=t("err.rules_read_only", path=args.to)))
        return 1
    except (OSError, UnicodeDecodeError) as err:
        print(t("err.prefix", message=t("err.rules_unwritable", path=args.to, reason=err)))
        return 1
    if not added:
        print(t("rules.added_none", path=args.to))
        return 1
    print(t("rules.added", count=len(added), path=args.to))
    return 0


def _record_failed(rules: Path, err) -> str:
    """The message when the rules file got rule lines but the record did not."""
    from faildex import ruleviews

    record = _display_store_path(ruleviews.record_path(rules))
    message = t("err.record_unwritable", count=err.written, path=rules, record=record, reason=err.reason)
    return t("err.prefix", message=message)


def _auto_approve(args: argparse.Namespace, rows: dict, found: dict, latest) -> int:
    """`faildex rules --auto --approve [--expect ID]`: write the whole automatic list, as
    it is for the rules file when its write lock is held (`rulesfile.append`)."""
    from faildex import ruleviews
    from faildex.autorule import select
    from faildex.rulesfile import Changed, ReadOnly

    result = {}

    def entries_for(text: str) -> list:
        picks = select(rows, found, text, latest)
        result["id"] = picks.list_id
        if args.expect is not None and args.expect != picks.list_id:
            return []
        return [unit.entry() for unit in picks.picked]

    try:
        added = ruleviews.write(Path(args.to), entries_for)
    except ruleviews.RecordFailed as err:
        print(_record_failed(args.to, err))
        return 1
    except Changed:
        print(t("err.prefix", message=t("err.rules_changed", path=args.to)))
        return 1
    except ReadOnly:
        print(t("err.prefix", message=t("err.rules_read_only", path=args.to)))
        return 1
    except (OSError, UnicodeDecodeError) as err:
        print(t("err.prefix", message=t("err.rules_unwritable", path=args.to, reason=err)))
        return 1
    if args.expect is not None and args.expect != result["id"]:
        message = t("err.auto_expect", expect=args.expect, id=result["id"])
        print(t("err.prefix", message=message))
        return 1
    print(t("rules.added", count=len(added), path=args.to))
    return 0


def _approved_rules(args: argparse.Namespace) -> int:
    """`faildex rules --approved --to FILE`: each rule the file holds, with how many
    conversations hit its failure and when it last did, as far as the store knows."""
    import sys

    from faildex import hints, index
    from faildex.autorule import held_lines, held_stats, store_rows, unit_stats, units
    from faildex.insight import safe_console_text

    target = Path(args.to).resolve()
    where = _display_store_path(args.to)
    if target.is_dir():
        print(t("err.prefix", message=t("err.approved_folder", path=where)))
        return 1
    if not target.is_file():
        print(t("err.prefix", message=t("err.approved_missing", path=where)))
        return 1
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        text = "\x00"
    except OSError as err:
        print(t("err.prefix", message=t("err.rules_unreadable", path=where, reason=err.strerror or err)))
        return 1
    if "\x00" in text:
        print(t("err.prefix", message=t("err.approved_not_text", path=where)))
        return 1
    from faildex.ruleviews import held_text, read_record

    # With the rules recorded for other agents only, and each recorded rule's id.
    recorded = read_record(target)
    ids = {}
    for entry in recorded:
        for _, key, _ in held_lines(f"- {entry.sentence}\n")[0]:
            ids.setdefault(key.lower(), entry.id)
    found, unreadable = held_lines(held_text(text, recorded))
    lines = [t("approved.head", count=len(found), path=where)]
    if found:
        # The units as `--auto` makes them, of one generation of the store (`hints.usable`).
        fingerprint = index.fingerprint(args.store)
        usable = hints.usable(args.store, fingerprint)
        db = _open(args)
        if db is None:
            return 1
        try:
            stats = held_stats(db)
            grouped = units(store_rows(db)[0], usable) if usable is not None else None
        finally:
            db.close()
        if grouped is not None and index.fingerprint(args.store) != fingerprint:
            grouped = None  # an ingest came in while reading
        for number, (tool, key, fix) in enumerate(found, start=1):
            counted = unit_stats(grouped, key, fix) if grouped is not None else None
            sessions, last = counted or stats.get(key.lower(), (0, None))
            day = last.strftime("%Y-%m-%d") if last else "-"
            line = t("approved.line", number=number, key=key, tool=tool, sessions=sessions, last=day)
            if key.lower() in ids:
                line += t("approved.id", id=ids[key.lower()])
            lines.append(line)
        if grouped is None:
            store_suffix = f" --store {_shell_path(args.store)}" if args.store_given else ""
            lines.append(t("approved.no_hints", command=f"faildex ingest{store_suffix}"))
    if unreadable:
        lines.append(t("approved.unreadable", count=unreadable))
    print(safe_console_text("\n".join(lines), sys.stdout))
    return 0


def _slim_rules(args: argparse.Namespace) -> int:
    """`faildex rules --slim --to FILE`: the evidence of a rules file written before the
    record goes to the record, and the file keeps only Claude Code's rules (`ruleviews`)."""
    import sys

    from faildex import ruleviews
    from faildex.insight import safe_console_text
    from faildex.rulesfile import Changed, ReadOnly

    where = _display_store_path(args.to)
    # Which failures are a tool's alone, from the person's own store: never the public
    # demo logs unless named with --store. Without it, every rule reaches every agent.
    tools = None
    if args.store_given or not _reads_demo_logs(args):
        tools = ruleviews.tool_keys_of(args.store)
    try:
        done = ruleviews.slim(args.to, tools=tools)
    except FileNotFoundError:
        print(t("err.prefix", message=t("err.approved_missing", path=where)))
        return 1
    except Changed:
        print(t("err.prefix", message=t("err.rules_changed", path=args.to)))
        return 1
    except ReadOnly:
        print(t("err.prefix", message=t("err.rules_read_only", path=args.to)))
        return 1
    except (OSError, UnicodeDecodeError) as err:
        print(t("err.prefix", message=t("err.rules_unwritable", path=args.to, reason=err)))
        return 1
    kept = sum(entry.reaches(ruleviews.CLAUDE) for entry in done.entries)
    lines = [
        t("slim.size", path=where, before=done.before, after=done.after),
        t(
            "slim.record",
            count=len(done.added),
            total=len(done.entries),
            kept=kept,
            path=_display_store_path(ruleviews.record_path(args.to)),
        ),
    ]
    for entry in done.entries:
        lines.append(f"  {entry.id} · {', '.join(entry.agents)} · {entry.sentence[:72]}")
    for view in done.views:
        lines.append(t("slim.view", path=_display_store_path(view)))
    if tools is None and done.added:
        lines.append(t("slim.no_store", store=_display_store_path(args.store)))
    print(safe_console_text("\n".join(lines), sys.stdout))
    return 0


def _rule_evidence(args: argparse.Namespace) -> int:
    """`faildex rules --evidence ID`: one rule of the record, with its agents and evidence."""
    import sys

    from faildex import ruleviews
    from faildex.insight import safe_console_text

    wanted = args.evidence.strip().lower()
    found = [e for e in ruleviews.read_record(args.to) if e.id.startswith(wanted) and wanted]
    record = _display_store_path(ruleviews.record_path(args.to))
    if len(found) != 1:
        print(t("err.prefix", message=t("err.evidence_id", id=args.evidence, path=record)))
        return 1
    print(safe_console_text(found[0].block().rstrip("\n"), sys.stdout))
    return 0


def _rules(args: argparse.Namespace) -> int:
    import sys

    if args.slim:
        return _slim_rules(args)
    if isinstance(args.evidence, str):
        return _rule_evidence(args)
    if args.approved:
        return _approved_rules(args)
    if args.auto:
        return _auto_rules(args)

    from faildex.insight import (
        attach_templates,
        proposals,
        render,
        safe_console_text,
        template_generation,
        use_color,
    )

    # Before the store is opened: its fingerprint and the hints made for it (one generation).
    generation = template_generation(args.store)
    fingerprint = generation[0]
    db = _open(args)
    if db is None:
        return 1
    try:
        all_items = proposals(db, args.min_sessions)
        attach_templates(db, args.store, all_items, generation)
        items = all_items[: args.top]
        if args.approve:
            problem = _approve_numbers_problem(args.approve, len(items), len(all_items))
            if problem:
                print(t("err.prefix", message=problem))
                return 2
            # Rules from the public demo logs would reach your agents: only from a store
            # you named with --store.
            if not args.store_given and _store_overview(db, args.store)[1]:
                print(_demo_refusal("err.demo_approve", args.store))
                return 1
            return _approve(args, db, items, fingerprint)
        label, is_public, sessions, failed = _store_overview(db, args.store)
    finally:
        db.close()

    color = use_color(sys.stdout)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"

    def style(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    total = len(all_items)
    recurring = t("rules.summary.recurring", count=f"{total:,}") if total else ""
    summary = t(
        "rules.summary",
        label=label,
        sessions=f"{sessions:,}",
        failed=f"{failed:,}",
        recurring=recurring,
    )
    lines = [style(summary, "1")]
    if is_public:
        lines.append(style(t("rules.demo_note", hint=_demo_hint(args.store)), "33"))
    lines.append("")
    lines.append(
        render(
            items,
            show_evidence=args.evidence,
            color=color,
            encoding=encoding,
        )
    )
    if items:
        lines.append("")
        more = []
        if len(items) < total:
            more.append(t("rules.showing", shown=len(items), total=f"{total:,}", count=total))
        if not args.evidence and any(len(item.evidence) > 1 for item in items):
            more.append(t("rules.full_evidence"))
        if more:
            lines.append("; ".join(more))
    # On the public demo logs the note above points to your own logs: --approve writes
    # nothing from them unless the store was named with --store.
    if items and (not is_public or args.store_given):
        picks = "1 3" if len(items) >= 3 else " ".join(str(i) for i in range(1, len(items) + 1))
        extra = []
        if args.store_given:
            extra.append(f"--store {_shell_path(args.store)}")
        if args.min_sessions != 2:
            extra.append(f"--min-sessions {args.min_sessions}")
        suffix = f" {' '.join(extra)}" if extra else ""
        command = f"faildex rules --approve {picks}{suffix} --to ~/faildex-rules.md"
        lines.append(style(t("rules.write", command=command), "1"))
    print(safe_console_text("\n".join(lines), sys.stdout))
    return 0


def _link(args: argparse.Namespace) -> int:
    import shutil
    import sys

    from faildex.agent_hooks import find_faildex, hook_program
    from faildex.link import HOOK_AGENTS, check, link, render, unlink

    if args.check:
        program, _ = hook_program(sys.argv[0], shutil.which("faildex"))
        print(t("link.check.program", program=program))
        print(render(check(args.rules, program=program)))
        return 0
    if args.remove:
        program, _ = hook_program(sys.argv[0], shutil.which("faildex"))
        steps = unlink(args.rules, dry_run=args.dry_run, program=program)
        print(render(steps))
        return 0
    # Hooks start this faildex by its path: agents started without the shell's PATH find it.
    found = shutil.which("faildex")
    program, reason = hook_program(sys.argv[0], found)
    hooks_off = None  # as the last faildex link left them
    if args.no_hooks is not None:
        hooks_off = set(args.no_hooks) or set(HOOK_AGENTS)
    elif args.hooks:
        hooks_off = set()
    steps = link(
        args.rules,
        dry_run=args.dry_run,
        program=program,
        hooks_off=hooks_off,
        adopt=args.adopt,
        refresh_every=args.refresh_every,
        gates=False if args.no_gates else True if args.gates else None,
    )
    print(render(steps))
    if reason == "unsafe":
        print(t("link.hook_by_name", path=find_faildex(sys.argv[0], found)))
    if not args.dry_run:
        # `~` only for a path inside the home, never a sibling that starts the same
        print(t("link.rules_file", path=_display_store_path(args.rules.expanduser().resolve())))
    return 0


def _check_link_options(args: argparse.Namespace, parser) -> None:
    """`--check` only looks, and `--remove` only takes out: neither goes with options that
    change what link writes."""
    writing = [
        name
        for name, given in (
            ("--adopt", args.adopt),
            ("--refresh-every", args.refresh_every is not None),
            ("--no-hooks", args.no_hooks is not None),
            ("--hooks", args.hooks),
            ("--no-gates", args.no_gates),
            ("--gates", args.gates),
        )
        if given
    ]
    if args.check and (writing or args.remove or args.dry_run):
        parser.error(t("err.link_check_alone"))
    if args.remove and writing:
        parser.error(t("err.link_remove_with", options=", ".join(writing)))


def _check(args: argparse.Namespace) -> int:
    import sys

    from faildex.insight import (
        MIN_RATE,
        attach_templates,
        below_threshold,
        safe_console_text,
        template_generation,
        warnings_for_line,
    )

    generation = template_generation(args.store)  # before the store is opened
    db = _open(args)
    if db is None:
        return 1
    _, pairs = warnings_for_line(db, args.command_line, args.min_sessions)
    attach_templates(db, args.store, [item for _, item in pairs], generation)
    # Nothing to warn about is not the same as nothing on record: say which it is.
    below = [] if pairs else below_threshold(db, args.command_line)
    _note_if_public(db, args.store)
    db.close()
    from faildex.i18n import current

    # A shown key may end in "…": a console that cannot write it gets "..." (as elsewhere).
    for _, item in pairs[: args.top]:
        print(safe_console_text(item.rule(lang=current(), shown=True), sys.stdout))
    from faildex.normalize import command_templates

    # A compound line has a line for each command: each names its command.
    compound = len(command_templates(args.command_line)) > 1
    for found in below:
        text = t(
            "check.below",
            failures=found.failures,
            min_sessions=args.min_sessions,
            min_rate=f"{MIN_RATE * 100:g}",
            sessions=found.sessions,
            rate=found.shown_rate,
        )
        line = t("check.below.of", command=found.command, text=text) if compound else text
        print(safe_console_text(line, sys.stdout))
    return 0


def _hook(args: argparse.Namespace) -> int:
    """Whatever goes wrong, the hook answers as it does when it has nothing to say."""
    import sys

    from faildex.hook import (
        MAX_STDIN,
        POST_BATCH,
        POST_FAILURE,
        note_given,
        parse_payload,
        quiet,
        respond,
    )

    if args.write_index is not None:  # started in the background by a hook with no index
        from faildex.index import rebuild

        return rebuild(args.store or _hook_store(args), args.write_index or None)
    raw, payload, parsed, noticed = "", None, None, []
    try:
        from faildex.i18n import use

        use("en")  # an agent reads this, whatever language the person chose
        raw = _read_stdin(sys.stdin, MAX_STDIN)
        parsed = parse_payload(raw, args.agent) if args.event == "tool" else None
        name = parsed.get("hook_event_name") if parsed is not None else None
        if name in ("UserPromptSubmit", "Stop"):
            out = _gate_hook(args, parsed)
        else:
            if args.store is None:
                args.store = _hook_store(args)
            payload = parsed if name == POST_FAILURE else None  # a failure: counted, noted
            out = respond(
                raw,
                args.store,
                args.min_sessions,
                args.log,
                agent=args.agent,
                event=args.event,
                rules=args.encoded_rules or args.rules,
                rebuild=True,
                # A PostToolBatch is answered too (file-editing errors that come in no
                # PostToolUseFailure): each call it told about is noted, none counted.
                payload=parsed if name == POST_BATCH else payload,
                noticed=noticed,
            )
    except Exception:  # noqa: BLE001 - the hook must never break the session it watches
        out = quiet(args.agent, args.event)
    try:
        if out:
            print(out)
        sys.stdout.flush()  # the notice first; its event and counting come after
    except Exception:  # noqa: BLE001, S110 - a closed pipe is not worth a traceback
        pass
    if payload is not None:
        from faildex.events import EVENTS

        note_given(args.events or EVENTS, payload, out)  # never raises, waits at most 0.2 s
    if noticed and isinstance(parsed, dict):
        from faildex.events import EVENTS

        for call_id in noticed:  # a batch: one `notice` event for each call it told about
            note_given(args.events or EVENTS, {**parsed, "tool_use_id": call_id}, out)
    if args.refresh_every:
        try:
            target = _refresh_target(args) if payload is not None else None  # failures only
            if target is not None:
                from faildex.refresh import note

                note(target, args.refresh_every)
        except Exception:  # noqa: BLE001, S110 - the warning is out; a refresh problem stays quiet
            pass
    return 0


def _gate_hook(args: argparse.Namespace, payload: dict) -> str:
    """The Stop gate's answer to a UserPromptSubmit or Stop payload (gatehook.py)."""
    from faildex.gatehook import respond as gate_respond

    store = args.store
    if store is None and payload.get("hook_event_name") == "Stop":
        try:
            store = _hook_store(args)  # where the record of earlier instructions is
        except Exception:  # noqa: BLE001 - no record: the gate still runs
            store = None
    return gate_respond(payload, events=args.events, store=store, started=STARTED)


def _read_stdin(stream, limit: int) -> str:
    """The hook's payload: at most `limit` bytes read (one more tells it is longer, and then
    it is not answered), as UTF-8 whatever the console's code page is (Windows). Bytes
    that are not UTF-8 give nothing to answer."""
    binary = getattr(stream, "buffer", None)
    if binary is None:  # a text stream without bytes under it (tests)
        return stream.read(limit + 1)
    data = binary.read(limit + 1)
    if len(data) > limit:
        return "x" * (limit + 1)  # too long: stays silent, never parsed
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _hook_store(args: argparse.Namespace) -> Path:
    from faildex.store import hook_store

    return hook_store()


def _refresh_target(args: argparse.Namespace) -> Path | None:
    """The store a hook refresh may write: one named with --store or FAILDEX_STORE, else the
    private store that `faildex ingest` writes (the first refresh creates it). Never the
    `./store` of the current folder, such as a checkout's committed public store."""
    import os

    from faildex.store import PRIVATE_STORE

    if args.event == "session-start":
        return None
    if args.store_given or os.environ.get("FAILDEX_STORE"):
        return args.store
    if not Path(args.store).is_absolute():  # default_store() picked ./store
        return None
    return PRIVATE_STORE.expanduser()


def _mcp(args: argparse.Namespace) -> int:
    from faildex.i18n import use
    from faildex.mcp_server import serve

    use("en")  # an agent reads this, whatever language the person chose

    serve(args.store)
    return 0


# Where each agent keeps its logs by default, relative to the home folder.
DEFAULT_SOURCES = (
    ("claude", ".claude/projects"),
    ("codex_sessions", ".codex/sessions"),
    ("cursor", ".cursor/chats"),
    ("antigravity", ".gemini/antigravity-cli"),
    ("antigravity", ".gemini/antigravity"),
)


def _ingest(args: argparse.Namespace) -> int:
    """Private by construction: the store stays on this machine and keeps local pointers."""
    if getattr(args, "refreshing", False):
        from faildex.refresh import run_logged

        return run_logged(args.store, lambda: _ingest_logs(args))
    return _ingest_logs(args)


def _ingest_logs(args: argparse.Namespace) -> int:
    from faildex import hints, index
    from faildex.adapters import antigravity, claude_code, codex, codex_local, cursor
    from faildex.build import counts
    from faildex.schema import ingest
    from faildex.store import (
        ForeignSwapMark,
        NotAStore,
        RecoveryFailed,
        refuse_non_store,
        say_waiting,
        write_store,
    )

    where = _display_store_path(args.store)
    try:
        refuse_non_store(args.store)  # before reading every log, not after
    except NotAStore:
        print(t("err.prefix", message=t("err.not_a_store", where=where)))
        return 1
    except ForeignSwapMark as err:
        print(t("err.prefix", message=t("err.foreign_swap_mark", path=err.args[0])))
        return 1
    except OSError as err:  # a store folder this user cannot read
        reason = err.strerror or err
        print(t("err.prefix", message=t("err.store_unwritable", where=where, reason=reason)))
        return 1
    # No source given: every agent's default folder that exists on this machine. Such an
    # ingest reads every log there is, so it rebuilds the hints file from nothing.
    full = not (
        args.claude
        or args.codex
        or args.codex_sessions
        or args.cursor
        or args.antigravity
        or args.events
    )
    if full:
        from faildex.eventlog import default_path

        home = Path.home()
        found_any = False
        for attr, rel in DEFAULT_SOURCES:
            path = home / rel
            if path.is_dir():
                getattr(args, attr).append(path)
                print(t("ingest.found", path=path))
                found_any = True
        # The event log of the gate hook and `faildex review`: a default source too, so a
        # full ingest and the hook's background refresh read it. No file, nothing to read.
        if default_path().is_file():
            args.events.append(default_path())
            print(t("ingest.found", path=default_path()))
            found_any = True
        if not found_any:
            folders = ", ".join("~/" + rel for _, rel in DEFAULT_SOURCES)
            print(t("err.prefix", message=t("err.no_logs", folders=folders)))
            return 1
    missing = [
        str(p)
        for p in [
            *args.claude,
            *args.codex,
            *args.codex_sessions,
            *args.cursor,
            *args.antigravity,
            *args.events,
        ]
        if not p.exists()
    ]
    if missing:
        print(t("err.prefix", message=t("err.not_found", paths=", ".join(missing))))
        return 1
    # The folder options read every log under a folder; a file would be read as a folder
    # with nothing in it ("ingested 0 calls"). --codex alone takes a file.
    for path in args.codex:
        if path.is_dir():
            print(t("err.prefix", message=t("err.codex_folder", path=path)))
            return 1
    for path in args.events:
        if not path.is_file():
            print(t("err.prefix", message=t("err.events_not_file", path=path)))
            return 1
    for flag, attr in (
        ("--claude", "claude"),
        ("--codex-sessions", "codex_sessions"),
        ("--cursor", "cursor"),
        ("--antigravity", "antigravity"),
    ):
        for path in getattr(args, attr):
            if not path.is_dir():
                problem = t("err.not_a_folder", path=path, flag=flag, folder=path.parent)
                print(t("err.prefix", message=problem))
                return 1
    from faildex import eventlog, loop, projection

    found_hints: dict = {}
    prefixes = loop.prefixes(args.agent_prompt_prefix)
    # Transcripts are "read" by a full ingest even when there are none: it is the run whose
    # result the graph is defined by (contract section 10).
    transcripts: list | None = [] if (full or args.claude) else None
    records = []
    for root in args.claude:
        for found_records, transcript in claude_code.read_transcripts(root, found_hints, prefixes):
            records += found_records
            transcripts.append(transcript)
    events: list | None = None
    if args.events:
        events = eventlog.read_events(*args.events)
    records += [r for root in args.codex_sessions for r in codex_local.read_dir(root, found_hints)]
    records += [r for root in args.cursor for r in cursor.read_dir(root, found_hints)]
    records += [r for root in args.antigravity for r in antigravity.read_dir(root, found_hints)]
    records += list(codex.read_files(args.codex, found_hints)) if args.codex else []
    result: dict = {}

    def write(db) -> None:
        # Under the write lock, before the copy is swapped in: the store this ingest adds
        # to, and the hints made for it.
        before = Path(args.store).resolve()
        reread = {record.call_key for record in records}
        result["hints"] = hints.merge(
            hints.load(before), index.fingerprint(before), found_hints, reread, full
        )
        result["written"] = ingest(db, records, local_paths=True)
        result["intents"] = projection.write(
            db, records, transcripts, events, prefixes, local_paths=True
        )
        db.commit()
        db.flush()
        result["found"] = counts(db)
        result["index"] = index.build(db)

    def publish(out: Path) -> None:
        """Still under the write lock: the index of this very store, with its fingerprint."""
        try:
            index.write(index.beside(out), index.fingerprint(out), result["index"])
        except Exception as err:  # noqa: BLE001 - the store is written; the hook falls back
            print(t("err.prefix", message=t("err.no_index", reason=err)))
        try:
            found, complete = result["hints"]
            hints.write(hints.beside(out), index.fingerprint(out), complete, found)
        except Exception as err:  # noqa: BLE001 - an old hints file no longer matches the store
            print(t("err.prefix", message=t("err.no_hints", reason=err)))

    # Written on a copy and swapped in, then the hook's index: store first, index second,
    # both before the write lock is let go, so no other ingest can come in between.
    import relate

    try:
        swapped = write_store(
            args.store, write, after=publish, waiting=lambda: say_waiting(where)
        )
    except NotAStore:
        print(t("err.prefix", message=t("err.not_a_store", where=where)))
        return 1
    except ForeignSwapMark as err:
        print(t("err.prefix", message=t("err.foreign_swap_mark", path=err.args[0])))
        return 1
    except RecoveryFailed as err:
        print(t("err.prefix", message=t("err.recovery_failed", where=where, aside=err)))
        return 1
    except (OSError, relate.OperationalError) as err:
        # A read-only store or folder: one line, and the store as it was.
        reason = getattr(err, "strerror", None) or err
        print(t("err.prefix", message=t("err.store_unwritable", where=where, reason=reason)))
        return 1
    if not swapped:
        print(t("err.prefix", message=t("err.store_busy", where=where)))
        return 1
    written, found = result["written"], result["found"]
    print(t("ingest.done", count=f"{written:,}", where=where))
    print(
        t(
            "ingest.total",
            sessions=f"{found['Session']:,}",
            calls=f"{found['Call']:,}",
            failed=f"{found['failed calls']:,}",
            keys=f"{found['ErrorSig']:,}",
        )
    )
    if events is not None:
        made = result["intents"]
        print(
            t(
                "ingest.events",
                events=f"{len(events):,}",
                intents=f"{made['intents']:,}",
                gates=f"{made['gate_failures']:,}",
                findings=f"{made['findings']:,}",
            )
        )
    return 0


def _export_web(args: argparse.Namespace) -> int:
    """The browser demo is meant to be published, so it never picks your own logs unasked.

    Without `--store` it ignores FAILDEX_STORE too: only an explicit option exports a store
    that may hold your own logs.
    """
    from faildex.export import write
    from faildex.store import public_store

    chosen = getattr(args, "store", None) is None
    if chosen:
        if (Path("store") / "manifest.json").is_file():
            args.store = Path("store")
        else:
            args.store = public_store()
    db = _open(args)
    if db is None:
        return 1
    try:
        local = next(
            iter(
                db.execute(
                    "MATCH (s:Session) WHERE NOT (s)-[:FROM]->(:Source) RETURN count(s) AS n"
                )
            )
        )["n"]
        if local and chosen:
            message = t("err.export_own_logs", store=args.store, count=f"{local:,}")
            print(t("err.prefix", message=message))
            return 1
        try:
            size = write(db, args.out)
        except OSError as err:
            reason = err.strerror or err
            print(t("err.prefix", message=t("err.web_unwritable", out=args.out, reason=reason)))
            return 1
    finally:
        db.close()
    print(t("web.wrote", out=args.out, size=f"{size / 1e6:.2f}", store=args.store))
    if local:
        print(t("web.note_own", count=f"{local:,}"))
    return 0


def _check_scenario(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """`--scenario` reads the synthetic scenario's own store and events, nothing else."""
    if not args.scenario:
        return
    for option, value in (("--store", args.store), ("--events", getattr(args, "events", None))):
        if value is not None:
            parser.error(t("err.scenario_with", option=option))


def _check_report_options(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Usage errors of `faildex report` (exit code 2), before anything is read."""
    if (args.by_loop or args.all) and not args.repeats:
        parser.error(t("err.repeats_alone"))
    if args.scenario and not args.repeats:
        parser.error(t("err.scenario_report"))
    _check_scenario(args, parser)
    given = (args.split, args.key, args.hook_log)
    if args.repeats and any(value is not None for value in given):
        parser.error(t("err.repeat_options"))
    if args.events is not None and not args.repeats:
        parser.error(t("err.repeat_events"))


def _check_intent_options(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.action == "show" and not args.id:
        parser.error(t("err.intent_needs_id"))
    if args.action != "show" and args.id is not None:
        parser.error(t("err.intent_no_id"))
    if args.action != "show" and args.events is not None:
        parser.error(t("err.intent_events", action=args.action))
    if args.action != "recent" and args.claude is not None:
        parser.error(t("err.intent_claude", action=args.action))
    if args.action == "show" and args.top is not None:
        parser.error(t("err.intent_option", option="--top", action=args.action))
    if args.action == "recent" and args.store is not None:
        parser.error(t("err.intent_option", option="--store", action=args.action))
    if args.action == "recent" and args.scenario:
        parser.error(t("err.intent_option", option="--scenario", action=args.action))
    _check_scenario(args, parser)


def _say(text: str) -> None:
    """Print through the console's encoding: a glyph or a finding's text it cannot
    encode is replaced, never raised."""
    import sys

    from faildex.insight import safe_console_text

    print(safe_console_text(text, sys.stdout))


def _none_recorded(key: str = "intent.none_recorded") -> None:
    """No failed instruction in this store: say so, and where to see an example."""
    _say(t(key))
    _say(t("scenario.try"))


def _scenario_head(args: argparse.Namespace) -> None:
    """With `--scenario`, the first line says the output is the synthetic scenario's."""
    if getattr(args, "scenario", False):
        _say(t("scenario.head"))


def _repeats(args: argparse.Namespace) -> int:
    """`report --repeats [--by-loop] [--all]`: counts per failure key from the graph."""
    from faildex import intents

    if args.events is not None and not args.events.is_file():
        _say(t("err.prefix", message=t("err.not_found", paths=args.events)))
        return 1

    db = _open(args)
    if db is None:
        return 1
    try:
        _scenario_head(args)
        _note_if_public(db, args.store)
        recorded = intents.has_intents(db)
        if args.by_loop and not recorded:
            _none_recorded()
            return 0
        rows = intents.repeats(db)
        _say(intents.render_repeats(rows, args.all))
        if not args.scenario:
            from faildex.eventlog import default_path

            counts = intents.request_repeats(args.events or default_path())
            requests = intents.render_request_repeats(*counts)
            if requests:
                _say(requests)
        if not recorded and any(args.all or row["repeats"] for row in rows):
            # command repeats only: say why there is no more
            _none_recorded("repeats.no_intents")
        if args.by_loop:
            print()
            _say(intents.render_by_loop(intents.by_loop(db)))
    finally:
        db.close()
    return 0


def _intent(args: argparse.Namespace) -> int:
    """`faildex intent list|show ID|recent` (contract section 13)."""
    from faildex import eventlog, intents

    if args.action == "recent":
        folder = args.claude or intents.project_folder()
        path = intents.latest_log(folder)  # only a log that ran in this folder
        if path is None:
            _say(t("err.prefix", message=t("intent.no_log", path=_display_store_path(folder))))
            return 1
        _say(intents.render_recent(path, intents.recent(path, args.top or 5)))
        return 0
    if args.events is not None and not args.events.is_file():
        _say(t("err.prefix", message=t("err.not_found", paths=args.events)))
        return 1
    db = _open(args)
    if db is None:
        return 1
    try:
        _scenario_head(args)
        if args.action == "list":
            rows = intents.listing(db, args.top or 10)
            if rows:
                _say(intents.render_list(rows))
            else:
                _none_recorded()
            return 0
        found = intents.chain(db, args.id)
        if found is None:
            if not intents.has_intents(db):
                _none_recorded()
                return 0
            _say(t("err.prefix", message=t("intent.no_such", id=args.id)))
            return 1
    finally:
        db.close()
    has_findings = any(review["findings"] for review in found["reviews"])
    if args.scenario:
        from faildex import scenario

        args.events = scenario.events_path()
    texts = intents.finding_texts(args.events or eventlog.default_path()) if has_findings else {}
    stops = intents.stop_checks(args.events or eventlog.default_path(), args.id)
    _say(intents.render_show(found, texts, stops))
    return 0


def _report(args: argparse.Namespace) -> int:
    from faildex.report import render

    if args.repeats:
        return _repeats(args)
    if args.hook_log is not None and not args.hook_log.is_file():
        print(t("err.prefix", message=t("err.no_hook_log", path=args.hook_log)))
        return 1
    db = _open(args)
    if db is None:
        return 1
    _note_if_public(db, args.store)
    print(render(db, args.split, args.key, args.hook_log))
    db.close()
    return 0


# Three failed commands for the demo, each with the error text rg, git and npm print: one
# that earlier sessions in the public store got past, one they never did, and one no other
# session had.
DEMO_FAILURES = (
    (
        "rg 'fetch('",
        "Exit code 2\nrg: regex parse error:\n    (?:fetch()\n    ^\nerror: unclosed group",
    ),
    (
        "git status",
        "Exit code 128\nfatal: not a git repository (or any of the parent directories): .git",
    ),
    ("npm test", 'Exit code 1\nnpm error Missing script: "test"'),
)


def _demo(args: argparse.Namespace) -> int:
    """Rules, the notice after a failed command and the evaluation, on the public store
    that ships with faildex."""
    import sys

    from faildex.adapters.claude_code import failed_call
    from faildex.evaluate import report
    from faildex.hook import _post_warning
    from faildex.insight import proposals, render, safe_console_text, use_color
    from faildex.store import open_store, public_store

    color = use_color(sys.stdout)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    db = open_store(public_store())
    try:
        print(t("demo.rules"))
        print(
            safe_console_text(render(proposals(db)[:3], color=color, encoding=encoding), sys.stdout)
        )
        print(t("demo.check"))
        for command, error in DEMO_FAILURES:
            said = _post_warning(db, failed_call(command, error, "demo"), 2)
            print(f"$ {command}")
            for line in error.splitlines()[1:]:  # what the command printed after "Exit code"
                print(f"  {line}")
            print(safe_console_text(f"  {said[1]}", sys.stdout) if said else t("demo.no_notice"))
        print(t("demo.eval"))
        print(report(db, with_replay=False))
        print(t("demo.replay"))
    finally:
        db.close()
    print(t("demo.end"))
    _demo_scenario()
    return 0


def _demo_scenario() -> None:
    """The demo's last part, on the synthetic scenario's own store (never the public one):
    the text a Stop gate sends the agent back with, one failed instruction's chain and the
    repeats, each made by the function the hook or the command uses."""
    from faildex import scenario
    from faildex.store import open_store

    def indent(text: str) -> str:
        return "\n".join(f"  {line}" if line else "" for line in text.splitlines())

    db = open_store(scenario.store())
    try:
        parts = [
            t("demo.scenario", head=t("scenario.head")),
            t("demo.scenario.block"),
            indent(scenario.block_example(db)),
            t("demo.scenario.chain"),
            indent(scenario.chain_example(db)),
            t("demo.scenario.repeats"),
            indent(scenario.repeats_example(db)),
            t("demo.scenario.try"),
        ]
    finally:
        db.close()
    _say("\n".join(parts))


def _sources(args: argparse.Namespace) -> int:
    from faildex.build import SOURCES

    for source in SOURCES:
        print(source.name, source.repo, source.revision)
    return 0


def _path(value: str) -> Path:
    """A path option, `~` included: PowerShell 5.1 and cmd.exe pass `~` through unexpanded.

    Only `~` and `~/...` (`~\\...` on Windows) mean the home folder. A name such as `~old`
    stays a name, as before, instead of another user's home or an error.
    """
    import os

    seps = ("/", "\\") if os.name == "nt" else ("/",)
    if value == "~" or value.startswith(tuple("~" + sep for sep in seps)):
        return Path(value).expanduser()
    return Path(value)


def _positive(value: str) -> int:
    number = int(value) if value.lstrip("-").isdigit() else None
    if number is None or number < 1:
        raise argparse.ArgumentTypeError(t("err.whole_number", value=repr(value)))
    return number


def _day(value: str) -> str:
    """A YYYY-MM-DD day; the report compares it as text with the stored dates."""
    import re
    from datetime import date

    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(t("err.day", value=repr(value)))


def _help(args: argparse.Namespace) -> int:
    import sys

    from faildex.guide import command, overview
    from faildex.i18n import current
    from faildex.insight import safe_console_text

    names = list(args.commands)
    if args.topic is None:
        text = overview(names, current())
    elif args.topic in args.commands:
        text = command(args.topic, args.commands[args.topic])
    else:
        message = t("err.unknown_topic", topic=args.topic, commands=", ".join(names))
        print(t("err.prefix", message=message), file=sys.stderr)
        return 2
    print(safe_console_text(text, sys.stdout))
    return 0


def _lang(args: argparse.Namespace) -> int:
    import os

    from faildex.i18n import (
        ENV,
        LANGUAGES,
        config_path,
        config_problem,
        current,
        origin,
        resolve,
        save,
        use,
    )

    env = os.environ.get(ENV)
    env_value = env.strip().lower() if env else None
    if args.choice is None:
        where = origin()
        detail = (
            t("lang.origin.config", path=_display_store_path(config_path()))
            if where == "config"
            else t(f"lang.origin.{where}")
        )
        print(t("lang.now", language=current(), origin=detail))
        problem = config_problem()
        if problem and where == "default":
            shown = _display_store_path(config_path())
            print(t("lang.config_broken", path=shown, reason=problem))
        if env and env_value not in LANGUAGES:
            print(t("lang.env_ignored", value=env))
        return 0
    try:
        path = save(args.choice)
    except (OSError, ValueError) as err:
        reason = getattr(err, "strerror", None) or err
        shown = _display_store_path(config_path())
        print(t("err.prefix", message=t("err.config", path=shown, message=reason, choice=args.choice)))
        return 1
    # The saved language applies now unless --lang or FAILDEX_LANG still decides it.
    use(*resolve(args.lang_option))
    _fit_console()
    print(t("lang.saved", language=args.choice, path=_display_store_path(path)))
    if env_value in LANGUAGES and env_value != args.choice:
        print(t("lang.env_wins", value=env))
    elif env and env_value not in LANGUAGES:
        print(t("lang.env_ignored", value=env))
    return 0


def _lang_option(argv: list[str]) -> str | None:
    """The value of --lang, read before the parser exists so its help text is translated."""
    found = None
    for i, word in enumerate(argv):
        if word == "--":
            break
        if word == "--lang" and i + 1 < len(argv):
            found = argv[i + 1]
        elif word.startswith("--lang="):
            found = word.split("=", 1)[1]
    return found


# hook.MAX_STDIN, hook.POST_BATCH and hook.TOOL_ERROR, here so that the quiet batch check
# below needs no import of faildex.hook (a test keeps them equal).
HOOK_STDIN = 1_000_000
BATCH_EVENT = "PostToolBatch"
BATCH_ERROR = "<tool_use_error>"


def _quiet_batch() -> bool:
    """Whether stdin is a Claude Code PostToolBatch with no `<tool_use_error>` in any call's
    response: the hook has nothing to say to it, and that comes after every batch of tool
    calls, so it is told here, before the parser is built and the hook's modules load.
    Whatever was read is put back on stdin for the hook; any doubt means False."""
    import io
    import json
    import sys

    stream = sys.stdin
    binary = getattr(stream, "buffer", None)
    try:
        data = binary.read(HOOK_STDIN + 1) if binary is not None else stream.read(HOOK_STDIN + 1)
    except Exception:  # noqa: BLE001 - the hook reads it again and stays quiet as it would
        return False
    if binary is not None:
        sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")
    else:
        sys.stdin = io.StringIO(data)
    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        # Parsed only when it may be one: any other payload is parsed once, by the hook.
        if len(data) > HOOK_STDIN or BATCH_EVENT not in text or BATCH_ERROR in text:
            return False
        payload = json.loads(text)
        if not isinstance(payload, dict) or payload.get("hook_event_name") != BATCH_EVENT:
            return False
        calls = payload.get("tool_calls")
        if calls is None:
            return True
        return isinstance(calls, list) and not any(
            isinstance(call, dict)
            and isinstance(call.get("tool_response"), str)
            and BATCH_ERROR in call["tool_response"]
            for call in calls
        )
    except Exception:  # noqa: BLE001 - not JSON, not UTF-8: the hook decides
        return False


def _asks_help(argv: list[str]) -> bool:
    """Whether argparse will print help: `-h`, `--help` or a prefix of it it takes for it
    (`--hel`; no other option of `faildex hook`, or of the top parser, starts with `--h`;
    `link --hooks` and `report --hook-log` do, but this is asked of a hook line only).
    A short-option bundle such as `-hh` is not seen: the hook then waits on stdin as
    any hook does."""
    return any(
        word == "-h" or (word.startswith("--h") and "--help".startswith(word)) for word in argv
    )


def _on_terminal() -> bool:
    """Whether stdin is a terminal (or cannot tell): an agent's hook gets a pipe."""
    import sys

    try:
        return sys.stdin is None or sys.stdin.isatty()
    except Exception:  # noqa: BLE001 - a closed or odd stream: leave it to the hook
        return True


def _agent_word(argv: list[str]) -> str:
    """The `--agent` of a hook line as written (`claude` when not given)."""
    for i, word in enumerate(argv):
        if word == "--agent" and i + 1 < len(argv):
            return argv[i + 1]
        if word.startswith("--agent="):
            return word.split("=", 1)[1]
    return "claude"


def _command_word(argv: list[str]) -> str | None:
    """The command named on the line: the first word that is neither an option nor the
    value of `--lang`."""
    skip = False
    for word in argv:
        if skip:
            skip = False
        elif word == "--lang":
            skip = True
        elif not word.startswith("-"):
            return word
    return None


def _fit_console() -> None:
    """Korean on a console whose encoding cannot show it (cp1252, say): English, not a crash."""
    import sys

    from faildex.i18n import current, t, use

    if current() == "en":
        return
    broken = None
    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None) or "utf-8"
        try:
            "한글".encode(encoding)
        except (UnicodeEncodeError, LookupError):
            broken = broken or encoding
    if broken is None:
        return
    use("en", "console")
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")  # any other glyph it cannot show becomes "?"
            except (ValueError, OSError):
                pass
    print(t("note.console", encoding=broken), file=sys.stderr)


class _Formatter(argparse.RawDescriptionHelpFormatter):
    """argparse's formatter with the `usage:` prefix in the chosen language.

    Descriptions and the epilog keep their line breaks: the epilog is the install order.
    """

    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, t("argparse.usage") if prefix is None else prefix)


def _translate_messages() -> None:
    """argparse builds its error messages with its module's `_`: give it ours, which
    follows the chosen language (`i18n.argparse_gettext`)."""
    from faildex.i18n import argparse_gettext

    argparse._ = argparse_gettext


def _translate(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser._positionals.title = t("argparse.positional")
    parser._optionals.title = t("argparse.options")
    return parser


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    """The faildex parser in the current language, and each command's own parser."""
    from faildex.guide import brief
    from faildex.i18n import LANGUAGES

    _translate_messages()
    parser = _translate(
        argparse.ArgumentParser(
            prog="faildex",
            description=t("cli.description"),
            epilog=brief(),
            formatter_class=_Formatter,
            add_help=False,
        )
    )
    parser.add_argument("-h", "--help", action="help", help=t("opt.help"))
    parser.add_argument(
        "--version", action="version", version=f"faildex {__version__}", help=t("opt.version")
    )
    parser.add_argument("--lang", choices=LANGUAGES, default=None, help=t("opt.lang"))
    commands = parser.add_subparsers(dest="command")
    found: dict[str, argparse.ArgumentParser] = {}

    def add(name: str) -> argparse.ArgumentParser:
        sub = _translate(
            commands.add_parser(
                name,
                help=t(f"cmd.{name}"),
                formatter_class=_Formatter,
                add_help=False,
            )
        )
        sub.add_argument("-h", "--help", action="help", help=t("opt.help"))
        sub.add_argument("--lang", choices=LANGUAGES, default=argparse.SUPPRESS, help=t("opt.lang"))
        found[name] = sub
        return sub

    build = add("build-store")
    build.add_argument("--data", type=_path, default=Path(".tmp/data"), help=t("opt.build.data"))
    build.add_argument("--out", type=_path, default=Path("store"), help=t("opt.build.out"))
    build.set_defaults(run=_build_store)

    evaluate = add("eval")
    evaluate.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    evaluate.set_defaults(run=_eval)

    rules = add("rules")
    rules.add_argument("--approve", type=int, nargs="*", metavar="N", help=t("opt.rules.approve"))
    rules.add_argument("--auto", action="store_true", help=t("opt.rules.auto"))
    rules.add_argument("--approved", action="store_true", help=t("opt.rules.approved"))
    rules.add_argument("--expect", metavar="ID", help=t("opt.rules.expect"))
    rules.add_argument("--to", type=_path, default=None, help=t("opt.rules.to"))
    rules.add_argument(
        "--evidence",
        nargs="?",
        const=True,
        default=False,
        metavar="ID",
        help=t("opt.rules.evidence"),
    )
    rules.add_argument("--slim", action="store_true", help=t("opt.rules.slim"))
    rules.set_defaults(run=_rules)

    linker = add("link")
    linker.add_argument(
        "--rules", type=_path, default=Path("~/faildex-rules.md"), help=t("opt.link.rules")
    )
    linker.add_argument("--remove", action="store_true", help=t("opt.link.remove"))
    linker.add_argument("--dry-run", action="store_true", help=t("opt.link.dry_run"))
    hooks = linker.add_mutually_exclusive_group()
    hooks.add_argument(
        "--no-hooks",
        nargs="*",
        choices=("claude", "codex", "cursor"),
        metavar="AGENT",
        help=t("opt.link.no_hooks"),
    )
    hooks.add_argument("--hooks", action="store_true", help=t("opt.link.hooks"))
    gates = linker.add_mutually_exclusive_group()
    gates.add_argument("--no-gates", action="store_true", help=t("opt.link.no_gates"))
    gates.add_argument("--gates", action="store_true", help=t("opt.link.gates"))
    linker.add_argument("--adopt", action="store_true", help=t("opt.link.adopt"))
    linker.add_argument(
        "--refresh-every", type=_positive, default=None, metavar="N", help=t("opt.link.refresh")
    )
    linker.add_argument("--check", action="store_true", help=t("opt.link.check"))
    linker.set_defaults(run=_link)

    check = add("check")
    check.add_argument("command_line", help=t("opt.check.command_line"))
    check.set_defaults(run=_check)

    hook = add("hook")
    hook.add_argument(
        "--agent",
        choices=("claude", "codex", "cursor"),
        default="claude",
        help=t("opt.hook.agent"),
    )
    hook.add_argument(
        "--event",
        # pre-shell: what an earlier `faildex link` wrote for Codex and Cursor; still
        # accepted (and silent), since an argparse error would exit 2 and may block.
        choices=("session-start", "tool", "pre-shell"),
        default="tool",
        metavar="{session-start,tool}",
        help=t("opt.hook.event"),
    )
    hook.add_argument(
        "--rules", type=_path, default=Path("~/faildex-rules.md"), help=t("opt.hook.rules")
    )
    hook.add_argument(
        "--rules-encoded",
        dest="encoded_rules",
        help=argparse.SUPPRESS,
        type=lambda value: _path(base64.urlsafe_b64decode(value).decode("utf-8")),
    )
    hook.add_argument("--log", type=_path, default=None, help=t("opt.hook.log"))
    hook.add_argument("--write-index", metavar="TOKEN", default=None, help=argparse.SUPPRESS)
    hook.add_argument(
        "--refresh-every", type=_positive, default=None, metavar="N", help=t("opt.hook.refresh")
    )
    hook.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.hook.events")
    )
    hook.set_defaults(run=_hook)

    report = add("report")
    report.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    report.add_argument("--split", metavar="YYYY-MM-DD", type=_day, help=t("opt.report.split"))
    report.add_argument("--key", help=t("opt.report.key"))
    report.add_argument("--hook-log", type=_path, default=None, help=t("opt.report.hook_log"))
    report.add_argument("--repeats", action="store_true", help=t("opt.report.repeats"))
    report.add_argument("--by-loop", action="store_true", help=t("opt.report.by_loop"))
    report.add_argument("--all", action="store_true", help=t("opt.report.all"))
    report.add_argument("--scenario", action="store_true", help=t("opt.scenario"))
    report.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.report.events")
    )
    report.set_defaults(run=_report)

    intent = add("intent")
    intent.add_argument(
        "action", choices=("list", "show", "recent"), metavar="{list,show,recent}",
        help=t("opt.intent.action"),
    )
    intent.add_argument("id", nargs="?", metavar="ID", help=t("opt.intent.id"))
    intent.add_argument("--top", type=_positive, default=None, help=t("opt.intent.top"))
    intent.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    intent.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.intent.events")
    )
    intent.add_argument(
        "--claude", type=_path, default=None, metavar="DIR", help=t("opt.intent.claude")
    )
    intent.add_argument("--scenario", action="store_true", help=t("opt.scenario"))
    intent.set_defaults(run=_intent)

    mcp = add("mcp")
    mcp.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    mcp.set_defaults(run=_mcp)

    for sub, top in ((rules, 10), (check, 3), (hook, 2)):
        sub.add_argument("--store", type=_path, default=None, help=t("opt.store"))
        sub.add_argument("--min-sessions", type=_positive, default=2, help=t("opt.min_sessions"))
        # The hook gives one notice; --top is still accepted from older command lines.
        sub.add_argument(
            "--top",
            type=_positive,
            default=top,
            help=argparse.SUPPRESS if sub is hook else t("opt.top"),
        )

    ingest = add("ingest")
    for flag, metavar in (
        ("--claude", "DIR"),
        ("--codex", "FILE"),
        ("--codex-sessions", "DIR"),
        ("--cursor", "DIR"),
        ("--antigravity", "DIR"),
    ):
        ingest.add_argument(
            flag,
            type=_path,
            action="append",
            default=[],
            metavar=metavar,
            help=t(f"opt.ingest.{flag[2:].replace('-', '_')}"),
        )
    ingest.add_argument(
        "--events",
        type=_path,
        action="append",
        default=[],
        metavar="FILE",
        help=t("opt.ingest.events"),
    )
    ingest.add_argument(
        "--agent-prompt-prefix",
        action="append",
        default=[],
        metavar="TEXT",
        help=t("opt.ingest.agent_prompt_prefix"),
    )
    ingest.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    ingest.add_argument("--refreshing", action="store_true", help=argparse.SUPPRESS)
    ingest.set_defaults(run=_ingest)

    web = add("export-web")
    web.add_argument("--out", type=_path, default=Path("site/data.json"), help=t("opt.web.out"))
    web.add_argument("--store", type=_path, default=argparse.SUPPRESS, help=t("opt.web.store"))
    web.set_defaults(run=_export_web)

    from faildex.gatecli import add_parser as add_gate

    add_gate(add)

    from faildex.reviewcli import add_parsers as add_review

    add_review(add)

    add("demo").set_defaults(run=_demo)
    add("sources").set_defaults(run=_sources)

    guide = add("help")
    guide.add_argument("topic", nargs="?", metavar="COMMAND", help=t("opt.help.topic"))
    guide.set_defaults(run=_help, commands=found)

    language = add("lang")
    language.add_argument(
        "choice", nargs="?", choices=LANGUAGES, metavar="{en,ko}", help=t("opt.lang.choice")
    )
    language.set_defaults(run=_lang)
    return parser, found


class _HookArgumentError(Exception):
    pass


def _hook_arguments(argv: list[str], parser, hook) -> int:
    """`faildex hook` with arguments it cannot read answers as it does when it has nothing
    to say, exit 0 and one line on stderr: an agent may take exit 2, argparse's, as an
    order to block the command. `--help` still prints and exits as usual."""
    import sys

    from faildex.hook import quiet

    def error(message: str):
        raise _HookArgumentError(message)

    parser.error = hook.error = error
    try:
        args = parser.parse_args(argv)
    except _HookArgumentError as problem:

        def value(flag: str, default: str, allowed: tuple[str, ...]) -> str:
            for i, word in enumerate(argv):
                if word == flag and i + 1 < len(argv):
                    found = argv[i + 1]
                elif word.startswith(flag + "="):
                    found = word.split("=", 1)[1]
                else:
                    continue
                return found if found in allowed else default
            return default

        agent = value("--agent", "claude", ("claude", "codex", "cursor"))
        event = value("--event", "pre-shell", ("session-start", "pre-shell"))
        try:
            print(f"faildex hook: {problem}", file=sys.stderr)
            out = quiet(agent, event)
            if out:
                print(out)
        except Exception:  # noqa: BLE001, S110 - a closed pipe is not worth a traceback
            pass
        return 0
    args.lang_option = None
    args.store_given = args.store is not None
    return args.run(args)


def main(argv: list[str] | None = None) -> int:
    global STARTED
    STARTED = (time.monotonic(), time.time())
    import sys

    from faildex.i18n import resolve, use

    argv = sys.argv[1:] if argv is None else list(argv)
    if (
        _command_word(argv) == "hook"
        and _agent_word(argv) == "claude"
        and not _asks_help(argv)  # help is printed, stdin never read
        and not _on_terminal()  # a person typing: never wait for the end of stdin here
        and _quiet_batch()
    ):
        return 0  # a batch of tool calls with no error: nothing to say, nothing to count
    option = _lang_option(argv)
    if _command_word(argv) == "hook":
        # An agent reads the hook, in English; nothing is said to the console, and the
        # saved language is not even read, so nothing can reach stderr before the hook
        # is inside its own guard.
        use("en")
    else:
        use(*resolve(option))
        _fit_console()
    parser, commands = build_parser()
    if _command_word(argv) == "hook":
        return _hook_arguments(argv, parser, commands["hook"])
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    if args.command == "rules":
        _check_rules_options(args, commands["rules"])
    if args.command == "link":
        _check_link_options(args, commands["link"])
    if args.command == "report":
        _check_report_options(args, commands["report"])
    if args.command == "intent":
        _check_intent_options(args, commands["intent"])
    if args.command == "findings":
        _check_scenario(args, commands["findings"])
    from faildex.store import CacheUnwritable

    try:
        return _run_command(args, option)
    except CacheUnwritable as err:
        # The public demo store, or the scenario's, fits in no cache folder: one line.
        print(t("err.prefix", message=err))
        return 1


def _run_command(args: argparse.Namespace, option: str | None) -> int:
    """Pick the store a command reads when none is named, then run the command."""
    args.lang_option = option
    args.store_given = getattr(args, "store", None) is not None
    # `findings --scan-prompts` reads the agents' own logs, never a store: none is made
    # ready for it, and the options it refuses (`--scenario`) are refused before any is
    # built (review of PR #82 round 3, K3). So for `--days`, refused without it.
    scans = args.command == "findings" and (
        getattr(args, "scan_prompts", False) or getattr(args, "days", None) is not None
    )
    reads_store = not (args.command == "intent" and args.action == "recent") and not scans
    if getattr(args, "scenario", False) and not scans:
        from faildex import scenario

        args.store = scenario.store()  # the synthetic scenario's own store, in the cache
    if getattr(args, "store", "set") is None and args.command != "hook" and reads_store:
        import os

        from faildex.store import PRIVATE_STORE, default_store

        private = PRIVATE_STORE.expanduser()
        if args.command == "ingest":
            args.store = private
        elif (
            args.command in ("report", "intent", "findings")
            and not os.environ.get("FAILDEX_STORE")
            and (private / "manifest.json").is_file()
        ):
            args.store = private  # about your own logs, even inside a checkout
        else:
            args.store = default_store()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
