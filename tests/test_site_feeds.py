from zai_core.site.feeds import discover_feed_urls
from zai_core.site.transport import FetchedText


def test_advertised_and_probed_feeds_preserve_order_and_filter_domain() -> None:
    html = """
    <link rel="alternate" type="application/rss+xml" href="/custom.xml">
    """
    custom = """<?xml version="1.0"?><rss><channel>
      <item><link>https://www.example.com/from-custom/</link></item>
      <item><link>https://other.test/out</link></item>
    </channel></rss>"""
    probe = (
        """<feed><entry><link href="https://example.com/from-probe"/></entry></feed>"""
    )
    pages = {
        "https://example.com/custom.xml": custom,
        "https://example.com/feed": probe,
    }

    def fetch(url: str) -> FetchedText:
        body = pages.get(url)
        return FetchedText(200, body, False) if body else FetchedText(404, None, False)

    assert discover_feed_urls(
        "https://example.com", homepage_html=html, fetch_text=fetch
    ) == [
        "https://www.example.com/from-custom",
        "https://example.com/from-probe",
    ]


def test_non_feed_is_rejected_and_limit_is_enforced() -> None:
    body = """<rss><channel>
      <item><link>https://example.com/a</link></item>
      <item><link>https://example.com/b</link></item>
    </channel></rss>"""

    def fetch(url: str) -> FetchedText:
        if url.endswith("/feed"):
            return FetchedText(200, body, False)
        if url.endswith("/rss"):
            return FetchedText(200, "<html>not feed</html>", False)
        return FetchedText(404, None, False)

    assert discover_feed_urls(
        "https://example.com",
        homepage_html="<html></html>",
        limit=1,
        fetch_text=fetch,
    ) == ["https://example.com/a"]
