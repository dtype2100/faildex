"""Opening the store.

A store directory in a fresh clone has only the committed files (manifest,
parquet parts, schema). Relate refuses a read-only open until its per-machine
files (lock file and write-ahead log) exist, and those are not committed. So a
first open on a new machine goes through one writable open, which creates them
without touching the data, and then reopens read-only.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

PRIVATE_STORE = Path("~/.faildex/store")
# The committed files of a store; lock files and the write-ahead log are per machine.
STORE_PARTS = ("manifest.json", "nodes", "relationships", ".cypherlite")
_HERE = Path(__file__).resolve().parent


def open_store(path: str | Path, read_only: bool = True, *, wait: bool = True):
    """Connect to the store at `path`. Raises FileNotFoundError when there is none.

    A fresh copy is prepared first (`_prepare`); with `wait=False`, a copy whose write
    lock someone else holds raises instead of waiting.
    """
    path = Path(path)
    if not (path / "manifest.json").is_file():
        from faildex.i18n import t

        raise FileNotFoundError(t("err.no_store", path=path))
    import relate  # here, not at the top: the hook reads its index without Relate

    if not read_only:
        return relate.connect(str(path))
    try:
        return relate.connect(str(path), read_only=True)
    except relate.OperationalError:
        _prepare(path, wait)
        return relate.connect(str(path), read_only=True)


def _prepare(path: Path, wait: bool = True) -> None:
    """The one writable open that creates the per-machine files of a fresh copy.

    Always under the write lock (created if missing), so it can never run while
    `write_store` has the store set aside: a writable open of the missing folder would
    create an empty store there. Once the lock is held, the store must still be there.
    """
    import relate

    from faildex.locks import held

    with held(_write_lock(path), wait=wait) as got:
        if not got:
            raise relate.OperationalError(f"{path} is being written")
        if not _has_store(Path(path)):
            raise relate.OperationalError(f"{path} is being replaced")
        relate.connect(str(path)).close()


def _write_lock(path: Path) -> Path:
    """The write lock of a store: a fixed name next to it, outside the folder a swap moves."""
    path = Path(path).resolve()
    return path.parent / f".{path.name}.write-lock"


# How often to retry moving the store aside, and how long to wait between tries.
SWAP_TRIES = 3
SWAP_WAIT = 0.5
# Inside every work folder and set-aside store: who made it, for which store, and its token.
SWAP_MARK = ".faildex-swap.json"


def say_waiting(where) -> None:
    """One line on stderr: this writer waits for another one's write lock."""
    import sys

    from faildex.i18n import t

    text = t("note.waiting_writer", where=where)
    encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except LookupError:  # an encoding Python does not know: plain ASCII is safe
        text = text.replace("…", "...").encode("ascii", errors="replace").decode("ascii")
    except UnicodeEncodeError:
        # An ASCII console (LANG=C): the note still shows, its ellipsis as three dots.
        text = text.replace("…", "...").encode(encoding, errors="replace").decode(encoding)
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def write_store(out: Path, write, after=None, waiting=None) -> bool:
    """Run `write(db)` on a copy of the store at `out`, then put the copy in its place.

    Readers keep seeing the untouched store while the copy is written, the way
    `build_store` swaps in a rebuilt store. A failed write leaves the store as it was.
    Returns False when the copy could not be swapped in (Windows refuses to rename a
    folder that a reader holds open): the old store is then kept and the copy dropped.

    Everything happens under the store's write lock, `after(out)` included, so writers
    take turns (`waiting()` is called once when this one has to wait for another) and whatever `after` publishes about the store (the hook's index) belongs
    to the store this writer put in place. A store reached through a symlink is written
    where the link points.

    Only folders proven ours are ever deleted: the work folder and set-aside store of
    this writer, named with its own random token and marked inside with that token and
    this store's path. A writer that is killed leaves them behind; the next writer puts
    a set-aside store back but deletes nothing of another writer's.
    """
    import secrets

    import relate

    from faildex.locks import held_saying

    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with held_saying(_write_lock(out), waiting or (lambda: None)):
        refuse_non_store(out)
        refuse_foreign_swap_mark(out)
        _recover(out)
        token = secrets.token_hex(8)
        work = out.parent / f".{out.name}.writing-{token}"
        old = out.parent / f".{out.name}.old-{token}"
        try:
            if _has_store(out):
                # Marked before the copy, so that a copy that fails half way leaves a
                # folder recovery knows as ours, never an unmarked half store.
                work.mkdir()
                _mark(work, out, token)
                # Lock files included: they mark each folder's role. Only faildex's and
                # Relate's own entries are copied: a user's file stays in the old folder
                # (`clear_set_aside` keeps it there), never a copy in the new store.
                proven = {
                    rel
                    for rel in proven_files(out)[0]
                    if rel not in (SWAP_MARK, STORE_MARK, FILES_LIST)
                    and rel.rsplit("/", 1)[-1] != FINDER_FILE  # Finder's: never copied
                }
                holders = {rel.rsplit("/", i)[0] for rel in proven for i in range(1, rel.count("/") + 1)}

                def foreign(folder, names):
                    rel = os.path.relpath(folder, out)
                    rel = "" if rel == "." else rel.replace(os.sep, "/") + "/"
                    return [n for n in names if f"{rel}{n}" not in proven | holders]

                shutil.copytree(out, work, dirs_exist_ok=True, ignore=foreign)
            db = relate.connect(str(work))  # a new store: Relate makes the folder first
            try:
                _mark(work, out, token)
                write(db)
            finally:
                db.close()
            mark_store(work)
            if not _swap(work, out, old, token):
                return False
            if after is not None:
                after(out)
            return True
        finally:
            if _is_ours(work, out, token):
                remove_tree(work)


