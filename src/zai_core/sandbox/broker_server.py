"""Unix-socket transport for a stage-scoped :class:`CapabilityBroker`."""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from zai_core.sandbox.broker import BrokerDenied, CapabilityBroker


class BrokerProtocolError(ValueError):
    """Raised for malformed or over-large broker transport messages."""


class BrokerServer:
    """Serve one bounded JSON request per Unix-socket connection.

    The socket is intentionally a narrow transport adapter: authorization and
    call/result budgets remain owned by ``CapabilityBroker``.  Responses are
    also capped here so a malformed backend cannot turn the socket into an
    unbounded output channel.
    """

    def __init__(
        self,
        broker: CapabilityBroker,
        socket_path: Path,
        *,
        max_message_bytes: int | None = None,
        max_request_bytes: int = 64 * 1024,
        connection_timeout_s: float = 5.0,
    ) -> None:
        self.broker = broker
        self.socket_path = socket_path
        # The capability payload is metered by the policy.  The transport also
        # carries its fixed response envelope and budget balance, so it gets a
        # small separate allowance rather than turning a valid payload red.
        self.max_message_bytes = (
            max_message_bytes or broker.policy.max_result_bytes + 128
        )
        if self.max_message_bytes < len(b'{"ok":false}'):
            raise ValueError("max_message_bytes must allow a denial response")
        if max_request_bytes < 1:
            raise ValueError("max_request_bytes must be positive")
        if connection_timeout_s <= 0:
            raise ValueError("connection_timeout_s must be positive")
        self.max_request_bytes = max_request_bytes
        self.connection_timeout_s = connection_timeout_s
        self._listener: socket.socket | None = None

    def start(self) -> None:
        """Create a private Unix socket, replacing only a stale socket file."""
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists() or self.socket_path.is_symlink():
            if not self.socket_path.is_socket():
                raise BrokerProtocolError(
                    f"broker socket path is not a socket: {self.socket_path}"
                )
            self.socket_path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        listener.listen(1)
        self._listener = listener

    def close(self) -> None:
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        if self.socket_path.is_socket():
            self.socket_path.unlink()

    def __enter__(self) -> BrokerServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def serve_once(self) -> None:
        """Handle exactly one connection; suitable for a stage-owned loop."""
        if self._listener is None:
            raise RuntimeError("broker server has not been started")
        connection, _ = self._listener.accept()
        with connection:
            connection.settimeout(self.connection_timeout_s)
            try:
                try:
                    request = self._read_json(connection)
                    if not isinstance(request, Mapping):
                        raise BrokerProtocolError("broker request must be an object")
                    response: Mapping[str, Any] = {
                        "ok": True,
                        "result": self.broker.dispatch(request),
                        "budgetRemaining": self.broker.budget_remaining(),
                    }
                except (
                    BrokerDenied,
                    BrokerProtocolError,
                    UnicodeDecodeError,
                    json.JSONDecodeError,
                ) as exc:
                    response = {
                        "ok": False,
                        "error": str(exc),
                        "budgetRemaining": self.broker.budget_remaining(),
                    }
                except TimeoutError:
                    response = {"ok": False, "error": "broker request timed out"}
                except Exception:  # noqa: BLE001
                    # Defence in depth: a handler must never crash the broker thread and
                    # leave the jailed author hanging. Return a generic error;
                    # no internal detail leaks to the confined process.
                    response = {"ok": False, "error": "internal broker error"}
                self._write_json(connection, response)
            except OSError:
                # The peer died before it could receive a reply.
                return

    def serve_until(self, stop: threading.Event) -> None:
        """Serve requests until the stage supervisor asks this server to stop."""
        if self._listener is None:
            raise RuntimeError("broker server has not been started")
        self._listener.settimeout(0.1)
        while not stop.is_set():
            try:
                self.serve_once()
            except TimeoutError:
                continue
            except OSError:
                if self._listener is None or stop.is_set():
                    return
                continue

    def _read_json(self, connection: socket.socket) -> object:
        size = struct.unpack("!I", self._read_exact(connection, 4))[0]
        if size > self.max_request_bytes:
            raise BrokerProtocolError("broker request exceeds byte budget")
        return json.loads(self._read_exact(connection, size).decode("utf-8"))

    def _write_json(self, connection: socket.socket, value: Mapping[str, Any]) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
        if len(payload) > self.max_message_bytes:
            payload = b'{"ok":false,"error":"broker response exceeds byte budget"}'
        if len(payload) > self.max_message_bytes:
            payload = b'{"ok":false}'
        connection.sendall(struct.pack("!I", len(payload)) + payload)

    @staticmethod
    def _read_exact(connection: socket.socket, size: int) -> bytes:
        parts: list[bytes] = []
        remaining = size
        while remaining:
            chunk = connection.recv(remaining)
            if not chunk:
                raise BrokerProtocolError("unexpected end of broker request")
            parts.append(chunk)
            remaining -= len(chunk)
        return b"".join(parts)
