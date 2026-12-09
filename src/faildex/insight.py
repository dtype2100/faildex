"""What the graph knows about recurring failures.

One set of queries serves every surface: `faildex rules`, `faildex check`, the hook
and the MCP tools all call the functions here, so they cannot disagree.

A recovery is read off the graph, not guessed: after a failed call, follow
NEXT for a few hops to the first call that runs the same command and succeeds.
If there are calls in between, the first of them is the step that got the
session unstuck; if there are none, the command simply worked on a changed
retry.
"""

from __future__ import annotations

import os
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

RECOVERY_HOPS = 5
# A warning must be worth the interruption: the failure has to account for at
# least this share of the command's runs. Otherwise every `ls` would carry one.
MIN_RATE = 0.03

_RUNS = "MATCH (:Command {template: $command})<-[:RAN]-(c:Call) RETURN count(c) AS n"
# The same count over some sessions before a cut: what the hook would have known then.
_RUNS_IN = """
MATCH (:Command {template: $command})<-[:RAN]-(c:Call)<-[:HAS_CALL]-(s:Session)
WHERE s.id IN $sessions AND ($cut IS NULL OR c.ts < $cut)
RETURN count(c) AS n
"""
RETRY = "retry"
# Only these get better by running the same thing again; everything else needs a change.
# Digits are masked in signatures, so status codes are matched by their reason phrase.
_TRANSIENT = re.compile(
    r"timed out|\btimeout(?:error| error| expired| exceeded)\b|deadline exceeded"
    r"|connection (?:refused|reset|aborted)|econn(?:refused|reset)"
    r"|too many requests|rate.?limit|service unavailable|bad gateway|internal server error"
    r"|overloaded|temporarily unavailable|try again later|resource busy"
    r"|\b(?:database|file|resource|table) is locked\b|(?:acquire|obtain|get) (?:the |a )?lock\b"
    r"|index\.lock|another \S+ process seems to be running|\b(?:429|5\d\d)\b",
    re.IGNORECASE,
)
# Shell failures pooled across commands come with a fixed cure; the step that happened to
# follow them in a session is not one.
SHELL_FIXES = {
    "no matches found: <glob>": "quote the glob, star included (`--include='*.py'`, not `--include=*.py`)",
    "=<word> not found": "quote words that start with `=` (`echo '===='`, not `echo ====`)",
}
# The same cures, as catalog keys, for output in the person's language.
_SHELL_FIX_KEYS = {"no matches found: <glob>": "fix.glob", "=<word> not found": "fix.equals"}


def shell_fix(sig: str, lang: str | None = None) -> str:
    from faildex.i18n import t

    return t(_SHELL_FIX_KEYS[sig], lang)


def is_transient(sig: str) -> bool:
    """A failure that the very same call can get past: timeouts, refused links, locks, 429, 5xx."""
    return bool(_TRANSIENT.search(sig))


# With a command, every count, recovery and rule is about that command alone.
_ALL = """
MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
"""
_FOR_COMMAND = """
MATCH (k:Command {template: $command})<-[:RAN]-(f:Call)-[:FAILED_WITH]->(e:ErrorSig)
"""

# The failures of one tool that is not a shell (`Read`, `mcp__<server>__<tool>`), keyed by
# its full name: such a call runs no command.
_FOR_TOOL = """
MATCH (f:Call {tool: $tool})-[:FAILED_WITH]->(e:ErrorSig)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
WITH e, f, k WHERE k IS NULL
"""
# Every tool with such failures: the hook's index keeps them by tool name.
# A shell call with no command template (`for ...`) ran no Command either: its failure is
# the shell's (`normalize.shell_sig`, or none), never a tool's. The shell tools are left out.
_FAILED_TOOLS = """
MATCH (f:Call)-[:FAILED_WITH]->(:ErrorSig)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
WITH f, k WHERE k IS NULL AND NOT f.tool IN $shell
RETURN DISTINCT f.tool AS tool
"""
SHELL_TOOLS = (
    "Bash",
)  # hook.SHELL_TOOLS, adapters.claude_code.SHELL_TOOL (a test keeps them equal)

_FOR_COMMAND_IN = """
MATCH (k:Command {template: $command})<-[:RAN]-(f:Call)-[:FAILED_WITH]->(e:ErrorSig)
MATCH (f)<-[:HAS_CALL]-(fs:Session)
WHERE fs.id IN $sessions AND ($cut IS NULL OR f.ts < $cut)
"""

