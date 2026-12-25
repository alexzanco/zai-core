"""Public quality vocabulary for fetched content."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

PDF_MAX_BYTES = 50 * 1024 * 1024
PDF_SCANNED_WORD_FLOOR = 50
HTML_THIN_WORD_FLOOR = 80
JS_REQUIRED_WORD_FLOOR = 40
# A document this small, with no script, cannot be hiding text the extractor
# lost: whatever words it has are all it says.
HTML_COMPLETE_BYTE_CEILING = 10 * 1024
_SCRIPT_TAG = re.compile(r"<script\b", re.IGNORECASE)
# F5 BIG-IP answers a distrusted session with HTTP 200: either a rejection
# page or a TSPD challenge shell. Neither is the document requested.
BLOCK_PAGE_TITLES = (
    "Attention Required! | Cloudflare",
    "<title>Request Rejected</title>",
)
BLOCK_PAGE_SCRIPTS = ("__cf_chl_", 'window["bobcmn"]')

BINARY_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "application/x-pdf": "pdf",
    "application/epub+zip": "epub",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
BINARY_SUFFIXES = {
    ".pdf": "pdf",
    ".epub": "epub",
    ".zip": "zip",
    ".docx": "docx",
}
# Content types that say "some file" and leave the kind to the URL.
GENERIC_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "binary/octet-stream",
        "application/download",
        "application/force-download",
        "application/x-download",
    }
)


def medium_from_content_type(content_type: str | None) -> str:
    if not content_type:
        return "html"
    content_type = content_type.strip().lower()
    if content_type in {"text/html", "application/xhtml+xml"}:
        return "html"
    if content_type == "application/pdf":
        return "pdf"
    if "/" in content_type:
        return content_type.rsplit("/", 1)[1] or "html"
    return "html"


def binary_kind(
    content_type: str | None, url: str, *, content: bytes | None = None
) -> str | None:
    """The binary kind of a response, or None to read it as HTML.

    A binary content type decides. The URL suffix counts only when the content
    type is missing or generic, or when `content` starts with that format's
    signature: a block or consent page served at a `.pdf` URL is HTML.
    """
    normalized = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized in BINARY_CONTENT_TYPES:
        return BINARY_CONTENT_TYPES[normalized]
    kind = BINARY_SUFFIXES.get(Path(urlparse(url).path).suffix.lower())
    if kind is None or not normalized or normalized in GENERIC_CONTENT_TYPES:
        return kind
    signature = b"%PDF-" if kind == "pdf" else b"PK\x03\x04"
    return kind if (content or b"").startswith(signature) else None


def binary_error_kind(kind: str, byte_len: int, word_count: int) -> str | None:
    if kind != "pdf":
        return "parse_empty" if word_count == 0 else None
    if byte_len > PDF_MAX_BYTES:
        return "pdf_too_large"
    if word_count < PDF_SCANNED_WORD_FLOOR:
        return "pdf_scanned"
    return None


def html_read_in_full(html: str, word_count: int) -> bool:
    """True when a short page is short because that is all it says.

    The word floors exist to catch a page the extractor could not read: a
    client-rendered shell, or a 500 KB site builder page whose text is in
    images. A 2 KB hand-written contact page with fifteen words -- a parish
    site's `kontakt.html` naming the priest, the address and a phone number --
    was read completely, and rejecting it as thin threw away the best evidence
    the site had. A small document with no script element has nowhere left
    for text to be; a shell is small too, but it always carries the script
    that would have filled it.
    """
    return (
        word_count > 0
        and len(html) < HTML_COMPLETE_BYTE_CEILING
        and _SCRIPT_TAG.search(html) is None
    )


# A German postal address ("10367 Berlin") or an email address. A shell the
# extractor could not read never yields one; an Impressum always does.
# The lookbehind starts an email address only at the start of its token. It
# changes no answer (a match from mid-token also matches from the start) and
# keeps the search linear: without it every position of a long token rescans
# the rest of it, and 60 KB took ten seconds.
_CONTACT_FACT = re.compile(
    r"\b\d{5}\s+[A-ZÄÖÜ][\w.-]+|(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
)


def text_carries_contact(text: str | None) -> bool:
    """True when a short extraction is a contact block, read in full.

    one small business site serves its Impressum on a Jimdo page of 300 visible
    words, nearly all navigation. The extractor kept exactly the 19 that
    matter -- name, street, "10367 Berlin", email, phone -- and the thin floor
    threw them away, so every curation found no address (2026-12-13). Size
    and scripts cannot tell that page from a shell; the text itself can.
    """
    return bool(text) and _CONTACT_FACT.search(text) is not None


def html_blocked(html: str, word_count: int) -> bool:
    """Recognize rejection pages before a short page can be read in full.

    The F5 rejection served as HTTP 200 is short and scriptless. Challenge
    scripts only prove a block on a thin page: a real page may retain one.
    """
    return any(marker in html for marker in BLOCK_PAGE_TITLES) or (
        word_count < HTML_THIN_WORD_FLOOR
        and any(marker in html for marker in BLOCK_PAGE_SCRIPTS)
    )


def html_error_kind(
    word_count: int, *, html: str | None = None, text: str | None = None
) -> str | None:
    if html is not None and html_blocked(html, word_count):
        return "blocked"
    if word_count == 0:
        return "parse_empty"
    if word_count < HTML_THIN_WORD_FLOOR:
        if html is not None and html_read_in_full(html, word_count):
            return None
        if text_carries_contact(text):
            return None
        return "parse_thin"
    return None
