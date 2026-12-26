"""The ready-made checks. No test here uses the network beyond loopback."""

from __future__ import annotations

import http.server
import json
import socket
import threading
from pathlib import Path

import pytest
from pydantic import BaseModel

import zai_core as zc
from zai_core import checks
from zai_core.errors import ValidationError


class Price(BaseModel):
    product: str
    price_eur: float


def _codes(check, draft: str | bytes, **inputs: str | bytes) -> list[str]:
    data = draft.encode() if isinstance(draft, str) else draft
    return [reason.code for reason in check(zc.Draft(data, inputs))]


@pytest.mark.parametrize(
    "draft, codes",
    [
        ('{"product": "lamp", "price_eur": 12.5}', []),
        ('{"product": "lamp"}', ["SCHEMA_INVALID"]),
        ('```json\n{"product": "lamp", "price_eur": 1}\n```', ["SCHEMA_INVALID"]),
        (b"\xff", ["SCHEMA_INVALID"]),
    ],
)
def test_schema(draft: str | bytes, codes: list[str]) -> None:
    assert _codes(checks.schema(Price), draft) == codes


NOTES = """We opened the new shop in May. "Sales are slow," Kim said.
The team’s goal is **more   walk-ins**."""


@pytest.mark.parametrize(
    "draft",
    [
        'Kim: "sales are slow."',
        "They want “more walk-ins”.",
        "„We opened the new shop“ and «the team's goal»",
        '{"summary": "Kim said \\"Sales are slow\\""}',
        "No quotes at all, it's fine.",
    ],
)
def test_real_quotes_pass(draft: str) -> None:
    assert _codes(checks.quotes_in("notes"), draft, notes=NOTES) == []


@pytest.mark.parametrize(
    "draft, code",
    [
        ('"we doubled revenue"', "QUOTE_NOT_IN_SOURCE"),
        ('"May" and "we doubled revenue"', "QUOTE_NOT_IN_SOURCE"),
        ('He said "no" and then "May"', "QUOTE_NOT_IN_SOURCE"),
        ('{"a": "“we doubled revenue”"}', "QUOTE_NOT_IN_SOURCE"),
        ('{"a": "\\"invented\\"", "a": "ok"}', "QUOTE_NOT_IN_SOURCE"),
        ('"' + "long invented text " * 40 + '"', "QUOTE_NOT_IN_SOURCE"),
        ('An open "quote', "QUOTE_UNPAIRED"),
        ("A stray” mark", "QUOTE_UNPAIRED"),
    ],
)
def test_invented_quotes_fail(draft: str, code: str) -> None:
    assert code in _codes(checks.quotes_in("notes"), draft, notes=NOTES)


SOURCE = """Item 42 costs 1.299,00 € (was 1 499). Weight 0.5 kg, 3 colours,
version 2.4.1, stock: 1'200, ratio 1,234."""


@pytest.mark.parametrize(
    "draft",
    [
        "1299",
        "1,299.00",
        "1.299",
        "1499 or 1 499",
        "0.50 kg and .5 kg",
        "version 2.4.1",
        "1200 in stock",
        "1.234 and 1234",
        '{"price_eur_2": 1299.0, "n": 3, "e": 1.299e3}',
    ],
)
def test_numbers_of_the_source_pass(draft: str) -> None:
    assert _codes(checks.numbers_in("page"), draft, page=SOURCE) == []


@pytest.mark.parametrize(
    "draft",
    [
        "1300",
        "12.99",
        "2.4.2",
        "5 kg",
        '{"price": 99}',
        # Two numbers in JSON, not the one the text would read.
        "[1,299]",
        '{"a": 99, "a": 3}',
        '{"99": "x"}',
    ],
)
def test_other_numbers_fail(draft: str) -> None:
    assert "NUMBER_NOT_IN_SOURCE" in _codes(
        checks.numbers_in("page"), draft, page=SOURCE
    )


