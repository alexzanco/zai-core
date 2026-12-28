"""SSRF regressions: the broker and every fetch path refuse non-public hosts.

Names are answered by the `fake_dns` table, so nothing leaves the machine. The
"public" server in the redirect tests is a local one that the patched socket
layer stands in for, after the check has passed on a public address.
"""

from __future__ import annotations

import http.server
import threading
from pathlib import Path

import httpcore
import pytest

from zai_core.errors import IoError
from zai_core.fetch.http import http_get
from zai_core.fetch.playwright_provider import guard_public_hosts
from zai_core.netguard import NonPublicHostError, public_addresses
from zai_core.sandbox.broker import BrokerContext, BrokerDenied, CapabilityBroker
from zai_core.sandbox.jail import AgentExecutionPolicy
from zai_core.site.transport import default_fetch_text

pytestmark = pytest.mark.usefixtures("fake_dns")

# What `fake_dns` (tests/conftest.py) answers for a public test name.
PUBLIC_ADDRESS = "93.184.215.14"

# REV-L4-005: spellings and ranges the old enumerated check let through.
NON_PUBLIC_LITERALS = [
    "127.0.0.1",
    "2130706433",
    "0x7f000001",
    "0177.0.0.1",
    "127.1",
    "0",
    "localhost",
    "localhost.",
    "LocalHost.",
    "api.localhost",
    "[::1]",
    "[::ffff:127.0.0.1]",
    "[::ffff:7f00:1]",
    "[::7f00:1]",
    "[::ffff:169.254.169.254]",
    "[64:ff9b::a9fe:a9fe]",
    "[64:ff9b::7f00:1]",
    "[2002:7f00:1::]",
    "[2001:0:4136:e378:8000:63bf:3fff:fdd2]",
    "[fd00::1]",
    "[fe80::1%25eth0]",
    "169.254.169.254",
    "100.64.0.1",
    "100.100.100.100",
    "198.18.0.1",
    "192.0.0.170",
    "10.0.0.1",
    "224.0.1.1",
]

# REV-P1-038: names whose answer is loopback or private.
HOSTILE_ANSWERS = {
    "attacker-dns.example": ["127.0.0.1"],
    "ip6-localhost": ["::1"],
    "ip6-loopback": ["::1"],
    "instance-data": ["169.254.169.254"],
    "kubernetes.default.svc": ["10.96.0.1"],
    "intranet": ["192.168.1.10"],
    "tailnet-box": ["100.101.102.103"],
    "mixed.example": [PUBLIC_ADDRESS, "127.0.0.1"],
}


@pytest.fixture
def hostile_dns(fake_dns):
    fake_dns.update(HOSTILE_ANSWERS)
    return fake_dns


@pytest.mark.parametrize("host", NON_PUBLIC_LITERALS)
def test_non_public_literals_are_refused(host: str) -> None:
    with pytest.raises(NonPublicHostError):
        public_addresses(host)


@pytest.mark.parametrize("host", sorted(HOSTILE_ANSWERS))
def test_names_resolving_to_non_public_addresses_are_refused(
    hostile_dns, host: str
) -> None:
    with pytest.raises(NonPublicHostError):
        public_addresses(host)


def test_unresolvable_name_is_an_os_error() -> None:
    with pytest.raises(OSError):
        public_addresses("no-such-host")


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("example.test", [PUBLIC_ADDRESS]),
        ("example.test.", [PUBLIC_ADDRESS]),
        ("8.8.8.8", ["8.8.8.8"]),
        ("[2606:4700::1111]", ["2606:4700::1111"]),
        ("[64:ff9b::808:808]", ["64:ff9b::808:808"]),
    ],
)
def test_public_hosts_pass(host: str, expected: list[str]) -> None:
    assert public_addresses(host) == expected


# --- broker --------------------------------------------------------------------


def _broker(tmp_path: Path) -> CapabilityBroker:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path,
        network_class="none",
        capability_names=frozenset({"source.fetch"}),
        max_broker_calls=500,
        max_result_bytes=8192,
        max_cumulative_result_bytes=1 << 20,
        max_wall_time_s=60,
    )
    return CapabilityBroker(
        context=BrokerContext("r", "s", "x", frozenset(), tmp_path),
        policy=policy,
        capabilities={"source.fetch": lambda url, kind: {"url": url}},
    )


def _fetch(broker: CapabilityBroker, url: str) -> dict[str, object]:
    return broker.dispatch(
        {"name": "source.fetch", "arguments": {"url": url, "kind": "web"}}
    )


