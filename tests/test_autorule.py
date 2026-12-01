"""Automatic rule picks: which failures faildex can write an exact Fix for, and the tokens
that Fix is made of (plan S1, S2). Synthetic text only."""

import pytest

from faildex.autorule import hint_of
from faildex.normalize import EQUALS_SIG, NOMATCH_SIG, error_signature, picked_line

FIELDS = "invalid arguments for act: action: unknown field `action`, expected one of `page`, `kind`, `ref`, `fields`"


def test_picked_line_is_the_line_the_signature_is_made_of():
    text = "Exit code 1\nsome output\nError: boom happened\nlater line failed"
    assert picked_line(text) == "Error: boom happened"
    assert error_signature(text) == "error: boom happened"
    assert picked_line("") is None
    assert picked_line("all good") is None


def test_picked_line_after_a_traceback_is_the_exception():
    text = 'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad\nbye'
    assert picked_line(text) == "ValueError: bad"


@pytest.mark.parametrize(
    "text, template, sig",
    [
        ("(eval):1: no matches found: *.py", "glob", NOMATCH_SIG),
        ("zsh:3: no matches found: probe-*", "glob", NOMATCH_SIG),
        ("(eval):1: ==== not found", "equals", EQUALS_SIG),
    ],
)
def test_shell_templates(text, template, sig):
    assert error_signature(text) == sig
    assert hint_of(text, shell=True) == {
        "template": template,
        "tool": "zsh",
        "location": "",
        "tokens": [],
    }


def test_shell_templates_only_for_shell_calls():
    assert hint_of("(eval):1: no matches found: *.py", shell=False) is None
    assert hint_of("(eval):1: ==== not found", shell=False) is None


def test_tool_templates_only_for_non_shell_calls():
    assert hint_of(FIELDS, shell=True) is None
    assert hint_of("act failed: unknown ref e12; take a new snapshot.", shell=True) is None


def test_unknown_field_at_the_root():
    assert hint_of(FIELDS, shell=False) == {
        "template": "field",
        "tool": "act",
        "location": "(root)",
        "tokens": ["page", "kind", "ref", "fields"],
    }


def test_error_prefix_is_allowed():
    assert hint_of("Error: " + FIELDS, shell=False)["template"] == "field"


def test_unknown_field_nested():
    text = (
        "invalid arguments for mcp__srv__fill: fields.0x.item: unknown field `item`, "
        "expected one of `ref`, `value`, `kind`"
    )
    found = hint_of(text, shell=False)
    assert found["tool"] == "mcp__srv__fill"
    assert found["location"] == "fields.0x"
    assert found["tokens"] == ["ref", "value", "kind"]


@pytest.mark.parametrize(
    "path, field, location",
    [
        ("(root)", "x", "(root)"),
        ("x", "x", "(root)"),
        ("opts.x", "x", "opts"),
        ("opts.deep.x", "x", "opts.deep"),
        ("opts", "x", "opts"),  # the path does not end with the field: it is the parent
    ],
)
def test_parent_location(path, field, location):
    text = (
        f"invalid arguments for t: {path}: unknown field `{field}`, expected one of `a`, `b`, `c`"
    )
    assert hint_of(text, shell=False)["location"] == location
    missing = f"invalid arguments for t: {path}: missing field `{field}`"
    assert hint_of(missing, shell=False)["location"] == location


def test_unknown_variant_keeps_the_path():
    text = (
        "invalid arguments for act: kind: unknown variant `tap`, "
        "expected one of `click`, `type`, `fill`"
    )
    assert hint_of(text, shell=False) == {
        "template": "variant",
        "tool": "act",
        "location": "kind",
        "tokens": ["click", "type", "fill"],
    }


def test_missing_field_token_is_the_field():
    text = "invalid arguments for navigate: (root): missing field `url`"
    assert hint_of(text, shell=False) == {
        "template": "missing",
        "tool": "navigate",
        "location": "(root)",
        "tokens": ["url"],
    }


