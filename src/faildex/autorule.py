"""Failures faildex can write an exact Fix for, so a rule can be picked without a person.

A rule is picked automatically only for a failure whose wording faildex knows: the zsh
glob and `=` errors of a shell call, and, from any other tool, an argument error that
names what it accepted (`invalid arguments for <tool>: <path>: unknown field ...`)
or a stale page reference. The judgement reads exactly the line `error_signature` made
the failure key from (`normalize.picked_line`), so a hint always belongs to its key.

A hint keeps only the words its template is made of: the tool, where in the arguments,
and the accepted names. Each must have a plain shape (letters, digits, `_`, `-`); any
other text gives no hint, so nothing else from the output is ever kept.
"""

from __future__ import annotations

import re

from faildex.normalize import _EQUALS, _NOMATCH, picked_line, picked_line_cut

SHELL_TOOL = "zsh"
MAX_TOKENS = 30
_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
_PATH = re.compile(r"\(root\)|[A-Za-z0-9_-]{1,40}(?:\.[A-Za-z0-9_-]{1,40})*")
# The fixed words match in any case (tools print `Invalid arguments ...`); the tool, path
# and names keep theirs.
_ARGS = re.compile(
    r"^(?i:error: )?(?i:invalid arguments for) (?P<tool>[A-Za-z0-9_.:-]{1,64}): (?P<path>\S+): "
    r"(?P<rest>.*)$"
)
_FIELD = re.compile(r"^(?i:unknown field) `(?P<x>[^`]*)`, (?i:expected one of) (?P<list>.*)$")
_VARIANT = re.compile(r"^(?i:unknown variant) `[^`]*`, (?i:expected one of) (?P<list>.*)$")
_MISSING = re.compile(r"^(?i:missing field) `(?P<x>[A-Za-z0-9_-]{1,40})`$")
_REF = re.compile(r"^(?i:act failed: unknown ref) e\d+; (?i:take a new snapshot)\.$")
_QUOTES = "`'\""


def _hint(template: str, tool: str, location: str = "", tokens: list[str] | None = None) -> dict:
    return {"template": template, "tool": tool, "location": location, "tokens": tokens or []}


def _names(listed: str) -> list[str] | None:
    """The names of an `expected one of` list, or None when any item is not a plain name
    or there are none or more than MAX_TOKENS."""
    if listed.rstrip().endswith((",", ";")) or "..." in listed or "\u2026" in listed:
        return None  # a list that stops at a separator, or was shortened, is not all of it
    names = []
    for item in listed.split(","):
        item = item.strip().rstrip(",.;").strip()
        if not item:
            continue
        if len(item) >= 2 and item[0] == item[-1] and item[0] in _QUOTES:
            item = item[1:-1]
        if not _NAME.fullmatch(item):
            return None
        names.append(item)
    return names if 0 < len(names) <= MAX_TOKENS else None


def _parent(path: str, field: str) -> str:
    """Where a named field sits: the path, less the field when the path ends with it."""
    if path == "(root)" or path == field:
        return "(root)"
    if path.endswith("." + field):
        return path[: -len(field) - 1]
    return path


def _whole_line(text: str) -> str | None:
    """`picked_line`, unless the scan's SCAN_CHARS limit cut that line short: a cut
    argument error would name only part of what the tool accepts. The signature keeps
    its line either way."""
    return None if picked_line_cut(text) else picked_line(text)


def hint_of(text: str, shell: bool) -> dict | None:
    """The template hint of a failed call's output, or None when faildex cannot write an
    exact Fix for it. `shell` says whether the call ran a shell command: the zsh
    templates belong to shell calls only, the tool templates to every other call."""
    line = _whole_line(text)
    if line is None:
        return None
    if shell:
        if _NOMATCH.match(line):
            return _hint("glob", SHELL_TOOL)
        if _EQUALS.match(line):
            return _hint("equals", SHELL_TOOL)
        return None
    if _REF.match(line):
        return _hint("ref", "act")
    found = _ARGS.match(line)
    if not found or not _PATH.fullmatch(found["path"]):
        return None
    tool, path, rest = found["tool"], found["path"], found["rest"]
    if field := _FIELD.match(rest):
        names = _names(field["list"])
        return _hint("field", tool, _parent(path, field["x"]), names) if names else None
    if variant := _VARIANT.match(rest):
        names = _names(variant["list"])
        return _hint("variant", tool, path, names) if names else None
    if missing := _MISSING.match(rest):
        return _hint("missing", tool, _parent(path, missing["x"]), [missing["x"]])
    return None


