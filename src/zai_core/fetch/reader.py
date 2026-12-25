"""Bounded HTTP reading shared by the fetch pipeline, the probe and the site reader.

httpx on its own reads every redirect body it follows and decompresses each
network chunk without a limit, so a server decides how much memory a fetch
takes. Here redirect bodies are never read, and a body is decompressed with a
hard bound on its output.

httpx is only needed at call time, so importing this module works without it.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

MAX_REDIRECTS = 20
# Only what `read_body` can decompress within a bound. httpx would also offer
# br and zstd when their packages happen to be installed.
ACCEPT_ENCODING = "gzip, deflate"
MAX_GZIP_MEMBERS = 10_000
# How far the bytes on the wire may exceed the decoded limit: compression adds a
# little to data it cannot shrink, and a stream can carry input that decodes to
# nothing for ever.
_WIRE_SLACK = 64 * 1024
_GZIP_MAGIC = b"\x1f\x8b"


class BodyTooLarge(Exception):
    """The body, decoded or on the wire, is larger than the caller allows."""

    def __init__(self, observed_bytes: int) -> None:
        super().__init__(f"body exceeds the limit ({observed_bytes} bytes observed)")
        self.observed_bytes = observed_bytes


@contextmanager
def open_url(
    client: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    on_hop: Callable[[str, Any], None] | None = None,
) -> Iterator[tuple[str, Any]]:
    """Follow redirects without reading their bodies; yield the last response.

    Yields ``(url, response)`` with the response still unread. ``url`` is the
    argument itself when nothing redirected. The next hop is the request httpx
    builds (relative ``Location``, fragment, the client's cookies). ``on_hop``
    sees every response, redirects included. Use it with GET or HEAD: the method
    is the same on every hop.
    """
    import httpx

    for hop in range(MAX_REDIRECTS + 1):
        stream = client.stream(method, url, headers=headers, follow_redirects=False)
        with _entered(stream, first=hop == 0) as response:
            if on_hop is not None:
                on_hop(url, response)
            target = response.next_request
            if target is None:
                yield url, response
                return
            if target.url.scheme not in ("http", "https"):
                raise httpx.UnsupportedProtocol(
                    f"Redirect to an unsupported scheme: {target.url.scheme}:",
                    request=target,
                )
            url = str(target.url)
    raise httpx.TooManyRedirects(f"Exceeded {MAX_REDIRECTS} redirects.")


@contextmanager
def _entered(stream: Any, *, first: bool) -> Iterator[Any]:
    """`with stream`, giving httpx's error for a URL it cannot even parse."""
    import httpx

    try:
        response = stream.__enter__()
    except (httpx.InvalidURL, ValueError) as exc:
        # Neither is an `httpx.HTTPError`, which is what callers handle. A first
        # URL that is unusable never connected; a later one did.
        error = httpx.ConnectError if first else httpx.ProtocolError
        raise error(f"unusable URL: {exc}") from exc
    try:
        yield response
    finally:
        stream.__exit__(None, None, None)


def read_body(response: Any, max_bytes: int) -> bytes:
    """Return the decoded body of a streamed response, at most ``max_bytes``.

    Raises `BodyTooLarge`, or `httpx.DecodingError` for a body this reader will
    not decode: more than one ``Content-Encoding``, one other than gzip or
    deflate, or a corrupt or truncated stream.
    """
    coding = _content_coding(response.headers.get("content-encoding"))
    chunks = response.iter_raw()
    if coding is None:
        return _read_plain(chunks, max_bytes)
    return _read_compressed(chunks, coding, max_bytes)


def _content_coding(value: str | None) -> str | None:
    codings = [
        token
        for token in (part.strip().lower() for part in (value or "").split(","))
        if token and token != "identity"
    ]
    if not codings:
        return None
    if len(codings) > 1:
        raise _decoding_error(f"more than one Content-Encoding: {value!r}")
    if codings[0] in ("gzip", "x-gzip"):
        return "gzip"
    if codings[0] == "deflate":
        return "deflate"
    raise _decoding_error(f"unsupported Content-Encoding: {codings[0]!r}")


def _read_plain(chunks: Iterable[bytes], max_bytes: int) -> bytes:
    content = bytearray()
    for chunk in chunks:
        content.extend(chunk[: max_bytes + 1 - len(content)])
        if len(content) > max_bytes:
            raise BodyTooLarge(len(content))
    return bytes(content)


def _read_compressed(chunks: Iterable[bytes], coding: str, max_bytes: int) -> bytes:
    """Decompress gzip (every member) or deflate (zlib-wrapped or raw).

    Bytes after the last member that do not start another are ignored, as httpx
    ignores them. An empty body stays empty; a stream that stops short is an
    error, so that part of a document is never taken for the whole of it.
    """
    content = bytearray()
    decompressor = None
    pending = b""
    members = 0
    wire_bytes = 0
    for chunk in chunks:
        wire_bytes += len(chunk)
        if wire_bytes > max_bytes + max_bytes // 100 + _WIRE_SLACK:
            raise BodyTooLarge(wire_bytes)
        data = pending + chunk
        pending = b""
        while data:
            if decompressor is None:
                # Both the gzip magic and the zlib header take two bytes.
                if len(data) < 2:
                    pending = data
                    break
                if members and (coding != "gzip" or data[:2] != _GZIP_MAGIC):
                    return bytes(content)
                members += 1
                if members > MAX_GZIP_MEMBERS:
                    raise _decoding_error("too many gzip members")
                decompressor = zlib.decompressobj(_window_bits(coding, data))
            try:
                content.extend(
                    decompressor.decompress(data, max_bytes + 1 - len(content))
                )
            except zlib.error as exc:
                raise _decoding_error(f"corrupt {coding} body: {exc}") from exc
            if len(content) > max_bytes:
                raise BodyTooLarge(len(content))
            if decompressor.eof:
                data = decompressor.unused_data
                decompressor = None
            else:
                data = decompressor.unconsumed_tail
    if decompressor is not None or (pending and not members):
        raise _decoding_error(f"truncated {coding} body")
    return bytes(content)


def _window_bits(coding: str, head: bytes) -> int:
    if coding == "gzip":
        return 16 + zlib.MAX_WBITS
    # "deflate" means a zlib stream, but some servers send the raw one.
    wrapped = head[0] & 0x0F == 8 and (head[0] << 8 | head[1]) % 31 == 0
    return zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS


def _decoding_error(message: str) -> Exception:
    import httpx

    return httpx.DecodingError(message)
