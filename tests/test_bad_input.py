"""One malformed input costs that input, never the whole run (REV2-R3-*, R2-013)."""

from __future__ import annotations

import gzip
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from zai_core import netguard
from zai_core.errors import IoError, ValidationError
from zai_core.fetch import ProbeUnanswered, http_get, probe_url
from zai_core.fetch.metadata import extract_page_metadata
from zai_core.site.feeds import discover_feed_urls
from zai_core.site.health import classify_sitemap_health
from zai_core.site.links import extract_link_candidates
from zai_core.site.robots import fetch_robots
from zai_core.site.sitemap import bfs_discover, walk_sitemaps
from zai_core.site.transport import FetchedText, default_fetch_text
from zai_core.site.url import canonical_site_key, normalize_base_url, same_site

PUBLIC = "127.0.0.2"
BAD = "http://["


@contextmanager
def _site(routes: dict) -> Iterator[str]:
    """Serve `{path: (status, headers, body)}` on the public stand-in address."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, headers, body = routes.get(self.path, (404, {}, b""))
            self.send_response(status)
            for name, value in {**headers, "Content-Length": len(body)}.items():
                self.send_header(name, str(value))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_HEAD = do_GET

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer((PUBLIC, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://{PUBLIC}:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def stand_in(monkeypatch) -> None:
    real = netguard.is_public_address
    monkeypatch.setattr(
        netguard, "is_public_address", lambda a: str(a) == PUBLIC or real(a)
    )


def _fetcher(pages: dict[str, str]):
    def fetch(url: str) -> FetchedText:
        text = pages.get(url)
        return FetchedText(200 if text is not None else 404, text, False)

    return fetch


def _urlset(*locs: str) -> str:
    entries = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"<urlset>{entries}</urlset>"


# --- REV2-R3-010: one malformed link ------------------------------------------


def test_a_malformed_link_does_not_lose_the_other_links() -> None:
    html = f'<a href="{BAD}">x</a><a href="https://other.example/">y</a>'
    found = extract_link_candidates(html, base_url="https://a.example/")
    assert [item.domain for item in found] == ["other.example"]


def test_a_malformed_canonical_and_image_are_dropped() -> None:
    html = (
        f'<title>t</title><link rel="canonical" href="{BAD}">'
        f'<meta property="og:image" content="{BAD}">'
    )
    meta = extract_page_metadata(html.encode(), "https://a.example/")
    assert (meta.title, meta.canonical_url, meta.og_image) == ("t", None, None)


def test_a_malformed_link_does_not_stop_bfs() -> None:
    pages = {"https://a.example": f'<a href="{BAD}">x</a><a href="/ok">y</a>'}
    found = bfs_discover("https://a.example", limit=10, fetch_text=_fetcher(pages))
    assert "https://a.example/ok" in found


def test_a_malformed_loc_or_seed_does_not_stop_the_sitemap_walk() -> None:
    pages = {
        "https://a.example/sitemap.xml": _urlset(BAD, "https://a.example/ok"),
    }
    walk = walk_sitemaps("https://a.example", seeds=(BAD,), fetch_text=_fetcher(pages))
    assert walk.urls == ("https://a.example/ok",)


def test_a_malformed_advertised_feed_is_skipped() -> None:
    html = f'<link rel="alternate" type="application/rss+xml" href="{BAD}">'
    feed = "<rss><channel><link>https://a.example/post</link></channel></rss>"
    found = discover_feed_urls(
        "https://a.example",
        homepage_html=html,
        fetch_text=_fetcher({"https://a.example/feed": feed}),
    )
    assert found == ["https://a.example/post"]


def test_a_malformed_robots_rule_does_not_abort() -> None:
    robots = f"User-agent: *\nDisallow: {BAD}\nSitemap: https://a.example/s.xml\n"
    result, _ = fetch_robots(
        "https://a.example",
        fetch_text=_fetcher({"https://a.example/robots.txt": robots}),
    )
    assert result.status in {"fetched", "unreachable"}


# --- REV2-R3-011 and REV2-R2-013: typed errors --------------------------------

LONG_HOST = f"http://{'a' * 64}.example/"


@pytest.mark.parametrize(
    "url", [f"http://{PUBLIC}/" + "a" * 70_000, "http://a.example/\x01", LONG_HOST, BAD]
)
def test_the_site_fetcher_answers_an_unusable_url_with_status_0(url) -> None:
    assert default_fetch_text(url) == FetchedText(0, None, False)


@pytest.mark.parametrize("url", [BAD, LONG_HOST, "http://a.example/\x01"])
def test_http_get_and_probe_raise_typed_errors_for_an_unusable_url(url) -> None:
    with pytest.raises(IoError):
        http_get(url)
    with pytest.raises(ProbeUnanswered):
        probe_url(url)


@pytest.mark.parametrize("location", [BAD, LONG_HOST])
def test_a_malformed_redirect_target_is_a_typed_error(stand_in, location) -> None:
    with _site({"/": (302, {"Location": location}, b"")}) as site:
        with pytest.raises(IoError):
            http_get(site + "/")
        with pytest.raises(ProbeUnanswered):
            probe_url(site + "/")
        assert default_fetch_text(site + "/").status_code == 0


# --- REV2-R3-019 ---------------------------------------------------------------


def test_a_lastmod_at_the_edge_of_time_is_ignored() -> None:
    health = classify_sitemap_health(
        sitemap_url_count=1,
        discovered_total=1,
        sitemap_lastmods=["0001-01-01T00:00:00+01:00"],
        feed_url_count=0,
        now_utc=datetime.now(UTC),
    )
    assert health.newest_lastmod is None


# --- REV2-R3-012 and REV2-R3-018 -----------------------------------------------

FEED = (
    '<?xml version="1.0" encoding="utf-8"?>'
    "<rss><channel><link>https://a.example/post</link></channel></rss>"
)


def test_a_feed_with_a_byte_order_mark_is_read() -> None:
    found = discover_feed_urls(
        "https://a.example",
        homepage_html="<p></p>",
        fetch_text=_fetcher({"https://a.example/feed": "\ufeff" + FEED}),
    )
    assert found == ["https://a.example/post"]


def test_the_site_fetcher_strips_a_byte_order_mark(stand_in) -> None:
    with _site({"/r": (200, {}, b"\xef\xbb\xbfSitemap: x")}) as site:
        assert default_fetch_text(site + "/r").text == "Sitemap: x"


DOCUMENT = _urlset("https://a.example/one").encode()
MEMBERS = gzip.compress(DOCUMENT[:20]) + gzip.compress(DOCUMENT[20:])


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        # A static server: httpx has already decoded the body.
        ({"Content-Encoding": "gzip"}, gzip.compress(DOCUMENT)),
        ({"Content-Type": "application/gzip"}, DOCUMENT),
        # Plain gzip file, in one member and in two.
        ({"Content-Type": "application/gzip"}, gzip.compress(DOCUMENT)),
        ({"Content-Type": "application/octet-stream"}, MEMBERS),
    ],
)
def test_a_gzip_sitemap_is_read_however_it_is_sent(stand_in, headers, body) -> None:
    with _site({"/s.xml.gz": (200, headers, body)}) as site:
        assert default_fetch_text(site + "/s.xml.gz").text == DOCUMENT.decode()


def test_a_truncated_gzip_sitemap_is_not_taken_for_the_whole(stand_in) -> None:
    body = gzip.compress(DOCUMENT)[:-12]
    with _site({"/s.xml.gz": (200, {}, body)}) as site:
        assert default_fetch_text(site + "/s.xml.gz").text is None


# --- REV-L5-012 and REV-L5-013: one host normaliser ----------------------------


def test_a_trailing_dot_does_not_split_a_site() -> None:
    assert canonical_site_key("https://www.a.example./x") == "a.example/x"
    assert same_site("https://a.example./x", "a.example")


def test_an_explicit_default_port_is_the_same_site() -> None:
    assert same_site("https://a.example:443/x", "a.example")
    assert same_site("https://a.example/x", "a.example:443")
    assert same_site("http://a.example:80/x", "a.example")
    assert not same_site("https://a.example:8443/x", "a.example")


def test_unicode_and_punycode_hosts_are_the_same_site() -> None:
    assert same_site("https://müller.example/x", "xn--mller-kva.example")


def test_identity_keys_keep_the_spelling_of_an_international_host() -> None:
    # Consumers store this key, so the two spellings stay as they were.
    assert canonical_site_key("https://müller.example") == "müller.example"
    assert canonical_site_key("https://xn--mller-kva.example") == (
        "xn--mller-kva.example"
    )


@pytest.mark.parametrize("url", ["https://a.example:99999/", BAD])
def test_an_unusable_url_is_a_validation_error(url) -> None:
    with pytest.raises(ValidationError):
        canonical_site_key(url)
    assert not same_site(url, "a.example")


def test_a_malformed_base_url_is_a_validation_error() -> None:
    with pytest.raises(ValidationError):
        normalize_base_url(BAD)


def test_links_to_the_own_host_with_a_default_port_are_not_external() -> None:
    html = '<a href="https://a.example:443/x">x</a><a href="https://a.example./y">y</a>'
    assert extract_link_candidates(html, base_url="https://a.example/") == []
