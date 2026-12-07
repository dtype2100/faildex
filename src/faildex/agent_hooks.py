"""Install faildex's hooks (Codex, Cursor, Claude Code) without replacing other tools' hooks."""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from faildex.gatecli import HOOK_TIMEOUTS
from faildex.rulesfile import write

# A path made of these characters alone means the same to every shell a hook runner uses.
_SHELL_SAFE = re.compile(r"[A-Za-z0-9_./+-]+")


def find_faildex(argv0: str, on_path: str | None) -> str | None:
    """The path of the faildex running now (`argv0`), else of the one on PATH (`on_path`).
    Made absolute, not resolved: a uv or pipx link (~/.local/bin/faildex) keeps working
    when the tool behind it is upgraded."""
    for candidate in (argv0, on_path):
        if candidate:
            path = os.path.abspath(candidate)
            if os.path.basename(path) == "faildex" and os.path.isfile(path):
                return path
    return None


def hook_program(
    argv0: str, on_path: str | None, windows: bool = os.name == "nt"
) -> tuple[str, str | None]:
    """The program faildex's hook commands (and the Antigravity MCP server) start with, and
    why it is the bare name when it is: "missing" (no faildex found) or "unsafe".

    Agents run hooks without the user's shell profile: the Codex and Claude Code desktop
    apps on macOS get launchd's PATH, without ~/.local/bin, so a hook that calls `faildex`
    by name fails there (exit 127). The path goes in instead, when every character of it
    means the same to any shell ("unsafe" otherwise). Windows keeps the name, as before:
    its hook runners use other shells, and its apps get the user's PATH."""
    if windows:
        return "faildex", None
    found = find_faildex(argv0, on_path)
    if found is None:
        return "faildex", "missing"
    if not _SHELL_SAFE.fullmatch(found):
        return "faildex", "unsafe"
    return found, None


def _children(entry: dict) -> list:
    children = entry["hooks"]
    if not isinstance(children, list) or any(not isinstance(e, dict) for e in children):
        raise ValueError("nested hooks must contain objects")
    return children


def _without(entries: list, drop) -> list:
    """`entries` without the hooks `drop` picks, at the top level or inside an entry's
    `hooks`; an entry left with no hooks goes too."""
    kept = []
    for entry in entries:
        if drop(entry):
            continue
        if "hooks" in entry:
            children = _children(entry)
            remaining = [child for child in children if not drop(child)]
            if not remaining and len(remaining) != len(children):
                continue
            entry = {**entry, "hooks": remaining}
        kept.append(entry)
    return kept


# The options of a faildex hook that `faildex link` carries over when it rewrites the hook.
KEPT = ("--store", "--log", "--refresh-every")
# What the PostToolBatch hook takes from the link hook after a failure: it answers from the
# same store and notes in the same log, but counts nothing, so no --refresh-every.
CARRIED = ("--store", "--log")
# How many of its own backups of a hooks file `faildex link` keeps.
BACKUPS_KEPT = 3


@dataclass
class Found:
    """A faildex hook that `faildex link` leaves as it is, and why (`reason`):

    - "hand": written by hand (no `--agent` right after `hook`); `--adopt` would take it over
    - "conflict": written by hand, with options other than another faildex hook here, so
      `--adopt` leaves it too
    - "not_kept": with options link does not carry over (`not_kept`)
    - "left": written by hand, or before a shell command, where link only moves or takes
      out its own hooks
    - "several": a link hook kept beside another with other options (both run)
    - "pre_differs": a link hook under Claude Code's PreToolUse that is not an exact copy
      of the faildex hook after a failure, so it is neither moved nor taken out
    - "old_event": a link hook before a shell command, which link takes out

    `program` is the faildex it starts."""

    event: str
    command: str
    program: str
    reason: str
    not_kept: list[str] = field(default_factory=list)


def _options(raw: list[str]) -> list[tuple[str, str, str]]:
    """(name, value, text as written) of each option after `hook`: `--name value` or
    `--name=value`. Anything else comes back as a name with no value, which no rule keeps."""
    words = [word.strip("'\"") for word in raw]
    out, i = [], 2
    while i < len(words):
        word = words[i]
        if word.startswith("--") and "=" in word:
            name, value = word.split("=", 1)
            out.append((name, value, raw[i]))
            i += 1
        elif word.startswith("--") and i + 1 < len(words) and not words[i + 1].startswith("--"):
            out.append((word, words[i + 1], f"{raw[i]} {raw[i + 1]}"))
            i += 2
        else:
            out.append((word, "", raw[i]))
            i += 1
    return out


