# Agent hooks

Run `faildex link` after installing faildex. For Claude Code it adds the hook that
speaks right after a failed tool call (`PostToolUseFailure` with matcher `*`, and
`PostToolBatch` for the file-editing errors that come in no `PostToolUseFailure`; see
[notices after other tools](#notices-after-other-tools)), and the gates' `UserPromptSubmit`
and `Stop` hooks (see [below](#claude-codes-gate-hooks-userpromptsubmit-and-stop)). For
Codex and Cursor it adds one user hook that loads the approved rules when a session
starts. For Grok Build it links the rules into Grok's global rules folder (see
[Grok Build](#grok-build)). It installs no hook that runs before a shell command, for any agent, and
takes out the faildex ones an earlier version's `faildex link` wrote (Codex `PreToolUse`, Cursor
`beforeShellExecution`). It keeps other integrations and makes a timestamped
`<file>.faildex-backup-<number>` copy before changing an existing file and records it in
`~/.faildex-link.json` with its identity (name, device, inode, size and modification
time). It keeps the newest three it recorded of each file, and deletes an older one
only while every part of that identity still holds: a backup someone replaced, a file
merely named like a backup, a symlink, a record without an identity, a file system that
gives no inode number, and backups an earlier faildex made without a record are all
left alone. A backup that cannot be deleted stays recorded and is reported. Invalid JSON, symlinked and read-only hook configurations are skipped
with a message, by `--remove` too. A `CLAUDE.md`, a skill or the Antigravity plugin that cannot be read or written (a
read-only or unreadable file or folder, text that is not UTF-8) is skipped with a message
too, and the other agents are still linked; when `~/.faildex-link.json` cannot be
written, link says so, since `--remove` then does not know what that run made. Repeating the command does not add duplicate entries. `faildex link
--remove` takes out faildex's entries (the hooks link wrote, the `CLAUDE.md` import line,
with the line end link added before it) and faildex's own copies (the skills and the
Antigravity plugin's rules copy, `plugin.json` and `mcp_config.json`). A whole copy goes
only when its bytes are what this faildex writes there with this `--rules`, or match
the SHA-256 link recorded in `~/.faildex-link.json` when it wrote the file; nothing
else (structure, pattern, marker, prefix) counts. Otherwise `mcp_config.json` loses only
faildex's server entry, and only when that entry is exactly the one this faildex writes
(or the one link recorded); the file stays, even with no server left, written whole
beside itself and swapped in. Every other copy stays as it is, listed as `left
(changed by you; left alone)`. `plugin.json` goes last, and only when nothing else of the
plugin stays (no changed copy, no read-only `mcp_config.json`, which is never touched, no
file link did not make or that you added there), so a removal that left something
behind can be run again. `--dry-run`
judges every file the same way (`would remove`, `would leave`). `faildex link` itself
installs and updates the copies as before (it still writes `mcp_config.json` with
faildex's server alone). It deletes no settings file and no
backup: `settings.json`, `hooks.json` and `CLAUDE.md` stay, even when link made them and
nothing else is left in them, and so does every `*.faildex-backup-*`. It lists what is
left (`left`, `backups kept`) so you can delete what you do not need. On Windows the
identity is what `os.lstat` reports, and write permission is the read-only attribute: a
file blocked only by an access control list is reported when the write fails.

Which faildex hooks are link's: every hook an earlier `faildex link` wrote has `--agent`
right after `hook`. Such a hook with no options other than `--store`, `--log` and
`--refresh-every` is link's to update, move or take out; link rewrites it to start this
faildex in the current form, those options kept as written, and drops only an exact copy
of it. This holds for every event link manages, the gate hooks included: a
`faildex hook --agent claude --log ...` you wrote yourself under `Stop` counts as link's,
and `--no-gates` or `--remove` takes it out; leave out `--agent` to keep a hook of your
own. Any other faildex hook is left where it is, in every case (`link`, `--no-hooks`,
`--remove`), and listed as `not managed` with the reason: written by hand, an option
link does not carry over, or a second link hook with other options (both run; keep one
by hand). `faildex link --adopt` takes hand-written hooks over too, keeping those three
options, when that loses nothing: when the hook becomes an exact copy of a link hook
there (same command, other fields and matcher), or the hand-written ones all become the
same command and every link hook there is plain. A plain link hook (no option of its
own, in the shape link writes, as a plain `faildex link` adds for Codex and Cursor beside
a hand-written hook) then makes way for the adopted one; a link hook with options of its
own is never replaced, and both stay, reported. `faildex link
--check` lists what faildex has put where, for each agent, and changes nothing.

`faildex link --no-hooks` links the rules and the skill without these hooks; name
agents to limit it (`--no-hooks cursor`, of `claude`, `codex` and `cursor`). It takes
the faildex hooks link wrote out of those agents' files, keeping any other hook, and records the
choice in `~/.faildex-link.json`, so a later `faildex link` keeps them off until
`faildex link --hooks`; `faildex link --remove` forgets it. Without its hooks, Claude
Code gets no notice after a failed tool call and no gates (the rules and the skill
still load), and Codex and Cursor get no rules at session start (only the skill).

| Agent | File | Hook |
| --- | --- | --- |
| Claude Code | `~/.claude/settings.json` | `PostToolUseFailure` with `*` and `PostToolBatch` → `additionalContext` and `systemMessage`; `UserPromptSubmit` and `Stop` → the gates |
| Codex | `~/.codex/hooks.json` | `SessionStart` → `hookSpecificOutput.additionalContext` |
| Cursor | `~/.cursor/hooks.json` | `sessionStart` → `additional_context` |

A notice right after a failure is out of scope for Codex and Cursor: Cursor has
`postToolUseFailure`, which faildex does not use, and Codex has no failure event.

The rules default to `~/faildex-rules.md`; `faildex link --rules PATH` selects
another file. Re-running `faildex link --rules PATH` retargets an existing
faildex-owned Antigravity rules symlink to the new file (leaving untracked
symlinks and regular files alone); `faildex link --remove` deletes only
faildex-owned links and files. Evidence lines are omitted from session context, and so
are tool rules recorded for other agents only (`~/.faildex/rules-evidence.md`). The generated
command encodes the path as one shell-safe token, so Windows shell differences
and spaces or special characters in home directories do not change its meaning.
This encoding is not encryption.

An earlier `faildex link` wrote the Claude Code hook under matcher `Bash`. `faildex link`
moves its own hook from there to one entry with matcher `*`, so it is never installed
twice; another tool's hook that shared that `Bash` entry stays under `Bash`, and a
hand-written `faildex hook` stays where it is (`--adopt` moves it like link's own).

## Notices after other tools

The Claude Code hook answers a failed call of any tool, not only `Bash`: a `Read` of a
file that does not exist, an MCP tool that returned an error (`mcp__<server>__<tool>`),
an `Edit` whose text was not found. It keys the failure as `faildex ingest` keys the
same call in a transcript (the error, normalized, under the tool's full name) and looks
it up in the store, or in the index (format 5 has a `tools` part for this), leaving
out the session it runs in. The notice has the shape of the one after a shell command,
with the tool in place of the command. An MCP tool is named by its last part (`act`) in
the notice's first line and in the `--log` line's `command`, and by its full name
(`mcp__srv__act`) in the rule below that line and in the one-line notice you see, so two
servers' tools of the same name stay apart. A failure no other session had gets
nothing, as for a shell command. `--log` lines carry `tool`, the full tool name (`Bash`
for a shell command), with `command` holding the template or the short tool name.

Claude Code sends no `PostToolUseFailure` when `Edit`, `Write`, `MultiEdit` or
`NotebookEdit` refuses its input (the text to replace is not in the file, the file was
not read first). Those errors reach only `PostToolBatch`, as a `tool_response` wrapped
in `<tool_use_error>`, after the batch of calls the model made at once. faildex
link installs the hook there too (timeout 5), with the `--store` and `--log` of its
hook after a failure (not `--refresh-every`: a batch counts nothing); for each such error
in the batch it looks up the same key, and gives one notice for the batch, with a
`notice` event for each failed call it told about, so Edit notices count in caught and
escaped as the others do. A batch with no such error gets nothing, nor does any other
tool's result there, failed or not; the hook sees that before it loads anything more than
its command line. `faildex link --check` says when the hook after a failure still runs
under the old matcher `Bash`, which means no notice after other tools until `faildex link`
runs again.

An event before a shell command (Codex `PreToolUse`, Cursor `beforeShellExecution`,
or a Claude Code `PreToolUse` from an earlier setup) gets no answer: nothing for Claude
Code and Codex, only `allow` for Cursor, so nothing is blocked and the command lines an
earlier `faildex link` wrote still run. faildex gives no agent anything before its
command runs; `faildex link` takes out the entries it wrote there and leaves, with a
`not managed` line, the ones written by hand (such as the `faildex hook` an earlier README
said to paste under Claude Code's `PreToolUse`).

The Claude Code hook also stays silent after a call stopped from outside: exit 130
(SIGINT) and exit 143 (SIGTERM), which includes Claude Code's own Bash timeout
(`Command timed out after <n>s`). It stays silent too for an empty error, a payload
over 1,000,000 characters, and a failure no other session had.

Codex requires new or changed hooks to be reviewed and trusted in `/hooks`.
Trust the faildex command, then start a new session. A session started before
installation does not acquire session-start context retroactively. In Claude Code,
new sessions use the hook; in a running session, review it with `/hooks`.

Verify in fresh interactive Codex and Cursor sessions: ask for the loaded faildex
rule about quoting globs. Cursor should read the faildex skill after a failed
command and before retrying.

The hooks start faildex by the full path of the faildex that ran `faildex link` (on
Windows, by name, from the PATH), so agents started without your shell's PATH, like
the desktop apps on macOS, still find it. If that path holds a character a shell
would split, `faildex link` keeps the name and says so. After moving or reinstalling
faildex elsewhere, run `faildex link` again: it points the hooks it wrote at the new
path, where they are (`updated`), with `--store`, `--log` and `--refresh-every` kept. A
`faildex hook` command you wrote yourself stays as it is, and `faildex link --remove`
leaves it too; link says when the faildex it starts does not exist.

Cursor CLI ignores a whole `hooks.json` while any hook command in it holds a URL
(`http://` or `https://`, quoted or not; checked with `2026.11.22-e9042b2`): no hook in
that file runs, faildex's included, and Cursor says nothing. `faildex link` notes it on
the Cursor line when it finds such a command; the entry is another tool's, so link
leaves it alone. In our check another integration passed its server address as a
`--server-url http://...` flag; that tool reads the same address from its own config,
so dropping the flag kept it working, and the file loaded. See [the checks](agent-hook-verification.md).

Official protocol references, checked 2026-11-19:

- [Codex hooks](https://learn.chatgpt.com/docs/hooks): configuration, trust, input and output.
- [Cursor hooks](https://cursor.com/docs/hooks): event schemas.

Cursor Cloud does not load user-home hooks or support `sessionStart`; this setup
targets local sessions.

## Grok Build

Grok Build loads every `.md` file in `<grok home>/rules/` as a global rule, in every
folder; the grok home is `$GROK_HOME`, else `~/.grok`. When that folder exists,
`faildex link` makes `<grok home>/rules/faildex-rules.md` a symbolic link to the rules
file (creating `rules/`); without a grok home it does nothing for Grok and says so, and
keeps the record of what it made under another grok home while that is still there
(one entry per grok home, so `--remove` under each takes out its own).
Where no link can be made (Windows without the right to make one), it writes a copy and
says so; the next `faildex link` refreshes the copy while it is as link wrote it, so
newly approved rules reach Grok. A file of yours at that path, a link to another file,
a copy you changed, and a `rules` folder that is itself a symbolic link are left alone,
with a message. What link made is recorded in the `grok` entry of
`~/.faildex-link.json` (path, `link` or `copy`, the copy's SHA-256, and whether it made
`rules/`), and `faildex link --remove` takes out only that: a link to the rules file or
the link it recorded at that path, wherever that now points (only the link goes, never
what it points at), the copy while its bytes match the recorded hash, and then `rules/`
if link made it and nothing else is in it. `faildex link --check` lists it.

Checked with `grok inspect --json`: the linked file appears under `projectInstructions`
with `scope: global`. Grok lists it only when `$GROK_HOME` is outside an untrusted git
project; a grok home inside such a checkout is not read for rules.

## Claude Code's gate hooks: UserPromptSubmit and Stop

Gates (see [gates.md](gates.md)) use two more Claude Code hook events. `faildex link`
adds them to `~/.claude/settings.json`, so the gates run in every project (in a project
without a gate file the project gates check nothing, but the same hooks still run the
repeat index, the correction candidates, the report gates and the requirement lists), with the timeouts
below.
`faildex link --no-gates` leaves them out, takes out the ones link wrote and is
remembered in `~/.faildex-link.json`, so a later `faildex link` keeps them out until
`faildex link --gates`. `--no-hooks claude` leaves out every Claude Code hook, these
included, and `--remove` takes them out with the rest. As with the notice hook, a
hand-written `faildex hook` there stays and is listed as `not managed`, and other
tools' hooks on the same events stay.

With the gate hooks, link also adds rules to `permissions.allow` in the same file:
the hook asks the agent to write its requirement list under `~/.faildex/asks`
([gates.md](gates.md#requirement-lists)), outside the project, where Claude Code would
otherwise ask the person on every instruction (or, in a session that cannot ask, refuse
the write). Each rule is the folder's absolute path, in Claude Code's `//` form:

```json
{"permissions": {"allow": ["Edit(//Users/you/.faildex/asks/**)", "Read(//Users/you/.faildex/asks/**)"]}}
```

`Edit` covers `Write` too. When a symlink above the folder leads elsewhere (say
`~/.faildex` kept on another disk), the same two rules for the path it resolves to come
too, since Claude Code applies an allow rule only when both paths match it. On Windows
the drive is written `//c/...`, as Claude Code matches it. No rule is added when the
list folder itself is a symlink, or resolves to your home or a folder above it: a rule
there would let the agent write far more than its lists (`/` would give `Edit(//**)`).
Link then says so in one line, and Claude Code asks before each list is written. A path
with a glob character (`*`, `?`, `[`, `]`), or the root of a file system or a drive,
gets no rule either. Link records the rules it added in `~/.faildex-link.json` and
takes out only those: with `--no-gates`, `--no-hooks claude` or `--remove`, or when the
folder moved. A rule of the same text you wrote yourself stays yours, and stays. When
the record cannot be written, link takes the rules it just added out again, so none is
left that no later run would know as its own; with `settings.json` gone, the record
forgets the rules it had.

For one project instead, `faildex gate init --hooks local` adds them to the project's
`.claude/settings.local.json` with this faildex's full path, `--hooks project` to its
`.claude/settings.json` with `faildex` by name, and `--hooks print` (the default) only
prints them. Every other entry stays; running it again adds nothing twice, and a settings
file that is not valid JSON is left as it is, with an error.

```json
{"hooks": {
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "faildex hook --agent claude", "timeout": 30}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "faildex hook --agent claude", "timeout": 600}]}]}}
```

It is the same `faildex hook --agent claude` command as after a failed tool call; the
event name in its input tells the four events apart (PostToolUseFailure, PostToolBatch,
UserPromptSubmit, Stop).

- **UserPromptSubmit** (when the person sends an instruction) prints nothing, so nothing
  enters the conversation. When the project has a gate file and at least one gate is
  trusted, it records where the instruction started: `HEAD` and a hash of each changed or
  untracked file, in `~/.faildex/gate-state/<conversation>.json`. It makes no git
  object. Otherwise it does nothing.
- **Stop** (when Claude is about to finish) runs the trusted gates whose `when` paths
  changed since that start, and those that failed earlier in the same instruction. A
  failure seen again on a second run blocks the finish with
  `{"decision": "block", "reason": ...}`: the gate, its signature, the end of its output,
  and an "On record" line when earlier instructions failed the same gate the same way.
  It blocks at most 3 times per instruction and lets go when nothing changed since the
  last block (the agent is asking the person), recording the failure as escaped. A gate
  definition changed during the instruction blocks too, until it is put back or trusted
  again.

Both hooks always exit 0 and write their events (`~/.faildex/events.jsonl`) only for
failures and notices; any error of their own ends them quietly, and a Stop never runs
longer than 540 seconds in all. `FAILDEX_SKIP_GATES=1` in the environment turns both off
(the notice after a failed command stays). They run alongside other Stop hooks of the
project; Claude Code runs every hook of an event.

## Keeping the store current

The store learns from new sessions only when `faildex ingest` runs. Add
`--refresh-every N` to a `faildex hook` command, `N = 10` recommended, and the hook
keeps it current. In `~/.claude/settings.json`:

    {"type": "command", "command": "faildex hook --refresh-every 10", "timeout": 5}

The hook runs only after a failed tool call (`PostToolUseFailure`), so only failed
calls count, and whether the store is older than a day is checked when a failure
comes. 10 failed calls keep about the pace of 200 calls: in the public Claude Code
logs, 65 of 1,415 shell calls failed.

Each call counts itself, and the call that finds the store due starts
`faildex ingest --store <the hook's store>` as a detached background process and
returns at once, so the notice is not delayed. The store is due when either holds:

- `N` failed calls have gathered since the last refresh started;
- the store has not been written for 24 hours (a manual `faildex ingest` counts).

No refresh starts within 30 minutes of the previous start, and only the call that
takes the lock starts one, so concurrent sessions do not start two. Both times are
constants in `faildex/refresh.py`, not options. The refresh reads the same default
log folders as `faildex ingest` without options.

The refreshed store is the one named with `--store` or `FAILDEX_STORE`; with
neither, it is the private `~/.faildex/store` that `faildex ingest` writes, and the
first refresh creates it. A `./store` the hook found in the current folder (a
checkout's committed `store/`) is never refreshed.

Next to the store, `<store>-refresh/` holds the counter (`count`, one byte per call,
appended without a lock and never erased, so it grows by about 1 MB per million hook
calls), `lock` (pid and time; broken when its process is gone or it is over an hour
old) and `started` (when the last refresh started, and the counter's size then; the
calls since are the size now minus that). `<store>-refresh.log` gets one line when a
refresh starts (pid, calls, reason) and one when it ends (exit code, sessions and
calls in the store, seconds), with the ingest's own output between them. If the
counter or lock cannot be written, or the ingest cannot be started, the hook still
prints its notice and says nothing about the refresh.

`faildex ingest` writes on a copy of the store and swaps the copy in when it is
done, as `faildex build-store` does, so the store a reader sees is never half
written. Two ingests take turns under the store's write lock (`.<store>.write-lock`
next to it), from copying to swapping to publishing the hook's index, so a manual
run and a refresh never drop each other's data. The first open of a fresh copy of a
store, which writes Relate's per-machine files, takes the same lock.

faildex deletes only folders it can prove are its own. A writer names its copy
`.<store>.writing-<token>` and the store it moves aside `.<store>.old-<token>`, with a
random token, and puts a mark inside each (process, the store's path, the token). It
deletes its own set-aside store only after its new store is in place with a valid
manifest. A writer that is killed leaves these folders behind: the next writer puts
a set-aside store back if the store itself is missing (removing an empty folder left
in its place, only if it is truly empty), and deletes nothing else. If it cannot put
the store back, the ingest stops with an error instead of writing a new, empty store. Folder
names are compared as text, so a store called `s[12]` is never read as a pattern.
Windows refuses to rename a folder while a
reader holds it open; after three tries, ingest keeps the old store, prints why and
exits 1, and the next refresh tries again. Ingest refuses a `--store` that is a file,
or a folder holding other files and no store (by the same test of a Relate store as
below; some other `manifest.json` does not make one), since swapping would delete them.

## The hook's index

Opening a Relate store takes most of a hook call, and a hook that opens the store
can meet an ingest replacing it. So after writing the store, `faildex ingest` writes
`<store>-index.json` next to it: for each command template that has failed, its run
count and every one of its failures (sessions, calls, recoveries, fixes, evidence),
with the failed calls and the recoveries of each session, so the hook can leave out
the session it runs in, and the errors of the shell itself (a glob that matched
nothing, a word starting with `=`) pooled across every call, which the hook counts
whatever the command, and, under `tools`, the failures of each tool other than a shell
command, by its full name (index format 5; an index of an older format is rebuilt). It holds data, not sentences; the hook
builds its notice from it with the same functions as from the store, so any
`--min-sessions` gives what the store would. The file is written to a temporary file in
the same folder, flushed to disk and renamed over the old one, so a reader sees the
old index or the new one.

The index names the SHA-256 of the store's `manifest.json`, which changes on every
write, and the ingest publishes it while it still holds the write lock, so the
fingerprint and the data come from the same store. The hook uses the index when the
fingerprint matches, and also while an ingest is between the two renames of a swap:
the manifest is then missing for an instant, and both marked folders,
`.<store>.old-<token>` and `.<store>.writing-<token>`, show it. Then only an index whose
fingerprint is the manifest of the store just moved aside is used, and a moved-aside
folder without a readable manifest is no evidence. A store that is missing without
that evidence was deleted: its index is not used, and without `--store` the hook goes
on from `./store` or the private store to the next one, down to the public demo
store. On the index path the hook does not load Relate at all. When the fingerprint differs, or anything in the
index cannot be read (no index yet, a store from an older faildex, a damaged file or
entry, another format version), the hook reads the store itself, read-only, and says
nothing if that fails, with one exception. A store never opened on this machine (a
fresh clone, a fresh install, a store copied from another machine) refuses a
read-only open, so the hook prepares it, as every faildex
command does on a first open, and speaks from the first call. faildex's own public
demo store (shipped in the package or the checkout) is prepared as its cache copy
(`~/.cache/faildex/store-<hash>/`, the copy other faildex commands use), never inside
the package. Any other folder is prepared where it is, and only if it looks like a
Relate store: a `manifest.json` that reads as Relate's and, for the parts it lists,
the `nodes/` and `relationships/` folders; a folder that is merely called `store` and holds another
kind of `manifest.json` is left alone. Preparing takes the store's write lock without
waiting (a busy lock means nothing is said that time) and checks the store is still
there, so a store being swapped is never opened for writing. It also starts
a background rebuild of the index, at most once per 10 minutes, into the cache folder
(`~/.cache/faildex/index/`), never next to a store it did not write. The rebuilt index
is keyed to the store as the hook named it, so the next call finds it, even for the
public demo store, whose data the rebuild reads from its cache copy when the shipped
files cannot be opened as they are; a never-opened store is prepared by the same
rules, the rebuild waiting for the write lock. The rebuild lock follows the refresh lock's rules
(checked, broken and taken under a guard) and holds a random token that the hook hands
to the rebuild; only that rebuild removes it.

The hook never fails, and apart from preparing a never-opened store it never writes
a store. Whatever goes wrong, it prints what
it prints when it has nothing to say and exits 0. It does not read the saved language
or adjust the console either, so nothing reaches stderr. Without `--store`, it looks for a
store as other commands do, except that `./store` and `~/.faildex/store` count as
present while an ingest is between the two renames of a swap (both marked folders,
as above), and the public demo store is not copied into the cache to choose it: the hook names the cache copy if there is one, else the shipped store,
and reads it through an index when one exists (or as above when none does).

Why count calls rather than time: the store falls behind only while agents run
commands. A timer would refresh through idle days for nothing and lag on busy
ones, while hook calls follow the flow of new sessions, and the hook is already
running, so no scheduler or daemon is needed. Why 30 minutes: an ingest re-reads
every log, which takes a while on a long history, while sessions are working;
30 minutes keeps a busy stretch from running one after another and still allows
several refreshes in a working day. Why 24 hours: sessions where the hook is not
called (another agent, the hook turned off, a quiet week) still reach the store
by the next day.

`faildex link --refresh-every 10` gives the Claude Code hook it installs that option
(a later `faildex link` keeps it, as it keeps the option you add by hand to that hook). Under `PostToolUseFailure` the hook runs
only after a failed tool call, so only failed calls count. The Codex and Cursor hooks
run only at session start, where the option does nothing.
