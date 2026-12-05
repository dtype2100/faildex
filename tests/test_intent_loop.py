"""How the person worked on an instruction (B2): an inferred class, a pure function of the
log and the settings, in the plan's order."""

import json

import pytest

from faildex import loop

CASES = [
    # (entrypoint, prefix matched, permission mode) -> style
    (("sdk-cli", False, "default"), "out"),  # headless first: it still says default
    (("sdk-cli", False, None), "out"),
    (("cli", True, "default"), "out"),  # an agent's prompt prefix
    (("cli", False, "default"), "in"),
    (("cli", False, "plan"), "in"),
    (("cli", False, "auto"), "on"),
    (("cli", False, "acceptEdits"), "on"),
    (("cli", False, "bypassPermissions"), "on"),
    (("cli", False, "dontAsk"), "on"),
    (("cli", False, None), "unknown"),  # no field
    ((None, False, None), "unknown"),
    (("claude-desktop", False, "someNewMode"), "unknown"),
]


@pytest.mark.parametrize(("given", "style"), CASES)
def test_the_plans_order(given, style):
    entrypoint, prefix, mode = given
    assert loop.classify(entrypoint=entrypoint, prefix_match=prefix, permission_mode=mode) == style
    # Same input, same answer.
    assert loop.classify(entrypoint=entrypoint, prefix_match=prefix, permission_mode=mode) == style


def test_calls_of_a_subagent_another_agent_or_no_instruction():
    assert loop.call_loop("claude-code", sidechain=True, prompt_id="p", style="in") == "out"
    assert loop.call_loop("codex", sidechain=False, prompt_id=None, style=None) == "unknown"
    assert loop.call_loop("claude-code", sidechain=False, prompt_id=None, style="in") == "unknown"
    assert loop.call_loop("claude-code", sidechain=False, prompt_id="p", style="on") == "on"


def test_prefixes_come_from_the_config_file_and_the_command_line(_isolated_home):
    config = _isolated_home / ".faildex" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"lang": "ko", "agent_prompt_prefixes": ["[PM", "", 3]}))
    assert loop.prefixes(["[BOT", "[PM"]) == ("[BOT", "[PM")
    assert loop.prefixes() == ("[PM",)


def test_a_broken_config_gives_no_prefixes(_isolated_home):
    config = _isolated_home / ".faildex" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text("{not json")
    assert loop.prefixes() == ()


def test_the_config_hash_names_the_prefixes_whatever_their_order():
    assert loop.config_hash(("[PM", "[BOT")) == loop.config_hash(("[BOT", "[PM"))
    assert loop.config_hash(()) != loop.config_hash(("[PM",))
    assert len(loop.config_hash(())) == 8


def test_a_prefix_matches_the_start_of_the_instruction():
    assert loop.matches("  [PM order] go", ("[PM",))
    assert not loop.matches("go [PM", ("[PM",))
    assert not loop.matches("anything", ())
