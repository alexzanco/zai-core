"""The contact-fact search: linear on hostile text (REV2-R3-007)."""

from __future__ import annotations

import re
import time

import pytest

from zai_core.fetch import quality

MIB = 1 << 20


# --- contact facts (REV2-R3-007) --------------------------------------------------

_OLD_CONTACT_FACT = re.compile(
    r"\b\d{5}\s+[A-ZÄÖÜ][\w.-]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
)


@pytest.mark.parametrize(
    "text",
    [
        "10367 Berlin",
        "Musterstraße 1, 80331 München",
        "04109\nLeipzig",
        "PLZ12345 Ort",
        "123456 Berlin",
        "12345 ort",
        "info@praxis.example",
        "E-Mail: vorname.nachname+termin@mail.praxis.example.",
        "jürgen.müller@bäckerei.example",
        "(kontakt@verein.example)",
        "mailto:a_b-c@d-e.example",
        "...@a.example",
        "a@b@c.example",
        "info(at)praxis.example",
        "info@localhost",
        "@handle und 5 Euro",
        "Öffnungszeiten: Mo-Fr 9-17 Uhr",
        "",
    ],
)
def test_the_contact_search_answers_as_before(text: str) -> None:
    assert quality.text_carries_contact(text) is bool(_OLD_CONTACT_FACT.search(text))


@pytest.mark.parametrize(
    "text",
    ["a" * MIB, "a." * (MIB // 2), "a@" * (MIB // 2), "1" * MIB, "12345" + " " * MIB],
    ids=["word", "dotted", "ats", "digits", "spaces"],
)
def test_the_contact_search_is_linear_on_hostile_text(text: str) -> None:
    started = time.perf_counter()

    assert quality.text_carries_contact(text) is False
    assert time.perf_counter() - started < 1.0
