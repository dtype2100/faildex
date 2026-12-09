"""`faildex review add` and `faildex findings` from the command line (review.py does the
work). Exit codes: 0 done, 1 an error (no transcript, a key the log does not have, a store
that cannot be read), 2 wrong options or no finding (nothing is written then).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from faildex import eventlog
from faildex import review as rv
from faildex.i18n import t


def _shown(text: str) -> str:
    """`text` as this console can show it: a character its encoding cannot hold (a
    finding's words in Hangul on cp1252) is replaced, never raised."""
    import sys

    from faildex.insight import safe_console_text

    return safe_console_text(text, sys.stdout)


def _utf8_stdout() -> bool:
    """Whether stdout's encoding is UTF-8 (by its normalized name: utf-8, utf8, UTF_8)."""
    import codecs
    import sys

    try:
        return codecs.lookup(getattr(sys.stdout, "encoding", None) or "utf-8").name == "utf-8"
    except LookupError:
        return False


def say(text: str = "") -> None:
    """print, through _shown."""
    print(_shown(text))

def add_parsers(add) -> None:
    """The `review` and `findings` parsers, made with cli.build_parser's `add`."""
    from faildex.cli import _path

    sub = add("review")
    sub.add_argument("action", choices=("add",), metavar="{add}", help=t("opt.review.action"))
    who = sub.add_mutually_exclusive_group(required=True)
    who.add_argument("--agent", metavar="NAME", help=t("opt.review.agent"))
    who.add_argument("--human", action="store_true", help=t("opt.review.human"))
    sub.add_argument("--model", metavar="MODEL", default=None, help=t("opt.review.model"))
    sub.add_argument("--round", type=int, metavar="N", default=None, help=t("opt.review.round"))
    which = sub.add_mutually_exclusive_group(required=True)
    which.add_argument("--intent", metavar="ID", help=t("opt.review.intent"))
    which.add_argument("--previous", action="store_true", help=t("opt.review.previous"))
    which.add_argument("--current", action="store_true", help=t("opt.review.current"))
    sub.add_argument(
        "--finding",
        dest="items",
        action="append",
        type=lambda value: ("text", value),
        metavar="TEXT",
        help=t("opt.review.finding"),
    )
    sub.add_argument(
        "--same-as",
        dest="items",
        action="append",
        type=lambda value: ("key", value),
        metavar="KEY",
        help=t("opt.review.same_as"),
    )
    sub.add_argument(
        "--severity", choices=rv.SEVERITIES, default=None, help=t("opt.review.severity")
    )
    sub.add_argument("--source", metavar="FILE:LINE", default=None, help=t("opt.review.source"))
    sub.add_argument("--recorded-by", metavar="WHO", default=None, help=t("opt.review.recorded_by"))
    sub.add_argument("--no-snapshot", action="store_true", help=t("opt.review.no_snapshot"))
    sub.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.review.events")
    )
    sub.set_defaults(run=run_review, review_parser=sub)

    found = add("findings")
    found.add_argument("--json", action="store_true", help=t("opt.findings.json"))
    found.add_argument("--store", type=_path, default=None, help=t("opt.store"))
    found.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.findings.events")
    )
    found.add_argument("--scenario", action="store_true", help=t("opt.scenario"))
    found.add_argument("--scan-prompts", action="store_true", help=t("opt.findings.scan_prompts"))
    found.add_argument(
        "--days", type=int, default=None, metavar="N", help=t("opt.findings.days")
    )
    found.set_defaults(run=run_findings)

    again = add("repeat")
    again.add_argument(
        "action", choices=("confirm", "ignore"), metavar="{confirm,ignore}",
        help=t("opt.repeat.action"),
    )  # fmt: skip
    again.add_argument("key", metavar="KEY", help=t("opt.repeat.key"))
    again.add_argument("--finding", metavar="FKEY", default=None, help=t("opt.repeat.finding"))
    again.add_argument("--text", metavar="WORDS", default=None, help=t("opt.repeat.text"))
    again.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.repeat.events")
    )
    again.set_defaults(run=run_repeat)

    from faildex.cli import _positive

    fixes = add("corrections")
    fixes.add_argument("--days", type=_positive, default=SCAN_DAYS, metavar="N", help=t("opt.corrections.days"))
    fixes.add_argument(
        "--events", type=_path, default=None, metavar="FILE", help=t("opt.corrections.events")
    )
    fixes.add_argument("--patterns", action="store_true", help=t("opt.corrections.patterns"))
    fixes.set_defaults(run=run_corrections)


def _usage(message: str) -> int:
    say(t("err.prefix", message=message))
    return 2


