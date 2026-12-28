"""Per-stage lifecycle owner for a jailed author and its capability broker."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import zai_core.sandbox.client as client
from zai_core.sandbox import _seeds
from zai_core.sandbox.broker import CapabilityBroker
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.host_proxy import HostProxy, parse_allowed_hosts, proxy_env
from zai_core.sandbox.jail import (
    _NETWORK_CLASSES,
    _PRIVATE_NETWORK_CLASSES,
    AgentExecutionPolicy,
    CompletionProbeError,
    JailRunner,
    PolicyError,
    TurnExitStalled,
    _resolvers,
    runtime_bind_parents,
    user_runtime_dir,
)
from zai_core.sandbox.relay import (
    CredentialRelay,
    CredentialSpec,
    load_credential,
    relay_env,
)
from zai_core.sandbox.turn_probe import AgyTurnProbe


class SupervisorError(PolicyError):
    """A policy cannot safely be run by the stage-instance supervisor."""


# Host variables a provider may hand into the jailed author's environment,
# by name, with `--pass-env`. Everything else stays outside: the jail starts
# from an empty environment. Claude Code authenticates with a long-lived
# `claude setup-token` token, never with the host's refreshable login, and
# refuses to skip permissions as uid 0 unless IS_SANDBOX=1.
PASSABLE_ENV = frozenset(
    {
        "CLAUDE_CODE_OAUTH_TOKEN",
        "IS_SANDBOX",
        "DISABLE_AUTOUPDATER",
        "DISABLE_TELEMETRY",
        "DISABLE_ERROR_REPORTING",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    }
)


# Every key a sandbox policy file may carry. Unknown keys are refused.
POLICY_KEYS = frozenset(
    {
        "run_id",
        "stage",
        "item_key",
        "external_id",
        "packet_type",
        "packet",
        "packet_sha256",
        "rw_output",
        "output_root",
        "capabilities",
        "net",
        "allow_host_network",
        "engine",
        "fail_closed",
        "max_broker_calls",
        "max_result_bytes",
        "max_cumulative_result_bytes",
        "max_wall_time_s",
        "credential",
    }
)

# What the policy's `engine` may name. "agy" turns on turn-stall detection.
ENGINES = ("agy", "claude", "other")

# A relayed run must not also receive a real credential by name.
_REAL_CREDENTIAL_PASS_ENV = frozenset({"CLAUDE_CODE_OAUTH_TOKEN"})

# Holds the runtime folder when there is no per-user runtime directory.
_TMP_ROOT = Path("/tmp")


@dataclass(frozen=True)
class SupervisorPolicy:
    """Resolved, per-instance policy written by the workflow executor."""

    run_id: str
    stage: str
    item_key: str
    external_id: str
    packet_type: str
    fail_closed: bool
    execution_policy: AgentExecutionPolicy
    packet_sha256: str | None = None
    # Real model credential kept on the host and relayed (zai_core.sandbox.relay).
    credential: CredentialSpec | None = None
    # The folder rw_output must lie under; the packet's folder when None.
    output_root: Path | None = None
    # One of ENGINES. "agy" turns on turn-stall detection; a command named agy
    # is refused without it.
    engine: str | None = None

    @property
    def packet(self) -> Path:
        """Return the sole staged packet declared by ``from_file``."""
        return self.execution_policy.allowed_inputs[0]

    @property
    def rw_output(self) -> Path:
        """Return the policy's sole writable output directory."""
        return self.execution_policy.output_path

    @classmethod
    def from_file(cls, path: Path) -> SupervisorPolicy:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SupervisorError(f"invalid sandbox policy: {path}") from exc
        if not isinstance(raw, Mapping):
            raise SupervisorError("sandbox policy must be a JSON object")
        if "max_tool_calls" in raw:
            raise SupervisorError(
                "sandbox policy key max_tool_calls was renamed to max_broker_calls; "
                "it counts broker calls only"
            )
        unknown = sorted(set(raw) - POLICY_KEYS)
        if unknown:
            # A misspelt budget (max_wall_time for max_wall_time_s) would
            # otherwise fall back to the default and silently relax the jail.
            raise SupervisorError(
                f"sandbox policy has unknown keys: {', '.join(unknown)}; "
                f"allowed keys: {', '.join(sorted(POLICY_KEYS))}"
            )
        # Before substitution: these three become parts of paths.
        for name in _PATH_SEGMENTS:
            _require_segment(name, raw.get(name))
        values = _resolve_templates(raw)
        allow_host = values.get("allow_host_network", False)
        if not isinstance(allow_host, bool):
            raise SupervisorError("allow_host_network must be true or false")
        engine = values.get("engine")
        if engine is not None and engine not in ENGINES:
            raise SupervisorError(
                f"sandbox policy engine must be one of {', '.join(ENGINES)}"
            )
        output_root = values.get("output_root")
        if output_root is not None and not (
            isinstance(output_root, str) and Path(output_root).is_absolute()
        ):
            raise SupervisorError("sandbox policy output_root must be an absolute path")
        try:
            credential = (
                CredentialSpec.parse(values["credential"])
                if values.get("credential") is not None
                else None
            )
        except PolicyError as exc:
            raise SupervisorError(
                f"sandbox policy has invalid credential: {exc}"
            ) from exc
        try:
            packet = Path(_required_string(values, "packet")).resolve()
            declared_output = Path(_required_string(values, "rw_output"))
            if declared_output.is_symlink():
                # resolve() would follow it and lose the fact.
                raise SupervisorError(
                    f"refusing a symlinked rw_output: {declared_output}"
                )
            rw_output = declared_output.resolve()
            policy = cls(
                run_id=_required_string(values, "run_id"),
                stage=_required_string(values, "stage"),
                item_key=_required_string(values, "item_key"),
                external_id=_required_string(values, "external_id"),
                packet_type=_required_string(values, "packet_type"),
                packet_sha256=_optional_string(values, "packet_sha256"),
                credential=credential,
                output_root=None if output_root is None else Path(output_root),
                engine=engine,
                fail_closed=values.get("fail_closed") is not False,
                execution_policy=AgentExecutionPolicy(
                    allowed_inputs=(packet,),
                    output_path=rw_output,
                    network_class=_network_class(values.get("net")),
                    allowed_hosts=_allowed_hosts(values.get("net")),
                    capability_names=frozenset(
                        _required_strings(values, "capabilities")
                    ),
                    max_broker_calls=_positive_int(values, "max_broker_calls", 12),
                    max_result_bytes=_positive_int(values, "max_result_bytes", 8192),
                    max_cumulative_result_bytes=_positive_int(
                        values, "max_cumulative_result_bytes", 32768
                    ),
                    max_wall_time_s=_positive_int(values, "max_wall_time_s", 300),
                    allow_host_network=allow_host,
                ),
            )
            _check_instance(policy)
            return policy
        except SupervisorError:
            raise
        except (TypeError, ValueError) as exc:
            raise SupervisorError(f"sandbox policy has invalid fields: {exc}") from exc

    def make_execution_policy(
        self,
        *,
        broker_socket: Path,
        client_path: Path,
        runtime_rw_binds: tuple[Path, ...],
        runtime_ro_binds: tuple[Path, ...],
        runtime_env: tuple[tuple[str, str], ...],
    ) -> AgentExecutionPolicy:
        """Attach instance-specific runtime resources to the authority contract."""
        return replace(
            self.execution_policy,
            broker_socket=broker_socket,
            client_path=client_path,
            runtime_rw_binds=runtime_rw_binds,
            runtime_ro_binds=runtime_ro_binds,
            runtime_env=runtime_env,
        )


