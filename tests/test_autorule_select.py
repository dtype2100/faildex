"""Grouping hints into units, conflicts, thresholds, order, cap and the reasons a unit is
left out (plan S4-S7). Synthetic rows and hints only."""

import random
from datetime import datetime, timezone

from faildex.autorule import REASONS, select

LATEST = datetime(2026, 11, 30, tzinfo=timezone.utc)
GLOB_SIG = "no matches found: <glob>"
FIELD_SIG = "invalid arguments for act: (root): unknown field <s>, expected one of <s>, <s>, <s>"


def _hint(template, tool, location, tokens, conversation, ts="2026-11-29T00:00:00Z"):
    return {
        "template": template,
        "tool": tool,
        "location": location,
        "tokens": list(tokens),
        "conversation": conversation,
        "ts": ts,
    }


class Log:
    """Rows (call -> sig, session, path, line) and hints, built call by call."""

    def __init__(self):
        self.rows: dict = {}
        self.hints: dict = {}

    def fail(self, sig, session, hint=None, n=None):
        call = f"claude-code:{session}:{n if n is not None else len(self.rows)}"
        self.rows[call] = {"sig": sig, "session": f"claude-code:{session}", "path": "/l", "line": 1}
        if hint is not None:
            self.hints[call] = hint
        return call

    def unit(self, sig, sessions, *, template="glob", tool="zsh", location="", tokens=(), ts=None):
        for session in sessions:
            conversation = "claude-code:" + session.split("/agent-")[0]
            hint = _hint(template, tool, location, tokens, conversation)
            if ts is not None:
                hint["ts"] = ts
            self.fail(sig, session, hint)

    def select(self, rules="", latest=LATEST):
        return select(self.rows, self.hints, rules, latest)


def test_a_unit_seen_in_three_conversations_is_picked():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    picks = log.select()
    (unit,) = picks.picked
    assert (unit.template, unit.tool, unit.sig, len(unit.conversations), unit.calls) == (
        "glob",
        "zsh",
        GLOB_SIG,
        3,
        3,
    )
    assert sum(picks.excluded.values()) == 0
    assert list(picks.excluded) == list(REASONS)


def test_subagents_count_with_their_conversation():
    log = Log()
    log.unit(GLOB_SIG, ["a", "a/agent-x", "a/agent-y", "b"])
    picks = log.select()
    assert picks.picked == [] and picks.excluded["few_sessions"] == 1
    log.unit(GLOB_SIG, ["c"])
    (unit,) = log.select().picked
    assert len(unit.conversations) == 3 and unit.calls == 5


def test_conflict_same_key_different_tokens():
    log = Log()
    sig = "invalid arguments for t: (root): unknown field <s>, expected one of <s>, <s>, <s>"
    log.unit(sig, ["a", "b", "c"], template="field", tool="t", location="(root)", tokens="abc")
    log.unit(sig, ["d", "e", "f"], template="field", tool="t", location="(root)", tokens="abd")
    picks = log.select()
    assert picks.picked == []
    assert picks.excluded["conflict"] == 2
    assert picks.conflicts == [sig]


def test_conflict_same_key_different_location():
    # Path `x` with field `x` is the root; with field `y` it is `x`: one key, two units.
    log = Log()
    sig = "invalid arguments for t: x: unknown field <s>, expected one of <s>, <s>, <s>"
    log.unit(sig, ["a", "b", "c"], template="field", tool="t", location="(root)", tokens="abc")
    log.unit(sig, ["d", "e", "f"], template="field", tool="t", location="x", tokens="abc")
    picks = log.select()
    assert picks.picked == [] and picks.excluded["conflict"] == 2 and picks.conflicts == [sig]


def test_recency_is_measured_from_the_newest_call_in_the_store():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"], ts="2026-10-31T00:00:00Z")  # exactly 30 days
    assert len(log.select().picked) == 1
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"], ts="2026-10-30T23:59:59+00:00")
    picks = log.select()
    assert picks.picked == [] and picks.excluded["stale"] == 1
    # The same unit is recent again against an older store.
    assert len(log.select(latest=datetime(2026, 11, 1, tzinfo=timezone.utc)).picked) == 1


def test_the_last_failure_is_the_newest_of_the_unit():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b"], ts="2026-01-01T00:00:00Z")
    log.unit(GLOB_SIG, ["c"], ts="2026-11-29T12:00:00Z")
    (unit,) = log.select().picked
    assert unit.last == datetime(2026, 11, 29, 12, tzinfo=timezone.utc)


def test_cursor_chat_time_is_used_and_no_time_at_all_is_unmeasurable():
    log = Log()
    # Cursor records carry the chat's start time: an approximation, still a time.
    log.unit(GLOB_SIG, ["a", "b", "c"], ts="2026-11-20T00:00:00+00:00")
    assert len(log.select().picked) == 1
    log = Log()
    for session in ("a", "b", "c"):
        log.fail(
            GLOB_SIG, session, {**_hint("glob", "zsh", "", (), f"cursor:{session}"), "ts": None}
        )
    picks = log.select()
    assert picks.picked == [] and picks.excluded["unmeasurable"] == 1
    assert log.select(latest=None).excluded["unmeasurable"] == 1