def test_missing_field_needs_the_tool_prefix():
    assert hint_of("missing field `url`", shell=False) is None
    assert hint_of("Error: missing field `url` at line 1 column 2", shell=False) is None


def test_stale_ref():
    assert hint_of("act failed: unknown ref e12; take a new snapshot.", shell=False) == {
        "template": "ref",
        "tool": "act",
        "location": "",
        "tokens": [],
    }
    assert hint_of("act failed: unknown ref x12; take a new snapshot.", shell=False) is None


@pytest.mark.parametrize(
    "listed, tokens",
    [
        ("'a', \"b\", `c`.", ["a", "b", "c"]),  # paired quotes, end punctuation
        ("a, b; , c", ["a", "b", "c"]),  # bare words, end `;`, an empty item
    ],
)
def test_list_cleanup(listed, tokens):
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of {listed}"
    assert hint_of(text, shell=False)["tokens"] == tokens


def test_unpaired_quote_is_not_a_token():
    text = "invalid arguments for t: (root): unknown field `x`, expected one of `a, `b`, `c`"
    assert hint_of(text, shell=False) is None


def test_more_than_thirty_items_drop_the_hint():
    many = ", ".join(f"`f{i}`" for i in range(31))
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of {many}"
    assert hint_of(text, shell=False) is None
    thirty = ", ".join(f"`f{i}`" for i in range(30))
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of {thirty}"
    assert len(hint_of(text, shell=False)["tokens"]) == 30


@pytest.mark.parametrize(
    "tool, ok",
    [
        ("act", True),
        ("mcp__browseros-neo__act", True),
        ("srv.tool:v1", True),
        ("a" * 64, True),
        ("a" * 65, False),
        ("bad tool", False),
        ("bad/tool", False),
    ],
)
def test_tool_name_shape(tool, ok):
    text = f"invalid arguments for {tool}: (root): missing field `url`"
    assert (hint_of(text, shell=False) is not None) is ok


@pytest.mark.parametrize(
    "path",
    ["a/b", "a..b", ".a", "a.", "x" * 41, "a[0]", ""],
)
def test_path_shape(path):
    text = f"invalid arguments for t: {path}: missing field `url`"
    assert hint_of(text, shell=False) is None


def test_bad_tokens_drop_the_hint():
    text = "invalid arguments for t: (root): unknown field `x`, expected one of `a b`, `c`, `d`"
    assert hint_of(text, shell=False) is None
    long = "y" * 41
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of `{long}`, `c`"
    assert hint_of(text, shell=False) is None


def test_judged_on_the_picked_line_only():
    # A wrapping first line that has an error word is what the signature is made of,
    # so the argument error under it gives no hint.
    wrapped = "Tool call failed with an error\n" + FIELDS
    assert picked_line(wrapped) == "Tool call failed with an error"
    assert hint_of(wrapped, shell=False) is None
    # A first line without an error word is skipped by the signature, and by the hint.
    plain = "calling the tool\n" + FIELDS
    assert picked_line(plain) == FIELDS
    assert hint_of(plain, shell=False)["template"] == "field"


def test_hint_holds_only_template_tokens():
    # Nothing from outside the template enters a hint: no paths, values or numbers.
    text = (
        "invalid arguments for act: kind: unknown variant `/home/someone/secret`, "
        "expected one of `click`, `type`, `fill`"
    )
    found = hint_of(text, shell=False)
    assert "secret" not in repr(found) and "/home" not in repr(found)


