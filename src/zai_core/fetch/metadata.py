"""Closed, typed metadata extraction for HTML pages."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from zai_core.fetch.extract import decode_html_bytes
from zai_core.fetch.nesting import cap_depth


@dataclass(frozen=True)
class PageMetadata:
    title: str | None
    description: str | None
    language: str | None
    canonical_url: str | None
    og_title: str | None
    og_description: str | None
    og_image: str | None


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return value or None


def _meta(tree: HTMLParser, key: str) -> str | None:
    for node in tree.css("meta"):
        name = (node.attributes.get("name") or "").strip().casefold()
        prop = (node.attributes.get("property") or "").strip().casefold()
        if key.casefold() in {name, prop}:
            value = _clean(node.attributes.get("content"))
            if value:
                return value
    return None


def _absolute(base_url: str, href: str) -> str | None:
    try:
        return urljoin(base_url, href)
    except ValueError:
        return None


def extract_page_metadata(html: bytes, base_url: str) -> PageMetadata:
    """Extract declared metadata without language detection or extras."""
    tree = HTMLParser(cap_depth(decode_html_bytes(html)))
    title_node = tree.css_first("title")
    title = _clean(title_node.text(strip=True) if title_node else None)
    html_node = tree.css_first("html")
    language = _clean(html_node.attributes.get("lang") if html_node else None)
    canonical = None
    for node in tree.css("link"):
        rel = (node.attributes.get("rel") or "").casefold().split()
        if "canonical" in rel:
            href = _clean(node.attributes.get("href"))
            if href and (canonical := _absolute(base_url, href)):
                break
    image = _meta(tree, "og:image")
    return PageMetadata(
        title=title,
        description=_meta(tree, "description"),
        language=language,
        canonical_url=canonical,
        og_title=_meta(tree, "og:title"),
        og_description=_meta(tree, "og:description"),
        og_image=_absolute(base_url, image) if image else None,
    )
