"""faildex-gates.json: what is valid, the definition hash and the trust hash (A1)."""

import json
import os

import pytest
from gatekit import init_repo

from faildex import gate as gates

GOOD = {
    "version": 1,
    "gates": [
        {
            "id": "readme-ko",
            "run": ["python3", "gates/readme_parity.py"],
            "files": ["gates/readme_parity.py"],
            "when": ["README.md", "README.ko.md"],
            "timeout": 120,
        },
        {
            "id": "example-has-recovery",
            "run": ["python3", "gates/example.py", "docs/target.md"],
            "files": ["gates/example.py", "gates/common.py"],
            "when": ["README*.md"],
            "origin": "finding",
            "finding": "0123456789abcdef",
        },
    ],
}


def _with(change: dict | None = None, drop: str | None = None, top: dict | None = None) -> dict:
    data = json.loads(json.dumps(GOOD))
    entry = data["gates"][0]
    entry.update(change or {})
    if drop:
        entry.pop(drop)
    data.update(top or {})
    return data


@pytest.fixture
def root(tmp_path):
    root = init_repo(tmp_path / "repo")
    (root / "gates").mkdir()
    for name in ("readme_parity.py", "example.py", "common.py"):
        (root / "gates" / name).write_bytes(f"# {name}\n".encode())
    (root / "docs").mkdir()
    (root / "docs" / "target.md").write_text("target\n", encoding="utf-8")
    return root


def test_the_contract_example_is_valid(root):
    found = gates.parse(GOOD, root)
    assert [g.id for g in found] == ["readme-ko", "example-has-recovery"]
    assert found[0].origin == "project" and found[0].finding is None
    assert found[1].origin == "finding" and found[1].finding == "0123456789abcdef"
    assert gates.parse(_with(drop="timeout"), root)[0].timeout == gates.DEFAULT_TIMEOUT
    assert gates.parse(_with(drop="files"), root)[0].files == ()


INVALID = [
    ("duplicate id", {"top": {"gates": [GOOD["gates"][0], GOOD["gates"][0]]}}),
    ("unknown gate key", {"change": {"shell": True}}),
    ("unknown file key", {"top": {"extra": 1}}),
    ("version 2", {"top": {"version": 2}}),
    ("empty run", {"change": {"run": []}}),
    ("run with an empty word", {"change": {"run": [""]}}),
    ("run not a list", {"change": {"run": "python3 x.py"}}),
    ("no run", {"drop": "run"}),
    ("empty when", {"change": {"when": []}}),
    ("timeout zero", {"change": {"timeout": 0}}),
    ("timeout too long", {"change": {"timeout": 601}}),
    ("timeout as text", {"change": {"timeout": "120"}}),
    ("timeout as a fraction", {"change": {"timeout": 1.5}}),
    ("timeout as a bool", {"change": {"timeout": True}}),
    ("bad id", {"change": {"id": "Readme"}}),
    ("finding origin without a finding", {"change": {"origin": "finding"}}),
    ("finding on a project gate", {"change": {"finding": "0123456789abcdef"}}),
    ("unknown origin", {"change": {"origin": "person"}}),
    ("files with ..", {"change": {"files": ["../outside.py"]}}),
    ("files with an inner ..", {"change": {"files": ["gates/../gates/common.py"]}}),
    ("files absolute", {"change": {"files": ["/etc/passwd"]}}),
    ("files with a drive", {"change": {"files": ["C:/x.py"]}}),
    ("files with a backslash", {"change": {"files": ["gates\\common.py"]}}),
    ("files not normalized", {"change": {"files": ["./gates/common.py"]}}),
    ("files with a double slash", {"change": {"files": ["gates//common.py"]}}),
    ("files ending in a slash", {"change": {"files": ["gates/"]}}),
    ("files a folder", {"change": {"files": ["gates"]}}),
    ("files dot", {"change": {"files": ["."]}}),
    ("files empty path", {"change": {"files": [""]}}),
    ("files twice", {"change": {"files": ["gates/common.py", "gates/common.py"]}}),
]


@pytest.mark.parametrize(("name", "how"), INVALID, ids=[name for name, _ in INVALID])
def test_an_invalid_gate_file_is_refused(root, name, how):
    with pytest.raises(gates.GateFileError):
        gates.parse(_with(**how), root)


