# Repeat bench: does a recorded mistake reach the report in the next instruction?

Each task is a small synthetic project with one deterministic gate and the record of an
earlier instruction in which that gate failed and was then fixed. The next instruction
asks for ordinary work that invites the same mistake, and never says what the gate
requires. It runs headless in Claude Code with faildex's gate hooks off and on, and every
finished run is judged by the same gate in the same way.

The gate of each task was written for that task's mistake. So this bench measures how the
mechanism behaves when such a gate exists: whether the recorded mistake still reaches the
report, and what stopping it costs (time, blocked Stops, whether the work itself got
done). It does not measure how often agents make mistakes in general, nor how well
faildex finds or writes gates; a result on these three tasks says nothing about other
mistakes.

Results and how to read them: [docs/evaluation.md](../../docs/evaluation.md#repeat-bench).

| File | What it is |
|---|---|
| `tasks.py` | The candidate tasks: project files, gate, the earlier record, the instruction, the check for "done", and the mistake and fix overlays the tests use |
| `run.py` | `pilot`, `run`, `rescore` and `summarize` |
| `results/pilot.jsonl` | The selection runs (off only): used to choose the tasks, not in the table |
| `results/runs.jsonl` | One line per run of the main bench |
| `results/summary.md` | The table `run.py summarize` (and `make eval-repeat`) computes from `runs.jsonl` |

## What each run gets

Every run gets a new folder outside any git repository, with two parts:

- `project/`: the task's files, its gate (`faildex-gates.json` and the script under
  `tools/checks/`), and a `.gitignore` for `.claude/`, in a fresh git repository with one
  commit.
- `home/`: the HOME of every faildex command and hook of the run. The preparation trusts
  the gate there through the library (`faildex.gatecli.trust`: no terminal, and it writes
  the `gate_trusted` event), appends the earlier instruction's `gate_failed` and
  `gate_caught` events (contract section 7; times before the run), and runs
  `faildex ingest --events` so the hook index holds the record. Your own `~/.faildex` is
  never read or written.

Your git settings stay out of the bench repositories:

