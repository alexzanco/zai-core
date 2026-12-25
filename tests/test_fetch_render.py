"""Rendering behaviour that does not need a live browser."""

from __future__ import annotations

import pytest

from zai_core.fetch.playwright_provider import (
    _NAVIGATING_MESSAGE,
    _NAVIGATION_RETRIES,
    _content_after_navigation,
)


class FakeError(Exception):
    pass


class FakePage:
    """A page that reports itself mid-navigation for the first N reads."""

    def __init__(self, *, racing_reads: int, html: str = "<html>done</html>") -> None:
        self._racing_reads = racing_reads
        self._html = html
        self.waits = 0

    def content(self) -> str:
        if self._racing_reads > 0:
            self._racing_reads -= 1
            raise FakeError(
                "Page.content: Unable to retrieve content because "
                f"the page is {_NAVIGATING_MESSAGE}."
            )
        return self._html

    def wait_for_function(self, _expression: str, *, timeout: int) -> None:
        self.waits += 1

    def wait_for_timeout(self, _ms: int) -> None:
        self.waits += 1


def test_meta_refresh_navigation_is_waited_out() -> None:
    page = FakePage(racing_reads=1)
    assert (
        _content_after_navigation(page, FakeError, timeout_ms=1_000)
        == "<html>done</html>"
    )
    assert page.waits == 1


def test_unrelated_render_errors_are_not_retried() -> None:
    class Exploding(FakePage):
        def content(self) -> str:
            raise FakeError("Target page, context or browser has been closed")

    with pytest.raises(FakeError, match="has been closed"):
        _content_after_navigation(
            Exploding(racing_reads=0), FakeError, timeout_ms=1_000
        )


def test_endless_navigation_gives_up_instead_of_looping() -> None:
    page = FakePage(racing_reads=99)
    with pytest.raises(FakeError, match=_NAVIGATING_MESSAGE):
        _content_after_navigation(page, FakeError, timeout_ms=1_000)
    assert page.waits == _NAVIGATION_RETRIES


def test_visitor_user_agent_drops_only_the_headless_label() -> None:
    from zai_core.fetch.playwright_provider import visitor_user_agent

    headless = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "HeadlessChrome/149.0.7827.55 Safari/537.36"
    )
    visitor = visitor_user_agent(headless)
    assert "Headless" not in visitor
    assert "Chrome/149.0.7827.55" in visitor
    assert visitor_user_agent(visitor) == visitor


def test_visitor_page_is_launched_without_automation_self_identification() -> None:
    from zai_core.fetch.playwright_provider import _LAUNCH_ARGS, _new_visitor_page

    class FakeProbe:
        closed = False

        def evaluate(self, expr: str):
            if "userAgentData" in expr:
                brands = [{"brand": "HeadlessChrome"}, {"brand": "Chromium"}]
                return {"brands": brands, "fullVersionList": brands}
            return "Mozilla/5.0 HeadlessChrome/1.0"

        def route(self, _pattern: str, _handler) -> None:
            pass

        def goto(self, _url: str) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class FakeContext:
        def __init__(self, user_agent: str, service_workers: str) -> None:
            self.user_agent = user_agent
            self.service_workers = service_workers
            self.page = object()
            self.routes: list[str] = []
            self.sent: list[tuple[str, dict]] = []

        def route(self, pattern: str, _handler) -> None:
            self.routes.append(pattern)

        def new_cdp_session(self, _page):
            return self

        def send(self, method: str, params: dict) -> None:
            self.sent.append((method, params))

        def new_page(self):
            return self.page

    class FakeBrowser:
        def __init__(self) -> None:
            self.probe = FakeProbe()
            self.contexts: list[FakeContext] = []

        def new_page(self):
            return self.probe

        def new_context(self, *, user_agent: str, service_workers: str):
            self.contexts.append(FakeContext(user_agent, service_workers))
            return self.contexts[-1]

    class FakeStealth:
        applied: list = []

        def __init__(self, **_settings) -> None:
            pass

        def apply_stealth_sync(self, page) -> None:
            self.applied.append(page)

    browser = FakeBrowser()
    page = _new_visitor_page(browser, FakeStealth)
    assert browser.probe.closed
    assert browser.contexts[0].user_agent == "Mozilla/5.0 Chrome/1.0"
    assert page is browser.contexts[0].page
    [(_method, override)] = browser.contexts[0].sent
    assert override["userAgent"] == "Mozilla/5.0 Chrome/1.0"
    assert override["userAgentMetadata"]["brands"] == [{"brand": "Chromium"}]
    # Every request is checked, and service workers cannot skip the route.
    assert browser.contexts[0].routes == ["**/*"]
    assert browser.contexts[0].service_workers == "block"
    assert FakeStealth.applied == [page]
    assert "--disable-blink-features=AutomationControlled" in _LAUNCH_ARGS


