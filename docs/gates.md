# Gates: a deterministic check before Claude Code reports

faildex records failures so the same mistake is not made again. A **gate** is the strictest
way to stop it: a program in your project that checks the working folder, run by Claude
Code's `Stop` hook just before the agent reports back. When a trusted gate fails, and fails
the same way a second time, the hook sends the agent back to fix it. Only failures leave a
trace: a passing instruction writes no event, no commit and no ref.

## The gate file

`faildex-gates.json`, at the top of the git working tree:

```json
{"version": 1, "gates": [
  {"id": "readme-ko", "run": ["python3", "gates/readme_parity.py"],
   "files": ["gates/readme_parity.py"], "when": ["README.md", "README.ko.md"], "timeout": 120}
]}
```

| Key | Meaning |
|---|---|
| `id` | `^[a-z0-9][a-z0-9_-]{0,39}$`, unique in the file |
| `run` | the program and its arguments, run without a shell in the project's top folder; the first word is looked up on `PATH`, or taken from the project when it is a path |
| `when` | path patterns (`fnmatch`, `*` also crosses `/`); the gate runs when a path changed since the instruction began matches one |
| `timeout` | seconds, 1 to 600, default 120 |
| `files` | the check's own code. Only these files are part of what you trust; a file only named in `run` (say, the document under check) is not |
| `origin`, `finding` | `"project"` (default), or `"finding"` with the finding key it came from |

A file with an unknown key, a duplicate id or any other rule broken is invalid as a whole:
`faildex gate` commands say why and exit 1.

`faildex gate init` writes a starter file with one gate (no merge conflict markers left)
and prints the two project hooks; `--hooks project` adds them to `.claude/settings.json`,
`--hooks local` to `.claude/settings.local.json` with this faildex's full path. Existing
hooks and keys are kept, a second run adds nothing, and a settings file that is not valid
JSON is left as it is.

```json
{"hooks": {
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "faildex hook --agent claude", "timeout": 30}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "faildex hook --agent claude", "timeout": 600}]}]}}
```

## Trust

A gate runs any command, so the hook runs only a definition you trusted. `faildex gate
trust [ID...]` records, in `~/.faildex/gate-trust.json` (outside the repository), the
**trust hash** of each project gate: the definition plus the content of every file in
`files`. Change either and the gate is no longer trusted until you trust it again.
`faildex gate list` shows which gates are trusted, not trusted, or changed since trusted.

`gate trust` writes only when its standard input is a terminal. That stops an agent from
approving its own gate by accident; **it is not a security boundary**. Anything that can
run commands as you can also edit that file. Gates that came from a finding are adopted
with `faildex gate adopt`, not trusted with `gate trust`.

## What the Stop hook does

- **UserPromptSubmit** (prints nothing): when the project has a gate file and trusted
  gates, it keeps the instruction's starting point in `~/.faildex/gate-state/`: the
  trusted gates and a fingerprint of the working tree.
- **Stop**: it fingerprints the tree again and takes the paths changed since the start
  (edits, new and deleted files, mode changes, link targets, commits). It runs each trusted
  gate whose `when` matches one, and each that failed earlier in the same instruction.
  A failing gate runs a second time; only two equal failures (exit code and signature)
  block. The agent sees the gate, the failure's signature, the last 20 lines of its output
  (shown, never stored), and, when the hook index has it, how earlier instructions got
  past the same failure.
- It lets the report go, and records the failure as **escaped**, after 3 blocks in one
  instruction, or when nothing changed since it last blocked (the agent stopped to ask
  you something). A gate fixed later in the same instruction is recorded as **caught**.
- A gate whose definition changed during the instruction and is not trusted blocks too
  ("put it back, or trust it"); this is not counted as a failure of the work.
- A gate that gives a different result the second time (**flaky**), cannot start, runs
  out of time, or changes files in the working folder (**invalid**) never blocks; it is
  recorded as such.
- `FAILDEX_SKIP_GATES=1` turns the gates off for a session. Inside a gate
  (`FAILDEX_GATE=1`) the hook never runs gates again.

What it writes: one line per event in `~/.faildex/events.jsonl` (`gate_failed`,
`gate_caught`, `gate_escaped`, `gate_flaky`, `gate_error`, `gate_changed`,
`gate_trusted`, and `notice` when a notice after a failed shell call went out). Events hold
ids, hashes, signatures and project-relative paths, never a gate's output, an instruction
or a report. When a gate's failure is first confirmed in an instruction, the working state
is kept as a commit under `refs/faildex/failures/<session>/<prompt>/<gate>` (made with a
temporary index; your index, HEAD, branches and files are not touched). Only the newest
200 such refs are kept.

## The determinism contract

A gate's input is its trusted definition, the files of the working folder, and a fixed
environment: every `GIT_*` variable removed, and `LC_ALL=C`, `LANG=C`, `TZ=UTC`,
`NO_COLOR=1`, `TERM=dumb`, `PYTHONHASHSEED=0`, `FAILDEX_GATE=1`, `FAILDEX_GATE_ID=<id>`.
Standard input is closed. No list of changed paths is handed to it, so the hook,
`faildex gate check`, `faildex gate run` and a rerun of an earlier state judge from the
same input.

- `faildex gate check [ID...]` runs each gate twice and prints `identical (2 runs)` or
  `flaky`; it exits 1 when one is not identical.
- `faildex gate run [ID...] [--all]` runs the gates (by default those whose `when` matches
  what changed since HEAD), records nothing, and exits 1 when one does not pass.
- A gate must not change the working folder: the fingerprint after a run must equal the
  one before, or the result is discarded as invalid.

## Limits

- **Tools outside the repository are not captured.** An installed compiler, a network
  service or a cache can change a gate's result without any file in the project
  changing. The second run catches some of this (flaky); `identical (2 runs)` means two
  observations agreed, not that the gate is pure.
- **The terminal check is not a security boundary** (see Trust).
- **Several sessions in one folder** see each other's changes: a gate may run because of
  another session's edit, and the paths recorded as fixed may include it. A gate never
  passes wrongly because of this; it only runs more often.
- **Trees that cannot be fingerprinted are skipped.** A nested repository among the
  changed paths, a special file, more than 64 MB to hash, more than 15 seconds, or an
  unfinished merge: the hook checks nothing for that stop and says so in one line.
- The Stop gate runs in Claude Code only; the CLI commands work anywhere.
