"""Small rules files for the agents that load them at every session start (plan F2).

An agent reads its rules file whole at the start of each session, so every byte in it is
paid again and again. Two things there did not help the agent: the `Evidence:` line under
each rule (log pointers for a person checking the rule) and tool rules learned from
another agent's tools (a browser tool rule seen only in Antigravity sessions).

So each rules file is split in two:

- the rules file the agent loads (`~/faildex-rules.md`, imported by Claude Code's
  CLAUDE.md) holds a rule line, and any line written under it by hand (a `Fix:`), and no
  `Evidence:` line; a tool rule is there only when the agent's own sessions produced it;
- the record (`~/.faildex/rules-evidence.md`, loaded by no agent) holds every approved
  rule with its id, the agents it reaches and its evidence. `faildex rules --evidence ID`
  prints one entry.

Who a rule reaches: a shell rule reaches every agent (`Agents: all`), since every agent
runs shell commands; a tool rule only the agents whose sessions failed that way. A rule
written by hand, or approved before the record existed and never slimmed, reaches every
agent as before. `--slim` gives a rule to fewer agents only when the store has its
failure from tool calls alone (`tool_keys`); any other rule, and every rule when no store
of the person's own can be read, reaches every agent. A recorded rule reaches more
agents once `--approve N` approves its failure from another agent's sessions (`write`).

Each other agent gets its copy as a view of the rules file and the record
(`view`): Codex and Cursor at session start (the hook reads both), Antigravity through
`~/.faildex/rules-antigravity.md`, which the plugin's `rules/AGENTS.md` links to and
which `faildex rules --approve`, `--slim` and `faildex link` write anew. Grok Build links
to the rules file itself (its own sessions are not read, so it gets the shell rules and
Claude Code's).

Both files only grow (`rulesfile.append`): a new rule goes at the end, so an agent's
prompt cache keeps the prefix. `--slim` is the one rewrite, once, of a rules file written
before. A copy keeps the rules file's order (`view`), so a line written there by hand
lands after the rules the copy already had.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

CLAUDE = "claude-code"
ALL = "all"
# The agents with a copy of their own: Codex and Cursor read theirs at session start.
VIEW_AGENTS = ("antigravity",)
# The agent of a `faildex hook --agent` name, as the store names it.
HOOK_AGENT = {"claude": CLAUDE, "codex": "codex", "cursor": "cursor"}
# Which agent wrote a log, by where the log is (the adapters' default folders).
_LOG_AGENT = (
    ("/.claude/", CLAUDE),
    ("/.gemini/antigravity", "antigravity"),
    ("/.codex/", "codex"),
    ("/.cursor/", "cursor"),
)
RECORD_HEADER = (
    "# Evidence of the faildex rules (no agent loads this file)\n\n"
    "Each rule as approved, its id, the agents it reaches and the logs it was learned from.\n\n"
)
_META = ("id:", "agents:", "evidence:")


def rule_id(sentence: str) -> str:
    """A rule's id: the first 8 hex digits of the SHA-1 of its sentence (the rule line
    without `- `). Rules files only grow, so a rule's sentence, and its id, never change."""
    return hashlib.sha1(sentence.strip().encode("utf-8")).hexdigest()[:8]


class RecordFailed(Exception):
    """The rules file got `written` rule lines, but the record (or a copy) could not be
    written: the evidence of those rules, and any rule for other agents only, is missing."""

    def __init__(self, written: int, reason: BaseException):
        super().__init__(str(reason))
        self.written = written
        self.reason = reason


@dataclass
class Entry:
    """One rule of the record."""

    sentence: str
    agents: tuple[str, ...]
    evidence: list[str] = field(default_factory=list)
    body: list[str] = field(default_factory=list)  # lines under the rule, e.g. "  Fix: …\n"

    @property
    def id(self) -> str:
        return rule_id(self.sentence)

    def reaches(self, agent: str) -> bool:
        return ALL in self.agents or agent in self.agents

    def rule_text(self) -> str:
        """The rule as an agent's file holds it: no id, agents or evidence."""
        return f"- {self.sentence}\n" + "".join(self.body)

    def block(self) -> str:
        """The rule as the record holds it."""
        return (
            self.rule_text()
            + f"  Id: {self.id}\n"
            + f"  Agents: {', '.join(self.agents)}\n"
            + f"  Evidence: {', '.join(self.evidence)}\n"
        )


def scope(shell: bool, agents: Iterable[str]) -> tuple[str, ...]:
    """Who a rule reaches: everyone for a shell rule, or when no agent is known; else the
    agents whose sessions produced it."""
    found = sorted({agent for agent in agents if agent})
    return (ALL,) if shell or not found else tuple(found)


