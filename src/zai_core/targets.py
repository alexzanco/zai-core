"""Where a passed draft is saved: a file, the store's database or a callback.

Experimental: may change in a minor release.

What each target guarantees:

- `SqliteTarget`: the write and its receipt are one transaction: exactly once.
- `FileTarget`: atomic replace, and a rerun recognises an interrupted save:
  effectively once.
- `CallbackTarget`: called at least once. The callback must be idempotent on
  the hash and do its own compare-and-swap.

A target is only ever used by `zai_core.light`, inside the guarded commit.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

from zai_core.atomic import keep_mode
from zai_core.errors import IoError, ValidationError
from zai_core.state import RestrictedWriter
from zai_core.state._ledger import read_artifact_bytes

ABSENT = "absent"
# `os.link` on a file system without hard links (FAT, some FUSE and SMB mounts).
_NO_HARD_LINKS = {
    errno.EPERM,
    errno.EACCES,
    errno.ENOSYS,
    errno.EOPNOTSUPP,
    errno.EMLINK,
}


class Conflict(Exception):
    """The destination is no longer what it was when the job first saw it."""


class Target:
    """The interface `zai_core.light` uses. Not an extension point."""

    identity: str
    shown: str

    def prepare(self, store: Path) -> tuple[str, str]:
        """The destination's state and folder now, before anything is paid."""
        return "", ""

    def changed(self, before: str, parent: str, digest: str | None) -> str | None:
        """Why saving `digest` would be a conflict, or None."""
        return None

    def lost(self, digest: str) -> str | None:
        """Why the destination no longer holds a saved `digest`, or None."""
        return None

    def write(
        self,
        writer: RestrictedWriter,
        data: bytes,
        digest: str,
        before: str,
        parent: str,
    ) -> None:
        raise NotImplementedError


def _name(function: Callable[..., object], identity: str | None) -> str:
    """What tells one destination from another in the store."""
    name = identity or getattr(function, "__qualname__", None)
    if not isinstance(name, str) or (not identity and "<lambda>" in name):
        raise ValidationError(
            "invalid-target",
            "Give identity=, a name for this destination: a lambda, a partial or "
            "an object with __call__ has none, so two of them look the same.",
        )
    return name


