"""Robots.txt retrieval as a non-enforcing site signal."""

from __future__ import annotations

from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

from zai_core.site.models import RobotsResult
from zai_core.site.transport import TextFetcher, default_fetch_text


def fetch_robots(
    base_url: str,
    *,
    fetch_text: TextFetcher = default_fetch_text,
) -> tuple[RobotsResult, RobotFileParser]:
    robots_url = urljoin(base_url.rstrip("/") + "/", "robots.txt")
    parser = RobotFileParser()
    try:
        fetched = fetch_text(robots_url)
    except Exception:
        fetched = None
    if fetched is not None and fetched.status_code == 200 and fetched.text is not None:
        parser.set_url(robots_url)
        parser.parse(fetched.text.splitlines())
        seeds = tuple(parser.site_maps() or ())
        return RobotsResult("fetched", robots_url, seeds), parser
    status = (
        "missing"
        if fetched is not None and fetched.status_code == 404
        else "unreachable"
    )
    return RobotsResult(status, robots_url, ()), parser


def is_allowed(parser: RobotFileParser, url: str) -> bool:
    if not parser.entries and parser.default_entry is None:  # type: ignore[attr-defined]
        return True
    return parser.can_fetch("*", url)
