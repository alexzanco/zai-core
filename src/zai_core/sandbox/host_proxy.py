"""The one way out of an `allowlist` jail: a tunnel to named hosts only.

The jail has no route and no DNS. pasta forwards one loopback port to this proxy,
which runs in the supervisor's process, and the jailed CLI finds it through
`HTTPS_PROXY`. The proxy accepts `CONNECT host:443`, compares the host name with
the policy's list, and only then resolves it: a name that is not listed never
reaches a resolver, so it can't carry data out. It connects to the address that
`zai_core.netguard` checked.

It never opens the TLS inside the tunnel, so a run's own login stays between the
CLI and its vendor. That also sets the limit of the protection: what happens
inside an allowed host's connection is invisible here.
"""

from __future__ import annotations

import contextlib
import re
import socket
import threading
from collections.abc import Iterable

from zai_core._tunnel import (
    HEAD_TIMEOUT_S,
    LoopbackProxy,
    connect_any,
    copy,
    copying,
    read_head,
)
from zai_core.netguard import NonPublicHostError, public_addresses

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# At least two labels, the last one not a number: no `*.com`, no IP address.
_NAME = re.compile(rf"(?:{_LABEL}\.)+(?!\d+\Z){_LABEL}")
_CONNECT = re.compile(rb"CONNECT ([^\s:]{1,254}):(\d{1,5}) HTTP/1\.[01]")
# The jailed program chooses how many connections and names it tries.
_MAX_CONNECTIONS = 128
_MAX_REFUSED = 50


def parse_allowed_hosts(value: object) -> tuple[str, ...]:
    """Check a policy's host list: `api.example.com` or `*.example.com`.

    A wildcard covers every name below the domain, not the domain itself.
    """
    if not isinstance(value, list | tuple):
        raise ValueError("the allowed hosts must be a list")
    hosts = []
    for entry in value:
        name = entry.lower() if isinstance(entry, str) else ""
        if len(name) > 253 or not _NAME.fullmatch(name.removeprefix("*.")):
            raise ValueError(
                f"not a host name or *.domain: {entry!r} (no scheme, port, path "
                "or IP address)"
            )
        hosts.append(name)
    return tuple(dict.fromkeys(hosts))


def host_allowed(host: str, allowed: Iterable[str]) -> bool:
    return any(
        host.endswith(entry[1:]) if entry.startswith("*.") else host == entry
        for entry in allowed
    )


def proxy_env(port: int) -> tuple[tuple[str, str], ...]:
    """What the jailed CLI needs to use the proxy, and to skip it on loopback."""
    url = f"http://127.0.0.1:{port}"
    local = "127.0.0.1,localhost,::1"
    return (
        ("HTTPS_PROXY", url),
        ("https_proxy", url),
        ("NO_PROXY", local),
        ("no_proxy", local),
    )


class HostProxy(LoopbackProxy):
    """Tunnel to the allowed hosts on port 443; refuse and record the rest."""

    thread_name = "zai-core-host-proxy"

    def __init__(self, allowed: Iterable[str]) -> None:
        super().__init__()
        self._allowed = parse_allowed_hosts(tuple(allowed))
        self._slots = threading.BoundedSemaphore(_MAX_CONNECTIONS)
        # `host:port` of each refused destination, for the run's result.
        self.refused: list[str] = []

    def _refuse(self, client: socket.socket, destination: str) -> None:
        with self._lock:
            if destination not in self.refused and len(self.refused) < _MAX_REFUSED:
                self.refused.append(destination)
        _answer(client, b"403 Forbidden")

    def _serve(self, client: socket.socket) -> None:
        if not self._slots.acquire(blocking=False):
            client.close()
            return
        try:
            # Any malformed input or broken connection just ends this connection.
            with contextlib.suppress(OSError, ValueError), self._tracked(client):
                client.settimeout(HEAD_TIMEOUT_S)
                head, rest = read_head(client)
                client.settimeout(None)
                self._tunnel(client, head.partition(b"\r\n")[0], rest)
        finally:
            self._slots.release()

    def _tunnel(self, client: socket.socket, line: bytes, rest: bytes) -> None:
        match = _CONNECT.fullmatch(line)
        if match is None:
            self._refuse(client, "(not a CONNECT request)")
            return
        host = match[1].decode("ascii", "replace").lower().removesuffix(".")
        port = int(match[2])
        if not _NAME.fullmatch(host):
            # An IP address, or text the jailed program made up.
            self._refuse(client, "(not a host name)")
            return
        if port != 443 or not host_allowed(host, self._allowed):
            self._refuse(client, f"{host}:{port}")
            return
        try:
            upstream = connect_any(public_addresses(host, port), port)
        except NonPublicHostError:
            self._refuse(client, f"{host}:{port} (not a public address)")
            return
        except OSError:
            _answer(client, b"502 Bad Gateway")
            return
        with self._tracked(upstream):
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            upstream.sendall(rest)
            with copying(client, upstream):
                copy(upstream, client)


def _answer(client: socket.socket, status: bytes) -> None:
    client.sendall(
        b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    )