def widened(old: tuple[str, ...], new: Iterable[str]) -> tuple[str, ...]:
    """The agents a rule reaches once `new` agents are added to `old`."""
    new = tuple(new)
    return (ALL,) if ALL in old or ALL in new else scope(False, (*old, *new))


def is_shell_tool(tool: str | None) -> bool:
    """Whether a tool is an agent's shell (`evaluate.shell_tools`, `insight.SHELL_TOOLS`):
    its failure is a shell's even when the call ran no command template (`for ...`)."""
    from faildex.evaluate import shell_tools
    from faildex.insight import SHELL_TOOLS

    return bool(tool) and (tool in SHELL_TOOLS or tool in shell_tools())


def rule_key(sentence: str) -> str | None:
    """The failure key of a rule sentence, lower case (`autorule.held_lines`), or None."""
    from faildex.autorule import held_lines

    found, _ = held_lines(f"- {sentence}\n")
    return found[0][1].lower() if found else None


# The failed calls of a store: what decides whether a rule is a tool's alone.
_FAILED_CALLS = """
MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
RETURN e.sig AS sig, s.agent AS agent, f.tool AS tool, k.template AS command
"""


def tool_keys(db) -> dict[str, set[str]]:
    """{failure key (lower case): the agents whose sessions had it} for each key the store
    has only from calls that ran no command and are not a shell's: the rules `--slim` may
    give to fewer than all agents. A key any shell call failed with is left out."""
    from faildex.normalize import shell_sig

    shell, found = set(), {}
    for row in db.execute(_FAILED_CALLS):
        sig = row["sig"] or ""
        key = (shell_sig(sig) or sig).lower()
        if row["command"] or is_shell_tool(row["tool"]) or shell_sig(sig):
            shell.add(key)
        elif row["agent"]:
            found.setdefault(key, set()).add(row["agent"])
    return {key: agents for key, agents in found.items() if key not in shell}


def tool_keys_of(store: Path) -> dict[str, set[str]] | None:
    """`tool_keys` of the store at `store`, or None when it cannot be read."""
    from faildex.store import open_store

    try:
        db = open_store(store)
    except Exception:  # noqa: BLE001 - no store: every rule then reaches every agent
        return None
    try:
        return tool_keys(db)
    except Exception:  # noqa: BLE001
        return None
    finally:
        db.close()


def log_agent(pointer: str) -> str | None:
    """The agent whose log an evidence pointer (`path:line`) is in, or None."""
    path = pointer.replace("\\", "/")
    for part, agent in _LOG_AGENT:
        if part in path:
            return agent
    return None


# --- where the files are -------------------------------------------------------------


def _home(home: Path | None) -> Path:
    return home if home is not None else Path.home()


def _suffix(rules: Path, home: Path | None) -> str:
    """ "" for the default rules file (~/faildex-rules.md), else a short digest of the
    rules file's path, so that another rules file (`--to`) has a record of its own."""
    rules = Path(rules).expanduser().resolve()
    if rules == (_home(home) / "faildex-rules.md").resolve():
        return ""
    return "-" + hashlib.sha1(str(rules).encode("utf-8")).hexdigest()[:8]


def record_path(rules: Path, home: Path | None = None) -> Path:
    """The record of a rules file: in the faildex home, never beside the rules file (a
    folder an agent loads every file of, like Grok's, would load it)."""
    from faildex.repeat import faildex_home

    return faildex_home(_home(home)) / f"rules-evidence{_suffix(rules, home)}.md"


def view_path(rules: Path, agent: str, home: Path | None = None) -> Path:
    """Where the copy of `agent` (of VIEW_AGENTS) is written."""
    from faildex.repeat import faildex_home

    return faildex_home(_home(home)) / f"rules-{agent}{_suffix(rules, home)}.md"


def agent_rules(rules: Path, agent: str, home: Path | None = None) -> Path:
    """The file `agent` should load: its copy once there is one, else the rules file."""
    view = view_path(rules, agent, home)
    return view if view.is_file() else Path(rules).expanduser().resolve()


# --- reading -------------------------------------------------------------------------


def _is_evidence(line: str) -> bool:
    return line.lstrip().lower().startswith("evidence:")


def blocks(text: str) -> list[tuple[str | None, list[str]]]:
    """The text as blocks: a rule (a `- ` line and the indented lines under it) as
    (its sentence, its lines), any other line as (None, [line]). Lines keep their ends."""
    found: list[tuple[str | None, list[str]]] = []
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if bare.startswith("- "):
            found.append((bare[2:].strip(), [line]))
        elif found and found[-1][0] is not None and bare[:1] in (" ", "\t") and bare.strip():
            found[-1][1].append(line)
        else:
            found.append((None, [line]))
    return found


def _value(line: str) -> str:
    return line.split(":", 1)[1].strip()


def _list(value: str) -> list[str]:
    return [part.strip() for part in value.split(", ") if part.strip()]