def _retry_removal(function, name, _info) -> None:
    """An entry of a folder of faildex's own that would not go: make its folder, and the
    entry itself (Windows will not delete a read-only file), writable, then try again;
    anything that still cannot go is left, never raised."""
    import stat

    try:
        parent = os.path.dirname(name) or "."
        os.chmod(parent, os.stat(parent).st_mode | stat.S_IWUSR | stat.S_IXUSR)
        if not os.path.islink(name):
            extra = stat.S_IWUSR | stat.S_IRUSR | (stat.S_IXUSR if os.path.isdir(name) else 0)
            os.chmod(name, os.stat(name).st_mode | extra)
        function(name)
    except OSError:
        pass


def remove_tree(path: Path) -> None:
    """Delete a folder of faildex's own, even one copied from a read-only store (the copy
    keeps the store's permissions, so its folders and files refuse to be removed);
    anything that still cannot go is left, never raised."""
    import sys

    if not Path(path).exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_retry_removal)
    else:
        shutil.rmtree(path, onerror=_retry_removal)
    if Path(path).exists():
        shutil.rmtree(path, ignore_errors=True)


class NotAStore(Exception):
    """The folder named as a store holds other files and no store."""


# Inside every store faildex writes (`build-store`, `ingest`): this folder is faildex's.
STORE_MARK = ".faildex-store"
# Beside it: each file faildex wrote there, with its size and SHA-256 (A20).
FILES_LIST = ".faildex-files.json"
# A store's list holds a line per file: a few KB. Anything past this is not faildex's.
MAX_FILES_LIST = 16 << 20
MARK_MAKER = "faildex"
# Finder leaves this in any folder it shows; it is never a user's work.
FINDER_FILE = ".DS_Store"
# Relate's own files, as a store holds them in every state (opened by Relate to list them:
# a new store, one being written, one closed, one opened read-only, an empty one).
RELATE_TOP_FILES = frozenset({".cypherlite.lock", ".cypherlite.writer"})
RELATE_WAL_FILES = frozenset({".cypherlite.lock", ".cypherlite.writer"})
_WAL_LOG = re.compile(r"^\d{8}\.log$")
# How Relate names a part: a part a rewrite could not delete (Windows keeps a file that
# is still mapped) stays beside the parts the manifest lists, and is Relate's too.
_PART_NAME = re.compile(r"^\d+-\d+-[0-9a-f]{32}\.parquet$")


def mark_store(path: Path) -> None:
    """Leave faildex's mark in a store it has just written, and the list of the files it
    wrote there (`FILES_LIST`): what a later swap may delete on that proof alone."""
    import json

    from faildex import __version__

    path = Path(path)
    text = json.dumps({"made_by": MARK_MAKER, "version": __version__}) + "\n"
    (path / STORE_MARK).write_text(text, encoding="utf-8")
    files = []
    for rel in _all_files(path):
        if rel in (STORE_MARK, FILES_LIST, SWAP_MARK) or rel.rsplit("/", 1)[-1] == FINDER_FILE:
            continue  # Finder's file is Finder's, never on faildex's list
        size, digest = _size_and_hash(path / rel)
        files.append({"path": rel, "size": size, "sha256": digest})
    listed = {"made_by": MARK_MAKER, "files": files}
    (path / FILES_LIST).write_text(json.dumps(listed, indent=0) + "\n", encoding="utf-8")