def test_order_is_sessions_then_last_failure_then_unit_id():
    log = Log()
    log.unit("k1", list("abcd"), template="missing", tool="t1", location="(root)", tokens=["u"])
    log.unit("k2", list("efg"), template="missing", tool="t2", location="(root)", tokens=["u"])
    log.unit(
        "k3",
        list("hij"),
        template="missing",
        tool="t3",
        location="(root)",
        tokens=["u"],
        ts="2026-11-29T06:00:00Z",
    )
    log.unit("k4", list("klm"), template="missing", tool="t4", location="(root)", tokens=["u"])
    picks = log.select()
    assert [u.sig for u in picks.picked][:2] == ["k1", "k3"]
    tied = picks.picked[2:]
    assert [u.id for u in tied] == sorted(u.id for u in tied)
    # The order of the hints file does not matter.
    items = list(log.hints.items())
    random.Random(7).shuffle(items)
    log.hints = dict(items)
    assert [u.id for u in log.select().picked] == [u.id for u in picks.picked]
    assert log.select().list_id == picks.list_id and len(picks.list_id) == 8


def test_unit_id_is_eight_hex_of_the_unit():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    (unit,) = log.select().picked
    assert len(unit.id) == 8 and int(unit.id, 16) >= 0


def test_a_rule_line_over_600_bytes_is_too_long():
    log = Log()
    names = [f"{'n' * 36}{i:02d}" for i in range(20)]
    sig = "invalid arguments for t: (root): unknown field <s>, expected one of <s>, <s>, <s>"
    log.unit(sig, ["a", "b", "c"], template="field", tool="t", location="(root)", tokens=names)
    picks = log.select()
    assert picks.picked == [] and picks.excluded["too_long"] == 1


def test_at_most_fifteen_a_time():
    log = Log()
    for n in range(17):
        log.unit(
            f"k{n}",
            ["a", "b", "c"],
            template="missing",
            tool=f"t{n}",
            location="(root)",
            tokens=["u"],
        )
    picks = log.select()
    assert len(picks.picked) == 15 and picks.excluded["cap"] == 2


def test_each_unit_counts_under_its_first_reason():
    log = Log()
    # Already a rule and seen twice: counted as already a rule.
    log.unit(GLOB_SIG, ["a", "b"])
    # In conflict and seen twice: a conflict.
    sig = "invalid arguments for t: (root): unknown field <s>, expected one of <s>, <s>, <s>"
    log.unit(sig, ["c", "d"], template="field", tool="t", location="(root)", tokens="abc")
    log.unit(sig, ["e"], template="field", tool="t", location="(root)", tokens="abd")
    # No time and seen once: unmeasurable.
    log.fail("k-none", "f", {**_hint("missing", "n", "(root)", ["u"], "claude-code:f"), "ts": None})
    # Old and seen once: stale.
    log.unit(
        "k-old",
        ["g"],
        template="missing",
        tool="o",
        location="(root)",
        tokens=["u"],
        ts="2025-01-01T00:00:00Z",
    )
    # Seen twice and too long: too few sessions.
    long = [f"{'n' * 36}{i:02d}" for i in range(20)]
    log.unit("k-long", ["h", "i"], template="field", tool="l", location="(root)", tokens=long)
    rules = "- When `zsh` fails with `no matches found: <glob>` (seen in 1 sessions, 1 calls): x\n"
    picks = log.select(rules)
    assert dict(picks.excluded) == {
        "ruled": 1,
        "conflict": 2,
        "unmeasurable": 1,
        "stale": 1,
        "few_sessions": 1,
        "too_long": 0,
        "cap": 0,
    }


def test_already_a_rule_in_older_wordings():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    # An older raw shell key, still the same failure.
    old = "- When `ls` fails with `(eval):1: no matches found: *.py` (seen in 2 sessions, 2 calls): x\n"
    assert log.select(old).excluded["ruled"] == 1
    log = Log()
    log.unit(
        FIELD_SIG, ["a", "b", "c"], template="field", tool="act", location="(root)", tokens="abc"
    )
    edited = f"- When `act` hand-edited, it Fails With `{FIELD_SIG.upper()}` and more\n"
    assert log.select(edited).excluded["ruled"] == 1


def test_not_a_template_counts_recurring_keys_without_a_unit():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    log.fail("cat: <path>: no such file or directory", "a")
    log.fail("cat: <path>: no such file or directory", "b")
    log.fail("seen once only", "a")
    log.fail("seen in one session twice", "a")
    log.fail("seen in one session twice", "a")
    assert log.select().not_template == 1


def test_hints_without_a_store_row_are_ignored():
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    log.hints["claude-code:gone:0"] = _hint("glob", "zsh", "", (), "claude-code:gone")
    (unit,) = log.select().picked
    assert unit.calls == 3


