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
from faildex.store import STORE_MARK, is_faildex_store, mark_store, open_store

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


def test_the_committed_public_store_is_rebuilt_with_nothing_left(data_dir, tmp_path, capsys):
    out = tmp_path / "store"
    shutil.copytree(ROOT / "store", out)  # with its .cypherlite lock files and wal/ as here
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


def test_a_part_relate_left_behind_counts_as_relate_s_but_not_a_lookalike(tmp_path, capsys):
    """Relate names its parts <lo>-<hi>-<32 hex>.parquet; one a rewrite could not delete
    (Windows keeps a file that is still mapped) is Relate's. Any other name is not."""
    out = _ingested(tmp_path / "store", capsys)
    (out / STORE_MARK).unlink()
    stale = out / "nodes" / ("0-262144-" + "ab" * 16 + ".parquet")
    stale.write_bytes(b"PAR1")
    assert is_faildex_store(out)
    stale.rename(out / "nodes" / ("0-262144-" + "AB" * 16 + ".parquet"))  # not Relate's case
    assert not is_faildex_store(out)


def test_a_store_from_before_the_mark_with_lock_wal_and_ds_store_is_ingested(tmp_path, capsys):
    out = _ingested(tmp_path / "store", capsys)
    (out / STORE_MARK).unlink()
    (out / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (out / "wal" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    assert (out / "wal").is_dir() and any(p.suffix == ".log" for p in (out / "wal").iterdir())
    assert is_faildex_store(out)
    assert main(["ingest", *CLAUDE, "--store", str(out)]) == 0
    assert not [p for p in tmp_path.iterdir() if ".old-" in p.name]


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