@dataclass(frozen=True)
class SupervisorResult:
    status: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    # `net: {"allow": [...]}` only: destinations the author was refused.
    refused_hosts: list[str] = field(default_factory=list)


# The process exit code of each status. 2 is left to command-line usage errors
# (argparse), and nothing here collides with zcap's codes.
_EXIT_CODES = {
    "ok": 0,
    "SANDBOX_FAIL_CLOSED": 120,
    "BROKER_FAILED": 121,
    "AUTHOR_EXIT_NONZERO": 122,
    "BUDGET_ABORT": 124,
    "AUTHOR_TURN_EXIT_STALLED": 125,
}
_OTHER_FAILURE_EXIT_CODE = 123


def supervisor_exit_code(result: SupervisorResult) -> int:
    """The exit code a supervisor executable should end with for `result`.

    The JSON envelope with the typed `status` stays the primary signal.
    """
    return _EXIT_CODES.get(result.status, _OTHER_FAILURE_EXIT_CODE)


BrokerFactory = Callable[[SupervisorPolicy, AgentExecutionPolicy], CapabilityBroker]
Snapshot = Callable[[Path], None]
SnapshotFactory = Callable[[SupervisorPolicy], Snapshot | None]


# pasta's own lines come before the author's. On a host without IPv6 one more,
# true, line can come first.
_PASTA_DNS_WARNING = re.compile(
    r"\A((?:No routable interface for IPv[46]\b[^\n]*\n)*)"
    r"Couldn't get any nameserver address\n"
)


