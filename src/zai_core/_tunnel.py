"""Loopback proxy plumbing shared by the browser proxy and the jail's host proxy.

Standard library only, so the sandbox can use it without the `fetch` extra.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Callable, Iterator, Sequence
from typing import Self

CONNECT_TIMEOUT_S = 10.0
HEAD_TIMEOUT_S = 30.0
HEAD_END = b"\r\n\r\n"
_MAX_HEAD = 256 * 1024
_CHUNK = 64 * 1024


class LoopbackProxy:
    """Listen on host loopback and serve each connection in its own thread."""

    thread_name = "zai-core-proxy"

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0), backlog=128)
        self._lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._closed = False

    @property
    def port(self) -> int:
        return self._listener.getsockname()[1]

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def start(self) -> None:
        threading.Thread(
            target=self._accept, name=self.thread_name, daemon=True
        ).start()

    def stop(self) -> None:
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

    def _serve(self, client: socket.socket) -> None:
        raise NotImplementedError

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


def connect_any(addresses: Sequence[str], port: int) -> socket.socket:
    """Connect to the first address that answers."""
    failure = OSError("no address to connect to")
    for address in addresses:
        try:
            upstream = socket.create_connection((address, port), CONNECT_TIMEOUT_S)
        except OSError as exc:
            failure = exc
        else:
            upstream.settimeout(None)
            return upstream
    raise failure


def read_head(sock: socket.socket, data: bytes = b"") -> tuple[bytes, bytes]:
    """Read up to the blank line; return the head and any bytes after it."""
    while HEAD_END not in data:
        chunk = sock.recv(_CHUNK)
        if not chunk or len(data) > _MAX_HEAD:
            raise OSError("incomplete or oversized HTTP head")
        data += chunk
    head, _, rest = data.partition(HEAD_END)
    return head, rest


def copy(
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
def copying(source: socket.socket, target: socket.socket) -> Iterator[None]:
    """Copy source to target alongside the body; when either ends, end both."""

    def close_both() -> None:
        for sock in (source, target):
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def run() -> None:
        copy(source, target)
        close_both()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield
    finally:
        close_both()
        thread.join()
