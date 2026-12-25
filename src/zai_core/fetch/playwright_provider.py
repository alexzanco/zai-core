"""Synchronous Playwright rendering for JavaScript-heavy source pages."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from zai_core.errors import IoError, ResourceLimitError
from zai_core.fetch.browser_proxy import MAX_RECEIVED_BYTES, BrowserProxy
from zai_core.fetch.deadline import BrowserWatchdog, guarded_browser
from zai_core.fetch.http import FETCH_MAX_BYTES
from zai_core.fetch.quality import JS_REQUIRED_WORD_FLOOR
from zai_core.netguard import NonPublicHostError, public_addresses

_NAVIGATING_MESSAGE = "navigating and changing the content"
_NAVIGATION_RETRIES = 3
_NAVIGATION_SETTLE_MS = 500
_THIN_PAGE_SETTLE_MS = 6_000
_THIN_PAGE_POLL_MS = 500
_BLOCK_OPEN = re.compile(r"<(script|style)", re.I)
_BLOCK_CLOSE = {
    name: re.compile(f"</{name}>", re.I) for name in ("script", "style")
}
# What a whole render or XML fetch may take beyond its navigation timeout: the
# launch, the settle waits and the scroll.
_RENDER_EXTRA_MS = 30_000
_XML_EXTRA_MS = 30_000
XML_MAX_BYTES = 20_000_000
_DOM_SIZE = "document.documentElement ? document.documentElement.outerHTML.length : 0"


@dataclass(frozen=True)
class RenderedPage:
    html: str
    status_code: int
    final_url: str = ""


def _unavailable_error(message: str) -> IoError:
    return IoError(
        "playwright-unavailable",
        f"{message} Run `uv run playwright install chromium`.",
    )


# Chromium's own automation self-identification. Headless Chromium announces
# itself twice: `HeadlessChrome/<version>` in the User-Agent header and
# `navigator.webdriver === true` in the DOM. One government site (F5 TSPD)
# resets the socket on the header alone, and with the header fixed its JS
# challenge reads `webdriver` and serves a 19-word shell for good. The launch
# flag and the User-Agent below answer both. The visitor sees the page; the
# fetch should see what the visitor sees. The version in the User-Agent stays
# the real one; only the "Headless" self-label is dropped. `playwright_stealth`
# adds what headless Chromium lacks in the DOM (plugins, `window.chrome`).
_LAUNCH_ARGS = ("--disable-blink-features=AutomationControlled",)
_HEADLESS_UA_TOKEN = "HeadlessChrome/"
_VISITOR_UA_TOKEN = "Chrome/"
_HIDE_AUTOMATION_ENV = "ZAI_CORE_FETCH_HIDE_AUTOMATION"


def automation_hidden() -> bool:
    """The browser poses as a visitor's unless the operator switched that off."""
    return os.environ.get(_HIDE_AUTOMATION_ENV, "").strip().lower() != "off"


def launch_args() -> tuple[str, ...]:
    return _LAUNCH_ARGS if automation_hidden() else ()


def visitor_user_agent(default_user_agent: str) -> str:
    """The User-Agent a visitor's Chromium of the same version would send."""
    return default_user_agent.replace(_HEADLESS_UA_TOKEN, _VISITOR_UA_TOKEN)


# The browser sees only what it needs to run, never the host's secrets.
_BROWSER_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "TZ",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "DBUS_SESSION_BUS_ADDRESS",
    "FONTCONFIG_PATH",
)
_SANDBOX_ENV = "ZAI_CORE_FETCH_CHROMIUM_SANDBOX"
_SANDBOX_FAILURES = ("sandboxing failed", "no usable sandbox")


def browser_env() -> dict[str, str]:
    return {key: os.environ[key] for key in _BROWSER_ENV_KEYS if key in os.environ}


def sandbox_enabled() -> bool:
    """Chromium's own sandbox is on unless the operator switched it off."""
    return os.environ.get(_SANDBOX_ENV, "").strip().lower() != "off"


