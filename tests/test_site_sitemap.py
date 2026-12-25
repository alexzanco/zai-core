from __future__ import annotations

import gzip

import httpx

import zai_core.site.sitemap as sitemap
import zai_core.site.transport as transport
from zai_core.site.transport import FetchedText


def _fetcher(pages: dict[str, str | FetchedText]):
    def fetch(url: str) -> FetchedText:
        value = pages.get(url)
        if isinstance(value, FetchedText):
            return value
        return (
            FetchedText(200, value, False) if value else FetchedText(404, None, False)
        )

    return fetch


def test_parse_plain_and_namespaced_urlsets_with_lastmod() -> None:
    plain = """
    <urlset><url><loc>https://example.com/a</loc>
    <lastmod>2026-07-01</lastmod></url></urlset>
    """
    namespaced = """
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://example.com/b</loc></url>
    </urlset>
    """
    assert sitemap.parse_sitemap_document(plain) == [
        ("https://example.com/a", "2026-07-01", False)
    ]
    assert sitemap.parse_sitemap_document(namespaced) == [
        ("https://example.com/b", None, False)
    ]
    assert sitemap.parse_sitemap_document("<broken") == []


def test_recursive_index_depth_www_and_lastmod() -> None:
    pages = {
        "https://example.com/sitemap.xml": """
          <sitemapindex><sitemap><loc>https://www.example.com/child.xml</loc>
          </sitemap></sitemapindex>""",
        "https://example.com/sitemap_index.xml": "",
        "https://www.example.com/child.xml": """
          <urlset><url><loc>https://www.example.com/a/</loc>
          <lastmod>2026-07-02</lastmod></url></urlset>""",
    }
    result = sitemap.walk_sitemaps("https://example.com", fetch_text=_fetcher(pages))
    assert result.urls == ("https://www.example.com/a",)
    assert result.lastmods[result.urls[0]] == "2026-07-02"
    assert result.document_count == 2


def test_blocked_response_uses_raw_xml_fallback() -> None:
    blocked = FetchedText(403, None, True)
    calls: list[str] = []

    def fallback(url: str) -> tuple[int, str | None]:
        calls.append(url)
        return 200, "<urlset><url><loc>https://example.com/a</loc></url></urlset>"

    result = sitemap.walk_sitemaps(
        "https://example.com",
        fetch_text=_fetcher({"https://example.com/sitemap.xml": blocked}),
        xml_fetcher=fallback,
    )
    assert result.urls == ("https://example.com/a",)
    assert calls == ["https://example.com/sitemap.xml"]
    assert result.seeds_blocked == 0


def test_document_and_depth_ceilings(monkeypatch) -> None:
    monkeypatch.setattr(sitemap, "MAX_SITEMAP_DOCUMENTS", 1)
    pages = {
        "https://example.com/sitemap.xml": """
          <sitemapindex><sitemap><loc>https://example.com/child.xml</loc>
          </sitemap></sitemapindex>""",
        "https://example.com/child.xml": (
            "<urlset><url><loc>https://example.com/a</loc></url></urlset>"
        ),
    }
    result = sitemap.walk_sitemaps("https://example.com", fetch_text=_fetcher(pages))
    assert result.document_count == 1
    assert result.urls == ()

    monkeypatch.setattr(sitemap, "MAX_SITEMAP_DOCUMENTS", 100)
    monkeypatch.setattr(sitemap, "MAX_SITEMAP_DEPTH", 0)
    result = sitemap.walk_sitemaps("https://example.com", fetch_text=_fetcher(pages))
    assert result.urls == ()


def test_url_ceiling_and_bfs_depth(monkeypatch) -> None:
    monkeypatch.setattr(sitemap, "MAX_TOTAL_URLS", 1)
    page = """
    <urlset><url><loc>https://example.com/a</loc></url>
    <url><loc>https://example.com/b</loc></url></urlset>
    """
    result = sitemap.walk_sitemaps(
        "https://example.com",
        fetch_text=_fetcher({"https://example.com/sitemap.xml": page}),
    )
    assert result.urls == ("https://example.com/a",)

    html = "<a href='/a'>a</a><a href='https://other.test/x'>x</a>"
    bfs = sitemap.bfs_discover(
        "https://example.com",
        limit=5,
        fetch_text=_fetcher(
            {
                "https://example.com": html,
                "https://example.com/a": "<a href='/deep'>deep</a>",
                "https://example.com/deep": "<a href='/too-deep'>no</a>",
            }
        ),
    )
    assert bfs == [
        "https://example.com",
        "https://example.com/a",
        "https://example.com/deep",
    ]


