"""Broker liveness regressions from task-73.log/task-100.log's zero-byte hangs."""

import json
import socket
import struct
import threading
import time
from pathlib import Path

from test_broker_server import _server
from zai_core.sandbox import client


def _request() -> dict[str, object]:
    return {
        "name": "source.get-slice",
        "arguments": {
            "source_id": "1",
            "offset": 0,
            "limit": 3,
            "external_id": "ext-1",
            "run_id": "run-1",
        },
    }


def test_killed_client_does_not_kill_the_broker_thread(tmp_path: Path) -> None:
    stop = threading.Event()
    with _server(tmp_path) as server:
        thread = threading.Thread(target=server.serve_until, args=(stop,))
        thread.start()
        payload = json.dumps(_request()).encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(server.socket_path))
            client.sendall(struct.pack("!I", len(payload)) + payload)

        time.sleep(0.1)
        assert thread.is_alive()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(str(server.socket_path))
            client.sendall(struct.pack("!I", len(payload)) + payload)
            size = struct.unpack("!I", client.recv(4))[0]
            response = json.loads(client.recv(size))
        assert response["ok"] is True

        stop.set()
        thread.join(timeout=1)

    assert not thread.is_alive()


def test_client_times_out_against_a_bound_but_unserved_socket(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    socket_path = tmp_path / "broker.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(socket_path))
        listener.listen(1)
        monkeypatch.setenv("ZAI_CORE_BROKER_SOCKET", str(socket_path))
        monkeypatch.setenv("ZAI_CORE_BROKER_TIMEOUT_S", "0.1")

        started = time.monotonic()
        result = client.main(["anything"])

    assert result == 3
    assert time.monotonic() - started < 1
    assert capsys.readouterr().err.startswith("broker unavailable: ")
