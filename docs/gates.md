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
- A gate that gives a different result the second time (**flaky**, event `gate_flaky`),
  cannot start, runs out of time or does not fit in the time left (**error**,
  `gate_error` with `kind` `not_started`, `timeout` or `budget`), or changes files in
  the working folder (**invalid**, `gate_error` with `kind` `modified`) never blocks.
- Just before each run, the confirming second run included, the gate file is read again
  and the gate's definition and check are hashed again: a gate runs only when the hash
  is the one this Stop chose for it. One changed since (by another gate, or by its own
  first run), removed from the gate file, or in a gate file that no longer reads does
  not run, and blocks as a changed definition. A definition you trust while a Stop runs
  is taken up by the next Stop, not that one.
- `FAILDEX_SKIP_GATES=1` turns the gates off for a session. Inside a gate
  (`FAILDEX_GATE=1`) the hook never runs gates again.

## When something fails

The rule: when what is needed to judge the work is broken, the hook checks nothing and
says so; when a gate's definition can no longer be read, that is a change of the
definition and it blocks; when a record (events, the hook index, a notice) is broken,
the judgment does not change.

| What fails | What the hook does | Test (`tests/`) |
|---|---|---|
| The state file cannot be read (missing, damaged, another instruction's) | Ends quietly | `test_gate_hook.py::test_silent_without_a_start_state_or_for_another_prompt` |
| The state file cannot be written | Ends quietly (no block) | `test_gate_hook.py::test_when_the_state_file_cannot_be_written_nothing_is_blocked` |
| The gate file is invalid when the instruction starts | Not checked (one line on stderr only: UserPromptSubmit prints nothing) | `test_gate_hook.py::test_an_invalid_gate_file_at_the_start_leaves_the_instruction_unchecked` |
| The gate file cannot be read, or is broken, during the instruction (not UTF-8, a link loop, a FIFO, deleted, any error) | Blocks (`gate_changed`) | `test_gate_hook.py::test_a_gate_file_turned_to_bytes_mid_instruction_blocks_as_changed`, `::test_any_failure_reading_the_definitions_blocks_as_changed`, `::test_a_gate_changed_during_the_instruction_blocks_then_is_released` |
| The trust record cannot be read | At the start: nothing is trusted, ends quietly. During the instruction: the hashes kept at the start still hold, the judgment does not change | `test_gate_hook.py::test_a_damaged_trust_record_mid_instruction_changes_nothing` |
| The hook index is damaged | Blocks as usual, without the "On record" line | `test_gate_hook.py::test_any_index_still_gives_the_block_text` |
| The conversation's lock is not had in time | Ends quietly | `test_gate_hook.py::test_a_conversation_lock_that_stays_held_ends_the_stop_quietly` |
| The event log's or the failure refs' lock is not had in time | The event stays in the state's `outbox` and the next hook writes it; the ref is left out; the judgment does not change | `test_gate_hook.py::test_past_the_deadline_nothing_waits_for_a_lock`, `test_failstate.py::test_a_busy_lock_makes_nothing` |
| The working tree cannot be fingerprinted | Not checked, with a one-line notice | `test_gate_hook.py::test_a_tree_that_cannot_be_fingerprinted_is_skipped_with_a_notice` |
| An event cannot be written | The judgment does not change; the event stays in the state's `outbox` for the next hook | `test_gate_hook.py::test_an_event_log_that_cannot_be_written_still_blocks`, `test_notice_event.py::test_an_event_log_in_a_link_loop_leaves_the_notice_as_it_is` |
| The time budget runs out (20 s for UserPromptSubmit, 540 s for Stop) | A gate that does not fit is `gate_error` (`budget`), no block; a fingerprint that does not fit is not checked, with a notice; UserPromptSubmit drops the start | `test_gate_hook.py::test_too_little_budget_is_an_error_and_does_not_block`, `::test_user_prompt_submit_keeps_to_its_budget` |
| Two Stop hooks of one conversation run at once | The one that began first answers; the other ends quietly | `test_gate_hook.py::test_two_stops_at_once_run_the_gates_once_and_block_once` |
| A gate changes files (invalid) | `gate_error` with `kind: modified`, no block; the next gate starts from the changed files | `test_gate_hook.py::test_a_gate_that_changes_files_does_not_spoil_the_next_gate` |
| A gate runs out of time | `gate_error` with `kind: timeout`, no block (`kind: modified` if it also changed files) | `test_gate_hook.py::test_a_gate_that_times_out_in_the_hook_does_not_block`, `test_gate_runner.py::test_a_gate_that_changes_files_and_then_times_out_is_invalid` |
| A gate cannot start, or gives a different result the second time | `gate_error` with `kind: not_started`, or `gate_flaky`; no block | `test_gate_hook.py::test_a_flaky_gate_and_a_gate_that_cannot_start_do_not_block` |
| A gate's check or definition changed just before it runs (another gate, or its own first run, rewrote its check, changed or removed its entry, or broke the gate file) | Not run; blocks (`gate_changed`) | `test_gate_hook.py::test_a_gate_whose_check_another_gate_rewrote_does_not_run`, `::test_the_second_run_does_not_run_a_check_rewritten_by_the_first`, `::test_a_gate_whose_definition_another_gate_changed_does_not_run` |
| You trust a new definition of a gate while a Stop runs it | That Stop does not run it again; blocks (`gate_changed`); the next Stop takes the new definition | `test_gate_hook.py::test_a_definition_trusted_between_the_two_runs_is_not_used_in_that_stop` |
| The tree cannot be fingerprinted midway (a gate left a nested repository) | Not checked, with a notice; a failure confirmed earlier in that Stop is recorded as `gate_failed` with `blocked: false` | `test_gate_hook.py::test_a_failure_confirmed_before_the_tree_became_unreadable_is_recorded` |
| The state file is not JSON, or not this format | Ends quietly (not checked) | `test_gate_hook.py::test_a_broken_state_file_leaves_the_stop_unchecked` |
| The trust record or the hook index is a FIFO, too large, or nested too deep | Read as empty: nothing trusted, or no "On record" line | `test_gate_file.py::test_a_trust_record_that_is_a_fifo_reads_as_empty`, `::test_a_trust_record_nested_too_deep_reads_as_empty`, `test_gate_hook.py::test_an_index_that_is_a_fifo_only_drops_the_record_line` |
| The clock is set back, or a reboot or sleep falls between two Stops | The Stop is checked as usual (never taken for an overlap) | `test_gate_hook.py::test_a_wall_clock_set_back_does_not_skip_the_next_stop`, `::test_a_monotonic_clock_that_started_again_does_not_skip_the_next_stop` |
| The event log lies in the project and is not ignored | Blocks as usual, keeps no failure state (`state_commit`, `tree`, `ref` null) | `test_gate_hook.py::test_an_event_log_inside_the_project_and_not_ignored_keeps_no_failure_state` |
| The state cannot be saved after a gate passed or failed | No event is written either (a later Stop would repeat it) | `test_gate_hook.py::test_events_are_written_only_once_the_state_is_saved` |
| A Stop ends between its two saves (killed, or the second save fails) | Its events are in the state's `outbox`: the next UserPromptSubmit or Stop writes them first; the event log drops repeated `event_id`s, so none is lost or counted twice; the provisional end mark keeps a Stop that overlapped it from answering | `test_gate_hook.py::test_a_stop_cut_short_loses_no_event_and_counts_none_twice`, `::test_the_next_instruction_writes_what_a_cut_short_stop_left` |

One conversation's hooks take turns under a lock (`~/.faildex/gate-state/<session>.lock`,
waited for at most 5 seconds). Claude Code runs matching hooks at once, so a hook
registered in both project and local settings runs twice per stop. A Stop saves its
state with its events in `outbox` and a provisional end mark, then writes the events to
the event log, then saves again with the final end mark and no `outbox`. The end mark,
`stop_done`, is a pair `[monotonic, wall]` of clock readings. A Stop that began before
that mark overlapped it and ends without a word. Every hook of the conversation, right
after taking the lock, first writes an `outbox` left by a Stop that ended between its
two saves. The two marks are compared on the monotonic clock, and only
when their `wall - monotonic` agree within 5 seconds (same boot, no clock change):
otherwise the Stop runs as usual.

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
Standard input is closed. It runs in its own process group (a job object on Windows):
whatever it started ends with it, even what outlives the gate itself. When Windows
cannot make the job object, faildex falls back to `taskkill /T`, which does not reach a
process whose parent has already ended. No list of changed
paths is handed to it, so the hook,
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
