"""Seeded logins are in the author's HOME only while a run is in progress.

A caller seeds a capture root once and resumes it without naming the files
again, so the host remembers ``(source, destination)`` for each capture root,
in the private runtime folder that no jail can see. Every run removes the
seeded files; a resumed run copies them in again.

The author owned that HOME, so every step below it refuses symlinks.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

from zai_core._agy import TOKEN_NAME

# A record outlives its capture root; callers keep sessions for days, not weeks.
_RECORD_AGE_S = 30 * 24 * 3600

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextlib.contextmanager
def _parent_of(home: Path, destination: str, *, create: bool) -> Iterator[int]:
    """A descriptor of the folder holding `destination` below `home`."""
    descriptor = os.open(home, _DIRECTORY)
    try:
        for part in Path(destination).parts[:-1]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=descriptor)
            child = os.open(part, _DIRECTORY, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def copy(source: Path, home: Path, destination: str) -> None:
    """Copy a regular host file to a fresh 0600 file below `home`."""
    reader = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(reader, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"seed file source is not a regular file: {source}")
        data = handle.read()
    name = Path(destination).name
    with _parent_of(home, destination, create=True) as parent:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=parent)
        writer = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent,
        )
        with os.fdopen(writer, "wb") as target:
            target.write(data)


def remove(home: Path, destinations: Sequence[str]) -> None:
    """Delete seeded files, and the copies agy makes of its login."""
    for destination in destinations:
        name = Path(destination).name
        # A folder the author replaced or removed holds nothing to delete here.
        with contextlib.suppress(OSError):
            with _parent_of(home, destination, create=False) as parent:
                names = [name]
                if name.startswith(TOKEN_NAME):
                    names = [n for n in os.listdir(parent) if n.startswith(TOKEN_NAME)]
                for found in names:
                    with contextlib.suppress(OSError):
                        os.unlink(found, dir_fd=parent)


def _manifest(runtime_parent: Path, root: Path) -> Path:
    # By inode: a caller may rename the capture root before it resumes it.
    info = root.stat()
    return runtime_parent / "seeds" / f"{info.st_dev}-{info.st_ino}.json"


def record(runtime_parent: Path, root: Path, seeds: Sequence[tuple[str, str]]) -> None:
    """Remember what was seeded into `root`; forget an earlier folder's record."""
    path = _manifest(runtime_parent, root)
    path.unlink(missing_ok=True)
    if not seeds:
        return
    path.parent.mkdir(mode=0o700, exist_ok=True)
    for old in path.parent.iterdir():
        with contextlib.suppress(OSError):
            if time.time() - old.lstat().st_mtime > _RECORD_AGE_S:
                old.unlink()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(seeds, handle)


def recorded(runtime_parent: Path, root: Path) -> list[tuple[str, str]]:
    """The ``(source, destination)`` pairs seeded into `root`."""
    try:
        text = _manifest(runtime_parent, root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [(source, destination) for source, destination in json.loads(text)]
