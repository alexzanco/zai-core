"""Bounded recursive sitemap walking and optional shallow BFS discovery."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlparse
from xml.etree import ElementTree

from selectolax.parser import HTMLParser

from zai_core.site.transport import (
    TextFetcher,
    XmlFetcher,
    default_fetch_text,
    looks_blocked,
)
from zai_core.site.url import clean_url, matches_filter, same_site

# Requests per walk, failed ones included.
MAX_SITEMAP_DOCUMENTS = 100
MAX_SITEMAP_DEPTH = 3
MAX_TOTAL_URLS = 10_000


@dataclass(frozen=True)
class SitemapWalk:
    urls: tuple[str, ...]
    lastmods: dict[str, str]
    document_count: int
    seeds_blocked: int


def parse_sitemap_document(
    xml_text: str,
) -> list[tuple[str, str | None, bool]]:
    try:
        root = ElementTree.fromstring(xml_text.removeprefix("\ufeff"))
    except ElementTree.ParseError:
        return []
    is_index = root.tag.rsplit("}", 1)[-1].lower() == "sitemapindex"
    locs: list[tuple[str, str | None, bool]] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1].lower()
        if tag not in {"url", "sitemap"}:
            continue
        loc = None
        lastmod = None
        for child in node:
            child_tag = child.tag.rsplit("}", 1)[-1].lower()
            text = child.text.strip() if child.text else None
            if child_tag == "loc" and text:
                loc = text
            elif child_tag == "lastmod" and text:
                lastmod = text
        if loc:
            locs.append((loc, lastmod, tag == "sitemap" or is_index))
    return locs


def walk_sitemaps(
    base_url: str,
    *,
    seeds: Sequence[str] = (),
    fetch_text: TextFetcher = default_fetch_text,
    xml_fetcher: XmlFetcher | None = None,
) -> SitemapWalk:
    # The two default names are always tried, however many seeds robots.txt has.
    candidates = [
        *list(dict.fromkeys(seeds))[: MAX_SITEMAP_DOCUMENTS - 2],
        urljoin(base_url.rstrip("/") + "/", "sitemap.xml"),
        urljoin(base_url.rstrip("/") + "/", "sitemap_index.xml"),
    ]
    pending = deque((seed, 0) for seed in candidates)
    base_netloc = urlparse(base_url).netloc
    seen_sitemaps: set[str] = set()
    seen_urls: set[str] = set()
    urls: list[str] = []
    lastmods: dict[str, str] = {}
    document_count = 0
    seeds_blocked = 0
    while pending and len(seen_sitemaps) < MAX_SITEMAP_DOCUMENTS:
        sitemap_url, depth = pending.popleft()
        sitemap_url = clean_url(sitemap_url)
        if sitemap_url in seen_sitemaps or depth > MAX_SITEMAP_DEPTH:
            continue
        seen_sitemaps.add(sitemap_url)
        fetched = fetch_text(sitemap_url)
        text = fetched.text
        blocked = fetched.blocked
        if blocked and xml_fetcher is not None:
            status, fallback = xml_fetcher(sitemap_url)
            if status == 200 and fallback and not looks_blocked(fallback):
                text = fallback
                blocked = False
            else:
                text = None
        if blocked:
            seeds_blocked += 1
        if (
            not text
            or fetched.status_code != 200
            and not (xml_fetcher is not None and not blocked)
        ):
            continue
        document_count += 1
        for loc, lastmod, is_child in parse_sitemap_document(text):
            lower_loc = loc.lower()
            if is_child or lower_loc.endswith(".xml") or lower_loc.endswith(".xml.gz"):
                if same_site(loc, base_netloc):
                    pending.append((loc, depth + 1))
                continue
            clean = clean_url(loc)
            if not same_site(clean, base_netloc):
                continue
            if clean not in seen_urls:
                seen_urls.add(clean)
                urls.append(clean)
            if lastmod:
                lastmods[clean] = lastmod
            if len(urls) >= MAX_TOTAL_URLS:
                return SitemapWalk(tuple(urls), lastmods, document_count, seeds_blocked)
    return SitemapWalk(tuple(urls), lastmods, document_count, seeds_blocked)


def bfs_discover(
    base_url: str,
    *,
    limit: int,
    path_prefix: str | None = None,
    keywords: Sequence[str] = (),
    fetch_text: TextFetcher = default_fetch_text,
) -> list[str]:
    if limit <= 0:
        return []
    base_netloc = urlparse(base_url).netloc
    queue = deque([(base_url, 0)])
    visited: set[str] = set()
    discovered: list[str] = []
    while queue and len(discovered) < limit:
        current, depth = queue.popleft()
        # `current` keeps its trailing slash for the request and as the base of
        # relative links; `clean` only tells pages apart.
        clean = clean_url(current)
        if clean in visited or depth > 2:
            continue
        visited.add(clean)
        if same_site(clean, base_netloc) and matches_filter(
            clean, path_prefix, tuple(keywords)
        ):
            discovered.append(clean)
        fetched = fetch_text(current)
        if not fetched.text or fetched.status_code != 200 or depth == 2:
            continue
        tree = HTMLParser(fetched.text)
        # A frameset root has no anchors of its own; its pages are the frames.
        for node in tree.css("a[href], frame[src], iframe[src]"):
            href = node.attributes.get("href") or node.attributes.get("src")
            if not href:
                continue
            try:
                candidate = urldefrag(urljoin(fetched.final_url or current, href))[0]
            except ValueError:
                continue
            if (
                same_site(candidate, base_netloc)
                and clean_url(candidate) not in visited
            ):
                queue.append((candidate, depth + 1))
            if len(queue) + len(discovered) >= limit * 2:
                break
    return discovered[:limit]