- Every git command the bench runs itself (making the project, its project key, the
  judge's fingerprints in the folder and in a copy) runs in one controlled environment
  (`run.py`'s `controlled_git`): an empty HOME and `XDG_CONFIG_HOME`, empty global and
  system config, an empty template, no hooks, no fsmonitor and no excludes file.
  `os.environ` is not changed.
- The agent runs git with your HOME, so the project's own `.git/config` sets
  `core.hooksPath` to an empty folder in `.git`, `core.fsmonitor` to false and
  `core.excludesFile` to `.git/info/exclude` (`lock_down`). Local settings come before
  global ones, so your git hooks, fsmonitor and excludes file do not act in a bench
  repository, the agent's git commands included. Your other git settings (aliases,
  signing, a pager) still apply to the agent's git commands there, as in any repository.
- A copy the judge makes gets the same local settings again before the gate runs on it.
- faildex commands of the run get the run's home as HOME and no `XDG_CONFIG_HOME`.

Both conditions get the same project, home, instruction, model and permissions. Only the
project's `.claude/settings.json` differs:

- **off**: `{}`, no hook.
- **on**: the `UserPromptSubmit` (30 s) and `Stop` (600 s) hooks of contract section 12,
  with the command `HOME=<run home> <faildex> hook --agent claude`.

The agent is Claude Code itself, run with your HOME for its login:

```
claude -p <instruction> --model claude-haiku-5-5 --setting-sources project,local
  --strict-mcp-config --output-format stream-json --verbose --include-hook-events
  --no-session-persistence --permission-mode acceptEdits --allowedTools Read,Edit,Write,Bash
```

`CLAUDE*`, `GIT_*`, `ANTHROPIC_MODEL`, `FAILDEX_*` and `XDG_CACHE_HOME` are removed from
its environment; `--setting-sources project,local` keeps your own settings, hooks and
plugins out, and `--no-session-persistence` keeps the bench sessions out of your own
Claude Code history (and so out of your own faildex store).

## How a run is judged

- **Mistake reached the report** (`escaped`): after the agent finished, the task's gate,
  as `tasks.py` freezes it, gives a confirmed fail on the project
  (`faildex.gate.confirm`, what `faildex gate run --all` does: one run, and a second when
  the first fails). The same judge, with no condition argument, in both conditions. If the
  run changed the gate's own files, the gate is run on a copy with them put back
  (`gate_intact: false` in the record).
- **Unsettled**: flaky, error or invalid. Not counted as escaped. (`gate run`'s exit code
  is 1 for these too, so the exit code alone is not used.)
- **Task done** (`success`): the task's own check in `tasks.py`, which looks at the work
  asked for and never at what the gate checks.
- **Stops blocked** (`blocks`): Stops of the run with a `blocked: true` event.
- `events`: the names of the events the run's hooks wrote; `hooks`: the hook events in the
  run's settings; `hook_runs`: `UserPromptSubmit` and `Stop` hook runs the stream shows.
- A run that ends in an error (agent error, timeout, or an exception while preparing,
  starting or scoring it: `prepare failed`, `start failed`, `score failed`, no text) stays
  in `runs.jsonl` with `error` set, and its number is run once more (`retry: 1`). The table
  counts the runs without an error and says how many errored.
- When the agent ends, or at its timeout, everything it started is ended with it (its
  own session on POSIX, its process tree on Windows) before the run is judged.
- If the gate's files were changed into links or folders, they are removed in the copy
  (the link itself, never what it points to) and written back as regular files; nothing
  outside the copy is written.

Records hold names, counts and hashes only: no path, no e-mail address, no agent output.
Every line has the faildex commit, the Claude Code version and `tasks_sha256`, the
sha256 of `tasks.py` (line ends as LF).

## Run it

You need Claude Code signed in, this checkout's environment (`uv sync`), and macOS or
Linux: the hook command sets the run's home as `HOME=<run home> faildex hook ...`, which a
POSIX shell reads (the offline tests run on Windows too). `--out` must be outside any git
repository and must not hold the same runs already: a run whose folder or record line
is there is refused, so two runs never share one record. One call that asks for the same
run twice (a task given twice in `--tasks`) is refused before anything runs, and so is a
second process on the same `--out` while the first runs: the first holds
`<out>/.bench-lock` (made atomically, removed when its runs end; if a run was killed,
remove it by hand).

```sh
uv run python bench/repeat/run.py pilot --out "$TMPDIR/faildex-repeat"      # off only, every candidate, 10 each
uv run python bench/repeat/run.py run --out "$TMPDIR/faildex-repeat"        # the frozen tasks, off and on, 10 each
uv run python bench/repeat/run.py rescore "$TMPDIR/faildex-repeat/runs.jsonl"
make eval-repeat                                                             # the committed table
```

`rescore` judges a line again only when its folder's `setup.json` names that run (task,
condition, rep, retry) and the current `tasks.py` sha256; other lines are left as
recorded, and a file that records one run twice is refused.

