"""Pure HTML extraction for stored source text."""

from __future__ import annotations

import hashlib
import re
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE, lookup
from dataclasses import dataclass
from html.parser import HTMLParser as StdlibHTMLParser
from io import BytesIO
from typing import Any

from zai_core.errors import ResourceLimitError
from zai_core.fetch.quality import _CONTACT_FACT

try:
    from selectolax.parser import HTMLParser
except ModuleNotFoundError:  # pragma: no cover - exercised only without deps
    HTMLParser = None  # type: ignore[assignment]

_SKIP_ANCESTOR_TAGS = {
    "script",
    "style",
    "nav",
    "footer",
    "header",
    "aside",
    "noscript",
    "button",
}
_FORM_TAG = re.compile(r"<form\b", re.IGNORECASE)
# What a form shows that is not the page speaking: fields, option lists, values
# and button captions. Everything else inside a form is page content.
_FORM_CONTROLS = [
    "input",
    "button",
    "select",
    "datalist",
    "textarea",
    "option",
    "label",
]
# A cookie banner is often a form. What names one, on the form or around it.
_CONSENT_MARKER = re.compile(r"cookie|consent|gdpr|dsgvo", re.IGNORECASE)
_MARKER_ATTRIBUTES = ("id", "class", "aria-label")
# A form with any of these, or this many link targets, is laid out as a page.
_PAGE_LANDMARKS = "h1, main, article, nav"
_PAGE_LINK_TARGETS = 15
# Codecs Python counts as text encodings that no web page is written in.
# `undefined` always raises; `punycode` is quadratic on a long input.
_REFUSED_CODECS = frozenset(
    {"idna", "punycode", "undefined", "unicode-escape", "raw-unicode-escape"}
)

_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([\w.-]+)", re.IGNORECASE)

# Readability's main-content extraction wins only when it keeps at least this
# share of the full-page conversion's words; landing pages where the article
# heuristic over-prunes (observed: 43 of 1681 words) fall back to the baseline.
MAIN_CONTENT_WORD_RATIO = 0.5
# Below this many words a page has little chrome to remove, so a main-content
# result that loses a contact fact is not worth what it saves.
CONTACT_GUARD_WORD_CEILING = 100


