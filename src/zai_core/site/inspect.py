"""Public composition entry points for site inspection and discovery."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlparse

from zai_core.errors import ValidationError
from zai_core.site.clusters import bucket_urls_by_cluster, detect_hot_paths
from zai_core.site.feeds import discover_feed_urls
from zai_core.site.health import classify_sitemap_health
from zai_core.site.models import DiscoveredUrl, SiteDiscovery, SiteInspection
from zai_core.site.pacing import paced_fetcher
from zai_core.site.robots import fetch_robots
from zai_core.site.sitemap import MAX_TOTAL_URLS, bfs_discover, walk_sitemaps
from zai_core.site.transport import (
    TextFetcher,
    UrlResolver,
    XmlFetcher,
    default_fetch_text,
    default_resolve_base_url,
    default_xml_fetcher,
)
from zai_core.site.url import clean_url, matches_filter, normalize_base_url, same_site


def inspect_site(
    url: str,
    *,
    fetch_text: TextFetcher = default_fetch_text,
    xml_fetcher: XmlFetcher | None = default_xml_fetcher,
    resolve_redirects: bool = True,
    resolve_url: UrlResolver = default_resolve_base_url,
    per_host_limit: int = 1,
    request_delay: float = 0.0,
) -> SiteInspection:
    fetch_text = paced_fetcher(fetch_text, per_host_limit, request_delay)
    base_url = normalize_base_url(url)
    resolved_url, challenge_vendor = (
        resolve_url(base_url) if resolve_redirects else (base_url, None)
    )
    robots, _parser = fetch_robots(resolved_url, fetch_text=fetch_text)
    walk = walk_sitemaps(
        resolved_url,
        seeds=robots.sitemap_seeds,
        fetch_text=fetch_text,
        xml_fetcher=xml_fetcher,
    )
    feeds = discover_feed_urls(resolved_url, limit=20, fetch_text=fetch_text)
    now = datetime.now(UTC)
    health = classify_sitemap_health(
        sitemap_url_count=len(walk.urls),
        discovered_total=len(set(walk.urls) | set(feeds)),
        sitemap_lastmods=list(walk.lastmods.values()),
        feed_url_count=len(feeds),
        now_utc=now,
        seeds_blocked_count=walk.seeds_blocked,
    )
    return SiteInspection(
        base_url,
        resolved_url,
        robots,
        health,
        tuple(feeds),
        challenge_vendor,
        now.isoformat(),
    )


def discover_site(
    url: str,
    *,
    limit: int = 500,
    bfs: bool = False,
    path_prefix: str | None = None,
    keywords: tuple[str, ...] | list[str] = (),
    seeds: tuple[str, ...] | list[str] = (),
    fetch_text: TextFetcher = default_fetch_text,
    xml_fetcher: XmlFetcher | None = default_xml_fetcher,
    per_host_limit: int = 1,
    request_delay: float = 0.0,
) -> SiteDiscovery:
    if limit <= 0:
        raise ValidationError(
            "site-limit-invalid",
            "--limit must be greater than zero. Example: zfetch site discover "
            "https://example.com --limit 500.",
        )
    fetch_text = paced_fetcher(fetch_text, per_host_limit, request_delay)
    base_url = normalize_base_url(url)
    base_netloc = urlparse(base_url).netloc
    robots, _parser = fetch_robots(base_url, fetch_text=fetch_text)
    walk = walk_sitemaps(
        base_url,
        seeds=robots.sitemap_seeds,
        fetch_text=fetch_text,
        xml_fetcher=xml_fetcher,
    )
    all_sitemap = list(walk.urls)
    filtered_sitemap = [
        item
        for item in all_sitemap
        if matches_filter(item, path_prefix, tuple(keywords))
    ]
    if path_prefix and len(filtered_sitemap) < 3:
        filtered_seen = set(filtered_sitemap)
        sitemap_urls = [
            *filtered_sitemap,
            *[item for item in all_sitemap if item not in filtered_seen],
        ]
    else:
        sitemap_urls = filtered_sitemap
    feed_limit = min(MAX_TOTAL_URLS, max(200, limit + 1))
    feeds = discover_feed_urls(base_url, limit=feed_limit, fetch_text=fetch_text)
    seed_urls = [
        clean_url(item)
        for item in seeds
        if same_site(clean_url(item), base_netloc)
        and matches_filter(clean_url(item), path_prefix, tuple(keywords))
    ]

    provenance: dict[str, str] = {}
    merged: list[str] = []
    for source, candidates in (
        ("sitemap", sitemap_urls),
        ("feed", feeds),
        ("seed", seed_urls),
    ):
        for candidate in candidates:
            if candidate not in provenance:
                provenance[candidate] = source
                merged.append(candidate)

    should_bfs = not merged or (bfs and len(merged) < limit)
    if should_bfs:
        bfs_urls = bfs_discover(
            base_url,
            limit=limit,
            path_prefix=path_prefix,
            keywords=tuple(keywords),
            fetch_text=fetch_text,
        )
        for candidate in bfs_urls:
            if candidate not in provenance:
                provenance[candidate] = "bfs"
                merged.append(candidate)

    full_same_site: list[str] = []
    full_seen: set[str] = set()
    for candidate in (*all_sitemap, *feeds, *seed_urls, *merged):
        if same_site(candidate, base_netloc) and candidate not in full_seen:
            full_seen.add(candidate)
            full_same_site.append(candidate)
    clusters = bucket_urls_by_cluster(full_same_site, walk.lastmods)
    hot_paths = detect_hot_paths(full_same_site, feed_urls=set(feeds))
    now = datetime.now(UTC)
    health = classify_sitemap_health(
        sitemap_url_count=len(all_sitemap),
        discovered_total=len(full_same_site),
        sitemap_lastmods=list(walk.lastmods.values()),
        feed_url_count=len(feeds),
        now_utc=now,
        seeds_blocked_count=walk.seeds_blocked,
    )
    discovered = tuple(
        DiscoveredUrl(
            candidate,
            provenance[candidate],  # type: ignore[arg-type]
            walk.lastmods.get(candidate),
        )
        for candidate in merged[:limit]
    )
    return SiteDiscovery(
        base_url,
        discovered,
        walk.document_count,
        walk.seeds_blocked,
        tuple(clusters),
        tuple(hot_paths),
        health,
        robots,
        len(merged) > limit,
    )
