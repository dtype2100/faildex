# Report gates: a deterministic check of the agent's last answer

A [gate](gates.md) checks the files in the working folder. A **report gate** checks the
answer itself: a regular expression that the agent's last answer must (or must not)
match, or a built-in template (`status-summary`, `lang-ko`), before Claude Code's `Stop`
hook lets it end. It is for corrections about how the
agent reports, such as "open every report with a three-line key summary", that a person
otherwise repeats by hand.

Report gates belong to you, not to a project: they live in one file,
`~/.faildex/report-gates.json`, and the Stop hook checks them in every folder, inside a
git repository or not. Like a project gate, a report gate is checked only when you
trusted it as it is now.

## What it stops

When a trusted report gate in `enforce` mode fails, the Stop hook blocks the end of the turn and gives the
agent the gate's `message`, one line in English. The agent writes the answer again, and
the next Stop checks the new answer. The block follows the same rules as a project
gate's: at most three blocks for one instruction in all, and an answer that did not
change since the block is let go and recorded as escaped (`gate_escaped`). The events
name the gate `user:<id>` and carry no project.

A report gate does not block:

- an answer shorter than the gate's `min_chars` (counted without the white space at its
  start and end);
- a turn in plan mode (`permission_mode` `plan`);
- a short question: the last line that is not empty ends with `?` and the answer has at
  most 1,000 characters;
