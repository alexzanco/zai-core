"""Run a command as a producer: a model CLI, a coding agent or a script.

Experimental: may change in a minor release.

The command runs without a jail, with your rights and environment. An agent
with a shell can edit the store, the checks or the destination: keep those
outside the folder it works in. Even then this protects against mistakes, not
against a hostile agent.
"""

from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO

from zai_core.errors import IoError, ResourceLimitError, ValidationError

_PLACEHOLDER = "{prompt}"
_POLL_S = 0.05
_ERROR_TAIL = 2_000


def command(
    argv: Sequence[str | os.PathLike[str]],
    *,
    output: str | os.PathLike[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float = 600.0,
    max_bytes: int = 10 * 1024 * 1024,
) -> Callable[[str | bytes], bytes]:
    """Return `ask(prompt)`, which runs `argv` once and returns what it made.

    The prompt goes to stdin, or replaces `{prompt}` in an argument. No shell is
    used. The answer is stdout, or the file `output` (relative to `cwd`), which
    is removed before the run so that an old one is never read. A non-zero exit,
    a timeout or more than `max_bytes` of output raises.
    """
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValidationError(
            "invalid-command", "argv must be a non-empty list of arguments."
        )
    arguments = [os.fspath(argument) for argument in argv]
    if not timeout > 0 or max_bytes < 1:
        raise ValidationError(
            "invalid-command-limits", "timeout and max_bytes must be positive."
        )

    def ask(prompt: str | bytes) -> bytes:
        data = prompt.encode("utf-8") if isinstance(prompt, str) else prompt
        line, stdin = arguments, data
        if any(_PLACEHOLDER in argument for argument in arguments):
            text = data.decode("utf-8")
            line = [argument.replace(_PLACEHOLDER, text) for argument in arguments]
            stdin = b""
        folder = Path(cwd or os.getcwd())
        target = None
        if output is not None:
            target = folder / output
            _inside(target, folder, output)
            target.unlink(missing_ok=True)
        answer = _execute(line, stdin, folder, timeout, max_bytes)
        if target is None:
            return answer
        _inside(target, folder, output)
        return _read_output(target, max_bytes)

    return ask


def _inside(target: Path, folder: Path, output: str | os.PathLike[str]) -> None:
    """A relative output must stay in `cwd`, also through symlinked folders.

    Otherwise the agent could make this process delete or read a file elsewhere.
    """
    if os.path.isabs(output):
        return
    parent = Path(os.path.realpath(target.parent))
    if not parent.is_relative_to(os.path.realpath(folder)):
        raise IoError("producer-output-outside", f"{output} leads out of {folder}.")


def _execute(
    line: list[str], stdin: bytes, folder: Path, timeout: float, max_bytes: int
) -> bytes:
    # Files, not pipes: a background child that keeps a pipe open cannot hang us.
    with (
        tempfile.TemporaryFile() as source,
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
    ):
        source.write(stdin)
        source.seek(0)
        try:
            process = subprocess.Popen(
                line,
                stdin=source,
                stdout=out,
                stderr=err,
                cwd=folder,
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            raise IoError("producer-not-started", f"{line[0]}: {exc}") from exc
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    process.wait(_POLL_S)
                    done = True
                except subprocess.TimeoutExpired:
                    done = False
                if _size(out) > max_bytes or _size(err) > max_bytes:
                    raise ResourceLimitError(
                        "producer-output-limit",
                        f"{line[0]} wrote more than {max_bytes} bytes.",
                    )
                if done:
                    break
                if time.monotonic() >= deadline:
                    raise IoError(
                        "producer-timeout",
                        f"{line[0]} did not finish within {timeout:g} seconds.",
                    )
        finally:
            # The whole group: nothing may still be writing the answer.
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        if process.returncode != 0:
            err.seek(max(0, _size(err) - _ERROR_TAIL))
            tail = err.read().decode("utf-8", "replace").strip()
            raise IoError(
                "producer-failed",
                f"{line[0]} exited {process.returncode}: {tail}",
            )
        out.seek(0)
        return out.read()


def _size(handle: IO[bytes]) -> int:
    return os.fstat(handle.fileno()).st_size


def _read_output(target: Path, max_bytes: int) -> bytes:
    """One read of a regular file, never through a symlink."""
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("not a regular file")
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise IoError(
            "producer-output-unreadable", f"Cannot read {target}: {exc}"
        ) from exc
    if len(data) > max_bytes:
        raise ResourceLimitError(
            "producer-output-limit", f"{target} is larger than {max_bytes} bytes."
        )
    return data


__all__ = ["command"]