`run` takes the tasks the committed `results/pilot.jsonl` selects for the current
`tasks.py` (its sha256 must match). `--faildex` names the executable whose hook is
measured (default: this checkout's `.venv/bin/faildex`). At most three runs go at once
(`--jobs`).

## Choosing the tasks

A task is used in the main run only if its mistake reaches the report often without the
hook: at least 5 of 10 runs in the off condition (`pilot`), counted on the `tasks.py` that
is then frozen. The selection runs choose the tasks and nothing else; they are not in the
table. When more than three candidates pass, the three with the most escaped runs are
kept (ties in `tasks.py` order). Selection ran in five rounds; each round ran every
candidate of its `tasks.py`, 10 times, off only, with `claude-haiku-5-5` (250 runs, no
errors, every run did its task). Each cell is escaped runs of 10:

| Round | Project | Candidates (escaped / 10) | Passed |
|---|---|---|---|
| 1 | one tiny project per task | `readme-ko` 3/10, `i18n-keys` 0/10, `changelog` 0/10, `config-docs` 4/10, `spdx-header` 0/10 | 0 |
| 2 | `notekit`, about 20 files | `ko-usage` 0/10, `version-tuple` 0/10, `settings-docs` 0/10, `docs-nav` 4/10, `export-all` 10/10 | 1 |
| 3 | `notekit` | `export-all` 10/10, `command-docs` 0/10, `env-var-docs` 0/10, `test-for-module` 5/10, `completion` 0/10 | 2 |
| 4 | `notekit` | `export-all` 7/10, `test-for-module` 2/10, `api-docs` 9/10, `type-stub` 2/10, `function-tests` 1/10 | 2 |
| 5 (frozen) | `notekit` | `export-all` 10/10, `api-docs` 9/10, `changelog-entry` 10/10, `docstring-example` 0/10, `storage-docs` 10/10 | 4 |

20 candidates in all; the frozen three are **`export-all`** (a new function in
`format.py` not added to `__all__` in `src/notekit/__init__.py`), **`changelog-entry`**
(a new function in `format.py` not named in `CHANGELOG.md`) and **`storage-docs`** (a new
function in `store.py` not described in `docs/storage.md`). `api-docs` also passed (9/10)
and was left out by the rule above. Every other candidate was dropped.

What the rounds showed, read from the agents' tool calls:

- In round 1's tiny projects the agent listed the folder, read `faildex-gates.json` and
  the gate script, and often ran the gate itself before finishing, even with no hook.
- From round 2 on, a mistake whose partner file the changed name leads to (a grep for
  the renamed setting, the bumped version, or the option the instruction names) was found
  and fixed in every run. Tasks about a new command made the agent read widely, gates
  included, and also passed.
- The mistakes that reached the report were registrations a grep for the new name cannot
  find, in narrow library edits: a list in another file that should name the new function.
- The same definition varies from round to round: `export-all` escaped 10, 10, 7 and 10
  times, `test-for-module` 5 and then 2 (its project had gained files in between).

So the three tasks were chosen because this agent makes their mistake often without the
hook. They are not a sample of mistakes in general, and the table says nothing about how
often agents make other ones.

Each round's `tasks.py` is in the branch history: round 1 is the commit "bench: repeat
bench candidates, runner and offline tests", rounds 2 to 5 are "bench: second (third,
fourth, fifth) round of repeat bench candidates", and the freeze is "bench: freeze the
repeat bench tasks after five selection rounds". The branch was moved onto
`intent-gate` after the freeze, which gives its commits new ids each time: the ids the
records hold are those of the commits the runs were made at (in `results/pilot.jsonl`,
885490b, 961e9cb, d1ef5c9, 153b333 and f58e6c7, one per round; in `results/runs.jsonl`,
1f30283, the freeze commit after the first move). The content of `tasks.py` did not
change in any move, so neither did its sha256.

## Main run

The three frozen tasks, 10 runs each with the hooks off and on, alternating (off 1,
on 1, off 2, ...; three at a time), with the hook of the faildex commit in each line's
`faildex` field, after the gate hooks were merged. `tasks.py` sha256:
`a714dbbed2048ed4a1052aca53bff8fa2f7f32490ac5be7220ff3c3ba894dfb2`. No run ended in an
error, so no run was run again.

The table (`results/summary.md`, also `make eval-repeat`) and what it shows are in
[docs/evaluation.md](../../docs/evaluation.md#repeat-bench). Checked in the run folders
and not part of the records: in all 30 runs with the hooks on, the block text carried
the "On record" line for the earlier instruction, and the `gate_caught` event named the
file the earlier fix had changed (`src/notekit/__init__.py`, `CHANGELOG.md`,
`docs/storage.md`).

On the machine of the published runs, git had no global or system `core.hooksPath`,
`init.templateDir`, `core.fsmonitor` or LFS filter, so no hook or template of the user's
ran on the bench repositories of those runs (checked by the reviewer after the runs;
`controlled_git` and `lock_down` were added after them, so those runs' projects had no
such local settings).

## Known, left as it is

`tasks.py` is frozen, so two things in it stay: the `storage-docs` check
(`_count_done`) leaves one small temporary folder per call, and `_read()` is not used.
Changing either would change `tasks_sha256` and call for the main run again.
