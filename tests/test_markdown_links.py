"""Relative links and anchors in every Markdown file, checked offline."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).parents[1]
_SKIP = {".git", ".venv", "dist", "node_modules", ".pytest_cache", ".ruff_cache"}
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,}).*?^ {0,3}\1[ \t]*$", re.M | re.S)
_CODE_SPAN = re.compile(r"`[^`\n]*`")
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s+<?([^\s>]+)>?", re.M)
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$", re.M)


def _anchors(text: str) -> set[str]:
    """The ids GitHub gives the headings, numbering repeats."""
    seen: dict[str, int] = {}
    anchors = set()
    for heading in _HEADING.findall(_FENCE.sub("", text)):
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", plain.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(f"{slug}-{count}" if count else slug)
    return anchors


def _broken(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    prose = _CODE_SPAN.sub("", _FENCE.sub("", text))
    broken = []
    for target in _LINK.findall(prose) + _DEFINITION.findall(prose):
        if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target):
            continue  # external: not checked
        file, _, anchor = target.partition("#")
        linked = (path.parent / unquote(file)).resolve() if file else path
        if not linked.is_relative_to(ROOT.resolve()) or not linked.exists():
            broken.append(f"{target}: no such file")
        elif anchor and linked.suffix == ".md":
            if unquote(anchor) not in _anchors(linked.read_text(encoding="utf-8")):
                broken.append(f"{target}: no such heading")
    return broken


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="needs a repository checkout")
def test_relative_links_and_anchors_resolve() -> None:
    files = [
        path
        for path in ROOT.rglob("*.md")
        if not _SKIP.intersection(path.relative_to(ROOT).parts)
    ]
    assert files

    broken = [
        f"{path.relative_to(ROOT)} -> {problem}"
        for path in sorted(files)
        for problem in _broken(path)
    ]

    assert broken == []


def test_the_checker_reports_a_missing_file_and_a_missing_heading(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    (tmp_path / "other.md").write_text("## A `b` c\n## A b c\n", encoding="utf-8")
    page = tmp_path / "page.md"
    page.write_text(
        "[ok](other.md#a-b-c-1) [web](https://example.org/x)\n"
        "[gone](gone.md) [anchor](other.md#nothing) [self](#nothing)\n"
        "```\n[code](ignored.md)\n```\n",
        encoding="utf-8",
    )

    assert _broken(page) == [
        "gone.md: no such file",
        "other.md#nothing: no such heading",
        "#nothing: no such heading",
    ]
