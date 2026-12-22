"""Explicit deterministic helpers for consumer-side URL selection."""

from __future__ import annotations

from zai_core.site.clusters import bucket_urls_by_cluster, cluster_groups
from zai_core.site.url import path_depth, path_matches_prefix


def cluster_balanced_urls(
    urls: list[str],
    lastmods: dict[str, str],
    *,
    include: tuple[str, ...] | list[str] = (),
    exclude: tuple[str, ...] | list[str] = (),
    min_cluster_size: int = 4,
) -> list[str]:
    """Explicit selection helper.

    Never called by discover_site or any CLI verb; a consumer invokes it
    deliberately and judges its output.
    """
    if include:
        urls = [
            url
            for url in urls
            if any(path_matches_prefix(_path(url), prefix) for prefix in include)
        ]
    if exclude:
        urls = [
            url
            for url in urls
            if not any(path_matches_prefix(_path(url), prefix) for prefix in exclude)
        ]
    summaries = bucket_urls_by_cluster(urls, lastmods)
    members_by_prefix = cluster_groups(urls)
    large = [item for item in summaries if item.url_count >= min_cluster_size]
    tail = [item for item in summaries if item.url_count < min_cluster_size]
    original_index = {url: index for index, url in enumerate(urls)}
    used: set[str] = set()
    groups: list[list[str]] = []
    for summary in large:
        members = [
            url for url in members_by_prefix.get(summary.prefix, []) if url not in used
        ]
        members.sort(key=lambda url: (path_depth(url), original_index[url]))
        if members:
            used.update(members)
            groups.append(members)
    tail_members: list[str] = []
    for summary in tail:
        members = [
            url for url in members_by_prefix.get(summary.prefix, []) if url not in used
        ]
        used.update(members)
        tail_members.extend(members)
    tail_members.sort(key=lambda url: (path_depth(url), original_index[url]))
    if tail_members:
        groups.append(tail_members)
    balanced: list[str] = []
    while groups:
        remaining: list[list[str]] = []
        for group in groups:
            balanced.append(group[0])
            if len(group) > 1:
                remaining.append(group[1:])
        groups = remaining
    return balanced


def _path(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).path or "/"