def _without_pasta_dns_warning(stderr: str, network_class: str) -> str:
    """Drop pasta's nameserver warning where it says nothing to the author.

    pasta prints it before the author starts when the host's resolver is on
    loopback, as with systemd-resolved. An egress jail still resolves through
    the forwarded port 53, and an allowlist jail resolves nothing by design.
    """
    if network_class == "allowlist" or (
        network_class == "egress" and any(one.is_loopback for one in _resolvers())
    ):
        return _PASTA_DNS_WARNING.sub(r"\1", stderr)
    return stderr


def run_supervised(
    policy: SupervisorPolicy,
    command: Sequence[str],
    *,
    broker_factory: BrokerFactory | None = None,
    runner: JailRunner | None = None,
    abort_event: threading.Event | None = None,
    capture_root: Path | None = None,
    reuse_capture_root: bool = False,
    seed_files: Sequence[str] = (),
    snapshot: Snapshot | None = None,
    turn_exit_grace_s: float = 20.0,
    pass_env: Sequence[str] = (),
    credential: CredentialSpec | None = None,
    stdin_path: Path | None = None,
) -> SupervisorResult:
    """Run one stage instance and always remove its broker/socket resources."""
    if not command:
        raise SupervisorError("sandbox supervisor requires an agent command")
    _check_instance(policy)
    if policy.engine is None and Path(command[0]).name == "agy":
        # Running it anyway would leave turn-stall detection off unnoticed.
        raise SupervisorError(
            "the command is agy but the sandbox policy has no engine; "
            'set "engine": "agy" (engine: agy)'
        )
    credential = _resolve_credential(policy, credential, pass_env)
    _verify_packet(policy)
    runtime_parent = _runtime_parent()
    output_path = policy.rw_output
    output_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    seeded = (
        _seeded_capture_root(
            capture_root, seed_files, runtime_parent, reuse=reuse_capture_root
        )
        if policy.execution_policy.network_class != "none"
        else contextlib.nullcontext()
    )
    with seeded as capture:
        return _supervise(
            policy,
            command,
            runtime_parent=runtime_parent,
            capture=capture,
            broker_factory=broker_factory,
            runner=runner,
            abort_event=abort_event,
            reuse_capture_root=reuse_capture_root,
            snapshot=snapshot,
            turn_exit_grace_s=turn_exit_grace_s,
            pass_env=pass_env,
            credential=credential,
            stdin_path=stdin_path,
        )