def test_evidence_is_one_pointer_per_conversation_up_to_three():
    log = Log()
    log.unit(GLOB_SIG, ["a", "a/agent-x", "b", "c", "d"])
    for n, call in enumerate(sorted(log.rows)):
        log.rows[call]["path"], log.rows[call]["line"] = f"/l{n}", n
    (unit,) = log.select().picked
    assert len(unit.evidence) == 3
    assert len({p.split(":")[0] for p in unit.evidence}) == 3


# The failure key is cut at 90 characters, so an `unknown field` error at one path gives
# one key for every list of five names or more: units that differ in their names or
# their place share it.
CUT_SIG = (
    "invalid arguments for act: action: unknown field <s>, expected one of <s>, <s>, <s>, <s>, "
)


def test_a_long_list_key_is_cut_and_shared():
    from faildex.autorule import hint_of
    from faildex.normalize import error_signature

    def text(field, count):
        names = ", ".join(f"`f{i}`" for i in range(count))
        return (
            f"Invalid arguments for act: action: unknown field `{field}`, expected one of {names}"
        )

    found = [text("action", 19), text("action", 20), text("kind", 6)]
    assert {error_signature(t) for t in found} == {CUT_SIG}
    assert len({repr(hint_of(t, shell=False)) for t in found}) == 3


def _cut_units(log, sessions):
    for n, (location, count) in enumerate((("(root)", 19), ("(root)", 20), ("action", 6))):
        names = [f"f{i}" for i in range(count)]
        group = [f"{s}{n}" for s in sessions]
        log.unit(CUT_SIG, group, template="field", tool="act", location=location, tokens=names)


def test_units_that_share_a_ruled_key_each_count_as_already_a_rule():
    log = Log()
    _cut_units(log, "abc")
    log.unit("=<word> not found", list("abc"), template="equals")
    rules = (
        f"- When `act` fails with `{CUT_SIG}` (seen in 9 sessions, 9 calls): x\n"
        "- When `cat` fails with `(eval):<n>: ===== not found` (seen in 9 sessions, 9 calls): y\n"
    )
    picks = log.select(rules)
    assert picks.excluded["ruled"] == 4 and picks.excluded["conflict"] == 0
    assert picks.conflicts == []  # a key whose units are all already a rule is no conflict


def test_conflicts_list_only_the_keys_left_out_as_conflicts():
    log = Log()
    _cut_units(log, "abc")
    other = "invalid arguments for t: (root): unknown field <s>, expected one of <s>, <s>, <s>"
    log.unit(other, list("def"), template="field", tool="t", location="(root)", tokens="abc")
    log.unit(other, list("ghi"), template="field", tool="t", location="(root)", tokens="abd")
    rules = f"- When `act` fails with `{CUT_SIG}` (seen in 9 sessions, 9 calls): x\n"
    picks = log.select(rules)
    assert picks.excluded["ruled"] == 3 and picks.excluded["conflict"] == 2
    assert picks.conflicts == [other]


def test_an_old_raw_shell_key_in_capitals_is_already_a_rule():
    from faildex.autorule import has_rule, held_rules

    line = "- When `cat` FAILS WITH `(EVAL):1: ===== NOT FOUND` (SEEN in 1 sessions, 1 calls): x\n"
    assert has_rule(["=<word> not found"], line)
    assert held_rules(line) == ([("cat", "=<word> not found")], 0)
    glob = (
        "- WHEN `ls` Fails With `ZSH:3: NO MATCHES FOUND: *.PY` (Seen in 1 sessions, 1 calls): x\n"
    )
    assert has_rule([GLOB_SIG], glob)
    log = Log()
    log.unit(GLOB_SIG, ["a", "b", "c"])
    assert log.select(glob).excluded["ruled"] == 1


def test_a_rule_line_of_600_bytes_passes_and_601_is_too_long():
    from faildex.autorule import Unit, rule_bytes

    sig = "invalid arguments for t: (root): unknown field <s>, expected one of <s>, <s>, <s>"

    def tokens_for(size):
        # Names whose rule line is exactly `size` bytes: grow the last name.
        for count in range(1, 30):
            base = [f"{'n' * 36}{i:02d}" for i in range(count)]
            for extra in range(1, 41):
                names = [*base, "z" * extra]
                unit = Unit("field", "t", "(root)", tuple(sorted(names)))
                unit.sigs[sig] = 3
                unit.keys = ["a", "b", "c"]
                unit.conversations = {"x", "y", "z"}
                if rule_bytes(unit) == size:
                    return names
        raise AssertionError(size)

    for size, picked in ((600, 1), (601, 0)):
        log = Log()
        log.unit(
            sig,
            ["a", "b", "c"],
            template="field",
            tool="t",
            location="(root)",
            tokens=tokens_for(size),
        )
        picks = log.select()
        assert len(picks.picked) == picked and picks.excluded["too_long"] == 1 - picked
