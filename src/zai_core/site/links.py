"""Pure extraction of outbound link candidates from HTML."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

from selectolax.parser import HTMLParser, Node

from zai_core.site.models import LinkCandidate
from zai_core.site.url import host_key

CandidateKind = Literal["subdomain", "social", "external", "contact"]
SourceZone = Literal["nav", "footer", "body", "header"]

_SOCIAL_HOSTS = {
    "t.me": "telegram",
    "telegram.me": "telegram",
    "wa.me": "whatsapp",
    "api.whatsapp.com": "whatsapp",
    "youtube.com": "youtube",
    "www.youtube.com": "youtube",
    "youtu.be": "youtube",
    "m.youtube.com": "youtube",
    "tiktok.com": "tiktok",
    "www.tiktok.com": "tiktok",
    "instagram.com": "instagram",
    "www.instagram.com": "instagram",
    "x.com": "x",
    "www.x.com": "x",
    "twitter.com": "x",
    "www.twitter.com": "x",
    "facebook.com": "facebook",
    "www.facebook.com": "facebook",
    "vk.com": "vk",
    "www.vk.com": "vk",
    "ok.ru": "ok",
    "www.ok.ru": "ok",
    "linkedin.com": "linkedin",
    "www.linkedin.com": "linkedin",
    "de.linkedin.com": "linkedin",
    "github.com": "github",
    "www.github.com": "github",
}
_SKIP_SCHEMES = ("javascript:",)
# LinkedIn handles live under a section segment; anything else has no handle.
_LINKEDIN_SECTIONS = {"in", "company", "school", "showcase"}
# GitHub first segments that are site chrome, not user/org names.
_GITHUB_NON_HANDLES = {
    "about",
    "collections",
    "contact",
    "features",
    "join",
    "login",
    "marketplace",
    "orgs",
    "pricing",
    "search",
    "sponsors",
    "topics",
    "trending",
}
_ZONE_PRIORITY: dict[SourceZone, int] = {
    "nav": 0,
    "header": 1,
    "footer": 2,
    "body": 3,
}
_NO_HANDLE_SEGMENTS = {
    "",
    "joinchat",
    "share",
    "shares",
    "intent",
    "channel",
    "c",
    "post",
    "watch",
    "shorts",
    "reel",
    "reels",
    "p",
    "sharelink",
}


@dataclass
class _MutableCandidate:
    kind: CandidateKind
    handle: str | None
    domain: str | None
    url: str
    platform: str | None
    occurrences: int
    source_zone: SourceZone
    phone: str | None = None
    email: str | None = None

    def merge(self, zone: SourceZone) -> None:
        self.occurrences += 1
        if _ZONE_PRIORITY[zone] < _ZONE_PRIORITY[self.source_zone]:
            self.source_zone = zone


def _site_hosts(base_host: str) -> tuple[str, set[str]]:
    root = base_host[4:] if base_host.startswith("www.") else base_host
    return root, {root, f"www.{root}"}


def _extract_zone(node: Node) -> SourceZone:
    parent = node.parent
    while parent is not None:
        if parent.tag in {"nav", "header", "footer"}:
            return parent.tag
        parent = parent.parent
    return "body"


def _canonicalize_href(href: str, base_url: str) -> str | None:
    candidate = href.strip()
    if (
        not candidate
        or candidate.startswith("#")
        or candidate.lower().startswith(_SKIP_SCHEMES)
    ):
        return None
    absolute, _fragment = urldefrag(urljoin(base_url, candidate))
    parsed = urlparse(absolute)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return parsed.geturl()


def _normalize_phone(raw: str) -> str | None:
    digits = "".join(character for character in raw if character.isdigit())
    return f"+{digits}" if 7 <= len(digits) <= 15 else None


def _contact_from_href(href: str) -> tuple[str | None, str | None] | None:
    """Return (phone, email) for a tel:/mailto: href, or None if unusable."""
    lowered = href.lower()
    if lowered.startswith("tel:"):
        phone = _normalize_phone(href[4:])
        return (phone, None) if phone else None
    if lowered.startswith("mailto:"):
        address = href[7:].split("?", 1)[0].strip().lower()
        local, _, domain = address.partition("@")
        if local and "." in domain:
            return (None, address)
        return None
    return None


def _extract_phone(platform: str, parsed) -> str | None:
    first = next((part for part in parsed.path.split("/") if part), "")
    if platform == "whatsapp":
        raw = (
            (parse_qs(parsed.query).get("phone") or [""])[0]
            if parsed.netloc.lower() == "api.whatsapp.com"
            else first
        )
        return _normalize_phone(raw)
    if platform == "telegram" and first.startswith("+") and first[1:].isdigit():
        return _normalize_phone(first)
    return None


def _extract_handle(platform: str, parsed) -> str | None:
    first = next((part for part in parsed.path.split("/") if part), "")
    if not first:
        return None
    normalized = first.lower()
    if platform == "telegram":
        if first.startswith("+") or normalized in _NO_HANDLE_SEGMENTS:
            return None
        return first if first.startswith("@") else f"@{first}"
    if platform == "whatsapp":
        return None
    if platform == "youtube":
        return first if first.startswith("@") else None
    if platform == "tiktok":
        return first if first.startswith("@") else None
    if platform == "linkedin":
        segments = [part for part in parsed.path.split("/") if part]
        if normalized in _LINKEDIN_SECTIONS and len(segments) >= 2:
            return f"@{segments[1]}"
        return None
    if platform == "github":
        if normalized in _GITHUB_NON_HANDLES:
            return None
        return f"@{first}"
    if platform in {"instagram", "x", "facebook", "vk", "ok"}:
        if normalized in _NO_HANDLE_SEGMENTS:
            return None
        return first if first.startswith("@") else f"@{first}"
    return None


def extract_link_candidates(
    html: str,
    *,
    base_url: str,
    min_occurrences: int = 1,
) -> list[LinkCandidate]:
    if not html.strip():
        return []
    try:
        base = urlparse(base_url)
        base_host = base.netloc.lower()
        if not base_host:
            return []
        own_host = host_key(base, base.scheme)
        root_host, site_hosts = _site_hosts(host_key(base, base.scheme))
    except ValueError:
        return []
    deduped: dict[
        tuple[
            CandidateKind,
            str | None,
            str | None,
            str | None,
            str | None,
            str | None,
        ],
        _MutableCandidate,
    ] = {}
    for link in HTMLParser(html).css("a"):
        href = link.attributes.get("href")
        if not href:
            continue
        contact = _contact_from_href(href.strip())
        if contact is not None:
            contact_phone, contact_email = contact
            contact_url = (
                f"tel:{contact_phone}" if contact_phone else f"mailto:{contact_email}"
            )
            key = ("contact", None, None, None, contact_phone, contact_email)
            existing = deduped.get(key)
            if existing:
                existing.merge(_extract_zone(link))
            else:
                deduped[key] = _MutableCandidate(
                    "contact",
                    None,
                    None,
                    contact_url,
                    None,
                    1,
                    _extract_zone(link),
                    contact_phone,
                    contact_email,
                )
            continue
        try:
            absolute = _canonicalize_href(href, base_url)
            if not absolute:
                continue
            parsed = urlparse(absolute)
            comparable = host_key(parsed, parsed.scheme)
        except ValueError:
            continue  # one malformed link costs only itself
        host = parsed.netloc.lower()
        if host in site_hosts or comparable == own_host:
            continue
        zone = _extract_zone(link)
        handle = None
        domain = None
        platform = None
        phone = None
        if host.endswith(f".{root_host}") and host not in site_hosts:
            kind: CandidateKind = "subdomain"
            domain = host
        elif host in _SOCIAL_HOSTS:
            kind = "social"
            platform = _SOCIAL_HOSTS[host]
            handle = _extract_handle(platform, parsed)
            phone = _extract_phone(platform, parsed)
        else:
            kind = "external"
            domain = host
        key = (kind, platform, handle, domain, phone, None)
        existing = deduped.get(key)
        if existing:
            existing.merge(zone)
        else:
            deduped[key] = _MutableCandidate(
                kind, handle, domain, absolute, platform, 1, zone, phone
            )
    candidates = [
        LinkCandidate(
            item.kind,
            item.handle,
            item.domain,
            item.url,
            item.platform,
            item.occurrences,
            item.source_zone,
            item.phone,
            item.email,
        )
        for item in deduped.values()
        if item.occurrences >= min_occurrences
    ]
    externals = sorted(
        (item for item in candidates if item.kind == "external"),
        key=lambda item: (-item.occurrences, item.domain or item.url),
    )[:20]
    others = [item for item in candidates if item.kind != "external"]
    return sorted(
        [*others, *externals],
        key=lambda item: (
            -item.occurrences,
            _ZONE_PRIORITY[item.source_zone],
            item.domain or item.handle or item.url,
        ),
    )
