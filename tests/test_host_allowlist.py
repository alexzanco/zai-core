"""The `allowlist` network class: named hosts through one proxy, nothing else."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

import zai_core.sandbox.host_proxy as host_proxy
from test_relay_jail import _jail_available
from test_supervisor import _broker, _policy_base
from zai_core._tunnel import connect_any
from zai_core.netguard import NonPublicHostError
from zai_core.sandbox.host_proxy import (
    HostProxy,
    host_allowed,
    parse_allowed_hosts,
    proxy_env,
)
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner, PolicyError
from zai_core.sandbox.relay import relay_env
from zai_core.sandbox.supervisor import (
    SupervisorError,
    SupervisorPolicy,
    run_supervised,
)

ANSWER = b"hello from the listed host"


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "*.com",
        "com",
        "localhost",
        "",
        "https://api.example.com",
        "api.example.com:443",
        "api.example.com/path",
        "api.example.com\n",
        "93.184.216.34",
        "*.184.216.34",
        "[::1]",
        "a.*.example.com",
        "-a.example.com",
        "x" * 64 + ".example.com",
        7,
        None,
    ],
)
def test_a_host_entry_that_is_not_a_plain_name_is_refused(entry) -> None:
    with pytest.raises(ValueError, match="not a host name"):
        parse_allowed_hosts([entry])


def test_a_wildcard_covers_names_below_the_domain_only() -> None:
    allowed = parse_allowed_hosts(["API.example.com", "*.vendor.test"])
    assert host_allowed("api.example.com", allowed)
    assert host_allowed("a.vendor.test", allowed)
    assert host_allowed("a.b.vendor.test", allowed)
    for host in (
        "example.com",
        "x.api.example.com",
        "api.example.com.evil.test",
        "vendor.test",
        "evilvendor.test",
    ):
        assert not host_allowed(host, allowed), host


@pytest.fixture
def listed_host(monkeypatch):
    """A local server standing in for `api.example.com:443`; records lookups."""
    server = socket.create_server(("127.0.0.1", 0))
    lookups: list[str] = []

    def serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client:
                client.recv(100)
                client.sendall(ANSWER)

    def resolve(host: str, _port: int) -> list[str]:
        lookups.append(host)
        if host.startswith("private."):
            raise NonPublicHostError(host)
        return ["127.0.0.1"]

    monkeypatch.setattr(host_proxy, "public_addresses", resolve)
    monkeypatch.setattr(
        host_proxy,
        "connect_any",
        lambda addresses, _port: connect_any(addresses, server.getsockname()[1]),
    )
    threading.Thread(target=serve, daemon=True).start()
    yield lookups
    server.shutdown(socket.SHUT_RDWR)
    server.close()


def _ask(port: int, request: bytes) -> bytes:
    with closing(socket.create_connection(("127.0.0.1", port), 5)) as sock:
        sock.sendall(request)
        answer = b""
        while chunk := sock.recv(4096):
            answer += chunk
        return answer


def test_the_proxy_tunnels_to_a_listed_host_and_refuses_the_rest(listed_host) -> None:
    with HostProxy(["api.example.com", "private.example.com"]) as proxy:
        # Data sent together with the request must reach the host too.
        answer = _ask(
            proxy.port, b"CONNECT API.example.com.:443 HTTP/1.1\r\n\r\nclient data"
        )
        assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(ANSWER)
        for line in (
            b"CONNECT evil.example.com:443 HTTP/1.1",
            b"CONNECT secret-as-a-name.evil.test:443 HTTP/1.1",
            b"CONNECT api.example.com:80 HTTP/1.1",
            b"CONNECT 93.184.216.34:443 HTTP/1.1",
            b"CONNECT [::1]:443 HTTP/1.1",
            b"CONNECT private.example.com:443 HTTP/1.1",
            b"GET http://api.example.com/ HTTP/1.1",
        ):
            answer = _ask(proxy.port, line + b"\r\n\r\n")
            assert answer.startswith(b"HTTP/1.1 403"), line
    # A refused name must not reach a resolver: a lookup can carry data out.
    assert listed_host == ["api.example.com", "private.example.com"]
    assert proxy.refused == [
        "evil.example.com:443",
        "secret-as-a-name.evil.test:443",
        "api.example.com:80",
        "(not a host name)",
        "(not a CONNECT request)",
        "private.example.com:443 (not a public address)",
    ]


def test_the_jailed_program_cannot_grow_the_list_of_refused_hosts() -> None:
    with HostProxy(["api.example.com"]) as proxy:
        for number in range(host_proxy._MAX_REFUSED + 5):
            _ask(proxy.port, f"CONNECT h{number}.test:443 HTTP/1.1\r\n\r\n".encode())
    assert len(proxy.refused) == host_proxy._MAX_REFUSED


def _allowlist_policy(tmp_path: Path, **changes: object) -> AgentExecutionPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="allowlist",
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1024,
        max_cumulative_result_bytes=1024,
        max_wall_time_s=20,
        allowed_hosts=("api.example.com",),
        proxy_port=45679,
        runtime_env=proxy_env(45679),
    )
    return replace(policy, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"proxy_port": None}, "port of its proxy"),
        ({"proxy_port": 22}, "port of its proxy"),
        ({"runtime_env": ()}, "HTTPS_PROXY"),
        ({"runtime_env": proxy_env(1111)}, "HTTPS_PROXY"),
        ({"allowed_hosts": (), "proxy_port": None}, "reach nothing"),
        ({"network_class": "egress"}, "would not be enforced"),
        ({"network_class": "none"}, "would not be enforced"),
    ],
)
def test_an_allowlist_that_would_not_hold_is_refused(tmp_path, changes, message):
    _allowlist_policy(tmp_path).validate()
    with pytest.raises(PolicyError, match=message):
        _allowlist_policy(tmp_path, **changes).validate()


def test_the_relay_alone_needs_no_host(tmp_path) -> None:
    _allowlist_policy(
        tmp_path,
        allowed_hosts=(),
        proxy_port=None,
        relay_port=45678,
        runtime_env=relay_env(45678, "per-run"),
    ).validate()


def test_an_allowlist_jail_gets_two_ports_and_no_resolver(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", "/bin/true")
    monkeypatch.setenv("ZAI_CORE_NFT_BIN", "/bin/true")
    staged = tmp_path / "in"
    staged.mkdir()
    argv = JailRunner().argv(
        ["/bin/true"],
        staged_inputs=staged,
        output_path=tmp_path,
        policy=_allowlist_policy(tmp_path, relay_port=45678),
    )
    pasta = argv[: argv.index("--")]
    assert pasta[pasta.index("-T") + 1] == "45678,45679"
    assert pasta[pasta.index("-U") + 1] == "none"
    assert pasta[pasta.index("-t") + 1] == "none"
    assert "/etc/resolv.conf" not in argv
    assert "/etc/ssl" in argv


def _from_net(tmp_path: Path, net: object) -> SupervisorPolicy:
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**_policy_base(tmp_path), "net": net}))
    return SupervisorPolicy.from_file(path)


def test_the_policy_file_names_the_hosts(tmp_path) -> None:
    policy = _from_net(tmp_path, {"allow": ["api.example.com", "*.vendor.test"]})
    assert policy.execution_policy.network_class == "allowlist"
    assert policy.execution_policy.allowed_hosts == ("api.example.com", "*.vendor.test")
    for net in (
        {},
        {"allow": "api.example.com"},
        {"allow": ["*"]},
        {"allow": ["api.example.com"], "deny": []},
        "allowlist",
    ):
        with pytest.raises(SupervisorError, match="net"):
            _from_net(tmp_path, net)


_AUTHOR = r"""
import json, os, socket, sys
hosts_port = int(sys.argv[1])
def attempt(run):
    try:
        return run()
    except OSError as exc:
        return "error: " + type(exc).__name__
