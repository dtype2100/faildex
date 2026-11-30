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


def _session_hook(entry: dict, agent: str) -> bool:
    """The session-start hook `faildex link` writes, in the one form every version has
    written: `<faildex> hook --agent <agent> --event session-start --rules-encoded <token>`.
    A faildex hook with other options was written by hand, and link leaves it alone."""
    words = _hook_words(entry.get("command"))
    expected = ["hook", "--agent", agent, "--event", "session-start", "--rules-encoded"]
    return words is not None and len(words) == 8 and words[1:7] == expected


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


def _point(entries: list, agent: str, command: str) -> tuple[list, bool]:
    """`entries` with the session-start hook `faildex link` wrote running `command`, where it
    is (its group, matcher, timeout and order kept); a second copy goes. Return the entries
    and whether the hook was there."""
    found = False
    kept = []
    for entry in entries:
        if _session_hook(entry, agent):
            if found:
                continue
            found = True
            entry = {**entry, "command": command}
        elif "hooks" in entry:
            children = []
            for child in _children(entry):
                if _session_hook(child, agent):
                    if found:
                        continue
                    found = True
                    child = {**child, "command": command}
                children.append(child)
            if not children and entry["hooks"]:
                continue  # it held only a second copy
            entry = {**entry, "hooks": children}
        kept.append(entry)
    return kept, found


def configure(
    agent: str, path: Path, rules: Path, remove: bool, dry_run: bool, program: str = "faildex"
) -> tuple[str, str]:
    """Install faildex's session-start hook (the rules file) for Codex or Cursor, or take
    every faildex hook out. Return (status, note); invalid or linked configs stay untouched.
    The hook starts `program` (see `hook_program`); the one an earlier `faildex link` wrote,
    by name or by another path, is pointed at it where it is ("updated"). Taking hooks out
    takes every faildex hook, by name or by path.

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
                command = f"{program} hook --agent {agent} --event {kind} --rules-encoded {encoded}"
                kept, found = _point(entries, agent, command)
                if not found:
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
    import shlex
    from pathlib import PureWindowsPath

    if not isinstance(command, str) or any(
        op in command for op in ("&", ";", "|", "\n", "$(", "`")
    ):
        return None
    try:
        words = shlex.split(command, posix=False)
    except ValueError:
        return None
    words = [word.strip("'\"") for word in words]
    if (
        len(words) >= 2
        and PureWindowsPath(words[0]).name.lower() in ("faildex", "faildex.exe")
        and words[1] == "hook"
    ):
        return words
    return None


def _faildex_hook_command(command: object) -> bool:
    """A `faildex hook ...` command line, however faildex is named (see `_hook_words`)."""
    return _hook_words(command) is not None


def _retarget(groups: list, program: str) -> tuple[list, bool]:
    """Point the hook `faildex link` writes (`<faildex> hook --agent claude`, by name or by
    another path) at `program`; a faildex hook with other options, written by hand, stays."""
    command = f"{program} {CLAUDE_ARGS}"
    changed = False
    out = []
    for group in groups:
        if "hooks" not in group:
            out.append(group)
            continue
        children = []
        for child in group["hooks"]:
            words = _hook_words(child.get("command"))
            if (
                words is not None
                and words[1:] == CLAUDE_ARGS.split()
                and child["command"] != command
            ):
                child = {**child, "command": command}
                changed = True
            children.append(child)
        out.append({**group, "hooks": children})
    return out, changed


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
    path: Path, remove: bool, dry_run: bool, created: bool = False, program: str = "faildex"
) -> tuple[str, str]:
    """Put faildex's hook under PostToolUseFailure in Claude Code's settings.json, or take
    it out of PostToolUseFailure and PreToolUse. Return (status, note). The hook starts
    `program` (see `hook_program`); the one an earlier `faildex link` wrote, by name or by
    another path, is pointed at it in place ("updated").

    A faildex hook under PreToolUse (the earlier setting) never stays: it moves to
    PostToolUseFailure with its command unchanged, or, when one is there already, is
    just taken out; the other hooks of its group stay behind. A faildex hook already
    under PostToolUseFailure alone is left as it is. Other keys, hooks and their order are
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
        elif pre_ours:  # faildex no longer runs before a Claude Code call
            if pre_kept:
                hooks["PreToolUse"] = pre_kept
            else:
                hooks.pop("PreToolUse", None)
            if post_ours:
                status = "updated"
            else:
                status = "moved"
                hooks[CLAUDE_EVENT] = post + pre_ours
        elif not post_ours:
            entry = {"type": "command", "command": f"{program} {CLAUDE_ARGS}", "timeout": 5}
            hooks[CLAUDE_EVENT] = post + [{"matcher": "Bash", "hooks": [entry]}]
        if not remove and CLAUDE_EVENT in hooks:
            hooks[CLAUDE_EVENT], retargeted = _retarget(hooks[CLAUDE_EVENT], program)
            if retargeted and post_ours and not pre_ours:
                status = "updated"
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
