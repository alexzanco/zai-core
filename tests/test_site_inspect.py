from __future__ import annotations

from datetime import UTC, datetime

from zai_core.site.inspect import discover_site, inspect_site
from zai_core.site.transport import FetchedText


def _fetcher(pages: dict[str, tuple[int, str | None]]):
    def fetch(url: str) -> FetchedText:
        status, body = pages.get(url, (404, None))
        return FetchedText(status, body, False)

    return fetch


def test_end_to_end_discovery_precedence_and_truncation() -> None:
    pages = {
        "https://example.com/robots.txt": (
            200,
            "User-agent: *\nSitemap: https://example.com/root.xml",
        ),
        "https://example.com/root.xml": (
            200,
            """<sitemapindex>
              <sitemap><loc>https://example.com/child.xml</loc></sitemap>
            </sitemapindex>""",
        ),
        "https://example.com/child.xml": (
            200,
            """<urlset>
              <url><loc>https://example.com/a</loc><lastmod>2026-07-17</lastmod></url>
              <url><loc>https://example.com/b</loc></url>
            </urlset>""",
        ),
        "https://example.com/feed": (
            200,
            """<rss><channel>
              <item><link>https://example.com/a</link></item>
              <item><link>https://example.com/c</link></item>
            </channel></rss>""",
        ),
    }
    result = discover_site(
        "example.com",
        limit=2,
        seeds=("https://example.com/d",),
        fetch_text=_fetcher(pages),
        xml_fetcher=None,
    )
    assert [item.url for item in result.urls] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert result.urls[0].provenance == "sitemap"
    assert result.urls[0].lastmod == "2026-07-17"
    assert result.truncated
    assert result.sitemap_document_count == 2
    assert result.robots.status == "fetched"


def test_thin_path_filter_falls_back_behind_filtered_urls() -> None:
    sitemap = """<urlset>
      <url><loc>https://example.com/other</loc></url>
      <url><loc>https://example.com/wanted/one</loc></url>
    </urlset>"""
    result = discover_site(
        "https://example.com",
        path_prefix="/wanted",
        fetch_text=_fetcher({"https://example.com/sitemap.xml": (200, sitemap)}),
        xml_fetcher=None,
    )
    assert [item.url for item in result.urls][:2] == [
        "https://example.com/wanted/one",
        "https://example.com/other",
    ]


def test_empty_inventory_falls_back_to_bfs_even_without_flag() -> None:
    pages = {
        "https://example.com": (200, "<a href='/one'>one</a>"),
        "https://example.com/one": (200, "<p>done</p>"),
    }
    result = discover_site(
        "https://example.com",
        fetch_text=_fetcher(pages),
        xml_fetcher=None,
    )
    assert [item.url for item in result.urls] == [
        "https://example.com",
        "https://example.com/one",
    ]
    assert all(item.provenance == "bfs" for item in result.urls)


def test_inspect_returns_signals_without_inventory() -> None:
    sitemap = (
        "<urlset><url><loc>https://example.com/a</loc>"
        f"<lastmod>{datetime.now(UTC).date().isoformat()}</lastmod></url></urlset>"
    )
    result = inspect_site(
        "example.com",
        fetch_text=_fetcher({"https://example.com/sitemap.xml": (200, sitemap)}),
        xml_fetcher=None,
        resolve_redirects=False,
    )
    assert result.base_url == "https://example.com"
    assert result.sitemap_health.status == "fresh"
    assert not hasattr(result, "urls")


def test_inspect_records_challenge_redirect_signal() -> None:
    result = inspect_site(
        "example.com",
        fetch_text=_fetcher({}),
        xml_fetcher=None,
        resolve_url=lambda _url: (
            "https://challenges.cloudflare.com",
            "cloudflare-challenge",
        ),
    )
    assert result.challenge_vendor == "cloudflare-challenge"