def _supervise(
    policy: SupervisorPolicy,
    command: Sequence[str],
    *,
    runtime_parent: Path,
    capture: Path | None,
    broker_factory: BrokerFactory | None,
    runner: JailRunner | None,
    abort_event: threading.Event | None,
    reuse_capture_root: bool,
    snapshot: Snapshot | None,
    turn_exit_grace_s: float,
    pass_env: Sequence[str],
    credential: CredentialSpec | None,
    stdin_path: Path | None,
) -> SupervisorResult:
    """`run_supervised` once the capture root is prepared."""
    runtime_dir = runtime_parent / uuid.uuid4().hex
    socket_path = runtime_dir / "broker.sock"
    runtime_rw_binds, runtime_ro_binds, runtime_env = _author_runtime(
        policy.execution_policy.network_class, capture, pass_env
    )
    execution_policy = policy.make_execution_policy(
        broker_socket=socket_path,
        client_path=Path(client.__file__),
        runtime_rw_binds=runtime_rw_binds,
        runtime_ro_binds=runtime_ro_binds,
        runtime_env=runtime_env,
    )
    relay: CredentialRelay | None = None
    proxy: HostProxy | None = None
    stop = threading.Event()
    abort = abort_event or threading.Event()
    broker_abort = threading.Event()
    watchdog_stop = threading.Event()
    broker_error: list[str] = []
    server: BrokerServer | None = None
    thread: threading.Thread | None = None
    watchdog: threading.Thread | None = None
    result: SupervisorResult | None = None
    try:
        # Inside the block that removes it: any later failure leaves nothing.
        runtime_dir.mkdir(mode=0o700)
        if broker_factory is None:
            raise SupervisorError(
                "sandbox supervisor requires a consumer-owned broker factory"
            )
        if credential is not None:
            # Load (and 0600-check) the credential, then start the relay before
            # anything runs. The jail gets the relay's address and a per-run
            # secret, through its environment only; pasta forwards that one port.
            relay = CredentialRelay(load_credential(credential))
            port, relay_secret = relay.start()
            execution_policy = replace(
                execution_policy,
                relay_port=port,
                runtime_env=(
                    *execution_policy.runtime_env,
                    *relay_env(port, relay_secret),
                ),
            )
        if execution_policy.allowed_hosts:
            proxy = HostProxy(execution_policy.allowed_hosts)
            proxy.start()
            execution_policy = replace(
                execution_policy,
                proxy_port=proxy.port,
                runtime_env=(*execution_policy.runtime_env, *proxy_env(proxy.port)),
            )
        broker = broker_factory(policy, execution_policy)
        # The broker adds consumer declarations to the policy the jail validates.
        execution_policy = broker.policy
        server = BrokerServer(broker, socket_path)
        server.start()

        def serve() -> None:
            try:
                server.serve_until(stop)
            except Exception as exc:  # noqa: BLE001
                broker_error.append(str(exc))
                broker_abort.set()
            else:
                if not stop.is_set():
                    broker_error.append("broker thread stopped unexpectedly")
                    broker_abort.set()

        thread = threading.Thread(target=serve, name="zai-core-broker", daemon=True)
        thread.start()

        def watch_broker() -> None:
            while not watchdog_stop.wait(0.05):
                if abort_event is not None and abort_event.is_set():
                    return
                if broker_abort.is_set() or not thread.is_alive():
                    if not broker_error:
                        broker_error.append("broker thread stopped unexpectedly")
                    broker_abort.set()
                    abort.set()
                    return

        watchdog = threading.Thread(
            target=watch_broker, name="zai-core-broker-watchdog", daemon=True
        )
        watchdog.start()
        run_options: dict[str, object] = {}
        if capture is not None and "--print" in command and policy.engine == "agy":
            conversation_id = None
            if "--conversation" in command:
                index = command.index("--conversation")
                if index + 1 >= len(command):
                    raise SupervisorError("agy --conversation requires an ID")
                conversation_id = command[index + 1]
            if reuse_capture_root and conversation_id is None:
                raise SupervisorError("resumed agy requires --conversation ID")
            run_options = {
                "turn_complete": AgyTurnProbe(
                    capture,
                    conversation_id=conversation_id,
                    start_at_current_end=reuse_capture_root,
                ),
                "turn_exit_grace_s": turn_exit_grace_s,
            }
        if stdin_path is not None:
            run_options["stdin_path"] = stdin_path
        completed = (runner or JailRunner()).run(
            command,
            input_paths=(policy.packet,),
            policy=execution_policy,
            abort_event=abort,
            **run_options,
        )
        watchdog_stop.set()
        watchdog.join(timeout=1)
        if broker_abort.is_set():
            result = SupervisorResult(
                "BROKER_FAILED",
                completed.returncode,
                completed.stdout,
                "\n".join(filter(None, (completed.stderr, *broker_error))),
            )
        elif abort.is_set():
            result = SupervisorResult(
                "BUDGET_ABORT", completed.returncode, completed.stdout, completed.stderr
            )
        else:
            # Confinement held and the jailed process ran to completion; a
            # nonzero code is the *author's* failure, not the sandbox's. An
            # author that cannot reach its model API must not read as a
            # containment refusal: SANDBOX_FAIL_CLOSED means only that
            # confinement itself could not be established or kept.
            result = SupervisorResult(
                "ok" if completed.returncode == 0 else "AUTHOR_EXIT_NONZERO",
                completed.returncode,
                completed.stdout,
                completed.stderr,
            )
    except TurnExitStalled as exc:
        completed = exc.completed
        if broker_abort.is_set():
            result = SupervisorResult(
                "BROKER_FAILED",
                completed.returncode,
                completed.stdout,
                "\n".join(filter(None, (completed.stderr, *broker_error))),
            )
        elif abort.is_set():
            result = SupervisorResult(
                "BUDGET_ABORT", completed.returncode, completed.stdout, completed.stderr
            )
        else:
            result = SupervisorResult(
                "AUTHOR_TURN_EXIT_STALLED",
                completed.returncode,
                completed.stdout,
                str(exc),
            )
    except CompletionProbeError as exc:
        if broker_abort.is_set():
            result = SupervisorResult(
                "BROKER_FAILED", None, stderr="\n".join(broker_error)
            )
        elif abort.is_set():
            result = SupervisorResult("BUDGET_ABORT", None)
        elif not policy.fail_closed:
            raise
        else:
            result = SupervisorResult("SANDBOX_FAIL_CLOSED", None, stderr=str(exc))
    except subprocess.TimeoutExpired as exc:
        if not policy.fail_closed:
            raise
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        result = SupervisorResult("BUDGET_ABORT", None, str(stdout), str(stderr))
    except (OSError, ValueError, PolicyError, SupervisorError) as exc:
        if not policy.fail_closed:
            raise
        result = SupervisorResult("SANDBOX_FAIL_CLOSED", None, stderr=str(exc))
    finally:
        watchdog_stop.set()
        if watchdog is not None:
            watchdog.join(timeout=1)
        stop.set()
        if relay is not None:
            relay.stop()
        if proxy is not None:
            proxy.stop()
            if result is not None:
                result = replace(result, refused_hosts=list(proxy.refused))
        if server is not None:
            server.close()
        if thread is not None:
            thread.join(timeout=1)
        if snapshot is not None:
            try:
                snapshot(policy.rw_output)
            except Exception as exc:  # noqa: BLE001
                if result is not None:
                    result = replace(
                        result,
                        stderr="\n".join(
                            filter(None, (result.stderr, f"snapshot failed: {exc}"))
                        ),
                    )
        try:
            runtime_dir.rmdir()
        except OSError:
            pass
    assert result is not None
    network_class = policy.execution_policy.network_class
    return replace(
        result, stderr=_without_pasta_dns_warning(result.stderr, network_class)
    )