def _plan(command: object, agent: str, kind: str) -> tuple[bool, list[str], list[str]] | None:
    """For a faildex hook command: (written by `faildex link`, the options link keeps as
    written, the options it does not carry over); None for any other command.

    `faildex link` writes `<faildex> hook --agent <agent>`: for Claude Code (`kind` "tool")
    nothing more; for a Codex or Cursor session-start hook `--event session-start
    --rules-encoded <token>`, which it writes anew; before a shell command (versions up to
    4c0ba6f) `--event pre-shell`. --store, --log and --refresh-every are kept as written;
    any other option, a repeated one, or `--agent` or `--event` with another value is not
    carried over."""
    raw = _raw_hook_words(command)
    if raw is None:
        return None
    managed = [word.strip("'\"") for word in raw[2:3]] == ["--agent"]
    fixed = {"--agent": {agent}, "--event": {kind}}
    if kind == "session-start":
        fixed["--rules-encoded"] = None  # any token: link writes the rules file's own
    kept, not_kept, seen = [], [], set()
    for name, value, text in _options(raw):
        if name in seen:
            not_kept.append(name)
            continue
        seen.add(name)
        if name in KEPT and value:
            kept.append(text)
        elif name in fixed and value and (fixed[name] is None or value in fixed[name]):
            pass
        else:
            not_kept.append(f"{name} {value}".strip() if name in fixed else name)
    return managed, kept, not_kept


def _taker(agent: str, kind: str, event: str, found: list):
    """Whether a hook is one `faildex link` may move or take out: a faildex hook it wrote
    (`--agent`, only options it keeps, `_plan`). Any other faildex hook stays, and goes
    into `found` with the reason."""

    def take(hook: dict) -> bool:
        command = hook.get("command")
        plan = _plan(command, agent, kind)
        if plan is None:
            return False
        managed, _, not_kept = plan
        if managed and not not_kept:
            return True
        reason = "not_kept" if not_kept else "left"
        found.append(Found(event, command, _hook_words(command)[0], reason, not_kept))
        return False

    return take


def _option_name(text: str) -> str:
    return text.split("=", 1)[0].split(" ", 1)[0].strip("'\"")


def _command(
    program: str,
    agent: str,
    kept: list[str],
    encoded: str | None = None,
    refresh_every: int | None = None,
) -> str:
    """The hook `faildex link` writes, with the kept options after it, as written."""
    words = [program, "hook", "--agent", agent]
    if encoded is not None:
        words += ["--event", "session-start", "--rules-encoded", encoded]
    if refresh_every is not None:
        kept = [text for text in kept if _option_name(text) != "--refresh-every"]
        kept.append(f"--refresh-every {refresh_every}")
    return " ".join(words + kept)


def _walk(entries: list, visit) -> list:
    """`entries` with each hook, at the top level or inside an entry's `hooks`, replaced by
    `visit(hook, group)` (None drops it; `group` is the entry holding it, or None); an
    entry left with no hooks goes too."""
    out = []
    for entry in entries:
        if "hooks" in entry and not isinstance(entry.get("command"), str):
            visited = (visit(child, entry) for child in _children(entry))
            children = [child for child in visited if child is not None]
            if not children and entry["hooks"]:
                continue
            out.append({**entry, "hooks": children})
        else:
            hook = visit(entry, None)
            if hook is not None:
                out.append(hook)
    return out


def _same(hook: dict, group: dict | None, command: str) -> tuple[str, str, str]:
    """What makes two hooks the same: the command, the hook's other fields (`timeout`,
    `type`, ...) and its group's run conditions (`matcher`, ...)."""
    rest = {key: value for key, value in hook.items() if key != "command"}
    where = {key: value for key, value in (group or {}).items() if key != "hooks"}
    return command, json.dumps(rest, sort_keys=True), json.dumps(where, sort_keys=True)


def _plain(
    agent: str, hook: dict, group: dict | None, kept: list[str], event: str | None = None
) -> bool:
    """A link hook with no option of its own, in the shape `faildex link` writes it: the
    hook `--adopt` may replace."""
    rest = {key: value for key, value in hook.items() if key != "command"}
    where = {key: value for key, value in (group or {}).items() if key != "hooks"}
    if kept:
        return False
    if agent == "cursor":
        return group is None and rest == {}
    if agent == "claude" and event in CLAUDE_TIMEOUTS:  # no matcher on these events
        return rest == {"type": "command", "timeout": CLAUDE_TIMEOUTS[event]} and where == {}
    shape = {"type": "command", "timeout": 5}
    return rest == shape and where == ({"matcher": CLAUDE_MATCHER} if agent == "claude" else {})


