"""Public fetch seam. Needs the `fetch` extra: `zai-core-python[fetch]`."""

from zai_core._extras import require_extra

require_extra(
    "fetch",
    (
        "markitdown",
        "pdfminer",
        "pdfplumber",
        "playwright",
        "playwright_stealth",
        "py3langid",
        "readability",
        "selectolax",
    ),
)

from zai_core.fetch.core import FetchResult, fetch_url, render_url
from zai_core.fetch.extract import (
    ExtractionResult,
    decode_html_bytes,
    extract_html,
    extract_via_markitdown,
    text_hash,
)
from zai_core.fetch.headed import HeadedFetch
from zai_core.fetch.http import UA, FetchedResponse, http_get
from zai_core.fetch.metadata import PageMetadata, extract_page_metadata
from zai_core.fetch.probe import ProbeAnswer, ProbeUnanswered, probe_url
from zai_core.fetch.quality import (
    BINARY_SUFFIXES,
    PDF_MAX_BYTES,
    binary_error_kind,
    binary_kind,
    html_blocked,
    html_error_kind,
    html_read_in_full,
    medium_from_content_type,
)
from zai_core.fetch.rawstore import raw_file, relative_raw_path

__all__ = [
    "BINARY_SUFFIXES",
    "PDF_MAX_BYTES",
    "ExtractionResult",
    "FetchResult",
    "FetchedResponse",
    "HeadedFetch",
    "PageMetadata",
    "ProbeAnswer",
    "ProbeUnanswered",
    "UA",
    "binary_error_kind",
    "binary_kind",
    "decode_html_bytes",
    "extract_html",
    "extract_page_metadata",
    "extract_via_markitdown",
    "fetch_url",
    "html_blocked",
    "html_error_kind",
    "html_read_in_full",
    "http_get",
    "medium_from_content_type",
    "probe_url",
    "raw_file",
    "render_url",
    "relative_raw_path",
    "text_hash",
]
