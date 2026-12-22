from datetime import UTC, datetime
from typing import get_args, get_type_hints

from zai_core.site.health import classify_sitemap_health
from zai_core.site.models import SitemapHealth

NOW = datetime(2026, 7, 18, tzinfo=UTC)


def _health(**overrides):
    values = {
        "sitemap_url_count": 10,
        "discovered_total": 10,
        "sitemap_lastmods": ["2026-07-17T00:00:00Z"],
        "feed_url_count": 0,
        "now_utc": NOW,
    }
    values.update(overrides)
    return classify_sitemap_health(**values)


def test_all_health_statuses_and_lastmod_tolerance() -> None:
    assert _health().status == "fresh"
    assert _health(sitemap_lastmods=["2020-01-01"]).status == "stale"
    assert _health(discovered_total=13).status == "partial"
    assert _health(sitemap_url_count=0, sitemap_lastmods=[]).status == "missing"
    assert (
        _health(
            sitemap_url_count=0,
            sitemap_lastmods=[],
            seeds_blocked_count=1,
        ).status
        == "blocked"
    )
    statuses = get_args(get_type_hints(SitemapHealth)["status"])
    assert set(statuses) == {"fresh", "stale", "partial", "missing", "blocked"}
