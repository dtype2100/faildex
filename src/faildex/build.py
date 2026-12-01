"""Build the committed store from the public datasets.

The store holds public data only. Each dataset is pinned to one revision in
`SOURCES`, downloaded by `make data` into `.tmp/data/<name>`, and read through
the same adapters that read a user's own logs. A Call keeps a pointer of the
form `<dataset name>/<path inside the dataset>:<line>`, never a local path.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import relate

from faildex.adapters import claude_code, codex
from faildex.schema import BATCH, CallRecord, ingest


@dataclass(frozen=True)
class Source:
    name: str
    repo: str
    revision: str
    license: str
    agent: str
    paths: tuple[str, ...]

    @property
    def url(self) -> str:
        return f"https://huggingface.co/datasets/{self.repo}"


SOURCES = (
    Source(
        name="wisp",
        repo="crispwisp/wisp-claude-code-sessions",
        revision="c2c90b59174318ab0b163ec9c9ac82bb879288ce",
        license="MIT",
        agent="claude_code",
        paths=("transcripts",),
    ),
    Source(
        name="codex-trajectories",
        repo="israellaguan/codex-tool-use-trajectories",
        revision="69019b2c717fe7be8f4fab16b317e4b8bbcf831b",
        license="MIT",
        agent="codex",
        paths=("trajectories.train.jsonl", "trajectories.eval.jsonl"),
    ),
)

_SOURCE = """
MERGE (d:Source {name: $name})
  SET d.repo = $repo, d.revision = $revision, d.license = $license, d.url = $url
"""

_FROM = """
UNWIND $rows AS row
MATCH (s:Session {id: row.session_key}), (d:Source {name: row.source})
MERGE (s)-[:FROM]->(d)
"""

_COUNTS = {
    "Source": "MATCH (n:Source) RETURN count(n) AS n",
    "Session": "MATCH (n:Session) RETURN count(n) AS n",
    "Call": "MATCH (n:Call) RETURN count(n) AS n",
    "Command": "MATCH (n:Command) RETURN count(n) AS n",
    "ErrorSig": "MATCH (n:ErrorSig) RETURN count(n) AS n",
    "failed calls": "MATCH (n:Call) WHERE n.ok = false RETURN count(n) AS n",
    "relationships": "MATCH ()-[r]->() RETURN count(r) AS n",
}


def read_source(source: Source, data_dir: Path) -> Iterator[CallRecord]:
    """Records of one dataset, with pointers rewritten relative to the dataset."""
    root = data_dir / source.name
    paths = [root / rel for rel in source.paths]
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"{path} is missing; run `make data` first")
    if source.agent == "codex":
        records = codex.read_files(paths)  # one numbering across the dataset's files
    else:
        records = (record for path in paths for record in claude_code.read_dir(path))
    for record in records:
        inside = Path(record.source_path).resolve().relative_to(root.resolve())
        yield replace(record, source_path=f"{source.name}/{inside.as_posix()}")


def counts(db) -> dict[str, int]:
    return {name: next(iter(db.execute(query)))["n"] for name, query in _COUNTS.items()}


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _peak_rss_mb() -> float:
    """Peak memory of this process in MB; 0.0 where `resource` is missing (Windows)."""
    try:
        import resource
    except ImportError:
        return 0.0
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def build_store(data_dir: Path, out: Path) -> dict:
    """Rebuild the store at `out` from scratch and return what was written.

    The new store is built next to `out` and swapped in only when the build
    succeeded, so a failed rebuild (missing data, a bad file) leaves the old
    store untouched. Raises `store.NotAStore`, before reading anything, when `out` is a
    file or a folder with other files and no store in it.
    """
    import secrets

    from faildex.insight import tilde_path
    from faildex.locks import held_saying
    from faildex.store import (
        _write_lock,
        clear_set_aside,
        refuse_non_store,
        remove_tree,
        say_kept,
        say_waiting,
    )

    started = time.monotonic()
    # The real folder: `--out .` has no name to put a work folder beside, and a symlinked
    # store is rebuilt where it points, as `write_store` writes it.
    out = Path(out).resolve()
    # Only an empty folder or a store is ever replaced: a project's own `store/` (the
    # default --out is relative to the current folder) must never be set aside and deleted.
    refuse_non_store(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # The store's write lock, as every writer takes it (`store.write_store`): another
    # build-store or an ingest finishes first, and nobody's work folder is anybody else's.
    with held_saying(_write_lock(out), lambda: say_waiting(tilde_path(out))):
        refuse_non_store(out)  # it may have changed while this waited
        token = secrets.token_hex(8)
        work = out.parent / f".{out.name}.building-{token}"
        old = out.parent / f".{out.name}.old-{token}"
        try:
            found = _build_into(data_dir, work)  # counted on the new store, still ours
            if out.exists():
                out.rename(old)
            try:
                work.rename(out)
            except BaseException:
                if old.exists() and not out.exists():
                    old.rename(out)  # the old store back in its place
                raise
        finally:
            remove_tree(work)
        kept = clear_set_aside(old)  # only files proven faildex's or Relate's go
        if kept:
            say_kept(old, kept)
        # Measured before the lock is let go: the next writer may be swapping right after.
        size = _size(out)
    return {
        "counts": found,
        "bytes": size,
        "seconds": time.monotonic() - started,
        "peak_rss_mb": _peak_rss_mb(),
    }


def _build_into(data_dir: Path, out: Path) -> dict[str, int]:
    """Build the store at `out` and return its counts, read before it is closed."""
    db = relate.connect(str(out))
    try:
        for source in SOURCES:
            records = list(read_source(source, data_dir))
            ingest(db, records)
            db.execute(
                "CREATE CONSTRAINT source_name IF NOT EXISTS "
                "FOR (n:Source) REQUIRE n.name IS UNIQUE"
            )
            db.execute(
                _SOURCE,
                {
                    "name": source.name,
                    "repo": source.repo,
                    "revision": source.revision,
                    "license": source.license,
                    "url": source.url,
                },
            )
            keys = sorted({r.session_key for r in records})
            rows = [{"session_key": k, "source": source.name} for k in keys]
            for i in range(0, len(rows), BATCH):
                db.execute(_FROM, {"rows": rows[i : i + BATCH]})
        db.commit()
        db.flush()
        found = counts(db)
    finally:
        db.close()
    from faildex.store import mark_store

    mark_store(out)
    return found


def report(result: dict, out: Path) -> str:
    from faildex.i18n import pad, t

    lines = [t("build.store", out=out)]
    lines += [f"  {name:<14} {value:>8,}" for name, value in result["counts"].items()]
    lines.append(f"  {pad(t('build.size'), 14)} {result['bytes'] / 1e6:>8.2f} MB")
    lines.append(f"  {pad(t('build.time'), 14)} {result['seconds']:>8.1f} s")
    lines.append(f"  {pad(t('build.memory'), 14)} {result['peak_rss_mb']:>8.0f} MB")
    return "\n".join(lines)
