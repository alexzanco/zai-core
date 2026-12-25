"""Store-free fetch, extraction, hashing, and quality pipeline."""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch.extract import (
    ExtractionResult,
    decode_html_bytes,
    extract_html,
    extract_via_markitdown,
    text_hash,
)
from zai_core.fetch.headed import (
    UNAVAILABLE_CODES,
    WALL_STATUSES,
    HeadedFetch,
    is_walled,
    render_headed,
)
from zai_core.fetch.http import FETCH_MAX_BYTES, FetchedResponse, http_get
from zai_core.fetch.playwright_provider import RenderedPage, render
from zai_core.fetch.quality import (
    JS_REQUIRED_WORD_FLOOR,
    PDF_MAX_BYTES,
    binary_error_kind,
    binary_kind,
    html_blocked,
    html_error_kind,
    html_read_in_full,
    medium_from_content_type,
)

_NOTHING_EXTRACTED = ExtractionResult(
    markdown="", title=None, publisher=None, published_at=None, language=None
)


@dataclass(frozen=True)
class FetchResult:
    content: bytes
    content_hash: str
    text_hash: str
    medium: str
    suffix: str
    title: str | None
    language: str | None
    text: str
    error_kind: str | None
    fetched_at: str
    status_code: int
    # The fields below have defaults, so a caller may leave them out.
    final_url: str | None = None  # URL after redirects (the request URL if none)
    rendered: bool = False  # True only when the content came from a Playwright render
    content_type: str | None = None  # response media type, parameters stripped


def _render_via_playwright(
    url: str,
    *,
    max_bytes: int,
    scroll: bool = False,
    headed: HeadedFetch | None = None,
) -> RenderedPage | None:
    try:
        rendered = render(url, max_bytes=max_bytes, scroll=scroll)
    except IoError as exc:
        if exc.code == "playwright-unavailable":
            print(f"warning: {exc.message}", file=sys.stderr)
            return None
        raise
    if (
        headed is None
        or not headed.allows(url)
        or not is_walled(rendered.status_code, rendered.html)
    ):
        return rendered
    try:
        return render_headed(url, headed, max_bytes=max_bytes, scroll=scroll)
    except IoError as exc:
        if exc.code not in UNAVAILABLE_CODES:
            raise
        print(f"warning: {exc.message}", file=sys.stderr)
        return rendered


def _render_fallback(
    url: str, *, max_bytes: int, headed: HeadedFetch | None
) -> RenderedPage | None:
    """A render that only tries to improve on an HTTP answer already held.

    A page that will not load in the browser (a timeout, a download) must not
    cost the caller that answer.
    """
    try:
        return _render_via_playwright(url, max_bytes=max_bytes, headed=headed)
    except (IoError, ResourceLimitError) as exc:
        if exc.code not in {"playwright-render-failed", "fetch-deadline-exceeded"}:
            raise
        print(f"warning: {exc.message}", file=sys.stderr)
        return None


def _response_from_render(rendered: RenderedPage, url: str) -> FetchedResponse:
    return FetchedResponse(
        content=rendered.html.encode("utf-8"),
        status_code=rendered.status_code,
        encoding="utf-8",
        content_type="text/html",
        final_url=rendered.final_url or url,
    )


def render_url(
    url: str,
    *,
    max_bytes: int = FETCH_MAX_BYTES,
    scroll: bool = False,
    headed: HeadedFetch | None = None,
) -> RenderedPage | None:
    """Render a URL through the optional Playwright fallback transport.

    `headed` permits retrying a bot-walled render in headed Chrome for the
    hosts it names; without it the fallback never runs.
    """
    return _render_via_playwright(
        url, max_bytes=max_bytes, scroll=scroll, headed=headed
    )


