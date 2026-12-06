# Graph schema

| Node | Key | Other properties |
|---|---|---|
| `Session` | `id` = `<agent>:<session_id>` | `agent`, `session_id`, `started_at` |
| `Call` | `id` = `<agent>:<session_id>:<seq>` | `seq`, `tool`, `ok`, `ts`, `exit_code`, `source_path`, `source_line` |
| `Command` | `template` | — |
| `ErrorSig` | `sig` | `kind`: `text` (normalized failure text) or `exit` (`<command> exited <code>`, used when the failure printed nothing usable) |
| `Source` | `name` | `repo`, `revision`, `license`, `url` (public datasets only) |

| Relationship | Meaning |
|---|---|
| `(Session)-[:HAS_CALL]->(Call)` | the call belongs to the session |
| `(Call)-[:NEXT]->(Call)` | the next call of the same session, in the order the calls happened |
| `(Call)-[:RAN]->(Command)` | the normalized command the call ran |
| `(Call)-[:FAILED_WITH]->(ErrorSig)` | the normalized failure the call ended with |
| `(Session)-[:FROM]->(Source)` | the public dataset and revision the session was read from |

`Command` and `ErrorSig` are shared across sessions and agents. That sharing is what
turns separate session logs into one graph: a failure seen by one agent is one hop
away from every other session that hit it, and two hops from how it was fixed.

Every key has a uniqueness constraint. Writes are `MERGE`s on the key, so
re-ingesting the same logs changes nothing.
The graph stores pointers (`source_path`, `source_line`), never the raw text.

The single write path is `faildex.schema.ingest(db, records)`.

## Instructions, gates and reviews (private store only)

These add eight node kinds to the five above, thirteen in all. Neither the committed
`store/` nor `build-store` holds them; the synthetic scenario that ships with faildex
has its own store with `Session`, `Call`, `Command`, `ErrorSig`, `Intent`, `LoopStyle`,
`Gate`, `GateFailure`, `AgentReview`, `HumanReview`, `Reviewer` and `Finding` (all but
`Source`: no public dataset; `faildex intent list --scenario`).

`faildex ingest` on your own store also reads the event log that the gate hook and
`faildex review` write (`~/.faildex/events.jsonl`, or `--events FILE`). It records
failures only: an instruction gets a node only if a call failed under it, a gate failed
in it, or a review raised a finding on it. A gate that only passed, a review without
findings and an instruction that only succeeded leave nothing.

| Node | Key | Other properties |
|---|---|---|
| `Intent` | `id` = `<agent>:<conversation id>:<prompt id>` | `agent`, `session_id`, `prompt_id`, `ts` with `ts_source` (`line`: the instruction line; else `event`: the earliest event that names it, a notice included; else `call`: its earliest failed call), `kind` (`typed`, `system` or `unknown`), `prompt_sha256`, `source_path`, `source_line`, and the evidence of its way of working: `entrypoint`, `permission_mode`, `sidechain`, `prefix_match`, `loop_rule`, `loop_config` |
| `LoopStyle` | `id` = `in`, `on`, `out` or `unknown` | — |
| `Gate` | `id` = `<project hash>:<gate id>` | `project`, `name`, `first_seen`, `origin`, `finding`, `trust_sha256`, `trusted_at`, `replay` |
| `GateFailure` | `id` = `<intent>:<gate key>` | `ts`, `status` (`pending`, `caught` or `escaped`), `attempts`, `runs_to_pass` and `fixed_paths` (caught only), `exit_code`, `trust_sha256`, `state_commit`, `tree`, `ref`, `incomplete` |
| `AgentReview` | `id` = `<intent>:agent:<reviewer>:<round>` | `ts`, `model`, `round` |
| `HumanReview` | `id` = `<intent>:human:<event id>` | `ts`, `source`, `recorded_by` |
| `Reviewer` | `id` = `agent:<name>` or `human:<name>` | `kind`, `name` |
| `Finding` | `id` = finding key | `severity`, `first_seen`, `first_event` |

| Relationship | Meaning |
|---|---|
| `(Session)-[:HAS_INTENT]->(Intent)` | the instruction was given in that conversation |
| `(Call)-[:DURING]->(Intent)` | a failed call made while carrying out the instruction |
| `(Intent)-[:WORKED_IN]->(LoopStyle)` | how the person worked on it, as inferred from the log |
| `(GateFailure)-[:OF]->(Gate)`, `(GateFailure)-[:FOR]->(Intent)` | which gate failed, in which instruction |
| `(GateFailure)-[:FAILED_WITH]->(ErrorSig)` | each distinct signature it failed with; the same `ErrorSig` a failed command shares |
| `(AgentReview\|HumanReview)-[:REVIEWS]->(Intent)` | the instruction the review was about |
| `(AgentReview\|HumanReview)-[:BY]->(Reviewer)` | who reviewed |
| `(AgentReview\|HumanReview)-[:RAISED]->(Finding)` | a finding the review raised |
| `(Finding)-[:PROMOTED_TO]->(Gate)` | the gate adopted from the finding |

