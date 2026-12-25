"""A render and the raw XML fetch hold only as many bytes as they allow."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from zai_core.fetch import browser_proxy

MIB = 1 << 20
XML = gzip.compress(b'<?xml version="1.0"?><u>' + b"a" * (64 * MIB) + b"</u>")
PAGES = {
    "/big.xml": ("application/xml", XML, True),
    "/small.xml": ("application/xml", b'<?xml version="1.0"?><u>ok</u>', False),
    "/big.html": ("text/html", gzip.compress(b"<p>" + b"w " * (32 * MIB)), True),
    "/built.html": (
        "text/html",
        b"<body><script>document.body.textContent='w '.repeat(4e7)</script>",
        False,
    ),
}


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            content_type, body, compressed = PAGES.get(
                self.path, ("text/html", b"", False)
            )
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if compressed:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.handle_error = lambda *_args: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


# A fresh interpreter, so that its peak memory is this one call's. VmHWM, not
# ru_maxrss: the latter survives exec and would hide any growth.
_CALL = """
import json, sys
from zai_core.fetch import browser_proxy, playwright_provider as provider
for module in (browser_proxy, provider):
    module.public_addresses = lambda host, port=None: ["127.0.0.1"]
function, url, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
def peak():
    status = dict(line.split(":", 1) for line in open("/proc/self/status"))
    return int(status["VmHWM"].split()[0])


before = peak()
try:
    result = getattr(provider, function)(url, max_bytes=limit)
    code = "ok"
except Exception as exc:
    code = getattr(exc, "code", type(exc).__name__)
after = peak()
print(json.dumps({"code": code, "grew_mb": (after - before) // 1024}))
"""


def _call(function: str, url: str, max_bytes: int) -> dict:
    done = subprocess.run(
        [sys.executable, "-c", _CALL, function, url, str(max_bytes)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    report = json.loads(done.stdout.splitlines()[-1])
    if report["code"] == "playwright-unavailable":
        pytest.skip("Chromium is not installed")
    print(function, url.rsplit("/", 1)[1], report)
    return report


@pytest.mark.parametrize(
    ("function", "path"),
    [("fetch_xml", "/big.xml"), ("render", "/big.html"), ("render", "/built.html")],
)
def test_an_oversized_document_is_refused_without_holding_it(
    site: str, function: str, path: str
) -> None:
    report = _call(function, site + path, MIB)

    assert report["code"] == "fetch-byte-limit-exceeded"
    assert report["grew_mb"] < 40


def test_an_ordinary_xml_document_is_still_returned(site: str) -> None:
    assert _call("fetch_xml", site + "/small.xml", MIB)["code"] == "ok"


def test_the_proxy_stops_at_its_byte_budget(monkeypatch) -> None:
    import socket

    monkeypatch.setattr(
        browser_proxy, "public_addresses", lambda _host, _port=None: ["127.0.0.1"]
    )
    listener = socket.create_server(("127.0.0.1", 0))

    def flood() -> None:
        connection, _ = listener.accept()
        with connection:
            try:
                while True:
                    connection.sendall(b"x" * 65536)
            except OSError:
                pass

    threading.Thread(target=flood, daemon=True).start()
    tripped = threading.Event()
    with listener, browser_proxy.BrowserProxy(max_bytes=MIB) as proxy:
        proxy.on_limit = lambda _error: tripped.set()
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as client:
            port = listener.getsockname()[1]
            client.sendall(f"CONNECT site.test:{port} HTTP/1.1\r\n\r\n".encode())
            received = 0
            while chunk := client.recv(65536):
                received += len(chunk)
                assert received < 4 * MIB

    assert tripped.is_set()
