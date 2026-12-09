# Gates: a deterministic check before Claude Code reports

faildex records failures so the same mistake is not made again. A **gate** is the strictest
way to stop it: a program in your project that checks the working folder, run by Claude
Code's `Stop` hook just before the agent reports back. When a trusted gate fails, and fails
the same way a second time, the hook sends the agent back to fix it. Only failures leave a
trace: a passing instruction writes no event, no commit and no ref.

This page follows one flow: [follow along](#follow-along), then
[the verdict and its determinism](#the-verdict-and-its-determinism),
[trust and adoption](#trust-and-adoption), [what the hook does when something
fails](#when-something-fails), and [the limits](#limits).

## Follow along

The steps below are the fourth part of `faildex help` and of the README, in order; each
links to the section that says what happens in detail. To see what they lead to before
you have a record of your own, use the synthetic scenario that ships with faildex:
invented sessions of a made-up project (`tidepool`), never anyone's real record. Every
output from it says "synthetic scenario" on its first line.

```bash
faildex intent list --scenario
faildex findings --scenario
faildex report --repeats --scenario
```

In it, five conversations tell the whole loop (each id ends as shown; the way of working is
the estimate from the log):

| Conversation | Way | What is recorded |
|---|---|---|
| `…5e01` | `in` | a failed `tidepool` command, got past by installing the project; a person's finding "The Korean README was not updated along with the English one" (`review`) |
| `…5e02` | `in` | a failed `tidepool` command whose notice was delivered (`notice`); a gate failure for `tests` (`gate_failed`), fixed before the report (`gate_caught`); the same finding from a person again (`review`) |
| `…5e03` | `on` | the same finding from an agent review (`review`); then the gate `readme-ko` is adopted from it, `reproduced` (`gate_trusted`) |
| `…5e04` | `on` | a gate failure for `readme-ko` (`gate_failed`), fixed before the report (`gate_caught`) |
| `…5e05` | `out` | a failed `tidepool` command whose notice was delivered (`notice`); a gate failure for `readme-ko` (`gate_failed`); headless, the agent stops without changing anything and it escapes (`gate_escaped`) |

`faildex intent show ID --scenario` prints one of them as a chain, and the last part of
`faildex demo` shows the block text the agent read in the fifth.

On your own project:

1. `faildex gate init` writes `faildex-gates.json` with a starter gate
   ([the gate file](#the-gate-file-and-the-hooks)).
2. Write your gates, then `faildex gate check`: each runs twice and must print
   `identical (2 runs)` ([the determinism contract](#the-determinism-contract)).
3. `faildex gate trust`, in a terminal ([trust](#trust)).
4. `faildex gate init --hooks local` (or `--hooks project` to share them) adds the two
   hooks ([the hooks](#the-gate-file-and-the-hooks)).
5. Work as usual. When an instruction ends, the Stop hook runs the trusted gates the
   changes touch ([what the Stop hook does](#what-the-stop-hook-does));
   `faildex gate run --all` runs them now and records nothing.
6. When a person corrects the agent, `faildex review add --human --previous --finding
   "<one line>"` ([recording reviews](#recording-reviews-and-adopting-a-repeated-finding-as-a-gate)).
7. `faildex ingest` reads the event log into your store.
8. `faildex findings` shows each finding, how often it came back, and its gate; one
   people raised in 2 or more instructions with no gate is a gate candidate.
9. Write a gate for it with `"origin": "finding"`, then `faildex gate adopt GATE_ID` (its `id` in the gate file) and the
   approval line it prints ([what `gate adopt` checks](#what-gate-adopt-checks)).
10. `faildex intent show ID` follows one failed instruction; `faildex intent list` lists them.
11. `faildex report --repeats` counts what came back, `--by-loop` per way of working.

### The gate file and the hooks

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

`--hooks print` (the default) only prints them. The hooks are the gate's only way in:
`faildex link` and the notice hooks are separate and not changed by `gate init`.

### This repository's gates

faildex checks itself with two gates in its own `faildex-gates.json`: `readme-parity`
(`gates/readme_parity.py`: the English and Korean READMEs have the same headings and the
same code blocks) and `message-keys` (`gates/message_keys.py`: the English and Korean
message tables have the same keys). Each takes well under 5 seconds and gives
`identical (2 runs)`. Both call `python3`, and one gate file cannot name another program
per platform: on Windows `python3` must be on `PATH`, or `faildex gate check` reports each
as `error (not_started)`, which never blocks. The hooks are not committed: run
`faildex gate trust` and `faildex gate init --hooks local` in your checkout to use them.

## The verdict and its determinism

### What the Stop hook does

- **UserPromptSubmit**: when the project has a gate file and trusted gates, it keeps the
  instruction's starting point in `~/.faildex/gate-state/`: the trusted gates and a
  fingerprint of the working tree. It keeps a start too, with no project, when you have
  trusted report gates or the instruction gets a requirement list (see "Repeated requests
  and requirement lists" below). The gates' start prints nothing; what it prints is the
  repeat note and the requirement-list request, each only when it applies.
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

What it writes: one line per event in `~/.faildex/events.jsonl` (`gate_failed`,
`gate_caught`, `gate_escaped`, `gate_flaky`, `gate_error`, `gate_changed`,
`gate_trusted`, `review` from `faildex review add`, and `notice` when a notice after a
failed shell call went out). Events hold
ids, hashes, signatures and project-relative paths, never a gate's output, an instruction
or a report. When a gate's failure is first confirmed in an instruction, the working state
is kept as a commit under `refs/faildex/failures/<session>/<prompt>/<gate>` (made with a
temporary index; your index, HEAD, branches and files are not touched). Only the newest
200 such refs are kept.

### The determinism contract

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

## Trust and adoption

### Trust

A gate runs any command, so the hook runs only a definition you trusted. `faildex gate
trust [ID...]` records, in `~/.faildex/gate-trust.json` (outside the repository), the
**trust hash** of each project gate: the definition plus the content of every file in
`files`. Change either and the gate is no longer trusted until you trust it again.
`faildex gate list` shows which gates are trusted, not trusted, or changed since trusted.

`gate trust` writes only when its standard input is a terminal. That stops an agent from
approving its own gate by accident; **it is not a security boundary**. Anything that can
run commands as you can also edit that file. Gates that came from a finding are adopted
with `faildex gate adopt`, not trusted with `gate trust`.

### Recording reviews and adopting a repeated finding as a gate

A person telling the agent "that is wrong again" is an intent failure that no command
caught. faildex records it, counts how often it comes back, and turns a repeated one into a
gate, so that from then on the trigger is a gate failure, not a person noticing.

1. **Record the review.** After a correction, run (or have the agent run)
   `faildex review add --human --previous --finding "<one line>"`. An agent reviewer's
   findings are recorded with `--agent <name> --model <model> --round <n>`. The instruction is
   `--intent claude-code:<session id>:<prompt id>`, or `--current`/`--previous`: the last
   instruction typed in the newest Claude Code conversation held in this folder (the working
   folder written in the conversation must be this one: two folders whose names differ only
   in punctuation share a transcript folder), or the one before it. With several
   conversations in one folder those can pick the wrong one; `--intent` is the sure way.
   `--same-as <key>` repeats a finding recorded before, by its key.
2. **Count.** `faildex ingest`, then `faildex findings`: each finding with how many
   instructions people raised it in, how many agent reviews did, when it was first and last
   seen, and its gate. A finding people raised in 2 or more instructions with no adopted gate
   is a **gate candidate**. Run inside the gate's repository, an adopted gate counts only
   while it is trusted as it is now: one whose definition or files changed since, or whose
   gate file is gone or broken, shows as **changed since adoption** and counts as not
   adopted. Run elsewhere, the adoption on record is shown as not checked.
3. **Write a gate** for it in `faildex-gates.json` with `"origin": "finding"` and
   `"finding": "<key>"`, like any other gate (it checks the finished files, nothing else).
4. **Adopt it.** `faildex gate adopt <id>` checks it and prints a preview; nothing is
   written. Then run the approval line the preview prints,
   `faildex gate adopt <id> --approve --expect <adoption id>`, in a terminal yourself.
5. **Watch for gaps.** A finding people raise again after its gate was adopted is a
   **gate gap**: the gate missed it. Improve the gate (or its `files`); that changes the
   trust hash, so the gate stops running until it is adopted again.

What `review add` writes: one `review` event in `~/.faildex/events.jsonl` with the
instruction, its time (from the transcript when found), who reviewed, and each finding's key,
severity and line. Inside a git repository it also keeps the working state as one commit
(made with a temporary index, like a gate failure's) with one ref per finding,
`refs/faildex/findings/<key>/<commit>`; the newest 200 are kept. `--no-snapshot` keeps none.
A finding with no line at all writes nothing and exits 2. The key is the line made normal
(Unicode NFKC, case folded, blanks as one space, no `.!?` at the ends), so the same sentence
written twice is one finding.

**Keep a finding to the mistake, in your own words.** Do not copy commands, output or paths
into it: the line is kept in your event log, and it is what `findings` and `gate adopt` show.
The store keeps only the key and the severity, never the line.

### What `gate adopt` checks

1. The gate passes in the working folder, twice.
2. Every state the finding was recorded in (each commit once, used when at least one of
   its reviews recorded it whole) gets the gate's current `files` put on top, and the gate
   runs on it. It must fail.
3. The working state gets the same treatment, and the gate must pass on it.

Every state goes the same way. Its tree (for the working state: tracked files as they are
now and untracked ones that are not ignored, taken as a failure state is, with its new git
objects kept in a temporary folder) gets each `files` path set to the working state's file
in a temporary git index, never on disk. The result is checked out (`git read-tree` and
`git checkout-index`, never `git archive`, whose `export-ignore` and `export-subst` would
change it) into a new temporary repository that reads your objects through its alternates,
the gate runs there, and the folder is removed at once. The git that does this, and the git
the runner uses to see whether the gate changed the folder, read none of your global or
system configuration and run no hook, no filesystem monitor and no line-ending conversion
(the gate itself runs in the environment described in the determinism contract), so what comes out depends only on the tree and the
`.gitattributes` in it: a smudge filter or `core.autocrlf` in your configuration does not
apply. The whole check has a budget of 10 minutes.

All of it holds: the preview says **reproduced**, with each state's result and signature and
an adoption id made from them; the approval records `replay: reproduced` and the trust hash
the check was made with. Anything else is refused with the reason: the gate passes on a
recorded state (it does not catch the finding there), gives a flaky or other unsettled
result, fails on the working state in a clean folder (it needs something outside the
repository), a `files` path is not a regular file now, the working state cannot be kept
whole (a big untracked file or a nested repository), the gate's definition or files changed
during the check or between the preview and the approval (the gate file is read again each
time: a gate removed from it, or a file that no longer parses, counts as changed), or the
budget ran out. A recorded
state that cannot be used is counted as missing: one recorded without a commit, only ever
recorded incomplete, or a commit this repository no longer has. A link (to a file or to a
folder) where a `files` path goes in a recorded state is replaced in the index, so that
state is still used and nothing outside the temporary folder is written. Your index, HEAD,
branches, objects and files are not touched.

**The committed shape.** States are replayed as git would commit them: content after your
clean filters (taking the working state runs them, as `git add` does), line endings as the
tree's attributes say. An untracked special file (a named pipe, a socket) is never listed
by git, so it is left out without making the state incomplete. A gate that reads a file a
filter changes (Git LFS, for one), or
that needs something the repository does not hold, can only be adopted with
`--no-replay`.

**What reproduced means, and what it does not.** It means the gate as it is now fails on the
recorded state(s) and passes now. Whether it fails for the reason the finding gives is for
you to read in the preview's signatures.

**`--no-replay`** adopts without steps 2 and 3, recorded as `replay: none`. Use it when no
recorded state can be used, or for a gate that cannot run in a clean folder (it needs an
ignored file, an installed tool or a service). Nothing then shows that the gate catches the
finding; `findings` shows the replay with the gate.

Like `gate trust`, the approval writes only when its standard input is a terminal, and there
is no option or variable to turn that off: it stops an agent from adopting its own gate by
accident, and is not a security boundary. Before approval the Stop hook never runs a finding
gate. Reviews and findings themselves never block anything.

## When something fails

The rule: when what is needed to judge the work is broken, the hook checks nothing and
says so; when a gate's definition can no longer be read, that is a change of the
definition and it blocks; when a record (events, the hook index, a notice) is broken,
the judgment does not change.

| What fails | What the hook does | Test (`tests/`) |
|---|---|---|
| The state file cannot be read (missing, damaged, another instruction's) | Ends quietly | `test_gate_hook.py::test_silent_without_a_start_state_or_for_another_prompt` |
| The state file cannot be written | Ends quietly (no block) | `test_gate_hook.py::test_when_the_state_file_cannot_be_written_nothing_is_blocked` |
| The gate file is invalid when the instruction starts | Not checked (one line on stderr only) | `test_gate_hook.py::test_an_invalid_gate_file_at_the_start_leaves_the_instruction_unchecked` |
| The gate file cannot be read, or is broken, during the instruction (not UTF-8, a link loop, a FIFO, deleted, any error) | Blocks (`gate_changed`) | `test_gate_hook.py::test_a_gate_file_turned_to_bytes_mid_instruction_blocks_as_changed`, `::test_any_failure_reading_the_definitions_blocks_as_changed`, `::test_a_gate_changed_during_the_instruction_blocks_then_is_released` |
| The trust record cannot be read | At the start: nothing is trusted, ends quietly. During the instruction: the hashes kept at the start still hold, the judgment does not change | `test_gate_hook.py::test_a_damaged_trust_record_mid_instruction_changes_nothing` |
| The hook index is damaged | Blocks as usual, without the "On record" line | `test_gate_hook.py::test_any_index_still_gives_the_block_text` |
| The conversation's lock is not had in time | Ends quietly | `test_gate_hook.py::test_a_conversation_lock_that_stays_held_ends_the_stop_quietly` |
| The event log's or the failure refs' lock is not had in time | The event stays in the state's `outbox` and the next hook writes it; the ref is left out; the judgment does not change | `test_gate_hook.py::test_past_the_deadline_nothing_waits_for_a_lock`, `test_failstate.py::test_a_busy_lock_makes_nothing` |
| The working tree cannot be fingerprinted | Not checked, with a one-line notice; the tree last blocked stays, so a later Stop on that tree lets the gates go as unchanged | `test_gate_hook.py::test_a_tree_that_cannot_be_fingerprinted_is_skipped_with_a_notice` |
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
| `repeat.json`, `config.json`, `report-gates.json` or a requirement list is a FIFO, or over 1 MiB | Read as empty or missing, without waiting | `test_small_reads.py::test_a_fifo_in_place_of_each_file_makes_no_hook_wait`, `::test_a_report_gate_file_past_the_limit_names_no_gate` |
| The clock is set back, or a reboot or sleep falls between two Stops | The Stop is checked as usual (never taken for an overlap) | `test_gate_hook.py::test_a_wall_clock_set_back_does_not_skip_the_next_stop`, `::test_a_monotonic_clock_that_started_again_does_not_skip_the_next_stop` |
| The event log lies in the project and is not ignored | Blocks as usual, keeps no failure state (`state_commit`, `tree`, `ref` null) | `test_gate_hook.py::test_an_event_log_inside_the_project_and_not_ignored_keeps_no_failure_state` |
| The state cannot be saved after a gate passed or failed | No event is written either (a later Stop would repeat it) | `test_gate_hook.py::test_events_are_written_only_once_the_state_is_saved` |
| A Stop ends between its two saves (killed, or the second save fails) | Its events are in the state's `outbox`: the next UserPromptSubmit or Stop writes them first; the event log drops repeated `event_id`s, so none is lost or counted twice; the provisional end mark keeps a Stop that overlapped it from answering | `test_gate_hook.py::test_a_stop_cut_short_loses_no_event_and_counts_none_twice`, `::test_the_next_instruction_writes_what_a_cut_short_stop_left` |
| The hook, `repeat confirm` or `repeat ignore` is stopped between its saves, or two of them run at once | The next one to take `~/.faildex/repeat.lock` replays the outbox: the index line, the events and the `repeat.json` change are each there once, in order | `test_repeat_state.py::test_a_hook_stopped_at_a_save_point_is_finished_by_the_next`, `::test_a_confirm_stopped_at_a_save_point_is_finished_by_the_next`, `::test_changes_to_repeat_json_are_replayed_in_their_order`, `::test_two_sessions_at_once_index_every_instruction_once`, `::test_two_confirms_at_once_write_each_review_once` |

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

## Repeated requests and requirement lists

These two work in any folder, inside a git repository or not, with no gate file. They
read and keep ids, keys and counts; the words of an instruction or a report stay in the
conversation.

### Repeated requests

On every UserPromptSubmit the instruction, whole, is made normal (NFKC, casefolded, every
punctuation, blank and control character removed) and, when 2 to 200 characters are
left, keyed by the first 16 hex digits of its sha256. `~/.faildex/prompt-keys.jsonl`
gets one line: the key, the instruction id, the conversation, the time and the project
(null outside a repository). Never the words. Left out: text starting, after leading
blanks, with `<`, `[` or `/` (system lines, slash commands) or with one of the
`agent_prompt_prefixes` of `~/.faildex/config.json`, a go-ahead word (`진행`, `계속`,
`승인`, `ok`, `continue`, `proceed`, ...), and a sentence or key under `ignore` in
`~/.faildex/repeat.json`. `FAILDEX_REPEAT=0` turns it off.

When another instruction has the same key, the hook writes a `prompt_repeat` event (the
key, how many earlier instructions, how many conversations). By default it tells the
agent nothing more: in the author's own logs the exact match caught none of 15 repeated
corrections (they come back reworded; [correction candidates](#correction-candidates)
look for those), and the ask step below worked 1 time in 4. `"repeat_note": "note"` in
`~/.faildex/config.json` (or `FAILDEX_REPEAT_NOTE=note`) brings the note back:

```text
[faildex repeat] The user has sent this same request in 1 earlier instruction(s): "핵심요약". If it corrects how you answered before, apply it now and in later answers without being asked. If it is a routine request, ignore this note.
```

With `"repeat_note": "ask"`, once the request has come in 3 or more instructions over 2
or more conversations, the note also asks the agent to ask you, once, whether to record
it as a correction, and
gives it the commands, words included and single-quoted for the shell, so a backtick
or `$` in them runs nothing: `faildex repeat confirm KEY --text '핵심요약'`. If
you agree, the agent runs it: faildex makes `--text` normal again and records nothing
unless it gives KEY (exit code 1 otherwise), as the index keeps no words and no
conversation log is read again. Every instruction of that key gets a `review` event
(your correction; its text is the normal form; `recorded_by` `faildex:repeat-confirm`),
and the key is kept under
`confirmed` in `~/.faildex/repeat.json`, so each later instruction of it is recorded at
once. `--finding FKEY` joins it to a finding recorded before. Event ids come from the
instruction and the key, so running it again, or a hook that runs twice, loads each event
once. If you decline, the agent runs `faildex repeat ignore KEY` (`--text` optional,
checked the same way): no more notes about it.
From there a confirmed request is a finding like any other: `faildex findings` lists it,
and one people raised in two instructions is a gate candidate. When a gate of the
project, or a report gate, comes from that finding and the request still comes back, the
note adds that the gate has a gap.

The index (`~/.faildex/prompt-keys.jsonl`), the outbox (`~/.faildex/repeat-outbox.jsonl`)
and `~/.faildex/repeat.json` change only under one lock, `~/.faildex/repeat.lock`, taken
by the hook, `repeat confirm`, `repeat ignore` and `findings --scan-prompts` alike. Each
change is first put in the outbox, one line holding the index lines, the events and the
`repeat.json` change, and only then applied; the events go to the event log after the
lock is let go, and the entry leaves the outbox after that, under the lock again.
Whoever takes the lock replays the outbox first: index lines the index lacks are added,
`repeat.json` changes are applied in their order, the events are sent again. So a hook
or a command stopped at any point leaves nothing half done past the next run, and as
event ids come from what they are about, an event sent twice is loaded once. A
`repeat.json` change stays in the outbox while an entry before it waits, so a replay
never puts back what a later change took away. The hook waits at most 0.2 s for the
lock and takes at most 1 s in all, apart from the gates' start: past that it begins
nothing new (no replay step, no event), and what is left waits in the outbox. Sending
stops 0.05 s early, and the entries already sent always leave the outbox, so a slow
event log still gets through it, a few entries per run, without sending any twice; the index keeps at most
20,000 lines (then the oldest go, down to 15,000). `faildex findings --scan-prompts [--days
N]` fills the index from your Claude Code logs of the last N days (30 by default, at
most 3,650; not conversations run in a temporary folder) and lists the requests sent in
two or more instructions, with their words on the screen only. It does not take
`--scenario`, `--json` or `--store`, and refuses them (exit code 2). When the request
holds a backtick, the note gives each command on a line of its own rather than in an
inline code span, which the backtick would end.

### Correction candidates

A correction usually comes back in other words, so the same UserPromptSubmit also looks
for correction expressions: 70 fixed patterns, 62 Korean (`그게 아니라`, `말했잖`,
`다시 만들`, `빠졌`, ...) and 8 English (`not what`, `I said`, `again`, `wrong`, `instead`,
`don't`, `stop`), searched in the first 600 characters, `<pasted_content ...>` tags
taken out (`faildex corrections --patterns` lists them with their ids, `ko01` to `ko62`
and `en01` to `en08`). The same instructions are left out as from the repeat index;
`FAILDEX_CORRECTIONS=0`, or `"correction_candidates": false` in
`~/.faildex/config.json`, turns it off. On the author's 586 labeled instructions the set
marks 51 of the 58 corrections and 108 instructions in all (precision 0.47, tuned on that
same set, so optimistic).

A match is a candidate, not a finding, so the model is given nothing: the hook writes one
`correction_candidate` event (the instruction id, a 16-hex key of its whole normal form,
the same as the repeat key when that has one, and the matched pattern ids; never the
words; its id comes from the instruction and the key, so a hook that runs twice loads it
once) and shows you one line as `systemMessage`:

```text
faildex: correction candidate recorded (ko02, ko03); nothing was sent to the agent. `faildex corrections` counts them.
```

When the requirement-list instruction also applies, the output is JSON with that line as
`systemMessage` and the instruction as `hookSpecificOutput.additionalContext`; with no
candidate it stays plain text as before. `faildex corrections [--days N] [--events FILE]`
counts the candidates of the last N days (30 by default) by day (UTC) and pattern. The
event makes no node in the graph.

### Requirement lists

An instruction of 200 characters or more, or with two or more lines that start like a
list item (`-`, `*`, `•`, `1.` to `99.`, `①` to `⑳`), gets a requirement list (not in plan
mode; the same instructions are left out as from the repeat index; `FAILDEX_ASKS=0`
turns it off). UserPromptSubmit tells the agent to write it to
`~/.faildex/asks/<conversation id>/<prompt id>.json` as
`{"items":[{"id":"R1","text":"...","status":"todo|done|narrowed|dropped","note":"..."}]}`,
and names the limits the check holds it to: a `text` of one line of at most 120
characters, a `note` of at most 200.
The agent writes it; faildex only reads it. Lists older than 7 days are removed, by
each instruction's hook in at most 0.2 seconds; what is left waits for the next.

At Stop the list is checked, and the first of these that holds blocks the report:

| Reason | When |
|---|---|
| `asks_missing` | No file, not JSON (or nested too deep), or no items, and no list with ids was found earlier in the instruction. It blocks once per instruction; still missing at the next Stop, the report goes (escaped, `missing`), as the session may not be allowed to write there, and a missing list never blocks again in that instruction, whatever else blocks |
| `asks_invalid` | Not 1 to 50 items each with a unique id `R1` to `R99`, a status of the four, a one-line `text` of at most 120 characters, and a `note` of at most 200 (required when narrowed or dropped) |
| `asks_removed` | An id the list had at the first Stop that found a list is gone (its ids in the right form count, the first 50, even when other fields were not). A list deleted, or made unreadable, after that has lost all its ids: this, not `asks_missing` |
| `asks_open` | An item is still `todo` |
| `asks_silent` | An item narrowed or dropped that the report does not own up to: a line of the report must hold its id (`R2` is not `R20`) and one of `narrowed`, `dropped`, `skipped`, `omitted`, `reduced`, `줄임`, `줄였`, `줄여`, `축소`, `뺌`, `뺐`, `빼고`, `제외`, `생략` |

The block text holds the reason and the item ids only (an item with no usable id by its
place, `#2`). Events: `asks_blocked` (`reason`, `items`, `attempt`, `blocked`),
`asks_caught` (`runs_to_pass`) when it passes after a block, `asks_escaped` (`reason`:
`cap`, `unchanged`, `missing` or `exempt`). An event's `items` holds ids `R1` to `R99`
only.

### One Stop for every check

The project's gates, your report gates (`~/.faildex/report-gates.json`, see
`docs/report-gates.md`) and the requirement list run in one Stop, in that order, and
share one count of blocks: 3 per instruction in all. Failures of several kinds go in one
block text, a paragraph each; a kind let go meanwhile is told at its end. Each kind is
let go, as escaped, when what it judged has not changed since it blocked: the working
tree for the project's gates, the report for a report gate, the list file and the report
for the list. A kind let go stays let go, without a word or an event more, while that
value stays the same, however many Stops another kind keeps blocking; when it changes,
the kind is judged again. The report gates and the list do not block in plan mode, or a
report that asks you something (its last line that is not blank ends with `?`, and it
has at most 1,000 characters); the project's gates are judged as before. Such a report
may end the instruction, so when that Stop blocks nothing, a report gate or the list that
blocked earlier and still waits is let go there, as escaped (`exempt`); while the
project's gates block that Stop, the instruction goes on and they keep waiting, each with
the report it was last blocked on, so the same report after the question is let go as
`unchanged`. A report gate's events are
`gate_failed`, `gate_caught` and `gate_escaped` with `gate` `user:<id>`, `project` null,
`origin` `user`, `sig` the gate's id and `sig_kind` `report`. A report gate in `shadow`
mode (the mode `gate init --report` writes) takes no part in the count: when it fails it
only appends `gate_would_block` (the gate, a reason code such as `status_missing` or
`not_korean`, the Stop's ids; never the report), once for each instruction, which
`faildex gate list --report` counts, and a gate with `sessions: "human"` is
not run in `claude -p`, the Agent SDK, a session with a variable of its `agent_env` set,
or an instruction that starts with one of `agent_prompt_prefixes`.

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
- **A failure the agent hides is not seen.** A shell call that ends well although a
  command in it failed (`cmd; echo $?`, `cmd || true`) reports no failure: no notice
  follows it and it is not recorded as a failed call. The Stop gate still judges the
  finished files, so a gate catches what such a command left wrong.
- **Some gates can only be adopted without replay.** A gate that needs a tool, a service
  or an ignored file from outside the repository cannot run in the clean copy that
  `gate adopt` replays the recorded states in; it can be adopted only with `--no-replay`
  (recorded as `replay: none`), and nothing then shows that it catches the finding.
- **The way of working is an estimate.** `in`, `on` and `out` are a classification
  estimated from the log (entrypoint and permission mode), not something the person
  declared; counts per way carry their sample size.
- **A requirement list holds what the agent wrote.** An item marked `done` that was not
  done, and a requirement the agent left out of the list from the start, are not caught
  by the list; your next request for it is, by the repeat index.
- **Repeats are exact once made normal.** The same request in other words has another
  key; it is not counted with the first.
- **Rules files are loaded whole.** Whatever an agent loads at session start (the rules
  file, these hooks' notices) costs tokens in every session. Approved rules therefore
  carry no `Evidence:` line, and a tool rule reaches only the agents whose sessions produced
  it; the evidence stays in `~/.faildex/rules-evidence.md` (`faildex rules --evidence ID`,
  `faildex rules --slim` for a file written before; see the README).
- **A rule is narrowed only on the store's word.** `--slim` gives a rule to fewer agents
  only when your store has its failure from tool calls alone; a rule about a shell command
  reaches every agent. Run without a readable store of your own, `--slim` records every
  rule for every agent, and a later `--slim` does not narrow them.
- **A tool rule widens on `--approve N` only.** When another agent's sessions hit a
  failure whose rule is recorded for one agent, `faildex rules --approve N` adds that agent
  (and writes the line to the Claude Code file when it is Claude Code); `--auto` lists no
  failure that already has a rule, so it never widens one.
- **Other agents' copies keep the file's order.** A line written by hand lands after the
  rules a copy already holds, unless a rule recorded for other agents only was approved
  after the file's last rule: then that rule comes after the new line, and the copy's end
  changes once.
- **The record is written after the rules file.** If the record cannot be written, the
  rule lines are in the rules file without their evidence, and a rule for other agents only
  is not written anywhere; faildex says so, and approving them again records them.
- **The synthetic scenario is invented.** Its numbers describe its five made-up
  conversations and nothing else.