`Call` gains three properties on this path: `loop` (the way of working at that call;
a subagent's calls are `out`, other agents' `unknown`), `tool_use_id` (failed calls
only) and `noticed` (true when faildex's notice after that failure was delivered).

The text of an instruction and of a finding is not in the graph. An `Intent` keeps the
instruction's sha256 and where its line is; a `Finding` keeps its key, severity and the
id of the first event that raised it, and its one line of text stays in the event log
(`faildex.eventlog.finding_text`). No command, output or report text is stored either.

The event file is reduced as a whole on every ingest: repeated `event_id`s count once,
and a Stop's events are ordered by `(stop_seq, event_seq)`, never by line order, so
line order, repeats and split loads give one graph. The way of working (`in`, `on`,
`out`, `unknown`) is an estimate, a pure function of the log and the configured
`agent_prompt_prefixes`; counts per way carry their sample size.

A split load keeps the higher source of an instruction's time: a run that did not read
the transcripts keeps a `line` time, and one that did not read the events keeps an
`event` time. An `Intent` stored without `ts_source` counts as `line` when its `kind` is
`typed` or `system`, else as `call`, and gets `ts_source` when it is written again.
Every session event of an instruction adds its time and permission mode, but only a
failed call, a gate failure or a review makes an `Intent`: an instruction with only a
notice, flaky, error or changed event has none. When the transcripts left the way of
working `unknown` and an event later gives the mode, an events-only run fills it in.

One bad line skips only itself: an event line that is not JSON, an unknown event or
field, a field of the wrong type, an integer outside 64 bits (or below zero where that
means nothing), and anything else a line raises while it is read. Text reaches the graph
and the hook index only when UTF-8 can encode it and it holds no NUL; otherwise an event
field is dropped (its event skipped when the field is required), and a transcript's
`promptId`, `permissionMode` or `entrypoint` counts as missing. So does an instruction
id that does not split back into the same agent, conversation and prompt id (a `:` in the
prompt id, or no conversation id left). A damaged `gate_caught` line can leave a caught
`GateFailure` without `runs_to_pass`.

`faildex intent show ID` reads one instruction's chain with one query
(`faildex.intents.CHAIN`); each step is collected before the next, so the steps never
multiply each other's rows. A shortened form of it, for the failed commands and the gate
failures of one instruction:

```cypher
MATCH (i:Intent {id: $id})
OPTIONAL MATCH (i)-[:WORKED_IN]->(l:LoopStyle)
WITH i, l.id AS loop
OPTIONAL MATCH (c:Call)-[:DURING]->(i)
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
OPTIONAL MATCH (c)-[:FAILED_WITH]->(e:ErrorSig)
WITH i, loop, collect({command: k.template, sig: e.sig, noticed: c.noticed}) AS calls
OPTIONAL MATCH (gf:GateFailure)-[:FOR]->(i)
OPTIONAL MATCH (gf)-[:OF]->(g:Gate)
RETURN i.ts AS ts, loop, calls,
       collect({gate: g.name, status: gf.status, attempts: gf.attempts}) AS gates
```

With the id `claude-code:c0ffee00-0000-4000-8000-000000000001:p1` of a synthetic store
it gives one row: the instruction's time, `in`, its failed `cat` call with
`noticed: true`, and gate `readme-ko` caught after one failed attempt. `--events`-only
instructions have no `WORKED_IN`, so `loop` is null there and is shown as `unknown`.
On the synthetic scenario, `faildex intent show <id> --scenario` (an id from
`faildex intent list --scenario`) prints the whole chain of its second conversation's
instruction: the instruction (`in`), a failed `tidepool` call whose notice was delivered,
the `tests` gate caught on the second run, a person's finding, and the gate `readme-ko`
adopted from that finding.
`faildex report --repeats` counts with queries too: a command failure per session, a gate
failure and a finding per instruction, and a repeat is one seen after the first. A finding
is first seen on its `first_seen` day, and an adopted gate is told apart by its key, so
two projects' gates of one name stay two. A store with no `Intent` (the public one) still
shows its command repeats, with one line saying it has no gate failures or findings.
The numbers agree with the other commands on the same record: a failed call's other
sessions and those that got past it are counted as the notice after a failed call counts
them (the same command, or any command for an error of the shell itself; not the
instruction's own conversation or its subagents; a success dated before the failure is no recovery), a shell
error repeats as zsh's whatever the command, and `--by-loop` counts the dated calls
`faildex report` counts.
The graph keeps no finding text: `intent show` picks it from the event log
(`eventlog.pick_text`), and the MCP tool `intent` gives a finding's key and severity only.

The new labels' key constraints are made only on this private ingest path; `build-store`
and the committed `store/` never hold them.

## The committed store

`store/` is a Relate directory store built by `make data && make build-store` from
the datasets pinned in `faildex.build.SOURCES`. It holds public data only. A pointer
reads `<dataset>/<path inside the dataset>`, never a local path. Open it with
`faildex.store.open_store`, which also handles the first open after a fresh clone.