def conversation(agent: str, session_id: str) -> str:
    """The conversation a session belongs to: a Claude Code subagent's transcript
    (`<session>/agent-<id>`) counts with the session that started it."""
    return f"{agent}:{session_id.split('/agent-', 1)[0]}"


def keep(hints: dict | None, record, hint: dict | None) -> None:
    """File the hint of a failed call under the call's key, when the reader collects them."""
    if hints is not None and hint:
        hints[record.call_key] = {
            **hint,
            "conversation": conversation(record.agent, record.session_id),
            # Only a real time: a log's time field is not otherwise checked.
            "ts": record.ts if moment(record.ts) is not None else None,
        }


# --- picking rules from the hints of a store (plan S4-S7) -------------------------

MIN_CONVERSATIONS = 3
RECENT_DAYS = 30
MAX_PICKS = 15
MAX_RULE_BYTES = 600
# Why a unit was left out, in the order they are tried: each unit counts under the first.
REASONS = ("ruled", "conflict", "unmeasurable", "stale", "few_sessions", "too_long", "cap")


def moment(ts: str | None):
    """A log time as an aware datetime in UTC, or None. A time with an offset is moved
    to UTC, as the store keeps it (`schema`), so a day read from a hint and one read
    from the store agree; a time with no zone is taken as UTC."""
    from datetime import datetime, timezone

    if not isinstance(ts, str):
        return None
    try:
        found = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return found.astimezone(timezone.utc) if found.tzinfo else found.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):  # not a time, or one UTC cannot hold
        return None


class Unit:
    """One rule faildex can write: a template with its tool, place and names, and every
    failed call whose hint is exactly that."""

    def __init__(self, template: str, tool: str, location: str, tokens: tuple[str, ...]):
        import hashlib
        import json
        from collections import Counter

        self.template, self.tool, self.location, self.tokens = template, tool, location, tokens
        key = json.dumps([template, tool, location, list(tokens)], separators=(",", ":"))
        self.id = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
        self.sigs: Counter = Counter()
        self.conversations: set[str] = set()
        self.keys: list[str] = []
        self.times: list = []
        self.evidence: list[str] = []
        # Per failure key: its conversations, calls and evidence, for a rule written for
        # one chosen key (`faildex rules --approve N`).
        self.by_sig: dict[str, tuple[set, list, list]] = {}

    @property
    def calls(self) -> int:
        return len(self.keys)

    @property
    def sig(self) -> str:
        """The failure key the rule is written for: the unit's most common one."""
        return min(self.sigs.items(), key=lambda pair: (-pair[1], pair[0]))[0]

    @property
    def last(self):
        """When the unit last failed, or None when none of its calls has a time."""
        known = [when for when in self.times if when is not None]
        return max(known) if known else None

    def fix(self, lang: str = "en") -> str:
        from faildex.i18n import t

        names = ", ".join(self.tokens)
        root = self.location in ("", "(root)")
        if self.template == "glob":
            return t("fix.auto.glob", lang, fix=t("fix.glob", lang))
        if self.template == "equals":
            return t("fix.auto.equals", lang, fix=t("fix.equals", lang))
        if self.template == "field":
            if root:
                return t("fix.auto.field", lang, tool=self.tool, names=names)
            return t("fix.auto.field_at", lang, tool=self.tool, parent=self.location, names=names)
        if self.template == "variant":
            return t("fix.auto.variant", lang, tool=self.tool, path=self.location, names=names)
        if self.template == "missing":
            field = self.tokens[0]
            if root:
                return t("fix.auto.missing", lang, tool=self.tool, field=field)
            return t("fix.auto.missing_in", lang, tool=self.tool, field=field, parent=self.location)
        return t("fix.auto.ref", lang)

    def rule(self, lang: str = "en", sig: str | None = None) -> str:
        """The rule sentence, without the leading `- `. English unless asked (`Failure.rule`).

        For the unit's own key by default, counted over all its calls; with `sig`, for
        that key, counted over that key's calls only."""
        from faildex.i18n import t

        if sig is None:
            sig, sessions, calls = self.sig, len(self.conversations), self.calls
        else:
            conversations, keys, _ = self.by_sig[sig]
            sessions, calls = len(conversations), len(keys)
        seen = t("rule.seen", lang, sessions=sessions, calls=calls)
        return t("rule.auto", lang, tool=self.tool, sig=sig, seen=seen, fix=self.fix(lang))

    def line(self, sig: str | None = None) -> str:
        """The rule as a rules file holds it: `- <rule>`, then its evidence."""
        evidence = self.evidence if sig is None else self.by_sig[sig][2]
        return f"- {self.rule(sig=sig)}\n  Evidence: {', '.join(evidence)}\n"

    def entry(self, sig: str | None = None):
        """The rule as `ruleviews` records it: a shell rule (glob, `=`) reaches every
        agent, a tool rule the agents of the conversations it was seen in."""
        from faildex.ruleviews import Entry, scope

        if sig is None:
            conversations, evidence = self.conversations, self.evidence
        else:
            conversations, _, evidence = self.by_sig[sig]
        agents = {conversation.split(":", 1)[0] for conversation in conversations}
        shell = self.template in ("glob", "equals")
        return Entry(self.rule(sig=sig), scope(shell, agents), list(evidence))