def _manage(
    entries: list,
    agent: str,
    event: str,
    program: str,
    adopt: bool,
    found: list,
    encoded: str | None = None,
    refresh_every: int | None = None,
    seen: list | None = None,
    carry: list[str] | None = None,
) -> tuple[list, bool]:
    """`entries` with every faildex hook `faildex link` manages rewritten to start `program`
    in the current form, its kept options as they were, where it is (its group, matcher,
    timeout and order kept). Only an exact copy goes: the same command once rewritten, the
    same other fields and the same group conditions (`_same`). Hooks that differ in any of
    these all stay, and each one after the first is reported ("several").

    With `adopt`, a hand-written faildex hook is taken over too, when that loses nothing:
    when it becomes an exact copy of a link hook here, or, when every link hook here is
    plain (`_plain`: what a plain `faildex link` adds) or there is none, when the
    hand-written ones all become the same command; plain link hooks then make way for it.
    Any other is left ("conflict").

    A hook left as it is goes into `found`; `seen` gets (command as it was, its Found or
    None) for every faildex hook. With `carry`, a managed hook's CARRIED options are those,
    as written, in place of its own. Return the entries and whether a managed hook is in
    them."""
    kind = "tool" if encoded is None else "session-start"

    def canonical(kept: list[str]) -> str:
        if carry is not None:
            kept = [text for text in kept if _option_name(text) not in CARRIED] + carry
        return _command(program, agent, kept, encoded, refresh_every)

    linked, hand = set(), set()
    own = False  # a link hook here with an option or a run condition of its own

    def scan(hook: dict, group):
        nonlocal own
        plan = _plan(hook.get("command"), agent, kind)
        if plan is not None and not plan[2]:
            if plan[0]:
                linked.add(_same(hook, group, canonical(plan[1])))
                own = own or not _plain(agent, hook, group, plan[1], event)
            else:
                hand.add(canonical(plan[1]))
        return hook

    _walk(entries, scan)
    # --adopt replaces plain link hooks (what a plain `faildex link` adds beside a
    # hand-written hook) when every link hook here is plain: the user asked for it.
    replace = adopt and not own and len(hand) == 1

    def adoptable(hook: dict, group, kept: list[str]) -> bool:
        if _same(hook, group, canonical(kept)) in linked:
            return True
        return not own and len(hand) == 1

    written: list[tuple] = []

    def visit(hook: dict, group):
        command = hook.get("command")
        plan = _plan(command, agent, kind)
        if plan is None:
            return hook
        managed, kept, not_kept = plan
        word = _hook_words(command)[0]
        item = None
        if not_kept:
            item = Found(event, command, word, "not_kept", not_kept)
        elif not managed and not (adopt and adoptable(hook, group, kept)):
            reason = "hand" if adoptable(hook, group, kept) else "conflict"
            item = Found(event, command, word, reason)
        if item is not None:
            found.append(item)
            if seen is not None:
                seen.append((command, item))
            return hook
        if replace and managed:
            return None  # a plain link hook: the adopted one takes its place
        new = canonical(kept)
        key = _same(hook, group, new)
        if key in written:
            if seen is not None:
                seen.append((command, None))
            return None  # an exact copy
        if written:
            item = Found(event, new, program, "several")
            found.append(item)
        written.append(key)
        if seen is not None:
            seen.append((command, item))
        return {**hook, "command": new}

    return _walk(entries, visit), bool(written)


def backups(path: Path) -> list[Path]:
    """The backups `faildex link` made of a hooks file (`<name>.faildex-backup-<ns>`),
    oldest first: regular files only, never a symlink, whatever it points at."""
    pattern = re.compile(re.escape(path.name) + r"\.faildex-backup-([0-9]+)")
    try:
        names = [(m, p) for p in path.parent.iterdir() if (m := pattern.fullmatch(p.name))]
    except OSError:
        return []
    names = [(m, p) for m, p in names if not p.is_symlink() and p.is_file()]
    return [p for m, p in sorted(names, key=lambda pair: int(pair[0].group(1)))]


def _read_only(path: Path) -> bool:
    """Whether the user took write permission off this file: link then leaves it alone,
    as it does a symlink (replacing it through a temporary file would get past that)."""
    return path.exists() and not os.access(path, os.W_OK)


# What identifies a backup link made: its name and what `lstat` said right after it was
# made. Pruning deletes a recorded backup only while every one of these still holds.
IDENTITY = ("dev", "ino", "size", "mtime_ns")


def _identity(path: Path) -> dict | None:
    """The identity of a regular file (not a symlink), or None. A file system that gives
    no inode number (`st_ino` 0, as some do on Windows) gives no identity."""
    try:
        found = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(found.st_mode) or not found.st_ino:
        return None
    return {
        "dev": found.st_dev,
        "ino": found.st_ino,
        "size": found.st_size,
        "mtime_ns": found.st_mtime_ns,
    }


def _backup(path: Path, made: list | None) -> None:
    """A timestamped copy of a hooks file before link changes it; its name and identity
    go into `made`, so that pruning can tell it from any other file later."""
    backup = path.with_name(f"{path.name}.faildex-backup-{time.time_ns()}")
    shutil.copy2(path, backup)
    if made is not None:
        found = _identity(backup)
        if found is not None:
            made.append({"name": backup.name, **found})