def through_proxy(host, port=443):
    address = os.environ["HTTPS_PROXY"].rsplit("/", 1)[1].split(":")
    with socket.create_connection((address[0], int(address[1])), 5) as sock:
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\nhi".encode())
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
    return data.decode()
def direct(host, port):
    socket.create_connection((host, port), 3).close()
    return "connected"
def dns(server):
    query = b"\x12\x34\x01\x00\x00\x01" + bytes(6)
    query += b"\x07example\x03com\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.sendto(query, (server, 53))
        return f"answer of {len(sock.recv(512))} bytes"
def own_loopback():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return direct("127.0.0.1", server.getsockname()[1])
out = {
    "listed": attempt(lambda: through_proxy("api.example.com")),
    "unlisted": attempt(lambda: through_proxy("example.org")),
    "port_80": attempt(lambda: through_proxy("api.example.com", 80)),
    "own_loopback": attempt(own_loopback),
    "blocked": {
        "public_ip_443": attempt(lambda: direct("1.1.1.1", 443)),
        "public_ip_80": attempt(lambda: direct("1.1.1.1", 80)),
        "public_ipv6": attempt(lambda: direct("2606:4700:4700::1111", 443)),
        "private_ip": attempt(lambda: direct(sys.argv[2], hosts_port)),
        "host_loopback": attempt(lambda: direct("127.0.0.1", hosts_port)),
        "name_lookup": attempt(lambda: str(socket.getaddrinfo("example.com", 443))),
        "dns_public": attempt(lambda: dns("1.1.1.1")),
        "dns_host_stub": attempt(lambda: dns("127.0.0.53")),
    },
}
open("/workspace/output/result.json", "w").write(json.dumps(out))
"""


def _host_address() -> str:
    """The host's own address on its network; loopback when it has none."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))  # sends nothing
        except OSError:
            return "127.0.0.1"
        return sock.getsockname()[0]


@pytest.mark.skipif(not _jail_available(), reason="needs bwrap, pasta, nft, userns")
def test_a_real_jail_reaches_the_listed_host_and_nothing_else(tmp_path, listed_host):
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    policy = _from_net(tmp_path, {"allow": ["api.example.com"]})
    policy.packet.write_text(
        '{"packet":"prov.curate.v1","runId":"run-1","externalId":"ext-1"}'
    )
    with socket.create_server(("0.0.0.0", 0)) as host_service:
        port = str(host_service.getsockname()[1])
        result = run_supervised(
            policy,
            ["/usr/bin/python3", "-c", _AUTHOR, port, _host_address()],
            broker_factory=_broker,
            capture_root=capture,
        )
    assert result.status == "ok", result.stdout + result.stderr
    output = policy.execution_policy.output_path / "result.json"
    seen = json.loads(output.read_text())
    assert seen["listed"].endswith(ANSWER.decode())
    assert seen["unlisted"].startswith("HTTP/1.1 403")
    assert seen["port_80"].startswith("HTTP/1.1 403")
    assert seen["own_loopback"] == "connected"
    reached = {k: v for k, v in seen["blocked"].items() if not v.startswith("error: ")}
    assert reached == {}
    assert result.refused_hosts == ["example.org:443", "api.example.com:80"]
    assert listed_host == ["api.example.com"]


def test_the_sandbox_does_not_need_the_fetch_extra() -> None:
    code = (
        "import sys\n"
        "import zai_core.sandbox.supervisor\n"
        "assert not [m for m in sys.modules if m.startswith('zai_core.fetch')]\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