_FAILURES = """
MATCH (f)<-[:HAS_CALL]-(s:Session)
RETURN e.sig AS sig, e.kind AS kind, s.id AS session, s.agent AS agent,
       k.template AS command, f.tool AS tool, f.id AS call, f.source_path AS path, f.source_line AS line
ORDER BY call
"""

# A compound command line does not say which part failed, so it proves no recovery.
_RECOVERIES = f"""
WITH e, f, k WHERE k IS NOT NULL AND coalesce(f.compound, false) = false
MATCH p = (f)-[:NEXT*1..{RECOVERY_HOPS}]->(g:Call {{ok: true}}), (g)-[:RAN]->(k)
WHERE coalesce(g.compound, false) = false AND (f.ts IS NULL OR g.ts IS NULL OR g.ts >= f.ts)
WITH e, f, k, min(length(p)) AS hops
MATCH q = (f)-[:NEXT*1..{RECOVERY_HOPS}]->(:Call {{ok: true}})
WHERE length(q) = hops
WITH e, f, k, hops, nodes(q)[1] AS step
OPTIONAL MATCH (step)-[:RAN]->(sk:Command)
RETURN DISTINCT e.sig AS sig, f.id AS call, hops, k.template AS command,
       step.tool AS tool, sk.template AS step
"""
# The calls some sessions made before a cut. `failures` rebuilds each session's NEXT chain
# from these, the way `schema.ingest` links a store that holds only them.
_CALLS_IN = """
MATCH (s:Session)-[:HAS_CALL]->(c:Call)
WHERE s.id IN $sessions AND ($cut IS NULL OR c.ts < $cut)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
RETURN s.id AS session, c.id AS call, c.seq AS seq, c.ok AS ok, c.ts AS ts,
       coalesce(c.compound, false) AS compound, c.tool AS tool, k.template AS command
"""


def _recoveries_in(db, command: str, failed: list[dict], cut: str | None) -> list[dict]:
    """`_RECOVERIES` over the calls known before `cut` only, as rows of the same shape.

    A store holding only those calls would chain them by (seq, id), skipping any call
    from after the cut, so the hops and the step that follows a failure are counted
    on that chain: the same command succeeding within RECOVERY_HOPS calls, neither
    line chained, and the success not dated before the failure.
    """
    sessions = sorted({row["session"] for row in failed})
    if not sessions:
        return []
    chains: dict[str, list[dict]] = {}
    for row in db.execute(_CALLS_IN, {"sessions": sessions, "cut": cut}):
        chains.setdefault(row["session"], []).append(row)
    where: dict[str, tuple[list[dict], int]] = {}
    for chain in chains.values():
        chain.sort(key=lambda c: (c["seq"], c["call"]))
        for i, c in enumerate(chain):
            where[c["call"]] = (chain, i)
    out = []
    for row in failed:
        if row["call"] not in where:
            continue
        chain, i = where[row["call"]]
        f = chain[i]
        if f["compound"]:
            continue
        hops = next(
            (
                h
                for h in range(1, RECOVERY_HOPS + 1)
                if i + h < len(chain)
                and chain[i + h]["ok"]
                and chain[i + h]["command"] == command
                and not chain[i + h]["compound"]
                and (f["ts"] is None or chain[i + h]["ts"] is None or chain[i + h]["ts"] >= f["ts"])
            ),
            None,
        )
        if hops is None:
            continue
        step = chain[i + 1]
        out.append(
            {
                "sig": row["sig"],
                "call": row["call"],
                "hops": hops,
                "command": command,
                "tool": step["tool"],
                "step": step["command"],
            }
        )
    return out