class Picks:
    """What `select` found: the rules to write, and why the rest were left out."""

    def __init__(self, picked, excluded, conflicts, not_template):
        import hashlib

        self.picked: list[Unit] = picked
        self.excluded = excluded
        self.conflicts: list[str] = conflicts
        self.not_template: int = not_template
        text = "".join(f"- {unit.rule()}\n" for unit in picked)
        self.list_id = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def has_rule(sigs, text: str) -> bool:
    """Whether a rules file already holds a rule for any of these failure keys: by the
    keys of its rules (older wordings and raw shell keys included), or by the words
    "fails with `<key>`" anywhere, whatever their case."""
    from faildex.insight import _rule_keys

    keys = {key.lower() for key in _rule_keys(text)}
    lowered = text.lower()
    return any(sig.lower() in keys or f"fails with `{sig.lower()}`" in lowered for sig in sigs)


def units(rows: dict, hints: dict) -> list[Unit]:
    """Every unit the hints make, with the store's failed calls `rows` (call -> failure
    key, session, pointer). A hint whose call the store no longer has is left out."""
    from faildex.normalize import shell_sig

    found: dict[tuple, Unit] = {}
    for key in sorted(hints):
        row = rows.get(key)
        if row is None:
            continue  # the store no longer has this call
        hint = hints[key]
        tokens = tuple(sorted(hint["tokens"]))
        unit_key = (hint["template"], hint["tool"], hint["location"], tokens)
        unit = found.get(unit_key) or found.setdefault(unit_key, Unit(*unit_key))
        sig = shell_sig(row["sig"]) or row["sig"]
        unit.sigs[sig] += 1
        unit.keys.append(key)
        conversations, keys, evidence = unit.by_sig.setdefault(sig, (set(), [], []))
        if hint["conversation"] not in conversations and row.get("path") and len(evidence) < 3:
            evidence.append(f"{row['path']}:{row['line']}")
        conversations.add(hint["conversation"])
        keys.append(key)
        unit.times.append(moment(hint["ts"]))
        fresh = hint["conversation"] not in unit.conversations
        unit.conversations.add(hint["conversation"])
        if fresh and row.get("path") and len(unit.evidence) < 3:
            unit.evidence.append(f"{row['path']}:{row['line']}")
    return list(found.values())


