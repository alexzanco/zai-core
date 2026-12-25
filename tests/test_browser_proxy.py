"""The browser's only way out: `BrowserProxy`, alone and with a real Chromium.

127.0.0.2 stands in for a public site (the check is told to accept that one
address); 127.0.0.1 is the private host and stays refused by the real rules.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import zai_core.netguard as netguard
from zai_core.errors import IoError
from zai_core.fetch import HeadedFetch, headed, playwright_provider
from zai_core.fetch.browser_proxy import BrowserProxy

PUBLIC = "127.0.0.2"
PRIVATE = "127.0.0.1"
SECRET = "private-page-7731"
FILLER = "word " * 100


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.server.seen.append((self.path, dict(self.headers)))
        self.server.answer(self)

    do_POST = do_GET

    def reply(self, body: str = "", status: int = 200, **headers: str) -> None:
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: object) -> None:
        pass


@contextmanager
def _site(host: str, answer: Callable[[_Handler], None]) -> Iterator:
    server = ThreadingHTTPServer((host, 0), _Handler)
    server.daemon_threads = True
    server.answer, server.seen = answer, []
    server.handle_error = lambda *_args: None
    server.url = f"http://{host}:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def _public_stand_in(monkeypatch) -> None:
    real = netguard.is_public_address
    monkeypatch.setattr(
        netguard, "is_public_address", lambda a: str(a) == PUBLIC or real(a)
    )


# --- the proxy alone ----------------------------------------------------------


def test_forwards_a_request_and_ends_the_connection_after_it() -> None:
    with _site(PUBLIC, lambda h: h.reply("hello")) as site, BrowserProxy() as proxy:
        client = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
        client.request(
            "GET", f"{site.url}/a?b=c", headers={"Proxy-Connection": "keep-alive"}
        )
        response = client.getresponse()
        assert (response.status, response.read()) == (200, b"hello")
        # The browser may not reuse it for a request to another host.
        assert response.getheader("Connection") == "close"
    path, headers = site.seen[0]
    assert path == "/a?b=c"
    assert headers["Connection"] == "keep-alive"
    assert "Proxy-Connection" not in headers


def test_forwards_a_request_body() -> None:
    def echo(handler: _Handler) -> None:
        size = int(handler.headers["Content-Length"])
        handler.reply(str(len(handler.rfile.read(size))))

    with _site(PUBLIC, echo) as site, BrowserProxy() as proxy:
        client = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
        client.request("POST", f"{site.url}/", body=b"x" * 300_000)
        assert client.getresponse().read() == b"300000"


def test_tunnels_to_a_public_host() -> None:
    with _site(PUBLIC, lambda h: h.reply("inside")) as site, BrowserProxy() as proxy:
        client = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
        client.set_tunnel(PUBLIC, site.server_address[1])
        client.request("GET", "/")
        assert client.getresponse().read() == b"inside"


@pytest.mark.parametrize("host", [PRIVATE, "localhost", "0x7f000001", "[::1]"])
def test_private_hosts_are_refused_both_ways(host: str) -> None:
    with _site(PRIVATE, lambda h: h.reply(SECRET)) as site, BrowserProxy() as proxy:
        port = site.server_address[1]
        for request in (
            f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n",
            f"GET http://{host}:{port}/ HTTP/1.1\r\n\r\n",
        ):
            with socket.create_connection(("127.0.0.1", proxy.port), 5) as client:
                client.sendall(request.encode())
                answer = client.recv(4096)
            assert not answer or answer.startswith(b"HTTP/1.1 403")
        assert site.seen == []
        assert len(proxy.refused) == 1


def test_connects_to_the_address_that_was_checked(monkeypatch) -> None:
    """A second DNS answer cannot swap the address."""
    real = socket.getaddrinfo
    answers = iter([PUBLIC, PRIVATE])

    def resolve(host, *args, **kwargs):
        if host == "rebind.example":
            host = next(answers)
        return real(host, *args, **kwargs)

    with _site(PUBLIC, lambda h: h.reply("public")) as site, BrowserProxy() as proxy:
        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        upstream = proxy._connect("rebind.example", site.server_address[1])
        with upstream:
            assert upstream.getpeername()[0] == PUBLIC


def test_closing_ends_open_tunnels() -> None:
    with socket.create_server((PUBLIC, 0)) as silent:
        with BrowserProxy() as proxy:
            client = socket.create_connection(("127.0.0.1", proxy.port), 5)
            client.sendall(
                f"CONNECT {PUBLIC}:{silent.getsockname()[1]} HTTP/1.1\r\n\r\n".encode()
            )
            assert client.recv(4096).startswith(b"HTTP/1.1 200")
        with client:
            assert client.recv(1) == b""


# --- launch options -----------------------------------------------------------


class _FakeChromium:
    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.options = error, {}
        self.chromium = self

    def launch(self, **options):
        self.options = options
        if self.error is not None:
            raise self.error


def test_launch_is_sandboxed_proxied_and_sees_no_secrets(monkeypatch) -> None:
    monkeypatch.delenv("ZAI_CORE_FETCH_CHROMIUM_SANDBOX", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    fake = _FakeChromium()
    with BrowserProxy() as proxy:
        playwright_provider._launch(fake, proxy)
        assert f"--proxy-server=http://127.0.0.1:{proxy.port}" in fake.options["args"]
    assert "--proxy-bypass-list=<-loopback>" in fake.options["args"]
    assert fake.options["chromium_sandbox"] is True
    assert "ANTHROPIC_API_KEY" not in fake.options["env"]
    assert "PATH" in fake.options["env"]


@pytest.mark.parametrize(("value", "enabled"), [("off", False), ("0", True)])
def test_only_off_disables_the_browser_sandbox(monkeypatch, value, enabled) -> None:
    monkeypatch.setenv("ZAI_CORE_FETCH_CHROMIUM_SANDBOX", value)
    assert playwright_provider.sandbox_enabled() is enabled


def test_a_host_without_the_sandbox_gets_a_clear_error() -> None:
    fake = _FakeChromium(RuntimeError("Chromium sandboxing failed!"))
    with BrowserProxy() as proxy, pytest.raises(IoError) as raised:
        playwright_provider._launch(fake, proxy)
    assert raised.value.code == "browser-sandbox-unavailable"
    assert "ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off" in raised.value.message


# --- a real Chromium ----------------------------------------------------------


@pytest.fixture
def chromium(monkeypatch) -> None:
    """Skip without a browser; run unsandboxed only where the host has no sandbox."""
    try:
        playwright_provider.render("about:blank")
    except IoError as exc:
        if exc.code == "playwright-unavailable":
            pytest.skip("Playwright's Chromium is not installed")
        if exc.code != "browser-sandbox-unavailable":
            raise
        monkeypatch.setenv("ZAI_CORE_FETCH_CHROMIUM_SANDBOX", "off")


@pytest.mark.parametrize("fetch", ["render", "fetch_xml"])
def test_a_redirect_into_a_private_host_is_not_followed(chromium, fetch) -> None:
    with _site(PRIVATE, lambda h: h.reply(SECRET)) as private:
        redirect = lambda h: h.reply(status=302, Location=private.url)  # noqa: E731
        with _site(PUBLIC, redirect) as site:
            with pytest.raises(IoError, match=f"not a public host: {PRIVATE}"):
                getattr(playwright_provider, fetch)(site.url)
        assert private.seen == []


def test_subresources_and_sockets_cannot_reach_a_private_host(chromium) -> None:
    with _site(PRIVATE, lambda h: h.reply(SECRET)) as private:
        ws_url = private.url.replace("http", "ws")

        def answer(handler: _Handler) -> None:
            if handler.path == "/":
                handler.reply(
                    f"<p>{FILLER}</p><img src=/img><iframe src=/frame></iframe><script>"
                    f"fetch('/hop').catch(() => 0); new WebSocket('{ws_url}');</script>"
                )
            else:
                handler.reply(status=302, Location=private.url + handler.path)

        with _site(PUBLIC, answer) as site:
            page = playwright_provider.render(site.url, scroll=True, scroll_steps=2)
            assert page.status_code == 200
            assert {"/img", "/frame", "/hop"} <= {path for path, _ in site.seen}
        assert private.seen == []


def test_webrtc_does_not_go_around_the_proxy(chromium) -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
        socket.create_server((PRIVATE, 0)) as tcp,
    ):
        udp.bind((PRIVATE, 0))
        page = (
            f"<p>{FILLER}</p><script>var c = new RTCPeerConnection({{iceServers: ["
            f"{{urls: 'stun:{PRIVATE}:{udp.getsockname()[1]}'}}, "
            f"{{urls: 'turn:{PRIVATE}:{tcp.getsockname()[1]}?transport=tcp',"
            " username: 'u', credential: 'p'}]});c.createDataChannel('x');"
            "c.createOffer().then(o => c.setLocalDescription(o));</script>"
        )
        with _site(PUBLIC, lambda h: h.reply(page)) as site:
            playwright_provider.render(site.url, scroll=True, scroll_steps=3)
        for sock, read in ((udp, lambda: udp.recv(1)), (tcp, tcp.accept)):
            sock.settimeout(0.2)
            with pytest.raises(TimeoutError):
                read()


def test_a_public_websocket_still_works(chromium) -> None:
    def answer(handler: _Handler) -> None:
        key = handler.headers.get("Sec-WebSocket-Key")
        if key is None:
            handler.reply(
                f"<p>{FILLER}</p><b id=b></b><script>"
                "new WebSocket(location.href.replace('http', 'ws')).onmessage ="
                " e => b.textContent = e.data</script>"
            )
            return
        digest = hashlib.sha1(
            f"{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".encode()
        ).digest()
        handler.send_response(101)
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
        handler.end_headers()
        handler.wfile.write(b"\x81\x09ws-answer")
        handler.wfile.flush()
        time.sleep(2)

    with _site(PUBLIC, answer) as site:
        page = playwright_provider.render(site.url, scroll=True, scroll_steps=2)
    assert "ws-answer" in page.html


# --- what a page sees of the browser ------------------------------------------

REPORT = (
    f"<p>{FILLER}</p><pre></pre><script>var n = navigator;"
    "document.querySelector('pre').textContent = JSON.stringify({"
    "webdriver: n.webdriver, ua: n.userAgent, platform: n.platform,"
    "languages: n.languages, plugins: n.plugins.length,"
    "chrome: typeof window.chrome, data: n.userAgentData.platform,"
    "brands: n.userAgentData.brands.map(b => b.brand)})</script>"
)


def _what_the_page_sees() -> tuple[dict, dict]:
    with _site(PUBLIC, lambda h: h.reply(REPORT)) as site:
        html = playwright_provider.render(site.url).html
        headers = {name.lower(): value for name, value in site.seen[0][1].items()}
    return json.loads(html.split("<pre>")[1].split("</pre>")[0]), headers


def test_automation_is_hidden_by_default(chromium, monkeypatch) -> None:
    monkeypatch.delenv("ZAI_CORE_FETCH_HIDE_AUTOMATION", raising=False)
    seen, headers = _what_the_page_sees()
    assert not seen["webdriver"]
    assert "Headless" not in seen["ua"] + headers["user-agent"]


def test_hiding_automation_can_be_switched_off(chromium, monkeypatch) -> None:
    monkeypatch.setenv("ZAI_CORE_FETCH_HIDE_AUTOMATION", "off")
    seen, headers = _what_the_page_sees()
    assert seen["webdriver"] is True
    assert (
        "HeadlessChrome/" in seen["ua"] and "HeadlessChrome/" in headers["user-agent"]
    )


def test_stealth_is_applied_and_agrees_with_the_real_browser(
    chromium, monkeypatch
) -> None:
    monkeypatch.delenv("ZAI_CORE_FETCH_HIDE_AUTOMATION", raising=False)
    seen, headers = _what_the_page_sees()
    monkeypatch.setenv("ZAI_CORE_FETCH_HIDE_AUTOMATION", "off")
    real, _ = _what_the_page_sees()
    assert seen["plugins"] > 0 and seen["chrome"] == "object"
    assert seen["platform"] == real["platform"]
    assert seen["languages"] == real["languages"]
    assert seen["data"] == headers["sec-ch-ua-platform"].strip('"') == real["data"]
    assert seen["data"] in seen["ua"]
    # The brands are the browser's own without the headless one, and the
    # `sec-ch-ua` header agrees with JavaScript.
    assert seen["brands"] == [b for b in real["brands"] if "Headless" not in b]
    assert "Chromium" in seen["brands"]
    assert "Headless" not in headers["sec-ch-ua"]
    assert all(f'"{brand}"' in headers["sec-ch-ua"] for brand in seen["brands"])


def test_raw_xml_is_returned_unchanged(chromium) -> None:
    xml = '<?xml version="1.0"?><urlset><url><loc>x</loc></url></urlset>'

    def answer(handler: _Handler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/xml")
        handler.send_header("Content-Length", str(len(xml)))
        handler.end_headers()
        handler.wfile.write(xml.encode())

    with _site(PUBLIC, answer) as site:
        assert playwright_provider.fetch_xml(site.url) == (200, xml)


# --- headed Chrome ------------------------------------------------------------

OTHER = "127.0.0.3"


@pytest.fixture
def headed_chrome(chromium, monkeypatch, tmp_path):
    """Real Chrome on a private display, with a throwaway profile."""
    if not (shutil.which("Xvfb") and shutil.which("google-chrome")):
        pytest.skip("headed rendering needs Xvfb and Google Chrome")
    monkeypatch.delenv("DISPLAY", raising=False)
    real = netguard.is_public_address
    monkeypatch.setattr(
        netguard, "is_public_address", lambda a: str(a) == OTHER or real(a)
    )
    monkeypatch.setattr(headed, "_CHALLENGE_SECONDS", 2.0)
    return HeadedFetch(frozenset({PUBLIC}), profile_dir=tmp_path / "profile")


@pytest.mark.parametrize(
    "leave",
    [
        lambda url: (302, "", {"Location": url}),
        lambda url: (200, f"<p>{FILLER}</p><script>location = '{url}'</script>", {}),
    ],
    ids=["redirect", "script"],
)
def test_headed_chrome_does_not_leave_the_allowed_hosts(headed_chrome, leave) -> None:
    with _site(OTHER, lambda h: h.reply(SECRET, Set_Cookie="kept=1")) as other:
        status, body, headers = leave(other.url + "/landing")

        def answer(handler: _Handler) -> None:
            if handler.path == "/hop":
                handler.reply(status=302, Location=other.url + "/landing")
            elif handler.path == "/two":
                handler.reply(status=302, Location="/hop")
            else:
                handler.reply(body, status, **headers)

        with _site(PUBLIC, answer) as site:
            for path in ("/", "/two"):
                with pytest.raises(IoError) as raised:
                    headed.render_headed(site.url + path, headed_chrome)
                assert raised.value.code == "headed-redirect-not-allowed"
        assert [path for path, _ in other.seen] == []


def test_headed_chrome_opens_no_popups(headed_chrome) -> None:
    with _site(OTHER, lambda h: h.reply(SECRET)) as other:

        def answer(handler: _Handler) -> None:
            if handler.path == "/hop":
                handler.reply(status=302, Location=other.url)
            else:
                handler.reply(f"<p>{FILLER}</p><script>window.open('/hop')</script>")

        with _site(PUBLIC, answer) as site:
            headed.render_headed(site.url, headed_chrome, scroll=True)
        assert other.seen == []


def test_headed_chrome_follows_redirects_within_the_allowed_hosts(
    headed_chrome,
) -> None:
    def answer(handler: _Handler) -> None:
        if handler.path == "/":
            handler.reply(status=302, Location="/there")
        else:
            handler.reply(f"<p>{FILLER}</p>")

    with _site(PUBLIC, answer) as site:
        page = headed.render_headed(site.url, headed_chrome)
    assert page.final_url == site.url + "/there"


def test_headed_subresources_and_sockets_cannot_reach_a_private_host(
    headed_chrome,
) -> None:
    with _site(PRIVATE, lambda h: h.reply(SECRET)) as private:
        ws_url = private.url.replace("http", "ws")

        def answer(handler: _Handler) -> None:
            if handler.path == "/":
                handler.reply(
                    f"<p>{FILLER}</p><img src=/img><iframe src=/frame></iframe><script>"
                    f"fetch('/hop').catch(() => 0); new WebSocket('{ws_url}');</script>"
                )
            else:
                handler.reply(status=302, Location=private.url + handler.path)

        with _site(PUBLIC, answer) as site:
            headed.render_headed(site.url, headed_chrome, scroll=True)
            assert {"/img", "/frame", "/hop"} <= {path for path, _ in site.seen}
        assert private.seen == []


@pytest.fixture
def local_names(monkeypatch) -> None:
    """Resolve the example names to the local stand-in; the proxy does the lookup."""
    real = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        if str(host).endswith("example.org"):
            host = PUBLIC
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.mark.parametrize(
    ("start", "target", "allowed"),
    [
        ("www.example.org", "example.org", True),
        ("example.org", "www.example.org", True),
        ("www.example.org", "other.example.org", False),
    ],
)
def test_headed_redirects_between_www_and_the_bare_domain(
    headed_chrome, local_names, tmp_path, start, target, allowed
) -> None:
    def answer(handler: _Handler) -> None:
        if handler.headers["Host"].startswith(start):
            port = handler.server.server_address[1]
            handler.reply(status=302, Location=f"http://{target}:{port}/there")
        else:
            handler.reply(f"<p>{FILLER}</p>")

    with _site(PUBLIC, answer) as site:
        port = site.server_address[1]
        url = f"http://{start}:{port}/"
        policy = HeadedFetch.for_url(url)
        policy = HeadedFetch(policy.hosts, profile_dir=tmp_path / "profile")
        if allowed:
            page = headed.render_headed(url, policy)
            assert page.final_url == f"http://{target}:{port}/there"
        else:
            with pytest.raises(IoError) as raised:
                headed.render_headed(url, policy)
            assert raised.value.code == "headed-redirect-not-allowed"
            assert [path for path, _ in site.seen] == ["/"]
