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
import threading
from collections.abc import Callable, Iterator
from urllib.parse import urlsplit

from zai_core.errors import ResourceLimitError
from zai_core.netguard import NonPublicHostError, public_addresses

_CONNECT_TIMEOUT_S = 10.0
_HEAD_TIMEOUT_S = 30.0
_MAX_HEAD = 256 * 1024
_CHUNK = 64 * 1024
# Everything one browser may receive, subresources included.
MAX_RECEIVED_BYTES = 200 * 1024 * 1024
_HEAD_END = b"\r\n\r\n"
_REQUEST_LINE = re.compile(rb"([A-Z]+) (\S+) HTTP/1\.[01]")
_DROP_FROM_ANSWER = frozenset(
    {b"connection", b"keep-alive", b"proxy-connection", b"proxy-authenticate"}
)


class BrowserProxy:
    """Context manager; pass `chromium_args` to the browser it should confine."""

    def __init__(self, *, max_bytes: int = MAX_RECEIVED_BYTES) -> None:
        self._max_bytes = max_bytes
        self._received = 0
        # Told once when the budget is used up; no more bytes are passed on.
        self.on_limit: Callable[[ResourceLimitError], None] = lambda _error: None
        self._listener = socket.create_server(("127.0.0.1", 0), backlog=128)
        self._lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._closed = False
        # Hosts refused because they are not public, for error messages.
        self.refused: list[str] = []

    @property
    def port(self) -> int:
        return self._listener.getsockname()[1]

    @property
    def chromium_args(self) -> tuple[str, ...]:
        return (
            f"--proxy-server=http://127.0.0.1:{self.port}",
            # Chromium skips the proxy for loopback and link-local by default.
            "--proxy-bypass-list=<-loopback>",
            # WebRTC would otherwise open its own UDP sockets.
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        )

    def __enter__(self) -> BrowserProxy:
        threading.Thread(
            target=self._accept, name="zai-core-browser-proxy", daemon=True
        ).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        with self._lock:
            self._closed = True
            sockets = [*self._sockets, self._listener]
        for sock in sockets:
            # shutdown() wakes a thread blocked on the socket; close() does not.
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        self._listener.close()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    @contextlib.contextmanager
    def _tracked(self, sock: socket.socket) -> Iterator[socket.socket]:
        with sock:
            with self._lock:
                if self._closed:
                    raise OSError("proxy is closed")
                self._sockets.add(sock)
            try:
                yield sock
            finally:
                with self._lock:
                    self._sockets.discard(sock)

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
            client.settimeout(_HEAD_TIMEOUT_S)
            head, rest = _read_head(client)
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
        failure: OSError | None = None
        for address in addresses:
            try:
                upstream = socket.create_connection((address, port), _CONNECT_TIMEOUT_S)
            except OSError as exc:
                failure = exc
            else:
                upstream.settimeout(None)
                return upstream
        assert failure is not None
        raise failure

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
            with _copying(client, upstream):
                _copy(upstream, client, self._count)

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
            upstream.sendall(b"\r\n".join(request) + _HEAD_END + rest)
            with _copying(client, upstream):
                head, rest = _read_head(upstream)
                while head[9:10] == b"1":  # 100 Continue, 103 Early Hints
                    client.sendall(head + _HEAD_END)
                    head, rest = _read_head(upstream, rest)
                # The browser must not send its next request, perhaps for another
                # host, down this connection.
                answer = [
                    line
                    for line in head.split(b"\r\n")
                    if line.partition(b":")[0].lower() not in _DROP_FROM_ANSWER
                ]
                answer.append(b"Connection: close")
                self._count(len(rest))
                client.sendall(b"\r\n".join(answer) + _HEAD_END + rest)
                _copy(upstream, client, self._count)


def _read_head(sock: socket.socket, data: bytes = b"") -> tuple[bytes, bytes]:
    """Read up to the blank line; return the head and any bytes after it."""
    while _HEAD_END not in data:
        chunk = sock.recv(_CHUNK)
        if not chunk or len(data) > _MAX_HEAD:
            raise OSError("incomplete or oversized HTTP head")
        data += chunk
    head, _, rest = data.partition(_HEAD_END)
    return head, rest


def _copy(
    source: socket.socket,
    target: socket.socket,
    count: Callable[[int], None] | None = None,
) -> None:
    with contextlib.suppress(OSError):
        while chunk := source.recv(_CHUNK):
            if count is not None:
                count(len(chunk))
            target.sendall(chunk)


@contextlib.contextmanager
def _copying(source: socket.socket, target: socket.socket) -> Iterator[None]:
    """Copy source to target alongside the body; when either ends, end both."""

    def close_both() -> None:
        for sock in (source, target):
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def run() -> None:
        _copy(source, target)
        close_both()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield
    finally:
        close_both()
        thread.join()
