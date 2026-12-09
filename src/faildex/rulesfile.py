"""Adding rules to a rules file without losing anyone's lines.

Every faildex write of a rules file goes through `append`, which does all of it on the
file's real path (symlinks resolved), so a link and the file it points at are one file:

1. hold the lock `.<file>.lock` next to it (`locks.held`), so faildex writers take turns;
2. read the file and note its SHA-256 (none when there is no file);
3. ask the caller which lines to add, given the text just read, so that what counts as
   "already there" is decided on the latest text, inside the lock;
4. write the old text plus the new lines (a header first for a new file) to a temporary
   file in the same folder, and flush it to disk;
5. read the file again: if its SHA-256 is not the one noted, someone changed it
   meanwhile (an editor, say), and nothing is written (`Changed`);
6. move the temporary file over the file (`os.replace`, retried on Windows).

faildex writers never lose each other's lines. An editor that saves between steps 5 and
6, a moment, is the only change this cannot see.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

from faildex.index import _replace
from faildex.locks import held

HEADER = "# Rules learned from recurring failures (faildex)\n\n"


class Changed(Exception):
    """The rules file changed after faildex read it; nothing was written."""


class ReadOnly(PermissionError):
    """The user took write permission off the rules file; nothing was written. Swapping a
    new file in would get past that, since it needs only the folder to be writable."""


def lock_path(target: Path) -> Path:
    """The lock of a rules file: the hidden file `.<file>.lock` next to its real path.

    In the same folder, so it is the same file however a case-insensitive file system
    spells the name, and it goes wherever the rules file is. Hidden, because the default
    rules file is in the home folder. Empty, and left there: it is an operating system
    lock (`locks.held`), and deleting it would let a second writer lock a new file while
    the first still holds the old one."""
    target = Path(target).resolve()
    return target.parent / f".{target.name}.lock"


def _read(target: Path) -> bytes | None:
    try:
        return target.read_bytes()
    except FileNotFoundError:
        return None


def _digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def stage(target: Path, data: bytes) -> str:
    """The new contents in a temporary file beside the target, on disk, with the target's
    permissions (a file that does not exist yet gets `0o666 & ~umask`, as any program
    would make it): moved over the target, it changes the contents and nothing else."""
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except FileNotFoundError:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(tmp, mode)
    except BaseException:
        _unlink(tmp)
        raise
    return tmp


def write(path: Path, data: bytes) -> None:
    """Put `data` in a file through a temporary file beside it (`stage`), keeping the
    file's permissions (a new file: `0o666 & ~umask`), its folder made when missing.
    A reader sees the old file or the new one; on failure no temporary file is left."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = stage(path, data)
    try:
        _replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


def _unlink(tmp: str) -> None:
    try:
        os.unlink(tmp)
    except OSError:
        pass


def append(
    path: str | Path, entries_for: Callable[[str], list[str]], header: str = HEADER
) -> list[str]:
    """Add the entries `entries_for(text)` names for the file's current text; return them.
    A new file starts with `header`.

    Raises `Changed` when the file changed between the read and the swap (nothing is
    written then), and OSError when it cannot be read or written; on any failure the
    file is as it was and no temporary file is left.
    """
    target = Path(path).resolve()
    if not target.parent.is_dir():
        # No folder, so no file: make the folder (the lock lives there) only when there
        # is something to write, then decide again under the lock as always.
        if not entries_for(""):
            return []
        target.parent.mkdir(parents=True, exist_ok=True)
    with held(lock_path(target)):
        if target.is_file() and not os.access(target, os.W_OK):
            raise ReadOnly(target)
        before = _read(target)
        text = before.decode("utf-8") if before else ""
        entries = entries_for(text)
        if not entries:
            return []
        # New lines end the way the file's lines do: CRLF if it has any, else LF.
        newline = "\r\n" if "\r\n" in text else "\n"
        if not text:
            head = header
        elif not text.endswith("\n"):
            head = text + newline
        else:
            head = text
        added = "".join(entries).replace("\r\n", "\n").replace("\n", newline)
        tmp = stage(target, (head + added).encode("utf-8"))
        try:
            if _digest(_read(target)) != _digest(before):
                raise Changed(target)
            _replace(tmp, target)
        except BaseException:
            _unlink(tmp)
            raise
    return entries


def rewrite(path: str | Path, change: Callable[[str], str]) -> bool:
    """Put `change(text)` in the file in place of its text, as `append` writes (lock,
    SHA-256 check, temporary file); whether anything changed. `faildex rules --slim` is
    its one user: the one time faildex takes lines out of a rules file.

    Raises `Changed` when the file changed between the read and the swap, `ReadOnly`
    when its write permission was taken off; the file is then as it was."""
    target = Path(path).resolve()
    with held(lock_path(target)):
        if target.is_file() and not os.access(target, os.W_OK):
            raise ReadOnly(target)
        before = _read(target)
        text = before.decode("utf-8") if before else ""
        after = change(text)
        if after == text:
            return False
        tmp = stage(target, after.encode("utf-8"))
        try:
            if _digest(_read(target)) != _digest(before):
                raise Changed(target)
            _replace(tmp, target)
        except BaseException:
            _unlink(tmp)
            raise
    return True