@dataclass
class Failure:
    """One failure key with everything needed to propose a rule about it."""

    sig: str
    kind: str
    calls: int = 0
    sessions: set[str] = field(default_factory=set)
    agents: set[str] = field(default_factory=set)
    commands: Counter = field(default_factory=Counter)
    tools: Counter = field(default_factory=Counter)
    fixes: Counter = field(default_factory=Counter)
    recovered: int = 0
    evidence: list[str] = field(default_factory=list)
    runs: int = 0  # all runs of the command, set when the failure is looked up for one command
    # Failed calls and recoveries (fix -> count) per session, so a hook can leave out
    # the session it is in.
    session_calls: Counter = field(default_factory=Counter)
    session_fixes: dict = field(default_factory=dict)
    # The automatic rule's unit when faildex has an exact fix for this key (A21): then the
    # wording gives that fix, never "no recovery on record yet; stop and check".
    template: object = field(default=None, compare=False, repr=False)

    @property
    def command(self) -> str | None:
        return self.commands.most_common(1)[0][0] if self.commands else None

    @property
    def fix(self) -> str | None:
        return self.fixes.most_common(1)[0][0] if self.fixes else None

    @property
    def consistency(self) -> float:
        """Share of recorded recoveries that used the most common fix."""
        return self.fixes.most_common(1)[0][1] / self.recovered if self.recovered else 0.0

    @property
    def score(self) -> float:
        """Sessions that hit it, weighted up when the recoveries agree on a fix."""
        return len(self.sessions) * (1 + self.consistency)

    def notice(self, step: bool = True) -> str:
        """One line for the person at the keyboard; rule() is the full text for the agent.
        Without `step`, no next step is named (see `rule`)."""
        subject = f"`{self.command or self.tools.most_common(1)[0][0]}`"
        what = (
            f"failed with `{shown_sig(self.sig)}`"
            if self.kind == "text"
            else f"exited with code {self.sig.rsplit(' ', 1)[-1]} and no useful output"
        )
        if not step:
            after = "the line runs several programs, so no next step is named"
        elif self.sig in SHELL_FIXES:
            after = SHELL_FIXES[self.sig]
        elif not self.fix:
            after = "no recovery on record"
        elif self.fix == RETRY and is_transient(self.sig):
            after = "it worked again on a later try"
        elif self.fix == RETRY:
            after = "a later, changed call worked, so fix the cause before running it again"
        else:
            after = f"sessions got past it by running `{self.fix}` first"
        return f"faildex: {subject} {what} in {len(self.sessions)} earlier sessions; {after}."

    def rule(self, lang: str = "en", step: bool = True, shown: bool = False) -> str:
        """The rule sentence. English unless asked: agents read it, and rules files are
        deduplicated on its English wording (`faildex check` asks for the person's language).

        Without `step`, the sentence names no next step, only the precedent: for a line
        that runs several programs, where which one failed is not known. With `shown`, for
        a person only, a key cut at its length limit ends at a whole word (`shown_sig`);
        without it the key is kept as it is, since rules files are read back by it."""
        from faildex.i18n import t

        subject = f"`{self.command or self.tools.most_common(1)[0][0]}`"
        head = (
            t("rule.when_text", lang, subject=subject, sig=shown_sig(self.sig) if shown else self.sig)
            if self.kind == "text"
            else t(
                "rule.when_exit",
                lang,
                command=self.sig.rsplit(" exited ", 1)[0],
                code=self.sig.rsplit(" ", 1)[-1],
            )
        )
        seen = t("rule.seen", lang, sessions=len(self.sessions), calls=self.calls)
        if self.runs:
            seen += t("rule.seen_runs", lang, share=f"{self.calls / self.runs:.0%}", runs=self.runs)
        if not step:
            return t("rule.compound", lang, head=head, seen=seen)
        if self.sig in SHELL_FIXES:
            return t("rule.shell", lang, head=head, seen=seen, fix=shell_fix(self.sig, lang))
        if not self.fix and self.template is not None:
            return t("rule.template", lang, head=head, seen=seen, fix=self.template.fix(lang))
        if not self.fix:
            return t("rule.none", lang, head=head, seen=seen)
        top = self.fixes.most_common(1)[0][1]
        share = t("rule.share", lang, top=top, recovered=self.recovered)
        if self.fix == RETRY and is_transient(self.sig):
            return t("rule.retry", lang, head=head, seen=seen, share=share)
        if self.fix == RETRY:
            return t("rule.fix_cause", lang, head=head, seen=seen, share=share)
        return t("rule.run_first", lang, head=head, seen=seen, fix=self.fix, share=share)

    @property
    def key(self) -> str:
        """The failure key a rules file is deduplicated on, whatever the rule's wording."""
        return self.sig

    def entry(self):
        """The rule as `ruleviews` records it: a failure of shell commands reaches every
        agent, a tool's failure the agents whose sessions had it."""
        from faildex.ruleviews import Entry, is_shell_tool, scope

        shell = (
            bool(self.commands)
            or self.sig in SHELL_FIXES
            or any(is_shell_tool(tool) for tool in self.tools)
        )
        return Entry(self.rule(), scope(shell, self.agents), list(self.evidence))


def failed_tools(db) -> list[str]:
    """The tools, by full name, with failed calls that ran no command (`tool_failures`)."""
    rows = db.execute(_FAILED_TOOLS, {"shell": list(SHELL_TOOLS)})
    return sorted(row["tool"] for row in rows if row["tool"])


