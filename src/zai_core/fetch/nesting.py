"""Bound the element depth of a page before anything parses or walks it.

Unclosed elements nest without end, and the parser, the converter and every
walk up the parent chain then cost the square of the depth. Below `MAX_DEPTH`
a page is passed through untouched; deeper start tags, and their end tags, are
replaced by a space. No text is removed: it only stops being nested further.

One pass over the text, following the HTML tokenizer closely enough that markup
cannot hide tags from it. It is not a parser: where in doubt it counts an
element as still open.
"""

from __future__ import annotations

import re

# Far beyond real pages, which rarely pass 50.
MAX_DEPTH = 256

# A name, then attributes as the tokenizer reads them: a quote opens a value only
# after "=". Possessive throughout, so a tag that never ends costs one scan.
_TAG = re.compile(
    r"<(/?)([A-Za-z][^\s/>]*+)"
    r"(?>[\s/]++|[^\s/>][^\s/>=]*+"
    r"""(?>\s*+=\s*+(?>"[^"]*+"|'[^']*+'|[^\s>"'][^\s>]*+)?+)?+)*+>"""
)
_COMMENT_END = re.compile(r"--!?>")
_VOID = frozenset(
    "area base basefont bgsound br col embed frame hr img input keygen link meta "
    "param source track wbr".split()
)
# The parser ignores a repeat of these.
_SINGLE = frozenset(("html", "head", "body"))
_RAW_TEXT = frozenset(
    ("script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes")
)
_FOREIGN = frozenset(("svg", "math"))
# Elements that end SVG or MathML content when they appear in it.
_BREAKOUT = frozenset(
    "b big blockquote body br center code dd div dl dt em embed h1 h2 h3 h4 h5 h6 "
    "head hr i img li listing menu meta nobr ol p pre ruby s small span strong "
    "strike sub sup table tt u ul var".split()
)
_CLOSES_P = frozenset(
    "address article aside blockquote details dialog dir div dl fieldset figcaption "
    "figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr li main menu nav ol p "
    "pre section summary ul dd dt".split()
)
# Start tags that end the open element of these names, when it is the innermost.
_IMPLIED_END = {
    "li": ("li",),
    "dt": ("dt", "dd"),
    "dd": ("dt", "dd"),
    "option": ("option",),
    "optgroup": ("option", "optgroup"),
    "td": ("td", "th"),
    "th": ("td", "th"),
    "tr": ("td", "th", "tr"),
    "tbody": ("td", "th", "tr", "thead", "tbody"),
    "tfoot": ("td", "th", "tr", "thead", "tbody"),
}


def cap_depth(html: str, *, max_depth: int = MAX_DEPTH) -> str:
    """`html` with no element opened deeper than `max_depth`."""
    open_elements: list[str] = []  # those from index max_depth on were dropped
    counts: dict[str, int] = {}
    foreign = 0
    kept: list[str] = []
    copied = position = 0

    def pop() -> str:
        nonlocal foreign
        name = open_elements.pop()
        counts[name] -= 1
        foreign -= name in _FOREIGN
        return name

    def drop(start: int, end: int) -> None:
        nonlocal copied
        kept.append(html[copied:start])
        kept.append(" ")
        copied = end

    while (start := html.find("<", position)) >= 0:
        if html.startswith("<!--", start):
            close = _COMMENT_END.search(html, start + 2)
            if close is None:
                break
            position = close.end()
            continue
        tag = _TAG.match(html, start)
        if tag is None:
            following = html[start + 1 : start + 3]
            if following[:1].isascii() and following[:1].isalpha():
                break  # a tag that never ends: the parser drops the rest
            if following[:1] == "/" and following[1:].isascii():
                if following[1:].isalpha():
                    break
            if following[:1] in ("!", "?", "/"):
                close_at = html.find(">", start + 1)
                if close_at < 0:
                    break
                position = close_at + 1
            else:
                position = start + 1
            continue
        position = tag.end()
        closing, name = tag.group(1), tag.group(2).lower()
        if closing:
            if counts.get(name):
                while pop() != name:
                    pass
                if len(open_elements) >= max_depth:
                    drop(start, position)
            continue
        if foreign and name in _BREAKOUT:
            while foreign:
                pop()
        if not foreign and name in _RAW_TEXT:
            close = re.compile(rf"</{name}(?=[\s/>])", re.I).search(html, position)
            if close is None:
                break
            position = close.start()
            continue
        if name == "plaintext":
            break
        if name in _VOID or name in _SINGLE:
            continue
        if foreign and html[position - 2] == "/":
            continue  # self-closing, which only foreign content honours
        if name in _CLOSES_P and open_elements[-1:] == ["p"]:
            pop()
        while open_elements and open_elements[-1] in _IMPLIED_END.get(name, ()):
            pop()
        if len(open_elements) >= max_depth:
            drop(start, position)
        open_elements.append(name)
        counts[name] = counts.get(name, 0) + 1
        foreign += name in _FOREIGN

    if not kept:
        return html
    kept.append(html[copied:])
    return "".join(kept)