@pytest.mark.parametrize("host", NON_PUBLIC_LITERALS + sorted(HOSTILE_ANSWERS))
def test_broker_refuses_every_non_public_spelling(
    hostile_dns, tmp_path: Path, host: str
) -> None:
    with pytest.raises(BrokerDenied, match="public host"):
        _fetch(_broker(tmp_path), f"http://{host}:8000/")


def test_broker_refuses_a_name_that_does_not_resolve(tmp_path: Path) -> None:
    with pytest.raises(BrokerDenied, match="does not resolve"):
        _fetch(_broker(tmp_path), "http://no-such-host/")


# --- pinned transport and redirects -------------------------------------------


@pytest.fixture
def internal_server():
    """A loopback-only service, plus a public-facing route that redirects to it."""
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        location = ""

        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            if self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", Handler.location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"INTERNAL-SECRET"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, Handler, hits
    server.shutdown()


@pytest.fixture
def connections(monkeypatch, internal_server):
    """Record where the transport connects; route public addresses to the server.

    Only an address that already passed the check reaches the socket layer, so
    standing the local server in for it changes nothing about the decision.
    """
    server, _handler, _hits = internal_server
    connected: list[str] = []
    real_connect = httpcore.SyncBackend.connect_tcp

    def connect_tcp(self, host, port, *args, **kwargs):
        connected.append(host)
        return real_connect(
            self, "127.0.0.1", server.server_address[1], *args, **kwargs
        )

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
    return connected


def test_transport_connects_to_the_address_it_checked(
    fake_dns, connections, internal_server
) -> None:
    http_get("http://public.test/page")
    # The socket gets the checked address, never the name: a second DNS
    # answer (rebinding) has nothing to swap.
    assert connections == [PUBLIC_ADDRESS]


@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:{port}/secret",
        "http://0x7f000001:{port}/secret",
        "http://[::ffff:127.0.0.1]:{port}/secret",
        "http://attacker-dns.example:{port}/secret",
    ],
)
def test_http_get_refuses_a_redirect_into_a_non_public_host(
    hostile_dns, connections, internal_server, location: str
) -> None:
    server, handler, hits = internal_server
    handler.location = location.format(port=server.server_address[1])
    with pytest.raises(IoError) as raised:
        http_get("http://public.test/redir")
    assert raised.value.code == "fetch-non-public-host"
    assert hits == ["/redir"]
    assert connections == [PUBLIC_ADDRESS]


def test_http_get_refuses_a_non_public_first_hop(hostile_dns, connections) -> None:
    with pytest.raises(IoError) as raised:
        http_get("http://attacker-dns.example/")
    assert raised.value.code == "fetch-non-public-host"
    assert connections == []


def test_site_fetch_follows_no_redirect_into_a_non_public_host(
    connections, internal_server
) -> None:
    server, handler, hits = internal_server
    handler.location = f"http://127.0.0.1:{server.server_address[1]}/secret"
    fetched = default_fetch_text("http://public.test/redir")
    assert fetched.text is None
    assert hits == ["/redir"]


# --- browser render -------------------------------------------------------------


class _Route:
    def __init__(self, url: str) -> None:
        self.request = type("Request", (), {"url": url})()
        self.outcome = ""

    def continue_(self) -> None:
        self.outcome = "continued"

    def abort(self, reason: str) -> None:
        self.outcome = f"aborted:{reason}"


class _Context:
    handler = None

    def route(self, pattern: str, handler) -> None:
        assert pattern == "**/*"
        self.handler = handler


@pytest.mark.parametrize(
    ("url", "outcome"),
    [
        ("https://example.test/", "continued"),
        ("https://example.test/app.js", "continued"),
        ("data:text/plain,hi", "continued"),
        ("http://127.0.0.1:8000/", "aborted:blockedbyclient"),
        ("http://169.254.169.254/latest/meta-data/", "aborted:blockedbyclient"),
        ("http://attacker-dns.example/", "aborted:blockedbyclient"),
        ("http://no-such-host/", "aborted:blockedbyclient"),
        ("file:///etc/passwd", "aborted:blockedbyclient"),
    ],
)
def test_render_aborts_requests_to_non_public_hosts(
    hostile_dns, url: str, outcome: str
) -> None:
    context = _Context()
    guard_public_hosts(context)
    route = _Route(url)
    context.handler(route)
    assert route.outcome == outcome
