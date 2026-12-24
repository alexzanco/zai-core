from __future__ import annotations

import hashlib

import pytest

import zai_core.fetch.core as core
from zai_core.errors import IoError
from zai_core.fetch import text_hash
from zai_core.fetch.http import FETCH_MAX_BYTES, FetchedResponse
from zai_core.fetch.playwright_provider import RenderedPage
from zai_core.fetch.quality import PDF_MAX_BYTES


def _article(word: str = "content", count: int = 100) -> bytes:
    return (
        "<html lang='en'><head><title>Example</title></head><body><h1>Title</h1>"
        f"<p>{' '.join([word] * count)}</p></body></html>"
    ).encode()


def test_text_hash_collapses_whitespace_but_preserves_case() -> None:
    assert text_hash(" One\n two ") == text_hash("One two")
    assert text_hash("One two") != text_hash("one two")


def test_normal_html_hash_medium_and_quality(monkeypatch) -> None:
    content = _article()
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(content, 200, "utf-8", "text/html"),
    )

    result = core.fetch_url("https://example.com")

    assert result.content_hash == hashlib.sha256(content).hexdigest()
    normalized_text = " ".join(result.text.split()).encode()
    assert result.text_hash == hashlib.sha256(normalized_text).hexdigest()
    assert result.medium == "html"
    assert result.suffix == ".html"
    assert result.error_kind is None


def test_thin_html_rerenders_and_rehashes(monkeypatch) -> None:
    # A client-rendered shell: nearly no text, and the script that would fill it.
    initial = (
        b"<html><body><div id='app'>thin</div>"
        b"<script src='app.js'></script></body></html>"
    )
    rendered = _article("rendered")
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(initial, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda _url, **_kwargs: RenderedPage(rendered.decode(), 200),
    )

    result = core.fetch_url("https://example.com")

    assert result.content == rendered
    assert result.content_hash == hashlib.sha256(rendered).hexdigest()
    assert result.error_kind is None


def test_small_scriptless_page_is_read_in_full(monkeypatch) -> None:
    """Fifteen words on a 2 KB hand-written page are all the page says.

    A parish site's `kontakt.html` (orthodox-spandau.bplaced.net, 2026-09-21)
    names the priest, address and phone in fifteen words; the word floor read
    it as a failed parse and staging refused the best evidence the site had.
    No render is attempted either: there is no script to wait for.
    """
    page = (
        b"<html><body><p>Pfarrer: Viktor Savik Melanchthonkirche Melanchthonplatz 1 "
        b"13595 Berlin Telefon: 0175 770 34 16</p></body></html>"
    )
    rendered: list[str] = []
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda url, **_kwargs: rendered.append(url) or RenderedPage("<p>x</p>", 200),
    )

    result = core.fetch_url("https://example.com/kontakt.html")

    assert result.error_kind is None
    assert result.content == page
    assert rendered == []


def test_f5_rejection_page_is_blocked_not_read_in_full(monkeypatch) -> None:
    page = (
        b"<html><head><title>Request Rejected</title></head>"
        b"<body>The requested URL was rejected. Your support ID is: 1</body></html>"
    )
    rendered: list[str] = []
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda url, **_kwargs: rendered.append(url) or RenderedPage(page.decode(), 200),
    )

    result = core.fetch_url("https://example.com")

    assert result.error_kind == "blocked"
    assert rendered == ["https://example.com"]


def test_blocked_static_page_is_replaced_by_a_render_that_passes(monkeypatch) -> None:
    page = b'<html><script>window["bobcmn"] = "1";</script></html>'
    article = _article()
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda _url, **_kwargs: RenderedPage(article.decode(), 200),
    )

    result = core.fetch_url("https://example.com")

    assert result.error_kind is None
    assert result.content == article


def test_f5_challenge_that_never_fills_is_blocked(monkeypatch) -> None:
    page = b'<html><script>window["bobcmn"] = "1";</script></html>'
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda _url, **_kwargs: RenderedPage(page.decode(), 200),
    )

    assert core.fetch_url("https://example.com").error_kind == "blocked"


def test_cloudflare_block_page_is_blocked_at_any_length(monkeypatch) -> None:
    page = _article().replace(
        b"<title>Example</title>",
        b"<title>Attention Required! | Cloudflare</title>",
    )
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )
    monkeypatch.setattr(core, "_render_via_playwright", lambda *_args, **_kwargs: None)

    assert core.fetch_url("https://example.com").error_kind == "blocked"


