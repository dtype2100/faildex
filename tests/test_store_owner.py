"""PR #61 review T1: a store is replaced only when it is faildex's, and after the swap only
what faildex and Relate wrote is deleted from the old folder; a user's file always stays.

Relate's own files, as a real store holds them (checked by opening stores in every
state): `manifest.json`, the part files it lists, `.cypherlite.lock`,
`.cypherlite.writer`, `.cypherlite/schema/schema.cypher`, and in `wal/` its two lock
files and numbered `NNNNNNNN.log` files. Finder adds `.DS_Store`.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from faildex import build
from faildex.cli import main
from faildex.store import FILES_LIST, STORE_MARK, is_faildex_store, mark_store, open_store

FIXTURES = Path(__file__).parent / "fixtures"
CLAUDE = ["--claude", str(FIXTURES / "claude_code")]
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def data_dir(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(FIXTURES / "claude_code", data / "wisp" / "transcripts" / "proj")
    (data / "codex-trajectories").mkdir()
    for name in ("trajectories.train.jsonl", "trajectories.eval.jsonl"):
        shutil.copy(FIXTURES / "codex" / "trajectories.sample.jsonl", data / "codex-trajectories" / name)
    return data


def _lookalike(folder: Path) -> Path:
    folder.mkdir(parents=True)
    manifest = {"format_version": 5, "node_parts": [], "rel_parts": []}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def _ingested(folder: Path, capsys) -> Path:
    assert main(["ingest", *CLAUDE, "--store", str(folder)]) == 0
    capsys.readouterr()
    return folder


def _build(data_dir, out, capsys):
    code = main(["build-store", "--data", str(data_dir), "--out", str(out)])
    return code, capsys.readouterr()


# --- 1. the check before a swap -------------------------------------------------------


@pytest.mark.parametrize(
    "mark",
    [b"", b"not json", b'{"made_by": "someone else", "version": "1"}\n', b'{"made_by": "faildex"}'],
    ids=["empty", "not-json", "other-maker", "no-version"],
)
def test_a_mark_faildex_did_not_write_is_no_mark(data_dir, tmp_path, capsys, mark):
    out = _lookalike(tmp_path / "store")
    (out / STORE_MARK).write_bytes(mark)
    (out / "NOTES.md").write_text("mine\n", encoding="utf-8")
    assert not is_faildex_store(out)
    code, said = _build(data_dir, out, capsys)
    assert code == 1 and "no store in it" in said.out
    assert (out / "NOTES.md").read_text(encoding="utf-8") == "mine\n"


def test_a_mark_that_is_a_symlink_is_no_mark(data_dir, tmp_path, capsys):
    real = tmp_path / "real-mark"
    real.write_text(json.dumps({"made_by": "faildex", "version": "0.1.0"}) + "\n")
    out = _lookalike(tmp_path / "store")
    (out / STORE_MARK).symlink_to(real)
    (out / "NOTES.md").write_text("mine\n", encoding="utf-8")
    assert not is_faildex_store(out)
    assert _build(data_dir, out, capsys)[0] == 1
    assert (out / "NOTES.md").is_file()


def test_a_user_folder_named_like_relate_s_is_refused(data_dir, tmp_path, capsys):
    out = _lookalike(tmp_path / "store")
    (out / ".cypherlite").mkdir()
    (out / ".cypherlite" / "diary.txt").write_text("mine\n", encoding="utf-8")
    assert not is_faildex_store(out)
    assert _build(data_dir, out, capsys)[0] == 1
    assert (out / ".cypherlite" / "diary.txt").is_file()


def test_a_part_file_the_manifest_does_not_list_is_refused(data_dir, tmp_path, capsys):
    out = _lookalike(tmp_path / "store")
    (out / "nodes").mkdir()
    (out / "nodes" / "notes.parquet").write_text("mine\n", encoding="utf-8")
    assert not is_faildex_store(out)
    assert _build(data_dir, out, capsys)[0] == 1
    assert (out / "nodes" / "notes.parquet").is_file()
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 1
    assert (out / "nodes" / "notes.parquet").is_file()


# --- 2. stores that are faildex's go on working --------------------------------------


@pytest.mark.parametrize("lock", [None, b"", b"CYPHERLITE-LOCK-v1 root\n"], ids=["none", "empty", "text"])
def test_the_committed_public_store_is_rebuilt_with_nothing_left(data_dir, tmp_path, capsys, lock):
    """With no lock file (a fresh clone), the empty one a first open leaves, or its text."""
    out = tmp_path / "store"
    shutil.copytree(ROOT / "store", out)  # with its .cypherlite lock files and wal/ as here
    if lock is None:
        (out / ".cypherlite.lock").unlink(missing_ok=True)
    else:
        (out / ".cypherlite.lock").write_bytes(lock)
    assert is_faildex_store(out)
    code, said = _build(data_dir, out, capsys)
    assert code == 0, said
    assert not [p for p in tmp_path.iterdir() if ".old-" in p.name or ".building-" in p.name]


def test_a_store_ingest_wrote_is_ingested_again(tmp_path, capsys):
    from faildex.store import store_entries

    out = _ingested(tmp_path / "store", capsys)
    for _ in range(3):
        assert store_entries(out)[1] == []  # whatever Relate left there (Windows included)
        assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0, capsys.readouterr().out
    assert not [p for p in tmp_path.iterdir() if ".old-" in p.name or ".writing-" in p.name]
    assert "kept" not in capsys.readouterr().err


def test_a_part_relate_left_behind_lets_the_store_be_replaced_but_is_never_deleted(tmp_path, capsys):
    """A20-1: a file named as Relate names its parts (<lo>-<hi>-<32 hex>.parquet) that the
    manifest does not list lets the store be replaced (a rewrite on Windows can leave one),
    but its name proves nothing: after the swap it stays, as it was, in the kept folder."""
    out = _ingested(tmp_path / "store", capsys)
    (out / STORE_MARK).unlink()
    (out / FILES_LIST).unlink(missing_ok=True)
    stale = out / "nodes" / ("0-262144-" + "ab" * 16 + ".parquet")
    stale.write_bytes(b"my parquet, named like Relate's")
    assert is_faildex_store(out)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    said = capsys.readouterr()
    kept = _kept(tmp_path)
    assert (kept / "nodes" / stale.name).read_bytes() == b"my parquet, named like Relate's"
    assert "kept" in said.err and stale.name in said.err
    assert not (out / "nodes" / stale.name).exists()  # nor copied into the new store
    stale.parent.mkdir(parents=True, exist_ok=True)
    lookalike = out / "nodes" / ("0-262144-" + "AB" * 16 + ".parquet")  # not Relate's case
    lookalike.write_bytes(b"x")
    (out / STORE_MARK).unlink()
    (out / FILES_LIST).unlink(missing_ok=True)
    assert not is_faildex_store(out)


def _kept(parent: Path) -> Path:
    (kept,) = [p for p in parent.iterdir() if p.name.startswith(".store.old-")]
    return kept


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("wal/12345678.log", b"my log, named like Relate's WAL"),
        (".cypherlite.lock", b"my lock notes"),
        ("wal/.cypherlite.writer", b"not empty: mine"),
        (".cypherlite/schema/schema.cypher", b"my notes\n"),
        (".DS_Store", b"not Finder's"),
    ],
)
def test_a_user_file_with_a_relate_or_faildex_name_stays_after_the_swap(tmp_path, capsys, name, content):
    """A20-1: deleting needs proof, not a name: faildex's list of the files it wrote (name,
    size, SHA-256), the old manifest's own parts, or a format Relate's runtime files have
    (CYPHERLITE-LOCK-v1 lock files, an empty writer file, MDBWAL01 logs, a CREATE schema,
    Finder's Bud1). A user's file under such a name stays, content and all."""
    out = _ingested(tmp_path / "store", capsys)
    target = out / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    said = capsys.readouterr()
    kept = _kept(tmp_path)
    assert (kept / name).read_bytes() == content
    assert "kept" in said.err


def test_a_user_s_swap_mark_name_stops_the_swap_and_is_not_touched(tmp_path, capsys):
    """A swap writes its own .faildex-swap.json into the store it sets aside; a user's file
    of that name would be overwritten, so the store is refused and the file stays."""
    out = _ingested(tmp_path / "store", capsys)
    (out / ".faildex-swap.json").write_bytes(b'{"note": "mine"}')
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 1
    said = capsys.readouterr().out
    assert str(out / ".faildex-swap.json") in said and "move it away or delete it" in said
    assert (out / ".faildex-swap.json").read_bytes() == b'{"note": "mine"}'
    assert not [p for p in tmp_path.iterdir() if ".old-" in p.name or ".writing-" in p.name]


def test_build_keeps_a_user_s_parquet_named_like_a_part(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    mine = out / "relationships" / ("1-2-" + "cd" * 16 + ".parquet")
    mine.write_bytes(b"mine")
    code, said = _build(data_dir, out, capsys)
    assert code == 0 and "kept" in said.err
    assert (_kept(tmp_path) / "relationships" / mine.name).read_bytes() == b"mine"


def test_faildex_lists_the_files_it_wrote_with_size_and_hash(tmp_path, capsys):
    import hashlib

    out = _ingested(tmp_path / "store", capsys)
    listed = json.loads((out / FILES_LIST).read_text(encoding="utf-8"))
    assert listed["made_by"] == "faildex"
    files = {f["path"]: f for f in listed["files"]}
    assert "manifest.json" in files and any(p.startswith("nodes/") for p in files)
    for path, entry in files.items():
        data = (out / path).read_bytes()
        assert entry["size"] == len(data) and entry["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_store_that_is_open_for_reading_is_ingested(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    reader = open_store(out)
    try:
        code = main(["ingest", *CLAUDE, "--store", str(out)])
    finally:
        reader.close()
    if os.name == "nt":
        # Windows will not rename a folder a reader holds open: the store is kept as it was.
        assert code == 1 and "which is in use" in capsys.readouterr().out
        assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0  # and works once it is free
        return
    assert code == 0


# --- 3. after the swap: a user's file in a marked store stays -------------------------


def test_build_keeps_a_user_s_file_from_a_marked_store_and_says_where(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    (out / "notes.txt").write_text("mine\n", encoding="utf-8")
    code, said = _build(data_dir, out, capsys)
    assert code == 0
    kept = [p for p in tmp_path.iterdir() if p.name.startswith(".store.old-")]
    assert len(kept) == 1 and (kept[0] / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert sorted(p.name for p in kept[0].iterdir()) == ["notes.txt"]  # faildex's files went
    assert f"kept {kept[0]}" in said.err and "notes.txt" in said.err
    assert (out / "manifest.json").is_file() and not (out / "notes.txt").exists()


def test_ingest_keeps_a_user_s_file_from_a_marked_store_and_says_where(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    (out / "wal" / "my.txt").write_text("mine\n", encoding="utf-8")
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    said = capsys.readouterr()
    kept = [p for p in tmp_path.iterdir() if p.name.startswith(".store.old-")]
    assert len(kept) == 1 and (kept[0] / "wal" / "my.txt").read_text(encoding="utf-8") == "mine\n"
    assert "kept" in said.err and "my.txt" in said.err


def test_a_valid_mark_is_what_mark_store_writes(tmp_path):
    out = _lookalike(tmp_path / "store")
    mark_store(out)
    assert is_faildex_store(out)
    assert os.path.isfile(out / STORE_MARK) and not os.path.islink(out / STORE_MARK)


# --- PR #63 review 1 (P1): a folder goes only when it is Relate's or emptied by proof ------


@pytest.mark.parametrize("folder", ["my-empty-dir", "nodes/my-sub"])
def test_ingest_keeps_an_empty_user_folder_and_names_it(tmp_path, capsys, folder):
    out = _ingested(tmp_path / "store", capsys)
    (out / folder).mkdir(parents=True)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    said = capsys.readouterr()
    kept = _kept(tmp_path)
    assert (kept / folder).is_dir()
    assert "kept" in said.err and folder in said.err


def test_build_keeps_an_empty_user_folder_and_names_it(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    (out / "my-empty-dir").mkdir()
    code, said = _build(data_dir, out, capsys)
    assert code == 0 and "my-empty-dir" in said.err
    assert (_kept(tmp_path) / "my-empty-dir").is_dir()


def test_an_empty_folder_inside_a_user_folder_stays_even_read_only(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    (out / "mine" / "inner").mkdir(parents=True)
    if os.name != "nt":
        (out / "mine").chmod(0o555)
    try:
        assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
        kept = _kept(tmp_path)
        assert (kept / "mine" / "inner").is_dir()
    finally:
        for p in tmp_path.rglob("mine"):
            p.chmod(0o755)


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows thing")
def test_a_junction_in_the_store_is_never_followed_nor_removed(tmp_path, capsys):
    import _winapi

    outside = tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    (outside / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    out = _ingested(tmp_path / "store", capsys)
    _winapi.CreateJunction(str(outside), str(out / "linked"))
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert (outside / "empty").is_dir() and (outside / ".DS_Store").is_file()
    assert "linked" in capsys.readouterr().err


def test_the_kept_note_says_what_could_not_be_proven(data_dir, tmp_path, capsys):
    """Review 1 of PR #63 (P2-4): a part Relate left can stay too, so the note does not
    claim faildex did not write it; it says faildex could not prove who did."""
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    (out / "notes.txt").write_text("mine\n", encoding="utf-8")
    _, said = _build(data_dir, out, capsys)
    assert "could not prove" in said.err and "did not write" not in said.err


# --- review 1 of PR #63 (agy P2): the list proves only what it matches -------------------


def test_a_listed_file_whose_hash_differs_stays(tmp_path, capsys):
    """Listed by path and size, but its content is not what was listed: only the SHA-256
    tells them apart, and the list proves nothing about it."""
    import hashlib

    out = _ingested(tmp_path / "store", capsys)
    (out / "notes.txt").write_text("listed later by hand\n", encoding="utf-8")
    other = b"LISTED LATER BY HAND\n"
    assert len(other) == (out / "notes.txt").stat().st_size
    listed = json.loads((out / FILES_LIST).read_text(encoding="utf-8"))
    listed["files"].append(
        {"path": "notes.txt", "size": len(other), "sha256": hashlib.sha256(other).hexdigest()}
    )
    (out / FILES_LIST).write_text(json.dumps(listed), encoding="utf-8")
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert (_kept(tmp_path) / "notes.txt").read_text(encoding="utf-8") == "listed later by hand\n"


def test_a_list_that_is_not_in_faildex_s_form_proves_nothing(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    (out / "notes.txt").write_text("mine\n", encoding="utf-8")
    import hashlib

    data = (out / "notes.txt").read_bytes()
    forged = {"made_by": "faildex", "files": [{"path": "notes.txt", "size": len(data),
              "sha256": hashlib.sha256(data).hexdigest(), "extra": 1}]}
    (out / FILES_LIST).write_text(json.dumps(forged), encoding="utf-8")
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert (_kept(tmp_path) / "notes.txt").is_file()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_listed_path_that_is_a_symlink_stays(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    import hashlib

    target = tmp_path / "outside.txt"
    target.write_text("outside\n", encoding="utf-8")
    (out / "link.txt").symlink_to(target)
    data = target.read_bytes()  # listed exactly as the file the link points to
    listed = json.loads((out / FILES_LIST).read_text(encoding="utf-8"))
    listed["files"].append(
        {"path": "link.txt", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    )
    (out / FILES_LIST).write_text(json.dumps(listed), encoding="utf-8")
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert (_kept(tmp_path) / "link.txt").is_symlink() and target.is_file()


def test_a_list_too_large_to_be_faildex_s_is_ignored(tmp_path):
    from faildex.store import _file_list

    out = _lookalike(tmp_path / "store")
    (out / FILES_LIST).write_text('{"made_by": "faildex", "files": []}' + " " * (17 << 20))
    assert _file_list(out) is None



# --- review 2 of PR #63 (agy P1): Finder's file proves nothing in a folder of the user's ----

BUD1 = b"\x00\x00\x00\x01Bud1" + b"\x00" * 26


def _user_folders_with_finder_files(out: Path) -> None:
    (out / "my-empty-dir").mkdir()
    (out / "my-empty-dir" / ".DS_Store").write_bytes(BUD1)
    (out / "mine").mkdir()
    (out / "mine" / ".DS_Store").write_bytes(BUD1)
    (out / "mine" / "notes.txt").write_text("mine\n", encoding="utf-8")


def _no_finder_file_in(out: Path) -> None:
    assert not (out / "mine").exists() and not (out / "my-empty-dir").exists()
    assert not list(out.rglob(".DS_Store"))
    listed = json.loads((out / FILES_LIST).read_text(encoding="utf-8"))["files"]
    assert not [f for f in listed if f["path"].endswith(".DS_Store")]


def test_ingest_keeps_user_folders_holding_finder_files(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    _user_folders_with_finder_files(out)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    said = capsys.readouterr().err
    kept = _kept(tmp_path)
    assert (kept / "my-empty-dir" / ".DS_Store").read_bytes() == BUD1
    assert (kept / "mine" / ".DS_Store").is_file() and (kept / "mine" / "notes.txt").is_file()
    assert "my-empty-dir" in said and "mine" in said
    _no_finder_file_in(out)


def test_build_keeps_user_folders_holding_finder_files(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    _user_folders_with_finder_files(out)
    code, said = _build(data_dir, out, capsys)
    assert code == 0 and "my-empty-dir" in said.err and "mine" in said.err
    kept = _kept(tmp_path)
    assert (kept / "my-empty-dir" / ".DS_Store").is_file() and (kept / "mine" / "notes.txt").is_file()
    _no_finder_file_in(out)


def test_finder_files_where_relate_writes_go_with_the_old_store(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    (out / ".DS_Store").write_bytes(BUD1)
    (out / "nodes" / ".DS_Store").write_bytes(BUD1)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".store.old-")]
    _no_finder_file_in(out)


# --- review 2 of PR #63 (Codex P2): an unmarked store with a swap mark of the user's ------


def _unmarked(out: Path) -> Path:
    """A store of before faildex's mark: only Relate's files, no mark, no list."""
    (out / ".faildex-store").unlink()
    (out / FILES_LIST).unlink()
    return out


def test_an_unmarked_store_with_a_user_s_swap_mark_names_it_on_ingest(tmp_path, capsys):
    out = _unmarked(_ingested(tmp_path / "store", capsys))
    (out / ".faildex-swap.json").write_bytes(b'{"note": "mine"}')
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 1
    said = capsys.readouterr().out
    assert str(out / ".faildex-swap.json") in said and "move it away or delete it" in said
    assert (out / ".faildex-swap.json").read_bytes() == b'{"note": "mine"}'


def test_an_unmarked_store_with_a_user_s_swap_mark_names_it_on_build(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    build.build_store(data_dir, out)
    _unmarked(out)
    (out / ".faildex-swap.json").write_bytes(b'{"note": "mine"}')
    code, said = _build(data_dir, out, capsys)
    assert code == 1
    assert str(out / ".faildex-swap.json") in said.out and "move it away or delete it" in said.out


def test_an_unmarked_old_store_is_replaced_and_leaves_nothing(tmp_path, capsys):
    """agy P2-1: a store of before the mark (Relate's files only, Finder's at the top)
    is proven Relate's file by file and leaves no old folder behind."""
    out = _unmarked(_ingested(tmp_path / "store", capsys))
    (out / ".DS_Store").write_bytes(BUD1)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".store.old-")]