def _all_files(path: Path) -> list[str]:
    """Every plain file under `path` (no symlink followed), as paths inside it."""
    out = []
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if _real_dir(Path(root) / d)]
        for name in names:
            full = Path(root) / name
            if _regular(full):
                out.append(full.relative_to(path).as_posix())
    return sorted(out)


def _size_and_hash(file: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(file, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def _regular(path: Path) -> bool:
    """A plain file, not a symlink (to anything) nor a folder."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _junction(path: Path) -> bool:
    """A Windows junction: a folder that is a link to another folder (never followed)."""
    if hasattr(os.path, "isjunction"):  # Python 3.12+
        return os.path.isjunction(path)
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _real_dir(path: Path) -> bool:
    """A folder itself: not a symlink to one, not a Windows junction."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode) and not _junction(path)
    except OSError:
        return False


def has_mark(path: Path) -> bool:
    """Whether `path` holds faildex's mark exactly as `mark_store` writes it: a plain file
    (never a symlink) with a JSON object of `made_by: faildex` and a version, nothing else."""
    import json

    mark = Path(path) / STORE_MARK
    if not _regular(mark):
        return False
    try:
        if os.lstat(mark).st_size > 256:
            return False
        data = json.loads(mark.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and set(data) == {"made_by", "version"}
        and data["made_by"] == MARK_MAKER
        and isinstance(data["version"], str)
        and bool(data["version"])
    )


def _manifest_parts(path: Path) -> set[str] | None:
    """The part files the store's manifest lists, as paths inside it; None when there is no
    manifest Relate could have written."""
    import json

    if not _regular(path / "manifest.json"):
        return None
    try:
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    parts = set()
    for key, folder in (("node_parts", "nodes"), ("rel_parts", "relationships")):
        listed = manifest.get(key)
        if not isinstance(listed, list):
            return None
        for part in listed:
            where = part.get("path") if isinstance(part, dict) else None
            if not isinstance(where, str) or where.count("/") != 1:
                return None
            if where.split("/")[0] != folder:
                return None
            parts.add(where)
    return parts


def store_entries(path: Path) -> tuple[list[str], list[str]]:
    """(known, unknown) entries of a store folder, as paths inside it, deepest first.

    Known: what faildex and Relate write there, each in the exact shape they write it
    (plain files, real folders, no symlinks): `manifest.json`, the part files it lists in
    `nodes/` and `relationships/` (and parts named exactly as Relate names them, which a
    rewrite could not delete), Relate's lock files at the top and in `wal/`, `wal/`'s
    numbered logs, `.cypherlite/schema/schema.cypher`, faildex's mark and swap mark, and
    Finder's `.DS_Store` anywhere. Anything else, or anything of the right name in the
    wrong shape, is unknown: a user's, never deleted."""
    path = Path(path)
    parts = _manifest_parts(path) or set()
    known: list[str] = []
    unknown: list[str] = []

    def file_ok(rel: str) -> bool:
        return _regular(path / rel)

    def walk(rel: str, allowed) -> bool:
        """Sort a folder's entries; True when everything in it is known."""
        clean = True
        try:
            names = sorted(entry.name for entry in os.scandir(path / rel))
        except OSError:
            unknown.append(rel)
            return False
        for name in names:
            child = f"{rel}/{name}" if rel else name
            if name == FINDER_FILE and file_ok(child):
                known.append(child)
                continue
            kind = allowed(child, name)
            if kind == "file" and file_ok(child):
                known.append(child)
            elif callable(kind) and _real_dir(path / child):
                if walk(child, kind):
                    known.append(child)
                else:
                    clean = False
            else:
                unknown.append(child)
                clean = False
        return clean

    def in_parts(child, name):
        return "file" if child in parts or _PART_NAME.match(name) else None

    def in_wal(child, name):
        return "file" if name in RELATE_WAL_FILES or _WAL_LOG.match(name) else None

    def in_schema(child, name):
        return "file" if name == "schema.cypher" else None

    def in_cypherlite(child, name):
        return in_schema if name == "schema" else None

    def at_top(child, name):
        if name == "manifest.json" or name in RELATE_TOP_FILES:
            return "file"
        if name == SWAP_MARK:
            return "file" if _swap_mark_shape(path / name) else None
        if name == STORE_MARK:
            return "file" if has_mark(path) else None
        if name == FILES_LIST:
            return "file" if _file_list(path) is not None else None
        return {"nodes": in_parts, "relationships": in_parts, "wal": in_wal,
                ".cypherlite": in_cypherlite}.get(name)

    walk("", at_top)
    known.sort(key=lambda rel: (-rel.count("/"), rel))
    return known, unknown


def is_faildex_store(path: Path) -> bool:
    """A store faildex may replace or write over: a Relate store (`looks_like_store`)
    whose manifest faildex can read, that carries faildex's exact mark (`has_mark`) or holds
    nothing but faildex's and Relate's own files (`store_entries`)."""
    path = Path(path)
    if not looks_like_store(path) or _manifest_parts(path) is None:
        return False
    return has_mark(path) or not store_entries(path)[1]


# Relate's runtime files, in the exact form Relate writes them (opened by Relate to see).
_LOCK_CONTENT = {
    ".cypherlite.lock": b"CYPHERLITE-LOCK-v1 root\n",
    "wal/.cypherlite.lock": b"CYPHERLITE-LOCK-v1 wal\n",
}
_EMPTY_FILES = frozenset({".cypherlite.writer", "wal/.cypherlite.writer"})
_WAL_FILE = re.compile(r"^wal/\d{8}\.log$")
_WAL_MAGIC = b"MDBWAL01"
_FINDER_MAGIC = b"\x00\x00\x00\x01Bud1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _file_list(path: Path) -> dict[str, tuple[int, str]] | None:
    """The list `mark_store` wrote, read only when it is exactly in faildex's form."""
    import json

    target = Path(path) / FILES_LIST
    if not _regular(target):
        return None
    try:
        if os.lstat(target).st_size > MAX_FILES_LIST:
            return None  # far past any list faildex writes: not read
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {"made_by", "files"}:
        return None
    if data["made_by"] != MARK_MAKER or not isinstance(data["files"], list):
        return None
    listed = {}
    for entry in data["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "size", "sha256"}:
            return None
        rel, size, digest = entry["path"], entry["size"], entry["sha256"]
        if not isinstance(rel, str) or rel.startswith("/") or ".." in rel.split("/"):
            return None
        if type(size) is not int or size < 0 or not isinstance(digest, str):
            return None
        if not _SHA256.match(digest):
            return None
        listed[rel] = (size, digest)
    return listed


def _head(file: Path, count: int) -> bytes:
    with open(file, "rb") as handle:
        return handle.read(count)


def _schema_text(file: Path) -> bool:
    """`.cypherlite/schema/schema.cypher` as Relate writes it: CREATE statements only."""
    try:
        if os.lstat(file).st_size > 1 << 20:
            return False
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return all(line.startswith("CREATE ") and line.endswith(";") for line in lines)


def _swap_mark_shape(file: Path) -> dict | None:
    """A swap mark exactly in the form `_mark` writes it, or None."""
    import json

    if not _regular(file):
        return None
    try:
        mark = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = (
        isinstance(mark, dict)
        and set(mark) == {"pid", "store", "token", "time"}
        and type(mark["pid"]) is int
        and isinstance(mark["store"], str)
        and isinstance(mark["token"], str)
        and isinstance(mark["time"], (int, float))
    )
    return mark if ok else None


def _swap_mark_is(file: Path, token: str | None) -> bool:
    """A swap mark in faildex's form, from this very swap (its token)."""
    mark = _swap_mark_shape(file)
    return bool(token) and mark is not None and mark["token"] == token


def proven_files(old: Path, token: str | None = None) -> tuple[list[str], list[str]]:
    """(files faildex may delete from a set-aside store, everything else), as paths inside
    it. A name proves nothing; a file goes only on one of these proofs:

    1. faildex's list of the files it wrote there (`FILES_LIST`): same path, size, SHA-256;
    2. the old manifest itself, and the parts it lists by their exact path;
    3. Relate's runtime files in the form Relate writes them: its lock files (empty, or
       their exact CYPHERLITE-LOCK-v1 text), its writer files (empty), its logs (`wal/NNNNNNNN.log`
       starting MDBWAL01), its schema (CREATE statements only);
    4. faildex's own mark and list in their exact form, and the swap mark of this swap;
    5. Finder's `.DS_Store` (its Bud1 header), at the top or in a folder Relate makes
       (`RELATE_DIRS`) only: in a folder of the user's it is the user's folder's.
    Anything else (a symlink, a folder of a user's, a file under one of those names that
    fails its proof) is left where it is."""
    old = Path(old)
    listed = _file_list(old) or {}
    parts = _manifest_parts(old)
    proven, others = [], []
    for root, dirs, names in os.walk(old):
        for name in list(dirs):
            if not _real_dir(Path(root) / name):
                dirs.remove(name)
                others.append((Path(root) / name).relative_to(old).as_posix())
        for name in names:
            full = Path(root) / name
            rel = full.relative_to(old).as_posix()
            if _regular(full) and _proven(old, full, rel, listed, parts, token):
                proven.append(rel)
            else:
                others.append(rel)
    return sorted(proven), sorted(others)


def _proven(old, full, rel, listed, parts, token) -> bool:
    try:
        if full.name == FINDER_FILE:
            # Finder's file proves itself only where Relate writes; no list (one written
            # before Finder files were left off it) proves it in a folder of the user's.
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            if folder != "" and folder not in RELATE_DIRS:
                return False
            return _head(full, len(_FINDER_MAGIC)) == _FINDER_MAGIC
        if rel in listed and _size_and_hash(full) == listed[rel]:
            return True
        if parts is not None and (rel == "manifest.json" or rel in parts):
            return True
        if rel in _LOCK_CONTENT:
            # Relate writes the lock file empty on a first open, its text later.
            return os.lstat(full).st_size <= 64 and full.read_bytes() in (b"", _LOCK_CONTENT[rel])
        if rel in _EMPTY_FILES:
            return os.lstat(full).st_size == 0
        if _WAL_FILE.match(rel):
            return _head(full, len(_WAL_MAGIC)) == _WAL_MAGIC
        if rel == ".cypherlite/schema/schema.cypher":
            return _schema_text(full)
        if rel == STORE_MARK:
            return has_mark(old)
        if rel == FILES_LIST:
            return _file_list(old) is not None
        if rel == SWAP_MARK:
            return _swap_mark_is(full, token)
    except OSError:
        return False
    return False


# The folders Relate makes in a store; only these, and folders emptied by deleting proven
# files, are ever removed from an old store folder.
RELATE_DIRS = frozenset({"nodes", "relationships", "wal", ".cypherlite", ".cypherlite/schema"})


def clear_set_aside(old: Path, token: str | None = None) -> list[str]:
    """After a swap: delete from the old store folder only the files `proven_files` proves
    faildex's or Relate's; then a folder only when it is one Relate makes (`RELATE_DIRS`)
    or held proven files, and only once empty; then the old folder itself. Any other folder,
    an empty one included, stays and is named. Returns what stayed, for the caller to name;
    the old folder then stays where it is."""
    old = Path(old)
    if not old.exists():
        return []
    proven, others = proven_files(old, token)
    for rel in proven:
        try:
            _unlink_owned(old / rel, fixed=_fixed(rel.rsplit("/", 1)[0] if "/" in rel else ""))
        except OSError:
            others.append(rel)
    held = {rel.rsplit("/", i)[0] for rel in proven for i in range(1, rel.count("/") + 1)}
    folders = []
    for root, dirs, _names in os.walk(old):
        dirs[:] = [d for d in dirs if _real_dir(Path(root) / d)]
        folders += [(Path(root) / d).relative_to(old).as_posix() for d in dirs]
    for rel in sorted(folders, key=lambda r: -r.count("/")):  # deepest first
        if rel in RELATE_DIRS or rel in held:
            try:
                _rmdir_owned(old / rel, fixed=_fixed(rel.rsplit("/", 1)[0] if "/" in rel else ""))
            except OSError:
                pass  # not empty: it holds what stays
        elif not any(o == rel or o.startswith(rel + "/") for o in others):
            others.append(rel)  # a folder of the user's, even an empty one, stays
    if not others:
        try:
            _rmdir_owned(old, fixed=False)
        except OSError:
            others = sorted(e.name for e in os.scandir(old)) if old.exists() else []
    return sorted(set(others))


def _fixed(rel: str) -> bool:
    """The old store folder itself or one Relate makes: the only folders whose permissions
    faildex changes to clear them (a copy of a read-only store keeps its permissions)."""
    return rel == "" or rel in RELATE_DIRS


def _writable_dir(folder: Path) -> None:
    os.chmod(folder, os.stat(folder).st_mode | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)


def _rmdir_owned(target: Path, fixed: bool) -> None:
    """Remove an emptied folder of a store; when its parent is a store folder that refuses
    it (a read-only store), make that parent writable first. Never any other folder."""
    try:
        target.rmdir()
    except PermissionError:
        if not fixed:
            raise
        _writable_dir(target.parent)
        target.rmdir()


def _unlink_owned(target: Path, fixed: bool = True) -> None:
    try:
        target.unlink()
    except PermissionError:
        if not fixed:
            raise
        # A copy of a read-only store: its folder (and on Windows the file) refuse it.
        _writable_dir(target.parent)
        os.chmod(target, os.stat(target).st_mode | stat.S_IWUSR)
        target.unlink()


def say_kept(old: Path, names: list[str]) -> None:
    """One line on stderr: the old store folder stayed, with what faildex could not prove."""
    import sys

    from faildex.i18n import t

    shown = ", ".join(names[:5]) + (f", +{len(names) - 5}" if len(names) > 5 else "")
    text = t("note.kept_old", path=old, names=shown)
    encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except LookupError:  # an encoding Python does not know: plain ASCII is safe
        encoding = "ascii"
    except UnicodeEncodeError:
        pass
    # A path or name the console cannot show keeps its place as '?', never the whole note.
    text = text.encode(encoding, errors="replace").decode(encoding)
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


class ForeignSwapMark(Exception):
    """The store holds a `.faildex-swap.json` faildex did not write (the path is the arg)."""


def refuse_foreign_swap_mark(path: Path) -> None:
    """Raise ForeignSwapMark when the store holds a `.faildex-swap.json` faildex did not
    write: a swap writes its own mark under that name, which would overwrite it."""
    mark = Path(path) / SWAP_MARK
    if os.path.lexists(mark) and _swap_mark_shape(mark) is None:
        raise ForeignSwapMark(mark)


def refuse_non_store(path: Path) -> None:
    """Raise NotAStore when `path` is a file, or a folder with files but no store of
    faildex's (`is_faildex_store`: a Relate manifest beside a user's files is not one):
    a swap would set those files aside and delete them. A missing or empty folder is fine."""
    path = Path(path)
    if not path.exists() or is_faildex_store(path):
        return
    if not path.is_dir() or any(path.iterdir()):
        mark = path / SWAP_MARK
        if (
            os.path.lexists(mark)
            and looks_like_store(path)
            and _manifest_parts(path) is not None
            and store_entries(path)[1] == [SWAP_MARK]
        ):
            # A store but for a `.faildex-swap.json` of the user's: name that file.
            raise ForeignSwapMark(mark)
        raise NotAStore(path)


def _has_store(path: Path) -> bool:
    return (path / "manifest.json").is_file()


def _valid_store(path: Path) -> bool:
    """A store whose manifest reads as a JSON object."""
    import json

    try:
        return isinstance(json.loads((path / "manifest.json").read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return False


def looks_like_store(path: Path) -> bool:
    """Whether `path` holds a Relate store: a `manifest.json` that reads as Relate's
    (an object with a whole `format_version` and lists `node_parts` and `rel_parts`)
    and, for parts it lists, the `nodes/` and `relationships/` folders (a store with
    nothing in it yet, as an ingest of no sessions leaves, has neither). A folder that
    only happens to be called `store` and to hold some other `manifest.json` (a web
    app's) is not one.
    """
    import json

    try:
        manifest = json.loads((Path(path) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(manifest, dict)
        and type(manifest.get("format_version")) is int
        and isinstance(manifest.get("node_parts"), list)
        and isinstance(manifest.get("rel_parts"), list)
        and (not manifest["node_parts"] or (Path(path) / "nodes").is_dir())
        and (not manifest["rel_parts"] or (Path(path) / "relationships").is_dir())
    )


def _mark(folder: Path, out: Path, token: str) -> None:
    import json
    import time

    mark = {"pid": os.getpid(), "store": str(out), "token": token, "time": time.time()}
    (folder / SWAP_MARK).write_text(json.dumps(mark), encoding="utf-8")


def _unmark(folder: Path) -> None:
    try:
        (folder / SWAP_MARK).unlink()
    except FileNotFoundError:
        pass


def _mark_of(folder: Path) -> dict | None:
    import json

    try:
        mark = json.loads((folder / SWAP_MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return mark if isinstance(mark, dict) else None


def _is_ours(folder: Path, out: Path, token: str) -> bool:
    """Whether `folder` is the work folder or set-aside store this writer made for `out`."""
    mark = _mark_of(folder)
    return (
        folder.is_dir()
        and mark is not None
        and mark.get("store") == str(out)
        and mark.get("token") == token
        and folder.name.endswith(f"-{token}")
    )


def _set_aside(out: Path) -> list[Path]:
    """Stores a swap set aside for `out` and never put back, newest first.

    The folder is listed and names compared as plain text (a store may be called
    `s[12]`, which a glob would read as a pattern), and each one must say inside that
    it was set aside from this very store.
    """
    prefix = f".{out.name}.old-"
    found = []
    for entry in os.scandir(out.parent):
        if not entry.name.startswith(prefix):
            continue
        folder = Path(entry.path)
        mark = _mark_of(folder)
        if (
            mark is not None
            and mark.get("store") == str(out)
            and folder.name == prefix + str(mark.get("token"))
            and _has_store(folder)
        ):
            found.append((mark.get("time", 0), folder))
    return [folder for _, folder in sorted(found, key=lambda pair: pair[0], reverse=True)]


class RecoveryFailed(Exception):
    """A store set aside by an interrupted swap could not be put back."""


def _recover(out: Path) -> None:
    """Put back a store that an interrupted swap set aside. Deletes no data.

    Runs under the write lock. When `out` holds no store, the newest store set aside
    from it takes its place again. An empty folder left in its place is removed first
    (Windows will not rename onto one), and only if it is truly empty. If the store
    cannot be put back, RecoveryFailed stops the writer: writing a new, empty store in
    its place would hide the history kept aside.
    """
    if _has_store(out):
        return
    aside = _set_aside(out)
    if not aside:
        return
    try:
        if out.is_dir() and not any(out.iterdir()):
            out.rmdir()
        aside[0].rename(out)
    except OSError as err:
        raise RecoveryFailed(aside[0]) from err
    _unmark(out)


def swapping(path: Path) -> Path | None:
    """The store set aside by a writer that is between the two renames of a swap of the
    store at `path`, or None when there is no such writer.

    Then its set-aside store `.<store>.old-<token>` and its new copy
    `.<store>.writing-<token>` both exist, each marked with this store's path and the
    same token, and the set-aside one still holds a readable `manifest.json`. (A writer
    killed right there leaves them so until the next ingest puts the store back.) Reads
    only; names are compared as text.
    """
    path = Path(path).resolve()
    try:
        names = {entry.name for entry in os.scandir(path.parent)}
    except OSError:
        return None
    old_prefix = f".{path.name}.old-"
    found = []
    for name in names:
        if not name.startswith(old_prefix):
            continue
        token = name[len(old_prefix) :]
        writing = f".{path.name}.writing-{token}"
        marks = [_mark_of(path.parent / folder) for folder in (name, writing)]
        if writing not in names or not all(
            mark is not None and mark.get("store") == str(path) and mark.get("token") == token
            for mark in marks
        ):
            continue
        try:
            (path.parent / name / "manifest.json").read_bytes()
        except OSError:
            continue  # nothing there to answer from: no evidence
        stamp = marks[0].get("time")
        found.append((stamp if isinstance(stamp, (int, float)) else 0, name))
    return path.parent / max(found)[1] if found else None


def _swap(work: Path, out: Path, old: Path, token: str) -> bool:
    import time

    if out.exists():
        _mark(out, out, token)  # from here on it is our set-aside store
        for attempt in range(SWAP_TRIES):
            try:
                out.rename(old)
                break
            except OSError:
                if attempt == SWAP_TRIES - 1:
                    _unmark(out)
                    return False
                time.sleep(SWAP_WAIT)
    # The copy keeps its mark through the rename, so that between the two renames both
    # marked folders show a swap is under way (`swapping`).
    try:
        work.rename(out)
    except OSError:
        if old.exists() and not out.exists():
            old.rename(out)  # put the old store back
            _unmark(out)
        return False
    _unmark(out)  # it is the store now
    # The new store is in place: only now, and only our own set-aside store, is deleted.
    if old.exists() and _valid_store(out) and _is_ours(old, out, token):
        kept = clear_set_aside(old, token)  # only files proven faildex's or Relate's go
        if kept:
            say_kept(old, kept)
    return True


def _shipped_store() -> Path | None:
    """The public store that came with this copy of faildex, wherever it is installed.

    A wheel carries it as package data (`faildex/_store`); a checkout or an editable
    install finds the repository's `store/` next to `src/`.
    """
    for candidate in (_HERE / "_store", _HERE.parents[1] / "store"):
        if (candidate / "manifest.json").is_file():
            return candidate
    return None


def _public_cache(shipped: Path) -> Path:
    """Where `public_store` keeps its copy of the shipped store."""
    return _public_caches(shipped)[0]


def _cache_roots() -> list[Path]:
    """The folders a copy of the public store may live in, in the order tried: the user's
    cache folder, then a folder of this user's own in the temporary folder, for when the
    cache folder cannot be written (a read-only home, a sandbox)."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    spare = "faildex" if uid is None else f"faildex-{uid}"
    return [
        Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser() / "faildex",
        Path(tempfile.gettempdir()) / spare,
    ]


def _own_folder(root: Path) -> bool:
    """Whether `root` (in a temporary folder other users can write) is this user's alone:
    a copy someone else put there is never read."""
    if not hasattr(os, "getuid"):
        return True
    try:
        info = root.lstat()
    except OSError:
        return False
    return root.is_dir() and info.st_uid == os.getuid() and not info.st_mode & 0o022


def _public_caches(shipped: Path) -> list[Path]:
    digest = hashlib.sha256((shipped / "manifest.json").read_bytes()).hexdigest()[:12]
    return [root / f"store-{digest}" for root in _cache_roots()]


class CacheUnwritable(OSError):
    """No folder could take the copy of the public store."""


def is_public(path: Path) -> bool:
    """Whether `path` is the shipped public store or the cache copy of it."""
    shipped = _shipped_store()
    if shipped is None:
        return False
    path = Path(path).resolve()
    return path in (shipped.resolve(), *(cache.resolve() for cache in _public_caches(shipped)))


def public_store() -> Path:
    """A ready-to-open copy of the public demo store.

    The shipped files are copied once into a cache folder named after their
    manifest, so opening never writes inside the installed package. When the cache
    folder cannot be written, the copy goes into a folder of this user's own in the
    temporary folder; when neither can, `CacheUnwritable` says why, for one line.
    """
    shipped = _shipped_store()
    if shipped is None:
        from faildex.i18n import t

        raise FileNotFoundError(t("err.no_public_store"))
    caches = _public_caches(shipped)
    first, spare = caches[0], caches[1]
    if (first / "manifest.json").is_file():
        return first
    problems = []
    try:
        return _copy_public(shipped, first)
    except OSError as err:
        problems.append(f"{first.parent}: {err.strerror or err}")
    # The cache folder cannot be written: a folder of this user's own in the temporary
    # folder, made only now, and read only when nobody else could have put it there.
    try:
        spare.parent.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        pass
    if not _own_folder(spare.parent):
        problems.append(f"{spare.parent}: not a folder of this user's own")
    elif (spare / "manifest.json").is_file():
        return spare
    else:
        try:
            return _copy_public(shipped, spare)
        except OSError as err:
            problems.append(f"{spare.parent}: {err.strerror or err}")
    from faildex.i18n import t

    raise CacheUnwritable(t("err.cache_unwritable", problems="; ".join(problems)))


def _copy_public(shipped: Path, cache: Path) -> Path:
    """Copy the shipped store into `cache`, unless another process got there first."""
    if not (cache / "manifest.json").is_file():
        # A private temporary folder per process, so two first runs cannot trip each other.
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=cache.name + ".tmp-", dir=cache.parent))
        try:
            for part in STORE_PARTS:
                src = shipped / part
                if src.is_dir():
                    shutil.copytree(src, tmp / part)
                elif src.is_file():
                    shutil.copy2(src, tmp / part)
            try:
                tmp.rename(cache)
            except OSError:
                # Another process finished first (keep its copy), or an old partial folder
                # without a manifest is in the way (replace it once).
                if not (cache / "manifest.json").is_file():
                    shutil.rmtree(cache, ignore_errors=True)
                    tmp.rename(cache)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return cache


def default_store() -> Path:
    """Where commands look when no store is named.

    `FAILDEX_STORE` if set; otherwise the store of the current directory (the
    committed public one, inside this repository); otherwise the private store
    in the home directory that `faildex ingest` writes, once it exists;
    otherwise the public demo store that ships with faildex.
    """
    named = os.environ.get("FAILDEX_STORE")
    if named:
        return Path(named).expanduser()
    local = Path("store")
    if (local / "manifest.json").is_file():
        return local
    private = PRIVATE_STORE.expanduser()
    if (private / "manifest.json").is_file():
        return private
    try:
        return public_store()
    except FileNotFoundError:
        return private


def hook_store() -> Path:
    """`default_store` for the hook, which must neither write nor fail.

    The same order, with two differences. `./store` and the private store count as
    there while an ingest is between the two renames of a swap (`swapping`), when the
    manifest is gone for an instant; a store that was deleted does not count, index or
    not. And
    the public store is never copied into the cache here: the cache copy if one exists,
    else the shipped store itself, which the hook reads through an index if one exists
    (and otherwise as `hook._open_source` says). Paths are resolved, so a symlinked store and its index agree.
    """
    named = os.environ.get("FAILDEX_STORE")
    if named:
        return Path(named).expanduser()
    private = PRIVATE_STORE.expanduser().resolve()
    local = Path("store")
    if (local / "manifest.json").is_file() or swapping(local):
        # Run from inside ~/.faildex, ./store is the private store: name it so.
        return private if local.resolve() == private else local
    if (private / "manifest.json").is_file() or swapping(private):
        return private
    shipped = _shipped_store()
    if shipped is None:
        return private
    cache = _public_cache(shipped)
    return cache if (cache / "manifest.json").is_file() else shipped