def raise_if_sandbox_failed(exc: Exception) -> None:
    """Turn Chromium's sandbox start-up failure into an error that says what to do.

    Not one of the "unavailable" codes callers fall back from: running hostile
    pages without the sandbox, or not rendering at all, is the operator's choice.
    """
    if any(marker in str(exc).lower() for marker in _SANDBOX_FAILURES):
        raise IoError(
            "browser-sandbox-unavailable",
            "Chromium could not start its sandbox on this host. Allow it (see "
            '"Browser sandbox" in the zai-core README), or accept running web '
            f"pages without it by setting {_SANDBOX_ENV}=off.",
        ) from exc


def _launch(playwright, proxy: BrowserProxy):
    try:
        return playwright.chromium.launch(
            headless=True,
            args=[*launch_args(), *proxy.chromium_args],
            chromium_sandbox=sandbox_enabled(),
            env=browser_env(),
        )
    except Exception as exc:
        raise_if_sandbox_failed(exc)
        raise


def refused_note(proxy: BrowserProxy) -> str:
    """Name the non-public hosts the proxy refused, for a failed render."""
    if not proxy.refused:
        return ""
    return f" (refused, not a public host: {', '.join(proxy.refused[:5])})"


def guard_public_hosts(context) -> None:
    """Abort requests to a host that is not public, before they are sent.

    This gives a clear early error, but it is not the boundary: Playwright calls
    it only for the first URL of a redirect chain and not for WebSockets. The
    boundary is `BrowserProxy`, which every connection goes through. Service
    workers are blocked by the caller so their requests cannot skip the route.
    """
    verdicts: dict[tuple[str, int | None], bool] = {}

    def check(route) -> None:
        url = urlsplit(route.request.url)
        if url.scheme in {"data", "blob"}:
            route.continue_()
            return
        key = (url.hostname or "", url.port)
        if key not in verdicts:
            try:
                if url.scheme not in {"http", "https"}:
                    raise NonPublicHostError(f"{url.scheme}: is not fetched")
                public_addresses(*key)
                verdicts[key] = True
            except (NonPublicHostError, OSError, ValueError):
                verdicts[key] = False
        if verdicts[key]:
            route.continue_()
        else:
            route.abort("blockedbyclient")

    context.route("**/*", check)


_BRANDS_URL = "https://brands.invalid/"
_READ_BRANDS = """async () => ({
    ...await navigator.userAgentData.getHighEntropyValues([
        "architecture", "bitness", "fullVersionList", "model", "platformVersion",
        "wow64"]),
})"""


def _visitor_metadata(probe) -> dict:
    """The browser's own client hints without the headless brand.

    They are readable only on a secure origin, so an empty page is served from
    memory; nothing goes over the network.
    """
    probe.route(
        "**/*", lambda route: route.fulfill(content_type="text/html", body="")
    )
    probe.goto(_BRANDS_URL)
    metadata = probe.evaluate(_READ_BRANDS)
    for key in ("brands", "fullVersionList"):
        metadata[key] = [
            entry for entry in metadata[key] if "Headless" not in entry["brand"]
        ]
    return metadata


def _new_visitor_page(browser, stealth_class):
    """Open a page in a context whose header UA matches the visitor's browser.

    The context user agent is fixed at creation, and Chromium only reveals its
    default through a live page, so a throwaway page reads it first.
    """
    if not automation_hidden():
        context = browser.new_context(service_workers="block")
        guard_public_hosts(context)
        return context.new_page()
    probe = browser.new_page()
    try:
        default_ua = probe.evaluate("navigator.userAgent")
        platform = probe.evaluate("navigator.platform")
        metadata = _visitor_metadata(probe)
    finally:
        probe.close()
    user_agent = visitor_user_agent(default_ua)
    context = browser.new_context(user_agent=user_agent, service_workers="block")
    guard_public_hosts(context)
    page = context.new_page()
    # Sets the `sec-ch-ua` request headers and `navigator.userAgentData` alike.
    context.new_cdp_session(page).send(
        "Emulation.setUserAgentOverride",
        {"userAgent": user_agent, "userAgentMetadata": metadata},
    )
    stealth_class(
        # Keep what the browser says about itself where the package would
        # contradict it: its defaults are Windows, two languages and a macOS
        # graphics card.
        navigator_platform_override=platform,
        navigator_languages=False,
        navigator_languages_override=None,
        webgl_vendor=False,
        # Would name "Google Chrome"; the override above keeps the real brand.
        navigator_user_agent_data=False,
    ).apply_stealth_sync(page)
    return page


