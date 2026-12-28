"""A small, local ``bwrap`` execution boundary for author processes."""

from __future__ import annotations

import contextlib
import ipaddress
import math
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from zai_core.sandbox._capture import BoundedCapture


class PolicyError(ValueError):
    """Raised when a security-critical execution policy cannot be honoured."""


class TurnExitStalled(Exception):
    """The author completed its turn but did not exit within the grace period."""

    def __init__(self, completed: subprocess.CompletedProcess[str], grace_s: float):
        self.completed = completed
        self.grace_s = grace_s
        super().__init__(f"author did not exit within {grace_s:g}s after final turn")


class CompletionProbeError(PolicyError):
    """The final-turn observation failed while the author was running."""


def _pasta_prefix(
    forward_tcp_ports: Sequence[int] = (), *, network_class: str = "egress"
) -> list[str]:
    """Build the pasta wrapper that gives the jail outbound-only connectivity.

    Fails closed. Falling back to the host namespace when pasta is missing would
    silently restore exactly the weakness `egress` exists to remove, and nobody
    would see it: the run would still succeed.
    """
    binary = os.environ.get(_PASTA_ENV) or shutil.which("pasta")
    if not binary or not Path(binary).is_file():
        raise PolicyError(
            f"network class {network_class!r} requires pasta (Debian/Ubuntu: the "
            f"'passt' package), or {_PASTA_ENV} pointing at it; refusing to "
            "fall back to the host network namespace"
        )
    return [
        binary,
        "--config-net",
        # Do not publish the host as a reachable gateway address inside the
        # namespace; without this the author regains a route to host services.
        "--no-map-gw",
        # pasta forwards ports between the namespace and the init namespace in
        # BOTH directions by default (`-t auto`, `-T auto`). With `-T auto` a
        # host-only service on 127.0.0.1 answers inside the jail. `-t none` is
        # the matching inbound refusal: nothing the author binds should be
        # reachable from the host either.
        "-t",
        "none",
        # Outbound namespace-loopback -> host-loopback forwarding: none, except
        # the credential relay's own port when the policy names one. Traffic to
        # a forwarded port is namespace-loopback only, so the egress filter
        # (which accepts `lo`) is unchanged; the relay still demands its
        # per-run secret.
        "-T",
        ",".join(str(port) for port in forward_tcp_ports) or "none",
        # Forward namespace loopback UDP to host loopback for port 53 only: the
        # host stub resolver (127.0.0.53 on systemd hosts) is how the jail
        # resolves names, and `-U none` breaks resolution outright. Every other
        # UDP service bound to host loopback stays unreachable.
        # An allowlist jail resolves nothing itself, so it gets no port at all.
        "-U",
        "none" if network_class == "allowlist" else "53",
        "--quiet",
        "--",
    ]


# Destinations an egress jail must never reach through pasta's NAT: private,
# shared (CGNAT/tailnet), link-local and loopback space. pasta connects from the
# host, so any of these would reach a host service bound to 0.0.0.0 (docker
# bridges, the tailnet address) or a device on the host's networks. Host-owned
# addresses and connected networks are added at launch (`_host_networks`).
# Namespace loopback is allowed separately: pasta forwards only UDP 53 from it
# to the host (`-T none`, `-U 53` above), so 127/8 and ::1 here only matter for
# packets that leave through the tap device.
_BLOCKED_V4 = (
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
)
_BLOCKED_V6 = ("::1/128", "fc00::/7", "fe80::/10")
_NFT_ENV = "ZAI_CORE_NFT_BIN"
# Runs as root of pasta's user namespace, inside its network namespace, before
# bwrap. bwrap then creates a nested user namespace for the author, which holds
# no capability over this network namespace and cannot flush the table.
_EGRESS_FILTER_SCRIPT = (
    'printf "%s" "$1" | "$2" -f - || '
    '{ echo "zai-core: egress filter could not be installed" >&2; exit 1; }; '
    'shift 2; exec "$@"'
)


def _host_networks() -> tuple[list[str], list[str]]:
    """The host's own addresses and connected networks, read from /proc."""
    v4: list[str] = []
    v6: list[str] = []
    try:
        trie = Path("/proc/net/fib_trie").read_text().splitlines()
    except OSError:
        trie = []
    address = None
    for line in trie:
        text = line.strip()
        if text.startswith("|-- "):
            address = text[4:]
        elif address and text.startswith("/"):
            prefix, *kind = text[1:].split()
            if kind[-1:] == ["LOCAL"] and prefix == "32":
                v4.append(f"{address}/32")
            elif kind[:2] == ["link", "UNICAST"]:
                v4.append(f"{address}/{prefix}")
    try:
        inet6 = Path("/proc/net/if_inet6").read_text().splitlines()
    except OSError:
        inet6 = []
    for line in inet6:
        fields = line.split()
        if len(fields) < 3 or len(fields[0]) != 32:
            continue
        address = ":".join(fields[0][i : i + 4] for i in range(0, 32, 4))
        v6.append(f"{address}/128")
        v6.append(f"{address}/{int(fields[2], 16)}")
    return v4, v6


