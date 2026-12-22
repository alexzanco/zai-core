from dataclasses import asdict

from zai_core.fetch.metadata import PageMetadata, extract_page_metadata


def test_extracts_closed_metadata_and_resolves_urls() -> None:
    html = b"""
    <html lang="ru">
      <head>
        <title>  Example Provider  </title>
        <meta name="description" content="A useful profile">
        <meta property="og:title" content="Social title">
        <meta property="og:description" content="Social description">
        <meta property="og:image" content="/portrait.jpg">
        <link rel="alternate canonical" href="../profile">
      </head>
    </html>
    """
    result = extract_page_metadata(html, "https://example.test/team/page")
    assert result == PageMetadata(
        title="Example Provider",
        description="A useful profile",
        language="ru",
        canonical_url="https://example.test/profile",
        og_title="Social title",
        og_description="Social description",
        og_image="https://example.test/portrait.jpg",
    )
    assert set(asdict(result)) == {
        "title",
        "description",
        "language",
        "canonical_url",
        "og_title",
        "og_description",
        "og_image",
    }


def test_missing_values_are_none_without_language_detection() -> None:
    result = extract_page_metadata(
        b"<html><body>Plain text</body></html>", "https://x.test"
    )
    assert all(value is None for value in asdict(result).values())