_PATH_SEGMENTS = ("run_id", "stage", "item_key")


def _require_segment(name: str, value: object) -> None:
    """Refuse an identity that is not one plain path segment."""
    if (
        not isinstance(value, str)
        or value in ("", ".", "..")
        or any(c in "/\\" or not c.isprintable() for c in value)
        or len(value.encode("utf-8", errors="replace")) > 255
    ):
        raise SupervisorError(
            f"sandbox policy {name} must be a plain path segment (no slash, "
            "backslash or control character, not '.' or '..', at most 255 bytes)"
        )


def _check_instance(policy: SupervisorPolicy) -> None:
    for name in _PATH_SEGMENTS:
        _require_segment(name, getattr(policy, name))
    root = (policy.output_root or policy.packet.parent).resolve()
    output = policy.rw_output.resolve()
    # Strictly below: the root itself holds the packet the author must not edit.
    if output == root or not output.is_relative_to(root):
        raise SupervisorError(
            f"rw_output {output} is not below {root}; put it under the packet's "
            "folder or declare output_root in the policy"
        )


@contextlib.contextmanager
def _seeded_capture_root(
    capture_root: Path | None,
    seed_files: Sequence[str],
    runtime_parent: Path,
    *,
    reuse: bool,
) -> Iterator[Path]:
    """Prepare the capture root; seeded files exist only inside the block."""
    seeded: list[tuple[str, str]] = []
    root: Path | None = None
    try:
        root = _prepare_capture_root(
            capture_root, seed_files, reuse=reuse, seeded=seeded
        )
        try:
            if reuse:
                for source, destination in _seeds.recorded(runtime_parent, root):
                    seeded.append((source, destination))
                    _seeds.copy(Path(source), root / "author-home", destination)
            else:
                _seeds.record(runtime_parent, root, seeded)
        except (OSError, ValueError) as exc:
            raise SupervisorError(
                f"capture root cannot restore its seeded files: {exc}"
            ) from exc
        yield root
    finally:
        if seeded and capture_root is not None:
            _seeds.remove(
                capture_root.resolve() / "author-home",
                [destination for _source, destination in seeded],
            )