# Real tool output starts with a capital letter: the fixed words match whatever their
# case, while the tool, path and names keep theirs.
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            (
                "Invalid arguments for act: action: unknown field `action`, "
                "expected one of `page`, `kind`, `Ref`"
            ),
            {
                "template": "field",
                "tool": "act",
                "location": "(root)",
                "tokens": ["page", "kind", "Ref"],
            },
        ),
        (
            "Invalid arguments for act: (root): missing field `kind`",
            {"template": "missing", "tool": "act", "location": "(root)", "tokens": ["kind"]},
        ),
        (
            "Error: INVALID ARGUMENTS FOR Act: Kind: Unknown Variant `tap`, Expected One Of `click`, `type`",
            {"template": "variant", "tool": "Act", "location": "Kind", "tokens": ["click", "type"]},
        ),
        (
            "act failed: Unknown ref e1705; take a new snapshot.",
            {"template": "ref", "tool": "act", "location": "", "tokens": []},
        ),
        (
            "Act Failed: Unknown Ref e1705; Take A New Snapshot.",
            {"template": "ref", "tool": "act", "location": "", "tokens": []},
        ),
    ],
)
def test_fixed_words_match_in_any_case(text, expected):
    assert hint_of(text, shell=False) == expected


def test_any_case_still_needs_the_shape():
    assert (
        hint_of("Invalid arguments for act: (root): missing field `kind` now", shell=False) is None
    )
    assert hint_of("act failed: Unknown ref x1705; take a new snapshot.", shell=False) is None


# The signature reads only the first SCAN_CHARS characters, so a long line can be cut
# there; a cut list would name only some of what the tool accepts.
def _cut_after(head: str, tail: str) -> str:
    """An argument error whose first SCAN_CHARS characters end right after `head`."""
    from faildex.normalize import SCAN_CHARS

    start = "Invalid arguments for t: (root): unknown field `"
    middle = "`, expected one of "
    pad = SCAN_CHARS - len(start) - len(middle) - len(head)
    text = start + "x" * pad + middle + head + tail
    assert text[:SCAN_CHARS].endswith(head)
    return text


@pytest.mark.parametrize(
    "head, tail",
    [
        ("`a`,", " `b`, `c`"),  # cut after a comma
        ("`a`", ", `b`, `c`"),  # cut after a closing quote
        (
            ", ".join(f"`f{i}`" for i in range(20)),
            ", " + ", ".join(f"`f{i}`" for i in range(20, 35)),
        ),
    ],
)
def test_a_line_cut_by_the_scan_gives_no_hint(head, tail):
    from faildex.normalize import picked_line

    text = _cut_after(head, tail)
    assert picked_line(text) is not None  # the signature still has its line
    assert error_signature(text) is not None
    assert hint_of(text, shell=False) is None


def test_a_line_that_ends_at_the_scan_edge_is_whole():
    text = _cut_after("`a`, `b`, `c`", "\nmore output")
    assert hint_of(text, shell=False)["tokens"] == ["a", "b", "c"]


@pytest.mark.parametrize("ending", [",", ", ", ";", " ,"])
def test_a_list_that_ends_with_a_separator_gives_no_hint(ending):
    listed = "`a`, `b`, `c`" + ending
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of {listed}"
    assert hint_of(text, shell=False) is None


def test_a_whole_line_before_a_cut_copy_of_it_keeps_its_hint():
    from faildex.normalize import SCAN_CHARS, picked_line

    line = "Invalid arguments for t: (root): unknown field `x`, expected one of `a`, `b`, `c`"
    head = line + "\n" + "ok\n" * 100
    # A later line that reads `line` up to the scan's edge, then goes on past it.
    pad = "w" * (SCAN_CHARS - len(head) - len(line) - 1) + "\n"
    text = head + pad + line + ", `d`, `e`"
    assert text[:SCAN_CHARS].splitlines()[-1] == line  # the copy, cut at the edge
    assert text[SCAN_CHARS] == ","
    assert picked_line(text) == line  # the whole first line is the one picked
    assert hint_of(text, shell=False)["tokens"] == ["a", "b", "c"]


@pytest.mark.parametrize("listed", ["`a`, `b`, ...", "`a`, `b`, …", "`a`, `b`...", "`a`, ..., `c`"])
def test_a_shortened_list_gives_no_hint(listed):
    text = f"invalid arguments for t: (root): unknown field `x`, expected one of {listed}"
    assert hint_of(text, shell=False) is None
