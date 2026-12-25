"""Pure sitemap-health classification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from zai_core.site.models import SitemapHealth


def _parse_lastmod(value: str) -> datetime | None:
    candidate = value.strip()
    if not candidate:
        return None
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.fromisoformat(candidate[:10])
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        return None


def classify_sitemap_health(
    *,
    sitemap_url_count: int,
    discovered_total: int,
    sitemap_lastmods: list[str],
    feed_url_count: int,
    now_utc: datetime,
    stale_days: int = 30,
    partial_delta_pct: float = 0.20,
    seeds_blocked_count: int = 0,
) -> SitemapHealth:
    checked_at = now_utc.isoformat()
    parsed = [
        value for raw in sitemap_lastmods if (value := _parse_lastmod(raw)) is not None
    ]
    newest_dt = max(parsed) if parsed else None
    newest = newest_dt.isoformat() if newest_dt is not None else None
    if sitemap_url_count == 0 and seeds_blocked_count > 0:
        status = "blocked"
    elif sitemap_url_count == 0:
        status = "missing"
    elif discovered_total > sitemap_url_count * (1 + partial_delta_pct):
        status = "partial"
    elif newest_dt is not None and newest_dt < now_utc - timedelta(days=stale_days):
        status = "stale"
    else:
        status = "fresh"
    return SitemapHealth(
        status,
        sitemap_url_count,
        discovered_total,
        newest,
        checked_at,
        feed_url_count,
    )