def tool_failures(db, tool: str) -> dict[str, Failure]:
    """The failure keys of one tool that is not a shell, by its full name (`Read`,
    `mcp__<server>__<tool>`): its failed calls that ran no command. No recovery is
    counted (one needs the same command to work again)."""
    return failures(db, tool=tool)


def failures(
    db,
    command: str | None = None,
    sessions: list[str] | None = None,
    cut: str | None = None,
    tool: str | None = None,
) -> dict[str, Failure]:
    """Failure keys with their recoveries: all of them, those of one command, or those of
    one tool that is not a shell (`tool`, see `tool_failures`).

    With `sessions` (and a `cut`), only what those sessions did before the cut counts:
    what the hook would have known then. `faildex eval` replays the hook this way.
    """
    from faildex.normalize import shell_sig

    scoped = sessions is not None
    if scoped and not command:
        raise ValueError("a scoped lookup needs a command")
    if tool is not None and (command or scoped):
        raise ValueError("a tool lookup takes no command and no sessions")
    if tool is not None:
        scope, params = _FOR_TOOL, {"tool": tool}
    else:
        scope = _FOR_COMMAND_IN if scoped else _FOR_COMMAND if command else _ALL
        params = {"command": command} if command else {}
    if scoped:
        params |= {"sessions": list(sessions), "cut": cut}
    found: dict[str, Failure] = {}
    failed = list(db.execute(scope + _FAILURES, params))
    for row in failed:
        sig = row["sig"] if tool is not None else shell_sig(row["sig"]) or row["sig"]
        item = found.setdefault(sig, Failure(sig, row["kind"] or "text"))
        item.calls += 1
        fresh = row["session"] not in item.sessions
        item.sessions.add(row["session"])
        item.session_calls[row["session"]] += 1
        item.agents.add(row["agent"])
        item.tools[row["tool"]] += 1
        if row["command"]:
            item.commands[row["command"]] += 1
        pointer = f"{row['path']}:{row['line']}"
        # One pointer per session, so the evidence shows the failure really spread.
        if row["path"] and fresh and len(item.evidence) < 3 and pointer not in item.evidence:
            item.evidence.append(pointer)
    if tool is not None:
        return found  # a call that ran no command has no recovery on record
    recoveries = (
        _recoveries_in(db, command, failed, cut)
        if scoped
        else db.execute(scope + _RECOVERIES, params)
    )
    session_of = {row["call"]: row["session"] for row in failed}
    for row in recoveries:
        sig = shell_sig(row["sig"]) or row["sig"]
        item = found.get(sig)
        if item is None:
            continue
        item.recovered += 1
        step = row["step"] or row["tool"]
        retried = row["hops"] == 1 or step == row["command"]
        fix = RETRY if retried else step
        item.fixes[fix] += 1
        item.session_fixes.setdefault(session_of.get(row["call"]), Counter())[fix] += 1
    return found


def proposals(
    db,
    min_sessions: int = 2,
    command: str | None = None,
    sessions: list[str] | None = None,
    cut: str | None = None,
) -> list[Failure]:
    """Failures worth a rule: seen in several sessions, best first."""
    return rank(failures(db, command, sessions, cut).values(), min_sessions)


def rank(found: Iterable[Failure], min_sessions: int = 2) -> list[Failure]:
    """The failures seen in at least `min_sessions` sessions, best first."""
    keep = [f for f in found if len(f.sessions) >= min_sessions]
    return sorted(keep, key=lambda f: (-f.score, -f.calls, f.sig))


def warns(
    calls: int, sessions: int, runs: int, min_sessions: int = 2, min_rate: float = MIN_RATE
) -> bool:
    """The rule `faildex check` and the MCP preflight use for one failure of one command,
    and the earlier hook used before a command (it is gone): seen in `min_sessions`
    sessions and in at least `min_rate` of that command's runs. `faildex eval` replays it."""
    return sessions >= min_sessions and runs > 0 and calls / runs >= min_rate


def warnings_for(
    db,
    command: str,
    min_sessions: int = 2,
    min_rate: float = MIN_RATE,
    sessions: list[str] | None = None,
    cut: str | None = None,
) -> list[Failure]:
    """Recurring failures of one command that are frequent enough to warn about, best first.

    `sessions` and `cut` limit what is known, as in `failures`.
    """
    if sessions is None:
        runs = runs_of(db, command)
    else:
        params = {"command": command, "sessions": list(sessions), "cut": cut}
        runs = next(iter(db.execute(_RUNS_IN, params)))["n"]
    return select(failures(db, command, sessions, cut).values(), runs, min_sessions, min_rate)