@pytest.mark.parametrize(
    "draft, source",
    [
        ("höchstens 6 Wochen", "höchstens sechs Wochen"),
        ("at most 8 weeks", "Höchstens Acht Wochen"),
        ("30 Tage", "dreißig Tage"),
        ("30 Tage", "dreissig Tage"),
        ("21 Tage", "einundzwanzig Tage"),
        ("25 days", "twenty-five days"),
        ("25 days", "Twenty five days"),
        ("2 or 3", "two or three"),
        ("5 and 6", "five and six"),
        # The unit is not compared, as with "5 Milliarden" in digits.
        ("5 bn euro", "auf fünf Milliarden Euro"),
    ],
)
def test_a_number_word_in_the_source_counts(draft: str, source: str) -> None:
    assert _codes(checks.numbers_in("page"), draft, page=source) == []


@pytest.mark.parametrize(
    "draft, source",
    [
        ("8 Wochen", "sechs Wochen"),
        # Part of a larger number is not that number.
        ("20 days", "twenty-five days"),
        ("5 days", "twenty-five days"),
        ("5 Tage", "fünfzig Tage"),
        ("5 euro", "five hundred euro"),
        ("5 euro", "two hundred and five euro"),
        ("2 Tage", "zweifellos"),
        # Articles look like the word for 1, so it is not read.
        ("1 page", "one of the pages"),
    ],
)
def test_a_number_word_is_read_whole(draft: str, source: str) -> None:
    assert _codes(checks.numbers_in("page"), draft, page=source) == [
        "NUMBER_NOT_IN_SOURCE"
    ]


@pytest.mark.parametrize(
    "draft, source, codes",
    [
        ("3 mois", "Trois mois", []),
        ("24 heures", "vingt-quatre heures", []),
        ("6 Wochen", "sechs Wochen", []),
        ("3 euros", "trois mille euros", ["NUMBER_NOT_IN_SOURCE"]),
        ("20 heures", "vingt-quatre heures", ["NUMBER_NOT_IN_SOURCE"]),
    ],
)
def test_a_caller_can_add_number_words(draft: str, source: str, codes: list) -> None:
    words = {"Trois": 3, "quatre": 4, "vingt": 20, "mille": 1000}

    assert _codes(checks.numbers_in("page", words=words), draft, page=source) == codes
    if not draft.endswith("Wochen"):
        assert _codes(checks.numbers_in("page"), draft, page=source) != []


@pytest.mark.parametrize("check", [checks.quotes_in("x"), checks.numbers_in("x")])
def test_a_draft_that_is_not_text_is_rejected(check) -> None:
    assert _codes(check, b"\xff 1", x="1") == ["NOT_UTF8"]


def test_a_missing_input_is_refused_before_anything_is_paid(tmp_path: Path) -> None:
    def never(_attempt: zc.Attempt) -> str:
        raise AssertionError("paid")

    with pytest.raises(ValidationError, match="page"):
        zc.run(
            never,
            key="k",
            checks=[checks.numbers_in("page")],
            store=tmp_path / "gate.db",
        )


@pytest.mark.parametrize(
    "draft, source",
    [("500 mg", "0.500 mg"), ("125", "0,125"), ("0.750", "750")],
)
def test_a_leading_zero_is_not_a_group_of_thousands(draft: str, source: str) -> None:
    codes = _codes(checks.numbers_in("page"), draft, page=source)
    assert codes == ["NUMBER_NOT_IN_SOURCE"]


@pytest.mark.parametrize(
    "quote, source, found",
    [
        ("we can", "We cannot.", False),
        ("we can", "We can\u2019t.", False),
        ("profitable", "The unit is unprofitable.", False),
        ("we can", "We cannot, or we can?", True),
        ("the roof", "The roof\u2019s edge", True),
        ("\u6771\u4eac", "\u7279\u6771\u4eac\u7bc7", True),
    ],
)
def test_a_quote_is_whole_words(quote: str, source: str, found: bool) -> None:
    codes = _codes(checks.quotes_in("x"), f'"{quote}"', x=source)
    assert codes == ([] if found else ["QUOTE_NOT_IN_SOURCE"])


