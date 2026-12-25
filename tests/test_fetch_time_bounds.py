"""One hostile server or page cannot hold a fetch past its deadline."""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from zai_core.errors import ResourceLimitError
from zai_core.fetch import browser_proxy, playwright_provider, public_transport
from zai_core.fetch.http import http_get
from zai_core.fetch.probe import ProbeUnanswered, probe_url
from zai_core.site import transport

# The promise: a deadline is never overrun by more than this.
SLACK_S = 2.0
# How long a test waits before it calls a fetch hung.
HUNG_AFTER_S = 25.0


@pytest.fixture(autouse=True)
def loopback_is_public(monkeypatch) -> None:
    """Let the fetch reach the local test server, and only there."""
    for module in (public_transport, browser_proxy, playwright_provider):
        monkeypatch.setattr(
            module, "public_addresses", lambda _host, _port=None: ["127.0.0.1"]
        )


@contextmanager
def _serve(route: Callable[[BaseHTTPRequestHandler], None]) -> Iterator[str]:
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.stop = stop
            try:
                route(self)
            except OSError:
                pass

        do_HEAD = do_GET

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.handle_error = lambda *_args: None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def _drip_body(handler) -> None:
    """A close-delimited body: a shut socket looks like its proper end."""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html")
    handler.end_headers()
    while not handler.stop.wait(0.5):
        handler.wfile.write(b"x")
        handler.wfile.flush()


def _drip_headers(handler) -> None:
    handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
    while not handler.stop.wait(0.5):
        handler.wfile.write(b"x-a: b\r\n")
        handler.wfile.flush()


def _drip_redirects(handler) -> None:
    handler.stop.wait(0.5)
    handler.send_response(302)
    handler.send_header("Location", f"/{time.monotonic()}")
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _outcome(call: Callable[[], object]) -> tuple[object, float]:
    """Run `call` on a thread so that a hang fails the test instead of the run."""
    result: list[object] = []

    def run() -> None:
        try:
            result.append(call())
        except BaseException as exc:  # noqa: BLE001
            result.append(exc)

    started = time.monotonic()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(HUNG_AFTER_S)
    assert result, f"still running after {HUNG_AFTER_S:.0f} s"
    return result[0], time.monotonic() - started


def _with_deadline(function: Callable, seconds: float, **options) -> Callable:
    # Without the parameter the call runs as before, and the test shows the hang.
    if "total_timeout" in inspect.signature(function).parameters:
        options["total_timeout"] = seconds
    return lambda url: function(url, **options)


@pytest.mark.parametrize("route", [_drip_body, _drip_headers, _drip_redirects])
def test_http_get_ends_at_its_deadline(route) -> None:
    with _serve(route) as base:
        result, elapsed = _outcome(
            lambda: _with_deadline(http_get, 2, timeout=2)(base + "/")
        )

    assert isinstance(result, ResourceLimitError), result
    assert result.code == "fetch-deadline-exceeded"
    assert elapsed < 2 + SLACK_S


@pytest.mark.parametrize("route", [_drip_headers, _drip_redirects])
def test_probe_url_ends_at_its_deadline(route) -> None:
    with _serve(route) as base:
        result, elapsed = _outcome(
            lambda: _with_deadline(probe_url, 2, timeout=2)(base + "/")
        )

    assert isinstance(result, ProbeUnanswered), result
    assert result.connected
    assert elapsed < 2 + SLACK_S


@pytest.mark.parametrize("route", [_drip_body, _drip_headers])
def test_site_fetch_text_ends_at_its_deadline(route) -> None:
    with _serve(route) as base:
        result, elapsed = _outcome(
            lambda: _with_deadline(transport.default_fetch_text, 2, timeout=2)(
                base + "/"
            )
        )

    assert result == transport.FetchedText(0, None, False)
    assert elapsed < 2 + SLACK_S


def test_resolve_base_url_ends_at_its_deadline() -> None:
    with _serve(_drip_headers) as base:
        result, elapsed = _outcome(
            lambda: _with_deadline(transport.default_resolve_base_url, 2)(base)
        )

    assert result == (base, None)
    assert elapsed < 2 + SLACK_S


def test_slow_name_resolution_counts_towards_the_deadline(monkeypatch) -> None:
    def resolve(_host, _port=None):
        time.sleep(20)
        return ["127.0.0.1"]

    monkeypatch.setattr(public_transport, "public_addresses", resolve)
    result, elapsed = _outcome(
        lambda: _with_deadline(http_get, 1)("http://slow.example.test/")
    )

    assert isinstance(result, ResourceLimitError), result
    assert elapsed < 1 + SLACK_S