def runs_of(db, command: str) -> int:
    """All recorded runs of one command template."""
    return next(iter(db.execute(_RUNS, {"command": command})))["n"]


def select(
    found: Iterable[Failure], runs: int, min_sessions: int = 2, min_rate: float = MIN_RATE
) -> list[Failure]:
    """Of one command's failures, those to warn about, best first, each told the runs."""
    ranked = rank(found, min_sessions)
    for item in ranked:
        item.runs = runs
    return [
        item
        for item in ranked
        if warns(item.calls, len(item.sessions), runs, min_sessions, min_rate)
    ]


@dataclass
class Below:
    """One command of a line whose failures are on record but warn about none: how many
    failed calls, in how many sessions, of how many runs (`faildex check` says so)."""

    command: str
    failures: int
    sessions: int
    runs: int

    @property
    def rate(self) -> float | None:
        """Failed calls per 100 runs, to one decimal; None with no run on record."""
        return round(self.failures / self.runs * 100, 1) if self.runs else None

    @property
    def shown_rate(self) -> str:
        return "n/a" if self.rate is None else f"{self.rate}%"


def below_threshold(db, line: str) -> list[Below]:
    """For each command of `line` (each part of a compound line on its own), its failures
    on record pooled: the failed calls summed, the sessions as a union, and its runs. Only
    commands with a failure come back; a failure of the shell itself is pooled across
    commands and left out here. Asked only when nothing on the line warns."""
    from faildex.normalize import command_templates, shell_sig

    found = []
    for template in command_templates(line):
        items = [item for item in failures(db, template).values() if shell_sig(item.sig) is None]
        if not items:
            continue
        sessions = set().union(*(item.sessions for item in items))
        calls = sum(item.calls for item in items)
        found.append(Below(template, calls, len(sessions), runs_of(db, template)))
    return found


def warnings_for_line(
    db, line: str, min_sessions: int = 2
) -> tuple[list[str], list[tuple[str, Failure]]]:
    """(templates looked up, (template, warning) pairs) for a whole command line.

    A compound line is looked up part by part, so `ls && git status` warns for git.
    """
    return line_warnings(
        line,
        min_sessions,
        lambda command: (runs_of(db, command), failures(db, command).values()),
        lambda: failures(db),
    )


def line_warnings(
    line: str,
    min_sessions: int,
    command_failures: Callable[[str], tuple[int, Iterable[Failure]]],
    pooled_failures: Callable[[], dict[str, Failure]],
) -> tuple[list[str], list[tuple[str, Failure]]]:
    """`warnings_for_line` over any source: the store, or the hook's index of it.

    `command_failures(template)` gives (runs, failures) of one command and
    `pooled_failures()` the failures pooled across every command; both give fresh
    objects, which this marks up. One function for both sources, so they cannot differ.
    """
    from faildex.normalize import (
        EQUALS_SIG,
        NOMATCH_SIG,
        command_templates,
        has_unquoted_equals,
        has_unquoted_glob,
        shell_sig,
    )

    templates = command_templates(line)
    found = []
    for t in templates:
        runs, items = command_failures(t)
        found += [
            (t, item) for item in select(items, runs, min_sessions) if shell_sig(item.sig) is None
        ]
    # NOMATCH and `=` expansion happen in the shell before any program runs, so
    # their evidence is pooled across commands and gated on the line itself.
    shell = [
        sig
        for sig, present in ((NOMATCH_SIG, has_unquoted_glob), (EQUALS_SIG, has_unquoted_equals))
        if present(line)
    ]
    if shell:
        pooled = pooled_failures()
        for sig in shell:
            item = pooled.get(sig)
            if item and len(item.sessions) >= min_sessions:
                item.commands = Counter({"zsh": item.calls})
                found.append(("zsh", item))
    return templates, found


MAX_DISPLAY_SIG = 79
LINE_WIDTH = 80


def _can_encode(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding, errors="strict")
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def safe_console_text(text: str, stream=None) -> str:
    """Replace glyphs the target console cannot encode so printing never crashes."""
    out_stream = stream if stream is not None else sys.stdout
    encoding = getattr(out_stream, "encoding", None) or "utf-8"
    if _can_encode(text, encoding):
        return text
    replacements = (("—", "--"), ("·", "|"), ("…", "..."), ("→", "->"), ("✓", "ok"), ("✕", "x"))
    cleaned = text
    for glyph, fallback in replacements:
        if glyph in cleaned and not _can_encode(glyph, encoding):
            cleaned = cleaned.replace(glyph, fallback)
    if _can_encode(cleaned, encoding):
        return cleaned
    try:
        return cleaned.encode(encoding, errors="replace").decode(encoding, errors="replace")
    except LookupError:
        return cleaned.encode("ascii", errors="replace").decode("ascii")


