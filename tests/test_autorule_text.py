"""The exact rule text of each template (plan S12). Rules files stay English."""

import pytest

from faildex.autorule import Unit
from faildex.insight import SHELL_FIXES


def _unit(template, tool, location="", tokens=(), sig="k", sessions=3, calls=4):
    unit = Unit(template, tool, location, tuple(tokens))
    unit.sigs[sig] = calls
    unit.keys = [f"c{n}" for n in range(calls)]
    unit.conversations = {f"s{n}" for n in range(sessions)}
    unit.evidence = ["/l/a.jsonl:1", "/l/b.jsonl:2"]
    return unit


@pytest.mark.parametrize(
    "unit, fix",
    [
        (
            _unit("glob", "zsh", sig="no matches found: <glob>"),
            SHELL_FIXES["no matches found: <glob>"]
            + ". If you meant to match files, none matched: check the path first.",
        ),
        (_unit("equals", "zsh", sig="=<word> not found"), SHELL_FIXES["=<word> not found"] + "."),
        (
            _unit("field", "act", "(root)", ["kind", "page"]),
            "`act` rejected that field; the error listed the accepted fields: kind, page.",
        ),
        (
            _unit("field", "fill", "fields", ["ref", "value"]),
            "`fill` rejected that field; the error listed the accepted fields at `fields`: ref, value.",
        ),
        (
            _unit("variant", "act", "kind", ["click", "type"]),
            "`act` rejected that value of `kind`; the error listed the accepted values: click, type.",
        ),
        (_unit("missing", "navigate", "(root)", ["url"]), "`navigate` requires field `url`."),
        (
            _unit("missing", "fill", "fields", ["ref"]),
            "`fill` requires field `ref` in `fields`.",
        ),
        (_unit("ref", "act"), "the page changed: take a new `snapshot` and use its refs."),
    ],
)
def test_template_fix_text(unit, fix):
    assert unit.fix() == fix
    assert (
        unit.rule()
        == f"When `{unit.tool}` fails with `{unit.sig}` (seen in 3 sessions, 4 calls): {fix}"
    )
    assert unit.line() == f"- {unit.rule()}\n  Evidence: /l/a.jsonl:1, /l/b.jsonl:2\n"


def test_the_glob_rule_keeps_the_cure_and_its_example():
    rule = _unit("glob", "zsh", sig="no matches found: <glob>").rule()
    assert "quote the glob" in rule and "`--include='*.py'`" in rule


def test_rule_text_is_english_whatever_the_language(monkeypatch):
    from faildex import i18n

    i18n.use("ko")
    try:
        assert (
            "the error listed the accepted fields" in _unit("field", "act", "(root)", ["a"]).line()
        )
    finally:
        i18n.use("en")


def test_an_automatic_rule_reads_back_as_already_a_rule():
    from faildex.autorule import has_rule, held_rules

    unit = _unit("field", "act", "(root)", ["a"], sig="invalid arguments for act: (root): x")
    assert has_rule(unit.sigs, unit.line())
    assert held_rules(unit.line()) == ([("act", "invalid arguments for act: (root): x")], 0)