def _byte_limit(url: str, observed_bytes: int, allowed_bytes: int):
    return ResourceLimitError(
        "fetch-byte-limit-exceeded",
        f"Rendered fetch for {url} exceeded the {allowed_bytes}-byte limit "
        f"({observed_bytes} bytes observed).",
        {"url": url, "observed_bytes": observed_bytes, "allowed_bytes": allowed_bytes},
    )


def limit_bytes(
    page, url: str, proxy: BrowserProxy, watchdog: BrowserWatchdog, max_bytes: int
) -> None:
    """Kill the browser once a document, or all it receives, is too large.

    The proxy counts bytes on the wire; Chromium reports them decompressed,
    while they arrive, so a small compressed body cannot grow past the limit
    before anything looks at it.
    """
    proxy.on_limit = watchdog.trip
    documents: dict[str, int] = {}
    total = 0

    def response(event) -> None:
        if event.get("type") == "Document":
            documents.setdefault(event["requestId"], 0)

    def data(event) -> None:
        nonlocal total
        size = event.get("dataLength", 0)
        total += size
        request = event["requestId"]
        if request in documents:
            documents[request] += size
            if documents[request] > max_bytes:
                watchdog.trip(_byte_limit(url, documents[request], max_bytes))
        if total > MAX_RECEIVED_BYTES:
            watchdog.trip(_byte_limit(url, total, MAX_RECEIVED_BYTES))

    session = page.context.new_cdp_session(page)
    session.on("Network.responseReceived", response)
    session.on("Network.dataReceived", data)
    session.send("Network.enable")


def _check_dom_size(page, error_type, url: str, max_bytes: int) -> None:
    """Refuse a DOM a script has grown, before it is copied out of the browser.

    A character is at least a byte. The page can lie here, so the copied text is
    measured again.
    """
    try:
        size = page.evaluate(_DOM_SIZE)
    except error_type:
        return  # navigating; the copy is measured anyway
    if isinstance(size, int) and size > max_bytes:
        raise _byte_limit(url, size, max_bytes)


def _content_after_navigation(page, error_type, *, timeout_ms: int) -> str:
    """Read the DOM once any in-flight navigation has landed and parsed.

    A page whose whole body is `<meta http-equiv="refresh" content="0;...">`
    fires that navigation the instant `domcontentloaded` returns, and
    `page.content()` loses the race: one small business site failed every inspect
    attempt with "Unable to retrieve content because the page is navigating".

    Waiting for the `load` state alone is not enough — Playwright reports the
    state of the document that was already loading, so the first readable DOM
    is the destination mid-parse (22KB of the eventual 136KB, extracting to
    zero words). `document.readyState` is the honest signal. Chained refreshes
    are bounded, not followed forever.
    """
    for _ in range(_NAVIGATION_RETRIES):
        try:
            return page.content()
        except error_type as exc:
            if _NAVIGATING_MESSAGE not in str(exc):
                raise
            try:
                page.wait_for_function(
                    "document.readyState === 'complete'", timeout=timeout_ms
                )
            except error_type:
                page.wait_for_timeout(_NAVIGATION_SETTLE_MS)
    return page.content()


