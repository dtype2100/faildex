"""Correction candidates, noticed by `faildex hook --agent claude` on UserPromptSubmit
(intent-v3 F3).

A person who corrects an agent rarely repeats the same words: the correction comes back
reworded ("그게 아니라", "I said", "다시 만들어"). So instead of matching the whole
instruction, a fixed set of correction expressions in Korean and English (PATTERNS, the
v2 set measured on 586 of the author's own instructions: precision 0.47, recall 0.88,
tuned on that same set) is searched in the first 600 characters of the instruction,
`<pasted_content ...>` tags taken out. It is deterministic: no model is asked.

A match is a candidate, not a finding: about half are ordinary questions or new
instructions. So the hook gives the model nothing. It writes one `correction_candidate`
event (the instruction id, a 16-hex key of the whole normal form as repeat.normalize
makes it, and the ids of the patterns that matched; never the words) and shows the
person one line (`systemMessage`). `faildex corrections` counts them by day and pattern.

Left out as from the repeat index (repeat.left_out, once `<pasted_content ...>` tags are
taken out): text starting with `<`, `[` or `/`, with one of the `agent_prompt_prefixes`,
or a go-ahead word. FAILDEX_CORRECTIONS=0, or
`"correction_candidates": false` in `~/.faildex/config.json`, turns it off. Nothing in
the hook path raises; the event waits at most EVENT_WAIT for the log's lock.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from faildex import events as ev
from faildex import loop, repeat

NAME = "correction_candidate"
HEAD = 600  # characters searched
EVENT_WAIT = 0.2
_PASTED = re.compile(r"<pasted_content[^>]*>")
_COMMAND = ("<command-name>", "<command-message>")  # a slash command, in a transcript

# The v2 set, in its order: ko01-ko46 and en01-en08 are v1, ko47-ko62 were added for the
# corrections v1 missed. An id never changes meaning; a new pattern gets a new id.
_KO = (
    r"(^|\s)아니[야,. ]", r"그게 아니", r"아니라", r"말고", r"하지\s?마", r"지시한\s?적", r"말했잖",
    r"이미 말", r"틀렸", r"잘못", r"거짓말", r"예단", r"범위를 지켜", r"(^|\s)앞으로[는]?\s", r"매번",
    r"되묻", r"라는 의미", r"는 의미야", r"자는 거였", r"라는 거였", r"지시한 건데", r"없던데", r"빠졌",
    r"누락", r"안되는 거 같", r"열리지도", r"왜 ", r"다시 (만들|해|보여|확인)", r"했었나", r"검증했나",
    r"확인했나", r"알고있나", r"만 보여야", r"한글로", r"너가 (직접|실행)", r"네가 .{0,20}할 수 있",
    r"할 수 있나$", r"아직 .{0,10}(안|않)", r"정하지마", r"포함해서 보여", r"추가해서 보여",
    r"도 추가해서 보고", r"(만든|한)\s?건가", r"는 건가\?*$", r"다음부터", r"제거해$",
    # v2
    r"[가-힣]지\s?마(\s|$|\.)", r"(거|것) 아닌가", r"(^|\s)이미 ", r"(사용|쓰)하?지 ?않아",
    r"어떻게 (되었|됐)", r"(되어|돼)\s?있어야\s?(해|하)", r"있어야해", r"텐데\s*$", r"기본이야",
    r"는\s?건가", r"놓친|놓쳤", r"실제.{0,20}(교체|바꿔)", r"이유가 있나", r"않고 있어",
    r"규칙에 따라|규칙대로", r"신경\s?쓰지\s?말",
)  # fmt: skip
_EN = (
    r"\bnot what\b", r"\bi said\b", r"\bi asked\b", r"\bagain\b", r"\bwrong\b", r"\binstead\b",
    r"\bdon'?t\b", r"\bstop\b",
)  # fmt: skip
PATTERNS: tuple[tuple[str, str], ...] = tuple(
    [(f"ko{n:02d}", p) for n, p in enumerate(_KO, start=1)]
    + [(f"en{n:02d}", p) for n, p in enumerate(_EN, start=1)]
)
_COMPILED = tuple((pid, re.compile(p, re.IGNORECASE | re.MULTILINE)) for pid, p in PATTERNS)
PATTERN_ID = re.compile(r"(ko|en)[0-9]{2}")


def matches(text: str) -> list[str]:
    """The ids of the patterns found in `text`, in PATTERNS order, each once."""
    if not isinstance(text, str):
        return []
    head = _PASTED.sub("", text)[:HEAD]
    return [pid for pid, pattern in _COMPILED if pattern.search(head)]


def candidate(text: str, home: Path | None = None) -> list[str]:
    """`matches` of an instruction the hook looks at: [] for one left out as from the
    repeat index (repeat.left_out), once `<pasted_content ...>` tags are taken out (a
    pasted text's tag at the start does not make it a system line)."""
    if not isinstance(text, str) or repeat.left_out(_PASTED.sub("", text), home):
        return []
    return matches(text)


def by_person(text: str, home: Path | None = None) -> bool:
    """Whether a person wrote the instruction, as far as its start tells once
    `<pasted_content ...>` tags are taken out: not a line Claude Code adds (it starts with
    `<`, such as the notice of a finished task), nor one another agent sent (it starts with
    `[` or one of the `agent_prompt_prefixes`). A go-ahead word is a person's, and so is a
    slash command, which a transcript keeps as `<command-name>` and `<command-message>`."""
    bare = _PASTED.sub("", text).lstrip()
    if bare.startswith(_COMMAND):
        return True
    return not bare.startswith(("<", "[")) and not loop.matches(bare, repeat.agent_prefixes(home))


def prompt_key(text: str) -> str | None:
    """16 hex digits of the sha256 of the whole normal form (repeat.normalize), at any
    length; the same as repeat.sentence_key when that has one. None when nothing is left."""
    normal = repeat.normalize(text)
    if not normal:
        return None
    return hashlib.sha256(normal.encode("utf-8")).hexdigest()[:16]


def enabled(home: Path | None = None) -> bool:
    if os.environ.get("FAILDEX_CORRECTIONS") == "0":
        return False
    return repeat.user_config(home).get("correction_candidates") is not False


def candidate_event(payload: dict, intent: str, key: str, ids: list[str]) -> dict:
    """The `correction_candidate` event: ids, a key and pattern ids, no words. Its id comes
    from the instruction and the key, so a hook that runs twice loads one event."""
    return ev.event(
        NAME,
        event_id=repeat.event_id(intent, key, NAME),
        **ev.session_fields(payload),
        intent=intent,
        key=key,
        patterns=ids,
    )


def line(ids: list[str]) -> str:
    """The one line the person sees. English, as every hook line is."""
    shown = ", ".join(ids[:4]) + (", ..." if len(ids) > 4 else "")
    return (
        f"faildex: correction candidate recorded ({shown}); nothing was sent to the agent. "
        "`faildex corrections` counts them."
    )


def on_prompt(payload: dict, *, home: Path | None = None, events: Path | None = None) -> str:
    """UserPromptSubmit: the line for the person when the instruction is a correction
    candidate and its event was written; "" otherwise, and on any problem."""
    try:
        return _on_prompt(payload, home, events)
    except Exception:  # noqa: BLE001 - a hook must not break the session it watches
        return ""


def _on_prompt(payload: dict, home: Path | None, events: Path | None) -> str:
    session, prompt, text = (payload.get(k) for k in ("session_id", "prompt_id", "prompt"))
    if not (repeat.valid_id(session) and repeat.valid_id(prompt) and isinstance(text, str)):
        return ""
    if not enabled(home):
        return ""
    ids = candidate(text, home)
    key = prompt_key(text) if ids else None
    if key is None:
        return ""
    intent = f"{ev.AGENT}:{session}:{prompt}"
    try:
        ev.append(candidate_event(payload, intent, key, ids), events, wait=EVENT_WAIT)
    except OSError:
        return ""  # not recorded: nothing to point the person at
    return line(ids)


# `faildex corrections` ----------------------------------------------------------------------


def today() -> str:
    """Today's date in UTC, as the event times are (tests replace this)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def counts(path: Path, days: int) -> dict[str, Counter]:
    """{day (UTC): Counter of pattern ids, plus "" for the candidates themselves} of the
    candidates of the last `days` days, today included; each event once (by event_id)."""
    from faildex.eventlog import read_events

    first = (datetime.strptime(today(), "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    found: dict[str, Counter] = defaultdict(Counter)
    for event in read_events(path):
        if event["event"] != NAME:
            continue
        day = event["ts"][:10]
        if day < first:
            continue
        found[day][""] += 1
        found[day].update(event["patterns"])
    return dict(sorted(found.items()))