SHELL = "<html><body><script>challenge()</script>Enable JavaScript.</body></html>"
FULL = "<html><body>" + " ".join(["word"] * 60) + "</body></html>"


class FillingPage(FakePage):
    """A shell that becomes the real page after N polls."""

    def __init__(self, *, polls_until_full: int) -> None:
        super().__init__(racing_reads=0, html=SHELL)
        self._polls_until_full = polls_until_full

    def wait_for_timeout(self, _ms: int) -> None:
        self.waits += 1
        self._polls_until_full -= 1
        if self._polls_until_full <= 0:
            self._html = FULL


def test_thin_shell_is_polled_until_it_fills() -> None:
    from zai_core.fetch.playwright_provider import _settle_thin_page

    page = FillingPage(polls_until_full=3)
    html = _settle_thin_page(page, FakeError, html=SHELL, timeout_ms=6_000)
    assert html == FULL
    assert page.waits == 3


def test_thin_shell_that_never_fills_is_returned_after_the_budget() -> None:
    from zai_core.fetch.playwright_provider import _THIN_PAGE_POLL_MS, _settle_thin_page

    page = FillingPage(polls_until_full=999)
    html = _settle_thin_page(page, FakeError, html=SHELL, timeout_ms=2_000)
    assert html == SHELL
    assert page.waits == 2_000 // _THIN_PAGE_POLL_MS


def test_full_page_never_waits() -> None:
    from zai_core.fetch.playwright_provider import _settle_thin_page

    page = FillingPage(polls_until_full=1)
    assert _settle_thin_page(page, FakeError, html=FULL, timeout_ms=6_000) == FULL
    assert page.waits == 0


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def body(self) -> bytes:
        return self._body


class WaitingPage:
    def __init__(self, later) -> None:
        self.later = later
        self.waited = False
        self.main_frame = object()

    def wait_for_event(self, _name: str, *, predicate, timeout: int):
        self.waited = True
        if self.later is None:
            raise FakeError("Timeout")
        return self.later


def test_challenge_shell_yields_to_the_document_it_reloads() -> None:
    from zai_core.fetch.playwright_provider import _settle_document_response

    shell = FakeResponse(200, b"<!DOCTYPE html><html><script>x</script></html>")
    sitemap = FakeResponse(200, b'<?xml version="1.0"?><urlset/>')
    page = WaitingPage(sitemap)
    assert _settle_document_response(page, shell, timeout_ms=100) is sitemap


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(200, b'<?xml version="1.0"?><urlset/>'),
        FakeResponse(410, b"<!DOCTYPE html><html><script>x</script></html>"),
        FakeResponse(200, b"<html><body>Not a sitemap</body></html>"),
    ],
)
def test_documents_that_cannot_reload_are_not_waited_on(response) -> None:
    from zai_core.fetch.playwright_provider import _settle_document_response

    page = WaitingPage(None)
    assert _settle_document_response(page, response, timeout_ms=100) is response
    assert not page.waited


def test_shell_that_never_reloads_is_returned_after_the_budget() -> None:
    from zai_core.fetch.playwright_provider import _settle_document_response

    shell = FakeResponse(200, b"<html><script>x</script></html>")
    page = WaitingPage(None)
    assert _settle_document_response(page, shell, timeout_ms=100) is shell
    assert page.waited
