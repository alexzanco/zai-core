"""Local forwarding proxy that keeps a browser on public hosts.

Chromium resolves names and follows redirects itself, and a request handler only
sees the first URL of a redirect chain. So every connection the browser makes
(navigation, redirect hop, subresource, WebSocket) goes through this proxy, which
resolves the host with `zai_core.netguard` and connects to the address that
passed. HTTPS and WebSocket traffic is tunnelled untouched: TLS stays between the
browser and the site.

It listens on loopback for the life of one browser and reaches nothing that is
not public, so it gives another local process no access it did not have.
"""

from __future__ import annotations

import contextlib
import re
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from zai_core._tunnel import (
    HEAD_END,
    HEAD_TIMEOUT_S,
    LoopbackProxy,
    connect_any,
    copy,
    copying,
    read_head,
)
from zai_core.errors import ResourceLimitError
from zai_core.netguard import NonPublicHostError, public_addresses

# Everything one browser may receive, subresources included.
MAX_RECEIVED_BYTES = 200 * 1024 * 1024
_REQUEST_LINE = re.compile(rb"([A-Z]+) (\S+) HTTP/1\.[01]")
_DROP_FROM_ANSWER = frozenset(
    {b"connection", b"keep-alive", b"proxy-connection", b"proxy-authenticate"}
)


class BrowserProxy(LoopbackProxy):
    """Context manager; pass `chromium_args` to the browser it should confine."""

    thread_name = "zai-core-browser-proxy"

    def __init__(self, *, max_bytes: int = MAX_RECEIVED_BYTES) -> None:
        super().__init__()
        self._max_bytes = max_bytes
        self._received = 0
        # Told once when the budget is used up; no more bytes are passed on.
        self.on_limit: Callable[[ResourceLimitError], None] = lambda _error: None
        # Hosts refused because they are not public, for error messages.
        self.refused: list[str] = []

    @property
    def chromium_args(self) -> tuple[str, ...]:
        return (
            f"--proxy-server=http://127.0.0.1:{self.port}",
            # Chromium skips the proxy for loopback and link-local by default.
            "--proxy-bypass-list=<-loopback>",
            # WebRTC would otherwise open its own UDP sockets.
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        )

    def _count(self, size: int) -> None:
        with self._lock:
            self._received += size
            received = self._received
        if received > self._max_bytes:
            if received - size <= self._max_bytes:
                self.on_limit(
                    ResourceLimitError(
                        "fetch-byte-limit-exceeded",
                        f"The browser received more than {self._max_bytes} bytes.",
                        {"allowed_bytes": self._max_bytes},
                    )
                )
            raise OSError("the browser used up its byte budget")

    def _serve(self, client: socket.socket) -> None:
        # Any malformed input or broken connection just ends this connection.
        with contextlib.suppress(OSError, ValueError), self._tracked(client):
            client.settimeout(HEAD_TIMEOUT_S)
            head, rest = read_head(client)
            client.settimeout(None)
            line, *headers = head.split(b"\r\n")
            match = _REQUEST_LINE.fullmatch(line)
            if match is None:
                return
            method, target = match.group(1), match.group(2).decode("ascii")
            if method == b"CONNECT":
                self._tunnel(client, target, rest)
            else:
                self._forward(client, method, target, headers, rest)

    def _connect(self, host: str, port: int) -> socket.socket:
        """Connect to an address that passed the public-host check."""
        try:
            addresses = public_addresses(host, port)
        except NonPublicHostError:
            if host not in self.refused:
                self.refused.append(host)
            raise
        return connect_any(addresses, port)

    def _tunnel(self, client: socket.socket, target: str, rest: bytes) -> None:
        url = urlsplit(f"//{target}")
        try:
            upstream = self._connect(url.hostname or "", url.port or 443)
        except (OSError, ValueError) as exc:
            status = (
                b"403 Forbidden"
                if isinstance(exc, NonPublicHostError)
                else b"502 Bad Gateway"
            )
            client.sendall(
                b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\n"
                b"Connection: close\r\n\r\n"
            )
            return
        with self._tracked(upstream):
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            upstream.sendall(rest)
            with copying(client, upstream):
                copy(upstream, client, self._count)

    def _forward(
        self,
        client: socket.socket,
        method: bytes,
        target: str,
        headers: list[bytes],
        rest: bytes,
    ) -> None:
        """Forward one plain-HTTP request and its answer.

        A refused or unreachable host gets no answer, because the browser would
        show a proxy's own error page as if the site had sent it.
        """
        url = urlsplit(target)
        if url.scheme != "http" or not url.hostname:
            return
        path = target[len("http://") + len(url.netloc) :]
        if not path.startswith("/"):
            path = "/" + path
        with self._tracked(self._connect(url.hostname, url.port or 80)) as upstream:
            request = [method + b" " + path.encode("ascii") + b" HTTP/1.1"]
            for header in headers:
                name, _, value = header.partition(b":")
                if name.lower() == b"proxy-connection":
                    header = b"Connection:" + value
                request.append(header)
            upstream.sendall(b"\r\n".join(request) + HEAD_END + rest)
            with copying(client, upstream):
                head, rest = read_head(upstream)
                while head[9:10] == b"1":  # 100 Continue, 103 Early Hints
                    client.sendall(head + HEAD_END)
                    head, rest = read_head(upstream, rest)
                # The browser must not send its next request, perhaps for another
                # host, down this connection.
                answer = [
                    line
                    for line in head.split(b"\r\n")
                    if line.partition(b":")[0].lower() not in _DROP_FROM_ANSWER
                ]
                answer.append(b"Connection: close")
                self._count(len(rest))
                client.sendall(b"\r\n".join(answer) + HEAD_END + rest)
                copy(upstream, client, self._count)
