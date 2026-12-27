"""Hostile XML: a document that can expand in memory is treated as unparseable."""

from __future__ import annotations

import pytest

from zai_core.site.feeds import discover_feed_urls
from zai_core.site.sitemap import parse_sitemap_document
from zai_core.site.transport import FetchedText

BIG = "a" * 1000
# Each declaration, used many times, is a small file that grows a lot in memory.
DECLARATIONS = {
    "general entity": (f'<!ENTITY e "{BIG}">', "&e;"),
    "nested entity": (f'<!ENTITY a "{BIG}"><!ENTITY e "&a;&a;">', "&e;"),
    "external entity": ('<!ENTITY e SYSTEM "file:///etc/hostname">', "&e;"),
    "parameter entity": (f'<!ENTITY % p "{BIG}">', ""),
    "parameter entity that declares": (
        "<!ENTITY % p \"<!ENTITY e 'x'>\"> %p;",
        "&e;",
    ),
    "unparsed entity": ('<!NOTATION n SYSTEM "n"><!ENTITY e SYSTEM "u" NDATA n>', ""),
    "standalone after unread reference": (f'%missing; <!ENTITY e "{BIG}">', "&e;"),
    "attribute default": (f'<!ATTLIST loc a CDATA "{BIG}">', ""),
    "fixed attribute": (f'<!ATTLIST link a CDATA #FIXED "{BIG}">', ""),
}
PROLOGS = {
    "plain": "",
    "xml declaration": '<?xml version="1.0" encoding="UTF-8"?>',
    "utf-16 declaration": '<?xml version="1.0" encoding="UTF-16"?>',
    "standalone": '<?xml version="1.0" standalone="yes"?>',
    "byte order mark": "\ufeff",
}


def _sitemap(prolog: str, subset: str, use: str) -> str:
    return (
        f"{prolog}<!DOCTYPE urlset [{subset}]>"
        f"<urlset><url><loc>https://example.com/{use}</loc></url></urlset>"
    )


def _feed_urls(document: str) -> list[str]:
    def fetch(url: str) -> FetchedText:
        if url.endswith("/feed"):
            return FetchedText(200, document, False)
        return FetchedText(404, None, False)

    return discover_feed_urls("https://example.com", homepage_html="", fetch_text=fetch)


@pytest.mark.parametrize("prolog", PROLOGS.values(), ids=PROLOGS)
@pytest.mark.parametrize("subset,use", DECLARATIONS.values(), ids=DECLARATIONS)
def test_sitemap_that_declares_an_entity_is_unparseable(prolog, subset, use) -> None:
    # "standalone" has to come with the XML declaration that asks for it.
    assert parse_sitemap_document(_sitemap(prolog, subset, use)) == []


@pytest.mark.parametrize("subset,use", DECLARATIONS.values(), ids=DECLARATIONS)
def test_feed_that_declares_an_entity_is_unparseable(subset, use) -> None:
    document = (
        f'<?xml version="1.0"?><!DOCTYPE rss [{subset}]><rss><channel>'
        f"<item><link>https://example.com/{use}</link></item></channel></rss>"
    )
    assert _feed_urls(document) == []


def test_rss_091_doctype_without_declarations_still_parses() -> None:
    document = (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE rss PUBLIC "-//Netscape Communications//DTD RSS 0.91//EN" '
        '"http://my.netscape.com/publish/formats/rss-0.91.dtd">\n'
        '<rss version="0.91"><channel>'
        "<item><link>https://example.com/old</link></item></channel></rss>"
    )
    assert _feed_urls(document) == ["https://example.com/old"]


@pytest.mark.parametrize(
    "doctype",
    [
        "<!DOCTYPE urlset>",
        '<!DOCTYPE urlset SYSTEM "sitemap.dtd">',
        "<!DOCTYPE urlset [<!ELEMENT urlset ANY><!ATTLIST url id ID #IMPLIED>]>",
        "<!-- <!DOCTYPE urlset [<!ENTITY e 'x'>]> -->",
    ],
)
def test_harmless_doctype_still_parses(doctype) -> None:
    document = (
        f"{doctype}<urlset><url><loc>https://example.com/a&amp;b</loc></url></urlset>"
    )
    assert parse_sitemap_document(document) == [
        ("https://example.com/a&b", None, False)
    ]


def test_entity_text_inside_cdata_is_only_text() -> None:
    document = (
        "<urlset><url><loc><![CDATA[https://example.com/<!ENTITY]]></loc></url>"
        "</urlset>"
    )
    assert parse_sitemap_document(document) == [
        ("https://example.com/<!ENTITY", None, False)
    ]