def fetch_url(
    url: str,
    *,
    render_fallback: bool = True,
    render: bool = False,
    headed: HeadedFetch | None = None,
) -> FetchResult:
    """Fetch and extract a URL without reading or writing any store.

    `render` forces the Playwright transport (scrolling, so lazy sections
    attach) instead of leaving it to the word-count fallback. The fallback only
    fires below `JS_REQUIRED_WORD_FLOOR`, which misses partially hydrated pages:
    text server-rendered, widgets client-rendered. The caller that can see the
    page is thin asks for the render; this module keeps no heuristic for it.

    `headed` permits escalating a bot-walled render to headed Chrome for the
    hosts it names (see `zai_core.fetch.headed`). It is off unless passed.
    """
    fetched: FetchedResponse | None = None
    # Set only when the bytes we keep came from a Playwright render. A render that
    # is unavailable (no Playwright, no Chromium) leaves it False, so the result
    # never claims a render that did not happen.
    was_rendered = False
    if render:
        rendered = _render_via_playwright(
            url, max_bytes=FETCH_MAX_BYTES, scroll=True, headed=headed
        )
        if rendered is not None and 200 <= rendered.status_code <= 299:
            fetched = _response_from_render(rendered, url)
            was_rendered = True
            # Already the rendered DOM; the word-count fallback below would only
            # render the same page a second time.
            render_fallback = False
    if fetched is None:
        fetched = http_get(url, max_bytes=FETCH_MAX_BYTES)
    if fetched.status_code in WALL_STATUSES and render_fallback:
        rendered = _render_fallback(
            url, max_bytes=FETCH_MAX_BYTES - len(fetched.content), headed=headed
        )
        if rendered is not None and 200 <= rendered.status_code <= 299:
            fetched = _response_from_render(rendered, url)
            was_rendered = True
    if not 200 <= fetched.status_code <= 299:
        raise IoError(
            "fetch-non-2xx",
            f"Fetch failed for {url}: HTTP {fetched.status_code}.",
            # So a caller can tell a 404 from a 500 without
            # parsing the message.
            {"status_code": fetched.status_code, "url": url},
        )

    content_hash = hashlib.sha256(fetched.content).hexdigest()
    binary_k = binary_kind(fetched.content_type, url, content=fetched.content)
    if binary_k is None:
        html = decode_html_bytes(fetched.content, fetched.encoding)
        extracted = extract_html(html)
        word_count = len(extracted.markdown.split())
        if render_fallback and (
            html_blocked(html, word_count)
            or (
                word_count < JS_REQUIRED_WORD_FLOOR
                and not html_read_in_full(html, word_count)
            )
        ):
            rendered = _render_fallback(
                url,
                max_bytes=FETCH_MAX_BYTES - len(fetched.content),
                headed=headed,
            )
            if rendered is not None and 200 <= rendered.status_code <= 299:
                fetched = _response_from_render(rendered, url)
                was_rendered = True
                html = decode_html_bytes(fetched.content, fetched.encoding)
                extracted = extract_html(html)
                content_hash = hashlib.sha256(fetched.content).hexdigest()
                word_count = len(extracted.markdown.split())
        medium = medium_from_content_type(fetched.content_type)
        suffix = ".html"
        error_kind = html_error_kind(word_count, html=html, text=extracted.markdown)
    else:
        medium = binary_k
        suffix = f".{binary_k}"
        if binary_k == "pdf" and len(fetched.content) > PDF_MAX_BYTES:
            extracted, error_kind = _NOTHING_EXTRACTED, "pdf_too_large"
        else:
            try:
                extracted = extract_via_markitdown(
                    fetched.content,
                    file_extension=suffix,
                )
            except ResourceLimitError:
                extracted, error_kind = _NOTHING_EXTRACTED, "conversion_limit"
            else:
                error_kind = binary_error_kind(
                    binary_k,
                    len(fetched.content),
                    len(extracted.markdown.split()),
                )

    return FetchResult(
        content=fetched.content,
        content_hash=content_hash,
        text_hash=text_hash(extracted.markdown),
        medium=medium,
        suffix=suffix,
        title=extracted.title,
        language=extracted.language,
        text=extracted.markdown,
        error_kind=error_kind,
        fetched_at=datetime.now(UTC).isoformat(),
        status_code=fetched.status_code,
        final_url=fetched.final_url or url,
        rendered=was_rendered,
        content_type=fetched.content_type,
    )
