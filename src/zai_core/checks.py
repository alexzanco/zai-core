"""Ready-made checks for `zc.run` and `zc.check`.

Experimental: may change in a minor release.

A check is a function of a `Draft` that returns the reasons it fails, or an
empty list. An exception means the check could not run: the job ends in `error`,
keeps the draft and checks it again on the next run.

The text checks read a JSON object or array value by value, so escaped
characters do not hide anything from them.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from urllib.parse import quote, urljoin, urlsplit

import httpx
from pydantic import BaseModel
from pydantic import ValidationError as PydanticError

from zai_core.light import Draft, Reason
from zai_core.netguard import NonPublicHostError, public_addresses

_MAX_REASONS = 20
CheckFn = Callable[[Draft], list[Reason]]


def _named(name: str, check: CheckFn, inputs_needed: tuple[str, ...] = ()) -> CheckFn:
    check.name = name  # type: ignore[attr-defined]
    # `run` refuses a missing input before anything is paid.
    check.inputs_needed = inputs_needed  # type: ignore[attr-defined]
    return check


def _not_utf8() -> list[Reason]:
    return [Reason("NOT_UTF8", "the draft is not UTF-8 text")]


def _input_text(draft: Draft, name: str) -> str:
    value = draft.inputs[name]
    return value.decode("utf-8") if isinstance(value, bytes) else value


class _Number(str):
    """A JSON number, as it was written."""


def _pieces(text: str, names: bool = True) -> Iterator[str]:
    """The texts to search: the whole draft, or each text of a JSON draft.

    `names=False` leaves out field names that contain a letter.
    """
    try:
        document = json.loads(
            text,
            parse_int=_Number,
            parse_float=_Number,
            # Every pair, so that a repeated key hides nothing.
            object_pairs_hook=lambda pairs: [_Pair(pair) for pair in pairs],
        )
    except ValueError:
        document = None
    # Only objects and arrays. A draft that is one quoted sentence is also valid
    # JSON, and reading it as such would take its quote marks away.
    if not isinstance(document, list):
        yield text
        return
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, _Pair):
            key, item = value
            if names or not re.search("[A-Za-z]", key):
                pending.append(key)
            pending.append(item)
        elif isinstance(value, list):
            pending.extend(reversed(value))
        elif isinstance(value, str):
            yield value


class _Pair(tuple):
    pass


def schema(model: type[BaseModel]) -> CheckFn:
    """The draft is JSON that validates as `model`.

    The bytes are judged as they are: a code fence around the JSON fails.
    """

    def check(draft: Draft) -> list[Reason]:
        try:
            model.model_validate_json(draft.data)
        except PydanticError as exc:
            return [
                Reason(
                    "SCHEMA_INVALID",
                    error["msg"],
                    ".".join(map(str, error["loc"])) or None,
                )
                for error in exc.errors()[:_MAX_REASONS]
            ]
        return []

    return _named(f"schema-{model.__name__}", check)


# -- quotes ---------------------------------------------------------------------

_CLOSERS = {
    '"': '"',
    "“": "”",
    "„": "“”",
    "«": "»",
    "「": "」",
    "『": "』",
    "＂": "＂",
}
_STRAY = "”»」』"
_EDGES = " .,;:!?…"


def _comparable(text: str) -> str:
    """Case, spacing, emphasis and the shape of quote marks do not matter."""
    text = re.sub("[“”„«»＂「」『』]", '"', text.replace("**", ""))
    text = re.sub("[‘’]", "'", text)
    return " ".join(text.casefold().split())


def _quoted(text: str) -> tuple[list[str], bool]:
    """The quoted spans, and whether a quote mark has no partner."""
    spans: list[str] = []
    unpaired = False
    at = 0
    while at < len(text):
        mark = text[at]
        if mark in _CLOSERS:
            ends = [text.find(closer, at + 1) for closer in _CLOSERS[mark]]
            ends = [end for end in ends if end >= 0]
            if ends:
                spans.append(text[at + 1 : min(ends)])
                at = min(ends)
            else:
                unpaired = True
        elif mark in _STRAY:
            unpaired = True
        at += 1
    return spans, unpaired


# Written without spaces between words, so a word's edge cannot be seen.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]"
)


def _splits_word(before: str, after: str) -> bool:
    return (
        before[-1:].isalnum()
        and after[:1].isalnum()
        and not _UNSPACED.match(before[-1])
        and not _UNSPACED.match(after[0])
    )


def _occurs(wanted: str, source: str) -> bool:
    """`wanted` is in `source` as whole words: "we can" is not in "we cannot"."""
    at = source.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        if not (
            _splits_word(source[max(at - 1, 0) : at], wanted)
            or _splits_word(wanted, source[end : end + 1])
            # "can" is not in "can't" either.
            or re.match(r"'t\b", source[end : end + 3])
        ):
            return True
        at = source.find(wanted, at + 1)
    return False


def quotes_in(name: str) -> CheckFn:
    """Every span in double quotes occurs in the input `name`.

    It ignores case and spacing and matches whole words. It does not say who
    said it, and it does not look at single quotes or Markdown block quotes. A
    quote mark without a partner fails, so that nothing goes unchecked.
    """

    def check(draft: Draft) -> list[Reason]:
        source = _comparable(_input_text(draft, name))
        try:
            text = draft.text
        except UnicodeDecodeError:
            return _not_utf8()
        reasons = []
        for piece in _pieces(text):
            spans, unpaired = _quoted(piece)
            if unpaired:
                reasons.append(Reason("QUOTE_UNPAIRED", "a quote mark has no partner"))
            for span in spans:
                wanted = _comparable(span).strip(_EDGES)
                if wanted and not _occurs(wanted, source):
                    shown = " ".join(span.split())[:200]
                    reasons.append(
                        Reason(
                            "QUOTE_NOT_IN_SOURCE",
                            f'"{shown}" is not in input "{name}"',
                        )
                    )
        return reasons[:_MAX_REASONS]

    return _named(f"quotes_in-{name}", check, (name,))


# -- numbers --------------------------------------------------------------------

_NUMBER = re.compile(r"(?:(?<![\w.,])\.)?\d+(?:[.,'’\u00a0\u202f]\d+)*")
_SPACED = re.compile(r"(?<!\d)[1-9]\d{0,2}(?: \d{3})+(?:[.,]\d+)?(?!\d)")
# A group of thousands never starts with 0: `0.500` is a half, not 500.
_POINT = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|\d*(?:\.\d+)|\d+")
_COMMA = re.compile(r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?")
_GROUPED = re.compile(r"[1-9]\d{0,2}(['’\u00a0\u202f ])\d{3}(?:\1\d{3})*(?:[.,]\d+)?")
_EXPONENT = re.compile(r"-?(\d+(?:\.\d+)?[eE][+-]?\d+)")


def _readings(token: str) -> set[Decimal | str]:
    """Every value the token can mean. `1.234` is one thousand or a fraction."""
    values: set[Decimal | str] = set()
    if _POINT.fullmatch(token):
        values.add(Decimal(token.replace(",", "")))
    if _COMMA.fullmatch(token):
        values.add(Decimal(token.replace(".", "").replace(",", ".")))
    grouped = _GROUPED.fullmatch(token)
    if grouped:
        values.add(Decimal(token.replace(grouped[1], "").replace(",", ".")))
    # A version or a date has no value: it must occur as written.
    return values or {token}


def _number_words() -> dict[str, int]:
    """German and English words for 1 to 99, in lower case."""
    table = {
        # The forms of 1 are here for "twenty-one" only.
        1: "ein one",
        2: "zwei two",
        3: "drei three",
        4: "vier four",
        5: "fünf five",
        6: "sechs six",
        7: "sieben seven",
        8: "acht eight",
        9: "neun nine",
        10: "zehn ten",
        11: "elf eleven",
        12: "zwölf twelve",
        13: "dreizehn thirteen",
        14: "vierzehn fourteen",
        15: "fünfzehn fifteen",
        16: "sechzehn sixteen",
        17: "siebzehn seventeen",
        18: "achtzehn eighteen",
        19: "neunzehn nineteen",
        20: "zwanzig twenty",
        30: "dreissig thirty",
        40: "vierzig forty",
        50: "fünfzig fifty",
        60: "sechzig sixty",
        70: "siebzig seventy",
        80: "achtzig eighty",
        90: "neunzig ninety",
    }
    words = {word: value for value, row in table.items() for word in row.split()}
    for tens in range(20, 100, 10):
        for unit in range(1, 10):
            german = f"{table[unit].split()[0]}und{table[tens].split()[0]}"
            words[german] = tens + unit
    return words


_NUMBER_WORDS = _number_words()
# Not "million": like "5 Milliarden" in digits, "fünf Milliarden" gives 5.
_SCALE = re.compile("hundert|hundred|tausend|thousand")
_WORD = re.compile(r"[^\W\d_]+")


def _word_values(text: str, table: Mapping[str, int]) -> Iterator[Decimal]:
    """Numbers up to 99 written in words. A part of a larger one is left out."""
    # casefold turns "dreißig" into "dreissig", the usual Swiss spelling.
    text = text.casefold()
    run: list[int | None] = []
    end = -1

    def number() -> Iterator[Decimal]:
        match run:
            case [int(value)] if value > 1:
                yield Decimal(value)
            case [int(tens), int(unit)] if tens >= 20 and tens % 10 == 0 and unit < 10:
                yield Decimal(tens + unit)

    for found in _WORD.finditer(text):
        word = found[0]
        value = table.get(word)
        scale = _SCALE.match(word) is not None
        if value is not None and value > 99:
            value, scale = None, True
        joins = end >= 0 and re.fullmatch(r"[\s-]+", text[end : found.start()])
        if not joins:
            yield from number()
            run = []
        if value is not None or scale:
            run.append(value)
            end = found.end()
        elif joins and run[-1:] == [None] and word in ("and", "und"):
            end = found.end()
        else:
            yield from number()
            run = []
            end = -1
    yield from number()


def _source_values(text: str, table: Mapping[str, int]) -> set[Decimal | str]:
    values: set[Decimal | str] = set(_word_values(text, table))
    for pattern in (_NUMBER, _SPACED):
        for found in pattern.findall(text):
            values |= _readings(found)
    for found in _EXPONENT.findall(text):
        values.add(Decimal(found))
    return values


def numbers_in(name: str, *, words: Mapping[str, int] | None = None) -> CheckFn:
    """Every number written in digits occurs in the input `name`.

    It shows that the number is there, not that it is the right one. Signs and
    units are not compared. In the input, German and English words for 2 to 99
    count too ("sechs" for 6); number words in the draft are not checked.
    `words` adds words of other languages: `{"trois": 3, "vingt": 20, "mille": 1000}`.
    A word above 99 only marks a larger number, so "trois mille" does not give 3.
    Only a space or hyphen joins two words: "vingt et un" gives 20.
    In a JSON draft, field names that contain letters are not read.
    """

    table = _NUMBER_WORDS | {w.casefold(): n for w, n in (words or {}).items()}

    def check(draft: Draft) -> list[Reason]:
        known = _source_values(_input_text(draft, name), table)
        try:
            text = draft.text
        except UnicodeDecodeError:
            return _not_utf8()
        missing: list[str] = []

        def spaced(found: re.Match[str]) -> str:
            # `1 299` is one number if the source has it, else two.
            return " " if _readings(found[0]) & known else found[0]

        # A field name such as "price_2027" is not a claim.
        for piece in _pieces(text, names=False):
            exponent = _EXPONENT.fullmatch(piece)
            if isinstance(piece, _Number) and exponent:
                if Decimal(exponent[1]) not in known:
                    missing.append(str(piece))
                continue
            for token in _NUMBER.findall(_SPACED.sub(spaced, piece)):
                if not _readings(token) & known:
                    missing.append(token)
        return [
            Reason("NUMBER_NOT_IN_SOURCE", f'{token} is not in input "{name}"')
            for token in list(dict.fromkeys(missing))[:_MAX_REASONS]
        ]

    return _named(f"numbers_in-{name}", check, (name,))


# -- links ----------------------------------------------------------------------

# The same as `zai_core.fetch`, which needs the `fetch` extra: some sites refuse
# a client they do not know.
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)
_LINK = re.compile(r"https?://[^\s<>\"'`\\“”„«»]*", re.IGNORECASE)
_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 10
# The server says "not now", which says nothing about the link.
_LATER = {408, 425, 429}


class _BadLink(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _PublicConnection(http.client.HTTPConnection):
    """Connects only to an address that `netguard` accepted. No proxies."""

    def __init__(self, host: str, port: int, *, tls: bool, timeout: float) -> None:
        self.default_port = 443 if tls else 80
        self._tls = tls
        super().__init__(host, port, timeout=timeout)

    def connect(self) -> None:
        failure: OSError | None = None
        for address in public_addresses(self.host, self.port):
            try:
                self.sock = socket.create_connection((address, self.port), self.timeout)
                break
            except OSError as exc:
                failure = exc
        else:
            raise failure or OSError("no address")
        if self._tls:
            context = httpx.create_ssl_context()
            self.sock = context.wrap_socket(self.sock, server_hostname=self.host)


def _request(url: str, method: str, timeout: float) -> tuple[int, str | None]:
    """One request to a public host: the status and the `Location` header."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        tls = parts.scheme.lower() == "https"
        port = parts.port or (443 if tls else 80)
        if not host:
            raise ValueError("no host")
        if not host.isascii():
            host = host.encode("idna").decode("ascii")
    except ValueError as exc:
        raise _BadLink("LINK_INVALID", f"{url} is not a usable URL") from exc
    if parts.username is not None or parts.password is not None:
        raise _BadLink("LINK_INVALID", f"{url} carries a user name or password")
    safe = "/%:@!$&'()*+,;=-._~?[]"
    path = quote(parts.path or "/", safe=safe)
    if parts.query:
        path += "?" + quote(parts.query, safe=safe)
    headers = {"User-Agent": _UA, "Accept": "*/*", "Connection": "close"}
    if method == "GET":
        headers["Range"] = "bytes=0-0"
    connection = _PublicConnection(host, port, tls=tls, timeout=timeout)
    expired = threading.Event()

    def stop() -> None:
        # `timeout` limits one read; this limits a server that drips.
        expired.set()
        if connection.sock is not None:
            try:
                connection.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        if expired.is_set():
            raise TimeoutError(f"{url} did not answer within {timeout:g} seconds")
        return response.status, response.getheader("Location")
    finally:
        timer.cancel()
        connection.close()


