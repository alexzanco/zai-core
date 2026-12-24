"""HTTP transport for the shared fetch pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

from zai_core.errors import IoError, ResourceLimitError

# A current Chrome's reduced User-Agent. Servers drop clients claiming a
# browser years out of date: one small business site resets the stream for any
# `Chrome/126` and answers `Chrome/141` and later (2026-12-13). Keep the major
# version near the Chromium Playwright installs, which is what render mode sends.
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)
FETCH_MAX_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 20


@dataclass(frozen=True)
class FetchedResponse:
    content: bytes
    status_code: int
    encoding: str | None = None
    content_type: str | None = None
    # URL of the last hop, after redirects. None when a caller built the response
    # without one (for example a test double).
    final_url: str | None = None


def http_get(
    url: str,
    *,
    user_agent: str = UA,
    timeout: float = 30.0,
    max_bytes: int = FETCH_MAX_BYTES,
) -> FetchedResponse:
    """Fetch a URL within ``max_bytes`` and return bytes and metadata."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise IoError(
            "fetch-dependency-missing",
            "httpx is required for zai_core.fetch. Run `uv sync` first.",
        ) from exc

    from zai_core.fetch.public_transport import PublicOnlyTransport, non_public_cause

    request_url = url
    try:
        # Every hop connects through the public-host check, so a public first
        # hop cannot redirect the host into its own loopback or LAN.
        with httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=False,
            transport=PublicOnlyTransport(),
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                with client.stream("GET", request_url) as response:
                    declared_length = _content_length(
                        response.headers.get("content-length")
                    )
                    if declared_length is not None and declared_length > max_bytes:
                        raise _byte_limit_error(request_url, declared_length, max_bytes)

                    if response.is_redirect:
                        location = response.headers.get("location")
                        if location is None:
                            break
                        request_url = urljoin(str(response.url), location)
                        continue

                    content = _read_limited(
                        response.iter_bytes(), request_url, max_bytes
                    )
                    content_type = (response.headers.get("content-type") or "").split(
                        ";", 1
                    )[0].strip().lower() or None
                    return FetchedResponse(
                        content=content,
                        status_code=response.status_code,
                        encoding=response.encoding,
                        content_type=content_type,
                        final_url=request_url,
                    )
    except ResourceLimitError:
        raise
    except httpx.HTTPError as exc:
        refused = non_public_cause(exc)
        if refused is not None:
            raise IoError(
                "fetch-non-public-host",
                f"Refused to fetch {request_url}: {refused}",
            ) from exc
        raise IoError("fetch-failed", f"Could not fetch {url}: {exc}") from exc

    raise IoError(
        "fetch-too-many-redirects",
        f"Could not fetch {url}: exceeded {MAX_REDIRECTS} redirects.",
    )


def _content_length(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        length = int(value)
    except ValueError:
        return None
    return length if length >= 0 else None


def _read_limited(chunks: object, url: str, max_bytes: int) -> bytes:
    content = bytearray()
    for chunk in chunks:  # type: ignore[union-attr]
        remaining = max_bytes + 1 - len(content)
        content.extend(chunk[:remaining])
        if len(content) > max_bytes:
            raise _byte_limit_error(url, len(content), max_bytes)
    return bytes(content)


def _byte_limit_error(
    url: str, observed_bytes: int, allowed_bytes: int
) -> ResourceLimitError:
    return ResourceLimitError(
        "fetch-byte-limit-exceeded",
        f"Fetch for {url} exceeded the {allowed_bytes}-byte limit "
        f"({observed_bytes} bytes observed).",
        {"url": url, "observed_bytes": observed_bytes, "allowed_bytes": allowed_bytes},
    )
