"""The jail behind `zai_core.producers.command(jail=)`.

It builds an `AgentExecutionPolicy` with no broker and starts it through
`JailRunner`, so every check and mount is the one an author's jail has. The one
writable host folder is new and empty for each run: the store and the save
destination cannot be inside it.
"""

from __future__ import annotations

import contextlib
import math
import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from zai_core.errors import IoError, ValidationError
from zai_core.producers import Jail, _execute
from zai_core.sandbox import relay
from zai_core.sandbox.host_proxy import HostProxy, parse_allowed_hosts, proxy_env
from zai_core.sandbox.jail import (
    _REAL_CREDENTIAL_ENV,
    AgentExecutionPolicy,
    JailRunner,
    _reaper_prefix,
    _staging_folder,
)

# The policy wants at least one staged input; the prompt is one the caller has.
_PROMPT = ".prompt"
_SECRET_ENV = _REAL_CREDENTIAL_ENV | {"ANTHROPIC_AUTH_TOKEN"}
_WRITABLE = "/workspace/output"
_PROBE_S = 30.0


@dataclass(frozen=True)
class Started:
    """What to start for one run, and where the run can leave its file."""

    argv: list[str]
    env: dict[str, str]
    folder: Path
    refused: Callable[[], list[str]]


class JailedCommand:
    def __init__(
        self, jail: Jail, output: str | os.PathLike[str] | None, timeout: float
    ) -> None:
        if output is not None:
            name = Path(output)
            if not name.parts or name.is_absolute() or ".." in name.parts:
                raise _invalid(
                    "output must be a file name in the jail's writable folder."
                )
        if isinstance(jail.inputs, (str, bytes, os.PathLike)):
            raise _invalid("Jail(inputs=) is a list of files.")
        self.inputs = tuple(Path(path) for path in jail.inputs)
        try:
            self.hosts = parse_allowed_hosts(jail.hosts)
        except ValueError as exc:
            raise _invalid(str(exc)) from exc
        credential = jail.credential
        if credential is not None and not isinstance(credential, relay.CredentialSpec):
            raise _invalid("Jail(credential=) is a zai_core.sandbox.CredentialSpec.")
        self.credential = credential
        env = dict(jail.env)
        for key, value in env.items():
            if not isinstance(key, str) or not key or "=" in key or "\0" in key:
                raise _invalid(f"invalid environment name: {key!r}")
            if not isinstance(value, str) or "\0" in value:
                raise _invalid(f"the value of {key} must be text")
        if secret := sorted(set(env) & _SECRET_ENV):
            raise _invalid(
                f"{', '.join(secret)} would put a real credential into the jail; "
                "use Jail(credential=)."
            )
        self.env = env
        self.wall_time = max(1, math.ceil(min(timeout, 10**9)))

    @contextlib.contextmanager
    def started(self, line: list[str], prompt: bytes) -> Iterator[Started]:
        """Set the jail up for one run of `line`; take it down afterwards."""
        program = _program(line[0])
        self._check_inputs()
        with contextlib.ExitStack() as stack:
            try:
                run = self._set_up(stack, [program, *line[1:]], prompt)
            except (OSError, ValueError) as exc:  # PolicyError is a ValueError
                raise _not_started(str(exc)) from exc
            yield run

    def require_start(self, prompt: bytes) -> None:
        """Raise `jail-not-started` unless this jail can run `/usr/bin/true`."""
        true = "/usr/bin/true"
        with self.started([true], prompt) as run:
            try:
                code, _, error = _execute(
                    run.argv, b"", Path("/"), _PROBE_S, 65_536, run.env, true
                )
            except IoError as exc:
                raise _not_started(exc.message) from exc
        if code != 0:
            raise _not_started(f"exit {code}: {error}")

    def _check_inputs(self) -> None:
        names = {_PROMPT}
        for path in self.inputs:
            resolved = path.resolve()
            if resolved.name in names:
                raise _invalid(f"two inputs have the same name: {resolved.name}")
            names.add(resolved.name)
            if self.credential is not None:
                with contextlib.suppress(OSError):
                    if os.path.samefile(resolved, self.credential.path):
                        raise _invalid("the credential file cannot be an input")

    def _set_up(
        self, stack: contextlib.ExitStack, line: list[str], prompt: bytes
    ) -> Started:
        # Removed by its janitor even if this process is killed.
        private = stack.enter_context(_staging_folder()).resolve()
        folder = private / "output"
        folder.mkdir(mode=0o700)
        prompt_file = private / _PROMPT
        prompt_file.write_bytes(prompt)
        inputs = (prompt_file, *self.inputs)

        env = {"HOME": "/tmp", **self.env}
        refused: Callable[[], list[str]] = list
        relay_port = proxy_port = None
        if self.credential is not None:
            server = relay.CredentialRelay(relay.load_credential(self.credential))
            relay_port, secret = server.start()
            stack.callback(server.stop)
            env.update(relay.relay_env(relay_port, secret))
        if self.hosts:
            proxy = HostProxy(self.hosts)
            proxy.start()
            stack.callback(proxy.stop)
            proxy_port = proxy.port
            env.update(proxy_env(proxy_port))
            refused = lambda: list(proxy.refused)  # noqa: E731

        policy = AgentExecutionPolicy(
            allowed_inputs=inputs,
            output_path=folder,
            network_class="allowlist" if self.hosts or self.credential else "none",
            capability_names=frozenset(),
            max_broker_calls=0,
            max_result_bytes=1,
            max_cumulative_result_bytes=1,
            max_wall_time_s=self.wall_time,
            runtime_env=tuple(env.items()),
            relay_port=relay_port,
            allowed_hosts=self.hosts,
            proxy_port=proxy_port,
        )
        runner = JailRunner()
        argv, _ = stack.enter_context(
            runner._prepared(line, input_paths=inputs, policy=policy, chdir=_WRITABLE)
        )
        if policy.network_class == "none":
            # The networked classes already have it. bwrap alone returns before
            # the kernel has ended what the command left behind.
            argv = [*_reaper_prefix(), *argv]
        return Started(argv, runner.env(policy), folder, refused)


def _program(name: str) -> str:
    """The program as the jail can find it: its PATH is not the caller's.

    A file outside `/usr` is visible inside only as `argv[0]`, as one file.
    """
    if not os.path.isabs(name):
        found = shutil.which(name)
        if found is None:
            raise IoError("producer-not-started", f"{name}: no such program")
        name = os.path.abspath(found)
    return os.path.realpath(name) if _linked_out_of_usr(name) else name


def _linked_out_of_usr(path: str) -> bool:
    """A system program linked through `/etc`, which the jail does not show."""
    system = ("/usr/", "/bin/", "/sbin/")
    for _ in range(40):
        if not (path.startswith(system) and os.path.islink(path)):
            return False
        path = os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))
        if not path.startswith(system):
            return True
    return False


def _invalid(message: str) -> ValidationError:
    return ValidationError("invalid-jail", message)


def _not_started(message: str) -> IoError:
    return IoError("jail-not-started", f"The jail could not be started: {message}")


__all__: list[str] = []
