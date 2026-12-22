"""URL clustering and deterministic hot-path signals."""

from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import unquote, urlparse

from zai_core.site.models import ClusterSummary, HotPath

_YEAR_SEGMENT = re.compile(r"^\d{4}$")
_GENERIC_SEGMENTS = {"", "page", "p"}
_FEED_KEYWORDS = (
    "blog",
    "post",
    "news",
    "article",
    "event-details",
    "nachrichten",
    "stati",
    "novosti",
)
_DATE_PATTERN = re.compile(r"/\d{4}(?:/\d{1,2})?(?:/\d{1,2})?/")


def _prefix_candidates(url: str) -> tuple[str, str]:
    path = unquote(urlparse(url).path or "/")
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return "/", "/"
    first = f"/{segments[0]}/"
    if len(segments) == 1:
        return first, first
    return first, f"/{segments[0]}/{segments[1]}/"


def _cluster_key_from_counts(first_counts: dict[str, int], url: str) -> str:
    first, second = _prefix_candidates(url)
    first_segment = first.strip("/")
    if first_segment in _GENERIC_SEGMENTS or _YEAR_SEGMENT.fullmatch(first_segment):
        return second
    if first == second and first_counts[first] == 1:
        return "/"
    if first_counts[first] >= 3:
        return first
    return second


def cluster_groups(urls: list[str]) -> dict[str, list[str]]:
    first_counts: dict[str, int] = defaultdict(int)
    for url in urls:
        first_counts[_prefix_candidates(url)[0]] += 1
    clusters: dict[str, list[str]] = defaultdict(list)
    for url in urls:
        clusters[_cluster_key_from_counts(first_counts, url)].append(url)
    return dict(clusters)


def bucket_urls_by_cluster(
    urls: list[str],
    lastmods: dict[str, str],
    *,
    sample_size: int = 50,
) -> list[ClusterSummary]:
    summaries: list[ClusterSummary] = []
    for prefix, members in cluster_groups(urls).items():
        with_lastmod = sorted(
            (url for url in members if lastmods.get(url)),
            key=lambda url: lastmods[url],
            reverse=True,
        )
        without_lastmod = sorted(url for url in members if not lastmods.get(url))
        newest = max(
            (lastmods[url] for url in members if lastmods.get(url)), default=None
        )
        summaries.append(
            ClusterSummary(
                prefix,
                len(members),
                tuple([*with_lastmod, *without_lastmod][:sample_size]),
                newest,
            )
        )
    summaries.sort(key=lambda item: (-item.url_count, item.prefix))
    return summaries


def detect_hot_paths(
    urls: list[str],
    *,
    feed_urls: set[str] | None = None,
    min_cluster_size: int = 4,
) -> list[HotPath]:
    feeds = feed_urls or set()
    hot_paths: list[HotPath] = []
    for prefix, members in cluster_groups(urls).items():
        if prefix == "/" or len(members) < min_cluster_size:
            continue
        decoded_prefix = unquote(prefix).lower()
        feed_matches = any(keyword in decoded_prefix for keyword in _FEED_KEYWORDS)
        feed_origin = any(url in feeds for url in members)
        date_matches = sum(
            bool(_DATE_PATTERN.search(unquote(urlparse(url).path or "/")))
            for url in members
        )
        if feed_matches or feed_origin or date_matches >= 3:
            kind = "feed"
        elif len(members) >= min_cluster_size * 2:
            kind = "archive"
        else:
            kind = "static"
        hot_paths.append(HotPath(prefix, kind, len(members), tuple(members[:3])))
    hot_paths.sort(key=lambda item: item.page_count, reverse=True)
    return hot_paths[:10]