def prune_backups(
    path: Path, recorded: Iterable, keep: int = BACKUPS_KEPT
) -> tuple[list[dict], list[str]]:
    """Of the backups of `path` that link made and recorded, delete all but the newest
    `keep`: (the records still to keep, the names that could not be deleted).

    A record counts only with a backup name of `path` (`<name>.faildex-backup-<n>`, the
    same folder) and a full identity (`IDENTITY`, inode not 0), and only while the file
    there still has that identity: one the user replaced, or a record without an
    identity, is dropped and its file never touched. A backup that cannot be deleted
    stays recorded, and its name is returned."""
    pattern = re.compile(re.escape(path.name) + r"\.faildex-backup-([0-9]+)")
    found, seen = [], set()
    for entry in recorded:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        if entry["name"] in seen:
            continue  # a backup that counted already counts once
        match = pattern.fullmatch(entry["name"])
        identity = {key: entry.get(key) for key in IDENTITY}
        if not match or any(type(v) is not int for v in identity.values()) or not identity["ino"]:
            continue
        if _identity(path.parent / entry["name"]) != identity:
            continue  # gone, or someone else's file now: not link's backup any more
        seen.add(entry["name"])  # only a record that holds hides a later one of its name
        found.append((int(match.group(1)), {"name": entry["name"], **identity}))
    found.sort(key=lambda pair: pair[0])
    kept, failed = [], []
    for n, (_, entry) in enumerate(found):
        if n < len(found) - keep:
            try:
                (path.parent / entry["name"]).unlink()
                continue
            except OSError:
                failed.append(entry["name"])
        kept.append(entry)
    return kept, failed