def test_real_page_carrying_a_challenge_script_is_not_blocked(monkeypatch) -> None:
    page = _article().replace(b"</head>", b'<script>window["bobcmn"]=1</script></head>')
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(page, 200, "utf-8", "text/html"),
    )

    assert core.fetch_url("https://example.com").error_kind is None


def test_oversized_pdf_is_data_quality_problem(monkeypatch) -> None:
    content = b"x" * (PDF_MAX_BYTES + 1)
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(content, 200, None, "application/pdf"),
    )

    result = core.fetch_url("https://example.com/file.pdf")

    assert result.medium == "pdf"
    assert result.error_kind == "pdf_too_large"
    assert result.text == ""


def test_non_2xx_raises_io_error(monkeypatch) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(b"no", 500, None, "text/plain"),
    )

    with pytest.raises(IoError, match="HTTP 500"):
        core.fetch_url("https://example.com")


def test_rendered_attempt_receives_the_raw_attempts_remaining_budget(
    monkeypatch,
) -> None:
    raw = b"<html><body>thin</body></html>"
    received_limit: int | None = None
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(raw, 403, "utf-8", "text/html"),
    )

    def fake_render(_url: str, *, max_bytes: int, **_kwargs) -> RenderedPage:
        nonlocal received_limit
        received_limit = max_bytes
        return RenderedPage(_article().decode(), 200)

    monkeypatch.setattr(core, "_render_via_playwright", fake_render)

    result = core.fetch_url("https://example.com")

    assert result.error_kind is None
    assert received_limit == FETCH_MAX_BYTES - len(raw)


def test_a_short_contact_block_on_a_large_page_is_read_in_full() -> None:
    """A small business /about page: a Jimdo Impressum of 19 words."""
    from zai_core.fetch.quality import html_error_kind

    page = "<html><script>jimdo()</script>" + "<p>menu</p>" * 2000 + "</html>"
    impressum = (
        "# Impressum\n\nIrina Chipowski\n\nPaul -Zobel- Str. 8b\n\n10367 Berlin\n\n"
        "kontakt@praxis.example\n\n030/55153511"
    )
    words = len(impressum.split())
    assert html_error_kind(words, html=page, text=impressum) is None
    # The same page with no contact fact is still a thin read.
    assert html_error_kind(words, html=page, text="Herzlich willkommen " * 4) == (
        "parse_thin"
    )
    assert html_error_kind(words, html=page) == "parse_thin"


def test_result_carries_final_url_content_type_and_is_not_rendered(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(
            _article(), 200, "utf-8", "text/html", "https://example.com/final"
        ),
    )

    result = core.fetch_url("https://example.com/start")

    assert result.final_url == "https://example.com/final"
    assert result.content_type == "text/html"
    assert result.rendered is False


def test_final_url_is_the_request_url_when_the_transport_gives_none(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(_article(), 200, "utf-8", "text/html"),
    )

    assert core.fetch_url("https://example.com/a").final_url == "https://example.com/a"


def test_forced_render_is_marked_rendered_with_the_rendered_final_url(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda _url, **_kwargs: RenderedPage(
            _article("dom").decode(), 200, "https://example.com/landed"
        ),
    )

    result = core.fetch_url("https://example.com/a", render=True)

    assert result.rendered is True
    assert result.final_url == "https://example.com/landed"
    assert result.content_type == "text/html"


def test_fallback_render_is_marked_rendered(monkeypatch) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(
            b"<html><body><div id='app'>thin</div><script src='a.js'></script>"
            b"</body></html>",
            200,
            "utf-8",
            "text/html",
        ),
    )
    monkeypatch.setattr(
        core,
        "_render_via_playwright",
        lambda _url, **_kwargs: RenderedPage(_article("filled").decode(), 200),
    )

    result = core.fetch_url("https://example.com/a")

    assert result.rendered is True
    assert result.final_url == "https://example.com/a"


def test_a_render_that_is_unavailable_is_never_claimed(monkeypatch) -> None:
    """Playwright missing: `render=True` falls back to HTTP and says so."""
    monkeypatch.setattr(core, "_render_via_playwright", lambda _url, **_kwargs: None)
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(_article(), 200, "utf-8", "text/html"),
    )

    result = core.fetch_url("https://example.com/a", render=True)

    assert result.rendered is False
    assert result.error_kind is None


def test_non_2xx_error_carries_the_status_in_its_payload(monkeypatch) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(b"gone", 404, None, "text/plain"),
    )

    with pytest.raises(IoError) as raised:
        core.fetch_url("https://example.com/missing")

    assert raised.value.code == "fetch-non-2xx"
    assert raised.value.payload == {
        "status_code": 404,
        "url": "https://example.com/missing",
    }