def _runtime_parent() -> Path:
    """Create, or verify, the private folder that holds per-run broker sockets.

    Under /tmp anyone can create the name first, so it carries our uid and an
    existing folder is trusted only if it is really ours and private. A loose mode
    is refused rather than repaired: someone may already have used it.
    """
    base = user_runtime_dir()
    parent = base / "zai-core" if base else _TMP_ROOT / f"zai-core-{os.getuid()}"
    try:
        try:
            parent.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            pass
        info = parent.lstat()
    except OSError as exc:
        raise SupervisorError(f"runtime folder is unavailable: {parent}") from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise SupervisorError(
            f"refusing runtime folder {parent}: it must be a real directory owned "
            "by this user with no group or other access"
        )
    return parent


def _resolve_credential(
    policy: SupervisorPolicy,
    flag: CredentialSpec | None,
    pass_env: Sequence[str],
) -> CredentialSpec | None:
    """Merge the policy's and the command line's credential; fail closed."""
    credential = policy.credential
    if flag is not None:
        if credential is not None and credential != flag:
            raise SupervisorError("policy and --credential name different credentials")
        credential = flag
    if credential is None:
        return None
    network_class = policy.execution_policy.network_class
    if network_class not in _PRIVATE_NETWORK_CLASSES:
        raise SupervisorError(
            "a credential relay requires net 'egress' (true) or an allowlist; "
            f"net {network_class!r} cannot use it safely"
        )
    passed = sorted(set(pass_env) & _REAL_CREDENTIAL_PASS_ENV)
    if passed:
        raise SupervisorError(
            "--pass-env " + ", ".join(passed) + " would hand the jail a real "
            "credential next to the relay"
        )
    return credential


