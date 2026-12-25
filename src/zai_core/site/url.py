"""Pure URL normalization and filtering helpers."""

from __future__ import annotations

from urllib.parse import ParseResult, urldefrag, urlparse

import idna

from zai_core.errors import ValidationError

_DEFAULT_PORTS = {"http": 80, "https": 443}


class _UnusableUrl(ValidationError, ValueError):
    """A typed error that callers catching `ValueError` still catch."""

    def __init__(self, url: str, cause: ValueError) -> None:
        super().__init__("site-url-invalid", f"Unusable URL {url!r}: {cause}")


def host_key(parsed: ParseResult, scheme: str, *, ascii_names: bool = True) -> str:
    """The one spelling of a URL's host that host comparisons use.

    Lower case, without trailing dot, `www.` and the default port of `scheme`.
    With `ascii_names` an international name is given in its punycode form.
    Raises `ValueError` for a port that is not a port number.
    """
    host = (parsed.hostname or "").lower().rstrip(".")
    if ascii_names:
        try:
            host = idna.encode(host, uts46=True).decode("ascii")
        except (idna.IDNAError, UnicodeError):
            pass
    host = host.removeprefix("www.")
    port = parsed.port
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return host


def normalize_base_url(url: str) -> str:
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
    except ValueError as exc:
        raise _UnusableUrl(url, exc) from exc
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or parsed.path
    return f"{scheme}://{netloc}".rstrip("/")


def clean_url(url: str) -> str:
    try:
        clean, _fragment = urldefrag(url)
    except ValueError:
        return url  # `same_site` refuses it, and a fetch of it gets no answer
    return clean.rstrip("/") or clean


def canonical_site_key(url: str) -> str:
    """Return a comparison key for provider-site identity, not a fetchable URL.

    Consumers store this key, so an international host keeps the spelling it
    was given in: its Unicode and punycode forms give different keys.
    """
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        host = host_key(parsed, parsed.scheme.lower(), ascii_names=False)
    except ValueError as exc:
        raise _UnusableUrl(url, exc) from exc
    path = parsed.path.rstrip("/")
    return f"{host}{path}"


def same_site(url: str, base_netloc: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in _DEFAULT_PORTS or not parsed.hostname:
            return False
        base = urlparse(f"//{base_netloc}")
        return host_key(parsed, parsed.scheme) == host_key(base, parsed.scheme)
    except ValueError:
        return False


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