_RESOLV_CONF = Path("/etc/resolv.conf")


def _write_jail_resolv_conf(destination: Path) -> bool:
    """The host's resolver settings without what names its network.

    `search` and `domain` lines tell the author which company or home network it
    is on; it needs only the servers. Returns False when the host has no file.
    """
    try:
        lines = _RESOLV_CONF.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return False
    kept = [line for line in lines if line.split()[:1] in (["nameserver"], ["options"])]
    # A second argv() for the same staging directory rewrites a read-only file.
    destination.unlink(missing_ok=True)
    destination.write_text("".join(f"{line}\n" for line in kept))
    destination.chmod(0o444)
    return True


def _write_jail_hosts(destination: Path) -> None:
    """Loopback names only: the host's /etc/hosts lists its machines and VPN peers.

    The jail shares the host's name (a copy of its UTS namespace), so that name
    resolves to loopback as it usually does on the host.
    """
    name = socket.gethostname()
    destination.unlink(missing_ok=True)
    destination.write_text(
        "127.0.0.1 localhost\n"
        "::1 localhost ip6-localhost ip6-loopback\n"
        + (f"127.0.1.1 {name}\n" if name and name != "localhost" else "")
    )
    destination.chmod(0o444)


def _resolvers() -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Nameservers the jail's bound /etc/resolv.conf points at."""
    servers = []
    try:
        lines = _RESOLV_CONF.read_text().splitlines()
    except OSError:
        return servers
    for line in lines:
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "nameserver":
            try:
                servers.append(ipaddress.ip_address(fields[1].split("%")[0]))
            except ValueError:
                continue
    return servers


def _egress_ruleset() -> str:
    """An nftables ruleset rejecting every private or host-owned destination."""
    host_v4, host_v6 = _host_networks()
    v4 = ipaddress.collapse_addresses(
        ipaddress.ip_network(net, strict=False) for net in (*_BLOCKED_V4, *host_v4)
    )
    v6 = ipaddress.collapse_addresses(
        ipaddress.ip_network(net, strict=False) for net in (*_BLOCKED_V6, *host_v6)
    )
    resolvers = [server for server in _resolvers() if not server.is_loopback]
    rules = [
        "table inet zai_egress {",
        " chain output {",
        "  type filter hook output priority 0; policy accept;",
        # The namespace's own loopback; see _BLOCKED_V4.
        '  oifname "lo" accept',
        # Neighbour discovery to the link-local gateway keeps IPv6 routing alive.
        "  icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, "
        "nd-router-solicit } accept",
    ]
    for family in ("ip", "ip6"):
        allowed = [
            str(server)
            for server in resolvers
            if (server.version == 4) == (family == "ip")
        ]
        if allowed:
            # A resolver on the LAN (a router, a corporate DNS) stays usable
            # for DNS only.
            rules.append(
                f"  {family} daddr {{ {', '.join(allowed)} }} "
                "meta l4proto { tcp, udp } th dport 53 accept"
            )
    rules.append(f"  ip daddr {{ {', '.join(map(str, v4))} }} reject")
    rules.append(f"  ip6 daddr {{ {', '.join(map(str, v6))} }} reject")
    rules += [" }", "}", ""]
    return "\n".join(rules)


# An allowlist jail may talk to itself and to the ports pasta forwards from its
# loopback. Every packet that would leave through pasta's NAT is refused.
_ALLOWLIST_RULESET = """table inet zai_egress {
 chain output {
  type filter hook output priority 0; policy drop;
  oifname "lo" accept
  reject
 }
}
"""


def _network_filter_prefix(network_class: str) -> list[str]:
    """Install the network class's ruleset in pasta's namespace, then exec bwrap.

    Fails closed like `_pasta_prefix`: without nft the author would reach every
    host service bound to 0.0.0.0 through the host's other addresses.
    """
    binary = os.environ.get(_NFT_ENV) or shutil.which(
        "nft", path=os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin", "/sbin"])
    )
    if not binary or not Path(binary).is_file():
        raise PolicyError(
            f"network class {network_class!r} requires nft (Debian/Ubuntu: the "
            f"'nftables' package), or {_NFT_ENV} pointing at it; refusing to "
            "run without the destination filter"
        )
    return [
        "/bin/sh",
        "-c",
        _EGRESS_FILTER_SCRIPT,
        "zai-core-egress-filter",
        _ALLOWLIST_RULESET if network_class == "allowlist" else _egress_ruleset(),
        binary,
    ]


