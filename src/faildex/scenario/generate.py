"""Write the synthetic scenario's files: five Claude Code transcripts and one event log.

Every line is invented: a made-up project (`tidepool`, a command line tool for tide
tables), made-up instructions, made-up times and ids. Nothing here comes from anyone's
real sessions. Ids and times are fixed, so running this again writes the same bytes; a
test checks that the committed files are this script's output.

    uv run python -m faildex.scenario.generate          # write the files
    uv run python -m faildex.scenario.generate --check  # exit 1 if they differ

The story, one conversation per step (the way of working is what faildex infers from the
log: `permissionMode` and `entrypoint`, contract section 10):

1. in, 11-02: the agent runs `tidepool` before installing it (a command failure) and gets
   past it. The person then says the Korean README was not updated (a finding).
2. in, 11-03: the same command failure; the notice right after it is delivered. At the
   end the trusted `tests` gate fails, the agent fixes it, and the next end passes
   (caught). The person raises the same finding again: two instructions now.
3. on, 11-04: an agent review raises the same finding on another instruction. The gate
   `readme-ko` is adopted from that finding (its replay reproduced the failure).
4. on, 11-05: `readme-ko` fails at the end of another conversation and is fixed before
   the report (caught).
5. out, 11-06: a headless run. `readme-ko` fails the same way; the agent ends again with
   nothing changed and the report goes out with the failure (escaped).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid

from faildex import scenario as sc
from faildex.gate import signature


def _uuid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://faildex.invalid/scenario/{name}"))


def _hex(name: str, size: int) -> str:
    return hashlib.sha256(f"faildex scenario: {name}".encode()).hexdigest()[:size]


def _stamp(ts: str) -> str:
    """A transcript's time: milliseconds, as Claude Code writes them."""
    return ts.replace("Z", ".000Z")


class Transcript:
    """One conversation's lines, in the shape Claude Code writes them."""

    def __init__(self, conv: str, mode: str, entrypoint: str):
        self.conv, self.entrypoint = conv, entrypoint
        self.lines: list[dict] = [
            {"type": "permission-mode", "permissionMode": mode, "sessionId": conv}
        ]
        self.prompt: str | None = None
        self.uses = 0

    def _common(self, ts: str) -> dict:
        return {"sessionId": self.conv, "timestamp": _stamp(ts), "entrypoint": self.entrypoint}

    def say(self, prompt_id: str, ts: str, text: str) -> int:
        """A typed instruction; returns its line number."""
        self.prompt = prompt_id
        self.lines.append(
            {
                "type": "user",
                **self._common(ts),
                "promptId": prompt_id,
                "message": {"role": "user", "content": text},
            }
        )
        return len(self.lines)

    def call(self, ts: str, tool: str, args: dict, error: str | None = None) -> str:
        """A tool call and its result (an error text marks a failure); returns its id."""
        self.uses += 1
        use = "toolu_" + _hex(f"{self.conv}/{self.uses}", 24)
        self.lines.append(
            {
                "type": "assistant",
                **self._common(ts),
                "message": {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": use, "name": tool, "input": args}],
                },
            }
        )
        self.lines.append(
            {
                "type": "user",
                **self._common(ts),
                "promptId": self.prompt,
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": use,
                            "is_error": error is not None,
                            "content": "ok" if error is None else error,
                        }
                    ],
                },
            }
        )
        return use

    def bash(self, ts: str, command: str, error: str | None = None) -> str:
        return self.call(ts, "Bash", {"command": command}, error)

    def edit(self, ts: str, path: str) -> str:
        return self.call(ts, "Edit", {"file_path": path, "old_string": "...", "new_string": "..."})

    def text(self) -> str:
        return "".join(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n"
                       for line in self.lines)


class Events:
    """The event log: each event in the shape its writer makes (contract section 7)."""

    def __init__(self):
        self.items: list[dict] = []

    def add(self, name: str, ts: str, **fields) -> dict:
        item = {"v": 1, "event": name, "event_id": _hex(f"event/{len(self.items)}", 32),
                "ts": ts, **fields}
        self.items.append(item)
        return item

    def session(self, name: str, ts: str, conv: str, prompt: str, mode: str, **fields) -> dict:
        return self.add(name, ts, agent="claude-code", session_id=conv, prompt_id=prompt,
                        permission_mode=mode, **fields)

    def stop(self, name: str, ts: str, conv: str, prompt: str, mode: str, gate: dict,
             stop_seq: int, event_seq: int = 1, **fields) -> dict:
        return self.session(name, ts, conv, prompt, mode, stop_seq=stop_seq,
                            event_seq=event_seq, project=sc.PROJECT, gate=gate["id"],
                            trust_sha256=gate["trust"], **fields)

    def failed(self, ts, conv, prompt, mode, gate, stop_seq, attempt, blocked) -> dict:
        sig, kind = signature(gate["id"], sc.OUTPUTS[gate["id"]], 1)
        name = f"{conv}/{prompt}/{gate['id']}"
        return self.stop(
            "gate_failed", ts, conv, prompt, mode, gate, stop_seq,
            origin=gate["origin"], finding=gate["finding"], exit_code=1, sig=sig,
            sig_kind=kind, attempt=attempt, blocked=blocked,
            state_commit=_hex(f"commit/{name}", 40), tree=_hex(f"tree/{name}", 40),
            ref=f"refs/faildex/failures/{conv}/{prompt}/{gate['id']}", incomplete=False,
        )

    def text(self) -> str:
        return "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n"
                       for item in self.items)