def inventory(
    agent: str, path: Path, program: str = "faildex"
) -> list[tuple[str, str, Found | None]]:
    """Every faildex hook in an agent's hooks file, read only: (event, command, None when
    `faildex link` manages it as it is, else why it is left as it is), judged as `link`
    run by `program` would judge it. Each hook comes as it is on disk, with the program
    it starts, never as link would rewrite it. Raises OSError, ValueError or TypeError when the file
    cannot be read as hooks."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        raise TypeError("hooks must be an object")
    current, before = {
        "claude": (CLAUDE_EVENT, "PreToolUse"),
        "codex": ("SessionStart", "PreToolUse"),
        "cursor": ("sessionStart", "beforeShellExecution"),
    }[agent]

    def entries_of(event: str) -> list:
        entries = hooks.get(event, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError("hook event must contain objects")
        return copy.deepcopy(entries)

    def as_on_disk(event: str, encoded: str | None) -> list:
        """(event, command, verdict) of each faildex hook under `event`, as `_manage`
        judges it, each with its command and program as on disk: a "several" verdict
        carries the command as link would rewrite it, so it is put back."""
        seen: list = []
        _manage(entries_of(event), agent, event, program, False, [], encoded, None, seen)
        out = []
        for command, item in seen:
            if item is not None and item.command != command:
                item = Found(event, command, _hook_words(command)[0], item.reason, item.not_kept)
            out.append((event, command, item))
        return out

    out = as_on_disk(current, None if agent == "claude" else "token")
    # What stays before a call is judged against what is after one, hook by hook: `_before`
    # gives a verdict for each link hook it walks, in the order this walk meets them.
    verdicts: list = []
    if agent == "claude":
        _before(entries_of(before), entries_of(current), program, None, [], verdicts)
    judged = iter(verdicts)
    left: list[Found] = []
    take = _taker(agent, "tool" if agent == "claude" else "pre-shell", before, left)

    def scan(hook: dict, group):
        command = hook.get("command")
        if _hook_words(command) is not None:
            if take(hook):
                item = next(judged, None) or Found(
                    before, command, _hook_words(command)[0], "old_event"
                )
            else:
                item = left[-1]
            out.append((before, command, item))
        return hook

    _walk(entries_of(before), scan)
    if agent == "claude":  # the other events link gives the hook (CLAUDE_TIMEOUTS)
        for event in CLAUDE_TIMEOUTS:
            out += as_on_disk(event, None)
    return out


def on_old_matcher(path: Path) -> bool:
    """Whether a link hook in Claude Code's settings still runs under matcher `Bash` only
    (what an earlier `faildex link` wrote): no notice after other tools until `faildex
    link` moves it (`_widen`). Read only; False when the file cannot be read as hooks."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        groups = data["hooks"][CLAUDE_EVENT]
        return any(
            isinstance(group, dict)
            and {key: value for key, value in group.items() if key != "hooks"}
            == {"matcher": OLD_MATCHER}
            and any(_linked(hook) for hook in _children(group) if isinstance(hook, dict))
            for group in groups
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def configure(
    agent: str,
    path: Path,
    rules: Path,
    remove: bool,
    dry_run: bool,
    program: str = "faildex",
    adopt: bool = False,
    found: list | None = None,
    made: list | None = None,
) -> tuple[str, str]:
    """Install faildex's session-start hook (the rules file) for Codex or Cursor, or take
    out the faildex hooks link wrote. Return (status, note); invalid or linked configs stay
    untouched. The hook starts `program` (see `hook_program`); the one an earlier `faildex
    link` wrote, by name or by another path and with whatever options it keeps (`_plan`),
    is rewritten where it is ("updated"), and a second copy goes. With `adopt`, a
    hand-written faildex session-start hook is taken over the same way. Taking hooks out
    takes only the ones link wrote (`_taker`); a hand-written faildex hook, or one with
    options link does not carry over, stays. A faildex hook left as it is goes into `found`.

    No hook that runs before a shell command is installed for any agent, and a faildex
    one from an earlier `faildex link` (Codex `PreToolUse`, Cursor `beforeShellExecution`)
    is taken out, other tools' hooks kept.

    The file itself is never deleted, even when only its empty structure is left. Each
    backup made here goes into `made` with its identity (`_backup`)."""
    if path.is_symlink():
        return "skipped", "hooks.json is a symlink; left alone"
    if remove and not path.exists():
        return "absent", ""
    try:
        original = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        if not isinstance(original, dict) or not isinstance(original.get("hooks", {}), dict):
            raise TypeError("hooks must be an object")
        data = copy.deepcopy(original)
        hooks = data.setdefault("hooks", {})
        events = (
            ("SessionStart", "PreToolUse")
            if agent == "codex"
            else (
                "sessionStart",
                "beforeShellExecution",
            )
        )
        added = False
        left: list[Found] = []
        for event, kind in zip(events, ("session-start", "pre-shell")):
            entries = hooks.get(event, [])
            if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
                raise ValueError("hook event must contain objects")
            if kind == "pre-shell" or remove:
                # Only the faildex hooks link wrote go; any other stays, and is reported.
                kept = _without(entries, _taker(agent, kind, event, left))
            else:
                # Only shell-safe tokens: Windows hook runners use different shells.
                encoded = base64.urlsafe_b64encode(str(rules).encode("utf-8")).decode("ascii")
                command = _command(program, agent, [], encoded)
                kept, managed = _manage(entries, agent, event, program, adopt, left, encoded)
                if not managed:
                    entry = {"command": command}
                    if agent == "codex":
                        entry = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
                    kept.append(entry)
                    added = True
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
        if agent == "cursor" and not remove:
            data.setdefault("version", 1)
        if found is not None:
            found.extend(left)
        if data == original:
            return ("absent" if remove else "already"), ""
        status = "removed" if remove else ("installed" if added else "updated")
        if _read_only(path):
            return "skipped", "hooks.json is read-only; left alone"
        if dry_run:
            return ("would remove" if remove else WOULD[status]), ""
        # The user's text as written, not as \u escapes; encoded first, so that text
        # UTF-8 cannot hold (a lone surrogate) stops here, before any backup or write.
        try:
            body = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        except UnicodeError:
            return "skipped", "hooks.json holds text that cannot be written as UTF-8; left alone"
        if path.exists():
            _backup(path, made)
        write(path, body)
        note = (
            "review and trust new hooks in Codex /hooks" if agent == "codex" and not remove else ""
        )
        return status, note
    except (OSError, ValueError, TypeError):
        return "skipped", "could not safely update hooks.json; left alone"


# Claude Code: faildex's hook in ~/.claude/settings.json, after any failed tool call.
CLAUDE_EVENT = "PostToolUseFailure"
CLAUDE_MATCHER = "*"  # every tool: shell, file tools and MCP tools
OLD_MATCHER = "Bash"  # what link wrote before: after a failed shell call only
# The other Claude Code events faildex's hook answers, each in a group of its own with no
# matcher, and the timeout link gives it: PostToolBatch for the file-editing errors that
# come in no PostToolUseFailure (hook.py), and the Stop gate's two events (gatehook.py),
# with the very timeouts `faildex gate init --hooks` writes for them.
BATCH_EVENT = ("PostToolBatch", 5)
GATE_EVENTS = tuple(HOOK_TIMEOUTS)
CLAUDE_TIMEOUTS = dict((BATCH_EVENT, *GATE_EVENTS))
CLAUDE_ARGS = "hook --agent claude"  # after the program; shell-safe tokens only, as above
WOULD = {"installed": "would install", "moved": "would move", "updated": "would update"}


def _hook_words(command: object) -> list[str] | None:
    """The words of a `faildex hook ...` command line, however faildex is named: `faildex
    hook`, an absolute path to it (`/x/.venv/bin/faildex hook --store ...`), `faildex.exe`.
    None for anything else, including a line that runs more than faildex (`&`, `&&`, `||`,
    `;`, `|`, a line break, `$(...)` or backticks): link neither moves nor removes it."""
    raw = _raw_hook_words(command)
    return None if raw is None else [word.strip("'\"") for word in raw]


def _raw_hook_words(command: object) -> list[str] | None:
    """`_hook_words`, each word as written, its quotes kept."""
    import shlex
    from pathlib import PureWindowsPath

    if not isinstance(command, str) or any(
        op in command for op in ("&", ";", "|", "\n", "$(", "`")
    ):
        return None
    try:
        raw = shlex.split(command, posix=False)
    except ValueError:
        return None
    words = [word.strip("'\"") for word in raw]
    if (
        len(words) >= 2
        and PureWindowsPath(words[0]).name.lower() in ("faildex", "faildex.exe")
        and words[1] == "hook"
    ):
        return raw
    return None


def _faildex_hook_command(command: object) -> bool:
    """A `faildex hook ...` command line, however faildex is named (see `_hook_words`)."""
    return _hook_words(command) is not None


class _Unsafe(Exception):
    """settings.json is not what faildex can safely edit; the message is the link note."""


def _groups(hooks: dict, event: str) -> list:
    groups = hooks.get(event, [])
    if not isinstance(groups, list) or any(not isinstance(g, dict) for g in groups):
        raise _Unsafe("settings.json: a hook event is not a list of objects; left alone")
    for group in groups:
        children = group.get("hooks", [])
        if not isinstance(children, list) or any(not isinstance(c, dict) for c in children):
            raise _Unsafe("settings.json: a hook event is not a list of objects; left alone")
    return groups


def _split(groups: list, take) -> tuple[list, list]:
    """(the groups without the hooks `take` picks, those hooks of each group as new groups)."""
    kept, taken = [], []
    for group in groups:
        children = group.get("hooks", [])
        ours = [child for child in children if take(child)]
        if not ours:
            kept.append(group)
            continue
        rest = [child for child in children if not any(child is o for o in ours)]
        if rest:
            kept.append({**group, "hooks": rest})
        taken.append({**group, "hooks": ours})
    return kept, taken


def _widen(groups: list, take) -> list:
    """`groups` with each hook `take` picks in a group whose only run condition is the old
    matcher (`OLD_MATCHER`) moved to a group of its own under `CLAUDE_MATCHER`, right after
    it, in place of it when nothing else is left there. Other hooks and groups stay."""
    out = []
    for group in groups:
        where = {key: value for key, value in group.items() if key != "hooks"}
        children = group.get("hooks", [])
        ours = (
            [child for child in children if take(child)]
            if where == {"matcher": OLD_MATCHER}
            else []
        )
        if not ours:
            out.append(group)
            continue
        rest = [child for child in children if not any(child is o for o in ours)]
        if rest:
            out.append({**group, "hooks": rest})
        out.append({**group, "matcher": CLAUDE_MATCHER, "hooks": ours})
    return out


def _linked(hook: dict) -> bool:
    """A Claude Code hook `faildex link` wrote and manages (`_plan`)."""
    plan = _plan(hook.get("command"), "claude", "tool")
    return plan is not None and plan[0] and not plan[2]


def _before(
    pre: list,
    post: list,
    program: str,
    refresh_every: int | None,
    found: list,
    verdicts: list | None = None,
) -> tuple[list, list, bool]:
    """Claude Code's PreToolUse, where faildex no longer runs: (what stays there, the link
    hooks to move after a failure, whether any link hook goes from there). `verdicts`
    gets, for each link hook there in order, None when it moves or goes, else its Found.

    A link hook there (`_taker`) moves to PostToolUseFailure, as it is, when no faildex
    hook is there yet. When one is, it goes only as an exact copy of a link hook there
    (`_same`, once rewritten); any other stays, reported ("pre_differs"). Hooks link did
    not write stay, reported too."""
    left: list[Found] = []
    take = _taker("claude", "tool", "PreToolUse", left)

    def canonical(kept: list[str]) -> str:
        return _command(program, "claude", kept, None, refresh_every)

    after: set = set()
    has_faildex = False

    def scan(hook: dict, group):
        nonlocal has_faildex
        plan = _plan(hook.get("command"), "claude", "tool")
        if plan is not None:
            has_faildex = True
            if plan[0] and not plan[2]:
                after.add(_same(hook, group, canonical(plan[1])))
        return hook

    _walk(post, scan)
    moving: dict[int, dict] = {}
    gone = False

    def visit(hook: dict, group):
        nonlocal gone
        if not take(hook):
            return hook
        verdict = None
        if not has_faildex:
            moved = moving.setdefault(id(group), {**(group or {}), "hooks": []})
            moved["hooks"].append(hook)
            gone = True
            hook = None
        elif _same(hook, group, canonical(_plan(hook["command"], "claude", "tool")[1])) in after:
            gone = True
            hook = None  # an exact copy of the one after a failure
        else:
            command = hook["command"]
            verdict = Found("PreToolUse", command, _hook_words(command)[0], "pre_differs")
            left.append(verdict)
        if verdicts is not None:
            verdicts.append(verdict)
        return hook

    kept = _walk(pre, visit)
    found.extend(left)
    return kept, list(moving.values()), gone


def _events(
    hooks: dict,
    events: Iterable[str],
    gone: Iterable[str],
    program: str,
    adopt: bool,
    left: list,
    carry: list[str] | None = None,
) -> bool:
    """faildex's hook under each of `events` (of CLAUDE_TIMEOUTS) in `hooks`, in a group
    of its own with no matcher, the one link wrote before brought up to date in place
    (`_manage`); the link hooks under each of `gone` taken out. Other hooks stay; a faildex
    hook left as it is goes into `left`. The PostToolBatch hook gets `carry`, the CARRIED
    options of the link hook after a failure (`_carried`). Whether a hook was added."""
    added = False
    for event in gone:
        kept, ours = _split(_groups(hooks, event), _taker("claude", "tool", event, left))
        if ours:
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
    for event in events:
        here: list[Found] = []
        given = carry if event == BATCH_EVENT[0] else None
        groups, managed = _manage(
            _groups(hooks, event), "claude", event, program, adopt, here, carry=given
        )
        if not managed and not here:
            entry = {
                "type": "command",
                "command": _command(program, "claude", given or []),
                "timeout": CLAUDE_TIMEOUTS[event],
            }
            groups = groups + [{"hooks": [entry]}]
            added = True
        if groups:
            hooks[event] = groups
        left.extend(here)
    return added


def _carried(groups: list) -> list[str] | None:
    """The CARRIED options, as written, of the first link hook in `groups` (after a
    failure); None when no link hook is there."""
    found: list[list[str]] = []

    def visit(hook: dict, group):
        plan = _plan(hook.get("command"), "claude", "tool")
        if plan is not None and plan[0] and not plan[2]:
            found.append([text for text in plan[1] if _option_name(text) in CARRIED])
        return hook

    _walk(groups, visit)
    return found[0] if found else None


def _allow(data: dict, wanted: Iterable[str], owned: list[str]) -> list[str] | None:
    """Bring `permissions.allow` of `data` to the rules link wants (`wanted`): a rule link
    added before (`owned`) and no longer wanted goes; a wanted rule missing is added at
    the end. A wanted rule already there that link did not add stays the user's. The
    rules link owns afterwards; None, with `data` unchanged, when `permissions` or its
    `allow` is not of the shape Claude Code reads."""
    wanted = list(dict.fromkeys(wanted))
    perms = data.get("permissions", {})
    if not isinstance(perms, dict):
        return None
    rules = perms.get("allow", [])
    if not isinstance(rules, list):
        return None
    kept = [rule for rule in rules if not (rule in owned and rule not in wanted)]
    mine = []
    for rule in wanted:
        if rule not in kept:
            kept.append(rule)
            mine.append(rule)
        elif rule in owned:
            mine.append(rule)
    if kept != rules:
        perms = dict(perms)
        if kept:
            perms["allow"] = kept
        else:
            perms.pop("allow", None)
        if perms:
            data["permissions"] = perms
        else:
            data.pop("permissions", None)
    return mine


def drop_rules(path: Path, rules: Iterable[str]) -> bool:
    """Take `rules` out of `permissions.allow` in Claude Code's settings.json at `path`,
    through a temporary file; whether none of them is left there."""
    rules = set(rules)
    if path.is_symlink():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        perms = data.get("permissions") if isinstance(data, dict) else None
        allow = perms.get("allow") if isinstance(perms, dict) else None
        if not isinstance(allow, list):
            return False
        kept = [rule for rule in allow if rule not in rules]
        if kept == allow:
            return True
        if kept:
            perms["allow"] = kept
        else:
            perms.pop("allow")
        if not perms:
            data.pop("permissions")
        write(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        return True
    except (OSError, ValueError, UnicodeError):
        return False


def configure_claude(
    path: Path,
    remove: bool,
    dry_run: bool,
    program: str = "faildex",
    adopt: bool = False,
    refresh_every: int | None = None,
    found: list | None = None,
    made: list | None = None,
    events: Iterable[str] = (),
    gone: Iterable[str] = (),
    allow: Iterable[str] = (),
    allow_owned: Iterable[str] = (),
    allow_made: list | None = None,
) -> tuple[str, str]:
    """Put faildex's hook under PostToolUseFailure in Claude Code's settings.json, or take
    it out of PostToolUseFailure and PreToolUse. Return (status, note). The hook starts
    `program` (see `hook_program`); the one an earlier `faildex link` wrote, by name or by
    another path and with whatever options it keeps (`_plan`), is rewritten in place
    ("updated"), and a second copy goes. With `adopt`, a hand-written faildex hook is taken
    over the same way; with `refresh_every`, the managed hook gets `--refresh-every N`.

    A faildex hook link wrote under PreToolUse moves to PostToolUseFailure with its command
    unchanged, or, when a faildex hook is there already, goes only as an exact copy of it
    (`_before`); the other hooks of its group stay behind, hand-written faildex ones
    included. Taking hooks out takes only the ones link wrote too. A faildex hook link
    leaves as it is goes into `found`; one after a failure means no hook is added beside it. Other keys, hooks and their order are
    kept; the file is written only when it changes, after a backup, through a temporary
    file. A symlink, invalid JSON or an unexpected shape is left alone, with the reason.
    The file is never deleted, even when a removal leaves nothing else in it; each backup
    made here goes into `made` with its identity (`_backup`).

    `events` (of CLAUDE_TIMEOUTS) get faildex's hook too, and the link hooks under each
    of `gone` go (`_events`), in the same write. Taking hooks out takes the link hooks
    under every one of CLAUDE_TIMEOUTS as well.

    `allow` are the permission rules link wants in `permissions.allow` (the requirement
    list folder, K9), in the same write; `allow_owned` are those an earlier link added.
    Taking hooks out, or a rule no longer wanted, takes out only rules link added; one
    the user wrote stays theirs. After a write, or when nothing changes, `allow_made`
    gets the rules link owns now (`_allow`).
    """
    if path.is_symlink():
        return "skipped", "settings.json is a symlink; left alone"
    if remove and not path.exists():
        if allow_made is not None:
            allow_made[:] = []  # no file, no rule of link's left in it
        return "absent", ""
    try:
        try:
            original = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        except ValueError:
            raise _Unsafe("settings.json is not a valid JSON object; left alone") from None
        if not isinstance(original, dict):
            raise _Unsafe("settings.json is not a valid JSON object; left alone")
        if not isinstance(original.get("hooks", {}), dict):
            raise _Unsafe("settings.json: hooks is not an object; left alone")
        data = copy.deepcopy(original)
        hooks = data.setdefault("hooks", {})
        post, pre = _groups(hooks, CLAUDE_EVENT), _groups(hooks, "PreToolUse")
        left: list[Found] = []
        status = "installed"
        if remove:
            pre_kept, pre_ours = _split(pre, _taker("claude", "tool", "PreToolUse", left))
            post_kept, post_ours = _split(post, _taker("claude", "tool", CLAUDE_EVENT, left))
            for event, kept, ours in (
                (CLAUDE_EVENT, post_kept, post_ours),
                ("PreToolUse", pre_kept, pre_ours),
            ):
                if not ours:
                    continue
                if kept:
                    hooks[event] = kept
                else:
                    hooks.pop(event, None)
            had = bool(hooks)
            _events(hooks, (), CLAUDE_TIMEOUTS, program, False, left)
            if (post_ours or pre_ours or had) and not hooks:
                data.pop("hooks")  # it held only faildex's hooks
        else:
            pre_kept, moving, pre_gone = _before(pre, post, program, refresh_every, left)
            if pre_gone:  # faildex no longer runs before a Claude Code call
                if pre_kept:
                    hooks["PreToolUse"] = pre_kept
                else:
                    hooks.pop("PreToolUse", None)
                post = post + moving
            here: list[Found] = []
            # A link hook under the old matcher runs after every tool now; once moved, an
            # exact copy of one already there goes in `_manage`.
            post = _widen(post, _linked)
            post, managed = _manage(
                post, "claude", CLAUDE_EVENT, program, adopt, here, refresh_every=refresh_every
            )
            if adopt:  # a hand-written hook just taken over may sit under the old matcher
                widened = _widen(post, _linked)
                if widened != post:
                    post, _ = _manage(
                        widened,
                        "claude",
                        CLAUDE_EVENT,
                        program,
                        False,
                        [],
                        refresh_every=refresh_every,
                    )
            if not managed and not here:  # no faildex hook after a failure: add ours
                command = _command(program, "claude", [], refresh_every=refresh_every)
                entry = {"type": "command", "command": command, "timeout": 5}
                post = post + [{"matcher": CLAUDE_MATCHER, "hooks": [entry]}]
            else:
                status = "moved" if moving else "updated"
            if post:
                hooks[CLAUDE_EVENT] = post
            _events(hooks, events, gone, program, adopt, here, carry=_carried(post))
            left = here + left
        if found is not None:
            found.extend(left)
        if not hooks and "hooks" not in original:
            data.pop("hooks")
        owned_rules = list(allow_owned)
        mine = _allow(data, () if remove else allow, owned_rules)
        if mine is None:  # permissions not as Claude Code reads them: left as they are
            mine = owned_rules

        def made_rules() -> None:
            if allow_made is not None:
                allow_made[:] = mine

        if data == original:
            made_rules()
            return ("absent" if remove else "already"), ""
        if _read_only(path):
            return "skipped", "settings.json is read-only; left alone"
        if dry_run:
            return ("would remove" if remove else WOULD[status]), ""
        # Encoded first: text that cannot be UTF-8 stops here, before any backup or write.
        body = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if path.exists():
            _backup(path, made)
        write(path, body)
        made_rules()
        if remove:
            return "removed", ""
        return (
            status,
            "new Claude Code sessions use it; in a running session, review it with /hooks",
        )
    except UnicodeError:  # a lone surrogate escape (`\ud800`) cannot be written as UTF-8
        return "skipped", "settings.json holds text that cannot be written as UTF-8; left alone"
    except _Unsafe as why:
        return "skipped", str(why)
    except OSError:
        return "skipped", "could not safely update settings.json; left alone"