# "none"   no network namespace sharing and no connectivity.
# "egress"  a private network namespace with outbound NAT via pasta. The author
#           reaches public internet addresses only: an nftables table in the
#           namespace rejects private, shared, link-local and loopback ranges
#           and every host-owned address and connected network, and pasta
#           forwards nothing from namespace loopback but UDP 53 (DNS). It does
#           NOT confine exfiltration: anything the author holds (its model
#           credential included) can be sent to any public host. See
#           contracts/agent-execution-policy.md.
# "allowlist"  the same private namespace, but nothing leaves through the NAT and
#           no name resolves in it. The only way out is one loopback port that
#           pasta forwards to `zai_core.sandbox.host_proxy`, which tunnels to
#           the policy's named hosts on port 443. With a credential relay the
#           relay's port is forwarded too, and the host list may be empty.
# "host"    the host's own network namespace. This is the weak posture: the
#           jailed process can reach every service bound to host loopback and
#           every abstract unix socket (X11, D-Bus and other desktop services).
#           Keep it for operator escape hatches, never for an author. It needs
#           `allow_host_network=True` besides the class name.
#
# An author needs a network to reach its model API. "host" would also let it read
# host-only loopback services and fetch around the broker's budget, provenance
# and public-host guard, so "egress" is what a plain grant of network means.
_NETWORK_CLASSES = frozenset({"none", "egress", "allowlist", "host"})
# The classes that get their own namespace from pasta.
_PRIVATE_NETWORK_CLASSES = frozenset({"egress", "allowlist"})

# pasta (from passt) builds the namespace and its NAT in userspace, no root and
# no persistent host configuration.
_PASTA_ENV = "ZAI_CORE_PASTA_BIN"
# Every built-in capability. `broker.CAPABILITY_ARGUMENTS` declares
# the shape of each one and is bound to this set by a test — `broker` imports
# `jail`, so this is the lower of the two and cannot derive from it. A name
# present there and missing here fails the jail closed at policy-validation time
# with "unsupported capability names", before the author runs at all.
_CAPABILITIES = frozenset(
    {
        "source.fetch",
        "source.get-slice",
        "gate.run-deterministic",
        "gate.run",
        "gate.report",
    }
)
# Variables that would hand the jail a real model credential.
_REAL_CREDENTIAL_ENV = frozenset(
    {"CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY"}
)
_FORBIDDEN_BIND_NAMES = frozenset(
    {".gemini", "brain", "history", "scratch", "memory", "worktrees", "keyrings"}
)
_LOGIND_RUNTIME_ROOT = Path("/run/user")
# Never writable by an author, nor anything below them.
_SYSTEM_TREES = ("/boot", "/dev", "/etc", "/proc", "/sys", "/usr")
_HOME_SECRET_DIRS = (
    ".aws",
    ".claude",
    ".config",
    ".gemini",
    ".gnupg",
    ".local/share/keyrings",
    ".ssh",
)


def refuse_broad_output(path: Path, label: str = "output path") -> None:
    """Refuse to hand an author a writable system, home or project tree.

    Refused: ``/`` and the system trees, the home folder and its parents, the
    folders in the home that hold logins, and the root of a git work tree.
    """
    resolved = path.resolve()
    home = Path.home().resolve()
    reason = None
    if home.is_relative_to(resolved):
        reason = "the home folder or a folder above it"
    elif any(resolved.is_relative_to(tree) for tree in _SYSTEM_TREES):
        reason = "a system folder"
    elif any(resolved.is_relative_to(home / name) for name in _HOME_SECRET_DIRS):
        reason = "a folder that holds logins or settings"
    elif (resolved / ".git").exists():
        reason = "the root of a git work tree"
    if reason is not None:
        raise PolicyError(f"refusing {label} {path}: it is {reason}")


def user_runtime_dir() -> Path | None:
    """Use $XDG_RUNTIME_DIR, or a private logind directory proven to be ours."""
    if runtime := os.environ.get("XDG_RUNTIME_DIR"):
        return Path(runtime).resolve()
    candidate = _LOGIND_RUNTIME_ROOT / str(os.getuid())
    try:
        info = candidate.stat()
    except OSError:
        return None
    if (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700
    ):
        return candidate.resolve()
    return None


def runtime_bind_parents() -> tuple[Path, ...]:
    """Return the only host trees that may be exposed to an author runtime."""
    parents = [Path("/tmp").resolve()]
    if runtime := user_runtime_dir():
        parents.append(runtime)
    return tuple(parents)


def _validate_runtime_bind(path: Path, label: str) -> None:
    if not path.exists():
        raise PolicyError(f"{label} path does not exist: {path}")
    resolved = path.resolve()
    parents = tuple(
        parent for parent in runtime_bind_parents() if resolved.is_relative_to(parent)
    )
    if not parents:
        raise PolicyError(f"{label} path {path} is outside allowed runtime parents")
    parent = max(parents, key=lambda candidate: len(candidate.parts))
    forbidden = next(
        (
            component
            for component in resolved.relative_to(parent).parts
            if component in _FORBIDDEN_BIND_NAMES
        ),
        None,
    )
    if forbidden is not None:
        raise PolicyError(
            f"{label} path {path} contains a forbidden component: {forbidden!r}"
        )