def use_color(stream=None) -> bool:
    """True only when writing to a live terminal without NO_COLOR / dumb TERM."""
    out_stream = stream if stream is not None else sys.stdout
    isatty = getattr(out_stream, "isatty", None)
    if not callable(isatty) or not isatty():
        return False
    if os.environ.get("NO_COLOR"):
        return False
    return os.environ.get("TERM") != "dumb"


def shown_sig(sig: str) -> str:
    """A failure key as people read it. A key is cut at `normalize.MAX_SIG` characters
    wherever that falls (`expected o`), and stays so: the store, the index, the graph and
    the rules files match on it. Shown, a key that long ends at its last whole word with
    "…", never longer than the key and never with the cut word back. A key with no word
    boundary to end at (no space, or only punctuation before it) is shown as it is, as is
    a shorter key, never cut. Keys hold single spaces only (`error_signature`), so a space
    is the boundary. site/graph.js `shownSig` is the same rule."""
    from faildex.normalize import MAX_SIG

    if len(sig) < MAX_SIG:
        return sig
    if sig.endswith(" "):
        head = sig
    elif " " in sig:
        head = sig[: sig.rindex(" ")]
    else:
        return sig
    head = head.rstrip(" .,;:([")
    return head + "…" if head else sig


def truncate_words(text: str, limit: int = MAX_DISPLAY_SIG, ellipsis: str = "…") -> str:
    """Shorten failure text at a word boundary without splitting mask tokens like <path>."""
    if len(text) <= limit and not (text.endswith("<") or _has_unclosed_tag(text)):
        return text
    body_limit = max(1, limit - len(ellipsis))
    head = text[:body_limit]
    unclosed = _unclosed_tag_start(head)
    if unclosed is not None:
        head = head[:unclosed]
        # Rewind to the previous word boundary when a mask tag was cut in half.
        cut = max(head.rfind(" "), head.rfind("\t"))
        if cut >= len(head) // 3:
            head = head[:cut]
    elif len(text) > body_limit and not text[body_limit].isspace():
        cut = max(head.rfind(" "), head.rfind("\t"))
        if cut >= len(head) // 3:
            head = head[:cut]
    head = head.rstrip(" \t.,;:([")
    if not head:
        head = text[:body_limit].rstrip()
    return head + ellipsis


def _unclosed_tag_start(text: str) -> int | None:
    pos = text.rfind("<")
    if pos >= 0 and text.find(">", pos) == -1:
        return pos
    return None


def _has_unclosed_tag(text: str) -> bool:
    return _unclosed_tag_start(text) is not None


def tilde_path(path: str | Path) -> str:
    """Replace a leading home directory path with `~`."""
    raw = str(path)
    home = str(Path.home())
    if not home:
        return raw
    if raw == home:
        return "~"
    for sep in ("/", "\\"):
        if raw.startswith(home + sep):
            return "~" + raw[len(home) :]
    return raw


def short_pointer(pointer: str, max_len: int = 48) -> str:
    """One compact log pointer (`path:line`) with `~` home prefix."""
    short = tilde_path(pointer)
    if len(short) <= max_len:
        return short
    path_part, sep, line_part = short.rpartition(":")
    if not sep or not line_part.isdigit():
        path_part, suffix = short, ""
    else:
        suffix = f":{line_part}"
    parts = [p for p in path_part.replace("\\", "/").split("/") if p]
    if len(parts) <= 2:
        name = parts[-1] if parts else path_part
        room = max(16, max_len - len(suffix) - 4)
        if len(name) > room:
            return f".../{name[:room]}...{suffix}"
        return f".../{name}{suffix}"
    if parts[0] == "~":
        head = f"~/{parts[1]}" if len(parts) >= 3 else "~"
    elif path_part.startswith("/"):
        head = f"/{parts[0]}"
    else:
        head = parts[0]
    tail = parts[-1]
    if len(tail) > 26:
        stem, dot, ext = tail.rpartition(".")
        if dot and len(ext) <= 8:
            tail = f"{stem[:8]}..{dot}{ext}"
        else:
            tail = f"{tail[:18]}..."
    candidate = f"{head}/.../{tail}{suffix}"
    if len(candidate) <= max_len:
        return candidate
    return f".../{tail}{suffix}"