def unit_for(found: list[Unit], sig: str) -> Unit | None:
    """The one unit of a failure key, or None when it has none or more than one (a
    conflict) or its rule for that key is too long. `faildex rules --approve N` writes
    that unit's rule for this very key (`Unit.line(sig)`), whatever the thresholds."""
    claiming = [unit for unit in found if sig in unit.sigs]
    if len(claiming) != 1 or rule_bytes(claiming[0], sig) > MAX_RULE_BYTES:
        return None
    return claiming[0]


def own_keys(found: list[Unit], unit: Unit) -> set[str]:
    """The keys of a unit that no other unit has and whose rule fits MAX_RULE_BYTES: the
    keys its rule can be written for (`unit_for`). A key whose rule is too long gets the
    plain rule, so it never counts as written by the unit's rule for another key."""
    return {
        sig
        for sig in unit.sigs
        if sum(sig in other.sigs for other in found) == 1
        and rule_bytes(unit, sig) <= MAX_RULE_BYTES
    }


def rule_bytes(unit: Unit, sig: str | None = None) -> int:
    """UTF-8 length of the rule's `- When ...` line, its evidence line not counted."""
    return len(f"- {unit.rule(sig=sig)}".encode())


def select(rows: dict, hints: dict, rules: str, latest) -> Picks:
    """The units to write as rules, best first, and why the others were left out.

    `rows` maps each failed call of the store to its failure key, session and pointer;
    `hints` are the store's template hints; `rules` the text of the rules file; `latest`
    the time of the store's newest call (None when no call has one).
    """
    from collections import Counter
    from datetime import timedelta

    from faildex.normalize import shell_sig

    grouped = units(rows, hints)

    # A key that more than one unit claims has no single Fix: neither is written.
    claims: dict[str, set] = {}
    for unit in grouped:
        for sig in unit.sigs:
            claims.setdefault(sig, set()).add(unit.id)
    claimed_twice = {sig for sig, ids in claims.items() if len(ids) > 1}

    def reason(unit: Unit) -> str | None:
        if has_rule(unit.sigs, rules):
            return "ruled"
        if any(sig in claimed_twice for sig in unit.sigs):
            return "conflict"
        if unit.last is None or latest is None:
            return "unmeasurable"
        if latest - unit.last > timedelta(days=RECENT_DAYS):
            return "stale"
        if len(unit.conversations) < MIN_CONVERSATIONS:
            return "few_sessions"
        if rule_bytes(unit) > MAX_RULE_BYTES:
            return "too_long"
        return None

    def order(unit: Unit):
        last = unit.last.timestamp() if unit.last else float("-inf")
        return (-len(unit.conversations), -last, unit.id)

    excluded = Counter({name: 0 for name in REASONS})
    picked = []
    # The keys shown as conflicts are those of units left out as conflicts: a key whose
    # units are all already a rule is not listed.
    conflicts: set[str] = set()
    for unit in sorted(grouped, key=order):
        why = reason(unit)
        if why is None and len(picked) >= MAX_PICKS:
            why = "cap"
        if why is None:
            picked.append(unit)
        else:
            excluded[why] += 1
        if why == "conflict":
            conflicts |= set(unit.sigs) & claimed_twice

    # Keys that recur across sessions and that no unit covers: not a known wording.
    sessions: dict[str, set] = {}
    for row in rows.values():
        sessions.setdefault(shell_sig(row["sig"]) or row["sig"], set()).add(row["session"])
    not_template = sum(1 for sig, seen in sessions.items() if len(seen) >= 2 and sig not in claims)
    return Picks(picked, dict(excluded), sorted(conflicts), not_template)


_FAILED = """
MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
RETURN f.id AS call, e.sig AS sig, s.id AS session, f.source_path AS path, f.source_line AS line
"""
_TIMES = "MATCH (c:Call) WHERE c.ts IS NOT NULL RETURN c.ts AS ts"


def store_rows(db) -> tuple[dict, object]:
    """(failed calls by call key, time of the newest call or None) of a store."""
    rows = {row["call"]: row for row in db.execute(_FAILED)}
    times = [when for when in (moment(row["ts"]) for row in db.execute(_TIMES)) if when]
    return rows, max(times) if times else None


