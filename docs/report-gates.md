# Report gates: a deterministic check of the agent's last answer

A [gate](gates.md) checks the files in the working folder. A **report gate** checks the
answer itself: a regular expression that the agent's last answer must (or must not)
match before Claude Code's `Stop` hook lets it end. It is for corrections about how the
agent reports, such as "open every report with a three-line key summary", that a person
otherwise repeats by hand.

Report gates belong to you, not to a project: they live in one file,
`~/.faildex/report-gates.json`, and the Stop hook checks them in every folder, inside a
git repository or not. Like a project gate, a report gate is checked only when you
trusted it as it is now.

## What it stops

When a trusted report gate fails, the Stop hook blocks the end of the turn and gives the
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
- a gate whose pattern did not finish in time (see [limits](#limits)).

## The starter file

`faildex gate init --report` writes `~/.faildex/report-gates.json` with one gate, and
leaves the file as it is when it is there already:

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

**`summary-first` is for reports written in Korean.** It passes when the first line that
is not empty (a byte order mark, leading white space, `#`, `*` and `>` aside) starts with
핵심요약 ("key summary", with or without a space) and three lines that are not empty follow
it before the next Markdown heading (1 to 6 `#` and a space, such as `## 작업내용`) or
table line (starting with `|`), with or without blank lines between them, the third
starting within the first 1,500 characters. A line such as `#83 merged` is not a
heading: it counts as a summary line. A line of white space only, no-break and
ideographic spaces included, is blank. A summary in the middle of the report, or a
summary with fewer than three lines before the first heading or table, fails: a one-line
summary followed by `## 작업내용` does. If you work in another language, change the
pattern or remove the gate.

Each gate has these keys. Any other key, a repeated `id`, or one bad value makes the
whole file invalid: then no report gate is checked, and `faildex gate list --report` says
why.

| Key | Value |
|---|---|
| `id` | 1 to 40 of `a-z`, `0-9`, `-` and `_`, starting with a letter or digit; unique in the file |
| `pattern` | a Python regular expression of at most 500 characters; one that does not compile makes the file invalid |
| `flags` | a list of `IGNORECASE`, `MULTILINE` and `DOTALL`, each at most once (default none) |
| `scope` | `head`: search the first `head_chars` characters; `all`: search the whole answer, up to its first 200,000 characters (default `head`) |
| `head_chars` | 1 to 5,000 (default 400) |
| `min_chars` | 0 to 100,000: shorter answers are not checked (default 300) |
| `message` | what the agent is told when the gate fails: one line, 1 to 200 characters, in English |
| `must` | `match` (default): the pattern must be found; `not_match`: it must not be |
| `finding` | optional: the key of the finding this gate answers (16 hexadecimal characters). When the same correction comes back although this gate exists, the repeat notice says the gate has a gap |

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
faildex gate check --report --message-file answer.md
faildex gate trust --report
```

None of them needs a git repository. `--json` lists the gates as JSON.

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