class FileTarget(Target):
    """Save to a file, never over content the job has not seen.

    The destination's state is recorded before the producer runs. The save
    replaces the file only if it is still in that state. The lock binds writers
    that use this library: an editor that writes between the comparison and the
    rename can still be overwritten.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        if not self.path.name:
            raise ValidationError("invalid-target", "save_to must name a file.")
        self.identity = f"file:{os.path.abspath(self.path)}"
        self.shown = str(path)

    def prepare(self, store: Path) -> tuple[str, str]:
        own = os.path.realpath(store)
        target = os.path.realpath(self.path)
        if target in {own, f"{own}-journal", f"{own}-wal", f"{own}-shm"} or (
            target.startswith(f"{own}.locks{os.sep}")
        ):
            raise ValidationError("invalid-target", "save_to must not be the store.")
        return self._state(), os.path.realpath(self.path.parent)

    def _state(self) -> str:
        """`absent` or the file's hash. Refuses symlinks and other non-files."""
        try:
            mode = os.lstat(self.path).st_mode
            if stat.S_ISREG(mode):
                return (
                    "sha256:"
                    + hashlib.sha256(read_artifact_bytes(self.path)).hexdigest()
                )
        except FileNotFoundError:
            return ABSENT
        except OSError as exc:
            raise IoError(
                "target-unreadable", f"Cannot read {self.path}: {exc}"
            ) from exc
        raise IoError(
            "target-not-a-file",
            f"{self.path} is a symlink or not a regular file; it is not replaced.",
        )

    def changed(self, before: str, parent: str, digest: str | None) -> str | None:
        if os.path.realpath(self.path.parent) != parent:
            return f"the folder of {self.shown} now leads somewhere else"
        current = self._state()
        if current in (before, digest):
            return None
        return f"{self.shown} was changed, created or removed since the job started"

    def lost(self, digest: str) -> str | None:
        if self._state() == digest:
            return None
        return (
            f"{self.shown} was saved once and has since been changed or removed; "
            "it is not written again (use a new key)"
        )

    def write(
        self,
        writer: RestrictedWriter,
        data: bytes,
        digest: str,
        before: str,
        parent: str,
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _locked_folder(self.path.parent) as folder:
            # Not the name itself, which may already be as long as allowed.
            name = hashlib.sha256(os.fsencode(self.path.name)).hexdigest()[:16]
            prefix = f".{name}.zai-tmp-"
            self._remove_leftovers(prefix)
            problem = self.changed(before, parent, digest)
            if problem:
                raise Conflict(problem)
            if self._state() == digest:
                # An earlier save got this far. Make sure it is on disk.
                _sync_file(self.path)
                _sync(folder)
                return
            temporary = self.path.parent / f"{prefix}{secrets.token_hex(8)}"
            try:
                self._write_temporary(temporary, data, replacing=before != ABSENT)
                if before == ABSENT:
                    self._create(temporary)
                else:
                    os.replace(temporary, self.path)
                _sync(folder)
            finally:
                temporary.unlink(missing_ok=True)

    def _write_temporary(self, temporary: Path, data: bytes, replacing: bool) -> None:
        # A new file gets the mode the umask gives; a replaced file keeps its own.
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600 if replacing else 0o666,
        )
        with os.fdopen(fd, "wb") as handle:
            if replacing:
                keep_mode(fd, self.path)
            handle.write(data)
            handle.flush()
            os.fsync(fd)

    def _create(self, temporary: Path) -> None:
        """Move `temporary` to a destination that must not exist."""
        try:
            os.link(temporary, self.path)
        except FileExistsError:
            raise Conflict(f"{self.shown} was created meanwhile") from None
        except OSError as exc:
            if exc.errno not in _NO_HARD_LINKS:
                raise
            # No hard links here. A rename is still atomic, so a partial file
            # never appears; only a writer that ignores the lock and creates the
            # file right now would be overwritten, as in the replace case.
            if os.path.lexists(self.path):
                raise Conflict(f"{self.shown} was created meanwhile") from None
            os.replace(temporary, self.path)

    def _remove_leftovers(self, prefix: str) -> None:
        """Temporary files of a killed save. The folder lock makes them ours."""
        pattern = re.compile(re.escape(prefix) + r"[0-9a-f]{16}")
        for entry in os.scandir(self.path.parent):
            if pattern.fullmatch(entry.name):
                Path(entry.path).unlink(missing_ok=True)


@contextlib.contextmanager
def _locked_folder(folder: Path) -> Iterator[int]:
    """One saver per folder. The kernel drops the lock when its owner dies."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _sync(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as exc:
        # Some file systems cannot sync a folder at all.
        if exc.errno not in (errno.EINVAL, errno.EOPNOTSUPP):
            raise


def _sync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        _sync(fd)
    finally:
        os.close(fd)


class SqliteTarget(Target):
    """Write rows into the store's own database, in the commit transaction.

    `write(writer, data)` gets a `RestrictedWriter`. `db` must be the store.
    """

    def __init__(
        self,
        db: str | os.PathLike[str],
        write: Callable[[RestrictedWriter, bytes], object],
        *,
        identity: str | None = None,
    ) -> None:
        self.db = Path(db)
        self._write = write
        self.identity = f"sqlite:{_name(write, identity)}"
        self.shown = f"into {db}"

    def prepare(self, store: Path) -> tuple[str, str]:
        if os.path.realpath(self.db) != os.path.realpath(store):
            raise ValidationError(
                "invalid-target",
                "SqliteTarget writes to the store's database only; for another "
                "database use CallbackTarget.",
            )
        return "", ""

    def write(
        self,
        writer: RestrictedWriter,
        data: bytes,
        digest: str,
        before: str,
        parent: str,
    ) -> None:
        self._write(writer, data)


class CallbackTarget(Target):
    """Hand the passed bytes to `write(data, sha256)`, at least once.

    The store is locked for writing while the callback runs.
    """

    def __init__(
        self,
        write: Callable[[bytes, str], object],
        *,
        identity: str | None = None,
    ) -> None:
        self._write = write
        name = _name(write, identity)
        self.identity = f"callback:{name}"
        self.shown = f"through {name}"

    def write(
        self,
        writer: RestrictedWriter,
        data: bytes,
        digest: str,
        before: str,
        parent: str,
    ) -> None:
        self._write(data, digest)


__all__ = ["CallbackTarget", "FileTarget", "SqliteTarget"]