@dataclass(frozen=True)
class AgentExecutionPolicy:
    """Provider-neutral authority and resource limits for one author session.

    A field being absent is not interpreted as an unlimited permission: callers
    must supply every limit.  The local runner deliberately supports only the
    explicit network classes and capability names below, so future policy
    additions fail closed until their runner support exists.
    """

    allowed_inputs: tuple[Path, ...]
    output_path: Path
    network_class: str
    capability_names: frozenset[str]
    max_broker_calls: int
    max_result_bytes: int
    max_cumulative_result_bytes: int
    max_wall_time_s: int
    declared_capability_names: frozenset[str] = frozenset()
    broker_socket: Path | None = None
    client_path: Path | None = None
    client_name: str = "stage"
    # Host paths the engine's own runtime needs, bound at the same path: the
    # capture root that holds the author's private HOME, or a judge's one-shot
    # folders. Each must lie under /tmp or the user runtime directory, with no
    # component named in _FORBIDDEN_BIND_NAMES, so the host's `~/.gemini` is
    # refused. The project tree is not among them. Binds confine the filesystem
    # only; `network_class` decides what the network reaches.
    runtime_ro_binds: tuple[Path, ...] = ()
    runtime_rw_binds: tuple[Path, ...] = ()
    runtime_env: tuple[tuple[str, str], ...] = ()
    # Host loopback port of the credential relay (zai_core.sandbox.relay). Only
    # valid under network_class "egress" or "allowlist": pasta forwards this TCP
    # port from namespace loopback. The base URL and per-run secret travel in
    # runtime_env like any other secret (environment, never argv).
    relay_port: int | None = None
    # network_class "allowlist" only: the hosts the author may reach, as
    # `host_proxy.parse_allowed_hosts` returns them, and the host loopback port
    # of the proxy that enforces them.
    allowed_hosts: tuple[str, ...] = ()
    proxy_port: int | None = None
    # Required with network_class "host": the class name alone is not enough to
    # hand an author the host's loopback services and abstract unix sockets.
    allow_host_network: bool = False

    def validate(self) -> None:
        if not self.allowed_inputs:
            raise PolicyError("execution policy requires at least one staged input")
        if len({path.resolve() for path in self.allowed_inputs}) != len(
            self.allowed_inputs
        ):
            raise PolicyError("execution policy input paths must be unique")
        if self.network_class not in _NETWORK_CLASSES:
            raise PolicyError(f"unsupported network class: {self.network_class}")
        if self.network_class == "host" and self.allow_host_network is not True:
            raise PolicyError(
                "network class 'host' shares the host's loopback services and "
                "abstract unix sockets with the jail; use 'egress', or set "
                "allow_host_network to accept that"
            )
        refuse_broad_output(self.output_path)
        shadowed = self.declared_capability_names & _CAPABILITIES
        if shadowed:
            raise PolicyError(
                "declared capability shadows a built-in: " + ", ".join(sorted(shadowed))
            )
        unsupported = self.capability_names - (
            _CAPABILITIES | self.declared_capability_names
        )
        if unsupported:
            raise PolicyError(
                "unsupported capability names: " + ", ".join(sorted(unsupported))
            )
        if self.max_broker_calls < 0:
            raise PolicyError("max_broker_calls cannot be negative")
        for field in (
            "max_result_bytes",
            "max_cumulative_result_bytes",
            "max_wall_time_s",
        ):
            if getattr(self, field) < 1:
                raise PolicyError(f"{field} must be positive")
        if self.max_result_bytes > self.max_cumulative_result_bytes:
            raise PolicyError("max_result_bytes cannot exceed cumulative result bytes")
        if (self.broker_socket is None) != (self.client_path is None):
            raise PolicyError("broker socket and client path must be supplied together")
        if (
            not self.client_name
            or "/" in self.client_name
            or any(char.isspace() for char in self.client_name)
        ):
            raise PolicyError(
                "client name must be non-empty and contain no slash or whitespace"
            )
        if self.client_path is not None:
            try:
                client = self.client_path.resolve(strict=True)
            except OSError as exc:
                raise PolicyError(f"client is unavailable: {self.client_path}") from exc
            if not client.is_file():
                raise PolicyError(f"client must be a regular file: {client}")
        for label, binds in (
            ("runtime_ro_binds", self.runtime_ro_binds),
            ("runtime_rw_binds", self.runtime_rw_binds),
        ):
            for path in binds:
                _validate_runtime_bind(path, label)
        for name, _value in self.runtime_env:
            if not name or "=" in name or "\0" in name:
                raise PolicyError(f"invalid runtime env name: {name!r}")
        if self.relay_port is not None:
            self._validate_relay()
        self._validate_allowlist()

    def _validate_allowlist(self) -> None:
        if self.network_class != "allowlist":
            if self.allowed_hosts or self.proxy_port is not None:
                raise PolicyError(
                    "allowed hosts need network class 'allowlist', not "
                    f"{self.network_class!r}: they would not be enforced"
                )
            return
        if not self.allowed_hosts:
            if self.relay_port is None:
                raise PolicyError(
                    "network class 'allowlist' names no host and has no credential "
                    "relay, so the author could reach nothing; use 'none' for that"
                )
            if self.proxy_port is None:
                return
        port = self.proxy_port
        if type(port) is not int or not 1024 <= port <= 65535:
            raise PolicyError(
                f"network class 'allowlist' needs the port of its proxy, not {port!r}"
            )
        if dict(self.runtime_env).get("HTTPS_PROXY") != f"http://127.0.0.1:{port}":
            raise PolicyError(
                "allowlist runtime env must point HTTPS_PROXY at the proxy"
            )

    def _validate_relay(self) -> None:
        port = self.relay_port
        if type(port) is not int or not 1024 <= port <= 65535:
            raise PolicyError(f"invalid relay port: {port!r}")
        if self.network_class not in _PRIVATE_NETWORK_CLASSES:
            # "none" could not reach the relay; "host" shares the host network,
            # which defeats the point of keeping the credential outside.
            raise PolicyError(
                "a credential relay requires network class 'egress' or "
                f"'allowlist', not {self.network_class!r}"
            )
        env = dict(self.runtime_env)
        leaked = sorted(set(env) & _REAL_CREDENTIAL_ENV)
        if leaked:
            raise PolicyError(
                "a relayed run must not also carry a real credential in its "
                "environment: " + ", ".join(leaked)
            )
        if env.get("ANTHROPIC_BASE_URL") != f"http://127.0.0.1:{port}":
            raise PolicyError(
                "relay runtime env must point ANTHROPIC_BASE_URL at the relay"
            )
        if not env.get("ANTHROPIC_AUTH_TOKEN"):
            raise PolicyError(
                "relay runtime env needs the per-run ANTHROPIC_AUTH_TOKEN"
            )


