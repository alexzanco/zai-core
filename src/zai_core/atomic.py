"""Atomic file-write helpers."""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from pathlib import Path


def keep_mode(fd: int, path: Path) -> None:
    """Give the open file `fd` the permission bits of the file at `path`.

    Only a regular file has bits worth keeping: a symlink's are ignored.
    """
    mode = os.lstat(path).st_mode
    if stat.S_ISREG(mode):
        os.fchmod(fd, stat.S_IMODE(mode))


def write_text_atomic(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write text atomically, creating parent directories when needed.

    A replaced file keeps its permission bits; a new file gets mode 0600.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding=encoding) as tmp_file:
            with contextlib.suppress(FileNotFoundError):
                keep_mode(tmp_file.fileno(), path)
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def write_bytes_atomic(path: Path, content: bytes) -> None:
    """Write bytes atomically, creating parent directories when needed.

    A replaced file keeps its permission bits; a new file gets mode 0600.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as tmp_file:
            with contextlib.suppress(FileNotFoundError):
                keep_mode(tmp_file.fileno(), path)
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


__all__ = [
    "write_bytes_atomic",
    "write_text_atomic",
]