def _subject(item: Failure) -> str:
    if item.command:
        return item.command
    if item.kind == "exit" and " exited " in item.sig:
        return item.sig.rsplit(" exited ", 1)[0]
    if item.tools:
        return item.tools.most_common(1)[0][0]
    return "command"


def _recovery_summary(item: Failure) -> str:
    """Failed calls that the same command later got past, within RECOVERY_HOPS calls."""
    from faildex.i18n import t

    return t(
        "rules.recovered",
        recovered=f"{item.recovered:,}",
        calls=f"{item.calls:,}",
        hops=RECOVERY_HOPS,
    )


def _action_line(item: Failure) -> str:
    """What to do, and how many of the recoveries back it (the `top of recovered` share)."""
    from faildex.i18n import t, tn

    if item.sig in SHELL_FIXES:
        return t("action.shell", fix=shell_fix(item.sig))
    if not item.fix and item.template is not None:
        from faildex.i18n import current

        return t("action.template", fix=item.template.fix(current()))
    if not item.fix:
        return t("action.none")
    top = item.fixes.most_common(1)[0][1]
    share = tn("action.share", item.recovered, top=f"{top:,}", recovered=f"{item.recovered:,}")
    if item.fix == RETRY:
        # Counts cover every command that hit this failure, so name one only when it is alone.
        alone = len(item.commands) <= 1
        what = f"`{_subject(item)}`" if alone else t("action.same_command")
        if is_transient(item.sig):
            return t("action.retry", what=what, share=share)
        what = what if alone else t("action.it")
        return t("action.fix_cause", what=what, share=share)
    return t("action.run_first", fix=item.fix, share=share)