def _probe(url: str, timeout: float) -> None:
    """Raise `_BadLink` for a broken link, anything else if it cannot be told."""
    current = url
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                status, location = _request(current, "HEAD", timeout)
            except (http.client.RemoteDisconnected, ConnectionResetError):
                status, location = 405, None
            if status in (405, 501):
                status, location = _request(current, "GET", timeout)
            if status not in _REDIRECTS or not location:
                break
            current = urljoin(current, location)
            if urlsplit(current).scheme.lower() not in ("http", "https"):
                raise _BadLink("LINK_UNREACHABLE", f"{url} leads to {current}")
        else:
            raise _BadLink("LINK_UNREACHABLE", f"{url} redirects without end")
    except NonPublicHostError as exc:
        raise _BadLink("LINK_NOT_PUBLIC", f"{url}: {exc}") from exc
    except socket.gaierror as exc:
        # Only "no such name" is about the link; a resolver that is down is not.
        if exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None)):
            raise _BadLink("LINK_UNREACHABLE", f"{url}: no such host") from exc
        raise
    # 416: the ranged GET reached an empty document.
    if status >= 500 or status in _LATER:
        raise OSError(f"{url} answered {status}; try again later")
    if status >= 400 and status != 416:
        raise _BadLink("LINK_UNREACHABLE", f"{url} answered {status}")