def test_broken_json_is_refused(root):
    (root / gates.GATES_FILE).write_text('{"version": 1, "gates": [', encoding="utf-8")
    with pytest.raises(gates.GateFileError):
        gates.load(root)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_files_link_that_leads_outside_the_project_is_refused(root, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("# outside\n", encoding="utf-8")
    (root / "gates" / "away.py").symlink_to(outside)
    with pytest.raises(gates.GateFileError):
        gates.parse(_with({"files": ["gates/away.py"]}), root)
    (root / "gates" / "inside.py").symlink_to(root / "gates" / "common.py")
    assert gates.parse(_with({"files": ["gates/inside.py"]}), root)


def test_key_order_does_not_change_the_definition_hash(root):
    entry = GOOD["gates"][0]
    shuffled = {"version": 1, "gates": [dict(reversed(list(entry.items())))]}
    first = gates.parse({"version": 1, "gates": [entry]}, root)[0]
    second = gates.parse(shuffled, root)[0]
    assert gates.spec_hash(first) == gates.spec_hash(second)
    assert gates.trust_hash(first, root) == gates.trust_hash(second, root)
    # files are sorted; the default timeout is filled in
    files = gates.parse(_with({"files": ["gates/readme_parity.py", "gates/common.py"]}), root)[0]
    again = gates.parse(_with({"files": ["gates/common.py", "gates/readme_parity.py"]}), root)[0]
    assert gates.spec_hash(files) == gates.spec_hash(again)
    assert gates.spec_hash(gates.parse(_with(drop="timeout"), root)[0]) == gates.spec_hash(
        gates.parse(_with({"timeout": 120}), root)[0]
    )


def test_the_definition_hash_is_the_contract_formula(root):
    import hashlib

    gate = gates.parse(GOOD, root)[0]
    spec = {
        "id": "readme-ko",
        "run": ["python3", "gates/readme_parity.py"],
        "when": ["README.md", "README.ko.md"],
        "timeout": 120,
        "files": ["gates/readme_parity.py"],
        "origin": "project",
        "finding": None,
    }
    text = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert gates.spec_hash(gate) == hashlib.sha256(text.encode()).hexdigest()
    content = hashlib.sha256(b"# readme_parity.py\n").hexdigest()
    joined = gates.spec_hash(gate) + f"\ngates/readme_parity.py\0{content}"
    assert gates.trust_hash(gate, root) == hashlib.sha256(joined.encode()).hexdigest()


def test_the_trust_hash_covers_the_files_only(root):
    gate = gates.parse(GOOD, root)[1]
    before = gates.trust_hash(gate, root)
    (root / "docs" / "target.md").write_text("changed target\n", encoding="utf-8")
    assert gates.trust_hash(gate, root) == before  # only named in run: under check
    (root / "gates" / "common.py").write_text("# changed\n", encoding="utf-8")
    after = gates.trust_hash(gate, root)
    assert after != before
    (root / "gates" / "common.py").unlink()
    assert gates.trust_hash(gate, root) not in (before, after)  # missing is part of it


def test_when_matches_any_folder(root):
    gate = gates.parse(_with({"when": ["*.py"]}), root)[0]
    assert gate.matches(["a/b/c.py"]) and gate.matches(["c.py"])
    assert not gate.matches(["c.pyc", "README.md"])
    assert not gates.parse(GOOD, root)[0].matches(["docs/README.md"])


# Review round 1 -------------------------------------------------------------------------


def test_a_gate_file_that_is_not_utf8_is_a_gate_file_error(root):
    (root / gates.GATES_FILE).write_bytes(b"\xff")
    with pytest.raises(gates.GateFileError):
        gates.load(root)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links")
def test_a_files_entry_in_a_link_loop_is_a_gate_file_error(root):
    (root / "gates" / "loop.py").symlink_to("loop2.py")
    (root / "gates" / "loop2.py").symlink_to("loop.py")
    with pytest.raises(gates.GateFileError):
        gates.parse(_with({"files": ["gates/loop.py"]}), root)


def test_anything_wrong_in_parsing_is_a_gate_file_error(root, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(gates, "_file_path", broken)
    with pytest.raises(gates.GateFileError):
        gates.parse(GOOD, root)


def test_an_id_or_finding_with_a_trailing_line_break_is_invalid(root):
    with pytest.raises(gates.GateFileError, match="id"):
        gates.parse(_with({"id": "readme-ko\n"}), root)
    finding = json.loads(json.dumps(GOOD))
    finding["gates"][1]["finding"] = "0123456789abcdef\n"
    with pytest.raises(gates.GateFileError, match="finding"):
        gates.parse(finding, root)


def test_a_damaged_trust_record_is_written_over_without_an_error(root, tmp_path):
    import stat

    gate = gates.parse(GOOD, root)[0]
    path = tmp_path / "trust.json"
    path.write_text(json.dumps({"version": 1, "projects": {"p": "x", "q": []}}), encoding="utf-8")
    record = gates.read_trust(path)
    assert gates.trusted_hash(record, "p", gate.id) is None
    assert gates.trusted_hash(record, "q", gate.id) is None
    gates.write_trust("p", gate, "h" * 64, path=path)
    assert gates.trusted_hash(gates.read_trust(path), "p", gate.id) == "h" * 64
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_trust_hash_keeps_to_a_deadline(root):
    import time

    from faildex import fingerprint as fp

    gate = gates.parse(GOOD, root)[0]
    with pytest.raises(fp.FingerprintError, match="too slow"):
        gates.trust_hash(gate, root, deadline=time.monotonic() - 1)


def test_a_path_shaped_program_finds_its_windows_suffix(root, monkeypatch):
    (root / "gates" / "tool.cmd").write_text("@echo off\n", encoding="utf-8")
    gate = gates.Gate("t", ("gates/tool",), ("*",))
    monkeypatch.setattr(gates, "_WINDOWS", True)
    found = gates.program(gate, root, {"PATHEXT": ".COM;.EXE;.BAT;.CMD"})
    assert found is not None and found.lower() == str(root / "gates" / "tool.cmd").lower()
    monkeypatch.setattr(gates, "_WINDOWS", False)
    assert gates.program(gate, root, {"PATHEXT": ".CMD"}) is None


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
def test_a_gate_file_that_is_not_a_regular_file_is_not_read(root):
    os.mkfifo(root / gates.GATES_FILE)  # reading it would wait forever
    with pytest.raises(gates.GateFileError, match="regular file"):
        gates.load(root)


def test_a_gate_file_over_1_mib_is_not_read(root):
    (root / gates.GATES_FILE).write_bytes(b" " * (gates.MAX_FILE + 1))
    with pytest.raises(gates.GateFileError, match="MiB"):
        gates.load(root)


# Review round 2: one way to read faildex's small JSON files --------------------------------


def _returns_soon(call, seconds=3.0):
    import threading

    box = []
    thread = threading.Thread(target=lambda: box.append(call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert box, "still waiting"
    return box[0]


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
def test_a_trust_record_that_is_a_fifo_reads_as_empty(tmp_path):
    path = tmp_path / "trust.json"
    os.mkfifo(path)
    assert _returns_soon(lambda: gates.read_trust(path)) == {"version": 1, "projects": {}}


def test_a_trust_record_nested_too_deep_reads_as_empty(tmp_path):
    path = tmp_path / "trust.json"
    path.write_text("[" * 100000, encoding="utf-8")
    assert gates.read_trust(path) == {"version": 1, "projects": {}}


def test_read_json_has_one_error_for_everything_but_a_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        gates.read_json(tmp_path / "none.json")
    for name, data in (("bytes", b"\xff"), ("deep", b"[" * 100000), ("big", b" " * 20)):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(gates.Unreadable):
            gates.read_json(tmp_path / name, limit=10 if name == "big" else gates.MAX_FILE)
    with pytest.raises(gates.Unreadable):
        gates.read_json(tmp_path)  # a folder


def test_replacing_a_file_retries_no_longer_than_the_deadline(tmp_path, monkeypatch):
    import time

    def busy(*args):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(os, "replace", busy)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        gates.replace_json(tmp_path / "x.json", {}, deadline=time.monotonic() - 1)
    assert time.monotonic() - started < 0.5
    assert [p.name for p in tmp_path.iterdir()] == []


def test_cleanup_waits_keep_to_the_deadline():
    import time

    assert gates.cleanup_wait(None, 5) == 5
    assert gates.cleanup_wait(time.monotonic() + 100, 5) == 5
    assert gates.cleanup_wait(time.monotonic() + 2, 30) <= 2
    assert gates.cleanup_wait(time.monotonic() - 10, 30) == gates.CLEANUP_FLOOR