def render(
    items: list[Failure],
    *,
    show_evidence: bool = False,
    color: bool = False,
    encoding: str | None = None,
) -> str:
    """Readable numbered proposals with counts, recovery clarity, action, and evidence."""
    from faildex.i18n import current, t, tn, width, wrap

    if not items:
        return t("rules.none")

    enc = encoding or getattr(sys.stdout, "encoding", None) or "utf-8"
    dash = "—" if _can_encode("—", enc) else "--"
    dot = "·" if _can_encode("·", enc) else "|"
    ellip = "…" if _can_encode("…", enc) else "..."

    def style(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    blocks = []
    for number, item in enumerate(items, start=1):
        subject = f"`{_subject(item)}`"
        if len(item.commands) > 1:
            others = len(item.commands) - 1
            subject += " " + tn("rules.more_commands", others, count=others)
        if item.kind == "text":
            # Keep the whole first line within LINE_WIDTH columns.
            room = max(40, LINE_WIDTH - width(f"{number}. {subject} {dash} "))
            what = truncate_words(item.sig, min(room, MAX_DISPLAY_SIG), ellipsis=ellip)
        else:
            code = item.sig.rsplit(" ", 1)[-1]
            what = t("rules.exited", code=code)

        head = f"{style(f'{number}.', '1')} {style(subject, '1')} {dash} {style(what, '31')}"
        counts = t(
            "rules.counts",
            sessions=tn(
                "rules.counts.sessions", len(item.sessions), count=f"{len(item.sessions):,}"
            ),
            calls=tn("rules.counts.calls", item.calls, count=f"{item.calls:,}"),
        )
        rec = _recovery_summary(item)
        rec_styled = style(rec, "32" if item.recovered else "31")
        stats = f"   {counts} {dot} {rec_styled}"
        # Wrap the action under itself so every line stays within LINE_WIDTH columns.
        label = t("rules.action")
        indent = " " * (3 + width(label) + 1)
        if current() == "en":
            action = textwrap.wrap(
                f"   {label} {_action_line(item)}",
                LINE_WIDTH,
                subsequent_indent=indent,
                break_long_words=False,
                break_on_hyphens=False,
            )
        else:
            action = wrap(f"   {label} {_action_line(item)}", LINE_WIDTH, indent)
        action[0] = action[0].replace(label, style(label, "1;36"), 1)

        lines = [head, stats, *action]
        if item.evidence:
            ev_head = t("rules.evidence", count=len(item.evidence))
            if show_evidence:
                lines.append(style(f"   {ev_head}", "2"))
                for ptr in item.evidence:
                    lines.append(style(f"     {tilde_path(ptr)}", "2"))
            else:
                first_ptr = short_pointer(item.evidence[0])
                extra = len(item.evidence) - 1
                more = t("rules.evidence_more", count=extra) if extra else ""
                lines.append(style(f"   {ev_head} {first_ptr}{more}", "2"))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# Rule lines are read whatever their case, so a hand-edited `FAILS WITH` still counts.
_RULE_TEXT = re.compile(
    r"^- When `[^`\n]*` fails with `(.*?)` \(seen", re.MULTILINE | re.IGNORECASE
)
_RULE_EXIT = re.compile(
    r"^- When `(.*?)` exits with code (\S+) and prints nothing", re.MULTILINE | re.IGNORECASE
)


def _rule_keys(text: str) -> set[str]:
    """Failure keys of the rules already in a file, older wordings and raw shell keys included."""
    from faildex.normalize import shell_sig

    keys = {shell_sig(sig) or sig for sig in _RULE_TEXT.findall(text)}
    keys |= {f"{command} exited {code}" for command, code in _RULE_EXIT.findall(text)}
    return keys


def approve(items: list[Failure], numbers: list[int], path, found_units=None) -> list[str]:
    """Append the chosen proposals to a rules file. Nothing is written unasked.

    A failure that already has a rule is skipped, even when the wording has changed since
    (`autorule.has_rule`), judged on the file as it is when the write lock is held
    (`rulesfile.append`). A failure with exactly one unit among `found_units` (the
    store's template hints, `autorule.unit_for`) gets that unit's exact rule; any other
    gets `Failure.rule`. Raises `rulesfile.Changed` when the file changed while writing.

    The file gets the rule line only, and only when the rule reaches Claude Code; its
    evidence and the agents it reaches go to the record (`ruleviews.write`), and a rule
    recorded for other agents only counts as held too: approved again from another
    agent's sessions, it reaches that agent as well. Raises `ruleviews.RecordFailed`
    when the rules file was written but the record was not.
    """
    from faildex import ruleviews
    from faildex.autorule import has_rule, own_keys, unit_for

    picked = dict.fromkeys(n for n in numbers if 0 < n <= len(items))
    chosen = [items[n - 1] for n in picked]

    def entries_for(text: str) -> list:
        out, keys, written = [], [], set()
        for item in chosen:
            # The unit first, once per call however many of its keys were chosen. Its rule
            # is written for the key chosen (never for another key of the unit, which
            # another unit may share), and judged on the keys only this unit has, so
            # approving keys together or one by one writes the same rules.
            unit = unit_for(found_units, item.key) if found_units else None
            if unit is not None:
                own = own_keys(found_units, unit)
                if unit.id in written or has_rule(own, text):
                    continue
                written.add(unit.id)
                keys.extend(own)
                out.append(unit.entry(item.key))
                continue
            if item.key in keys or has_rule([item.key], text):
                continue
            keys.append(item.key)
            out.append(item.entry())
        return out

    # The rules as chosen, so that one recorded for other agents only reaches these too.
    wanted = []
    for item in chosen:
        unit = unit_for(found_units, item.key) if found_units else None
        wanted.append(unit.entry(item.key) if unit is not None else item.entry())
    return [entry.sentence for entry in ruleviews.write(Path(path), entries_for, wanted=wanted)]


def template_generation(store) -> tuple[str | None, dict | None]:
    """Read before the store is opened: its fingerprint and the hints made for it (None
    when missing or of another generation). `attach_templates` takes the pair."""
    from faildex import hints, index

    fingerprint = index.fingerprint(store)
    return fingerprint, hints.usable(store, fingerprint)


def attach_templates(db, store, items, generation: tuple[str | None, dict | None]) -> None:
    """Give each failure faildex has an exact fix for its automatic rule's unit (`template`),
    so every place that words it says that fix (A21).

    `generation` is `template_generation(store)`, read before `db` was opened. After the
    store's rows are read the fingerprint is read again: if an ingest replaced the store and
    its hints in between, rows and hints are not of one generation and no failure gets a
    template (each keeps the wording it has without one)."""
    for item in items:
        item.template = None
    fingerprint, found = generation
    if not found or not any(not item.fix and item.sig not in SHELL_FIXES for item in items):
        # No hints of this store, or every failure has a recovery on record or the shell
        # cure (`Failure.rule` words those without a template): no need to read its rows.
        return
    from faildex import index
    from faildex.autorule import template_units

    table = template_units(db, found)
    if index.fingerprint(store) != fingerprint:
        return  # an ingest came in while reading
    for item in items:
        item.template = table.get(item.key)