def from_store(db, hints: dict, rules: str) -> Picks:
    """`select` over a store: its failed calls, its newest call's time, and its hints."""
    rows, latest = store_rows(db)
    return select(rows, hints, rules, latest)


# --- the rules a file already holds (plan S11) -------------------------------------

_HELD_TEXT = re.compile(r"^- When `([^`\n]*)` fails with `(.*?)` \(seen", re.IGNORECASE)
_HELD_FIX = re.compile(
    r"^- When `[^`\n]*` fails with `.*?` \(seen in [^)\n]*\): (.*)$", re.IGNORECASE
)
_HELD_EXIT = re.compile(r"^- When `(.*?)` exits with code (\S+) and prints nothing", re.IGNORECASE)
_HELD_FAILED = """
MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
RETURN e.sig AS sig, s.agent AS agent, s.session_id AS session, f.ts AS ts
"""


def held_rules(text: str) -> tuple[list[tuple[str, str]], int]:
    """((tool, failure key) of each rule line, number of `- When` lines that are not one).
    An older raw zsh key reads as the pooled one (`normalize.shell_sig`)."""
    found, unreadable = held_lines(text)
    return [(tool, key) for tool, key, _ in found], unreadable


def held_lines(text: str) -> tuple[list[tuple[str, str, str | None]], int]:
    """`held_rules`, with the Fix sentence of each rule line too (None for an exit rule)."""
    from faildex.normalize import shell_sig

    found, unreadable = [], 0
    for line in text.splitlines():
        if not line.lower().startswith("- when "):
            continue
        if text_rule := _HELD_TEXT.match(line):
            sig = text_rule[2]
            fix = _HELD_FIX.match(line)
            found.append((text_rule[1], shell_sig(sig) or sig, fix[1] if fix else None))
        elif exit_rule := _HELD_EXIT.match(line):
            found.append((exit_rule[1], f"{exit_rule[1]} exited {exit_rule[2]}", None))
        else:
            unreadable += 1
    return found, unreadable


def unit_stats(found: list[Unit], key: str, fix: str | None) -> tuple[int, object] | None:
    """(conversations, last failure or None) of an automatic rule, counted as its line
    was (`Unit.rule`): over every key of its unit. A rule line is one when exactly one
    unit has its key and the line's Fix is that unit's (`Unit.fix`). None for any other
    rule (a plain or hand-written one, or a key two units claim): it counts by its key."""
    if fix is None:
        return None
    claiming = [unit for unit in found if key.lower() in {sig.lower() for sig in unit.sigs}]
    if len(claiming) != 1 or claiming[0].fix() != fix.strip():
        return None
    return len(claiming[0].conversations), claiming[0].last


def held_stats(db) -> dict[str, tuple[int, object]]:
    """Failure key (lower case, zsh keys pooled) -> (conversations, last failure or None)."""
    from faildex.normalize import shell_sig

    seen: dict[str, tuple[set, list]] = {}
    for row in db.execute(_HELD_FAILED):
        key = (shell_sig(row["sig"]) or row["sig"]).lower()
        conversations, times = seen.setdefault(key, (set(), []))
        conversations.add(conversation(row["agent"], row["session"] or ""))
        if (when := moment(row["ts"])) is not None:
            times.append(when)
    return {key: (len(c), max(t) if t else None) for key, (c, t) in seen.items()}


def template_units(db, found: dict) -> dict:
    """{failure key: the unit whose exact fix is that key's rule}, for the hints `found`
    (`hints.usable`, read before `db` was opened): the keys faildex has a template fix for,
    as `faildex rules --auto` and `--approve N` write them. The caller checks the store's
    fingerprint again after this, as `insight.attach_templates` does."""
    grouped = units(store_rows(db)[0], found)
    table = {}
    for unit in grouped:
        for sig in unit.sigs:
            if unit_for(grouped, sig) is unit:
                table[sig] = unit
    return table