def _verify_packet(policy: SupervisorPolicy) -> None:
    try:
        raw = policy.packet.read_bytes()
        packet = json.loads(raw.decode("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SupervisorError(f"stage packet is unavailable: {policy.packet}") from exc
    if not isinstance(packet, Mapping):
        raise SupervisorError("stage packet must be a JSON object")
    if packet.get("packet") != policy.packet_type:
        raise SupervisorError("unexpected stage packet type")
    if (
        packet.get("runId") != policy.run_id
        or packet.get("externalId") != policy.external_id
    ):
        raise SupervisorError("foreign stage-instance packet")
    if policy.packet_sha256 is not None:
        digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
        if digest != policy.packet_sha256:
            raise SupervisorError("stage packet does not match its declared digest")


def _author_runtime(
    network_class: str,
    capture_root: Path | None = None,
    pass_env: Sequence[str] = (),
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[tuple[str, str], ...]]:
    """Host runtime the agent CLI needs inside the jail (filesystem-only posture).

    Returns ``(rw_binds, ro_binds, env)``. Only provisioned when the network is
    permitted (any ``network_class`` but ``"none"``). The provider supplies one
    private capture root; the supervisor owns ``author-home`` below it and binds
    that root read-write so AGY's log and transcript remain observable to the
    trusted provider tailer.  Host ``.gemini`` and keyring files are never bound.

    The agent CLI authenticates from credentials the caller seeds into the
    capture root (``--seed-file``) or passes by name (``--pass-env``).  The D-Bus
    session bus is deliberately not provided: it would expose the whole desktop
    keyring and every session service (``systemd --user`` can start processes
    outside the jail), and AGY's keyring-first auth chain would prefer a stale
    keyring account over the seeded file.  Do not bind ``XDG_RUNTIME_DIR``, the
    bus socket, or the keyring directory.
    """
    for name in pass_env:
        if name not in PASSABLE_ENV:
            raise SupervisorError(f"--pass-env {name} is not a passable variable")
    if network_class == "none":
        if pass_env:
            raise SupervisorError("--pass-env needs a networked author runtime")
        return (), (), ()
    if capture_root is None:
        raise SupervisorError("host author runtime requires a private capture root")
    author_home = capture_root / "author-home"
    rw_binds: list[Path] = [capture_root]
    ro_binds: list[Path] = []
    env: list[tuple[str, str]] = [
        ("HOME", str(author_home)),
        ("XDG_CONFIG_HOME", str(author_home / ".config")),
        ("XDG_CACHE_HOME", str(author_home / ".cache")),
        ("XDG_DATA_HOME", str(author_home / ".local" / "share")),
    ]
    for name in ("LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        value = os.environ.get(name)
        if value:
            env.append((name, value))
    for name in dict.fromkeys(pass_env):
        value = os.environ.get(name)
        if not value:
            raise SupervisorError(f"--pass-env {name} is not set on the host")
        env.append((name, value))
    return tuple(rw_binds), tuple(ro_binds), tuple(env)


def _prepare_capture_root(
    capture_root: Path | None,
    seed_files: Sequence[str] = (),
    *,
    reuse: bool = False,
    seeded: list[tuple[str, str]] | None = None,
) -> Path:
    """Validate a trusted observation directory and prepare isolated author state.

    The caller owns this private directory. A fresh call creates author state;
    explicit reuse retains the existing state for a later invocation.
    """
    if capture_root is None:
        raise SupervisorError("host author runtime requires --capture-root")
    try:
        root = capture_root.resolve(strict=True)
        info = root.stat()
    except OSError as exc:
        raise SupervisorError("capture root is unavailable") from exc
    if capture_root.is_symlink() or not stat.S_ISDIR(info.st_mode):
        raise SupervisorError("capture root must be a non-symlink directory")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise SupervisorError("capture root must be owned private mode 0700")
    if not any(root.is_relative_to(parent) for parent in runtime_bind_parents()):
        raise SupervisorError("capture root is outside an allowed runtime parent")
    try:
        author_home = root / "author-home"
        if reuse:
            if seed_files:
                raise SupervisorError("reused capture root cannot be seeded")
            for directory in (
                author_home,
                author_home / ".config",
                author_home / ".cache",
                author_home / ".local",
                author_home / ".local/share",
            ):
                if directory.is_symlink():
                    raise SupervisorError("reused author home contains a symlink")
                details = directory.stat(follow_symlinks=False)
                if (
                    not stat.S_ISDIR(details.st_mode)
                    or details.st_uid != os.geteuid()
                    or stat.S_IMODE(details.st_mode) != 0o700
                ):
                    raise SupervisorError(
                        "reused author home must be owned private mode 0700"
                    )
        else:
            if any(root.iterdir()):
                raise SupervisorError("capture root must be empty and non-reusable")
            author_home.mkdir(mode=0o700)
            for child in (".config", ".cache", ".local", ".local/share"):
                (author_home / child).mkdir(mode=0o700)
        for seed in seed_files:
            source_text, separator, destination_text = seed.partition(":")
            source = Path(source_text)
            destination = Path(destination_text)
            if not separator or source.is_symlink() or not source.is_file():
                raise SupervisorError(
                    "seed file source must be an existing regular file"
                )
            if destination.is_absolute() or ".." in destination.parts:
                raise SupervisorError(
                    "seed file destination must be a relative safe path"
                )
            target = (author_home / destination).resolve()
            if not target.is_relative_to(author_home):
                raise SupervisorError("seed file destination escapes author home")
            relative = str(target.relative_to(author_home))
            if seeded is not None:
                seeded.append((str(source.resolve()), relative))
            _seeds.copy(source, author_home, relative)
    except OSError as exc:
        raise SupervisorError(
            "capture root cannot create isolated author state"
        ) from exc
    return root


def _resolve_templates(raw: Mapping[str, object]) -> dict[str, object]:
    values = dict(raw)
    replacements = {
        "RUN_ID": values.get("run_id", ""),
        "STAGE": values.get("stage", ""),
        "ITEM": values.get("item_key", ""),
    }
    for key in ("packet", "rw_output"):
        value = values.get(key)
        if isinstance(value, str):
            for name, replacement in replacements.items():
                value = value.replace("${" + name + "}", str(replacement))
            values[key] = value
    return values


def _network_class(net: object) -> str:
    """Resolve a policy's `net` field to a jail network class.

    `net: true` grants outbound connectivity only. A policy asking for "network"
    is asking to reach the internet, not the host: the host's network namespace
    would also hand the author every service on host loopback. Sharing it is
    still available, but a policy must name it outright.

    `net: {"allow": ["api.example.com", "*.example.com"]}` grants those hosts only.
    """
    if isinstance(net, Mapping):
        if set(net) != {"allow"}:
            raise SupervisorError('policy net must be {"allow": [host, ...]}')
        return "allowlist"
    if net == "allowlist":
        raise SupervisorError('write net as {"allow": [host, ...]} to name the hosts')
    if net is True:
        return "egress"
    if isinstance(net, str) and net in _NETWORK_CLASSES:
        return net
    if net is False or net is None:
        return "none"
    raise SupervisorError(f"unsupported policy net value: {net!r}")


def _allowed_hosts(net: object) -> tuple[str, ...]:
    if not isinstance(net, Mapping):
        return ()
    try:
        return parse_allowed_hosts(net["allow"])
    except ValueError as exc:
        raise SupervisorError(f"sandbox policy has invalid net: {exc}") from exc


def _required_string(values: Mapping[str, object], name: str) -> str:
    value = values.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(name)
    return value


def _optional_string(values: Mapping[str, object], name: str) -> str | None:
    value = values.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(name)
    return value


def _required_strings(values: Mapping[str, object], name: str) -> list[str]:
    value = values.get(name)
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) for item in value)
    ):
        raise ValueError(name)
    return value


