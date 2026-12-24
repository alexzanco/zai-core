"""Deterministic site inventory and signals; skills decide which URLs matter.

Needs the `fetch` extra: `pip install 'zai-core-python[fetch]'`.
"""

from zai_core._extras import require_extra

require_extra("fetch", ("selectolax", "markitdown", "playwright"))

from zai_core.site.inspect import discover_site, inspect_site
from zai_core.site.links import extract_link_candidates
from zai_core.site.models import (
    ClusterSummary,
    DiscoveredUrl,
    HotPath,
    LinkCandidate,
    RobotsResult,
    SiteDiscovery,
    SiteInspection,
    SitemapHealth,
)
from zai_core.site.select import cluster_balanced_urls
from zai_core.site.transport import SITE_USER_AGENT
from zai_core.site.url import canonical_site_key

__all__ = [
    "SITE_USER_AGENT",
    "ClusterSummary",
    "DiscoveredUrl",
    "HotPath",
    "LinkCandidate",
    "RobotsResult",
    "SiteDiscovery",
    "SiteInspection",
    "SitemapHealth",
    "cluster_balanced_urls",
    "canonical_site_key",
    "discover_site",
    "extract_link_candidates",
    "inspect_site",
]