def _children_of(root: int) -> dict[int, str]:
    """Every descendant process of `root`, with its command line."""
    parents: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text()
            except OSError:
                continue
            parents[int(entry.name)] = int(stat.rpartition(")")[2].split()[1])
    found: dict[int, str] = {}
    frontier = {root}
    while frontier:
        frontier = {pid for pid, parent in parents.items() if parent in frontier}
        for pid in frontier:
            try:
                found[pid] = Path(f"/proc/{pid}/cmdline").read_text(errors="replace")
            except OSError:
                pass
    return found


def _chromium_left() -> list[str]:
    deadline = time.monotonic() + 5
    while True:
        left = [c for c in _children_of(os.getpid()).values() if "chrom" in c.lower()]
        if not left or time.monotonic() > deadline:
            return left
        time.sleep(0.1)


BUSY_PAGES = {
    "after-load": b"<html><body>" + b"word " * 400 + b"<script>onload=()=>"
    b"setTimeout(()=>{while(true){}},0)</script></body></html>",
    "while-parsing": b"<html><body><p>word</p><script>while(true){}</script>",
}


def _page(body: bytes, content_type: str = "text/html"):
    def route(handler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    return route


# A render runs in a child interpreter: a hang there cannot wedge the test run.
_RENDER = """
import inspect, sys, time
from zai_core.fetch import browser_proxy, playwright_provider
for module in (browser_proxy, playwright_provider):
    module.public_addresses = lambda host, port=None: ["127.0.0.1"]
function = getattr(playwright_provider, sys.argv[1])
# The navigation timeout is far off, so only the total deadline can end the call.
options = {"timeout_ms": 60_000}
if "total_timeout_ms" in inspect.signature(function).parameters:
    options["total_timeout_ms"] = 5000
started = time.monotonic()
try:
    function(sys.argv[2], **options)
    print("returned")
except Exception as exc:
    print(getattr(exc, "code", type(exc).__name__))
print(time.monotonic() - started, flush=True)
sys.stdin.read()
"""


@pytest.mark.parametrize(
    ("function", "page"),
    [("render", "after-load"), ("render", "while-parsing"), ("fetch_xml", "xml")],
)
def test_a_busy_page_ends_at_the_deadline_and_leaves_no_browser(
    function: str, page: str
) -> None:
    body = BUSY_PAGES.get(page, b"<?xml version='1.0'?><u/>")
    route = _page(body)
    if page == "xml":

        def route(handler) -> None:  # the document never finishes
            _drip_body(handler)

    with _serve(route) as base:
        child = subprocess.Popen(
            [sys.executable, "-c", _RENDER, function, base + "/"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        watchdog = threading.Timer(HUNG_AFTER_S, os.killpg, (child.pid, 9))
        watchdog.start()
        try:
            code = child.stdout.readline().strip()
            elapsed = float(child.stdout.readline() or "inf")
            left = [c for c in _children_of(child.pid).values() if "chrom" in c]
        finally:
            watchdog.cancel()
            child.stdin.close()
            child.wait(10)

    assert code, f"still running after {HUNG_AFTER_S:.0f} s"
    if code == "playwright-unavailable":
        pytest.skip("Chromium is not installed")
    assert code == "fetch-deadline-exceeded"
    assert elapsed < 5 + SLACK_S
    assert left == []


def test_counting_visible_words_is_linear() -> None:
    hostile = "<p>x</p><!--" + "<script> " * 120_000 + "-->"
    child = (
        "import sys\n"
        "from zai_core.fetch.playwright_provider import _visible_words\n"
        "_visible_words(sys.stdin.read())\n"
    )
    subprocess.run(
        [sys.executable, "-c", child], input=hostile, text=True, timeout=10, check=True
    )


@pytest.mark.parametrize(
    ("html", "words"),
    [
        ("<html><body><p>one two</p></body></html>", 2),
        ("a<script>b c d</script>e <STYLE x>f</STYLE> g", 3),
        ("a <script> b c", 3),
        ("a < b and c <> d", 2),
        ("a <<i>b</i>> c", 4),
    ],
)
def test_visible_words_counts_text_outside_markup(html: str, words: int) -> None:
    assert playwright_provider._visible_words(html) == words