def _visible_words(html: str) -> int:
    """Count the words outside tags, scripts and styles, in one pass.

    A page controls the input, so this must stay linear: a regular expression
    that backtracks to the end of the page for every unclosed `<script` held a
    render for minutes.
    """
    text: list[str] = []
    kept_from = position = 0
    unclosed: set[str] = set()
    while (start := html.find("<", position)) >= 0:
        end = html.find(">", start + 1)
        if end < 0:
            break
        if end == start + 1:  # "<>" is not a tag
            position = end
            continue
        if block := _BLOCK_OPEN.match(html, start):
            name = block.group(1).lower()
            if name not in unclosed:
                if close := _BLOCK_CLOSE[name].search(html, end + 1):
                    end = close.end() - 1
                else:
                    unclosed.add(name)
        text.append(html[kept_from:start])
        kept_from = position = end + 1
    text.append(html[kept_from:])
    return len(" ".join(text).split())


def _settle_thin_page(
    page, error_type, *, html: str, timeout_ms: int, check=lambda: None
) -> str:
    """Give a thin document a bounded chance to fill or replace itself.

    `load` is the shell's event, not the page's. A government site once answered with an
    F5 TSPD challenge: a 13-word document whose script posts its answer and
    reloads the real page 2-3 seconds after `load` fired. Reading the DOM at
    `load` pins the shell; the meta-refresh guard above cannot help because the
    navigation has not started yet. The same shape covers a client-rendered
    page that hydrates after `load`.

    Only a document below the JS word floor waits, so a page that was read in
    full costs nothing; a shell that never fills is returned as it is and the
    quality classifier still rejects it.
    """
    if _visible_words(html) >= JS_REQUIRED_WORD_FLOOR:
        return html
    waited = 0
    while waited < timeout_ms:
        page.wait_for_timeout(_THIN_PAGE_POLL_MS)
        waited += _THIN_PAGE_POLL_MS
        check()
        html = _content_after_navigation(page, error_type, timeout_ms=timeout_ms)
        if _visible_words(html) >= JS_REQUIRED_WORD_FLOOR:
            break
    return html


def _scroll_to_bottom(page, *, steps: int, pause_ms: int) -> None:
    """Walk the viewport down the page so lazy-mounted sections attach.

    Sections gated behind an `IntersectionObserver` never mount for a renderer
    that only waits for `load`: one studio site's pricing block ("PRICING", €120/€100
    per month) stayed invisible at 550 captured words and appeared at 824 once
    the viewport reached it. Capturing markup the visitor would see requires
    travelling the page, not just opening it.
    """
    for _ in range(steps):
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(pause_ms)
    page.wait_for_timeout(pause_ms * 2)


def render(
    url: str,
    *,
    timeout_ms: int = 30_000,
    max_bytes: int | None = None,
    scroll: bool = False,
    scroll_steps: int = 14,
    scroll_pause_ms: int = 400,
    total_timeout_ms: int | None = None,
) -> RenderedPage:
    """Render `url` in headless Chromium.

    `timeout_ms` limits the navigation. `total_timeout_ms` limits the whole
    render (default: `timeout_ms` plus 30 seconds); at the deadline the browser
    is killed and `ResourceLimitError` `fetch-deadline-exceeded` is raised.
    `max_bytes` limits the document and the rendered DOM (default 50 MiB).
    """
    if max_bytes is None:
        max_bytes = FETCH_MAX_BYTES
    if total_timeout_ms is None:
        total_timeout_ms = timeout_ms + _RENDER_EXTRA_MS
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
        from playwright_stealth import Stealth
    except ModuleNotFoundError as exc:
        raise _unavailable_error(str(exc)) from exc

    with (
        BrowserProxy() as proxy,
        guarded_browser(url, proxy.port, total_timeout_ms / 1000) as watchdog,
    ):
        playwright = None
        browser = None
        page = None
        try:
            playwright = sync_playwright().start()
            browser = _launch(playwright, proxy)
            page = _new_visitor_page(browser, Stealth)
            limit_bytes(page, url, proxy, watchdog, max_bytes)

            def check() -> None:
                _check_dom_size(page, PlaywrightError, url, max_bytes)

            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("load", timeout=min(timeout_ms, 10_000))
            except Exception:
                pass
            check()
            html = _content_after_navigation(
                page, PlaywrightError, timeout_ms=min(timeout_ms, 10_000)
            )
            html = _settle_thin_page(
                page, PlaywrightError, html=html, timeout_ms=_THIN_PAGE_SETTLE_MS,
                check=check,
            )
            if scroll:
                _scroll_to_bottom(page, steps=scroll_steps, pause_ms=scroll_pause_ms)
                check()
                html = _content_after_navigation(
                    page, PlaywrightError, timeout_ms=min(timeout_ms, 10_000)
                )
            observed_bytes = len(html.encode("utf-8"))
            if observed_bytes > max_bytes:
                raise _byte_limit(url, observed_bytes, max_bytes)
            return RenderedPage(
                html=html,
                status_code=response.status if response is not None else 0,
                final_url=page.url,
            )
        except PlaywrightError as exc:
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message:
                raise _unavailable_error(message) from exc
            raise IoError(
                "playwright-render-failed",
                f"Could not render {url}: {exc}{refused_note(proxy)}",
            ) from exc
        finally:
            if page is not None:
                page.close()
            if browser is not None:
                browser.close()
            if playwright is not None:
                playwright.stop()


