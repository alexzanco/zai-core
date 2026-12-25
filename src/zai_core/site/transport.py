"""Injectable synchronous text transport for site discovery."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch.deadline import Deadline
from zai_core.fetch.extract import text_codec
from zai_core.fetch.quality import BLOCK_PAGE_SCRIPTS, BLOCK_PAGE_TITLES
from zai_core.fetch.reader import (
    ACCEPT_ENCODING,
    BodyTooLarge,
    _read_compressed,
    open_url,
    read_body,
)

# See the 2026-07-18 transport decision: Wix serves sitemap XML to this UA.
SITE_USER_AGENT = (
    "Mozilla/5.0 AppleWebKit/537.36 "
    "(KHTML, like Gecko; compatible; Googlebot/2.1; "
    "+http://www.google.com/bot.html) "
    "Chrome/131.0.0.0 Safari/537.36"
)
MAX_RESPONSE_BYTES = 20_000_000
# Longest one request may take, redirects and body included.
TEXT_TOTAL_TIMEOUT_S = 60.0
RESOLVE_TOTAL_TIMEOUT_S = 30.0

CHALLENGE_HOSTS: dict[str, str] = {
    "validate.perfdrive.com": "imperva",
    "geo.captcha-delivery.com": "datadome",
    "ct.captcha-delivery.com": "datadome",
    "challenges.cloudflare.com": "cloudflare-challenge",
}


@dataclass(frozen=True)
class FetchedText:
    status_code: int
    text: str | None
    blocked: bool
    # URL the text came from, after redirects; None when the fetcher does not say.
    final_url: str | None = None


TextFetcher = Callable[[str], FetchedText]
XmlFetcher = Callable[[str], tuple[int, str | None]]
UrlResolver = Callable[[str], tuple[str, str | None]]


def classify_challenge_host(host: str) -> str | None:
    return CHALLENGE_HOSTS.get(host.lower().strip())


def looks_blocked(body: str) -> bool:
    return any(marker in body for marker in BLOCK_PAGE_TITLES + BLOCK_PAGE_SCRIPTS)


def default_fetch_text(
    url: str,
    *,
    user_agent: str = SITE_USER_AGENT,
    timeout: float = 15.0,
    total_timeout: float = TEXT_TOTAL_TIMEOUT_S,
) -> FetchedText:
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise IoError(
            "fetch-dependency-missing",
            "httpx is required for zai_core.site. Run `uv sync` first.",
        ) from exc

    from zai_core.fetch.public_transport import PublicOnlyTransport

    deadline = Deadline(total_timeout)
    try:
        with (
            deadline,
            httpx.Client(
                headers={"User-Agent": user_agent, "Accept-Encoding": ACCEPT_ENCODING},
                follow_redirects=False,
                timeout=timeout,
                transport=PublicOnlyTransport(),
            ) as client,
        ):
            with open_url(client, "GET", url) as (final_url, response):
                status = response.status_code
                declared = _declared_length(response.headers.get("content-length"))
                if declared is not None and declared > MAX_RESPONSE_BYTES:
                    return FetchedText(status, None, False)
                try:
                    content = read_body(response, MAX_RESPONSE_BYTES)
                except BodyTooLarge:
                    return FetchedText(status, None, False)
                if deadline.expired:
                    return FetchedText(0, None, False)
                encoding = response.encoding
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return FetchedText(0, None, False)
    # By its first bytes, not by name or type: a server that sends a .gz file
    # with `Content-Encoding: gzip` has had it decompressed already.
    if content.startswith(b"\x1f\x8b"):
        content = _gunzip_capped(content)
        if content is None:
            return FetchedText(status, None, False)
    # The charset is the server's word: only a text codec is used.
    text = content.decode(text_codec(encoding or "") or "utf-8", errors="replace")
    text = text.removeprefix("\ufeff")
    blocked = status == 403 or looks_blocked(text)
    if status != 200:
        return FetchedText(status, None, blocked)
    return FetchedText(status, text, blocked, final_url)


def _declared_length(value: str | None) -> int | None:
    try:
        length = int(value) if value is not None else None
    except ValueError:
        return None
    return length if length is not None and length >= 0 else None


def _gunzip_capped(content: bytes) -> bytes | None:
    """Every gzip member, or None for a bomb or a corrupt or truncated file."""
    import httpx

    try:
        return _read_compressed((content,), "gzip", MAX_RESPONSE_BYTES)
    except (BodyTooLarge, httpx.DecodingError):
        return None


def default_xml_fetcher(url: str) -> tuple[int, str | None]:
    from zai_core.fetch.playwright_provider import fetch_xml

    try:
        return fetch_xml(url)
    except ResourceLimitError as exc:
        # Too large or too slow reads as unavailable, as for the text fetcher.
        print(f"warning: {exc.message}", file=sys.stderr)
        return 0, None
    except IoError as exc:
        if exc.code == "playwright-unavailable":
            print(f"warning: {exc.message}", file=sys.stderr)
            return 0, None
        raise


def default_resolve_base_url(
    url: str, *, total_timeout: float = RESOLVE_TOTAL_TIMEOUT_S
) -> tuple[str, str | None]:
    """Resolve redirects with HEAD then GET, returning any challenge signal."""
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise IoError(
            "fetch-dependency-missing",
            "httpx is required for zai_core.site. Run `uv sync` first.",
        ) from exc
    from zai_core.fetch.public_transport import PublicOnlyTransport

    deadline = Deadline(total_timeout)
    with (
        deadline,
        httpx.Client(
            headers={"Accept-Encoding": ACCEPT_ENCODING},
            timeout=10.0,
            follow_redirects=False,
            transport=PublicOnlyTransport(),
        ) as client,
    ):
        # Only where the redirects end matters, so no body is read.
        try:
            with open_url(client, "HEAD", url) as (_, response):
                final_url = str(response.url)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            try:
                with open_url(client, "GET", url) as (_, response):
                    final_url = str(response.url)
            except (httpx.HTTPError, httpx.InvalidURL, ValueError):
                return url, None
    parsed = urlparse(final_url)
    resolved = f"{parsed.scheme or 'https'}://{parsed.netloc or parsed.path}".rstrip(
        "/"
    )
    return resolved, classify_challenge_host(parsed.netloc.lower())