class JailRunner:
    """Run a command with staged read-only inputs and one writable output dir."""

    def __init__(self, executable: str = "/usr/bin/bwrap") -> None:
        self.executable = executable

    def _stage_inputs(self, input_paths: Sequence[Path], destination: Path) -> None:
        resolved_inputs: list[Path] = []
        for source in input_paths:
            try:
                resolved = source.resolve(strict=True)
            except OSError as exc:
                raise PolicyError(f"cannot stage input {source}: {exc}") from exc
            if not resolved.is_file():
                raise PolicyError(f"staged input must be a regular file: {source}")
            resolved_inputs.append(resolved)
        unique_names = len({path.name for path in resolved_inputs}) == len(
            resolved_inputs
        )
        for index, resolved in enumerate(resolved_inputs):
            name = resolved.name if unique_names else f"{index}-{resolved.name}"
            shutil.copyfile(resolved, destination / name)
            os.chmod(destination / name, 0o444)

    def argv(
        self,
        command: Sequence[str],
        *,
        staged_inputs: Path,
        output_path: Path,
        policy: AgentExecutionPolicy,
        chdir: str = "/workspace",
    ) -> list[str]:
        """Build the bwrap invocation without inheriting ambient host mounts.

        The argv carries no environment: run it with `env=self.env(policy)`.
        A networked jail gets a generated resolv.conf, written next to
        `staged_inputs`; that directory must outlive the jail.
        """
        if not command:
            raise PolicyError("jail command cannot be empty")
        argv = [
            self.executable,
            "--die-with-parent",
            "--new-session",
            "--unshare-user",
            "--uid",
            "0",
            "--gid",
            "0",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--unshare-cgroup",
            # Under pasta, bwrap starts as uid 0 of pasta's user namespace and
            # would leave the author every capability.
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/bin",
            "/bin",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/dev/shm",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/workspace",
            "--dir",
            "/workspace/inputs",
            "--dir",
            "/workspace/bin",
            "--ro-bind",
            str(staged_inputs),
            "/workspace/inputs",
            "--bind",
            str(output_path),
            "/workspace/output",
            "--chdir",
            chdir,
        ]
        if policy.broker_socket is not None and policy.client_path is not None:
            argv.extend(
                [
                    "--dir",
                    "/run",
                    "--dir",
                    "/run/zai-core",
                    "--ro-bind",
                    str(policy.client_path.resolve()),
                    f"/workspace/bin/{policy.client_name}",
                    "--bind",
                    str(policy.broker_socket.resolve()),
                    "/run/zai-core/broker.sock",
                ]
            )
        # Make the agent's own runtime reachable inside the jail (filesystem-only
        # posture). The executable itself must exist in the namespace to be exec'd;
        # bind it and any declared runtime paths at their host locations. The project
        # tree is never among these, so source reads stay blocked.
        executable = Path(command[0])
        if executable.is_absolute() and executable.is_file():
            argv.extend(["--ro-bind", str(executable), str(executable)])
        for path in policy.runtime_ro_binds:
            argv.extend(["--ro-bind", str(path), str(path)])
        for path in policy.runtime_rw_binds:
            argv.extend(["--bind", str(path), str(path)])
        if policy.network_class == "none":
            argv.append("--unshare-net")
        else:
            # Every networked class needs TLS trust material, and all but
            # "allowlist", where the proxy resolves, a resolver.
            # Network is permitted: expose only the resolver/TLS trust material an
            # outbound HTTPS client needs, still read-only. No host secrets beyond
            # these.
            resolv_conf = staged_inputs.parent / "resolv.conf"
            if policy.network_class != "allowlist" and _write_jail_resolv_conf(
                resolv_conf
            ):
                argv.extend(["--ro-bind", str(resolv_conf), "/etc/resolv.conf"])
            hosts = staged_inputs.parent / "hosts"
            _write_jail_hosts(hosts)
            argv.extend(["--ro-bind", str(hosts), "/etc/hosts"])
            for system_file in (
                "/etc/nsswitch.conf",
                "/etc/gai.conf",
                "/etc/ssl",
                "/etc/ssl/certs",
                "/etc/pki",
                "/etc/ca-certificates",
                "/etc/ca-certificates.conf",
            ):
                if os.path.exists(system_file):
                    argv.extend(["--ro-bind", system_file, system_file])
        # bwrap's own root and /dev are writable tmpfs mounts. Once everything
        # is in place, close them; the mounts on top of them keep their modes.
        argv.extend(["--remount-ro", "/dev", "--remount-ro", "/"])
        argv.extend(["--", *command])
        if policy.network_class in _PRIVATE_NETWORK_CLASSES:
            # pasta must own the namespace, so it wraps bwrap rather than the
            # reverse: it creates the netns, then execs the payload inside it.
            # bwrap therefore must NOT --unshare-net here, or it would replace
            # pasta's configured namespace with an empty one.
            forwarded = [
                port
                for port in (policy.relay_port, policy.proxy_port)
                if port is not None
            ]
            argv = [
                *_pasta_prefix(forwarded, network_class=policy.network_class),
                *_network_filter_prefix(policy.network_class),
                *argv,
            ]
        return argv

    def env(self, policy: AgentExecutionPolicy) -> dict[str, str]:
        """The complete environment of the jail process and the author.

        Passed as the process environment, never as `--setenv` arguments: argv
        is world-readable in /proc/<pid>/cmdline and runtime_env carries
        credentials. Nothing is inherited from the caller.
        """
        env = {"PATH": "/workspace/bin:/usr/bin:/bin"}
        if policy.broker_socket is not None and policy.client_path is not None:
            env["ZAI_CORE_BROKER_SOCKET"] = "/run/zai-core/broker.sock"
        env.update(policy.runtime_env)
        return env

    @contextlib.contextmanager
    def _prepared(
        self,
        command: Sequence[str],
        *,
        input_paths: Sequence[Path],
        policy: AgentExecutionPolicy,
        chdir: str = "/workspace",
    ) -> Iterator[tuple[list[str], Path]]:
        """Check the policy and stage the inputs: all that precedes the start.

        Yields the argv to start with `env=self.env(policy)` and a private
        folder that lives as long as the block. The caller starts the process
        and ends it (`_stop_process`) inside the block.
        """
        policy.validate()
        if policy.broker_socket is not None and not policy.broker_socket.is_socket():
            raise PolicyError(f"broker socket is unavailable: {policy.broker_socket}")
        if not Path(self.executable).is_file():
            raise PolicyError(f"bwrap is unavailable at {self.executable}")
        if tuple(input_paths) != policy.allowed_inputs:
            raise PolicyError(
                "request inputs do not exactly match the execution policy"
            )
        if policy.output_path.is_symlink():
            # Checked before resolve(), which would follow it and hand the author
            # a writable bind of wherever it points.
            raise PolicyError(f"refusing a symlinked output path: {policy.output_path}")
        output_path = policy.output_path.resolve()
        output_path.mkdir(parents=True, exist_ok=True)
        if output_path.is_symlink() or not output_path.is_dir():
            raise PolicyError("policy output path must be a non-symlink directory")
        with _staging_folder() as temporary:
            staged_inputs = temporary / "inputs"
            staged_inputs.mkdir()
            self._stage_inputs(input_paths, staged_inputs)
            argv = self.argv(
                command,
                staged_inputs=staged_inputs,
                output_path=output_path,
                policy=policy,
                chdir=chdir,
            )
            if policy.network_class in _PRIVATE_NETWORK_CLASSES:
                # Nothing else ties pasta, bwrap and this process together.
                argv = [*_reaper_prefix(), *argv]
            yield argv, temporary

    def run(
        self,
        command: Sequence[str],
        *,
        input_paths: Sequence[Path],
        policy: AgentExecutionPolicy,
        timeout_s: int | None = None,
        abort_event: threading.Event | None = None,
        turn_complete: Callable[[], bool] | None = None,
        turn_exit_grace_s: float = 20.0,
        stdin_path: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Stage inputs, run bwrap, and capture the child transport output.

        `stdin_path` names a host file the command reads as its standard input;
        without it stdin is `/dev/null`.
        """
        if turn_complete is not None and (
            not math.isfinite(turn_exit_grace_s) or turn_exit_grace_s <= 0
        ):
            raise PolicyError("turn exit grace must be positive")
        with self._prepared(command, input_paths=input_paths, policy=policy) as (
            argv,
            temporary,
        ):
            with (
                contextlib.nullcontext(subprocess.DEVNULL)
                if stdin_path is None
                else _open_stdin_copy(stdin_path, temporary / "stdin")
            ) as stdin:
                process = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=stdin,
                    env=self.env(policy),
                )
            capture = BoundedCapture(process)
            try:
                return _watch(
                    capture,
                    timeout=timeout_s or policy.max_wall_time_s,
                    abort_event=abort_event,
                    turn_complete=turn_complete,
                    turn_exit_grace_s=turn_exit_grace_s,
                )
            finally:
                # An unexpected exception (KeyboardInterrupt included) must not
                # leave the jail running.
                if process.returncode is None:
                    _stop_jail(capture)


@contextlib.contextmanager
def _staging_folder() -> Iterator[Path]:
    """A private folder for one run's copies, removed even if this process is killed.

    `_janitor.py` is started while the folder is still empty and stopped after
    the folder is gone.
    """
    janitor: subprocess.Popen[bytes] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="zai-core-jail-") as temporary:
            script = str(Path(__file__).with_name("_janitor.py"))
            janitor = subprocess.Popen(
                [sys.executable, "-I", "-S", script, os.path.abspath(temporary)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env={},
                start_new_session=True,
            )
            yield Path(temporary)
    finally:
        if janitor is not None:
            janitor.kill()
            janitor.wait()
            if janitor.stdin is not None:
                janitor.stdin.close()


def _reaper_prefix() -> list[str]:
    """Run the jail below `_reaper.py`, so no part of it outlives the rest."""
    reaper = str(Path(__file__).with_name("_reaper.py"))
    return [sys.executable, "-I", "-S", reaper, str(os.getpid())]


def _open_stdin_copy(source: Path, copy: Path) -> BinaryIO:
    """Open a private read-only copy of `source` for the jail's stdin.

    The jail never holds the host file itself: a process can reopen its stdin
    through `/proc/self/fd/0` with write access, whatever it was opened with.
    """
    try:
        # O_NONBLOCK: opening a FIFO with no writer would otherwise block.
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise PolicyError(f"stdin file must be a regular file: {source}")
            with copy.open("xb") as target:
                shutil.copyfileobj(handle, target)
        copy.chmod(0o400)
        return copy.open("rb")
    except OSError as exc:
        raise PolicyError(f"cannot read stdin file {source}: {exc}") from exc


def _watch(
    capture: BoundedCapture,
    *,
    timeout: float,
    abort_event: threading.Event | None,
    turn_complete: Callable[[], bool] | None,
    turn_exit_grace_s: float,
) -> subprocess.CompletedProcess[str]:
    """Wait for the jail to finish, stopping it on abort, stall or budget."""
    observer = _TurnObserver(turn_complete) if turn_complete is not None else None
    try:
        return _watch_until_done(
            capture,
            timeout=timeout,
            abort_event=abort_event,
            observer=observer,
            turn_exit_grace_s=turn_exit_grace_s,
        )
    finally:
        if observer is not None:
            observer.stop()


class _TurnObserver:
    """Run the final-turn probe on its own thread.

    The probe reads files the author controls. The loop that enforces the wall
    clock and abort only looks at the latest answer, so it never waits for them.
    """

    _INTERVAL_S = 1.0

    def __init__(self, probe: Callable[[], bool]) -> None:
        self._probe = probe
        self._stop = threading.Event()
        self.complete = False
        self.error: Exception | None = None
        self._thread = threading.Thread(
            target=self._run, name="zai-core-turn-probe", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.complete = bool(self._probe())
            except Exception as exc:  # noqa: BLE001
                self.error = exc
                return
            self._stop.wait(self._INTERVAL_S)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)


def _watch_until_done(
    capture: BoundedCapture,
    *,
    timeout: float,
    abort_event: threading.Event | None,
    observer: _TurnObserver | None,
    turn_exit_grace_s: float,
) -> subprocess.CompletedProcess[str]:
    process = capture.process
    deadline = time.monotonic() + timeout
    turn_deadline: float | None = None
    while True:
        if abort_event is not None and abort_event.is_set():
            stdout, stderr = _stop_jail(capture)
            return subprocess.CompletedProcess(
                process.args, process.returncode, stdout, stderr
            )
        try:
            if process.poll() is not None:
                stdout, stderr = _drain(capture)
                return subprocess.CompletedProcess(
                    process.args, process.returncode, stdout, stderr
                )
            if observer is not None:
                if observer.error is not None:
                    _stop_jail(capture)
                    raise CompletionProbeError(
                        f"final-turn observation failed: {observer.error}"
                    ) from observer.error
                if not observer.complete:
                    turn_deadline = None
                elif turn_deadline is None:
                    turn_deadline = time.monotonic() + turn_exit_grace_s
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            if turn_deadline is not None:
                grace_remaining = turn_deadline - time.monotonic()
                if grace_remaining <= 0:
                    if process.poll() is not None:
                        continue
                    stdout, stderr = _stop_jail(capture)
                    raise TurnExitStalled(
                        subprocess.CompletedProcess(
                            process.args, process.returncode, stdout, stderr
                        ),
                        turn_exit_grace_s,
                    )
                remaining = min(remaining, grace_remaining)
            stdout, stderr = capture.communicate(min(1.0, remaining))
            return subprocess.CompletedProcess(
                process.args, process.returncode, stdout, stderr
            )
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                if process.poll() is not None:
                    stdout, stderr = _drain(capture)
                    return subprocess.CompletedProcess(
                        process.args, process.returncode, stdout, stderr
                    )
                stdout, stderr = _stop_jail(capture)
                raise subprocess.TimeoutExpired(process.args, timeout, stdout, stderr)


def _processes() -> dict[int, tuple[int, int]]:
    """(parent, start time) of every live process, read from /proc."""
    processes = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit() and (found := _process(int(entry))) is not None:
            processes[int(entry)] = found
    return processes


def _process(pid: int) -> tuple[int, int] | None:
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    # The command name may hold spaces and parentheses; fields follow the last ")".
    fields = stat_line.rpartition(b")")[2].split()
    return int(fields[1]), int(fields[19])


def _kill_descendants(root: int) -> None:
    """SIGKILL every descendant of `root`, an unreaped child of this process.

    Signalling pasta alone leaves bwrap and the author running. A process group
    cannot be used instead: the jail must stay in the caller's group, which the
    workflow engine kills to cancel a turn.

    Each process is stopped as it is found, `root` first, so it cannot fork
    behind the walk, and the walk repeats until it finds nothing new. A child
    `root` forked while it was being ended would lose its parent and outlive the
    jail. `root` stays stopped: the caller ends it. Parent and start time are
    re-read before each signal, so a reused PID is not signalled.
    """
    held: dict[int, int] = {}
    if (found_root := _process(root)) is not None:
        if _signal_if_unchanged(root, found_root[1], signal.SIGSTOP):
            _wait_until_stopped(root)
    try:
        found = True
        while found:
            found = False
            for pid, (parent, started) in _processes().items():
                if pid in held or (parent != root and parent not in held):
                    continue
                if _signal_if_unchanged(pid, started, signal.SIGSTOP, parent):
                    _wait_until_stopped(pid)
                    held[pid] = started
                    found = True
    finally:
        for pid, started in held.items():
            _signal_if_unchanged(pid, started, signal.SIGKILL)


def _wait_until_stopped(pid: int) -> None:
    """Wait for a SIGSTOP to land: until then the process can still fork."""
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            stat_line = Path(f"/proc/{pid}/stat").read_bytes()
        except OSError:
            return
        if stat_line.rpartition(b")")[2].split()[0] in b"TtZX":
            return
        time.sleep(0.001)


def _signal_if_unchanged(
    pid: int, started: int, signum: signal.Signals, parent: int | None = None
) -> bool:
    now = _process(pid)
    if now is None or now[1] != started or parent not in (None, now[0]):
        return False
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        return False
    return True


def _drain(capture: BoundedCapture) -> tuple[str, str]:
    """Collect the output of a child that exited or was signalled.

    Bounded: something that escaped the jail may still hold a pipe open.
    """
    try:
        return capture.communicate(5)
    except subprocess.TimeoutExpired:
        return capture.texts()


def _end_tree(process: subprocess.Popen[bytes]) -> None:
    """SIGKILL everything below `process`, then ask `process` itself to end."""
    _kill_descendants(process.pid)
    process.terminate()
    # It is stopped; the pending SIGTERM is what it wakes to.
    process.send_signal(signal.SIGCONT)


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    """`_stop_jail` for a process whose output goes to files, not to pipes."""
    _end_tree(process)
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        _kill_descendants(process.pid)
        process.kill()
        process.wait()


def _stop_jail(capture: BoundedCapture) -> tuple[str, str]:
    """End the whole jail, then the wrapper, and reap it. Every stop uses this."""
    process = capture.process
    _end_tree(process)
    try:
        return capture.communicate(5)
    except subprocess.TimeoutExpired:
        if process.returncode is None:
            _kill_descendants(process.pid)
        process.kill()
        return _drain(capture)
