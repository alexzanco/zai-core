from __future__ import annotations

import socket
import ssl
from dataclasses import dataclass

import httpx
import pytest

from zai_core.fetch import ProbeAnswer, ProbeUnanswered, probe_url


@dataclass
class _Response:
    status_code: int
    url: str = "https://example.test/final"

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Client:
    def __init__(self, head: _Response | Exception, get: _Response | Exception):
        self.head_result = head
        self.get_result = get
        self.methods: list[str] = []
        self.range_header: str | None = None
        self.options: dict[str, object] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def head(self, _url: str):
        self.methods.append("HEAD")
        if isinstance(self.head_result, Exception):
            raise self.head_result
        return self.head_result

    def stream(self, method: str, _url: str, *, headers: dict[str, str]):
        self.methods.append(method)
        self.range_header = headers.get("Range")
        if isinstance(self.get_result, Exception):
            raise self.get_result
        return self.get_result


def _install(monkeypatch, client: _Client) -> None:
    def make_client(**kwargs):
        client.options = kwargs
        return client

    monkeypatch.setattr(httpx, "Client", make_client)


def _with_cause(error: Exception, cause: BaseException) -> Exception:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize("status", [200, 404])
def test_head_answer_does_not_get(monkeypatch, status: int) -> None:
    client = _Client(_Response(status), _Response(200))
    _install(monkeypatch, client)

    answer = probe_url("https://example.test")

    assert answer == ProbeAnswer(status, "https://example.test/final")
    assert client.methods == ["HEAD"]
    assert client.options["follow_redirects"] is True


def test_declined_head_uses_ranged_get(monkeypatch) -> None:
    client = _Client(_Response(405), _Response(206))
    _install(monkeypatch, client)

    assert probe_url("https://example.test").status_code == 206
    assert client.methods == ["HEAD", "GET"]
    assert client.range_header == "bytes=0-0"


def test_reset_head_uses_ranged_get(monkeypatch) -> None:
    reset = _with_cause(
        httpx.RemoteProtocolError("reset"), ConnectionResetError("reset")
    )
    client = _Client(reset, _Response(200))
    _install(monkeypatch, client)

    assert probe_url("https://example.test").status_code == 200
    assert client.methods == ["HEAD", "GET"]


@pytest.mark.parametrize(
    "cause", [socket.gaierror("missing"), ssl.SSLCertVerificationError("invalid")]
)
def test_connect_failure_preserves_root_cause(monkeypatch, cause: OSError) -> None:
    client = _Client(_with_cause(httpx.ConnectError("failed"), cause), _Response(200))
    _install(monkeypatch, client)

    with pytest.raises(ProbeUnanswered) as raised:
        probe_url("https://example.test")

    assert raised.value.connected is False
    assert raised.value.__cause__ is cause
    assert client.methods == ["HEAD"]


def test_head_and_get_both_reset(monkeypatch) -> None:
    reset = ConnectionResetError("reset")
    client = _Client(
        _with_cause(httpx.RemoteProtocolError("head reset"), reset),
        _with_cause(httpx.ReadError("get reset"), reset),
    )
    _install(monkeypatch, client)

    with pytest.raises(ProbeUnanswered) as raised:
        probe_url("https://example.test")

    assert raised.value.connected is True
    assert raised.value.__cause__ is reset
    assert client.methods == ["HEAD", "GET"]
