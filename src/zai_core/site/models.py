"""JSON-shaped immutable models for site inventory and signals."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class DiscoveredUrl:
    url: str
    provenance: Literal["sitemap", "feed", "seed", "bfs"]
    lastmod: str | None


@dataclass(frozen=True)
class RobotsResult:
    status: Literal["fetched", "missing", "unreachable"]
    source_url: str
    sitemap_seeds: tuple[str, ...]


@dataclass(frozen=True)
class ClusterSummary:
    prefix: str
    url_count: int
    sample_urls: tuple[str, ...]
    newest_lastmod: str | None


@dataclass(frozen=True)
class HotPath:
    prefix: str
    kind: Literal["feed", "archive", "static"]
    page_count: int
    examples: tuple[str, ...]


@dataclass(frozen=True)
class SitemapHealth:
    status: Literal["fresh", "stale", "partial", "missing", "blocked"]
    sitemap_url_count: int
    discovered_total: int
    newest_lastmod: str | None
    checked_at: str
    feed_url_count: int


@dataclass(frozen=True)
class LinkCandidate:
    kind: Literal["subdomain", "social", "external", "contact"]
    handle: str | None
    domain: str | None
    url: str
    platform: str | None
    occurrences: int
    source_zone: Literal["nav", "footer", "body", "header"]
    phone: str | None = None
    email: str | None = None


@dataclass(frozen=True)
class SiteInspection:
    base_url: str
    resolved_url: str
    robots: RobotsResult
    sitemap_health: SitemapHealth
    feed_urls: tuple[str, ...]
    challenge_vendor: str | None
    checked_at: str


@dataclass(frozen=True)
class SiteDiscovery:
    base_url: str
    urls: tuple[DiscoveredUrl, ...]
    sitemap_document_count: int
    seeds_blocked: int
    clusters: tuple[ClusterSummary, ...]
    hot_paths: tuple[HotPath, ...]
    sitemap_health: SitemapHealth
    robots: RobotsResult
    truncated: bool
