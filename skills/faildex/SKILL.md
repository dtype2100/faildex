---
name: faildex
description: When a command fails, read this skill before retrying it. Use when a shell command has just failed, when about to retry a command that failed earlier, or when the user asks which mistakes keep recurring across agent sessions or wants rules written from them.
---

# faildex

faildex keeps a graph of past agent sessions: which commands failed, with what
failure, and what the session did next that worked.

## Before retrying a failed command

Run `faildex check "<the command>"`. Each line it prints is a failure this
command has hit in at least two earlier sessions, with the recovery on record.
It stays silent for failures that are under 3% of the command's recorded runs,
so no output means nothing frequent is known, not that the command never failed;
proceed normally. `faildex rules` lists every recurring failure.

If the MCP server is connected, call `preflight` with the command instead, and
`evidence` with a failure key to see the sessions and log lines behind it. Use the
MCP tools whenever they are there: a sandboxed shell may refuse to run `faildex`.

## When asked what keeps going wrong

Run `faildex rules`. It lists proposals, best first, each with evidence pointers.
If the MCP server is connected, call `recurring` instead, and `evidence` with a
failure key for the sessions behind it. For one failed instruction, run
`faildex intent show <id>` (ids from `faildex intent list`), or call `intent` with the id.
The `intent` tool gives each finding's key and severity only: a finding's text stays in
the person's event log, and `faildex intent show <id>` shows it in their terminal.
Show them to the user. Write a rule only
after the user picks it: `faildex rules --approve <numbers> --to ~/faildex-rules.md`.
That file is what `faildex link` wires into the agents' instructions, so new
sessions follow it.

## When a gate stops you as you finish

A Stop hook reply that starts with `[faildex gate` means a check of the project's files
failed. Read the reason: the gate, its signature, the end of its output, and what earlier
instructions changed to get past the same failure. Fix the cause in the work, then
finish again. Do not edit the gate, the files it lists or `faildex-gates.json` to make it
pass: a changed gate is not trusted and blocks too. If you need the user's answer first,
ask and stop.

## When the user's own logs are not indexed yet

`faildex check` then answers from the public demo store. Suggest
`faildex ingest` (it finds the default log folders of Claude Code, Codex,
Cursor and Antigravity; the store stays on this machine).

## Limits to state when reporting

- A recovery means the same command succeeded within five calls after it failed.
  The graph does not store raw commands, so it cannot say what was changed.
- Counts are per failure key; keys are normalized text and can merge distinct causes.
