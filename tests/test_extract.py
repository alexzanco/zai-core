from __future__ import annotations

from pathlib import Path

import pytest

import zai_core.fetch.extract as extract
from zai_core.fetch.extract import (
    decode_html_bytes,
    extract_html,
    extract_via_markitdown,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_extract_html_markdown_and_metadata() -> None:
    html = (FIXTURES / "source_article.html").read_text(encoding="utf-8")

    result = extract_html(html)

    assert result.markdown == (
        "# Official Guidance\n\n"
        "First paragraph about Bildungsgutschein eligibility.\n\n"
        "## Requirements\n\n"
        "Second paragraph with concrete requirements.\n\n"
        "* Training must be approved.\n"
        "* Applicants need advice before starting."
    )
    assert "Navigation skip" not in result.markdown
    assert "Footer skip" not in result.markdown
    assert "Accept cookies" not in result.markdown
    assert result.title == "Official Guidance"
    assert result.publisher == "Bundesagentur"
    assert result.published_at == "2026-06-01"
    assert result.language == "de"


def test_html_loads_no_file_type_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # `MarkItDown()` loads one for each instance, with a thread for every core.
    def _loaded(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("MarkItDown was built for an HTML page")

    monkeypatch.setattr("markitdown.MarkItDown", _loaded)

    markdown = extract._markitdown_markdown(
        "<html><body><h1>Prüfung</h1><p>Größe<br>zwei</p>"
        "<pre>a  \n\n\n\nb</pre></body></html>"
    )

    assert "# Prüfung" in markdown
    assert "Größe" in markdown
    # the library's own clean-up of every result
    assert "\n\n\n" not in markdown
    assert not any(line.endswith(" ") for line in markdown.split("\n"))


def test_links_survive_extraction() -> None:
    html = (
        "<html lang='en'><body><main><h1>Guide</h1>"
        "<p>See <a href='https://example.com/rules'>the rules</a> before you "
        "apply; the linked page explains every requirement in detail.</p>"
        "</main></body></html>"
    )

    result = extract_html(html)

    assert "[the rules](https://example.com/rules)" in result.markdown


def test_tag_walk_is_last_resort_when_markitdown_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = (FIXTURES / "degenerate.html").read_text(encoding="utf-8")

    def _boom(_html: str) -> str:
        raise RuntimeError("markitdown unavailable")

    monkeypatch.setattr(extract, "_markitdown_markdown", _boom)

    result = extract_html(html)

    assert result.markdown == "# Degenerate Title\n\nOnly fallback content remains."


def test_fallback_markdown_path_triggers_on_degenerate_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = (FIXTURES / "degenerate.html").read_text(encoding="utf-8")

    def _boom(_html: str) -> str:
        raise RuntimeError("markitdown unavailable")

    monkeypatch.setattr(extract, "_markitdown_markdown", _boom)
    monkeypatch.setattr(extract, "_selectolax_markdown", lambda _html: ("", None))

    result = extract_html(html)

    assert result.markdown == "# Degenerate Title\n\nOnly fallback content remains."


def test_decode_html_bytes_honors_declared_charset() -> None:
    raw = (
        (FIXTURES / "latin1_umlaut.html")
        .read_text(encoding="utf-8")
        .encode("iso-8859-1")
    )

    decoded = decode_html_bytes(raw, declared_encoding="iso-8859-1")

    assert "Über Förderung für Beschäftigte" in decoded
    assert "\ufffd" not in decoded


def test_decode_html_bytes_sniffs_meta_charset() -> None:
    raw = (
        (FIXTURES / "latin1_umlaut.html")
        .read_text(encoding="utf-8")
        .encode("iso-8859-1")
    )

    decoded = decode_html_bytes(raw)

    assert "Maßnahmen" in decoded
    assert "\ufffd" not in decoded


def test_statute_definition_list_extracted_natively() -> None:
    html = (FIXTURES / "statute_thin.html").read_text(encoding="utf-8")

    result = extract_html(html)

    assert result.markdown.startswith("# § 83 Weiterbildungskosten")
    assert "Weiterbildungskosten sind Lehrgangskosten" in result.markdown
    assert "Die Agentur für Arbeit kann die Kosten übernehmen" in result.markdown
    assert "Service Navigation" not in result.markdown
    assert "Footer Navigation" not in result.markdown


def test_ratio_guard_rejects_overpruned_main_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline = " ".join(f"word{i}" for i in range(200))

    monkeypatch.setattr(extract, "_markitdown_markdown", lambda _html: baseline)
    monkeypatch.setattr(
        extract, "_readability_markdown", lambda _html: "# Tiny\n\nalmost nothing"
    )

    result = extract_html("<html><body><p>irrelevant</p></body></html>")

    assert result.markdown == baseline


def test_ratio_guard_accepts_sufficient_main_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline = " ".join(f"word{i}" for i in range(100))
    main = " ".join(f"word{i}" for i in range(60))

    monkeypatch.setattr(extract, "_markitdown_markdown", lambda _html: baseline)
    monkeypatch.setattr(extract, "_readability_markdown", lambda _html: main)

    result = extract_html("<html><body><p>irrelevant</p></body></html>")

    assert result.markdown == main


def test_extract_via_markitdown_reads_real_binary_fixtures() -> None:
    cases = [
        ("sample.pdf", ".pdf", "ZANCO PDF Bildungsgutschein Foerderung"),
        ("sample.epub", ".epub", "ZANCO EPUB Anerkennung Abschluss"),
        ("sample.zip", ".zip", "ZANCO ZIP Gesetzestext Daten"),
    ]

    for filename, extension, marker in cases:
        result = extract_via_markitdown(
            (FIXTURES / filename).read_bytes(),
            file_extension=extension,
        )

        assert marker in result.markdown
        assert len(result.markdown.split()) > 0


def test_extract_via_markitdown_returns_empty_on_bad_binary() -> None:
    result = extract_via_markitdown(b"%PDF-1.7 junk", file_extension="pdf")

    assert result.markdown == ""
    assert result.title is None