def parse_record(text: str) -> list[Entry]:
    """The entries of a record, in its order, each once (by id, where it first is). A
    later block of the same id widens it: its agents and evidence are added."""
    entries, seen = [], {}
    for sentence, lines in blocks(text):
        if sentence is None:
            continue
        agents, evidence, body = (ALL,), [], []
        for line in lines[1:]:
            low = line.strip().lower()
            if low.startswith("agents:"):
                agents = tuple(_list(_value(line))) or (ALL,)
            elif low.startswith("evidence:"):
                evidence = _list(_value(line))
            elif not low.startswith("id:"):
                body.append(line if line.endswith("\n") else line + "\n")
        entry = Entry(sentence, agents, evidence, body)
        first = seen.get(entry.id)
        if first is None:
            seen[entry.id] = entry
            entries.append(entry)
        else:
            first.agents = widened(first.agents, entry.agents)
            first.evidence += [p for p in entry.evidence if p not in first.evidence]
    return entries


def read_record(rules: Path, home: Path | None = None) -> list[Entry]:
    try:
        return parse_record(record_path(rules, home).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []


def legacy_entries(text: str, tools: dict[str, set[str]] | None = None) -> list[Entry]:
    """The rules of a rules file written before the record: each rule with an
    `Evidence:` line under it. A rule reaches every agent unless `tools` (`tool_keys`)
    has its failure key: then it reaches the agents the store and its evidence name."""
    entries = []
    for sentence, lines in blocks(text):
        if sentence is None or not any(_is_evidence(line) for line in lines[1:]):
            continue
        evidence = [p for line in lines[1:] if _is_evidence(line) for p in _list(_value(line))]
        body = [line for line in lines[1:] if not _is_evidence(line)]
        body = [line if line.endswith("\n") else line + "\n" for line in body]
        key = rule_key(sentence)
        known = (tools or {}).get(key) if key else None
        if known is None:
            agents = (ALL,)  # a shell rule, or the store cannot tell
        else:
            agents = scope(False, {*known, *map(log_agent, evidence)})
        entries.append(Entry(sentence, agents, evidence, body))
    return entries


# --- writing -------------------------------------------------------------------------


def held_text(text: str, entries: list[Entry], agent: str = CLAUDE) -> str:
    """A rules file's text with the recorded rules that do not reach its agent: what
    counts as approved already (`autorule.has_rule`), wherever a rule went."""
    return text + "".join(f"- {e.sentence}\n" for e in entries if not e.reaches(agent))


def strip(text: str, entries: list[Entry], agent: str = CLAUDE) -> str:
    """The rules file for `agent` as it stands: no `Evidence:` line, no recorded rule
    that does not reach it; every other line where it is."""
    reach = {e.sentence: e.reaches(agent) for e in entries}
    out = []
    for sentence, lines in blocks(text):
        if sentence is not None and not reach.get(sentence, True):
            continue
        out += [line for line in lines if not _is_evidence(line)]
    return "".join(out)


def view(agent: str, text: str, entries: list[Entry]) -> str:
    """The copy for `agent` of a rules file (`text`) and its record, no `Evidence:` line:
    the file's lines in its order, less the recorded rules that do not reach the agent,
    and each recorded rule the file does not hold (another agent's) where the record has
    it: after the file's rule recorded just before it. A line added to the file, by hand
    or by approving, thus lands after what the copy had."""
    position = {e.sentence: n for n, e in enumerate(entries)}
    in_file = {sentence for sentence, _ in blocks(text) if sentence in position}
    out: list[str] = []
    done = 0  # the record's entries up to here are placed

    def add(chunk: str) -> None:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(chunk)

    def others(upto: int) -> None:
        nonlocal done
        for entry in entries[done:upto]:
            if entry.sentence not in in_file and entry.reaches(agent):
                add(entry.rule_text())
        done = max(done, upto)

    for sentence, lines in blocks(text):
        lines = [line for line in lines if not _is_evidence(line)]
        if sentence in position:
            at = position[sentence]
            others(at)
            done = max(done, at + 1)
            if not entries[at].reaches(agent):
                continue
        if lines:
            add("".join(lines))
    others(len(entries))
    result = "".join(out)
    return result if not result or result.endswith("\n") else result + "\n"


def refresh_views(rules: Path, home: Path | None = None) -> list[Path]:
    """Write each agent's copy (VIEW_AGENTS) anew from the rules file and its record,
    when there is a record; return the copies written (unchanged ones are not)."""
    from faildex.rulesfile import HEADER, write

    entries = read_record(rules, home)
    if not entries:
        return []
    try:
        text = Path(rules).expanduser().read_text(encoding="utf-8")
    except FileNotFoundError:
        text = HEADER
    written = []
    for agent in VIEW_AGENTS:
        target = view_path(rules, agent, home)
        data = view(agent, text, entries).encode("utf-8")
        try:
            if target.read_bytes() == data:
                continue
        except OSError:
            pass
        write(target, data)
        written.append(target)
    return written


def record(rules: Path, entries: list[Entry], home: Path | None = None) -> list[Entry]:
    """Append to the record the entries it does not hold yet (by id), and those that
    reach more agents than it holds them for (`parse_record` widens); return them."""
    from faildex.rulesfile import append

    def missing(text: str) -> list[str]:
        have = {e.id: e.agents for e in parse_record(text)}
        out = []
        for entry in entries:
            held = have.get(entry.id)
            if held is None or set(widened(held, entry.agents)) != set(held):
                have[entry.id] = entry.agents if held is None else widened(held, entry.agents)
                out.append(entry.block())
        return out

    added = append(record_path(rules, home), missing, header=RECORD_HEADER)
    ids = {rule_id(block.split("\n", 1)[0][2:]) for block in added}
    return [e for e in entries if e.id in ids]


def _widen(recorded: list[Entry], wanted: list[Entry], planned: list[Entry]) -> list[Entry]:
    """The recorded rules that `wanted` (rules approved again, maybe for other agents)
    makes reach more agents, widened; matched on the failure key (`rule_key`)."""
    by_key = {}
    for entry in recorded:
        key = rule_key(entry.sentence)
        if key and ALL not in entry.agents:
            by_key.setdefault(key, entry)
    taken = {rule_key(entry.sentence) for entry in planned}
    out: dict[str, Entry] = {}
    for want in wanted:
        key = rule_key(want.sentence)
        old = by_key.get(key) if key not in taken else None
        if old is None:
            continue
        base = out.get(old.id, old)
        agents = widened(base.agents, want.agents)
        if set(agents) != set(base.agents):
            evidence = base.evidence + [p for p in want.evidence if p not in base.evidence]
            out[old.id] = Entry(old.sentence, agents, evidence, list(old.body))
    return list(out.values())


def write(
    rules: Path,
    plan: Callable[[str], list[Entry]],
    home: Path | None = None,
    wanted: list[Entry] | None = None,
) -> list[Entry]:
    """Approve rules: `plan(held)` names the entries to add, given what counts as held
    (`held_text`) on the rules file as it is under its write lock. The rules that reach
    Claude Code are appended to the rules file without evidence; every entry goes to the
    record; then the other agents' copies are written.

    `wanted` are the rules the person chose: one recorded already for other agents only
    reaches the agents of `wanted` too (the record gets it again, wider), and its line goes
    to the rules file once it reaches Claude Code. Returns the entries planned and widened.

    Raises `RecordFailed` when rule lines went to the rules file but the record or a copy
    could not be written."""
    from faildex.autorule import has_rule
    from faildex.rulesfile import append

    got: dict[str, list[Entry]] = {"planned": [], "widened": []}

    def for_claude(text: str) -> list[str]:
        recorded = read_record(rules, home)
        planned = plan(held_text(text, recorded))
        wider = _widen(recorded, wanted or [], planned)
        got["planned"], got["widened"] = planned, wider
        lines = [entry.rule_text() for entry in planned if entry.reaches(CLAUDE)]
        for entry in wider:
            key = rule_key(entry.sentence)
            if entry.reaches(CLAUDE) and not (key and has_rule([key], text)):
                lines.append(entry.rule_text())
        return lines

    written = append(rules, for_claude)
    done = got["planned"] + got["widened"]
    if done:
        try:
            record(rules, done, home)
            refresh_views(rules, home)
        except Exception as err:  # said apart from "nothing written" (RecordFailed)
            if not written:
                raise
            raise RecordFailed(len(written), err) from err
    return done


@dataclass
class Slimmed:
    before: int
    after: int
    entries: list[Entry]  # the rules of the record, in its order
    added: list[Entry]  # of them, those this run recorded
    views: list[Path]


def slim(
    rules: Path, home: Path | None = None, tools: dict[str, set[str]] | None = None
) -> Slimmed:
    """Once, for a rules file written before the record: record each rule that has
    evidence under it, then take the evidence lines, and the rules that do not reach
    Claude Code, out of the file; then write the other agents' copies. Run again, it
    changes nothing. `tools` (`tool_keys` of the person's store) names the failures of
    tools alone; without it every rule reaches every agent. Raises `rulesfile.Changed`
    when the file changed meanwhile."""
    from faildex.rulesfile import rewrite

    rules = Path(rules).expanduser()
    text = rules.read_bytes().decode("utf-8")
    added = record(rules, legacy_entries(text, tools), home)
    entries = read_record(rules, home)
    rewrite(rules, lambda current: strip(current, entries))
    after = len(rules.read_bytes())
    return Slimmed(len(text.encode("utf-8")), after, entries, added, refresh_views(rules, home))