def _looks_like_xml(body: bytes) -> bool:
    return body.lstrip()[:5].lower() == b"<?xml"


def _settle_document_response(page, response, *, timeout_ms: int):
    """Return the main-frame document response that carries the document.

    The first response to a sitemap URL on an F5 TSPD host is the HTML
    challenge shell, which reloads the real document 2-3 seconds later; the
    body `goto` returned is the shell. The same bounded wait `_settle_thin_page`
    gives a thin DOM is given here to a later main-frame navigation response,
    read from the wire so Chromium's XSLT viewer never touches it.
    """
    if response is None or not 200 <= response.status <= 299:
        return response
    body = response.body()
    if _looks_like_xml(body) or b"<script" not in body.lower():
        return response
    try:
        return page.wait_for_event(
            "response",
            # A redirect hop has no readable body; the document follows it.
            predicate=lambda candidate: (
                candidate.request.is_navigation_request()
                and candidate.frame == page.main_frame
                and candidate is not response
                and not 300 <= candidate.status <= 399
            ),
            timeout=timeout_ms,
        )
    except Exception:
        return response


def fetch_xml(
    url: str,
    *,
    timeout_ms: int = 30_000,
    total_timeout_ms: int | None = None,
    max_bytes: int = XML_MAX_BYTES,
) -> tuple[int, str | None]:
    """Fetch raw XML bytes before Chromium can apply its XSLT viewer.

    `total_timeout_ms` limits the whole call (default: `timeout_ms` plus 30
    seconds). A document over `max_bytes` raises `ResourceLimitError`.
    """
    if total_timeout_ms is None:
        total_timeout_ms = timeout_ms + _XML_EXTRA_MS
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
        from playwright_stealth import Stealth
    except ModuleNotFoundError as exc:
        raise _unavailable_error(str(exc)) from exc

    with (
        BrowserProxy() as proxy,
        guarded_browser(url, proxy.port, total_timeout_ms / 1000) as watchdog,
    ):
        playwright = None
        browser = None
        page = None
        try:
            playwright = sync_playwright().start()
            browser = _launch(playwright, proxy)
            page = _new_visitor_page(browser, Stealth)
            limit_bytes(page, url, proxy, watchdog, max_bytes)
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            response = _settle_document_response(
                page, response, timeout_ms=_THIN_PAGE_SETTLE_MS
            )
            status_code = response.status if response is not None else 0
            # Chromium may transform XML into its XSLT viewer after this point.
            body = response.body() if response is not None else None
            if body and len(body) > max_bytes:
                raise _byte_limit(url, len(body), max_bytes)
            return (
                status_code,
                body.decode("utf-8", errors="replace") if body else None,
            )
        except PlaywrightError as exc:
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message:
                raise _unavailable_error(message) from exc
            raise IoError(
                "playwright-xml-fetch-failed",
                f"Could not fetch raw XML from {url}: {exc}{refused_note(proxy)}",
            ) from exc
        finally:
            if page is not None:
                page.close()
            if browser is not None:
                browser.close()
            if playwright is not None:
                playwright.stop()
