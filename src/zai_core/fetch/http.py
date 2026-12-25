"""HTTP transport for the shared fetch pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch.deadline import Deadline, deadline_error
from zai_core.fetch.reader import (
    ACCEPT_ENCODING,
    MAX_REDIRECTS,
    BodyTooLarge,
    open_url,
    read_body,
)

# A current Chrome's reduced User-Agent. Servers drop clients claiming a
# browser years out of date: one small business site resets the stream for any
# `Chrome/126` and answers `Chrome/141` and later (2026-12-13). Keep the major
# version near the Chromium Playwright installs, which is what render mode sends.
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)
FETCH_MAX_BYTES = 50 * 1024 * 1024
# Longest one `http_get` may take, redirects and body included.
FETCH_TOTAL_TIMEOUT_S = 120.0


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
    total_timeout: float | None = None,
) -> FetchedResponse:
    """Fetch a URL within ``max_bytes`` and return bytes and metadata.

    ``timeout`` limits each connect and read. ``total_timeout`` limits the whole
    call, redirects included; the default is 120 seconds, or ``timeout`` when
    that is longer.
    """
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

    total = total_timeout
    if total is None:
        total = max(FETCH_TOTAL_TIMEOUT_S, timeout or 0)
    deadline = Deadline(total)

    def check_declared_length(hop_url: str, response: httpx.Response) -> None:
        declared = _content_length(response.headers.get("content-length"))
        if declared is not None and declared > max_bytes:
            raise _byte_limit_error(hop_url, declared, max_bytes)

    try:
        # Every hop connects through the public-host check, so a public first
        # hop cannot redirect the host into its own loopback or LAN.
        with (
            deadline,
            httpx.Client(
                headers={"User-Agent": user_agent, "Accept-Encoding": ACCEPT_ENCODING},
                timeout=timeout,
                follow_redirects=False,
                transport=PublicOnlyTransport(),
            ) as client,
        ):
            with open_url(client, "GET", url, on_hop=check_declared_length) as (
                request_url,
                response,
            ):
                try:
                    content = read_body(response, max_bytes)
                except BodyTooLarge as exc:
                    raise _byte_limit_error(
                        request_url, exc.observed_bytes, max_bytes
                    ) from exc
                if deadline.expired:
                    raise deadline_error(url, total)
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
    except httpx.TooManyRedirects as exc:
        if deadline.expired:
            raise deadline_error(url, total) from exc
        raise IoError(
            "fetch-too-many-redirects",
            f"Could not fetch {url}: exceeded {MAX_REDIRECTS} redirects.",
        ) from exc
    except httpx.HTTPError as exc:
        if deadline.expired:
            raise deadline_error(url, total) from exc
        refused = non_public_cause(exc)
        if refused is not None:
            # The refused hop is the failed request, not the last one answered.
            raise IoError(
                "fetch-non-public-host",
                f"Refused to fetch {exc.request.url}: {refused}",
            ) from exc
        raise IoError("fetch-failed", f"Could not fetch {url}: {exc}") from exc


def _content_length(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        length = int(value)
    except ValueError:
        return None
    return length if length >= 0 else None


def _byte_limit_error(
    url: str, observed_bytes: int, allowed_bytes: int
) -> ResourceLimitError:
    return ResourceLimitError(
        "fetch-byte-limit-exceeded",
        f"Fetch for {url} exceeded the {allowed_bytes}-byte limit "
        f"({observed_bytes} bytes observed).",
        {"url": url, "observed_bytes": observed_bytes, "allowed_bytes": allowed_bytes},
    )
