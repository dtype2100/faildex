"""Make every agent on this machine use faildex: the approved rules and the skill.

`faildex rules --approve` writes rules to a Markdown file; an agent only follows
them once its own instructions load that file. The faildex skill tells an agent
when to ask faildex (before retrying a failed command, when asked what keeps
going wrong). This module wires both in, and takes them out again:

- Claude Code: an `@<file>` import line in `~/.claude/CLAUDE.md`, the skill at
  `~/.claude/skills/faildex/SKILL.md`, and in `~/.claude/settings.json` the hook after
  any failed tool call (PostToolUseFailure, matcher "*", and PostToolBatch) and the Stop
  gate's hooks (UserPromptSubmit, Stop; `--no-gates` leaves them out).
- Antigravity: a plugin at `~/.gemini/config/plugins/faildex-rules/` whose
  `rules/AGENTS.md` is a link to the file, whose `skills/faildex/SKILL.md` is
  the skill (Antigravity loads plugin rules and skills in every workspace), and whose
  `mcp_config.json` starts `faildex mcp`: Antigravity runs a plugin's MCP servers
  itself, outside the terminal sandbox that blocks `faildex check`.
- Codex and Cursor: the skill and a user hook that loads the rules at session start.
- Grok Build: `<grok home>/rules/faildex-rules.md` ($GROK_HOME, else ~/.grok), a link to
  the file (a copy where links are not allowed): Grok loads every file there as a global
  rule in any folder, and does not expand CLAUDE.md's `@` imports.

Hooks and the MCP server start faildex by the path of the faildex that ran `faildex
link` (`agent_hooks.hook_program`), so agents started without the user's shell PATH,
like the desktop apps on macOS, still find it.

No agent gets a hook that runs before a shell command; the faildex ones an earlier
`faildex link` wrote are taken out, and a hand-written one stays.

Every change is idempotent: running it twice changes nothing the second time.
Files that are not faildex's own are never replaced.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

HEADER = "# Rules learned from recurring failures (faildex)\n\n"
# Where symlinks are not allowed (Windows without Developer Mode) the plugin gets a
# marked copy instead, refreshed by running `faildex link` again.
COPY = "<!-- faildex link: copy of {} -->\n"
PLUGIN = "faildex-rules"
MCP_CONFIG = "mcp_config.json"
# The agents faildex link gives a hook, as `faildex link --no-hooks` names them.
HOOK_AGENTS = ("claude", "codex", "cursor")
CLAUDE_OFF = (
    "hooks off (faildex link --hooks turns them on): no notice after a failed tool call, no gates"
)
SESSION_OFF = (
    "hooks off (faildex link --hooks turns them on): rules are not loaded at session start"
)
CURSOR_URL = (
    "Cursor ignores this file while any hook command in it holds a URL (http:// or https://); "
    "faildex's hook here will not run"
)
_URL = re.compile(r"https?://")


def _cursor_ignores(path: Path) -> bool:
    """Cursor ignores a whole hooks.json while any hook command in it holds a URL, quoted or
    not (Cursor CLI 2026.11.22: no hook in the file runs). The entry is another tool's."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False

    def commands(node):
        if isinstance(node, dict):
            if isinstance(node.get("command"), str):
                yield node["command"]
            for value in node.values():
                if isinstance(value, (dict, list)):
                    yield from commands(value)
        elif isinstance(node, list):
            for value in node:
                yield from commands(value)

    hooks = data.get("hooks") if isinstance(data, dict) else None
    return any(_URL.search(command) for command in commands(hooks))


_HERE = Path(__file__).resolve().parent


def skill_source() -> Path:
    """The SKILL.md that ships with this copy of faildex (wheel or checkout)."""
    for candidate in (
        _HERE / "_skills" / "faildex" / "SKILL.md",
        _HERE.parents[1] / "skills" / "faildex" / "SKILL.md",
    ):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("the faildex skill is missing from this installation")


@dataclass
class Step:
    agent: str
    status: str  # linked, installed, updated, already, removed, absent, skipped, would ...
    where: Path
    note: str = ""
    what: str = "rules"  # rules or skill


def _claude_md(home: Path) -> Path:
    return home / ".claude" / "CLAUDE.md"


def _plugin(home: Path) -> Path:
    return home / ".gemini" / "config" / "plugins" / PLUGIN


def _has_antigravity(home: Path) -> bool:
    return any(
        (home / ".gemini" / name).is_dir() for name in ("antigravity", "antigravity-cli", "config")
    )


def _ours(plugin: Path) -> bool:
    try:
        return (
            json.loads((plugin / "plugin.json").read_text(encoding="utf-8")).get("name") == PLUGIN
        )
    except (OSError, ValueError):
        return False


