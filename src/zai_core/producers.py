"""Run a command as a producer: a model CLI, a coding agent or a script.

Experimental: may change in a minor release.

Without `jail=` the command runs with your rights and environment. An agent
with a shell can edit the store, the checks or the destination: keep those
outside the folder it works in. Even then this protects against mistakes, not
against a hostile agent. With `jail=Jail()` it runs in the bubblewrap jail of
`zai_core.sandbox` (Linux only).
"""

from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING

from zai_core.errors import IoError, ResourceLimitError, ValidationError

if TYPE_CHECKING:
    from zai_core.sandbox._producer import JailedCommand
    from zai_core.sandbox.relay import CredentialSpec

_PLACEHOLDER = "{prompt}"
_POLL_S = 0.05
_ERROR_TAIL = 2_000


@dataclass(frozen=True)
class Jail:
    """What a jailed command may see and reach. The default is nothing.

    `inputs` are files, copied to `/workspace/inputs/<file name>`, read-only.
    `hosts` are the names it may reach through `HTTPS_PROXY`, port 443 only
    (`api.example.com`, `*.example.com`). `credential` stays on the host: the
    command talks to the relay, which adds it. `env` is added to an otherwise
    empty environment and must not hold a secret.
    """

    inputs: Sequence[str | os.PathLike[str]] = ()
    hosts: Sequence[str] = ()
    credential: CredentialSpec | None = None
    env: Mapping[str, str] = field(default_factory=dict)


def command(
    argv: Sequence[str | os.PathLike[str]],
    *,
    output: str | os.PathLike[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float = 600.0,
    max_bytes: int = 10 * 1024 * 1024,
    jail: Jail | None = None,
) -> Callable[[str | bytes], bytes]:
    """Return `ask(prompt)`, which runs `argv` once and returns what it made.

    The prompt goes to stdin, or replaces `{prompt}` in an argument. No shell is
    used. The answer is stdout, or the file `output` (relative to `cwd`), which
    is removed before the run so that an old one is never read. A non-zero exit,
    a timeout or more than `max_bytes` of output raises.

    With `jail`, each run starts in a new empty folder, the only one it can
    write, and `output` is a name in it; `cwd` is refused. A jail that cannot
    start raises `IoError` `jail-not-started`. The command never runs outside.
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
    jailed = None
    if jail is not None:
        if not isinstance(jail, Jail):
            raise ValidationError("invalid-jail", "jail must be a Jail or None.")
        if cwd is not None:
            raise ValidationError(
                "invalid-jail",
                "A jailed command gets its own empty folder: drop cwd and name "
                "the files it reads in Jail(inputs=).",
            )
        # The sandbox is loaded only here.
        from zai_core.sandbox._producer import JailedCommand

        jailed = JailedCommand(jail, output, timeout)

    def ask(prompt: str | bytes) -> bytes:
        data = prompt.encode("utf-8") if isinstance(prompt, str) else prompt
        line, stdin = arguments, data
        if any(_PLACEHOLDER in argument for argument in arguments):
            text = data.decode("utf-8")
            line = [argument.replace(_PLACEHOLDER, text) for argument in arguments]
            stdin = b""
        if jailed is not None:
            return _ask_jailed(jailed, line, stdin, data, output, timeout, max_bytes)
        folder = Path(cwd or os.getcwd())
        target = None
        if output is not None:
            target = folder / output
            _inside(target, folder, output)
            target.unlink(missing_ok=True)
        code, answer, tail = _execute(line, stdin, folder, timeout, max_bytes)
        if code != 0:
            raise _failed(line[0], code, tail)
        if target is None:
            return answer
        _inside(target, folder, output)
        return _read_output(target, max_bytes)

    return ask


def _ask_jailed(
    jailed: JailedCommand,
    line: list[str],
    stdin: bytes,
    prompt: bytes,
    output: str | os.PathLike[str] | None,
    timeout: float,
    max_bytes: int,
) -> bytes:
    with jailed.started(line, prompt) as run:
        code, answer, tail = _execute(
            run.argv, stdin, Path("/"), timeout, max_bytes, run.env, line[0]
        )
        if code == 0:
            if output is None:
                return answer
            target = run.folder / output
            _inside(target, run.folder, output)
            return _read_output(target, max_bytes)
        refused = run.refused()
    # bwrap and pasta report their own failures as an exit code too.
    jailed.require_start(prompt)
    if refused:
        tail = f"{tail}\nrefused hosts: {', '.join(refused)}"
    raise _failed(line[0], code, tail)


def _failed(program: str, code: int, tail: str) -> IoError:
    return IoError("producer-failed", f"{program} exited {code}: {tail}")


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
    line: list[str],
    stdin: bytes,
    folder: Path,
    timeout: float,
    max_bytes: int,
    env: dict[str, str] | None = None,
    jailed_program: str | None = None,
) -> tuple[int, bytes, str]:
    """Run `line` once: its exit code, stdout and the end of stderr.

    `jailed_program` names the program inside, when `line` is the jail's.
    """
    program = jailed_program or line[0]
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
                env=env,
                # A jail stays in the caller's group, as `JailRunner.run` keeps
                # it: it is ended process by process.
                start_new_session=jailed_program is None,
            )
        except (OSError, ValueError) as exc:
            code = "producer" if jailed_program is None else "jail"
            raise IoError(f"{code}-not-started", f"{program}: {exc}") from exc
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
                        f"{program} wrote more than {max_bytes} bytes.",
                    )
                if done:
                    break
                if time.monotonic() >= deadline:
                    raise IoError(
                        "producer-timeout",
                        f"{program} did not finish within {timeout:g} seconds.",
                    )
        finally:
            # Everything it started: nothing may still be writing the answer.
            if jailed_program is None:
                with contextlib.suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                from zai_core.sandbox.jail import _stop_process

                _stop_process(process)
            process.wait()
        err.seek(max(0, _size(err) - _ERROR_TAIL))
        tail = err.read().decode("utf-8", "replace").strip()
        out.seek(0)
        return process.returncode, out.read(), tail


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


__all__ = ["Jail", "command"]
