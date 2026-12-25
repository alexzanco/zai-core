"""The bounded reader behind `http_get`, `probe_url` and the site fetchers.

Real httpx clients over an in-process transport, so nothing leaves the machine.
"""

from __future__ import annotations

import gzip
import tracemalloc
import zlib
from collections.abc import Callable, Iterable, Iterator

import httpx
import pytest

from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch import probe_url, public_transport, reader
from zai_core.fetch.http import http_get
from zai_core.site import transport

PAGE = b"<html><body>a short page about opening hours</body></html>"
MIB = 1 << 20


class _Body(httpx.SyncByteStream):
    def __init__(self, chunks: Iterable[bytes]) -> None:
        self.chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks


class _Unreadable(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        raise AssertionError("this body must never be read")


@pytest.fixture
def serve(monkeypatch):
    """Answer every client's requests with ``handler``; return what was asked."""

    def install(handler: Callable[[httpx.Request], httpx.Response]):
        seen: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(
            public_transport,
            "PublicOnlyTransport",
            lambda: httpx.MockTransport(record),
        )
        return seen

    return install


def _encoded(body: bytes, coding: str, *, chunk: int = 0) -> httpx.Response:
    chunks = (
        [body[i : i + chunk] for i in range(0, len(body), chunk)] if chunk else [body]
    )
    return httpx.Response(
        200, headers={"content-encoding": coding}, stream=_Body(chunks)
    )


def _raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


def _bomb(mebibytes: int) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    parts = [compressor.compress(bytes(MIB)) for _ in range(mebibytes)]
    return b"".join(parts) + compressor.flush()


def _peak_bytes(call: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        call()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# --- decompression --------------------------------------------------------------


@pytest.mark.parametrize("chunk", [0, 1, 7])
@pytest.mark.parametrize(
    ("coding", "body"),
    [
        ("gzip", gzip.compress(PAGE)),
        ("x-gzip", gzip.compress(PAGE)),
        ("GZip, identity", gzip.compress(PAGE)),
        ("gzip", gzip.compress(PAGE[:9]) + gzip.compress(PAGE[9:])),
        ("gzip", gzip.compress(PAGE) + b"\0" * 20),
        ("deflate", zlib.compress(PAGE)),
        ("deflate", _raw_deflate(PAGE)),
        ("identity", PAGE),
    ],
)
def test_http_get_decodes_the_body(serve, coding, body, chunk) -> None:
    serve(lambda _request: _encoded(body, coding, chunk=chunk))

    assert http_get("https://a.example/", max_bytes=len(PAGE)).content == PAGE


def test_an_empty_body_with_a_content_encoding_is_empty(serve) -> None:
    serve(lambda _request: _encoded(b"", "gzip"))

    assert http_get("https://a.example/").content == b""


@pytest.mark.parametrize(
    ("coding", "body", "message"),
    [
        ("br", b"\x0b\x02\x80hello\x03", "unsupported Content-Encoding: 'br'"),
        ("zstd", b"(\xb5/\xfd", "unsupported Content-Encoding: 'zstd'"),
        ("gzip, gzip", gzip.compress(gzip.compress(PAGE)), "more than one"),
        ("deflate, gzip", gzip.compress(PAGE), "more than one"),
        ("gzip", gzip.compress(PAGE)[:-12], "truncated gzip"),
        ("gzip", gzip.compress(PAGE) + b"\x1f\x8b\x08", "truncated gzip"),
        ("gzip", b"\x1f", "truncated gzip"),
        ("gzip", b"plainly not gzip", "corrupt gzip"),
        ("deflate", zlib.compress(PAGE)[:-6], "truncated deflate"),
    ],
)
def test_http_get_refuses_a_body_it_cannot_decode(serve, coding, body, message) -> None:
    serve(lambda _request: _encoded(body, coding))

    with pytest.raises(IoError, match=message) as raised:
        http_get("https://a.example/")

    assert raised.value.code == "fetch-failed"


def test_http_get_refuses_endless_gzip_members(serve, monkeypatch) -> None:
    monkeypatch.setattr(reader, "MAX_GZIP_MEMBERS", 3)
    serve(lambda _request: _encoded(gzip.compress(b"") * 4, "gzip"))

    with pytest.raises(IoError, match="too many gzip members"):
        http_get("https://a.example/")


def test_compressed_input_that_decodes_to_nothing_is_bounded(serve) -> None:
    def endless() -> Iterator[bytes]:
        yield gzip.compress(b"")[:10]
        while True:
            yield b"\x00\x00\x00\xff\xff" * 1000  # empty deflate blocks

    serve(
        lambda _request: httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=_Body(endless())
        )
    )

    with pytest.raises(ResourceLimitError):
        http_get("https://a.example/", max_bytes=MIB)


# REV2-R2-005
def test_a_gzip_bomb_stays_within_the_byte_limit_in_memory(serve) -> None:
    bomb = _bomb(64)
    serve(lambda _request: _encoded(bomb, "gzip"))

    def fetch() -> None:
        with pytest.raises(ResourceLimitError) as raised:
            http_get("https://a.example/", max_bytes=MIB)
        assert raised.value.payload["observed_bytes"] == MIB + 1

    assert _peak_bytes(fetch) < 8 * MIB


# REV2-R3-017
def test_the_site_fetch_bounds_a_bomb_and_refuses_stacked_codings(
    serve, monkeypatch
) -> None:
    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", MIB)
    bomb = _bomb(64)
    serve(lambda _request: _encoded(bomb, "gzip"))

    def fetch() -> None:
        assert transport.default_fetch_text("https://a.example/") == (
            transport.FetchedText(200, None, False)
        )

    assert _peak_bytes(fetch) < 8 * MIB

    stacked = gzip.compress(bomb)
    serve(lambda _request: _encoded(stacked, "gzip, gzip"))
    assert (
        _peak_bytes(lambda: transport.default_fetch_text("https://a.example/"))
        < 8 * MIB
    )
    assert transport.default_fetch_text("https://a.example/").text is None


# --- redirects ------------------------------------------------------------------


def _redirect(location: str, status: int = 302, **headers: str) -> httpx.Response:
    return httpx.Response(
        status, headers={"location": location, **headers}, stream=_Unreadable()
    )


def _one_hop(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/start":
        return _redirect("/end")
    return httpx.Response(200, stream=_Body([b"arrived"]))


def test_http_get_never_reads_a_redirect_body(serve) -> None:
    serve(_one_hop)

    assert http_get("https://a.example/start").content == b"arrived"


# REV2-R2-006
@pytest.mark.parametrize("head_status", [None, 405])
def test_probe_never_reads_a_redirect_body(serve, head_status) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD" and head_status:
            return httpx.Response(head_status)
        return _one_hop(request)

    seen = serve(handler)
    answer = probe_url("https://a.example/start")

    assert (answer.status_code, answer.final_url) == (200, "https://a.example/end")
    if head_status:
        assert [r.headers.get("range") for r in seen[1:]] == ["bytes=0-0"] * 2


# REV2-R3-015
def test_the_site_fetch_never_reads_a_redirect_body(serve) -> None:
    serve(_one_hop)

    assert transport.default_fetch_text("https://a.example/start").text == "arrived"


# REV2-R3-016
@pytest.mark.parametrize("head_fails", [False, True])
def test_resolving_a_base_url_reads_no_body(serve, head_fails) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD" and head_fails:
            raise httpx.RemoteProtocolError("dropped", request=request)
        if request.url.host == "a.example":
            return _redirect("https://www.a.example/")
        return httpx.Response(200, stream=_Unreadable())

    serve(handler)

    assert transport.default_resolve_base_url("https://a.example") == (
        "https://www.a.example",
        None,
    )


def test_redirects_keep_httpx_behaviour(serve) -> None:
    hops = {
        "/a/start": _redirect("next", 301, **{"set-cookie": "seen=1; Path=/"}),
        "/a/next": _redirect("//b.example/moved", 307),
        "/moved": _redirect("https://b.example/end", 308),
    }
    seen = serve(
        lambda request: (
            hops.get(request.url.path) or httpx.Response(200, stream=_Body([b"ok"]))
        )
    )

    fetched = http_get("https://b.example/a/start#part")

    assert [str(r.url) for r in seen] == [
        "https://b.example/a/start#part",
        "https://b.example/a/next#part",
        "https://b.example/moved#part",
        "https://b.example/end#part",
    ]
    assert fetched.final_url == "https://b.example/end#part"
    assert seen[1].headers["cookie"] == "seen=1"


def test_a_3xx_without_a_location_is_the_answer(serve) -> None:
    serve(lambda _request: httpx.Response(304, stream=_Body([])))

    assert http_get("https://a.example/").status_code == 304


def test_too_many_redirects(serve) -> None:
    seen = serve(lambda _request: _redirect("/again"))

    with pytest.raises(IoError) as raised:
        http_get("https://a.example/")

    assert raised.value.code == "fetch-too-many-redirects"
    assert len(seen) == reader.MAX_REDIRECTS + 1
    assert transport.default_fetch_text("https://a.example/").status_code == 0


@pytest.mark.parametrize("location", ["file:///etc/passwd", "ftp://a.example/x"])
def test_a_redirect_leaves_http_for_nothing(serve, location) -> None:
    seen = serve(lambda _request: _redirect(location))

    with pytest.raises(IoError) as raised:
        http_get("https://a.example/")

    assert raised.value.code == "fetch-failed"
    assert len(seen) == 1


def test_only_the_decodable_encodings_are_advertised(serve) -> None:
    seen = serve(lambda _request: httpx.Response(200, stream=_Body([b"ok"])))

    http_get("https://a.example/")
    probe_url("https://a.example/")
    transport.default_fetch_text("https://a.example/")
    transport.default_resolve_base_url("https://a.example/")

    assert {r.headers["accept-encoding"] for r in seen} == {"gzip, deflate"}