- a gate whose pattern did not finish in time (see [limits](#limits));
- for a template gate, an answer that starts with `{` or `[` (JSON for a program);
- a gate in `shadow` mode, or one limited to `sessions: "human"` in a session no person
  directs (see below).

## Shadow mode: record, do not block

A gate with `"mode": "shadow"` is checked like any other, trusted ones only, but never
blocks. When it fails, the Stop hook appends a `gate_would_block` event to
`~/.faildex/events.jsonl`: the gate (`user:<id>`), its trust hash, a reason code
(`status_missing`, `summary_missing`, `summary_short`, `not_korean`, or `no_match` and
`forbidden_match` for a pattern), the session and instruction ids, the Stop's sequence
and the time. It never holds the answer's words. A gate is recorded once for each
instruction: when another check blocks and the agent answers again, the next Stops of
that instruction add nothing for it. `faildex gate list --report` counts them for each
gate (once per session, instruction and gate, so a log written before this rule counts
the same), with the reason codes and the first and last time; `--json` gives the same as
`would_block`. Read them before you set `"mode": "enforce"` (the default when `mode` is
not written, so a gate written before shadow mode existed keeps blocking).

## The starter file

`faildex gate init --report` writes `~/.faildex/report-gates.json` with two gates, both
in shadow mode and for sessions a person directs, and leaves the file as it is when it
is there already:

```json
{
  "version": 1,
  "gates": [
    {
      "id": "status-summary",
      "template": "status-summary",
      "mode": "shadow",
      "sessions": "human"
    },
    {
      "id": "lang-ko",
      "template": "lang-ko",
      "mode": "shadow",
      "sessions": "human"
    }
  ]
}
```

A gate with `template` in place of `pattern` runs a built-in check:

- **`status-summary`** (answers of 1,500 characters or more): among the first four lines
  that are not blank, one is a heading line: Markdown marks (`#`, `*`, `>`, `_`, `` ` ``)
  and a section number (`1.`, `2)`, `II.`) aside, it starts with one of `headings` (default `핵심요약`, `핵심 요약`, `Key summary`;
  white space and case aside) and at most 20 more characters follow, such as `(3줄)` or
  `:` (a sentence that names the summary, such as "The key summary is below", is not a
  heading). The line before it is a status line of 1 to `status_chars` characters, marks
  aside (default 40, at most 200), such as `완료했습니다.` or `**미완료: 테스트 1개 실패**`;
  a Markdown heading (a title such as `# F1 보고서`), a thematic break (`---`) or a table
  line is not one. The three lines after it that are not blank are neither a Markdown
  heading nor a table line; they need not be list items. Reason codes: `status_missing`
  (the heading is the first line, or the line before it is not a status line),
  `summary_missing` (no heading line in the first four lines), `summary_short` (fewer
  than three summary lines before a heading or table).
- **`lang-ko`** (answers of 300 characters or more): fails (`not_korean`) when Hangul is
  less than 20% of the letters, code aside: fenced code blocks (```` ``` ```` or `~~~`),
  indented code lines (4 spaces or a tab first, no Hangul, not a list item), `inline
  code`, and paths, URLs and identifiers written without backticks (letters and digits
  joined by `/`, `\`, `.`, `_`, `:`, `=` or `@`, such as `src/faildex/gate.py:12`,
  `session_id` or `KEY=value`). An answer with no letter left passes. English words
  with no such mark (`main`, `PR`, `hook`) still count as English.

`min_chars` and `message` may be written to replace the template's defaults; `pattern`,
`flags`, `scope`, `head_chars` and `must` may not be written with a template.

The v1 example, a pattern gate that blocks when the first line is not 핵심요약, is
`reportgate.summary_first()`; write it into the file yourself if you want it:

```json
{
  "version": 1,
  "gates": [
    {
      "id": "summary-first",
      "pattern": "\\A\\ufeff?\\s*(?:[#*>][^\\S\\n]*)*핵심[^\\S\\n]*요약[^\\n]*\\n(?:[^\\S\\n]*\\n)*(?:[^\\S\\n]*(?!#{1,6}(?:\\s|\\Z))[^\\s|][^\\n]*(?:\\n(?:[^\\S\\n]*\\n)*|\\Z)){3}",
      "flags": [],
      "scope": "head",
      "head_chars": 1500,
      "min_chars": 300,
      "message": "Open the report with a three-line key summary (핵심요약)."
    }
  ]
}
```

It passes when the first line that is not empty (a byte order mark, leading white space,
`#`, `*` and `>` aside) starts with 핵심요약 and three lines that are not empty follow it
before the next Markdown heading or table line, the third starting within the first
1,500 characters. A report that opens with a status line before the summary fails it:
use `status-summary` for that format.

## Which sessions: `sessions` and `agent_env`

`"sessions": "human"` limits a gate to sessions a person directs; `"all"` (the default)
checks every session. What a hook can tell, and what it cannot:

| Session | Told by | Detected |
|---|---|---|
| `claude -p` (headless) | `CLAUDE_CODE_ENTRYPOINT` is `sdk-cli` in Claude Code's environment, which the hook inherits; also when `claude -p` is started from a session's Bash tool, whose environment holds `cli` (Claude Code 2.1.337 sets the value, it does not keep the inherited one) | yes |
| Agent SDK | `CLAUDE_CODE_ENTRYPOINT` `sdk-ts` or `sdk-py` (any value starting with `sdk`) | yes |
| Terminal, desktop app, IDE | `cli`, `claude-desktop`, `claude-vscode`, ...: judged | yes (as a person) |
| An instruction another agent wrote | it starts with one of `agent_prompt_prefixes` in `~/.faildex/config.json` (read at `UserPromptSubmit`, kept for the instruction's Stops) | only with a prefix you configure |
| A pane another agent drives (herdr, Orca) | a variable named in the gate's `agent_env` is set and not empty; default `["FAILDEX_AGENT_DRIVEN"]`, which you set where you start such a session | only with a variable you set |
| A subagent | its stop is `SubagentStop`, which runs no report gate | not checked at all |
| A person typing in a pane another agent also drives | nothing tells them apart | no |

The hook input has no field for any of this: Claude Code documents `session_id`,
`prompt_id`, `transcript_path`, `cwd`, `permission_mode` and `hook_event_name` (and
`agent_id`/`agent_type` in a subagent), no entry point. Terminal tools set their own
variables in every pane, so they do not tell a person from an agent: herdr sets
`HERDR_PANE_ID`, `HERDR_ENV` and `HERDR_SOCKET_PATH` in each pane, a pane you type in
included; Orca sets `ORCA_PANE_KEY`, `ORCA_TAB_ID`, `ORCA_WORKTREE_ID`, and
`ORCA_AGENT_LAUNCH_TOKEN` for any agent it launches. Put one of them in `agent_env` only
when every session under it is agent-driven.

Claude Code also gives its hooks `CLAUDE_CODE_SESSION_ATTENDED` (`0` in `claude -p`, `1`
in an interactive session, as seen in version 2.1.337) and `CLAUDE_CODE_CHILD_SESSION`
(`1` in both). Neither is documented, so faildex does not read them; the second does not
tell the two apart anyway.

Each gate has these keys. Any other key, a repeated `id`, or one bad value makes the
whole file invalid: then no report gate is checked, and `faildex gate list --report` says
why.

| Key | Value |
|---|---|
| `id` | 1 to 40 of `a-z`, `0-9`, `-` and `_`, starting with a letter or digit; unique in the file |
| `pattern` | a Python regular expression of at most 500 characters; one that does not compile makes the file invalid. A gate has a `pattern` or a `template` |
| `flags` | a list of `IGNORECASE`, `MULTILINE` and `DOTALL`, each at most once (default none) |
| `scope` | `head`: search the first `head_chars` characters; `all`: search the whole answer, up to its first 200,000 characters (default `head`) |
| `head_chars` | 1 to 5,000 (default 400) |
| `min_chars` | 0 to 100,000: shorter answers are not checked (default 300) |
| `message` | what the agent is told when the gate fails: one line, 1 to 200 characters, in English |
| `must` | `match` (default): the pattern must be found; `not_match`: it must not be |
| `finding` | optional: the key of the finding this gate answers (16 hexadecimal characters). When the same correction comes back although this gate exists, the repeat notice says the gate has a gap |
| `template` | `status-summary` or `lang-ko`, in place of `pattern` (see above) |
| `headings` | `status-summary` only: 1 to 10 headings of at most 40 characters (default `핵심요약`, `핵심 요약`, `Key summary`) |
| `status_chars` | `status-summary` only: 1 to 200, the longest status line (default 40) |
| `mode` | `enforce` (default): block while it fails; `shadow`: record `gate_would_block`, never block |
| `sessions` | `all` (default) or `human`: only sessions a person directs |
| `agent_env` | the environment variables that mark a session another agent drives, for `sessions: "human"` (default `["FAILDEX_AGENT_DRIVEN"]`) |

`faildex gate check --report --message-file FILE` checks the text of a file (UTF-8, a
byte order mark at its start ignored) as if it were the agent's answer, against every
gate trusted or not, and prints each verdict. It exits 0 when no gate failed and 1 when
one did; use it to try a pattern before you trust it. Gates that are not trusted are
marked: the Stop hook skips them.

## Trust

`faildex gate trust --report [ID...]` records each report gate's **spec hash** (its
definition with the defaults filled in; key order and written defaults do not change it)
in `~/.faildex/gate-trust.json`, under `report_gates`, beside the project gates' entries,
and appends a `gate_trusted` event (gate `user:<id>`, no project). Change a gate and it is
`changed since trusted` until you trust it again; `faildex gate list --report` shows each
gate's state.

Like `gate trust`, it writes only when its standard input is a terminal. That stops an
agent from approving its own gate by accident; **it is not a security boundary**: anything
that runs commands as you can also edit the file.

## Commands

```bash
faildex gate init --report
faildex gate list --report
faildex gate list --report --json
faildex gate check --report --message-file answer.md
faildex gate trust --report
```

None of them needs a git repository. `--json` lists the gates as JSON: each gate's spec
(the definition its hash is made of, v2 defaults left out), `spec_sha256`, `trust`, for a
template gate `effective` (every value it runs with, defaults included: `min_chars`,
`mode`, `sessions`, `agent_env`, and `headings` and `status_chars` or `ko_share`), and
`would_block` (`instructions`, `reasons`, `first`, `last`, read from
`~/.faildex/events.jsonl`).

## Limits

- **A pattern sees only the form of the answer.** It can tell that the answer opens with
  a heading and three lines; it cannot tell whether those lines are a true summary. A
  one-line summary followed by three paragraphs without a heading between passes
  `summary-first`, and the agent can satisfy it with empty words. What the answer says is
  still yours to judge.
- **A slow pattern is skipped, not trusted to finish.** All the gates of one check run in
  a separate Python process (`python -I`) that is stopped after 2 seconds, or sooner when
  the Stop hook has less time left. A gate that did not finish is skipped and blocks
  nothing. Patterns are limited to 500 characters and read at most `head_chars` or
  200,000 characters, but a pattern that backtracks without end, such as `(a+)+$`, can
  still use those 2 seconds: write patterns that fail fast.
- **One file for every project.** A gate that suits one project's reports applies to all
  of them; keep project-specific checks in the project's gate file.
- The Stop check runs in Claude Code only; the commands work anywhere.
- **A template sees the form, not the content.** `status-summary` cannot tell that the
  status line says done or not done, only that a short line comes first. An answer that opens
  with a long sentence before the summary, or with the summary heading itself, fails it,
  and many agents write that way: in shadow mode it may record far more often than you
  would have corrected. Replayed over 30 days of one user's transcripts (answers cut to
  their first 500 and last 400 characters), it caught all 5 of the 5 format corrections
  on answers of 1,500 characters or more, and the two starter gates would have recorded
  about 310 instructions with `claude -p`, relayed instructions and agent-driven panes
  left out (about 480 with only `claude -p` left out): most long answers did not open
  with a status line and a summary. Keep it in shadow mode for a week, read the
  `gate_would_block` counts with `gate list --report`, and only then enforce it.
- `gate_would_block` events stay in the event log; `faildex ingest` does not load them
  into the graph.