def test_bfs_follows_frames_of_a_frameset_root() -> None:
    """A frameset root has no anchors; its pages are the frames it names.

    orthodox-spandau.bplaced.net (2026-09-21) is a `<frameset>` whose only
    anchors live inside the navigation frame, so the crawl saw one URL.
    """
    root = (
        "<frameset rows='20%,80%'><frame src='index2.html'>"
        "<frame src='button.html' name='button'></frameset>"
    )
    bfs = sitemap.bfs_discover(
        "https://parish.test",
        limit=10,
        fetch_text=_fetcher(
            {
                "https://parish.test": root,
                "https://parish.test/index2.html": "<p>banner</p>",
                "https://parish.test/button.html": "<a href='kontakt.html'>Kontakt</a>",
                "https://parish.test/kontakt.html": "<p>Pfarrer</p>",
            }
        ),
    )
    assert bfs == [
        "https://parish.test",
        "https://parish.test/index2.html",
        "https://parish.test/button.html",
        "https://parish.test/kontakt.html",
    ]


def _serve(monkeypatch, handler) -> list[str]:
    """Route default_fetch_text through an in-process httpx transport."""

    seen: list[str] = []
    real_client = getattr(httpx.Client, "_unpatched", httpx.Client)

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        response = handler(request)
        if response.is_stream_consumed:
            # `content=` responses arrive pre-read; the reader takes raw bytes,
            # so hand it an unread stream as a socket would.
            body = response.content
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=_Iter(lambda: iter([body])),
            )
        return response

    def client(**kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=httpx.MockTransport(recording), **kwargs)

    client._unpatched = real_client
    monkeypatch.setattr(httpx, "Client", client)
    return seen


def test_default_transport_decompresses_gzip_and_enforces_size(monkeypatch) -> None:

    xml = b"<urlset><url><loc>https://example.com/a</loc></url></urlset>"
    body = gzip.compress(xml)
    _serve(
        monkeypatch,
        lambda _request: httpx.Response(
            200, content=body, headers={"content-type": "application/gzip"}
        ),
    )
    fetched = transport.default_fetch_text("https://example.com/site.xml.gz")
    assert fetched.text == xml.decode()

    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", 2)
    oversized = transport.default_fetch_text("https://example.com/site.xml.gz")
    assert oversized.text is None


def test_default_transport_refuses_declared_oversize_before_reading(
    monkeypatch,
) -> None:

    def never_read():
        raise AssertionError("body must not be read past a declared oversize")
        yield b""  # pragma: no cover

    _serve(
        monkeypatch,
        lambda _request: httpx.Response(
            200,
            headers={"content-length": str(transport.MAX_RESPONSE_BYTES + 1)},
            stream=_Iter(never_read),
        ),
    )
    fetched = transport.default_fetch_text("https://example.com/sitemap.xml")
    assert fetched == FetchedText(200, None, False)


def test_default_transport_stops_streaming_an_undeclared_oversize(
    monkeypatch,
) -> None:

    pulled: list[int] = []

    def endless():
        while True:
            pulled.append(1)
            yield b"x" * 1024

    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", 10 * 1024)
    _serve(monkeypatch, lambda _request: httpx.Response(200, stream=_Iter(endless)))
    fetched = transport.default_fetch_text("https://example.com/sitemap.xml")
    assert fetched == FetchedText(200, None, False)
    assert len(pulled) == 11


def test_default_transport_refuses_a_gzip_bomb(monkeypatch) -> None:

    bomb = gzip.compress(b"<" * 50_000)
    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", 10_000)
    assert len(bomb) < 10_000
    _serve(monkeypatch, lambda _request: httpx.Response(200, content=bomb))
    fetched = transport.default_fetch_text("https://example.com/site.xml.gz")
    assert fetched == FetchedText(200, None, False)


def test_default_transport_keeps_status_and_block_signals(monkeypatch) -> None:

    _serve(monkeypatch, lambda _request: httpx.Response(403, text="denied"))
    assert transport.default_fetch_text("https://example.com/") == FetchedText(
        403, None, True
    )

    def fail(_request):
        raise httpx.ConnectError("refused")

    _serve(monkeypatch, fail)
    assert transport.default_fetch_text("https://example.com/") == FetchedText(
        0, None, False
    )


class _Iter(httpx.SyncByteStream):
    """A sync httpx stream over a generator, so tests can see how far it is read."""

    def __init__(self, factory) -> None:
        self._factory = factory

    def __iter__(self):
        return self._factory()

    def close(self) -> None:
        pass


def test_f5_rejection_and_challenge_pages_read_as_blocked() -> None:
    from zai_core.site.transport import looks_blocked

    rejected = (
        "<html><head><title>Request Rejected</title></head>"
        "<body>The requested URL was rejected. Your support ID is: 1</body></html>"
    )
    challenge = '<html><head><script>window["bobcmn"] = "1";</script></head></html>'
    assert looks_blocked(rejected)
    assert looks_blocked(challenge)
    assert not looks_blocked('<?xml version="1.0"?><urlset/>')
