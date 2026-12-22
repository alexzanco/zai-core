"""Pure URL normalization and filtering helpers."""

from __future__ import annotations

from urllib.parse import urldefrag, urlparse


def normalize_base_url(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or parsed.path
    return f"{scheme}://{netloc}".rstrip("/")


def clean_url(url: str) -> str:
    clean, _fragment = urldefrag(url)
    return clean.rstrip("/") or clean


def canonical_site_key(url: str) -> str:
    """Return a comparison key for provider-site identity, not a fetchable URL."""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = _root_host(parsed.hostname or "")
    port = parsed.port
    if port is not None and not (
        (parsed.scheme.lower() == "http" and port == 80)
        or (parsed.scheme.lower() == "https" and port == 443)
    ):
        host = f"{host}:{port}"
    path = parsed.path.rstrip("/")
    return f"{host}{path}"


def _root_host(netloc: str) -> str:
    host = netloc.lower().split("@")[-1]
    if host.startswith("www."):
        host = host[4:]
    return host


def same_site(url: str, base_netloc: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and _root_host(parsed.netloc) == _root_host(base_netloc)
    )


def matches_filter(
    url: str,
    path_prefix: str | None,
    keywords: list[str] | tuple[str, ...] | None,
) -> bool:
    if path_prefix is None and not keywords:
        return True
    path = urlparse(url).path or "/"
    if path_prefix and not path.startswith(path_prefix):
        return False
    normalized = [keyword.lower() for keyword in keywords or () if keyword]
    return not normalized or any(keyword in path.lower() for keyword in normalized)


def path_depth(url: str) -> int:
    return len([part for part in urlparse(url).path.split("/") if part])


def path_matches_prefix(path: str, prefix: str) -> bool:
    normalized = "/" + prefix.strip("/")
    return path == normalized or path.startswith(f"{normalized}/")
