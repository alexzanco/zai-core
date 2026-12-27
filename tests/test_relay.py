"""The credential relay, against a local fake upstream (no network, no model)."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import logging
import os
import socket
import socketserver
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from zai_core.sandbox.jail import PolicyError
from zai_core.sandbox.relay import (
    OAUTH_BETA,
    CredentialRelay,
    CredentialSpec,
    RelayCredential,
    load_credential,
)

REAL_KEY = "sk-ant-canary-REAL-KEY-91c2"
REAL_TOKEN = "sk-ant-oat-canary-REAL-TOKEN-77d1"


class FakeUpstream:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.release_stream = threading.Event()
        self.mode = "json"
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def _serve(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length)
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                if outer.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "https://evil.example/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif outer.mode == "sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self._chunk(b"event: first\n\n")
                    outer.release_stream.wait(10)
                    self._chunk(b"event: last\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    payload = json.dumps({"ok": True}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

            def _chunk(self, data: bytes) -> None:
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            do_GET = do_POST = _serve  # noqa: N815

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            request_queue_size = 128

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.release_stream.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream() -> Iterator[FakeUpstream]:
    fake = FakeUpstream()
    yield fake
    fake.close()


def _start(upstream: FakeUpstream, kind: str, **kwargs: object):
    secret = REAL_KEY if kind == "anthropic-api-key" else REAL_TOKEN
    relay = CredentialRelay(
        RelayCredential(kind, secret), _upstream=upstream.url, **kwargs
    )
    port, run_secret = relay.start()
    return relay, port, run_secret


def _call(port, method, path, *, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def test_refuses_without_or_with_wrong_secret_and_never_reaches_upstream(upstream):
    relay, port, secret = _start(upstream, "anthropic-api-key")
    try:
        assert _call(port, "GET", "/v1/models")[0] == 403
        wrong = {"Authorization": "Bearer nope"}
        assert _call(port, "GET", "/v1/models", headers=wrong)[0] == 403
        # The real credential is not an acceptable presented secret either.
        real = {"x-api-key": REAL_KEY}
        assert _call(port, "GET", "/v1/models", headers=real)[0] == 403
        assert upstream.requests == []
    finally:
        relay.stop()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/complete"),
        ("GET", "/v1/messages"),
        ("POST", "/v1/models"),
        ("POST", "/v1/messages/batches"),
        ("GET", "/v1/organizations"),
        ("GET", "/v1/models/../organizations"),
        ("GET", "/v1/models//x"),
        ("POST", "/v1/messages/"),
        ("GET", "/"),
        ("POST", "http://evil.example/v1/messages"),
        ("DELETE", "/v1/messages"),
        ("CONNECT", "evil.example:443"),
    ],
)
def test_only_the_listed_paths_and_methods(upstream, method, path):
    relay, port, secret = _start(upstream, "anthropic-api-key")
    try:
        status, _ = _call(
            port, method, path, headers={"Authorization": f"Bearer {secret}"}, body=None
        )
        assert status == 403
        assert upstream.requests == []
    finally:
        relay.stop()


def test_api_key_is_injected_and_client_credentials_are_dropped(upstream):
    relay, port, secret = _start(upstream, "anthropic-api-key")
    try:
        status, body = _call(
            port,
            "POST",
            "/v1/messages?beta=true",
            headers={
                "Authorization": f"Bearer {secret}",
                "x-api-key": secret,
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "interleaved-thinking-2025-05-14",
                "User-Agent": "claude-cli/9.9.9",
                "x-app": "cli",
                "Cookie": "session=abc",
                "X-Forwarded-For": "1.2.3.4",
                "Content-Type": "application/json",
            },
            body=b'{"model":"m"}',
        )
        assert status == 200 and json.loads(body) == {"ok": True}
        (seen,) = upstream.requests
        headers = seen["headers"]
        assert seen["path"] == "/v1/messages?beta=true"
        assert seen["body"] == b'{"model":"m"}'
        assert headers["x-api-key"] == REAL_KEY
        assert "authorization" not in headers
        assert headers["anthropic-beta"] == "interleaved-thinking-2025-05-14"
        assert headers["anthropic-version"] == "2023-06-01"
        assert headers["user-agent"] == "claude-cli/9.9.9"
        assert headers["x-app"] == "cli"
        assert "cookie" not in headers and "x-forwarded-for" not in headers
        assert secret not in json.dumps(headers)
    finally:
        relay.stop()


def test_setup_token_is_injected_as_bearer_with_the_oauth_beta(upstream):
    relay, port, secret = _start(upstream, "claude-setup-token")
    try:
        _call(
            port,
            "POST",
            "/v1/messages/count_tokens",
            headers={
                "Authorization": f"Bearer {secret}",
                "anthropic-beta": "a-beta,b-beta",
            },
            body=b"{}",
        )
        _call(port, "GET", "/v1/models?limit=1000", headers={"x-api-key": secret})
        first, second = upstream.requests
        assert first["headers"]["authorization"] == f"Bearer {REAL_TOKEN}"
        assert first["headers"]["anthropic-beta"] == f"a-beta,b-beta,{OAUTH_BETA}"
        assert "x-api-key" not in first["headers"]
        assert second["headers"]["anthropic-beta"] == OAUTH_BETA
        assert second["path"] == "/v1/models?limit=1000"
    finally:
        relay.stop()


def test_streaming_is_not_buffered(upstream):
    upstream.mode = "sse"
    relay, port, secret = _start(upstream, "anthropic-api-key")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(
            "POST", "/v1/messages", b"{}", {"Authorization": f"Bearer {secret}"}
        )
        response = conn.getresponse()
        assert response.status == 200
        # The first event arrives while the upstream is still holding the rest.
        assert response.fp.readline() == b"event: first\n"
        assert not upstream.release_stream.is_set()
        upstream.release_stream.set()
        assert b"event: last" in response.read()
    finally:
        conn.close()
        relay.stop()


def test_body_is_capped_and_chunked_requests_are_refused(upstream):
    relay, port, secret = _start(upstream, "anthropic-api-key", max_body=16)
    try:
        auth = {"Authorization": f"Bearer {secret}"}
        assert (
            _call(port, "POST", "/v1/messages", headers=auth, body=b"x" * 17)[0] == 413
        )
        assert (
            _call(port, "POST", "/v1/messages", headers=auth, body=b"x" * 16)[0] == 200
        )
        # One write: the relay answers 411 from the headers and closes, so a
        # client that streams the body after the headers can hit a broken pipe.
        request = (
            "POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {secret}\r\n"
            "Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n"
        ).encode()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(request)
            status_line = sock.makefile("rb").readline()
        assert status_line.split()[1] == b"411"
        assert len(upstream.requests) == 1
    finally:
        relay.stop()


def test_upstream_redirect_is_not_followed_or_passed_on(upstream):
    upstream.mode = "redirect"
    relay, port, secret = _start(upstream, "anthropic-api-key")
    try:
        status, body = _call(
            port, "GET", "/v1/models", headers={"Authorization": f"Bearer {secret}"}
        )
        assert status == 502 and b"evil.example" not in body
    finally:
        relay.stop()


def test_unreachable_upstream_is_a_502_without_detail():
    relay = CredentialRelay(
        RelayCredential("anthropic-api-key", REAL_KEY), _upstream="http://127.0.0.1:9"
    )
    port, secret = relay.start()
    try:
        status, body = _call(
            port, "GET", "/v1/models", headers={"Authorization": f"Bearer {secret}"}
        )
        assert status == 502 and REAL_KEY.encode() not in body
    finally:
        relay.stop()


def test_secrets_are_never_logged_or_repr_ed(upstream, caplog):
    caplog.set_level(logging.DEBUG, logger="zai_core.relay")
    relay, port, secret = _start(upstream, "claude-setup-token")
    try:
        _call(port, "GET", "/v1/models", headers={"Authorization": f"Bearer {secret}"})
        _call(
            port, "GET", "/v1/models", headers={"Authorization": "Bearer wrong-secret"}
        )
        _call(port, "POST", "/v1/other", headers={"Authorization": f"Bearer {secret}"})
    finally:
        relay.stop()
    text = caplog.text + repr(relay.credential)
    assert text.count("relay") >= 3
    for canary in (secret, REAL_TOKEN, "wrong-secret"):
        assert canary not in text


def test_each_run_gets_a_fresh_secret_and_stop_closes_the_port(upstream):
    first, port1, secret1 = _start(upstream, "anthropic-api-key")
    second, _port2, secret2 = _start(upstream, "anthropic-api-key")
    assert secret1 != secret2 and len(secret1) >= 40
    first.stop()
    second.stop()
    with pytest.raises(OSError):
        http.client.HTTPConnection("127.0.0.1", port1, timeout=2).request("GET", "/")


def test_production_upstream_is_fixed_to_anthropic():
    from zai_core.sandbox import relay

    assert relay.UPSTREAM == "https://api.anthropic.com"
    default = CredentialRelay(RelayCredential("anthropic-api-key", "k"))
    connection = default.connect()
    assert (connection.host, connection.port) == ("api.anthropic.com", 443)


def _cred_file(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / "cred"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_load_credential_checks_the_file(tmp_path):
    spec = lambda p: CredentialSpec("anthropic-api-key", p)  # noqa: E731
    ok = _cred_file(tmp_path, f"{REAL_KEY}\n")
    assert load_credential(spec(ok)).secret == REAL_KEY
    with pytest.raises(PolicyError, match="group/other"):
        load_credential(spec(_cred_file(tmp_path, REAL_KEY, 0o640)))
    link = tmp_path / "link"
    link.symlink_to(ok)
    with pytest.raises(PolicyError, match="non-symlink"):
        load_credential(spec(link))
    with pytest.raises(PolicyError, match="one token"):
        load_credential(spec(_cred_file(tmp_path, "a\nb\n")))
    with pytest.raises(PolicyError, match="one token"):
        load_credential(spec(_cred_file(tmp_path, "\n")))
    with pytest.raises(PolicyError, match="unavailable"):
        load_credential(spec(tmp_path / "missing"))
    assert os.geteuid() == ok.stat().st_uid


def test_credential_spec_parsing():
    spec = CredentialSpec.parse({"kind": "claude-setup-token", "path": "/x"})
    assert spec.as_policy() == {"kind": "claude-setup-token", "path": "/x"}
    assert CredentialSpec.parse_flag("anthropic-api-key:/k").path == Path("/k")
    for bad in (
        {"kind": "password", "path": "/x"},
        {"kind": "anthropic-api-key"},
        {"kind": "anthropic-api-key", "path": "/x", "extra": 1},
        "anthropic-api-key",
    ):
        with pytest.raises(PolicyError):
            CredentialSpec.parse(bad)
    with pytest.raises(PolicyError):
        CredentialSpec.parse_flag("no-colon")


def _headers(relay: CredentialRelay, length: int) -> bytes:
    return (
        "POST /v1/messages HTTP/1.1\r\nHost: relay\r\n"
        f"Authorization: Bearer {relay.secret}\r\n"
        f"Content-Length: {length}\r\nConnection: close\r\n\r\n"
    ).encode()


def _status(peer: socket.socket) -> bytes:
    with peer.makefile("rb") as reply:
        return reply.read()


def _post(port: int, relay: CredentialRelay, body: bytes = b"{}") -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as peer:
        peer.sendall(_headers(relay, len(body)) + body)
        return _status(peer)


@contextlib.contextmanager
def _limited(upstream_url: str, **limits: int) -> Iterator[tuple[int, CredentialRelay]]:
    relay = CredentialRelay(
        RelayCredential("anthropic-api-key", REAL_KEY),
        _upstream=upstream_url,
        **limits,
    )
    port, _ = relay.start()
    try:
        yield port, relay
    finally:
        relay.stop()


def _wait_until_taken(relay: CredentialRelay) -> None:
    deadline = time.monotonic() + 5
    while relay.in_flight == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert relay.in_flight == 1


@pytest.mark.parametrize(
    "limits,held,refused",
    [({"max_requests": 1}, 2, 2), ({"max_buffered": 1000}, 900, 101)],
    ids=["requests", "buffered bytes"],
)
def test_a_request_beyond_a_limit_is_refused_until_there_is_room(
    upstream, limits, held, refused
) -> None:
    url = upstream.url
    with _limited(url, **limits) as (port, relay):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as stalled:
            stalled.sendall(_headers(relay, held) + b"x")  # the rest comes later
            _wait_until_taken(relay)
            answer = _post(port, relay, b"y" * refused)
            assert answer.startswith(b"HTTP/1.1 503 ")
            error = json.loads(answer.partition(b"\r\n\r\n")[2])["error"]
            assert error["type"] == "overloaded_error"
            assert "too many requests" in error["message"]
            assert upstream.requests == []
            stalled.sendall(b"x" * (held - 1))
            assert _status(stalled).startswith(b"HTTP/1.1 200 ")
        assert _post(port, relay, b"y" * refused).startswith(b"HTTP/1.1 200 ")
        assert relay.in_flight == 0


def test_a_body_is_released_once_it_has_been_sent_upstream(upstream) -> None:
    url = upstream.url
    upstream.mode = "sse"  # the answer stays open until the test lets it end
    with _limited(url, max_buffered=1000) as (port, relay):
        answers: list[bytes] = []
        threads = [
            threading.Thread(
                target=lambda: answers.append(_post(port, relay, b"z" * 900))
            )
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
            deadline = time.monotonic() + 5
            while len(upstream.requests) < 1 + threads.index(thread):
                assert time.monotonic() < deadline
                time.sleep(0.01)
        upstream.release_stream.set()
        for thread in threads:
            thread.join(10)
    assert [a[:13] for a in answers] == [b"HTTP/1.1 200 "] * 2


def test_as_many_parallel_requests_as_a_cli_sends_are_all_served(upstream) -> None:
    url = upstream.url
    upstream.mode = "sse"
    # Claude Code runs up to 64 subagents at once by default.
    with _limited(url) as (port, relay):
        answers: list[bytes] = []
        threads = [
            threading.Thread(
                target=lambda: answers.append(_post(port, relay, b"z" * 100_000))
            )
            for _ in range(64)
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 30
        while len(upstream.requests) < 64 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert relay.in_flight == 64  # all open at the same moment
        upstream.release_stream.set()
        for thread in threads:
            thread.join(20)
    assert [a[:13] for a in answers] == [b"HTTP/1.1 200 "] * 64
