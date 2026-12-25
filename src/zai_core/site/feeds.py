"""Bounded feed discovery for same-site article URLs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

from selectolax.parser import HTMLParser

from zai_core.site.pacing import paced_fetcher
from zai_core.site.transport import TextFetcher, default_fetch_text
from zai_core.site.url import clean_url, same_site

MAX_ADVERTISED_FEEDS = 20
FEED_PROBE_PATHS: tuple[str, ...] = (
    "/feed",
    "/rss",
    "/atom.xml",
    "/feed.xml",
    "/index.xml",
    "/blog/feed/",
    "/blog/rss/",
    "/news/feed/",
    "/?feed=rss2",
)


def _looks_like_feed(xml_text: str) -> bool:
    prefix = xml_text.removeprefix("\ufeff").lstrip()[:64].lower()
    return (
        prefix.startswith("<?xml")
        or prefix.startswith("<rss")
        or prefix.startswith("<feed")
    )


def _parse_feed(xml_text: str) -> list[str]:
    try:
        root = ElementTree.fromstring(xml_text.removeprefix("\ufeff"))
    except ElementTree.ParseError:
        return []
    urls: list[str] = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1].lower() != "link":
            continue
        href = node.attrib.get("href") or (node.text or "").strip()
        if href:
            urls.append(href.strip())
    return urls


def _feed_urls_from_html(base_url: str, homepage_html: str) -> list[str]:
    tree = HTMLParser(homepage_html)
    feed_urls: list[str] = []
    for node in tree.css("link[rel][type]"):
        rel = (node.attributes.get("rel") or "").lower()
        feed_type = (node.attributes.get("type") or "").lower()
        href = node.attributes.get("href")
        if (
            "alternate" in rel
            and ("rss+xml" in feed_type or "atom+xml" in feed_type)
            and href
        ):
            try:
                feed_urls.append(urljoin(base_url, href))
            except ValueError:
                continue
            if len(feed_urls) >= MAX_ADVERTISED_FEEDS:
                break
    return feed_urls


def discover_feed_urls(
    base_url: str,
    *,
    homepage_html: str | None = None,
    limit: int = 200,
    fetch_text: TextFetcher = default_fetch_text,
    per_host_limit: int = 1,
    request_delay: float = 0.0,
) -> list[str]:
    """Discover feed entries; injected fetchers must be thread-safe.

    At most `per_host_limit` requests to one host run at a time, started at
    least `request_delay` seconds apart.
    """
    if limit <= 0:
        return []
    fetch_text = paced_fetcher(fetch_text, per_host_limit, request_delay)
    # Relative links of the homepage belong to the URL it was served from.
    homepage_url = base_url
    if homepage_html is None:
        homepage = fetch_text(base_url)
        if homepage.status_code == 200:
            homepage_html = homepage.text
            homepage_url = homepage.final_url or base_url
    advertised = (
        _feed_urls_from_html(homepage_url, homepage_html) if homepage_html else []
    )
    seen_probes: set[str] = set()
    probes: list[str] = []
    for candidate in (
        *advertised,
        *(
            urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
            for path in FEED_PROBE_PATHS
        ),
    ):
        clean = clean_url(candidate)
        if clean not in seen_probes:
            seen_probes.add(clean)
            probes.append(candidate)

    def fetch_feed(url: str) -> list[str]:
        fetched = fetch_text(url)
        if (
            fetched.status_code != 200
            or not fetched.text
            or not _looks_like_feed(fetched.text)
        ):
            return []
        return _parse_feed(fetched.text)

    base_netloc = urlparse(base_url).netloc
    seen_urls: set[str] = set()
    article_urls: list[str] = []
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_feed, probes)
        for feed_urls in results:
            for article_url in feed_urls:
                if not same_site(article_url, base_netloc):
                    continue
                clean = clean_url(article_url)
                if clean in seen_urls:
                    continue
                seen_urls.add(clean)
                article_urls.append(clean)
                if len(article_urls) >= limit:
                    return article_urls
    return article_urls
