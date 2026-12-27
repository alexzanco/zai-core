"""XML from a web server, parsed without letting it grow in memory.

A declared entity, or an attribute with a default value, repeats its text
wherever it is used: a few megabytes become gigabytes. Sitemaps and feeds need
neither, so a document that declares one is refused. A DOCTYPE on its own is
fine: RSS 0.91 feeds have one.
"""

from __future__ import annotations

from xml.etree import ElementTree
from xml.parsers import expat


class _Declares(Exception):
    """The document declares something that expands."""


class _PrologEnd(Exception):
    """The first element: no declaration can follow."""


def _declares_expansion(text: str) -> bool:
    def entity(*_args: object) -> None:
        raise _Declares

    def attribute(
        _element: str, _name: str, _type: str, default: str | None, _required: int
    ) -> None:
        if default is not None:
            raise _Declares

    def element(*_args: object) -> None:
        raise _PrologEnd

    # The parser ElementTree uses, so both read the same declarations.
    parser = expat.ParserCreate()
    parser.EntityDeclHandler = entity
    parser.AttlistDeclHandler = attribute
    parser.StartElementHandler = element
    try:
        parser.Parse(text, True)
    except _Declares:
        return True
    except (_PrologEnd, expat.ExpatError):
        # A broken document is for the real parser to refuse.
        return False
    return False


def parse_xml(text: str) -> ElementTree.Element | None:
    """The root element, or None for a document that is unparseable or refused."""
    text = text.removeprefix("\ufeff")
    if _declares_expansion(text):
        return None
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None
