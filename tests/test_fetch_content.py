"""Fetching keeps a page's real content or names the error."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

import zai_core.fetch.core as core
import zai_core.fetch.extract as extract
import zai_core.zfetch.capability as capability
from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch.extract import (
    decode_html_bytes,
    extract_html,
    extract_via_markitdown,
)
from zai_core.fetch.http import FetchedResponse
from zai_core.fetch.metadata import extract_page_metadata
from zai_core.site import transport

FIXTURES = Path(__file__).parent / "fixtures"


def _serve(
    monkeypatch, content: bytes, content_type: str | None, status: int = 200
) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda url, **_kwargs: FetchedResponse(
            content, status, "utf-8", content_type, url
        ),
    )


# REV2-R3-001: a page wrapped in a form

_CARDS = "".join(
    f'<div class="teaser"><h3><a href="/s{i}">Service {i}</a></h3>'
    f'<p><a href="/s{i}">We repair heating system number {i} in the city, call '
    "for dates and prices today.</a></p></div>"
    for i in range(80)
)
_INTRO = (
    "<p>"
    + "Welcome to the Example company, your partner for heating and plumbing "
    "since 1990, with a team of twenty people. " * 5
    + "</p>"
)
_CONTROLS = (
    '<input type="hidden" name="__VIEWSTATE" value="HIDDENSTATE">'
    '<select name="country"><option>OPTIONALPHA</option>'
    "<optgroup label='x'><option>OPTIONBETA</option></optgroup></select>"
    '<datalist id="d"><option>DATALISTWORD</option></datalist>'
    "<textarea>TEXTAREADEFAULT</textarea>"
    '<input type="submit" value="SUBMITLABEL">'
    "<button>BUTTONLABEL</button>"
    '<label for="q">FIELDLABEL</label><input id="q" name="q">'
    "<label><input type='radio' name='r'> RADIOLABEL</label>"
    "<p><label>BARELABEL</label> <input name='n'></p>"
)
_CHROME_WORDS = (
    "HIDDENSTATE",
    "OPTIONALPHA",
    "OPTIONBETA",
    "DATALISTWORD",
    "TEXTAREADEFAULT",
    "SUBMITLABEL",
    "BUTTONLABEL",
    "FIELDLABEL",
    "RADIOLABEL",
    "BARELABEL",
)


def _landing(*, wrapped: bool, controls: str = "") -> str:
    body = (
        f'<div class="sidebar-menu">{_CARDS}</div>'
        f'<div class="content">{_INTRO}</div>'
    )
    if wrapped:
        body = (
            f'<form method="post" action="./" id="aspnetForm">{controls}{body}</form>'
        )
    return f"<html><head><title>Example</title></head><body>{body}</body></html>"


def test_page_wrapped_in_one_form_keeps_its_words() -> None:
    plain = extract_html(_landing(wrapped=False)).markdown.split()
    wrapped = extract_html(_landing(wrapped=True, controls=_CONTROLS)).markdown

    assert len(wrapped.split()) >= 0.95 * len(plain)
    assert "Service 79" in wrapped
    for word in _CHROME_WORDS:
        assert word not in wrapped


def _article_with(form: str) -> str:
    paragraphs = "".join(
        f"<p>Paragraph {i} explains how the course works and who may attend it "
        "in full detail for every applicant.</p>"
        for i in range(8)
    )
    return (
        "<html><head><title>Course</title></head><body><main><h1>Course</h1>"
        f"{paragraphs}</main>{form}</body></html>"
    )


@pytest.mark.parametrize(
    "form",
    [
        '<form action="/contact"><h2>Contact us</h2>'
        '<label for="n">FIELDLABEL</label><input id="n" name="name">'
        '<select name="topic"><option>OPTIONALPHA</option></select>'
        '<textarea name="m">TEXTAREADEFAULT</textarea>'
        '<input type="hidden" name="t" value="HIDDENSTATE">'
        "<p><label>BARELABEL</label></p>"
        "<button type='submit'>BUTTONLABEL</button></form>",
        '<form role="search" action="/s"><label for="s">FIELDLABEL</label>'
        '<input id="s" type="search" placeholder="SEARCHHINT">'
        "<select><option>OPTIONALPHA</option></select>"
        "<button>BUTTONLABEL</button></form>",
    ],
    ids=["contact", "search"],
)
def test_ordinary_form_adds_no_control_text(form: str) -> None:
    markdown = extract_html(_article_with(form)).markdown

    assert "Paragraph 7 explains" in markdown
    for word in (*_CHROME_WORDS, "SEARCHHINT"):
        assert word not in markdown


# REV2-R3-004: a conversion limit is not a scanned PDF


def _text_pdf(pages: int, *, lines: int = 60) -> bytes:
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for _ in range(pages):
        line = b"(" + b"word " * 20 + b") Tj 0 -12 Td "
        stream = b"BT /F1 10 Tf 40 780 Td " + line * lines + b"ET"
        kids.append(len(objects) + 1)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources "
            b"<< /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (len(objects) + 2)
        )
        objects.append(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
        )
    objects[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (
        pages,
        b" ".join(b"%d 0 R" % kid for kid in kids),
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def test_pdf_over_the_text_limit_is_not_called_scanned(monkeypatch) -> None:
    # One page over markitdown's 100,000 characters per page.
    _serve(monkeypatch, _text_pdf(1, lines=1900), "application/pdf")

    result = core.fetch_url("https://example.com/law.pdf")

    assert result.error_kind == "conversion_limit"
    assert result.text == ""


def test_resource_limit_from_the_converter_is_named(monkeypatch) -> None:
    def over_limit(*_args, **_kwargs):
        raise ResourceLimitError("pdf-memory-limit-exceeded", "too much memory")

    monkeypatch.setattr(core, "extract_via_markitdown", over_limit)
    _serve(monkeypatch, b"%PDF-1.4\n", "application/pdf")

    result = core.fetch_url("https://example.com/law.pdf")

    assert result.error_kind == "conversion_limit"


# REV2-R3-005: a broken container is not text


def _broken(kind: str) -> list[bytes]:
    whole = (FIXTURES / "sample.zip").read_bytes()
    not_that_format = io.BytesIO()
    with zipfile.ZipFile(not_that_format, "w") as archive:
        archive.writestr("notes.txt", "plain notes")
    broken = [b"PK\x03\x04truncated-download", whole[: len(whole) // 2]]
    if kind != "zip":
        broken.append(not_that_format.getvalue())
    return broken


@pytest.mark.parametrize("kind", ["docx", "epub", "zip"])
def test_broken_container_is_parse_empty(monkeypatch, kind: str) -> None:
    for content in _broken(kind):
        _serve(monkeypatch, content, None)

        result = core.fetch_url(f"https://example.com/f.{kind}")

        assert (result.error_kind, result.text) == ("parse_empty", "")


def test_good_containers_still_convert() -> None:
    for kind in ("epub", "zip"):
        data = (FIXTURES / f"sample.{kind}").read_bytes()
        assert extract_via_markitdown(data, file_extension=kind).markdown


def test_word_document_is_read(monkeypatch) -> None:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006"
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{package}/content-types">'
        '<Default Extension="rels" ContentType='
        '"application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" '
        f'ContentType="{main}.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{package}/relationships">'
        f'<Relationship Id="r1" Type="{office}/officeDocument" '
        'Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{w}"><w:body><w:p><w:r>'
        "<w:t>Opening hours are nine to five.</w:t>"
        "</w:r></w:p></w:body></w:document>",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    _serve(monkeypatch, buffer.getvalue(), None)

    result = core.fetch_url("https://example.com/f.docx")

    assert (result.medium, result.error_kind) == ("docx", None)
    assert "Opening hours are nine to five." in result.text


# REV2-R3-006: the URL suffix does not override the content type


@pytest.mark.parametrize("suffix", ["pdf", "zip", "docx", "epub"])
def test_html_at_a_binary_suffix_is_html(monkeypatch, suffix: str) -> None:
    page = b"<html><head><title>Request Rejected</title></head><body>no</body></html>"
    _serve(monkeypatch, page, "text/html")

    result = core.fetch_url(
        f"https://example.com/File:Report.{suffix}", render_fallback=False
    )

    assert (result.medium, result.error_kind) == ("html", "blocked")


@pytest.mark.parametrize(
    "content_type",
    [None, "application/octet-stream", "binary/octet-stream", "application/x-pdf",
     "text/plain"],
)
def test_real_pdf_is_still_recognised(monkeypatch, content_type) -> None:
    _serve(monkeypatch, (FIXTURES / "sample.pdf").read_bytes(), content_type)

    result = core.fetch_url("https://example.com/a.pdf", render_fallback=False)

    assert result.medium == "pdf"


# REV2-R3-009: a charset naming a codec that does not decode text


@pytest.mark.parametrize(
    "charset", ["base64", "rot13", "undefined", "hex", "zip", "punycode", "idna"]
)
def test_non_text_charset_is_ignored(monkeypatch, charset: str) -> None:
    page = (
        f'<html><head><meta charset="{charset}"><title>T</title></head>'
        "<body><p>Caf\u00e9 open daily.</p></body></html>"
    ).encode()

    assert "Caf\u00e9 open daily." in decode_html_bytes(page)
    assert "Caf\u00e9 open daily." in decode_html_bytes(page, charset)
    assert extract_page_metadata(page, "https://example.com").title == "T"
    monkeypatch.setattr(
        core,
        "http_get",
        lambda url, **_kwargs: FetchedResponse(page, 200, charset, "text/html", url),
    )
    result = core.fetch_url("https://example.com", render_fallback=False)
    assert "Caf\u00e9 open daily." in result.text


@pytest.mark.parametrize("charset", ["base64", "rot13", "undefined"])
def test_site_fetch_survives_non_text_charset(monkeypatch, charset: str) -> None:
    import httpx

    from zai_core.fetch import public_transport

    body = "<urlset>caf\u00e9</urlset>".encode()
    monkeypatch.setattr(
        public_transport,
        "PublicOnlyTransport",
        lambda: httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                stream=httpx.ByteStream(body),
                headers={"content-type": f"text/xml; charset={charset}"},
            )
        ),
    )

    fetched = transport.default_fetch_text("https://example.com/sitemap.xml")

    assert fetched.text == "<urlset>caf\u00e9</urlset>"


# REV2-R2-012: a failed render fallback keeps the HTTP result

_SHELL = b"<html><body><p>Only a few words.</p><script></script></body></html>"


def _failing_render(*_args, **_kwargs):
    raise IoError("playwright-render-failed", "Page.goto: Download is starting")


def test_failed_render_fallback_keeps_the_http_result(monkeypatch) -> None:
    _serve(monkeypatch, _SHELL, "text/html")
    monkeypatch.setattr(core, "render", _failing_render)

    result = core.fetch_url("https://example.com")

    assert result.text == "Only a few words."
    assert result.error_kind == "parse_thin"
    assert result.rendered is False


def test_render_fallback_past_its_deadline_keeps_the_http_result(monkeypatch) -> None:
    def too_slow(*_args, **_kwargs):
        raise ResourceLimitError("fetch-deadline-exceeded", "60 seconds")

    _serve(monkeypatch, _SHELL, "text/html")
    monkeypatch.setattr(core, "render", too_slow)

    result = core.fetch_url("https://example.com")

    assert (result.text, result.error_kind) == ("Only a few words.", "parse_thin")


def test_failed_render_on_a_wall_status_reports_the_status(monkeypatch) -> None:
    _serve(monkeypatch, _SHELL, "text/html", status=403)
    monkeypatch.setattr(core, "render", _failing_render)

    with pytest.raises(IoError) as raised:
        core.fetch_url("https://example.com")

    assert raised.value.code == "fetch-non-2xx"


def test_requested_render_still_raises(monkeypatch) -> None:
    monkeypatch.setattr(core, "render", _failing_render)

    with pytest.raises(IoError) as raised:
        core.fetch_url("https://example.com", render=True)

    assert raised.value.code == "playwright-render-failed"


# REV-P1-025: zfetch refuses a block page


def test_zfetch_reports_a_block_page_as_fetch_quality(tmp_path, monkeypatch) -> None:
    page = b"<html><head><title>Request Rejected</title></head><body>no</body></html>"
    _serve(monkeypatch, page, "text/html")
    monkeypatch.setattr(core, "render", _failing_render)

    def invoke(*args: str) -> tuple[int, dict]:
        run = capability.zfetch.cli().invoke(
            [*args, "--data-dir", str(tmp_path), "--json"]
        )
        return run.exit_code, json.loads(run.stdout or run.stderr)

    code, payload = invoke("fetch", "--url", "https://example.com/")

    assert code == 11
    assert payload["status"] == "fetch_quality"
    assert payload["result"]["error_kind"] == "blocked"
    assert (tmp_path / payload["result"]["raw_path"]).read_bytes() == page
    assert invoke("list")[1]["result"]["sources"] == []


# Cookie consent banners are often forms: they stay out.

_BANNER_SENTENCE = "We use BANNERWORD technology to improve your visit. "
_BANNER_TEXT = f"<p>{_BANNER_SENTENCE * 17}</p>"
_BANNER_INNER = f"<h2>Cookie preferences</h2>{_BANNER_TEXT}<a href='/privacy'>p</a>"
_BANNERS = {
    "form-id": f"<form id='cookie-preferences'>{_BANNER_INNER}</form>",
    "aria-label": f"<form aria-label='Cookie Preferences'>{_BANNER_INNER}</form>",
    "far-ancestor": "<div id='CookieBox'><div><div><div><div><form>"
    f"{_BANNER_INNER}</form></div></div></div></div></div>",
    "gdpr-class": f"<div class='gdpr-wrapper'><form>{_BANNER_INNER}</form></div>",
    "dialog": f"<div role='dialog'><form>{_BANNER_INNER}</form></div>",
    "input-name": "<form class='t1__categories'><label><input type='checkbox' "
    f"name='cookie_type'> Analytics</label>{_BANNER_INNER}</form>",
}


@pytest.mark.parametrize("banner", _BANNERS.values(), ids=_BANNERS)
def test_consent_form_adds_no_banner_text(banner: str) -> None:
    plain = extract_html(_article_with("")).markdown

    assert extract_html(_article_with(banner)).markdown == plain


@pytest.mark.parametrize("banner", _BANNERS.values(), ids=_BANNERS)
def test_shell_with_only_a_consent_form_is_still_thin(
    monkeypatch, banner: str
) -> None:
    shell = (
        "<html><head><title>App</title></head><body><div id='app'></div>"
        f"{banner}<script src='app.js'></script></body></html>"
    )
    rendered: list[str] = []

    def no_render(url: str, **_kwargs):
        rendered.append(url)
        raise IoError("playwright-render-failed", "timeout")

    _serve(monkeypatch, shell.encode(), "text/html")
    monkeypatch.setattr(core, "render", no_render)

    assert "BANNERWORD" not in extract_html(shell).markdown
    result = core.fetch_url("https://example.com")

    assert rendered
    assert result.error_kind in {"parse_empty", "parse_thin"}


_SENTENCES = "".join(
    f"<p>Section {i}: a cookie is a small file the browser keeps; consent rules "
    "say when a site may set one.</p>"
    for i in range(12)
)
_PAGE_SHAPES = {
    "headline": f"<h1>About cookies</h1>{_SENTENCES}",
    "article": f"<article>{_SENTENCES}</article>",
    "main": f"<div><main>{_SENTENCES}</main></div>",
    "navigation": f"<nav><a href='/'>Home</a></nav>{_SENTENCES}",
    "links": "".join(f"<a href='/p{i}'>Page {i}</a> " for i in range(20))
    + _SENTENCES,
}


@pytest.mark.parametrize("marked", ["body", "form"])
@pytest.mark.parametrize("content", _PAGE_SHAPES.values(), ids=_PAGE_SHAPES)
def test_page_in_one_form_with_a_cookie_class_keeps_its_content(
    content: str, marked: str
) -> None:
    body_class = " class='cookie-notice-visible'" if marked == "body" else ""
    form_class = " class='cookie-consent-page'" if marked == "form" else ""
    html = (
        f"<html><body{body_class}><form id='aspnetForm'{form_class}>{content}"
        "</form></body></html>"
    )

    markdown = extract_html(html).markdown

    for i in range(12):
        assert f"Section {i}:" in markdown


# The main-content step may drop chrome, but not a short page's contact details.


def _contact_page(contact: str) -> str:
    def column(body: str) -> str:
        return f'<div class="col">{body}</div>'

    return (
        "<html><head><title>Contact</title></head><body>"
        '<header><form role="search"><input name="s"><button>Go</button></form>'
        '</header><div class="row">'
        + column(
            "<h2>Head office</h2><p>Example Services Ltd, 12 Sample Street, second "
            "floor, rear building, Exampletown, next to the old market hall.</p>"
        )
        + column(
            "<h2>Workshop</h2><p>Example Services Ltd, 98 Placeholder Road, ground "
            "floor, yard entrance, Sampleville, opposite the railway station.</p>"
        )
        + '</div><div class="row">'
        + column(
            "<h3>Opening hours</h3><ul><li>Monday to Friday 9 to 17</li>"
            "<li>Saturday 10 to 13</li></ul>"
        )
        + column(f"<h3>Complaints</h3><p>{contact}</p>")
        + '</div><form action="/contact"><p>Send us a message and we will answer '
        "within two working days.</p><input name='n'><textarea></textarea>"
        "<button>Send</button></form></body></html>"
    )


@pytest.mark.parametrize(
    ("contact", "fact"),
    [
        (
            '<a href="mailto:complaints@example.com">complaints@example.com</a>',
            "complaints@example.com",
        ),
        ("Postfach 100, 12345 Exampletown", "12345 Exampletown"),
    ],
    ids=["email", "postal-address"],
)
def test_short_contact_page_keeps_its_contact_details(
    contact: str, fact: str
) -> None:
    markdown = extract_html(_contact_page(contact)).markdown

    assert fact in markdown
    assert "Saturday 10 to 13" in markdown


@pytest.mark.parametrize(
    ("baseline_words", "main", "kept"),
    [
        (60, "word " * 40, "baseline"),
        (60, "word " * 40 + "a@example.com", "main"),
        (99, "word " * 60, "baseline"),
        (100, "word " * 60, "main"),
    ],
    ids=["fact-lost", "fact-kept", "just-short", "long-enough"],
)
def test_contact_guard_applies_only_to_short_pages(
    monkeypatch, baseline_words: int, main: str, kept: str
) -> None:
    baseline = "word " * (baseline_words - 1) + "a@example.com"
    monkeypatch.setattr(extract, "_markitdown_markdown", lambda _html: baseline)
    monkeypatch.setattr(extract, "_readability_markdown", lambda _html: main)

    markdown = extract.extract_html("<p>x</p>").markdown

    assert markdown == {"baseline": baseline, "main": main}[kept]
