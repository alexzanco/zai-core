"""Side-by-side comparison of HTML→markdown extractors against one URL.

Debug tooling only — never imported by src/zai_core. The candidate libraries
live in the `compare` dependency group, so the core dependency set stays
untouched.

Usage:
    uv run --group compare scripts/compare_extractors.py <url>
    uv run --group compare scripts/compare_extractors.py --file page.html
    ... [--out DIR]

Fetches the page once (same bytes for every candidate), runs each extractor,
writes one .md file per candidate plus the input HTML to the output
directory, and prints a stats table.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from zai_core.fetch.extract import decode_html_bytes, extract_html
from zai_core.fetch.http import http_get


@dataclass(frozen=True)
class CandidateResult:
    name: str
    markdown: str
    error: str | None


def _zai_core_current(html: str) -> str:
    return extract_html(html).markdown


def _markitdown_full(html: str) -> str:
    from io import BytesIO

    from markitdown import MarkItDown

    converter = MarkItDown(enable_plugins=False)
    result = converter.convert_stream(
        BytesIO(html.encode("utf-8")), file_extension=".html"
    )
    return result.markdown or ""


def _trafilatura_default(html: str) -> str:
    import trafilatura

    return trafilatura.extract(html, output_format="markdown") or ""


def _trafilatura_rich(html: str) -> str:
    import trafilatura

    return (
        trafilatura.extract(
            html,
            output_format="markdown",
            include_links=True,
            include_tables=True,
            include_formatting=True,
            favor_recall=True,
        )
        or ""
    )


def _html_to_markdown(html: str) -> str:
    from html_to_markdown import convert

    result = convert(html)
    return result if isinstance(result, str) else result.content


def _markdownify_full(html: str) -> str:
    from markdownify import markdownify

    return markdownify(html, heading_style="ATX")


def _html2text_full(html: str) -> str:
    import html2text

    handler = html2text.HTML2Text()
    handler.body_width = 0
    handler.ignore_images = True
    return handler.handle(html)


def _readability_markdownify(html: str) -> str:
    from markdownify import markdownify
    from readability import Document

    document = Document(html)
    title = (document.short_title() or "").strip()
    body = markdownify(document.summary(), heading_style="ATX")
    return f"# {title}\n\n{body}" if title else body


def _readability_markitdown(html: str) -> str:
    from readability import Document

    document = Document(html)
    title = (document.short_title() or "").strip()
    body = _markitdown_full(document.summary())
    return f"# {title}\n\n{body}" if title else body


def _chrome_strip_markitdown(html: str) -> str:
    """The path already latent in core: DOM chrome strip, then markitdown."""
    from zai_core.fetch.extract import _markitdown_markdown

    return _markitdown_markdown(html)


CANDIDATES: dict[str, Callable[[str], str]] = {
    "zai-core-current": _zai_core_current,
    "trafilatura-default": _trafilatura_default,
    "trafilatura-rich": _trafilatura_rich,
    "readability-markdownify": _readability_markdownify,
    "readability-markitdown": _readability_markitdown,
    "chrome-strip-markitdown": _chrome_strip_markitdown,
    "html-to-markdown": _html_to_markdown,
    "markdownify-full": _markdownify_full,
    "html2text-full": _html2text_full,
    "markitdown-full": _markitdown_full,
}


def _run_candidate(name: str, fn: Callable[[str], str], html: str) -> CandidateResult:
    try:
        markdown = (fn(html) or "").strip()
    except ModuleNotFoundError as exc:
        return CandidateResult(name, "", f"missing dependency: {exc.name}")
    except Exception as exc:
        return CandidateResult(name, "", f"{type(exc).__name__}: {exc}")
    return CandidateResult(name, markdown, None if markdown else "empty output")


def _stats(markdown: str) -> dict[str, int]:
    lines = markdown.splitlines()
    return {
        "words": len(markdown.split()),
        "lines": len(lines),
        "headings": sum(1 for line in lines if line.lstrip().startswith("#")),
        "links": len(re.findall(r"\]\(", markdown)),
        "table_rows": sum(1 for line in lines if line.lstrip().startswith("|")),
        "code_fences": sum(1 for line in lines if line.lstrip().startswith("```")),
    }


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:80] or "page"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", nargs="?", help="URL to fetch and compare")
    parser.add_argument("--file", help="local HTML file instead of a URL")
    parser.add_argument("--out", help="output directory (default: compare-out/<slug>)")
    args = parser.parse_args()

    if bool(args.url) == bool(args.file):
        parser.error("provide exactly one of <url> or --file")

    if args.file:
        source = Path(args.file)
        html = decode_html_bytes(source.read_bytes())
        slug = _slug(source.stem)
    else:
        parsed = urlparse(args.url)
        fetched = http_get(args.url)
        if not 200 <= fetched.status_code <= 299:
            print(f"error: HTTP {fetched.status_code} for {args.url}", file=sys.stderr)
            return 1
        html = decode_html_bytes(fetched.content, fetched.encoding)
        slug = _slug(f"{parsed.netloc}{parsed.path}")

    out_dir = Path(args.out) if args.out else Path("compare-out") / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "input.html").write_text(html, encoding="utf-8")

    results = [_run_candidate(name, fn, html) for name, fn in CANDIDATES.items()]
    for result in results:
        (out_dir / f"{result.name}.md").write_text(result.markdown, encoding="utf-8")

    header = ["candidate", "words", "lines", "heads", "links", "tbl", "fence"]
    rows = [header]
    for result in results:
        if result.error:
            rows.append([result.name, f"ERROR: {result.error}", "", "", "", "", ""])
            continue
        stats = _stats(result.markdown)
        rows.append(
            [
                result.name,
                str(stats["words"]),
                str(stats["lines"]),
                str(stats["headings"]),
                str(stats["links"]),
                str(stats["table_rows"]),
                str(stats["code_fences"]),
            ]
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    for row in rows:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())

    print(f"\noutputs: {out_dir}/", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