def _links(text: str) -> Iterator[str]:
    for piece in _pieces(text):
        for url in _LINK.findall(piece):
            while True:
                trimmed = url.rstrip(".,;:!?*_~|")
                for opening, closing in ("()", "[]", "{}"):
                    if trimmed.endswith(closing) and trimmed.count(
                        closing
                    ) > trimmed.count(opening):
                        trimmed = trimmed[:-1]
                if trimmed == url:
                    break
                url = trimmed
            yield url


def links_reachable(*, max_links: int = 20, timeout: float = 10.0) -> CheckFn:
    """Every `http(s)` link in the draft answers with a status below 400.

    Only public hosts are contacted. It does not show that a page supports the
    claim next to it. Whoever wrote the draft chooses the URLs, so this check
    lets the producer make your machine request any public URL.

    A missing host name or a 4xx status fails. A timeout, a refused connection,
    a 5xx status or 429 means the check could not run.
    """

    def check(draft: Draft) -> list[Reason]:
        try:
            urls = list(dict.fromkeys(_links(draft.text)))
        except UnicodeDecodeError:
            return _not_utf8()
        if len(urls) > max_links:
            return [
                Reason(
                    "TOO_MANY_LINKS",
                    f"{len(urls)} links; at most {max_links} are checked",
                )
            ]
        reasons = []
        unchecked: Exception | None = None
        for url in urls:
            try:
                _probe(url, timeout)
            except _BadLink as exc:
                reasons.append(Reason(exc.code, str(exc)))
            except (OSError, http.client.HTTPException) as exc:
                unchecked = OSError(f"could not check {url}: {exc}")
        # A broken link is reason enough; otherwise nothing is known yet.
        if unchecked and not reasons:
            raise unchecked
        return reasons

    return _named("links_reachable", check)


__all__ = ["links_reachable", "numbers_in", "quotes_in", "schema"]
