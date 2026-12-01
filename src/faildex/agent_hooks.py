"""Install faildex's hooks (Codex, Cursor, Claude Code) without replacing other tools' hooks."""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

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


def _ours(entry: dict) -> bool:
    """A faildex hook for Codex or Cursor, `faildex hook --agent ...`, with faildex by name or
    by path: what `faildex link --remove` and `--no-hooks` take out."""
    words = _hook_words(entry.get("command"))
    return words is not None and words[2:3] == ["--agent"]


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
# How many of its own backups of a hooks file `faildex link` keeps.
BACKUPS_KEPT = 3


@dataclass
class Found:
    """A faildex hook that `faildex link` leaves as it is: written by hand (`managed` is
    False: no `--agent` right after `hook`), or carrying options link does not carry over
    (`not_kept`). `program` is the faildex it starts."""

    event: str
    command: str
    program: str
    managed: bool
    not_kept: list[str]
    old_event: bool = False  # under the event before a shell command, which link takes out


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


def _plan(command: object, agent: str, session: bool) -> tuple[bool, list[str], list[str]] | None:
    """For a faildex hook command: (written by `faildex link`, the options link keeps as
    written, the options it does not carry over); None for any other command.

    `faildex link` writes `<faildex> hook --agent <agent>`, and for a session-start hook
    `--event session-start --rules-encoded <token>` too, which it writes anew. --store,
    --log and --refresh-every are kept as written; any other option, a repeated one, or
    `--agent` or `--event` with another value is not carried over."""
    raw = _raw_hook_words(command)
    if raw is None:
        return None
    managed = [word.strip("'\"") for word in raw[2:3]] == ["--agent"]
    fixed = {"--agent": {agent}, "--event": {"session-start"} if session else {"tool"}}
    if session:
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
    `visit(hook)` (None drops it); an entry left with no hooks goes too."""
    out = []
    for entry in entries:
        if "hooks" in entry and not isinstance(entry.get("command"), str):
            children = [c for c in (visit(child) for child in _children(entry)) if c is not None]
            if not children and entry["hooks"]:
                continue
            out.append({**entry, "hooks": children})
        else:
            hook = visit(entry)
            if hook is not None:
                out.append(hook)
    return out


def _manage(
    entries: list,
    agent: str,
    event: str,
    program: str,
    adopt: bool,
    found: list,
    encoded: str | None = None,
    refresh_every: int | None = None,
) -> tuple[list, bool]:
    """`entries` with every faildex hook `faildex link` manages rewritten to start `program`
    in the current form, its kept options as they were, where it is (its group, matcher,
    timeout and order kept); a second copy goes. With `adopt`, hand-written faildex hooks
    are managed too. A hook link leaves as it is goes into `found`. Return the entries and
    whether a managed hook is in them."""
    state = {"kept": False}

    def visit(hook: dict):
        command = hook.get("command")
        plan = _plan(command, agent, encoded is not None)
        if plan is None:
            return hook
        managed, kept, not_kept = plan
        if not_kept or not (managed or adopt):
            program_word = _hook_words(command)[0]
            found.append(Found(event, command, program_word, managed, not_kept))
            return hook
        if state["kept"]:
            return None  # a second copy
        state["kept"] = True
        return {**hook, "command": _command(program, agent, kept, encoded, refresh_every)}

    return _walk(entries, visit), state["kept"]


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


def prune_backups(path: Path, keep: int = BACKUPS_KEPT) -> int:
    """Remove all but the newest `keep` backups `faildex link` made of `path`; how many went."""
    found = backups(path)
    gone = 0
    for old in found[: max(len(found) - keep, 0)]:
        try:
            old.unlink()
            gone += 1
        except OSError:
            pass
    return gone


def inventory(agent: str, path: Path) -> list[tuple[str, str, Found | None]]:
    """Every faildex hook in an agent's hooks file, read only: (event, command, None when
    `faildex link` manages it as it is, else what is left as it is). Raises OSError or
    ValueError when the file cannot be read as hooks."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        raise TypeError("hooks must be an object")
    events = {
        "claude": (CLAUDE_EVENT, "PreToolUse"),
        "codex": ("SessionStart", "PreToolUse"),
        "cursor": ("sessionStart", "beforeShellExecution"),
    }[agent]
    out = []
    for n, event in enumerate(events):
        entries = hooks.get(event, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError("hook event must contain objects")
        session = agent != "claude"
        found: list[Found] = []
        seen = []

        def visit(hook, found=found, seen=seen, event=event, n=n, session=session):
            command = hook.get("command")
            plan = _plan(command, agent, session)
            if plan is None:
                return hook
            managed, _, not_kept = plan
            seen.append(command)
            if n or not_kept or not managed:  # the second event: link takes those out
                program = _hook_words(command)[0]
                found.append(Found(event, command, program, managed, not_kept, bool(n)))
            return hook

        _walk(entries, visit)
        by_command = {item.command: item for item in found}
        out += [(event, command, by_command.get(command)) for command in seen]
    return out


def configure(
    agent: str,
    path: Path,
    rules: Path,
    remove: bool,
    dry_run: bool,
    program: str = "faildex",
    adopt: bool = False,
    found: list | None = None,
) -> tuple[str, str]:
    """Install faildex's session-start hook (the rules file) for Codex or Cursor, or take
    every faildex hook out. Return (status, note); invalid or linked configs stay untouched.
    The hook starts `program` (see `hook_program`); the one an earlier `faildex link` wrote,
    by name or by another path and with whatever options it keeps (`_plan`), is rewritten
    where it is ("updated"), and a second copy goes. With `adopt`, a hand-written faildex
    session-start hook is taken over the same way. A faildex hook left as it is goes into
    `found`. Taking hooks out takes every faildex hook, by name or by path.

    No hook that runs before a shell command is installed for any agent, and a faildex
    one from an earlier `faildex link` (Codex `PreToolUse`, Cursor `beforeShellExecution`)
    is taken out, other tools' hooks kept."""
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
            if kind == "pre-shell":
                # Before a shell command, any faildex hook goes, by whatever path it runs.
                kept = _without(
                    entries, lambda e: _ours(e) or _faildex_hook_command(e.get("command"))
                )
            elif remove:
                kept = _without(entries, _ours)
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
        if dry_run:
            return ("would remove" if remove else WOULD[status]), ""
        if path.exists():
            shutil.copy2(path, path.with_name(f"{path.name}.faildex-backup-{time.time_ns()}"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as out:
                temp = Path(out.name)
                out.write(json.dumps(data, indent=2) + "\n")
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        note = (
            "review and trust new hooks in Codex /hooks" if agent == "codex" and not remove else ""
        )
        return status, note
    except (OSError, ValueError, TypeError):
        return "skipped", "could not safely update hooks.json; left alone"


# Claude Code: faildex's hook in ~/.claude/settings.json, after a failed shell call.
CLAUDE_EVENT = "PostToolUseFailure"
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


def _split(groups: list) -> tuple[list, list]:
    """(the groups without faildex's hooks, the faildex hooks of each group as new groups)."""
    kept, taken = [], []
    for group in groups:
        children = group.get("hooks", [])
        ours = [child for child in children if _faildex_hook_command(child.get("command"))]
        if not ours:
            kept.append(group)
            continue
        rest = [child for child in children if child not in ours]
        if rest:
            kept.append({**group, "hooks": rest})
        taken.append({**group, "hooks": ours})
    return kept, taken


def configure_claude(
    path: Path,
    remove: bool,
    dry_run: bool,
    created: bool = False,
    program: str = "faildex",
    adopt: bool = False,
    refresh_every: int | None = None,
    found: list | None = None,
) -> tuple[str, str]:
    """Put faildex's hook under PostToolUseFailure in Claude Code's settings.json, or take
    it out of PostToolUseFailure and PreToolUse. Return (status, note). The hook starts
    `program` (see `hook_program`); the one an earlier `faildex link` wrote, by name or by
    another path and with whatever options it keeps (`_plan`), is rewritten in place
    ("updated"), and a second copy goes. With `adopt`, a hand-written faildex hook is taken
    over the same way; with `refresh_every`, the managed hook gets `--refresh-every N`.

    A faildex hook under PreToolUse (the earlier setting) never stays: it moves to
    PostToolUseFailure with its command unchanged, or, when one is there already, is
    just taken out; the other hooks of its group stay behind. A faildex hook link leaves as
    it is (`found` gets it) means no hook is added beside it. Other keys, hooks and their order are
    kept; the file is written only when it changes, after a backup, through a temporary
    file. A symlink, invalid JSON or an unexpected shape is left alone, with the reason.
    With `created` (faildex link made the file), a removal that leaves nothing else in
    it deletes the file.
    """
    if path.is_symlink():
        return "skipped", "settings.json is a symlink; left alone"
    if remove and not path.exists():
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
        post_kept, post_ours = _split(post)
        pre_kept, pre_ours = _split(pre)
        status = "installed"
        if remove:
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
            if (post_ours or pre_ours) and not hooks:
                data.pop("hooks")  # it held only faildex's hook
        else:
            if pre_ours:  # faildex no longer runs before a Claude Code call
                if pre_kept:
                    hooks["PreToolUse"] = pre_kept
                else:
                    hooks.pop("PreToolUse", None)
                if not post_ours:
                    post = post + pre_ours
            left: list[Found] = []
            post, managed = _manage(
                post, "claude", CLAUDE_EVENT, program, adopt, left, refresh_every=refresh_every
            )
            if not managed and not left:  # no faildex hook at all: add ours
                command = _command(program, "claude", [], refresh_every=refresh_every)
                entry = {"type": "command", "command": command, "timeout": 5}
                post = post + [{"matcher": "Bash", "hooks": [entry]}]
            else:
                status = "moved" if pre_ours and not post_ours else "updated"
            if post:
                hooks[CLAUDE_EVENT] = post
            if found is not None:
                found.extend(left)
        if not hooks and "hooks" not in original:
            data.pop("hooks")
        if data == original:
            return ("absent" if remove else "already"), ""
        if dry_run:
            return ("would remove" if remove else WOULD[status]), ""
        if remove and created and data in ({}, {"hooks": {}}):
            path.unlink()  # it held only faildex's hook
            return "removed", ""
        # Encoded first: text that cannot be UTF-8 stops here, before any backup or write.
        body = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if path.exists():
            shutil.copy2(path, path.with_name(f"{path.name}.faildex-backup-{time.time_ns()}"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as out:
                temp = Path(out.name)
                out.write(body)
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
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
