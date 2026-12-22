"""Deterministic, text-only PDF section extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO
from statistics import median


@dataclass(frozen=True)
class PdfSection:
    title: str | None
    level: int
    page_start: int
    page_end: int
    text: str


@dataclass(frozen=True)
class _Line:
    page: int
    text: str
    size: float
    bold: bool


def _pdfplumber_lines(raw: bytes) -> list[_Line]:
    import pdfplumber

    lines: list[_Line] = []
    with pdfplumber.open(BytesIO(raw)) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            words = page.extract_words(
                extra_attrs=["size", "fontname"],
                use_text_flow=True,
                keep_blank_chars=False,
            )
            grouped: list[list[dict[str, object]]] = []
            for word in words:
                top = float(word["top"])
                if not grouped or abs(float(grouped[-1][0]["top"]) - top) > 2:
                    grouped.append([word])
                else:
                    grouped[-1].append(word)
            for group in grouped:
                text = " ".join(str(word["text"]) for word in group).strip()
                if not text:
                    continue
                sizes = [float(word.get("size") or 0) for word in group]
                font_names = " ".join(str(word.get("fontname") or "") for word in group)
                lines.append(
                    _Line(
                        page_number,
                        text,
                        median(sizes) if sizes else 0,
                        bool(re.search(r"bold|black|heavy", font_names, re.I)),
                    )
                )
    return lines


def _fallback_text(raw: bytes) -> str:
    from pdfminer.high_level import extract_text

    return extract_text(BytesIO(raw)).strip()


def extract_pdf_sections(raw: bytes) -> list[PdfSection]:
    """Extract heading-delimited sections, falling back to one text section."""
    try:
        lines = _pdfplumber_lines(raw)
    except Exception:
        text = _fallback_text(raw)
        return [PdfSection(None, 1, 1, 1, text)] if text else []
    if not lines:
        text = _fallback_text(raw)
        return [PdfSection(None, 1, 1, 1, text)] if text else []

    sizes = [line.size for line in lines if line.size > 0 and len(line.text) > 20]
    body_size = median(sizes or [line.size for line in lines if line.size > 0] or [10])
    headings = [
        line
        for line in lines
        if len(line.text) <= 160
        and (
            line.size >= body_size * 1.18
            or (line.bold and line.size >= body_size and len(line.text.split()) <= 14)
        )
    ]
    if not headings:
        text = "\n".join(line.text for line in lines).strip()
        return [
            PdfSection(
                None,
                1,
                min(line.page for line in lines),
                max(line.page for line in lines),
                text,
            )
        ]

    distinct_sizes = sorted({round(line.size, 1) for line in headings}, reverse=True)
    sections: list[PdfSection] = []
    current_title: str | None = None
    current_level = 1
    current_start = lines[0].page
    current_lines: list[str] = []
    heading_ids = {id(line) for line in headings}
    for line in lines:
        if id(line) in heading_ids:
            if current_title is not None or current_lines:
                sections.append(
                    PdfSection(
                        current_title,
                        current_level,
                        current_start,
                        line.page,
                        "\n".join(current_lines).strip(),
                    )
                )
            current_title = line.text
            current_level = distinct_sizes.index(round(line.size, 1)) + 1
            current_start = line.page
            current_lines = []
        else:
            current_lines.append(line.text)
    if current_title is not None or current_lines:
        sections.append(
            PdfSection(
                current_title,
                current_level,
                current_start,
                lines[-1].page,
                "\n".join(current_lines).strip(),
            )
        )
    return sections


__all__ = ["PdfSection", "extract_pdf_sections"]