def _positive_int(values: Mapping[str, object], name: str, default: int) -> int:
    value = values.get(name, default)
    # bool is an int subclass: `true` must not become a budget of 1.
    if type(value) is not int or value < 1:
        raise ValueError(name)
    return value


def supervisor_main(
    broker_factory: BrokerFactory,
    *,
    snapshot: SnapshotFactory | None = None,
    argv: Sequence[str] | None = None,
    prog: str | None = None,
) -> int:
    """The command line of your supervisor executable, as the Archon plugin calls it.

    `broker_factory` builds the broker for one run. With several stages, look at
    `policy.stage` in it and raise `SupervisorError` for one you do not serve.
    `snapshot(policy)` may return the function `run_supervised` takes as `snapshot`.
    Prints the result as one JSON line and returns the exit code. A refused policy,
    credential or capture root is the status `SANDBOX_FAIL_CLOSED`. Call it from
    the main thread: SIGTERM and SIGINT stop the run and its clean-up still runs.
    """
    parser = argparse.ArgumentParser(prog=prog)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--policy", required=True, type=Path)
    run.add_argument("--capture-root", type=Path)
    run.add_argument("--reuse-capture-root", action="store_true")
    run.add_argument("--seed-file", action="append", default=[])
    run.add_argument("--pass-env", action="append", default=[])
    run.add_argument(
        "--stdin-file",
        metavar="PATH",
        type=Path,
        help="give this host file to the jailed command as stdin",
    )
    run.add_argument(
        "--credential",
        metavar="KIND:PATH",
        help="relay this host credential file instead of passing it into the jail",
    )
    run.add_argument("agent", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.agent or args.agent[0] != "--" or len(args.agent) == 1:
        parser.error("run requires -- followed by the agent command")
    abort = threading.Event()

    def abort_handler(_signum: int, _frame: object) -> None:
        abort.set()

    previous_term = signal.signal(signal.SIGTERM, abort_handler)
    previous_int = signal.signal(signal.SIGINT, abort_handler)
    try:
        policy = SupervisorPolicy.from_file(args.policy)
        result = run_supervised(
            policy,
            args.agent[1:],
            broker_factory=broker_factory,
            abort_event=abort,
            capture_root=args.capture_root,
            reuse_capture_root=args.reuse_capture_root,
            seed_files=args.seed_file,
            snapshot=snapshot(policy) if snapshot else None,
            pass_env=args.pass_env,
            credential=CredentialSpec.parse_flag(args.credential)
            if args.credential
            else None,
            stdin_path=args.stdin_file,
        )
    except PolicyError as exc:
        # Refused input is a documented outcome, not a crash.
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        result = SupervisorResult("SANDBOX_FAIL_CLOSED", None, stderr=str(exc))
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
    print(json.dumps(result.__dict__, separators=(",", ":")))
    return supervisor_exit_code(result)