def test_field_names_are_read_for_quotes_and_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _answers(monkeypatch, {})
    draft = json.dumps({"https://a.example/x": 1, 'He said "never"': 2})

    assert _codes(checks.links_reachable(), draft) == []
    assert [url for _, url in seen] == ["https://a.example/x"]
    assert _codes(checks.quotes_in("x"), draft, x="nothing") == ["QUOTE_NOT_IN_SOURCE"]


# -- links --------------------------------------------------------------------


def _answers(monkeypatch: pytest.MonkeyPatch, table: dict) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []

    def request(url: str, method: str, _timeout: float):
        seen.append((method, url))
        answer = table.get((method, url), table.get(url, 200))
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (answer, None)

    monkeypatch.setattr(checks, "_request", request)
    return seen


def test_links_are_found_without_their_punctuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _answers(monkeypatch, {})

    assert (
        _codes(
            checks.links_reachable(),
            "See [a](https://a.example/x_(1)), <http://b.example>. Or "
            "HTTPS://c.example/?q=1! and https://a.example/x_(1).",
        )
        == []
    )
    assert [url for _, url in seen] == [
        "https://a.example/x_(1)",
        "http://b.example",
        "HTTPS://c.example/?q=1",
    ]


@pytest.mark.parametrize(
    "answer",
    [404, 403, (301, "ftp://a.example/"), socket.gaierror(socket.EAI_NONAME, "no")],
)
def test_a_broken_link_fails(monkeypatch: pytest.MonkeyPatch, answer) -> None:
    _answers(monkeypatch, {"https://a.example/": answer})

    assert _codes(checks.links_reachable(), "https://a.example/") == [
        "LINK_UNREACHABLE"
    ]


@pytest.mark.parametrize(
    "answer",
    [500, 429, TimeoutError(), socket.gaierror(socket.EAI_AGAIN, "down")],
)
def test_a_link_that_cannot_be_checked_is_not_a_verdict(
    monkeypatch: pytest.MonkeyPatch, answer
) -> None:
    _answers(monkeypatch, {"https://a.example/": answer})

    with pytest.raises(OSError, match="could not check"):
        _codes(checks.links_reachable(), "https://a.example/")


def test_head_refused_is_asked_with_get_and_redirects_are_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _answers(
        monkeypatch,
        {
            ("HEAD", "https://a.example/"): 405,
            ("GET", "https://a.example/"): (302, "/new"),
            "https://a.example/new": 404,
        },
    )

    assert _codes(checks.links_reachable(), "https://a.example/")
    assert seen[-1] == ("HEAD", "https://a.example/new")


def test_too_many_links_are_not_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _answers(monkeypatch, {})

    assert _codes(
        checks.links_reachable(max_links=1), "http://a.example http://b.example"
    ) == ["TOO_MANY_LINKS"]
    assert seen == []


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/", "http://localhost:1/x", "http://[::1]/", "http://10.0.0.1"],
)
def test_a_private_host_is_never_contacted(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    def no_connection(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(socket, "create_connection", no_connection)

    assert _codes(checks.links_reachable(), url) == ["LINK_NOT_PUBLIC"]


@pytest.mark.parametrize("url", ["http://", "http://u:p@a.example/", "http://a:x/"])
def test_an_unusable_link_fails(url: str) -> None:
    assert _codes(checks.links_reachable(), url) == ["LINK_INVALID"]


def test_the_request_itself_on_a_local_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            seen.append((self.path, self.headers["Host"]))
            self.send_response(404 if self.path == "/gone" else 200)
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    monkeypatch.setattr(checks, "public_addresses", lambda *_a: ["127.0.0.1"])
    try:
        codes = _codes(
            checks.links_reachable(),
            f"http://site.example:{port}/a%20b?q=é http://site.example:{port}/gone",
        )
    finally:
        server.shutdown()
        server.server_close()

    assert codes == ["LINK_UNREACHABLE"]
    assert seen[0] == ("/a%20b?q=%C3%A9", f"site.example:{port}")


def test_the_user_agent_is_the_fetcher_one() -> None:
    from zai_core.fetch.http import UA

    assert checks._UA == UA