NOT_INSTALLED = "Exit code 127\n(eval):1: command not found: tidepool"


def story() -> dict[str, str]:
    """{path under the data folder: text} of every scenario file."""
    tests = {"id": "tests", "origin": "project", "finding": None,
             "trust": _hex("trust/tests", 64)}
    readme = {"id": "readme-ko", "origin": "finding", "finding": sc.FINDING_KEY,
              "trust": _hex("trust/readme-ko", 64)}
    events = Events()
    files: dict[str, str] = {}
    events.add("gate_trusted", "2026-11-01T12:00:00Z", project=sc.PROJECT, gate="tests",
               trust_sha256=tests["trust"], origin="project", finding=None, replay=None,
               replayed=0, missing=0, adoption_id=None)

    def review(ts, intent_ts, conv, prompt, kind, line=None, **fields):
        name = f"review/{conv}/{prompt}/{kind}"
        if kind == "human":
            fields |= {"reviewer": "user", "recorded_by": "user",
                       "source": f"{sc.TRANSCRIPTS}/{conv}.jsonl:{line}"}
        events.add("review", ts, kind=kind, intent=f"claude-code:{conv}:{prompt}",
                   intent_ts=intent_ts, project=sc.PROJECT,
                   state_commit=_hex(f"commit/{name}", 40), incomplete=False,
                   findings=[{"key": sc.FINDING_KEY, "text": sc.FINDING,
                              "severity": "correction" if kind == "human" else "P2"}],
                   **fields)

    # 1. in: the command failure, got past; the person's first finding.
    c1, p1, q1 = sc.CONVERSATIONS[0], _uuid("1/1"), _uuid("1/2")
    t = Transcript(c1, "default", "cli")
    t.say(p1, "2026-11-02T09:00:00Z", "Add a --since option to `tidepool list`.")
    t.edit("2026-11-02T09:02:00Z", "src/tidepool/cli.py")
    t.bash("2026-11-02T09:03:00Z", "tidepool list --since 2026-11-01", NOT_INSTALLED)
    t.bash("2026-11-02T09:04:00Z", "uv pip install -e .")
    t.bash("2026-11-02T09:05:00Z", "tidepool list --since 2026-11-01")
    t.edit("2026-11-02T09:06:00Z", "README.md")
    t.bash("2026-11-02T09:07:00Z", "python -m pytest -q")
    said = t.say(q1, "2026-11-02T09:20:00Z", f"{sc.FINDING}. Please fix that.")
    t.edit("2026-11-02T09:21:00Z", "README.ko.md")
    files[f"{sc.TRANSCRIPTS}/{c1}.jsonl"] = t.text()
    review("2026-11-02T09:22:00Z", "2026-11-02T09:00:00Z", c1, p1, "human", said)

    # 2. in: the same command failure with a notice; tests fail, fixed, caught; the
    # second finding.
    c2, p2, q2 = sc.CONVERSATIONS[1], _uuid("2/1"), _uuid("2/2")
    t = Transcript(c2, "default", "cli")
    t.say(p2, "2026-11-03T10:00:00Z", "Add an --until option next to --since.")
    t.edit("2026-11-03T10:02:00Z", "src/tidepool/cli.py")
    use = t.bash("2026-11-03T10:03:00Z", "tidepool list --until 2026-11-05", NOT_INSTALLED)
    events.session("notice", "2026-11-03T10:03:00Z", c2, p2, "default", tool_use_id=use)
    t.bash("2026-11-03T10:04:00Z", "uv pip install -e .")
    t.bash("2026-11-03T10:05:00Z", "tidepool list --until 2026-11-05")
    t.edit("2026-11-03T10:06:00Z", "README.md")
    events.failed("2026-11-03T10:08:00Z", c2, p2, "default", tests, 1, 1, True)
    t.edit("2026-11-03T10:10:00Z", "src/tidepool/cli.py")
    t.bash("2026-11-03T10:11:00Z", "python -m pytest -q")
    events.stop("gate_caught", "2026-11-03T10:12:00Z", c2, p2, "default", tests, 2,
                runs_to_pass=2, fixed_paths=["src/tidepool/cli.py"])
    said = t.say(q2, "2026-11-03T10:30:00Z", f"{sc.FINDING}, again.")
    t.edit("2026-11-03T10:31:00Z", "README.ko.md")
    files[f"{sc.TRANSCRIPTS}/{c2}.jsonl"] = t.text()
    review("2026-11-03T10:32:00Z", "2026-11-03T10:00:00Z", c2, p2, "human", said)

    # 3. on: an agent review raises the same finding; readme-ko is adopted from it.
    c3, p3 = sc.CONVERSATIONS[2], _uuid("3/1")
    t = Transcript(c3, "acceptEdits", "cli")
    t.say(p3, "2026-11-04T09:00:00Z", "Document --since and --until in the README.")
    t.edit("2026-11-04T09:02:00Z", "README.md")
    files[f"{sc.TRANSCRIPTS}/{c3}.jsonl"] = t.text()
    review("2026-11-04T09:10:00Z", "2026-11-04T09:00:00Z", c3, p3, "agent",
           reviewer="review-agent", model="example-model", round=1)
    events.add("gate_trusted", "2026-11-04T11:00:00Z", project=sc.PROJECT, gate="readme-ko",
               trust_sha256=readme["trust"], origin="finding", finding=sc.FINDING_KEY,
               replay="reproduced", replayed=3, missing=0, adoption_id=_hex("adoption", 8))

    # 4. on: readme-ko fails at the end, fixed before the report.
    c4, p4 = sc.CONVERSATIONS[3], _uuid("4/1")
    t = Transcript(c4, "auto", "cli")
    t.say(p4, "2026-11-05T09:00:00Z", "Add a --tz option to `tidepool list`.")
    t.edit("2026-11-05T09:02:00Z", "src/tidepool/cli.py")
    t.edit("2026-11-05T09:03:00Z", "README.md")
    t.bash("2026-11-05T09:04:00Z", "python -m pytest -q")
    events.failed("2026-11-05T09:05:00Z", c4, p4, "auto", readme, 1, 1, True)
    t.edit("2026-11-05T09:07:00Z", "README.ko.md")
    events.stop("gate_caught", "2026-11-05T09:08:00Z", c4, p4, "auto", readme, 2,
                runs_to_pass=2, fixed_paths=["README.ko.md"])
    files[f"{sc.TRANSCRIPTS}/{c4}.jsonl"] = t.text()

    # 5. out: headless; the command failure again, then readme-ko fails and the run ends
    # with nothing changed: escaped.
    c5, p5 = sc.CONVERSATIONS[4], _uuid("5/1")
    t = Transcript(c5, "default", "sdk-cli")
    t.say(p5, "2026-11-06T09:00:00Z", "Add a --format json option to `tidepool list`.")
    t.edit("2026-11-06T09:02:00Z", "src/tidepool/cli.py")
    use = t.bash("2026-11-06T09:03:00Z", "tidepool list --format json", NOT_INSTALLED)
    events.session("notice", "2026-11-06T09:03:00Z", c5, p5, "default", tool_use_id=use)
    t.bash("2026-11-06T09:04:00Z", "uv pip install -e .")
    t.bash("2026-11-06T09:05:00Z", "tidepool list --format json")
    t.edit("2026-11-06T09:06:00Z", "README.md")
    events.failed("2026-11-06T09:07:00Z", c5, p5, "default", readme, 1, 1, True)
    events.stop("gate_escaped", "2026-11-06T09:08:00Z", c5, p5, "default", readme, 2,
                reason="unchanged")
    files[f"{sc.TRANSCRIPTS}/{c5}.jsonl"] = t.text()

    files[sc.EVENTS] = events.text()
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m faildex.scenario.generate")
    parser.add_argument("--check", action="store_true", help="exit 1 if a file differs")
    args = parser.parse_args(argv)
    wanted = story()
    on_disk = {p.relative_to(sc.DATA).as_posix() for p in sc.DATA.rglob("*") if p.is_file()}
    differ = sorted(
        rel for rel, text in wanted.items()
        if not (sc.DATA / rel).is_file() or (sc.DATA / rel).read_bytes() != text.encode("utf-8")
    )
    extra = sorted(on_disk - set(wanted))
    if args.check:
        for rel in differ + extra:
            print(f"differs: {rel}")
        return 1 if differ or extra else 0
    for rel in extra:
        (sc.DATA / rel).unlink()
    for rel, text in wanted.items():
        path = sc.DATA / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    print(f"wrote {len(wanted)} files under {sc.DATA.name}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
