"""Deeply nested markup costs time in proportion to its size, and keeps its text."""

from __future__ import annotations

import subprocess
import sys

import pytest

from zai_core.fetch.extract import extract_html


@pytest.mark.parametrize(
    "piece",
    [
        "<aside>y</aside>",
        "<p>word</p>",
        "<header><h2>word</h2></header>",
    ],
)
def test_deeply_nested_page_is_extracted_in_bounded_time(piece: str) -> None:
    page = "<div>" * 8_000 + piece * 8_000
    child = (
        "import sys\n"
        "from zai_core.fetch.extract import extract_html\n"
        "extract_html(sys.stdin.read())\n"
    )

    subprocess.run(
        [sys.executable, "-W", "ignore", "-c", child],
        input=page,
        text=True,
        timeout=12,
        check=True,
    )


@pytest.mark.parametrize(
    "page",
    [
        "<div>" * 2_000 + "<p>alpha beta</p><p>gamma</p>",
        "<div>" * 2_000 + "alpha <span>beta</span></div> gamma",
        "<div a='>'>" * 2_000 + "<p>alpha beta gamma</p>",
        "<p title=it's>" + "<div x=<>" * 2_000 + "alpha beta gamma",
        "<!-- <div> -->" + "<svg>" + "<g/>" * 2_000 + "</svg><p>alpha beta gamma</p>",
    ],
)
def test_the_depth_cap_keeps_the_text(page: str) -> None:
    words = extract_html(page).markdown.split()

    assert {"alpha", "beta", "gamma"} <= set(words)


def test_the_cap_bounds_the_depth_the_parser_sees() -> None:
    from selectolax.parser import HTMLParser

    from zai_core.fetch.nesting import MAX_DEPTH, cap_depth

    hostile = (
        "<div x=<>" * 3_000
        + "<div a=\"<\">" * 3_000
        + "<section/>" * 3_000
        + "<span a'b>" * 3_000
    )
    deepest = 0
    for node in HTMLParser(cap_depth(hostile)).root.traverse():
        depth = 0
        while (node := node.parent) is not None:
            depth += 1
        deepest = max(deepest, depth)

    assert deepest <= MAX_DEPTH + 5


@pytest.mark.parametrize(
    "page",
    [
        "<html><body><main><div><p>a</p></div></main></body></html>",
        "<ul>" + "<li>one" * 3_000 + "</ul>",
        "<p>one" * 3_000,
        "<table>" + "<tr><td>a<td>b" * 2_000 + "</table>",
        "<br><img src=x><meta a>" * 2_000,
        "<script>" + "'<div>'" * 2_000 + "</script><p>x</p>",
    ],
)
def test_an_ordinary_page_is_left_alone(page: str) -> None:
    from zai_core.fetch.nesting import cap_depth

    assert cap_depth(page) is page