@dataclass(frozen=True)
class ExtractionResult:
    markdown: str
    title: str | None
    publisher: str | None
    published_at: str | None
    language: str | None


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def text_hash(markdown: str) -> str:
    """Hash whitespace-normalized extracted markdown without folding case."""
    normalized = " ".join(markdown.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def text_codec(encoding: str) -> str | None:
    """The codec for a charset label, or None unless it decodes web text.

    The label comes from the server or the page: `base64`, `rot13` and
    `undefined` are codec names too.
    """
    try:
        codec = lookup(encoding.strip())
    except (LookupError, ValueError):
        return None
    if not getattr(codec, "_is_text_encoding", True):
        return None
    return None if codec.name in _REFUSED_CODECS else codec.name


def _decode_with_encoding(content: bytes, encoding: str) -> str | None:
    codec = text_codec(encoding)
    if codec is None:
        return None
    try:
        return content.decode(codec)
    except UnicodeError:
        return None


def decode_html_bytes(content: bytes, declared_encoding: str | None = None) -> str:
    """Decode HTML bytes, honoring BOMs, declared headers, then meta charset."""
    for bom, encoding in (
        (BOM_UTF8, "utf-8-sig"),
        (BOM_UTF16_LE, "utf-16-le"),
        (BOM_UTF16_BE, "utf-16-be"),
    ):
        if content.startswith(bom):
            decoded = _decode_with_encoding(content, encoding)
            if decoded is not None:
                return decoded

    if declared_encoding:
        decoded = _decode_with_encoding(content, declared_encoding)
        if decoded is not None:
            return decoded

    prescan = content[:2048].decode("latin-1", errors="ignore")
    match = _CHARSET_RE.search(prescan)
    if match:
        decoded = _decode_with_encoding(content, match.group(1))
        if decoded is not None:
            return decoded

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("utf-8", errors="replace")


def _has_skipped_ancestor(node: Any) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.tag in _SKIP_ANCESTOR_TAGS:
            return True
        parent = parent.parent
    return False


def _html_language(tree: HTMLParser) -> str | None:
    html_node = tree.css_first("html")
    if html_node is None:
        return None
    lang = _normalize_text(html_node.attributes.get("lang") or "")
    return lang or None


class _StdlibExtractor(StdlibHTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.current: dict[str, Any] | None = None
        self.blocks: list[tuple[str, str]] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.lang: str | None = None
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {key.lower(): value or "" for key, value in attrs}
        self.stack.append(tag)
        if tag == "html":
            self.lang = attrs_dict.get("lang") or self.lang
        elif tag == "meta":
            key = (attrs_dict.get("property") or attrs_dict.get("name") or "").lower()
            content = _normalize_text(attrs_dict.get("content") or "")
            if key and content:
                self.meta[key] = content
        elif tag == "title":
            self.in_title = True
        elif tag in {"h1", "h2", "h3", "p", "li"} and not self._skipping():
            self.current = {"tag": tag, "parts": []}

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.current is not None and self.current["tag"] == tag:
            text = _normalize_text(" ".join(self.current["parts"]))
            if text:
                self.blocks.append((tag, text))
            self.current = None
        if tag == "title":
            self.in_title = False
        if tag in self.stack[::-1]:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            del self.stack[index:]

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.current is not None and not self._skipping():
            self.current["parts"].append(data)

    def _skipping(self) -> bool:
        return any(tag in _SKIP_ANCESTOR_TAGS for tag in self.stack)


def _parse_stdlib(html: str) -> _StdlibExtractor:
    parser = _StdlibExtractor()
    parser.feed(html)
    parser.close()
    return parser


def _stdlib_markdown(html: str) -> tuple[str, str | None]:
    parser = _parse_stdlib(html)
    lines: list[str] = []
    seen_blocks: set[str] = set()
    prefixes = {"h1": "# ", "h2": "## ", "h3": "### ", "p": "", "li": "- "}
    for tag, text in parser.blocks:
        normalized = text.casefold()
        if normalized in seen_blocks:
            continue
        seen_blocks.add(normalized)
        prefix = prefixes[tag]
        lines.append(f"{prefix}{text}" if prefix else text)
    return "\n\n".join(lines).strip(), parser.lang


def _selectolax_markdown(html: str) -> tuple[str, str | None]:
    if HTMLParser is None:
        return _stdlib_markdown(html)
    tree = HTMLParser(html)
    language = _html_language(tree)
    body = tree.css_first("body") or tree.css_first("html") or tree.root
    if body is None:
        return "", language

    lines: list[str] = []
    seen_blocks: set[str] = set()
    for node in body.traverse():
        if node.tag not in {"h1", "h2", "h3", "p", "li"}:
            continue
        if _has_skipped_ancestor(node):
            continue
        text = _normalize_text(node.text(separator=" ", strip=True))
        if not text:
            continue
        normalized = text.casefold()
        if normalized in seen_blocks:
            continue
        seen_blocks.add(normalized)
        prefix = {"h1": "# ", "h2": "## ", "h3": "### ", "p": "", "li": "- "}[node.tag]
        lines.append(f"{prefix}{text}" if prefix else text)
    return "\n\n".join(lines).strip(), language


def _fallback_markdown(html: str) -> tuple[str, str | None]:
    if HTMLParser is None:
        return _stdlib_markdown(html)
    tree = HTMLParser(html)
    language = _html_language(tree)
    for selector in ("script", "style", "nav", "footer", "header", "aside", "noscript"):
        for node in tree.css(selector):
            node.decompose()

    lines: list[str] = []
    seen_blocks: set[str] = set()
    for selector, prefix in (
        ("h1", "# "),
        ("h2", "## "),
        ("h3", "### "),
        ("p", ""),
        ("li", "- "),
    ):
        for node in tree.css(selector):
            text = _normalize_text(node.text(separator=" ", strip=True))
            if not text:
                continue
            normalized = text.casefold()
            if normalized in seen_blocks:
                continue
            seen_blocks.add(normalized)
            lines.append(f"{prefix}{text}" if prefix else text)
    return "\n\n".join(lines).strip(), language


_CONTENT_SECTION_TAGS = {"main", "article", "section"}


def _inside_content_section(node: Any) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.tag in _CONTENT_SECTION_TAGS:
            return True
        parent = parent.parent
    return False


def _has_consent_marker(form: Any) -> bool:
    # Input names too: some site builders name only the checkboxes.
    if any(
        "cookie" in (node.attributes.get("name") or "").lower()
        for node in form.css("input")
    ):
        return True
    node = form
    while node is not None and node.tag not in {"body", "html"}:
        attributes = node.attributes
        if (attributes.get("role") or "").lower() in {"dialog", "alertdialog"}:
            return True
        if any(
            _CONSENT_MARKER.search(attributes.get(name) or "")
            for name in _MARKER_ATTRIBUTES
        ):
            return True
        node = node.parent
    return False


def _visible_word_count(node: Any) -> int:
    words = len(node.text(separator=" ", strip=True).split())
    for hidden in node.css("script, style, noscript, template"):
        words -= len(hidden.text(separator=" ", strip=True).split())
    return words


def _is_consent_banner(form: Any, body_words: int) -> bool:
    """A form that is a cookie banner or dialog, not the page.

    It must carry a marker: `cookie`, `consent`, `gdpr` or `dsgvo` in the id,
    class or aria-label of the form or an ancestor below `body`, a dialog role
    there, or an input named for cookies.

    A marked form is still the page when it holds more than half of the body's
    words and is laid out as one: it has an `h1`, `main`, `article` or `nav`, or
    links to at least 15 targets. Size alone cannot tell, because on a
    JavaScript shell the banner is all the text there is.
    """
    if not _has_consent_marker(form):
        return False
    if 2 * _visible_word_count(form) <= body_words:
        return True
    targets = {link.attributes.get("href") for link in form.css("a[href]")}
    return form.css_first(_PAGE_LANDMARKS) is None and len(targets) < _PAGE_LINK_TARGETS


def _unwrap_forms(html: str) -> str:
    """Remove form elements but keep what they contain.

    A cookie banner goes with its content (see `_is_consent_banner`).

    ASP.NET WebForms puts the whole page inside one form; dropping the form
    dropped the page, and readability drops forms too.
    """
    if HTMLParser is None or not _FORM_TAG.search(html):
        return html
    tree = HTMLParser(html)
    if tree.css_first("form") is None:
        return html
    body_words = _visible_word_count(tree.body) if tree.body else 0
    for form in reversed(tree.css("form")):
        if _is_consent_banner(form, body_words):
            form.decompose()
    # Last first: a nested node is handled before the ancestor that would free it.
    for form in reversed(tree.css("form")):
        form.strip_tags(_FORM_CONTROLS, recursive=True)
        form.unwrap()
    return tree.html or ""


def _strip_markitdown_chrome(html: str) -> str:
    if HTMLParser is None:
        return html
    tree = HTMLParser(html)
    for selector in ("nav", "button"):
        for node in tree.css(selector):
            node.decompose()
    # header/footer/aside are chrome only at page level; inside
    # main/article/section they are content structure — a public job agency site
    # keeps its page h1 and section h2s in <header> blocks within <main>.
    for selector in ("header", "footer", "aside"):
        for node in tree.css(selector):
            if not _inside_content_section(node):
                node.decompose()
    return tree.html or ""


def _markitdown_markdown(html: str) -> str:
    from markitdown import MarkItDown

    cleaned_html = _strip_markitdown_chrome(html)
    converter = MarkItDown(enable_plugins=False)
    result = converter.convert_stream(
        BytesIO(cleaned_html.encode("utf-8")),
        file_extension=".html",
    )
    return (result.markdown or "").strip()


def _readability_markdown(html: str) -> str:
    """Main-content markdown via readability; empty when unusable."""
    try:
        from readability import Document
    except ModuleNotFoundError:  # pragma: no cover - exercised only without deps
        return ""
    try:
        document = Document(html)
        title = _normalize_text(document.short_title() or "")
        body = _markitdown_markdown(document.summary())
    except Exception:
        return ""
    if not body:
        return ""
    if title and not re.search(r"^# ", body, flags=re.MULTILINE):
        return f"# {title}\n\n{body}"
    return body


def _document_converter(extension: str) -> Any:
    """A MarkItDown that cannot fall back to reading a container as plain text."""
    from markitdown import MarkItDown

    if extension not in {".docx", ".epub", ".zip"}:
        return MarkItDown(enable_plugins=False)
    from markitdown.converters import DocxConverter, EpubConverter, ZipConverter

    strict = MarkItDown(enable_builtins=False, enable_plugins=False)
    if extension == ".docx":
        strict.register_converter(DocxConverter())
    elif extension == ".epub":
        strict.register_converter(EpubConverter())
    else:
        # The files inside an archive still get every converter.
        strict.register_converter(
            ZipConverter(markitdown=MarkItDown(enable_plugins=False))
        )
    return strict


def extract_via_markitdown(data: bytes, *, file_extension: str) -> ExtractionResult:
    """Extract markdown from a binary/document payload via markitdown.

    A payload that cannot be converted gives empty markdown. A conversion that
    runs past a resource limit raises `ResourceLimitError`.
    """
    from markitdown import ResourceLimitExceeded

    extension = file_extension.strip().lower()
    if not extension:
        extension = ".bin"
    elif not extension.startswith("."):
        extension = f".{extension}"

    try:
        converter = _document_converter(extension)
        result = converter.convert_stream(BytesIO(data), file_extension=extension)
    except ResourceLimitError:
        raise
    except ResourceLimitExceeded as exc:
        raise ResourceLimitError(
            "conversion-limit-exceeded",
            f"Converting the {extension} document exceeded a resource limit: {exc}",
        ) from exc
    except Exception:
        markdown = ""
        title = None
    else:
        markdown = (result.markdown or "").strip()
        if extension == ".pdf" and markdown.lstrip().startswith("%PDF-"):
            markdown = ""
        result_title = getattr(result, "title", None)
        title = _normalize_text(str(result_title)) if result_title else None
        if title is None:
            title = next(
                (
                    _normalize_text(line.lstrip("# "))
                    for line in markdown.splitlines()
                    if 0 < len(_normalize_text(line.lstrip("# "))) <= 200
                ),
                None,
            )

    return ExtractionResult(
        markdown=markdown,
        title=title,
        publisher=None,
        published_at=None,
        language=_detect_language(markdown, None),
    )


def _meta_content(tree: HTMLParser, key: str) -> str | None:
    key = key.lower()
    for node in tree.css("meta"):
        property_name = (node.attributes.get("property") or "").strip().lower()
        name = (node.attributes.get("name") or "").strip().lower()
        if property_name != key and name != key:
            continue
        content = _normalize_text(node.attributes.get("content") or "")
        if content:
            return content
    return None


def _extract_metadata(html: str) -> dict[str, str | None]:
    if HTMLParser is None:
        parser = _parse_stdlib(html)
        title = _normalize_text(" ".join(parser.title_parts)) or None
        return {
            "title": parser.meta.get("og:title") or title,
            "publisher": parser.meta.get("og:site_name") or parser.meta.get("sitename"),
            "published_at": parser.meta.get("article:published_time")
            or parser.meta.get("date"),
            "html_lang": parser.lang,
        }
    tree = HTMLParser(html)
    title_node = tree.css_first("title")
    title = (
        _normalize_text(title_node.text(strip=True)) if title_node is not None else None
    )
    og_title = _meta_content(tree, "og:title")
    publisher = _meta_content(tree, "og:site_name") or _meta_content(tree, "sitename")
    published_at = _meta_content(tree, "article:published_time") or _meta_content(
        tree, "date"
    )
    return {
        "title": og_title or title,
        "publisher": publisher,
        "published_at": published_at,
        "html_lang": _html_language(tree),
    }


def _detect_language(markdown: str, html_lang: str | None) -> str | None:
    html_lang = (html_lang or "").strip().lower()
    if 2 <= len(html_lang) <= 7:
        return html_lang[:2]
    if len(markdown.strip()) < 50:
        return None
    try:
        import py3langid  # type: ignore[import-untyped]
    except ModuleNotFoundError:  # pragma: no cover - exercised only without deps
        return None

    lang, _score = py3langid.classify(markdown[:4000])
    return lang or None


def _loses_contact_fact(baseline: str, main: str) -> bool:
    """True when a short page's email or postal address is missing from `main`.

    The baseline has already dropped `nav` and page-level header and footer, so
    a fact found only in those does not count.
    """
    if len(baseline.split()) >= CONTACT_GUARD_WORD_CEILING:
        return False

    def facts(text: str) -> set[str]:
        return {" ".join(m.group().split()) for m in _CONTACT_FACT.finditer(text)}

    return bool(facts(baseline) - facts(main))


def extract_html(html: str) -> ExtractionResult:
    """Extract markdown text and source metadata from an HTML document.

    The faithful full-page conversion (chrome-stripped markitdown) is the
    baseline; readability's main-content extraction replaces it only when it
    passes the MAIN_CONTENT_WORD_RATIO guard and does not lose a short page's
    contact details. The tag walk remains the last
    resort when markitdown fails entirely.
    """
    html = _unwrap_forms(html)
    try:
        baseline = _markitdown_markdown(html)
    except Exception:
        baseline = ""
    main = _readability_markdown(html)

    if (
        main
        and len(main.split()) >= MAIN_CONTENT_WORD_RATIO * len(baseline.split())
        and not _loses_contact_fact(baseline, main)
    ):
        markdown = main
    elif baseline:
        markdown = baseline
    else:
        markdown, _walk_language = _selectolax_markdown(html)
        fallback_markdown, _fallback_language = _fallback_markdown(html)
        if ("#" not in markdown and fallback_markdown) or not markdown.strip():
            markdown = fallback_markdown

    metadata = _extract_metadata(html)
    language = _detect_language(markdown, metadata["html_lang"])
    return ExtractionResult(
        markdown=markdown,
        title=metadata["title"],
        publisher=metadata["publisher"],
        published_at=metadata["published_at"],
        language=language,
    )
