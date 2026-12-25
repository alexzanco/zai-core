from __future__ import annotations

import httpx
import pytest

from zai_core.errors import ResourceLimitError
from zai_core.fetch.http import http_get


class _Response:
    def __init__(self, *, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.headers = headers
        self.chunks = chunks
        self.status_code = 200
        self.encoding = None
        self.is_redirect = False
        self.url = "https://example.test/"
        self.next_request = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_raw(self):
        yield from self.chunks


class _Client:
    def __init__(self, response: _Response, **_kwargs) -> None:
        self.response = response

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def stream(self, *_args, **_kwargs):
        return self.response


def _client_with(response: _Response):
    return lambda **kwargs: _Client(response, **kwargs)


def test_rejects_oversized_content_length_before_reading(monkeypatch) -> None:
    response = _Response(headers={"content-length": "6"}, chunks=[b"unused"])
    monkeypatch.setattr("httpx.Client", _client_with(response))

    with pytest.raises(ResourceLimitError) as raised:
        http_get("https://example.test", max_bytes=5)

    assert raised.value.code == "fetch-byte-limit-exceeded"
    assert raised.value.payload == {
        "url": "https://example.test",
        "observed_bytes": 6,
        "allowed_bytes": 5,
    }


def test_rejects_oversized_redirect_before_following_it(monkeypatch) -> None:
    response = _Response(
        headers={"content-length": "6", "location": "/next"}, chunks=[]
    )
    response.status_code = 302
    response.is_redirect = True
    monkeypatch.setattr("httpx.Client", _client_with(response))

    with pytest.raises(ResourceLimitError) as raised:
        http_get("https://example.test", max_bytes=5)

    assert raised.value.payload["url"] == "https://example.test"


@pytest.mark.parametrize("headers", [{}, {"content-length": "1"}])
def test_chunked_or_false_length_response_stops_at_limit_plus_one(
    monkeypatch, headers
) -> None:
    response = _Response(headers=headers, chunks=[b"abc", b"def", b"endless"])
    monkeypatch.setattr("httpx.Client", _client_with(response))

    with pytest.raises(ResourceLimitError) as raised:
        http_get("https://example.test", max_bytes=5)

    assert raised.value.payload["observed_bytes"] == 6
    assert raised.value.payload["allowed_bytes"] == 5


def test_the_response_carries_the_url_it_ended_on_after_redirects(
    monkeypatch,
) -> None:
    hop = _Response(headers={"location": "/moved"}, chunks=[])
    hop.status_code = 302
    hop.is_redirect = True
    hop.next_request = httpx.Request("GET", "https://example.test/moved")
    final = _Response(
        headers={"content-type": "text/html; charset=utf-8"}, chunks=[b"ok"]
    )
    responses = iter([hop, final])
    requested: list[str] = []

    class _Sequence(_Client):
        def stream(self, _method, url, **_kwargs):
            requested.append(url)
            return next(responses)

    monkeypatch.setattr("httpx.Client", lambda **kwargs: _Sequence(final, **kwargs))

    fetched = http_get("https://example.test/start")

    assert requested == ["https://example.test/start", "https://example.test/moved"]
    assert fetched.final_url == "https://example.test/moved"
    assert fetched.content_type == "text/html"