def run_review(args: argparse.Namespace) -> int:
    parser = args.review_parser
    if not args.items:
        parser.error(t("review.err.none"))
    agent = args.agent is not None
    if agent and (args.model is None or args.round is None):
        return _usage(t("review.err.agent"))
    if not agent and (args.model is not None or args.round is not None):
        return _usage(t("review.err.human"))
    if agent and (args.round < 1 or not args.agent.strip()):
        return _usage(t("review.err.round"))
    if not rv.check_source(args.source):
        return _usage(t("review.err.source", value=args.source))
    if not rv.check_recorded_by(args.recorded_by):
        return _usage(t("review.err.recorded_by", value=args.recorded_by))
    severity = args.severity or ("P2" if agent else "correction")
    events = args.events or eventlog.default_path()
    cwd = Path.cwd()
    try:
        known = rv.known_keys(eventlog.read_events(events)) if any(
            kind == "key" for kind, _ in args.items
        ) else set()
        findings = rv.findings_of(args.items, severity, known)
        if args.intent is not None:
            chosen = rv.given(args.intent, cwd)
        else:
            chosen = rv.recent(cwd, 1 if args.previous else 0)
    except rv.ReviewError as err:
        reason = str(err)
        messages = {
            "empty": t("review.err.empty"),
            "long": t("review.err.long", limit=rv.MAX_TEXT),
            "bad_key": t("review.err.bad_key"),
            "bad_intent": t("review.err.bad_intent", value=args.intent),
            "no_transcript": t("review.err.no_transcript", folder=rv.transcript_folder(cwd)),
            "too_few": t("review.err.too_few"),
        }
        message = messages.get(reason) or t("review.err.unknown_key", key=reason, file=events)
        say(t("err.prefix", message=message))
        return 2 if err.usage else 1
    try:
        entry, state = rv.record(
            kind="agent" if agent else "human",
            reviewer=args.agent.strip() if agent else rv.HUMAN,
            chosen=chosen,
            findings=findings,
            cwd=cwd,
            model=args.model,
            round_=args.round,
            source=args.source,
            recorded_by=args.recorded_by,
            snapshot=not args.no_snapshot,
            events=args.events,
        )
    except rv.ReviewError:  # events_inside: nothing written
        say(t("err.prefix", message=t("review.err.events_inside", file=events)))
        return 1
    except OSError as err:
        say(t("err.prefix", message=err))
        return 1
    when = t("review.when.line") if chosen.ts else t("review.when.now")
    who = t("review.who.agent", name=entry["reviewer"], round=entry.get("round"))
    if not agent:
        who = t("review.who.human")
    say(t("review.done", who=who, intent=entry["intent"], ts=entry["intent_ts"], when=when))
    for item in findings:
        text = item.get("text") or t("review.same_as")
        say(f"  {item['key']}  {item['severity']}  {text}")
    if state["state_commit"]:
        say(t("review.state", commit=state["state_commit"][:12], refs=len(state["refs"])))
        if state["incomplete"]:
            say(t("review.incomplete"))
    else:
        say(t(f"review.no_state.{state['why']}"))
    return 0


def _store_rows(store: Path, events: Path, here: bool = True) -> list[dict] | None:
    """The findings rows; `here` checks gates against the project of the current folder
    (not for the synthetic scenario, whose project is made up)."""
    from faildex import fingerprint as fp
    from faildex.store import open_store

    try:
        db = open_store(store)
    except FileNotFoundError as err:
        say(t("err.prefix", message=err))
        return None
    try:
        root = fp.toplevel(Path.cwd()) if here else None
        return rv.collect(db, eventlog.read_events(events), root)
    finally:
        db.close()


SCAN_DAYS = 30
SCAN_MAX_DAYS = 3650  # ten years; a larger number overflows the date arithmetic


def run_scan(args: argparse.Namespace) -> int:
    """`faildex findings --scan-prompts`: fill the repeat index from Claude Code's logs
    and list the requests sent in two or more instructions. Their words are shown here
    only; the index gets keys."""
    from faildex import repeat
    from faildex.insight import tilde_path

    others = [name for name, given in (("--scenario", args.scenario), ("--json", args.json),
              ("--store", getattr(args, "store_given", False))) if given]  # fmt: skip
    if others:  # it would leave them out without a word (PR #82 round 2, H8)
        return _usage(t("findings.scan.err_with", options=", ".join(others)))
    days = SCAN_DAYS if args.days is None else args.days
    if not 1 <= days <= SCAN_MAX_DAYS:
        return _usage(t("findings.scan.err_days", most=SCAN_MAX_DAYS))
    args.days = days
    claude = Path.home() / ".claude" / "projects"
    try:
        written, found = repeat.scan(claude, days, events=args.events)
    except OSError as err:
        say(t("err.prefix", message=err))
        return 1
    say(t("findings.scan.head", written=written, days=args.days, index=tilde_path(repeat.index_path())))
    if not found:
        say(t("findings.scan.none"))
        return 0
    for row in found:
        say(t("findings.scan.row", key=row.key, instructions=row.instructions, sessions=row.sessions))
        say(f"  {row.text}")
    say(t("findings.scan.hint"))
    return 0


