import json
import socket
import struct
import threading
from pathlib import Path

from zai_core.sandbox.broker import BrokerContext, CapabilityBroker
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.jail import AgentExecutionPolicy


def _server(tmp_path: Path, *, max_bytes: int = 128) -> BrokerServer:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset({"source.get-slice"}),
        max_broker_calls=3,
        max_result_bytes=max_bytes,
        max_cumulative_result_bytes=max_bytes * 2,
        max_wall_time_s=10,
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset({"1"}), tmp_path / "output"
        ),
        policy=policy,
        capabilities={
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "a bounded source"[offset : offset + limit],
                "truncated": offset + limit < len("a bounded source"),
                "nextOffset": offset + limit,
            }
        },
    )
    return BrokerServer(
        broker, tmp_path / "broker.sock", max_message_bytes=max_bytes + 128
    )


def _call(
    server: BrokerServer, request: dict[str, object]
) -> tuple[dict[str, object], int]:
    worker = threading.Thread(target=server.serve_once)
    worker.start()
    payload = json.dumps(request).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(str(server.socket_path))
        client.sendall(struct.pack("!I", len(payload)) + payload)
        size = struct.unpack("!I", client.recv(4))[0]
        response = json.loads(client.recv(size))
    worker.join(timeout=1)
    assert not worker.is_alive()
    return response, size


def test_socket_broker_returns_bounded_reply_and_denies_foreign_scope(
    tmp_path: Path,
) -> None:
    with _server(tmp_path) as server:
        allowed, allowed_size = _call(
            server,
            {
                "name": "source.get-slice",
                "arguments": {
                    "source_id": "1",
                    "offset": 0,
                    "limit": 3,
                    "external_id": "ext-1",
                    "run_id": "run-1",
                },
            },
        )
        denied, denied_size = _call(
            server,
            {
                "name": "source.get-slice",
                "arguments": {
                    "source_id": "1",
                    "offset": 0,
                    "limit": 3,
                    "external_id": "other",
                    "run_id": "run-1",
                },
            },
        )

    assert allowed == {
        "ok": True,
        "result": {
            "sourceId": "1",
            "offset": 0,
            "text": "a b",
            "truncated": True,
            "nextOffset": 3,
        },
        "budgetRemaining": {"calls": 2, "bytes": 184},
    }
    assert denied["ok"] is False
    assert allowed_size <= 256
    assert denied_size <= 256


def test_socket_broker_caps_oversized_response(tmp_path: Path) -> None:
    with _server(tmp_path, max_bytes=24) as server:
        server.max_message_bytes = 24
        response, size = _call(
            server,
            {
                "name": "source.get-slice",
                "arguments": {
                    "source_id": "1",
                    "offset": 0,
                    "limit": 3,
                    "external_id": "ext-1",
                    "run_id": "run-1",
                },
            },
        )

    assert size <= 24
    assert response["ok"] is False


def test_broker_survives_handler_exception_without_leaking_detail(
    tmp_path: Path,
) -> None:
    # A red deterministic gate raises inside _run_gate; the broker must reply with a
    # generic error and keep serving, never crash the thread (which would hang the
    # jailed author) or leak internal paths to the confined process.
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset({"gate.run-deterministic"}),
        max_broker_calls=3,
        max_result_bytes=256,
        max_cumulative_result_bytes=512,
        max_wall_time_s=10,
    )

    def boom(*_args: object) -> dict[str, object]:
        raise RuntimeError("gate blew up leaking /home/user/projects/secret path")

    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset({"1"}), tmp_path / "output"
        ),
        policy=policy,
        capabilities={"gate.run-deterministic": boom},
    )
    with BrokerServer(broker, tmp_path / "broker.sock") as server:
        response, _ = _call(
            server,
            {
                "name": "gate.run-deterministic",
                "arguments": {"external_id": "ext-1", "run_id": "run-1"},
            },
        )

    assert response == {"ok": False, "error": "internal broker error"}


def test_broker_server_times_out_a_silent_client(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server.connection_timeout_s = 0.2
    with server:
        worker = threading.Thread(target=server.serve_once)
        worker.start()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(server.socket_path))
            worker.join(timeout=1)
    assert not worker.is_alive()