def _is_faildex_skill(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8").split("---", 2)[1]
    except (OSError, UnicodeDecodeError, IndexError):
        return False
    return any(line.strip() == "name: faildex" for line in head.splitlines())


CLAUDE_MD_READ_ONLY = "CLAUDE.md is read-only; left alone"
CLAUDE_MD_UNSAFE = "could not write CLAUDE.md; left alone"
SKILL_UNSAFE = "could not write the skill; left alone"
CLAUDE_MD_UNREADABLE = "could not read CLAUDE.md; left alone"
SKILL_UNREADABLE = "could not read the SKILL.md there; left alone"
PLUGIN_UNSAFE = "could not write the Antigravity plugin; left alone"
RECORD_UNSAFE = "could not write ~/.faildex-link.json; --remove will not know what this link made"
LEFT_EMPTY = "no faildex hooks remain; delete it if you do not need it"
CLAUDE_MD_EMPTY = "CLAUDE.md is empty now; delete it if you do not need it"
BACKUP_UNDELETABLE = "could not delete this old backup; kept"
PLUGIN_REMOVE_UNSAFE = "could not remove this Antigravity plugin file; left alone"
CHANGED = "changed by you; left alone"
GROK_ABSENT = "Grok is not installed (no $GROK_HOME or ~/.grok folder)"
GROK_COPY = (
    "rules copy, since links are not allowed here; run faildex link again after approving rules"
)
GROK_UNSAFE = "could not write the Grok rules file; left alone"
SYMLINK = "a symlink is there; left alone"
REGULAR_FILE = "a regular file is there; not replaced"
NOT_LINKS = "not made by faildex link; left alone"
GROK_FILE = "faildex-rules.md"
OLD_MATCHER_NOTE = "PostToolUseFailure: matcher Bash, the old matcher: no notice after other tools; run faildex link"
MCP_OTHERS = "faildex's server taken out; the rest is yours (changed by you; left alone)"
MCP_INVALID = "not valid JSON; left alone"
MANIFEST_KEPT = "kept while other plugin files stay, so --remove can run again"
PLUGIN_READ_ONLY = "read-only; left alone"


def _read_only(path: Path) -> bool:
    """Whether the user took write permission off this file (it exists and cannot be written)."""
    return path.exists() and not os.access(path, os.W_OK)


def _claude_md_note(claude: Path) -> str:
    return CLAUDE_MD_READ_ONLY if _read_only(claude) else CLAUDE_MD_UNSAFE


def _read_kept(path: Path) -> str:
    """A text file as it is, line ends untranslated (CRLF stays CRLF)."""
    with path.open(encoding="utf-8", newline="") as source:
        return source.read()


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _symlink_path(path: Path, home: Path) -> bool:
    """Do not write through user links, including links used as parent folders."""
    while path != home:
        if path.is_symlink():
            return True
        path = path.parent
    return False


def _grok_home(home: Path) -> Path:
    """Grok Build's folder: $GROK_HOME, else ~/.grok. Install, check and remove all use it."""
    found = os.environ.get("GROK_HOME")
    return Path(found).expanduser() if found else home / ".grok"


def _under_symlink(path: Path, root: Path) -> bool:
    """Whether `path`, or a folder between it and `root` (`root` itself not), is a symlink.
    The walk up ends at `root` or at the file system's root, wherever `root` is."""
    while path != root and path.parent != path:
        if path.is_symlink():
            return True
        path = path.parent
    return False


def _grok_copy(rules: Path) -> bytes:
    """What a copy of the rules for Grok holds: the marked rules file, as Antigravity's."""
    return (COPY.format(rules) + rules.read_text(encoding="utf-8")).encode("utf-8")


def _grok_entries(owned: dict | None) -> list[dict]:
    """What link made for Grok, one entry per grok home it linked: the `grok` record is
    one entry, or a list of them when link made one under more than one $GROK_HOME."""
    found = (owned or {}).get("grok")
    if isinstance(found, dict):
        return [found]
    return list(found) if isinstance(found, list) else []


def _grok_record(entries: list[dict]) -> dict | list[dict] | None:
    """The `grok` record for these entries (`_grok_entries` reads it back)."""
    if not entries:
        return None
    return entries[0] if len(entries) == 1 else entries


def _grok_mine(owned: dict | None, target: Path) -> dict | None:
    """The record of what link made at `target` for Grok, if any."""
    return next((e for e in _grok_entries(owned) if e["path"] == str(target)), None)


def _grok_elsewhere(owned: dict | None, target: Path) -> list[dict]:
    """The records of what link made for Grok at other paths (other $GROK_HOME values, or
    one not found this run), while something is still there: kept, so a later --remove
    under that grok home can tell it."""
    return [
        e
        for e in _grok_entries(owned)
        if e["path"] != str(target) and (Path(e["path"]).is_symlink() or Path(e["path"]).exists())
    ]


def _grok_entry(target: Path, mode: str, mine: dict | None, made_dir: bool, **more) -> dict:
    """What link records of what it wrote at `target`: the path, how, and whether it made
    the `rules` folder too (then --remove takes the folder out when nothing else is in it)."""
    entry = {"path": str(target), "mode": mode, **more}
    if made_dir or (mine or {}).get("made_dir") is True:
        entry["made_dir"] = True
    return entry


def _link_grok(
    home: Path, rules: Path, dry_run: bool, owned: dict | None
) -> tuple[Step, list[dict]]:
    """The rules for Grok Build (see the module docstring): (the step, the entries to
    record: this grok home's, if any, then those of other grok homes still on disk)."""
    target = _grok_home(home) / "rules" / GROK_FILE
    step, here = _link_grok_here(home, rules, dry_run, _grok_mine(owned, target))
    return step, ([here] if here else []) + _grok_elsewhere(owned, target)


def _link_grok_here(
    home: Path, rules: Path, dry_run: bool, mine: dict | None
) -> tuple[Step, dict | None]:
    """The rules for this grok home: (the step, what to record of it).

    A link to the rules file, or, where the file system refuses links, a copy. Never
    replaced: a file of the user's, someone else's link, a copy changed since link wrote
    it (its digest is not the recorded one), anything under a symlinked folder."""
    grok = _grok_home(home)
    target = grok / "rules" / GROK_FILE
    if not grok.is_dir():
        return Step("Grok", "skipped", grok, GROK_ABSENT), None
    if _under_symlink(target.parent, grok):
        return Step("Grok", "skipped", target, SYMLINK), mine
    copy = None
    if target.is_symlink():
        if _resolved(target) == rules:
            return Step("Grok", "already", target, f"-> {rules}"), _grok_entry(
                target, "link", mine, False
            )
        if not (mine and mine["mode"] == "link"):
            return Step("Grok", "skipped", target, SYMLINK), None
    elif target.exists():
        if not (mine and mine["mode"] == "copy"):
            return Step("Grok", "skipped", target, REGULAR_FILE), None
        try:
            if _digest(target.read_bytes()) != mine.get("hash"):
                return Step("Grok", "skipped", target, CHANGED), mine
            copy = _grok_copy(rules)
            if target.read_bytes() == copy:
                return Step("Grok", "already", target, GROK_COPY), mine
        except (OSError, UnicodeDecodeError):
            return Step("Grok", "skipped", target, GROK_UNSAFE), mine
    if dry_run:
        status = "would update" if target.is_symlink() or copy else "would link"
        return Step("Grok", status, target, f"-> {rules}"), mine
    made_dir = False
    try:
        if not target.parent.is_dir():
            target.parent.mkdir()
            made_dir = True
        updating = target.is_symlink()
        if updating:
            target.unlink()
        if copy is None:
            try:
                target.symlink_to(rules)
                status = "updated" if updating else "linked"
                return Step("Grok", status, target, f"-> {rules}"), _grok_entry(
                    target, "link", mine, made_dir
                )
            except OSError:
                copy = _grok_copy(rules)
        target.write_bytes(copy)
        entry = _grok_entry(target, "copy", mine, made_dir, hash=_digest(copy))
        return Step("Grok", "copied", target, GROK_COPY), entry
    except (OSError, UnicodeDecodeError):
        if made_dir:
            try:
                target.parent.rmdir()
            except OSError:
                pass
        return Step("Grok", "skipped", target, GROK_UNSAFE), mine


def _unlink_grok(
    home: Path, rules: Path, dry_run: bool, owned: dict | None
) -> tuple[Step, list[dict]]:
    """Take out the rules link made for Grok in this grok home: (the step, the entries to
    keep: this grok home's if it stays, then those of other grok homes still on disk,
    `_grok_elsewhere`, so --remove under each of them can still tell its own)."""
    target = _grok_home(home) / "rules" / GROK_FILE
    step, here = _unlink_grok_here(home, rules, dry_run, _grok_mine(owned, target))
    return step, ([here] if here else []) + _grok_elsewhere(owned, target)


def _unlink_grok_here(
    home: Path, rules: Path, dry_run: bool, mine: dict | None
) -> tuple[Step, dict | None]:
    """Take out what link made for this grok home: (the step, its record if it stays). A
    link to the rules file, or the one link recorded, goes; a copy goes only while it is
    as link wrote it (its recorded digest). Anything else stays. The `rules` folder goes
    too when link made it and nothing else is in it."""
    grok = _grok_home(home)
    target = grok / "rules" / GROK_FILE
    if not target.is_symlink() and not target.exists():
        return Step("Grok", "absent", target), None
    if _under_symlink(target.parent, grok):
        return Step("Grok", "skipped", target, SYMLINK), mine
    if target.is_symlink():
        if not (_resolved(target) == rules or (mine and mine["mode"] == "link")):
            return Step("Grok", "skipped", target, NOT_LINKS), None
    else:
        if not (mine and mine["mode"] == "copy"):
            return Step("Grok", "skipped", target, NOT_LINKS), None
        try:
            if _digest(target.read_bytes()) != mine.get("hash"):
                return Step("Grok", "skipped", target, CHANGED), mine
        except OSError:
            return Step("Grok", "skipped", target, GROK_UNSAFE), mine
    if dry_run:
        return Step("Grok", "would remove", target), None
    try:
        target.unlink()
    except OSError:
        return Step("Grok", "skipped", target, GROK_UNSAFE), mine
    if mine and mine.get("made_dir") is True and not target.parent.is_symlink():
        try:
            target.parent.rmdir()  # only an empty folder goes
        except OSError:
            pass
    return Step("Grok", "removed", target), None


def _check_grok(home: Path, rules: Path) -> Step:
    grok = _grok_home(home)
    target = grok / "rules" / GROK_FILE
    if not grok.is_dir():
        return Step("Grok", "skipped", grok, GROK_ABSENT)
    if target.is_symlink():
        status = "present" if _resolved(target) == rules else "differs"
        return Step("Grok", status, target, f"-> {_resolved(target)}")
    if target.exists():
        try:  # present only as the copy link would write now: not edited, not out of date
            same = target.read_bytes() == _grok_copy(rules)
        except (OSError, UnicodeDecodeError):
            same = False
        return Step("Grok", "present" if same else "differs", target)
    return Step("Grok", "absent", target)


def _link_paths() -> tuple[set[str], set[str]]:
    """The files link makes that are faildex's own copies (deleted again on --remove when
    they are still faildex's), and their folders."""
    files = {
        ".claude/skills/faildex/SKILL.md",
        ".codex/skills/faildex/SKILL.md",
        ".cursor/skills/faildex/SKILL.md",
        ".gemini/config/plugins/faildex-rules/plugin.json",
        ".gemini/config/plugins/faildex-rules/mcp_config.json",
        ".gemini/config/plugins/faildex-rules/rules/AGENTS.md",
        ".gemini/config/plugins/faildex-rules/skills/faildex/SKILL.md",
    }
    dirs = {p.as_posix() for name in files for p in Path(name).parents if p != Path(".")}
    return files, dirs


# Settings files an earlier faildex link recorded as made by it, to delete them again;
# link no longer deletes a settings file, so these are accepted in a record and dropped.
_FORMER = {".claude/CLAUDE.md", ".claude/settings.json", ".codex/hooks.json", ".cursor/hooks.json"}
# The hooks files whose backups link records (`agent_hooks.prune_backups`).
HOOK_FILES = (".claude/settings.json", ".codex/hooks.json", ".cursor/hooks.json")
_HOOK_AGENT = {".claude": "Claude Code", ".codex": "Codex", ".cursor": "Cursor"}


def _recorded_backups(owned: dict | None, rel: str) -> list:
    found = (owned or {}).get("backups", {}).get(rel, [])
    return list(found) if isinstance(found, list) else []


def _ownership(home: Path) -> dict[str, list[str]] | None:
    state = home / ".faildex-link.json"
    if not state.exists() and not state.is_symlink():
        return None
    if state.is_symlink():
        raise ValueError("faildex link ownership file must not be a symlink")
    data = json.loads(state.read_text(encoding="utf-8"))
    files, dirs = _link_paths()
    former_dirs = {p.as_posix() for name in _FORMER for p in Path(name).parents if p != Path(".")}
    if not isinstance(data, dict) or any(
        not isinstance(data.get(key), list)
        or any(not isinstance(name, str) or name not in allowed for name in data[key])
        for key, allowed in (("files", files | _FORMER), ("dirs", dirs | former_dirs))
    ):
        raise ValueError("invalid faildex link ownership file")
    off = data.get("hooks_off", [])
    if not isinstance(off, list) or any(name not in HOOK_AGENTS for name in off):
        raise ValueError("invalid faildex link ownership file")
    joined = data.get("joined")
    if joined is not None and not (
        isinstance(joined, dict)
        and isinstance(joined.get("line"), str)
        and joined.get("end") in ("\n", "\r\n")
    ):
        raise ValueError("invalid faildex link ownership file")
    kept = data.get("backups", {})
    if not isinstance(kept, dict) or any(rel not in HOOK_FILES for rel in kept):
        raise ValueError("invalid faildex link ownership file")
    hashes = data.get("hashes", {})
    if not isinstance(hashes, dict) or any(
        rel not in files or not isinstance(value, str) for rel, value in hashes.items()
    ):
        raise ValueError("invalid faildex link ownership file")
    if "mcp_server" in data and not isinstance(data["mcp_server"], dict):
        raise ValueError("invalid faildex link ownership file")
    if "gates" in data and data["gates"] is not False:
        raise ValueError("invalid faildex link ownership file")
    allow = data.get(ALLOW_KEY, [])
    if not isinstance(allow, list) or any(not isinstance(rule, str) for rule in allow):
        raise ValueError("invalid faildex link ownership file")
    grok = data.get("grok")
    grok_entries = grok if isinstance(grok, list) and grok else [grok]
    if grok is not None and not all(
        isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and entry.get("mode") in ("link", "copy")
        and (entry["mode"] == "link" or isinstance(entry.get("hash"), str))
        and entry.get("made_dir", True) is True
        for entry in grok_entries
    ):
        raise ValueError("invalid faildex link ownership file")
    # Former settings files are not link's to delete; each backup record is checked
    # entry by entry when pruning, and one that does not hold is simply not used.
    data["files"] = [name for name in data["files"] if name in files]
    data["dirs"] = [name for name in data["dirs"] if name in dirs]
    return data


def _install_skill(agent: str, folder: Path, dry_run: bool, home: Path) -> Step:
    """Copy the shipped skill, preserving other skills and user symlinks."""
    dest = folder / "SKILL.md"
    if _symlink_path(dest, home):
        return Step(agent, "skipped", dest, "a symlink is there; left alone", "skill")
    text = skill_source().read_text(encoding="utf-8")
    try:
        current = dest.read_text(encoding="utf-8") if dest.exists() else None
    except (OSError, UnicodeDecodeError):
        return Step(agent, "skipped", dest, SKILL_UNREADABLE, "skill")
    if current == text:
        return Step(agent, "already", dest, what="skill")
    if dest.exists() and not _is_faildex_skill(dest):
        return Step(agent, "skipped", dest, "a different skill is there; not replaced", "skill")
    if dry_run:
        return Step(agent, "would install", dest, what="skill")
    status = "updated" if dest.exists() else "installed"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    except OSError:
        return Step(agent, "skipped", dest, SKILL_UNSAFE, "skill")
    return Step(agent, status, dest, what="skill")


def _remove_file(path: Path, home: Path, owned: dict[str, list[str]] | None) -> bool:
    if owned is None or _symlink_path(path.parent, home):
        return False
    if path.relative_to(home).as_posix() not in owned["files"]:
        return False
    path.unlink()
    return True


def _remove_skill(
    agent: str,
    folder: Path,
    dry_run: bool,
    home: Path,
    owned: dict[str, list[str]] | None,
    program: str = "faildex",
    rules: Path = Path("rules.md"),
) -> Step:
    dest = folder / "SKILL.md"
    if _symlink_path(dest, home):
        return Step(agent, "skipped", dest, "a symlink is there; left alone", "skill")
    if not dest.exists():
        return Step(agent, "absent", dest, what="skill")
    if (
        owned is None
        or dest.relative_to(home).as_posix() not in owned["files"]
        or not _is_faildex_skill(dest)
    ):
        return Step(agent, "skipped", dest, "not installed by faildex; left alone", "skill")
    if not _as_written(dest, home, rules, program, owned):
        return Step(agent, "would leave" if dry_run else "left", dest, CHANGED, "skill")
    if dry_run:
        return Step(agent, "would remove", dest, what="skill")
    try:
        _remove_file(dest, home, owned)
    except OSError:
        return Step(agent, "skipped", dest, SKILL_UNSAFE, "skill")
    return Step(agent, "removed", dest, what="skill")


def _manifest_text(rules: Path) -> str:
    return (
        json.dumps(
            {
                "name": PLUGIN,
                "version": "1.1.0",
                "description": f"faildex for Antigravity: approved rules (in {rules}) and the faildex skill.",
            },
            indent=2,
        )
        + "\n"
    )


def _mcp_server(program: str) -> dict:
    return {"command": program, "args": ["mcp"]}


def _mcp_text(program: str) -> str:
    return json.dumps({"mcpServers": {"faildex": _mcp_server(program)}}, indent=2) + "\n"


def _write_manifest(plugin: Path, rules: Path) -> None:
    plugin.mkdir(parents=True, exist_ok=True)
    if (plugin / "plugin.json").exists():
        return
    (plugin / "plugin.json").write_text(_manifest_text(rules), encoding="utf-8")


# The rules copy, the manifest and the MCP config of the Antigravity plugin, as paths
# relative to home.
_AGENTS_COPY = ".gemini/config/plugins/faildex-rules/rules/AGENTS.md"
_MANIFEST = ".gemini/config/plugins/faildex-rules/plugin.json"
_MCP = ".gemini/config/plugins/faildex-rules/mcp_config.json"


def _written(text: str) -> bytes:
    """The bytes `Path.write_text(text, encoding="utf-8")` puts on disk on this system."""
    return text.replace("\n", os.linesep).encode("utf-8")


def _expected(rel: str, rules: Path, program: str, home: Path | None = None) -> bytes | None:
    """What this faildex writes at `rel` (relative to home) with this rules file, or None.
    Antigravity's copy is of its own rules (`ruleviews.agent_rules`) once there are any."""
    if rel.endswith("/skills/faildex/SKILL.md"):
        return _written(skill_source().read_text(encoding="utf-8"))
    if rel == _AGENTS_COPY:
        from faildex.ruleviews import agent_rules

        source = agent_rules(rules, "antigravity", home)
        try:
            return _written(COPY.format(source) + source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return None
    if rel == _MANIFEST:
        return _written(_manifest_text(rules))
    if rel == _MCP:
        return _written(_mcp_text(program))
    return None


def _digest(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _as_written(path: Path, home: Path, rules: Path, program: str, owned: dict | None) -> bool:
    """Whether the whole file at `path` may go: its bytes are what this faildex writes there
    with this rules file, or match the SHA-256 link recorded when it wrote the file. No
    structure, pattern, marker or prefix counts: only the bytes."""
    try:
        data = path.read_bytes()
    except OSError:
        return False
    rel = path.relative_to(home).as_posix()
    return data == _expected(rel, rules, program, home) or (owned or {}).get("hashes", {}).get(
        rel
    ) == _digest(data)


def _install_mcp(plugin: Path, program: str, dry_run: bool, home: Path) -> Step:
    """The plugin's MCP server: `faildex mcp`, started by `program` (see `hook_program`)."""
    dest = plugin / MCP_CONFIG
    if _symlink_path(dest, home):
        return Step("Antigravity", "skipped", dest, "a symlink is there; left alone", "mcp")
    text = _mcp_text(program)
    try:
        if dest.exists() and dest.read_text(encoding="utf-8") == text:
            return Step("Antigravity", "already", dest, what="mcp")
    except (OSError, UnicodeDecodeError):
        return Step("Antigravity", "skipped", dest, PLUGIN_UNSAFE, "mcp")
    if dry_run:
        return Step(
            "Antigravity", "would update" if dest.exists() else "would install", dest, what="mcp"
        )
    status = "updated" if dest.exists() else "installed"
    try:
        plugin.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    except OSError:
        return Step("Antigravity", "skipped", dest, PLUGIN_UNSAFE, "mcp")
    return Step("Antigravity", status, dest, what="mcp")


def _off(step: Step, note: str) -> Step:
    """A hooks step for an agent whose hooks are off: what was taken out, else "off"."""
    if step.status in ("removed", "would remove"):
        return Step(step.agent, step.status, step.where, note, step.what)
    if step.status == "skipped":
        return step
    return Step(step.agent, "off", step.where, note, step.what)


def _is_copy(target: Path, rules: Path) -> bool:
    try:
        return target.read_text(encoding="utf-8").startswith(COPY.format(rules))
    except (OSError, UnicodeDecodeError):
        return False


ALLOW_KEY = "claude_allow"  # in ~/.faildex-link.json: the permission rules link added
ASKS_LINK = (
    "~/.faildex/asks is a symbolic link; no permission rules for it, so Claude Code asks"
    " before the agent writes a requirement list"
)
ALLOW_UNDONE = (
    "could not write ~/.faildex-link.json; the permission rules this link added were"
    " taken out again"
)
ALLOW_STUCK = (
    "could not write ~/.faildex-link.json nor take out the permission rules this link"
    " added; remove the Edit and Read rules for ~/.faildex/asks from permissions.allow"
)
_RULE_UNSAFE = re.compile(r"[*?\[\]\\\n\r]")


def _rule_path(path: str) -> str | None:
    """`path` as an absolute Claude Code rule path (`//…`, contract K9): POSIX form, a
    Windows drive as `/c/…`, as Claude Code normalizes paths before matching. None for a
    path a gitignore pattern cannot spell as it is (glob characters, a network path)."""
    text = path.replace("\\", "/")
    drive = re.match(r"([A-Za-z]):/(.*)\Z", text, re.DOTALL)
    if drive:
        text = f"/{drive.group(1).lower()}/{drive.group(2)}"
    if not text.startswith("/") or text.startswith("//") or _RULE_UNSAFE.search(text):
        return None
    if not text.strip("/") or (drive and not drive.group(2).strip("/")):
        return None  # the root of the file system or of a drive: never a rule for all of it
    return "/" + text.rstrip("/") + "/**"


def asks_folder(home: Path) -> Path:
    from faildex import asks, repeat

    return repeat.faildex_home(home) / asks.ASKS_DIR


def asks_linked(home: Path) -> bool:
    """Whether the requirement list folder is not a folder of its own: a symlink itself
    (to `/`, the home, ~/.faildex or anywhere else), or, resolved, the home or a folder
    holding it. An allow rule there would let the agent write more than its lists; the
    folder above it may be a symlink (~/.faildex kept elsewhere)."""
    folder = asks_folder(home)
    if folder.is_symlink():
        return True
    resolved = Path(os.path.realpath(folder))
    for place in {Path(os.path.abspath(home)), Path(os.path.realpath(home))}:
        if place == resolved or resolved in place.parents:
            return True
    return False


def asks_rules(home: Path) -> list[str]:
    """The permission rules that let Claude Code read and write the requirement lists
    (`~/.faildex/asks`, asks.py) without asking: Edit (which covers Write) and Read, on
    the folder as the hook names it and, when a symlink leads there, as it resolves too
    (an allow rule holds only when both match). None when the folder is a symlink or
    holds the home (`asks_linked`)."""
    if asks_linked(home):
        return []
    folder = asks_folder(home)
    named, resolved = _rule_path(str(folder)), _rule_path(os.path.realpath(folder))
    paths = dict.fromkeys(path for path in (named, resolved) if path)
    return [f"{tool}({path})" for path in paths for tool in ("Edit", "Read")]


def _claude_hook(
    home: Path,
    remove: bool,
    dry_run: bool,
    owned: dict[str, list[str]] | None = None,
    program: str = "faildex",
    adopt: bool = False,
    refresh_every: int | None = None,
    found: list | None = None,
    made: list | None = None,
    gates: bool = True,
    allow_made: list | None = None,
) -> Step:
    """faildex's PostToolUseFailure hook in ~/.claude/settings.json (`configure_claude`),
    with its PostToolBatch hook and, with `gates`, its UserPromptSubmit and Stop hooks
    and the rules that let the agent write its requirement list (`asks_rules`; without
    `gates`, link's own hooks and rules there go); the file itself stays, whatever is
    left in it. `allow_made` gets the rules link owns afterwards."""
    from faildex.agent_hooks import BATCH_EVENT, GATE_EVENTS, configure_claude

    settings = home / ".claude" / "settings.json"
    if _symlink_path(settings, home):
        return Step(
            "Claude Code", "skipped", settings, "settings.json is a symlink; left alone", "hooks"
        )
    names = [event for event, _ in GATE_EVENTS]
    status, note = configure_claude(
        settings,
        remove,
        dry_run,
        program,
        adopt,
        refresh_every,
        found,
        made=made,
        events=[BATCH_EVENT[0]] + (names if gates else []),
        gone=[] if gates else names,
        allow=asks_rules(home) if gates and not remove else (),
        allow_owned=(owned or {}).get(ALLOW_KEY, []),
        allow_made=allow_made,
    )
    return Step("Claude Code", status, settings, note, "hooks")


def _program_file(word: str) -> str | None:
    """The real file a hook's program word runs: the path itself, or what PATH finds for a
    bare name; None when there is none."""
    import os
    import shutil

    path = word if os.path.isabs(word) else shutil.which(word)
    return os.path.realpath(path) if path and os.path.isfile(path) else None


def program_note(word: str, program: str) -> str:
    """What is wrong with the faildex a hook starts (`word`), as a note to append, or ""
    when nothing is: it does not exist, or it is not the faildex that runs link (`program`).
    A bare name is looked up on PATH, and both are compared as the real files they are, so
    `faildex` that PATH finds as this faildex is not flagged."""
    from faildex.i18n import t

    found = _program_file(word)
    if found is None:
        return t("link.note.program_missing", path=word)
    if word == program or found == _program_file(program):
        return ""
    return t("link.note.program_other", path=word, current=program)


def found_note(found, program: str) -> str:
    """The note on a faildex hook link leaves as it is (`agent_hooks.Found`)."""
    from faildex.i18n import t

    if found.reason == "old_event":
        return t("link.note.old_event", event=found.event, command=found.command)
    where = program_note(found.program, program)
    if found.reason == "not_kept":
        options = ", ".join(found.not_kept)
        note = t("link.note.not_kept", options=options, command=found.command) + where
    elif found.reason == "several":
        note = t("link.note.several", command=found.command) + where + t("link.note.several_tail")
    else:
        note = t("link.note.unmanaged", command=found.command) + where
        if found.reason == "conflict":
            note += t("link.note.conflict_tail")
        elif found.reason == "pre_differs":
            note = t("link.note.pre_differs", command=found.command) + where
        elif found.reason == "hand":
            note += t("link.note.adopt")
    return f"{found.event}: {note}"


def _left(agent: str, path: Path, found: list, program: str) -> list[Step]:
    return [Step(agent, "not managed", path, found_note(item, program), "hooks") for item in found]


def _prune(home: Path, recorded: dict[str, list]) -> tuple[dict[str, list], list[Step]]:
    """Keep only the newest backups link made and recorded of each hooks file, deleting
    only those whose identity still holds (`prune_backups`): (the records to keep, a
    "skipped" step for each backup that could not be deleted)."""
    from faildex.agent_hooks import prune_backups

    kept, steps = {}, []
    for rel in HOOK_FILES:
        path = home / rel
        if path.parent.is_dir() and not _symlink_path(path.parent, home):
            entries, failed = prune_backups(path, recorded.get(rel, []))
            if entries:
                kept[rel] = entries
            agent = _HOOK_AGENT[rel.split("/")[0]]
            steps += [
                Step(agent, "skipped", path.with_name(name), BACKUP_UNDELETABLE, "hooks")
                for name in failed
            ]
    return kept, steps


def link(
    rules: Path,
    home: Path | None = None,
    dry_run: bool = False,
    program: str = "faildex",
    hooks_off: Iterable[str] | None = None,
    adopt: bool = False,
    refresh_every: int | None = None,
    gates: bool | None = None,
) -> list[Step]:
    """Wire faildex into every agent found under `home`; hooks and the Antigravity MCP
    server start `program` (`faildex` by name, or the path `hook_program` gives).

    Claude Code gets the hook after a failed call (PostToolUseFailure, PostToolBatch) and,
    unless `gates` is False, the Stop gate's hooks (UserPromptSubmit, Stop) in its user
    settings, so the gates run in every project and outside any. `gates` None keeps what
    the last link chose (`"gates": false` in `~/.faildex-link.json`).

    A faildex hook an earlier `faildex link` wrote is brought up to date, its --store,
    --log and --refresh-every kept; one written by hand, or with other options, stays and
    gets a "not managed" step saying why. `adopt` takes hand-written ones over too;
    `refresh_every` gives the Claude Code hook `--refresh-every N`. Afterwards only the
    newest BACKUPS_KEPT backups link made of each hooks file are kept.

    `hooks_off` names the agents (of HOOK_AGENTS) that get no faildex hook: the faildex
    hooks link wrote in their files are taken out, any other hook kept, and the choice is
    kept in `~/.faildex-link.json`, so a later link with `hooks_off=None` follows it; an
    empty set turns them all on."""
    home = home or Path.home()
    rules = rules.expanduser().resolve()
    owned = _ownership(home)
    off = set((owned or {}).get("hooks_off", []) if hooks_off is None else hooks_off)
    gates_off = (owned or {}).get("gates") is False if gates is None else not gates
    if not off <= set(HOOK_AGENTS):
        raise ValueError(f"no faildex hooks for {', '.join(sorted(off - set(HOOK_AGENTS)))}")
    files, dirs = _link_paths()
    before = {name for name in files | dirs if (home / name).exists() or (home / name).is_symlink()}
    steps: list[Step] = []
    made: dict[str, list[str]] = {}  # hooks file -> backups link made of it in this run
    # The line end link put before its import line in a CLAUDE.md that had none at its end.
    joined = (owned or {}).get("joined")
    if not rules.exists() and not dry_run:
        rules.parent.mkdir(parents=True, exist_ok=True)
        rules.write_text(HEADER, encoding="utf-8")
    from faildex import ruleviews

    if not dry_run:
        try:
            ruleviews.refresh_views(rules, home)
        except OSError:
            pass  # Antigravity keeps the copy it has, or the rules file itself
    # Antigravity's own copy of the rules once approved rules are recorded (plan F2).
    ag = ruleviews.agent_rules(rules, "antigravity", home)

    # Claude Code: one import line.
    claude = _claude_md(home)
    line = f"@{rules}"
    try:
        text = _read_kept(claude) if claude.exists() and not _symlink_path(claude, home) else ""
        unreadable = False
    except (OSError, UnicodeDecodeError):
        text, unreadable = "", True
    if _symlink_path(claude, home):
        steps.append(Step("Claude Code", "skipped", claude, "a symlink is there; left alone"))
    elif unreadable:
        steps.append(Step("Claude Code", "skipped", claude, CLAUDE_MD_UNREADABLE))
    elif line in text.splitlines():
        steps.append(Step("Claude Code", "already", claude, line))
    elif _read_only(claude):  # before dry_run, so that a dry run says what a run would do
        steps.append(Step("Claude Code", "skipped", claude, CLAUDE_MD_READ_ONLY))
    elif dry_run:
        steps.append(Step("Claude Code", "would link", claude, line))
    else:
        try:
            claude.parent.mkdir(parents=True, exist_ok=True)
            # The file's own line end (CRLF if it has any), and newline="" so that
            # nothing is translated on the way: the user's lines stay as they are.
            end = "\r\n" if "\r\n" in text else "\n" if text else os.linesep
            apart = "" if not text or text.endswith("\n") else end
            with claude.open("a", encoding="utf-8", newline="") as out:
                out.write(apart + line + end)
            # Recorded, so that --remove gives the file back as it was; none was added
            # when the file already ended with a line end, so an older record goes.
            joined = {"line": line, "end": apart} if apart else None
            steps.append(Step("Claude Code", "linked", claude, line))
        except OSError:
            steps.append(Step("Claude Code", "skipped", claude, _claude_md_note(claude)))
    steps.append(
        _install_skill("Claude Code", home / ".claude" / "skills" / "faildex", dry_run, home)
    )
    allowed = list((owned or {}).get(ALLOW_KEY, []))  # what link owns, until a write says
    if "claude" in off:
        found = []
        step = _claude_hook(
            home,
            True,
            dry_run,
            owned,
            found=found,
            made=made.setdefault(HOOK_FILES[0], []),
            allow_made=allowed,
        )
        steps.append(_off(step, CLAUDE_OFF))
        steps += _left("Claude Code", step.where, found, program)
    else:
        found: list = []
        step = _claude_hook(
            home,
            False,
            dry_run,
            owned,
            program,
            adopt,
            refresh_every,
            found,
            made=made.setdefault(HOOK_FILES[0], []),
            gates=not gates_off,
            allow_made=allowed,
        )
        steps.append(step)
        steps += _left("Claude Code", step.where, found, program)
        if not gates_off and step.status != "skipped" and asks_linked(home):
            steps.append(Step("Claude Code", "skipped", asks_folder(home), ASKS_LINK, "allow"))

    # Antigravity: a plugin whose rules file is a link to ours (its own copy, `ag`).
    plugin = _plugin(home)
    target = plugin / "rules" / "AGENTS.md"
    target_rel = target.relative_to(home).as_posix()
    target_owned = owned is not None and target_rel in owned["files"]
    if not _has_antigravity(home):
        steps.append(
            Step(
                "Antigravity",
                "skipped",
                plugin,
                "Antigravity is not installed (no antigravity, antigravity-cli or config folder in ~/.gemini)",
            )
        )
    elif _symlink_path(plugin, home) or (plugin / "plugin.json").is_symlink():
        steps.append(Step("Antigravity", "skipped", plugin, "a symlink is there; left alone"))
    elif plugin.exists() and not _ours(plugin):
        steps.append(
            Step("Antigravity", "skipped", plugin, "a different plugin already uses this folder")
        )
    elif _symlink_path(target.parent, home):
        steps.append(Step("Antigravity", "skipped", target, "a symlink is there; left alone"))
    elif target.is_symlink() and _resolved(target) == ag:
        steps.append(Step("Antigravity", "already", target, f"-> {ag}"))
    elif target.is_symlink() and not target_owned and _resolved(target) not in (rules, ag):
        # A link to the rules file itself is an earlier link's: it moves to the copy.
        steps.append(Step("Antigravity", "skipped", target, "a symlink is there; left alone"))
    elif (
        not target.is_symlink()
        and target.exists()
        and not (_is_copy(target, ag) or _is_copy(target, rules))
    ):
        steps.append(
            Step("Antigravity", "skipped", target, "a regular file is there; not replaced")
        )
    elif dry_run:
        status = "would update" if target.is_symlink() else "would link"
        steps.append(Step("Antigravity", status, target, f"-> {ag}"))
    else:
        try:
            updating = target.is_symlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_manifest(plugin, rules)
            if updating:
                target.unlink()
            copied = target.exists()
            if not copied:
                try:
                    target.symlink_to(ag)
                except OSError:
                    copied = True
            if copied:
                target.write_text(
                    COPY.format(ag) + ag.read_text(encoding="utf-8"), encoding="utf-8"
                )
                steps.append(
                    Step(
                        "Antigravity",
                        "copied",
                        target,
                        "rules copy; run faildex link again after approving rules",
                    )
                )
            else:
                status = "updated" if updating else "linked"
                steps.append(Step("Antigravity", status, target, f"-> {ag}"))
            # A symlink link replaced (an earlier link's, to the rules file) is now the one
            # link made: link's own, so `--remove` takes it out and a later link may change
            # it. A file that was there before link stays the user's, as ever.
            if updating:
                before.discard(target_rel)
        except OSError:
            steps.append(Step("Antigravity", "skipped", target, PLUGIN_UNSAFE))

    if (
        _has_antigravity(home)
        and not _symlink_path(plugin, home)
        and not (plugin / "plugin.json").is_symlink()
        and (not plugin.exists() or _ours(plugin))
    ):
        try:
            if not dry_run and not (plugin / "plugin.json").exists():
                _write_manifest(plugin, rules)
        except OSError:
            steps.append(Step("Antigravity", "skipped", plugin / "plugin.json", PLUGIN_UNSAFE))
        else:
            steps.append(
                _install_skill("Antigravity", plugin / "skills" / "faildex", dry_run, home)
            )
            steps.append(_install_mcp(plugin, program, dry_run, home))

    # Grok Build: a link to the rules among its global rules.
    step, grok_entry = _link_grok(home, rules, dry_run, owned)
    steps.append(step)

    from faildex.agent_hooks import configure

    for agent, folder in (("Codex", ".codex"), ("Cursor", ".cursor")):
        if (home / folder).is_dir() and not _symlink_path(home / folder, home):
            path = home / folder / "hooks.json"
            rel = f"{folder}/hooks.json"
            if agent.lower() in off:
                found = []
                status, note = configure(
                    agent.lower(),
                    path,
                    rules,
                    True,
                    dry_run,
                    program,
                    found=found,
                    made=made.setdefault(rel, []),
                )
                steps.append(_off(Step(agent, status, path, note, "hooks"), SESSION_OFF))
                steps += _left(agent, path, found, program)
            else:
                found = []
                status, note = configure(
                    agent.lower(),
                    path,
                    rules,
                    False,
                    dry_run,
                    program,
                    adopt,
                    found,
                    made=made.setdefault(rel, []),
                )
                if agent == "Cursor" and status != "skipped" and _cursor_ignores(path):
                    note = CURSOR_URL
                steps.append(Step(agent, status, path, note, "hooks"))
                steps += _left(agent, path, found, program)
    if (home / ".codex").is_dir():
        steps.append(_install_skill("Codex", home / ".codex" / "skills" / "faildex", dry_run, home))
    if (home / ".cursor").is_dir():
        steps.append(
            _install_skill("Cursor", home / ".cursor" / "skills" / "faildex", dry_run, home)
        )
    if not dry_run:
        record, failed = _record(home, owned, files, dirs, before, made)
        steps += failed
        record.update(_hashes(home, owned, record["files"], rules, program))
        if joined and joined["line"] == line:
            record["joined"] = joined
        if off:
            record["hooks_off"] = sorted(off)
        if gates_off:
            record["gates"] = False
        if grok_entry:
            record["grok"] = _grok_record(grok_entry)
        if allowed:
            record[ALLOW_KEY] = allowed
        state = home / ".faildex-link.json"
        try:
            state.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        except OSError:
            steps.append(Step("faildex", "skipped", state, RECORD_UNSAFE, "record"))
            added = [rule for rule in allowed if rule not in (owned or {}).get(ALLOW_KEY, [])]
            if added:  # unrecorded, a later run would take them for the user's: undo them
                steps.append(_take_back(home, added))
    return steps


def _take_back(home: Path, rules: list[str]) -> Step:
    """Take the permission rules this link just added (`rules`) out of Claude Code's
    settings again, when ~/.faildex-link.json could not record them."""
    from faildex.agent_hooks import drop_rules

    settings = home / ".claude" / "settings.json"
    note = ALLOW_UNDONE if drop_rules(settings, rules) else ALLOW_STUCK
    return Step("Claude Code", "removed" if note == ALLOW_UNDONE else "skipped", settings, note, "allow")


def _there(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _hashes(home: Path, owned: dict | None, names: list[str], rules: Path, program: str) -> dict:
    """The SHA-256 of each copy of faildex's that is, right now, what this link writes there
    (the bytes `_expected` gives), so that --remove can tell it later whatever --rules it
    is given; a copy that is not keeps the digest recorded before, if any. With the MCP
    config, the server entry this link writes."""
    old = (owned or {}).get("hashes", {})
    hashes = {}
    for rel in names:
        path = home / rel
        if path.is_symlink() or not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if data == _expected(rel, rules, program, home):
            hashes[rel] = _digest(data)
        elif rel in old:
            hashes[rel] = old[rel]
    found = {"hashes": hashes} if hashes else {}
    if _MCP in hashes and hashes[_MCP] == _digest(_expected(_MCP, rules, program) or b""):
        found["mcp_server"] = _mcp_server(program)
    elif (owned or {}).get("mcp_server") and _MCP in names:
        found["mcp_server"] = owned["mcp_server"]
    return found


def _record(home, owned, files, dirs, before, made) -> tuple[dict, list[Step]]:
    """What link made of faildex's own copies, as it is now (only paths still there), and
    the backups link made of each hooks file, pruned to the newest three: (the record,
    a step for each backup that could not be deleted)."""
    owned = owned or {}
    record = {
        key: sorted(
            name for name in set(owned.get(key, [])) | (paths - before) if _there(home / name)
        )
        for key, paths in (("files", files), ("dirs", dirs))
    }
    record["backups"], failed = _prune(
        home, {rel: _recorded_backups(owned, rel) + made.get(rel, []) for rel in HOOK_FILES}
    )
    return record, failed


def unlink(
    rules: Path, home: Path | None = None, dry_run: bool = False, program: str = "faildex"
) -> list[Step]:
    """Take out what `faildex link` put in: faildex's entries in the settings files and
    faildex's own copies (the skill, the Antigravity plugin, while they are still
    faildex's). Settings files and backups always stay, emptied of faildex, and a
    "left" or "backups kept" step says what is left. A faildex hook link did not write
    stays, with a "not managed" step (`program` is the faildex those steps compare its
    program with)."""
    home = home or Path.home()
    rules = rules.expanduser().resolve()
    owned = _ownership(home)
    steps: list[Step] = []
    from faildex.agent_hooks import configure

    for agent, folder in (("Codex", ".codex"), ("Cursor", ".cursor")):
        path = home / folder / "hooks.json"
        if path.exists() and not _symlink_path(path.parent, home):
            found = []
            status, note = configure(agent.lower(), path, rules, True, dry_run, found=found)
            steps.append(Step(agent, status, path, note, "hooks"))
            steps += _left(agent, path, found, program)
            if not dry_run and status != "skipped" and not path.is_symlink():
                steps += _what_is_left(agent, path)

    claude = _claude_md(home)
    line = f"@{rules}"
    try:
        lines = (
            _read_kept(claude).splitlines(keepends=True)
            if claude.exists() and not _symlink_path(claude, home)
            else []
        )
        unreadable = False
    except (OSError, UnicodeDecodeError):
        lines, unreadable = [], True
    kept = [x for x in lines if x.rstrip("\r\n") != line]
    if unreadable:
        steps.append(Step("Claude Code", "skipped", claude, CLAUDE_MD_UNREADABLE))
    elif len(kept) == len(lines):
        steps.append(Step("Claude Code", "absent", claude))
    elif _read_only(claude):  # before dry_run, so that a dry run says what a run would do
        steps.append(Step("Claude Code", "skipped", claude, CLAUDE_MD_READ_ONLY))
    elif dry_run:
        steps.append(Step("Claude Code", "would remove", claude, line))
    else:
        leftover = "".join(kept)
        joined = (owned or {}).get("joined")
        if (
            joined
            and joined["line"] == line
            and lines[-1].rstrip("\r\n") == line
            and leftover.endswith(joined["end"])
        ):
            leftover = leftover[: -len(joined["end"])]  # the line end link added goes too
        try:
            with claude.open("w", encoding="utf-8", newline="") as out:
                out.write(leftover)
            steps.append(Step("Claude Code", "removed", claude, line))
            if not leftover:
                steps.append(Step("Claude Code", "left", claude, CLAUDE_MD_EMPTY))
        except OSError:
            steps.append(Step("Claude Code", "skipped", claude, _claude_md_note(claude)))

    found = []
    allowed = list((owned or {}).get(ALLOW_KEY, []))
    step = _claude_hook(home, True, dry_run, owned, found=found, allow_made=allowed)
    steps.append(step)
    steps += _left("Claude Code", step.where, found, program)
    if not dry_run and step.status != "skipped" and not step.where.is_symlink():
        steps += _what_is_left("Claude Code", step.where)
    steps.append(
        _remove_skill(
            "Claude Code",
            home / ".claude" / "skills" / "faildex",
            dry_run,
            home,
            owned,
            program,
            rules,
        )
    )
    steps.append(
        _remove_skill(
            "Codex", home / ".codex" / "skills" / "faildex", dry_run, home, owned, program, rules
        )
    )
    steps.append(
        _remove_skill(
            "Cursor", home / ".cursor" / "skills" / "faildex", dry_run, home, owned, program, rules
        )
    )

    step, grok_kept = _unlink_grok(home, rules, dry_run, owned)
    steps.append(step)

    plugin = _plugin(home)
    if not plugin.exists():
        steps.append(Step("Antigravity", "absent", plugin))
    elif owned is None or _symlink_path(plugin, home) or not _ours(plugin):
        steps.append(Step("Antigravity", "skipped", plugin, "not a faildex plugin; left alone"))
    else:
        steps += _remove_plugin(plugin, home, rules, program, owned, dry_run)
    if not dry_run and owned is not None:
        for name in sorted(owned["dirs"], key=lambda name: len(Path(name).parts), reverse=True):
            folder = home / name
            if not _symlink_path(folder, home):
                try:
                    folder.rmdir()
                except OSError:
                    pass  # A user file added after link keeps its containing folders.
        _keep_skipped(home, owned, steps, grok_kept, allowed)
    return steps


def _remove_plugin(
    plugin: Path, home: Path, rules: Path, program: str, owned: dict, dry_run: bool
) -> list[Step]:
    """faildex's Antigravity plugin out: each file goes only while it is as faildex wrote it
    (`_as_written`); mcp_config.json otherwise loses only faildex's server entry
    (`_remove_mcp`). plugin.json goes last, and only when nothing else of the plugin
    stays, so a later --remove still knows the plugin. A dry run judges the same way."""
    steps, left = [], []
    go = "would remove" if dry_run else "removed"
    stay = "would leave" if dry_run else "left"

    def remove(path: Path, what: str = "rules") -> bool:
        """Delete a plugin file link made; anything else stays, as a step in `left`."""
        if path.relative_to(home).as_posix() not in owned["files"]:
            left.append(Step("Antigravity", stay, path, NOT_LINKS, what))
            return False  # there before link, or not recorded: not link's to delete
        if dry_run:
            return True
        try:
            if _remove_file(path, home, owned):
                return True
        except OSError:
            pass
        left.append(Step("Antigravity", "skipped", path, PLUGIN_REMOVE_UNSAFE, what))
        return False

    target = plugin / "rules" / "AGENTS.md"
    if _symlink_path(target.parent, home):
        left.append(Step("Antigravity", "skipped", target, "a symlink is there; left alone"))
    elif target.is_symlink():
        if target.relative_to(home).as_posix() in owned["files"]:
            remove(target)
        else:
            left.append(Step("Antigravity", "skipped", target, "a symlink is there; left alone"))
    elif target.exists():
        if _as_written(target, home, rules, program, owned):
            remove(target)
        else:
            left.append(Step("Antigravity", stay, target, CHANGED))
    skill = _remove_skill(
        "Antigravity", plugin / "skills" / "faildex", dry_run, home, owned, program, rules
    )
    steps.append(skill)
    if skill.status in ("skipped", "left", "would leave"):
        left.append(skill)
    mcp = plugin / MCP_CONFIG
    if mcp.is_symlink():
        left.append(Step("Antigravity", "skipped", mcp, "a symlink is there; left alone", "mcp"))
    elif mcp.exists():
        if _read_only(mcp):  # like any settings file the user locked: not touched at all
            left.append(Step("Antigravity", "skipped", mcp, PLUGIN_READ_ONLY, "mcp"))
        elif _as_written(mcp, home, rules, program, owned):
            remove(mcp, "mcp")
        else:
            left.append(_remove_mcp(mcp, program, owned, dry_run))
    # Any other file in the plugin folder (one the user added) stays, and so the manifest.
    known = {target, plugin / "skills" / "faildex" / "SKILL.md", mcp, plugin / "plugin.json"}
    try:
        others = sorted(p for p in plugin.rglob("*") if not p.is_dir() and p not in known)
    except OSError:
        others = []
    left += [Step("Antigravity", stay, other, NOT_LINKS) for other in others]
    steps += [step for step in left if step is not skill]
    manifest = plugin / "plugin.json"
    if manifest.is_symlink():
        steps.append(Step("Antigravity", "skipped", manifest, "a symlink is there; left alone"))
    elif left:
        steps.append(Step("Antigravity", stay, manifest, MANIFEST_KEPT))
    elif manifest.exists() and not _as_written(manifest, home, rules, program, owned):
        steps.append(Step("Antigravity", stay, manifest, CHANGED))
    elif remove(manifest):
        steps.append(Step("Antigravity", go, plugin, "rules, skill and MCP server"))
    else:
        steps += left
    return steps


def _remove_mcp(path: Path, program: str, owned: dict, dry_run: bool) -> Step:
    """faildex's server entry out of an mcp_config.json that is not as faildex wrote it: only
    when the entry is exactly the one this faildex writes, or the one link recorded. The
    file stays, even with no server left, written whole beside itself and swapped in
    (`rulesfile.write`); on any failure it is as it was. An entry the user changed, or a
    file that is not valid JSON, is not touched."""
    from faildex.rulesfile import write

    stay = "would leave" if dry_run else "left"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Step("Antigravity", stay, path, MCP_INVALID, "mcp")
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    entry = servers.get("faildex") if isinstance(servers, dict) else None
    if entry is None or entry not in (_mcp_server(program), (owned or {}).get("mcp_server")):
        return Step("Antigravity", stay, path, CHANGED, "mcp")
    if _read_only(path):  # the caller checks first; never written through, whoever calls
        return Step("Antigravity", "skipped", path, PLUGIN_READ_ONLY, "mcp")
    if dry_run:
        return Step("Antigravity", stay, path, MCP_OTHERS, "mcp")
    del servers["faildex"]
    try:
        write(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    except (OSError, UnicodeError):
        return Step("Antigravity", "skipped", path, PLUGIN_REMOVE_UNSAFE, "mcp")
    return Step("Antigravity", "left", path, MCP_OTHERS, "mcp")


def _what_is_left(agent: str, path: Path) -> list[Step]:
    """After --remove, what stays of a hooks file: a "left" step when nothing but its empty
    structure remains (delete it by hand if it is not needed), and "backups kept" with
    the number of backups next to it. faildex deletes neither."""
    from faildex.agent_hooks import backups

    steps = []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = None
    if data in ({}, {"hooks": {}}, {"hooks": {}, "version": 1}):
        steps.append(Step(agent, "left", path, LEFT_EMPTY, "hooks"))
    count = len(backups(path))
    if count:
        steps.append(Step(agent, "kept", path, str(count), "hooks"))
    return steps


def _keep_skipped(
    home: Path, owned: dict, steps: list[Step], grok: list | None = None, allowed: list | None = None
) -> None:
    """After --remove, the record keeps only what link made and could not take out (left
    alone, say read-only), the line end link added to CLAUDE.md when that was left
    alone, and the permission rules link added that are still in a settings file left
    alone (`allowed`), so a later --remove can still clean them up; with nothing left,
    the record goes. Backups are not tracked after --remove: they all stay."""
    state = home / ".faildex-link.json"
    skipped = set()
    claude_skipped = any(
        step.status == "skipped" and step.where == _claude_md(home) for step in steps
    )
    joined = owned.get("joined") if claude_skipped else None
    for step in steps:
        try:
            rel = step.where.relative_to(home).as_posix()
        except ValueError:
            continue
        if step.status in ("skipped", "left") and rel in owned["files"] and _there(home / rel):
            skipped.add(rel)
    if _read_only(state):
        steps.append(Step("faildex", "skipped", state, RECORD_UNSAFE, "record"))
        return
    if not skipped and not joined and not grok and not allowed:
        try:
            state.unlink()
        except OSError:
            steps.append(Step("faildex", "skipped", state, RECORD_UNSAFE, "record"))
        return
    record = {
        "files": sorted(skipped),
        "dirs": sorted(
            d
            for d in owned["dirs"]
            if (home / d).is_dir() and any(f.startswith(f"{d}/") for f in skipped)
        ),
    }
    hashes = {rel: h for rel, h in owned.get("hashes", {}).items() if rel in skipped}
    if hashes:
        record["hashes"] = hashes
    if _MCP in skipped and owned.get("mcp_server"):
        record["mcp_server"] = owned["mcp_server"]
    if joined:
        record["joined"] = joined
    if grok:
        record["grok"] = _grok_record(grok)
    if allowed:
        record[ALLOW_KEY] = allowed
    try:
        state.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    except OSError:
        steps.append(Step("faildex", "skipped", state, RECORD_UNSAFE, "record"))


def _check_skill(agent: str, dest: Path) -> Step:
    if not dest.exists():
        return Step(agent, "absent", dest, what="skill")
    if not _is_faildex_skill(dest):
        return Step(agent, "skipped", dest, "a different skill is there; not replaced", "skill")
    try:
        same = dest.read_text(encoding="utf-8") == skill_source().read_text(encoding="utf-8")
    except OSError:
        same = False
    return Step(agent, "present" if same else "differs", dest, what="skill")


def _check_hooks(agent: str, kind: str, path: Path, program: str) -> list[Step]:
    from faildex.agent_hooks import backups, inventory, on_old_matcher

    steps = []
    if kind == "claude" and path.exists() and not path.is_symlink() and on_old_matcher(path):
        steps.append(Step(agent, "differs", path, OLD_MATCHER_NOTE, "hooks"))
    if path.exists() and not path.is_symlink():
        try:
            found = inventory(kind, path, program)
        except (OSError, ValueError, TypeError):
            steps.append(Step(agent, "skipped", path, "could not read it as hooks", "hooks"))
            found = []
        for event, command, left in found:
            if left is None:
                note = f"{event}: {command}" + program_note(command_program(command), program)
                steps.append(Step(agent, "managed", path, note, "hooks"))
            else:
                steps.append(Step(agent, "not managed", path, found_note(left, program), "hooks"))
        if not found and not steps:
            steps.append(Step(agent, "absent", path, what="hooks"))
    elif path.is_symlink():
        steps.append(Step(agent, "skipped", path, "a symlink is there; left alone", "hooks"))
    else:
        steps.append(Step(agent, "absent", path, what="hooks"))
    count = len(backups(path))
    if count:
        steps.append(Step(agent, "backups", path, str(count), "hooks"))
    return steps


def command_program(command: str) -> str:
    from faildex.agent_hooks import _hook_words

    words = _hook_words(command)
    return words[0] if words else command


def check(rules: Path, home: Path | None = None, program: str = "faildex") -> list[Step]:
    """What faildex has put where, for each agent, read only (`faildex link --check`): the
    rules import line, the skills, the hooks (managed by link or not, and whether the
    faildex they start exists and is this one), the Antigravity plugin and its MCP server,
    and how many backups link made of each hooks file. Nothing is written."""
    home = home or Path.home()
    rules = rules.expanduser().resolve()
    steps: list[Step] = []

    claude = _claude_md(home)
    line = f"@{rules}"
    try:
        text = claude.read_text(encoding="utf-8") if claude.is_file() else ""
    except (OSError, UnicodeDecodeError):
        text = ""
    present = line in text.splitlines()
    steps.append(Step("Claude Code", "present" if present else "absent", claude, line))
    steps.append(_check_skill("Claude Code", home / ".claude" / "skills" / "faildex" / "SKILL.md"))
    steps += _check_hooks("Claude Code", "claude", home / ".claude" / "settings.json", program)

    plugin = _plugin(home)
    if not plugin.exists():
        steps.append(Step("Antigravity", "absent", plugin))
    elif not _ours(plugin):
        steps.append(
            Step("Antigravity", "skipped", plugin, "a different plugin already uses this folder")
        )
    else:
        target = plugin / "rules" / "AGENTS.md"
        from faildex.ruleviews import agent_rules

        if target.is_symlink():
            ours = agent_rules(rules, "antigravity", home)
            status = "present" if _resolved(target) == ours else "differs"
            steps.append(Step("Antigravity", status, target, f"-> {_resolved(target)}"))
        elif target.exists():
            # present only as the copy link would write now, byte for byte, as Grok's
            # copy is checked (PR #85 review, K8): not edited, not out of date
            try:
                same = target.read_bytes() == _expected(_AGENTS_COPY, rules, "faildex", home)
            except OSError:
                same = False
            steps.append(Step("Antigravity", "present" if same else "differs", target, "rules copy"))
        else:
            steps.append(Step("Antigravity", "absent", target))
        steps.append(_check_skill("Antigravity", plugin / "skills" / "faildex" / "SKILL.md"))
        mcp = plugin / MCP_CONFIG
        try:
            server = json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"]["faildex"]
            command = " ".join([server["command"], *server.get("args", [])])
            note = command + program_note(server["command"], program)
            steps.append(Step("Antigravity", "present", mcp, note, "mcp"))
        except (OSError, ValueError, KeyError, TypeError):
            steps.append(Step("Antigravity", "absent", mcp, what="mcp"))

    steps.append(_check_grok(home, rules))
    for agent, folder in (("Codex", ".codex"), ("Cursor", ".cursor")):
        if (home / folder).is_dir():
            steps += _check_hooks(agent, agent.lower(), home / folder / "hooks.json", program)
            steps.append(_check_skill(agent, home / folder / "skills" / "faildex" / "SKILL.md"))
    return steps


def render(steps: list[Step], home: Path | None = None) -> str:
    home = home or Path.home()

    import re

    # The home only as a whole path or its start: never `/x/foo` inside `/x/foo-grok`.
    at_home = re.compile(r"(?<![\w./\\-])" + re.escape(str(home)) + r"(?=[\\/]|$|[^\w.-])")

    def short(p: Path) -> str:
        s = str(p)
        return "~" + s[len(str(home)) :] if p == home or p.is_relative_to(home) else s

    from faildex.i18n import CATALOG, DEFAULT, pad, t

    english = CATALOG[DEFAULT]
    notes = {english[key]: key for key in english if key.startswith("link.note.")}

    def word(prefix: str, value: str) -> str:
        key = f"{prefix}.{value}"
        return t(key) if key in english else value

    rows = []
    for step in steps:
        note = t(notes[step.note]) if step.note in notes else step.note
        note = at_home.sub("~", note)
        rows.append(
            f"{pad(step.agent, 12)} {pad(word('link.what', step.what), 6)} "
            f"{pad(word('link.status', step.status), 14)} {short(step.where)}"
            + (f"  ({note})" if note else "")
        )
    return "\n".join(rows)