def run_repeat(args: argparse.Namespace) -> int:
    """`faildex repeat confirm KEY --text WORDS [--finding FKEY]` and `faildex repeat
    ignore KEY [--text WORDS]`: what the agent runs after asking the user about a request
    they keep sending."""
    from faildex import repeat

    try:
        if args.action == "ignore":
            if args.finding is not None:
                return _usage(t("repeat.err.finding_with_ignore"))
            added = repeat.ignore(args.key, args.text, events=args.events)
            say(t("repeat.ignored" if added else "repeat.ignored_already", key=args.key))
            return 0
        if args.text is None:
            return _usage(t("repeat.err.no_text"))
        done = repeat.confirm(args.key, args.text, args.finding, events=args.events)
    except repeat.RepeatError as err:
        reason = str(err)
        say(t("err.prefix", message=t(f"repeat.err.{reason}", key=args.key, value=args.finding)))
        return 2 if reason in ("bad_key", "bad_finding") else 1
    except OSError as err:
        say(t("err.prefix", message=err))
        return 1
    say(
        t(
            "repeat.confirmed",
            key=args.key,
            finding=done.finding,
            written=done.written,
            already=done.already,
        )
    )
    if done.waiting:
        say(t("repeat.waiting", count=done.waiting))
    return 0


def run_findings(args: argparse.Namespace) -> int:
    if args.scan_prompts:
        return run_scan(args)
    if args.days is not None:
        return _usage(t("findings.scan.err_days_alone"))
    events = args.events or eventlog.default_path()
    if args.scenario:
        from faildex import scenario

        events = scenario.events_path()
    rows = _store_rows(args.store, events, here=not args.scenario)
    if rows is None:
        return 1
    if args.json:
        out: dict = {"findings": rows}
        if args.scenario:  # what reads only the JSON must still tell it is invented
            out = {"synthetic_scenario": True, "note": t("scenario.head", "en"), **out}
        # Words as they are only on UTF-8: elsewhere a character can encode and still come
        # back as another (¥ is the backslash byte in Shift_JIS, 〜 becomes ～ in CP932),
        # so every non-ASCII one is a \u escape, valid in any encoding and the same value.
        print(json.dumps(out, ensure_ascii=not _utf8_stdout(), indent=2))
        return 0
    if args.scenario:
        say(t("scenario.head"))
    if not rows:
        say(t("findings.none"))
        say(t("scenario.try_findings"))
        return 0
    for row in rows:
        marks = []
        if row["gap"]:
            marks.append(t("findings.mark.gap"))
        if row["candidate"]:
            marks.append(t("findings.mark.candidate"))
        head = f"{row['key']}  {row['severity'] or '-'}"
        if marks:
            head += "  [" + ", ".join(marks) + "]"
        say(head)
        say("  " + (row["text"] or t("findings.no_text")))
        say(
            "  "
            + t(
                "findings.counts",
                people=row["human_instructions"],
                agents=row["agent_reviews"],
                first=row["first_seen"] or "-",
                last=row["last_seen"] or "-",
            )
        )
        gate = row["gate"]
        if gate["state"] == "adopted":
            shown = t(
                "findings.gate.adopted",
                ids=", ".join(gate["gates"]),
                replay=gate["replay"] or "-",
                at=gate["adopted_at"],
            )
            if not gate.get("checked", True):
                shown += " " + t("findings.gate.unchecked")
        elif gate["state"] == "changed":
            shown = t(
                "findings.gate.changed",
                ids=", ".join(gate["gates"]),
                again=" / ".join(f"faildex gate adopt {g}" for g in gate["gates"]),
            )
        elif gate["state"] == "proposed":
            shown = t("findings.gate.proposed", ids=", ".join(gate["gates"]))
        else:
            shown = t("findings.gate.none")
        say("  " + shown)
        if row["gap"]:
            say("  " + t("findings.hint.gap"))
        elif row["candidate"]:
            say("  " + t("findings.hint.candidate", key=row["key"]))
    return 0


def run_corrections(args: argparse.Namespace) -> int:
    """`faildex corrections [--days N] [--events FILE] [--patterns]`: the correction
    candidates of the last N days by day and pattern (corrections.py). No words: the
    events hold none."""
    from faildex import corrections

    if args.patterns:
        for pid, pattern in corrections.PATTERNS:
            say(f"{pid}  {pattern}")
        return 0
    if args.days > SCAN_MAX_DAYS:
        return _usage(t("corrections.err_days", most=SCAN_MAX_DAYS))
    found = corrections.counts(args.events or eventlog.default_path(), args.days)
    total = sum(day[""] for day in found.values())
    if not total:
        say(t("corrections.none", days=args.days))
        return 0
    say(t("corrections.head", count=total, days=args.days))
    say(t("corrections.columns"))
    for day, counted in found.items():
        ranked = sorted(((k, n) for k, n in counted.items() if k), key=lambda kn: (-kn[1], kn[0]))
        say(f"{day}  {counted['']:>10}  " + ", ".join(f"{k} {n}" for k, n in ranked))
    say(t("corrections.legend"))
    return 0
