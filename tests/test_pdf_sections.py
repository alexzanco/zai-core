from pathlib import Path

from zai_core.fetch.pdf import extract_pdf_sections


def test_text_bearing_fixture_never_returns_empty() -> None:
    raw = (Path(__file__).parent / "fixtures" / "sample.pdf").read_bytes()
    sections = extract_pdf_sections(raw)
    assert sections
    assert any(section.text.strip() or section.title for section in sections)
    assert all(section.page_start >= 1 for section in sections)


def test_real_multi_heading_fixture_is_deterministic() -> None:
    raw = (Path(__file__).parent / "fixtures" / "multi_heading.pdf").read_bytes()
    first = extract_pdf_sections(raw)
    second = extract_pdf_sections(raw)
    assert first == second
    assert [section.title for section in first] == ["Credentials", "Prices"]
    assert "Berlin bar" in first[0].text
    assert "EUR 100" in first[1].text
