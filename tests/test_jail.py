import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

import zai_core.sandbox.jail as jail
from zai_core.sandbox import client
from zai_core.sandbox._capture import BoundedCapture
from zai_core.sandbox.broker import BrokerContext, CapabilityBroker
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.jail import (
    AgentExecutionPolicy,
    JailRunner,
    PolicyError,
    _stop_jail,
)


def _policy(packet: Path, output: Path) -> AgentExecutionPolicy:
    return AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=output,
        network_class="none",
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1,
        max_cumulative_result_bytes=1,
        max_wall_time_s=15,
    )


def test_a_foreign_or_open_runtime_dir_is_not_trusted(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "run" / "user"
    runtime = root / str(os.getuid())
    runtime.mkdir(parents=True, mode=0o755)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(jail, "_LOGIND_RUNTIME_ROOT", root)

    assert jail.user_runtime_dir() is None
    runtime.chmod(0o700)
    other_uid = os.getuid() + 1
    monkeypatch.setattr(jail.os, "getuid", lambda: other_uid)
    assert jail.user_runtime_dir() is None


def test_xdg_runtime_dir_still_wins(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "run" / "user"
    (root / str(os.getuid())).mkdir(parents=True, mode=0o700)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setattr(jail, "_LOGIND_RUNTIME_ROOT", root)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))

    assert jail.user_runtime_dir() == xdg


def test_jail_stages_only_inputs_and_one_output_channel(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text('{"packet":"prov.curate.v1"}')
    output = tmp_path / "declared-output"
    canonical_db = tmp_path / "providers.sqlite"
    canonical_db.write_text("canonical")
    policy = _policy(packet, output)

    result = JailRunner().run(
        [
            "/bin/sh",
            "-c",
            "test -r /workspace/inputs/packet.json "
            "&& test ! -e /home "
            "&& test ! -e /workspace/inputs/../../etc/passwd "
            '&& test ! -e "$1" '
            "&& printf entity > /workspace/output/entity.json",
            "sh",
            str(canonical_db),
        ],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr
    assert (output / "entity.json").read_text() == "entity"


def test_jailed_child_receives_stdin_eof(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    result = JailRunner().run(
        ["/bin/sh", "-c", 'test -z "$(cat)"'],
        input_paths=(packet,),
        policy=_policy(packet, tmp_path / "output"),
    )
    assert result.returncode == 0, result.stderr


def test_jail_filesystem_only_binds_runtime_but_still_hides_project(
    tmp_path: Path,
) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text('{"packet":"prov.curate.v1"}')
    output = tmp_path / "output"
    # A stand-in agent runtime dir that must be reachable inside the jail...
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "token").write_text("oauth")
    # ...and a project-source sibling that must stay invisible (bucket-C stays blocked).
    project = tmp_path / "project-src"
    project.mkdir()
    (project / "secret.py").write_text("do not read me")

    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=output,
        network_class="host",
        allow_host_network=True,
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1,
        max_cumulative_result_bytes=1,
        max_wall_time_s=15,
        runtime_rw_binds=(runtime,),
        runtime_env=(("HOME", str(tmp_path)),),
    )

    result = JailRunner().run(
        [
            "/bin/sh",
            "-c",
            f'test -r "{runtime}/token" '  # runtime is reachable
            f'&& test ! -e "{project}" '  # project source stays hidden
            f'&& test "$HOME" = "{tmp_path}" '  # runtime env applied
            "&& printf ok > /workspace/output/entity.json",
        ],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr
    assert (output / "entity.json").read_text() == "ok"


def test_jail_copies_symlinked_input_instead_of_mounting_it(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    source.write_text("safe")
    packet = tmp_path / "packet.json"
    packet.symlink_to(source)
    output = tmp_path / "output"
    policy = _policy(packet, output)

    result = JailRunner().run(
        ["/bin/sh", "-c", "test ! -L /workspace/inputs/packet.json"],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr


def test_jail_stages_collision_proof_input_names(tmp_path: Path) -> None:
    first_parent = tmp_path / "first"
    second_parent = tmp_path / "second"
    first_parent.mkdir()
    second_parent.mkdir()
    first = first_parent / "foo.json"
    second = second_parent / "1-foo.json"
    first.write_text("first")
    second.write_text("second")
    destination = tmp_path / "staged"
    destination.mkdir()

    JailRunner()._stage_inputs((first, second), destination)

    assert {path.read_text() for path in destination.iterdir()} == {"first", "second"}


def test_jail_mounts_only_stage_client_and_broker_socket(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    output = tmp_path / "output"
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=output,
        network_class="none",
        capability_names=frozenset({"source.get-slice"}),
        max_broker_calls=1,
        max_result_bytes=4096,
        max_cumulative_result_bytes=4096,
        max_wall_time_s=15,
        broker_socket=tmp_path / "broker.sock",
        client_path=Path(client.__file__),
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="stage-1",
            external_id="ext-1",
            source_ids=frozenset({"1"}),
            output_path=output,
        ),
        policy=policy,
        capabilities={
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "source text"[offset : offset + limit],
                "truncated": offset + limit < len("source text"),
                "nextOffset": offset + limit,
            }
        },
    )
    with BrokerServer(broker, policy.broker_socket) as server:
        stop = threading.Event()
        worker = threading.Thread(target=server.serve_until, args=(stop,))
        worker.start()
        result = JailRunner().run(
            [
                "/bin/sh",
                "-c",
                f"test ! -e {Path.home()} "
                f"&& test ! -e {Path.home()}/projects/consumer/src/stages.py "
                "&& test ! -e /workspace/inputs/../../providers.sqlite "
                "&& stage get-source-slice 1 --offset 0 --limit 6 "
                "> /workspace/output/reply.json",
            ],
            input_paths=(packet,),
            policy=policy,
        )
        stop.set()
        worker.join(timeout=1)

    assert result.returncode == 0, result.stderr
    assert not worker.is_alive()
    assert '"text":"source"' in (output / "reply.json").read_text()


def _egress_policy(tmp_path: Path, network_class: str) -> AgentExecutionPolicy:
    return AgentExecutionPolicy(
        allowed_inputs=(),
        output_path=tmp_path,
        network_class=network_class,
        allow_host_network=network_class == "host",
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1024,
        max_cumulative_result_bytes=1024,
        max_wall_time_s=20,
    )


def test_egress_wraps_bwrap_in_pasta_and_never_unshares_net(
    tmp_path: Path, monkeypatch
) -> None:
    """pasta owns the namespace, so it must wrap bwrap and bwrap must not unshare.

    `--unshare-net` inside the pasta-provided namespace would replace a
    configured, NAT'd namespace with an empty one and silently remove all
    connectivity -- including agy's model API.
    """
    fake = tmp_path / "pasta"
    fake.write_text('#!/bin/sh\nexec "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", str(fake))
    staged = tmp_path / "in"
    staged.mkdir()

    argv = JailRunner().argv(
        ["/bin/true"],
        staged_inputs=staged,
        output_path=tmp_path,
        policy=_egress_policy(tmp_path, "egress"),
    )

    assert argv[0] == str(fake)
    assert "--config-net" in argv[:5]
    assert "--no-map-gw" in argv[:5]
    assert "--unshare-net" not in argv
    # After pasta's own `--` terminator the egress filter runs, then execs bwrap.
    after_pasta = argv[argv.index("--") + 1 :]
    assert after_pasta[:4] == [
        "/bin/sh",
        "-c",
        jail._EGRESS_FILTER_SCRIPT,
        "zai-core-egress-filter",
    ]
    assert after_pasta[6].endswith("bwrap")


def test_egress_refuses_to_run_without_pasta(tmp_path: Path, monkeypatch) -> None:
    """Falling back to the host namespace would restore the hole silently."""
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", str(tmp_path / "absent"))
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    staged = tmp_path / "in"
    staged.mkdir()

    with pytest.raises(PolicyError, match="pasta"):
        JailRunner().argv(
            ["/bin/true"],
            staged_inputs=staged,
            output_path=tmp_path,
            policy=_egress_policy(tmp_path, "egress"),
        )


def test_host_class_still_shares_the_host_namespace(tmp_path: Path) -> None:
    """The escape hatch is unchanged; it is simply no longer what `net: true` means."""
    staged = tmp_path / "in"
    staged.mkdir()
    argv = JailRunner().argv(
        ["/bin/true"],
        staged_inputs=staged,
        output_path=tmp_path,
        policy=_egress_policy(tmp_path, "host"),
    )
    assert argv[0].endswith("bwrap")
    assert "--unshare-net" not in argv


@pytest.mark.skipif(shutil.which("pasta") is None, reason="requires the passt package")
def test_egress_reaches_the_internet_but_not_host_loopback(tmp_path: Path) -> None:
    """The whole point of the class: outbound yes, host services no.

    A 2026-08-07 probe under `network_class="host"` read a host-only loopback
    service verbatim, which is how a jailed author could bypass the broker's
    `_deny_non_public_host` SSRF guard by simply not using the broker.
    """
    import http.server
    import socketserver

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"HOST-ONLY-SECRET")

        def log_message(self, *_args: object) -> None:
            return

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    staged = tmp_path / "in"
    staged.mkdir()
    try:
        argv = JailRunner().argv(
            [
                "/usr/bin/python3",
                "-c",
                "import urllib.request as u\n"
                "try:\n"
                f'    print("LOOPBACK:", u.urlopen("http://127.0.0.1:{port}",'
                "timeout=3).read().decode())\n"
                "except Exception as e: print('LOOPBACK-BLOCKED', type(e).__name__)\n"
                "try:\n"
                "    u.urlopen('https://example.com', timeout=10)\n"
                "    print('INTERNET-OK')\n"
                "except Exception as e: print('INTERNET-FAIL', type(e).__name__)",
            ],
            staged_inputs=staged,
            output_path=tmp_path,
            policy=_egress_policy(tmp_path, "egress"),
        )
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=40)
    finally:
        server.shutdown()

    assert "HOST-ONLY-SECRET" not in completed.stdout, (
        "the jail reached a host-only loopback service under network_class=egress"
    )
    assert "LOOPBACK-BLOCKED" in completed.stdout, completed.stdout + completed.stderr
    # The other half of the contract: closing loopback must not cost the author
    # its model API. `-U none` blocks host loopback too but breaks DNS, which
    # would strand agy exactly as `net: False` did.
    assert "INTERNET-OK" in completed.stdout, completed.stdout + completed.stderr


_CANARY = "zai-core-canary-ARGV-3d81f0"


def _env_policy(tmp_path: Path, network_class: str) -> AgentExecutionPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    return AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class=network_class,
        allow_host_network=network_class == "host",
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1024,
        max_cumulative_result_bytes=1024,
        max_wall_time_s=20,
        runtime_env=(("CLAUDE_CODE_OAUTH_TOKEN", _CANARY),),
    )


@pytest.mark.parametrize("network_class", ["none", "egress", "host"])
def test_runtime_env_values_never_reach_argv(
    tmp_path: Path, monkeypatch, network_class: str
) -> None:
    """REV-P1-007: argv is world-readable in /proc/<pid>/cmdline; env is not."""
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", "/bin/true")
    monkeypatch.setenv("ZAI_CORE_NFT_BIN", "/bin/true")
    staged = tmp_path / "in"
    staged.mkdir()
    policy = _env_policy(tmp_path, network_class)

    argv = JailRunner().argv(
        ["/bin/true"], staged_inputs=staged, output_path=tmp_path, policy=policy
    )

    assert not any(_CANARY in part for part in argv)
    assert "--setenv" not in argv
    assert JailRunner().env(policy) == {
        "PATH": "/workspace/bin:/usr/bin:/bin",
        "CLAUDE_CODE_OAUTH_TOKEN": _CANARY,
    }


def _cmdlines_with(needle: bytes, stop: threading.Event, hits: list[str]) -> None:
    while not stop.is_set():
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if needle in (proc / "cmdline").read_bytes():
                    hits.append(proc.name)
            except OSError:
                continue
        stop.wait(0.02)


@pytest.mark.parametrize(
    "network_class",
    [
        "none",
        pytest.param(
            "egress",
            marks=pytest.mark.skipif(
                shutil.which("pasta") is None
                or shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin") is None,
                reason="requires the passt and nftables packages",
            ),
        ),
    ],
)
def test_passed_through_secret_is_not_in_any_host_cmdline(
    tmp_path: Path, monkeypatch, network_class: str
) -> None:
    """The author still gets the credential, but only through its environment."""
    monkeypatch.setenv("HOST_ONLY_VARIABLE", "leaked")
    policy = _env_policy(tmp_path, network_class)
    stop = threading.Event()
    hits: list[str] = []
    watcher = threading.Thread(
        target=_cmdlines_with, args=(_CANARY.encode(), stop, hits)
    )
    watcher.start()
    try:
        result = JailRunner().run(
            [
                "/bin/sh",
                "-c",
                # The canary must not appear in this command line either.
                'printf %s "$CLAUDE_CODE_OAUTH_TOKEN" > /workspace/output/token '
                '&& test -z "$HOST_ONLY_VARIABLE" && sleep 0.5',
            ],
            input_paths=policy.allowed_inputs,
            policy=policy,
        )
    finally:
        stop.set()
        watcher.join()

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output" / "token").read_text() == _CANARY
    assert hits == [], f"credential visible in /proc/<pid>/cmdline of {hits}"


def test_egress_ruleset_rejects_private_and_host_destinations(monkeypatch) -> None:
    monkeypatch.setattr(
        jail,
        "_host_networks",
        lambda: (["203.0.113.7/32", "172.17.0.0/16"], ["2001:db8::5/128"]),
    )
    monkeypatch.setattr(
        jail,
        "_resolvers",
        lambda: [
            jail.ipaddress.ip_address("127.0.0.53"),
            jail.ipaddress.ip_address("192.168.2.1"),
        ],
    )

    rules = jail._egress_ruleset()

    v4 = next(
        line
        for line in rules.splitlines()
        if line.startswith("  ip daddr {") and line.endswith("reject")
    )
    v6 = next(line for line in rules.splitlines() if line.startswith("  ip6 daddr"))
    for network in (
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "203.0.113.7/32",
    ):
        assert network in v4
    # Collapsed into 172.16/12 instead of an overlapping element nft rejects.
    assert "172.17.0.0/16" not in v4
    for network in ("::1/128", "fc00::/7", "fe80::/10", "2001:db8::5/128"):
        assert network in v6
    # A LAN resolver stays usable for DNS only; loopback resolvers need no rule.
    assert "ip daddr { 192.168.2.1 } meta l4proto { tcp, udp } th dport 53 accept" in (
        rules
    )
    assert "127.0.0.53" not in rules
    assert rules.index("dport 53 accept") < rules.index("reject")


def test_egress_refuses_to_run_without_nft(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", "/bin/true")
    monkeypatch.setenv("ZAI_CORE_NFT_BIN", str(tmp_path / "absent"))
    staged = tmp_path / "in"
    staged.mkdir()

    with pytest.raises(PolicyError, match="nft"):
        JailRunner().argv(
            ["/bin/true"],
            staged_inputs=staged,
            output_path=tmp_path,
            policy=_egress_policy(tmp_path, "egress"),
        )


@pytest.mark.skipif(
    shutil.which("pasta") is None
    or shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin") is None,
    reason="requires the passt and nftables packages",
)
def test_egress_cannot_reach_host_services_on_any_host_address(
    tmp_path: Path,
) -> None:
    """REV-L4-003: a 0.0.0.0 service is unreachable through every host address.

    pasta connects from the host, so before the filter a jail reached TCP and
    UDP services through docker bridges and the tailnet address, and UDP ones
    through host loopback.
    """
    import json
    import socket

    tcp = socket.socket()
    tcp.bind(("0.0.0.0", 0))
    tcp.listen(16)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("0.0.0.0", 0))
    stop = threading.Event()

    def answer_udp() -> None:
        udp.settimeout(0.2)
        while not stop.is_set():
            try:
                _data, peer = udp.recvfrom(64)
                udp.sendto(b"HOST-UDP", peer)
            except OSError:
                continue

    threading.Thread(target=answer_udp, daemon=True).start()
    v4, _v6 = jail._host_networks()
    addresses = sorted(
        {net.split("/")[0] for net in v4 if net.endswith("/32")} | {"127.0.0.1"}
    )
    targets = json.dumps(
        {
            "addresses": addresses,
            "tcp": tcp.getsockname()[1],
            "udp": udp.getsockname()[1],
        }
    )
    probe = (
        "import json, socket, subprocess, sys\n"
        "t = json.loads(sys.argv[1]); reached = []\n"
        "for a in t['addresses']:\n"
        "    if a != '127.0.0.1':\n"
        "        try:\n"
        "            socket.create_connection((a, t['tcp']), timeout=2).close()\n"
        "            reached.append('tcp ' + a)\n"
        "        except OSError: pass\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(1)\n"
        "    try:\n"
        "        s.sendto(b'ping', (a, t['udp'])); s.recvfrom(64)\n"
        "        reached.append('udp ' + a)\n"
        "    except OSError: pass\n"
        "flush = subprocess.run(['nft', 'flush', 'ruleset'], capture_output=True,\n"
        "                       env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})\n"
        "print('REACHED', json.dumps(reached))\n"
        "print('FLUSH', flush.returncode)\n"
        "print('DNS', socket.getaddrinfo('example.com', 443)[0][4][0])\n"
    )
    policy = _env_policy(tmp_path, "egress")
    try:
        result = JailRunner().run(
            ["/usr/bin/python3", "-c", probe, targets],
            input_paths=policy.allowed_inputs,
            policy=policy,
        )
    finally:
        stop.set()
        tcp.close()
        udp.close()

    lines = dict(
        line.split(" ", 1) for line in result.stdout.splitlines() if " " in line
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(lines["REACHED"]) == [], lines["REACHED"]
    # The author is not root of the namespace that owns the filter.
    assert lines["FLUSH"] != "0"
    # DNS still resolves through the host stub resolver.
    assert lines["DNS"]


def test_jail_refuses_a_symlinked_output_path(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    target = tmp_path / "elsewhere"
    target.mkdir()
    output = tmp_path / "output"
    output.symlink_to(target)

    with pytest.raises(PolicyError, match="symlink"):
        JailRunner().run(
            ["/bin/sh", "-c", "printf x > /workspace/output/escaped"],
            input_paths=(packet,),
            policy=_policy(packet, output),
        )

    assert not (target / "escaped").exists()


# --- bounded output (REV-L4-009) -----------------------------------------------


def test_author_output_is_bounded_and_keeps_the_last_line(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    flood = "head -c 67108864 /dev/zero | tr '\\0' a; echo; echo LAST-$0"
    result = JailRunner().run(
        ["/bin/sh", "-c", f"({flood}) ; ({flood}) >&2", "LINE"],
        input_paths=(packet,),
        policy=_policy(packet, tmp_path / "output"),
    )

    assert result.returncode == 0
    for text in (result.stdout, result.stderr):
        assert len(text) <= 32 * 1024 * 1024 + 200
        assert text.startswith("[zai-core: output truncated")
        assert text.endswith("\nLAST-LINE\n")


def test_author_output_that_is_not_utf8_does_not_break_the_run(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    result = JailRunner().run(
        ["/bin/sh", "-c", "printf 'a\\377b\\r\\nlast'"],
        input_paths=(packet,),
        policy=_policy(packet, tmp_path / "output"),
    )

    assert result.stdout == "a\ufffdb\nlast"


# --- the jail's resolver file (REV-P2-002) --------------------------------------


@pytest.mark.parametrize("network_class", ["egress", "host"])
def test_jail_resolv_conf_carries_no_search_domain(
    tmp_path: Path, monkeypatch, network_class: str
) -> None:
    if network_class == "egress" and shutil.which("pasta") is None:
        pytest.skip("requires the passt package")
    host = tmp_path / "host-resolv.conf"
    host.write_text(
        "# managed by someone\n"
        "nameserver 127.0.0.53\n"
        "options edns0 trust-ad\n"
        "search corp.example\n"
        "domain corp.example\n"
    )
    monkeypatch.setattr(jail, "_RESOLV_CONF", host, raising=False)

    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = replace(
        _egress_policy(tmp_path, network_class),
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
    )

    result = JailRunner().run(
        ["/bin/sh", "-c", "cat /etc/resolv.conf"],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "nameserver 127.0.0.53\noptions edns0 trust-ad\n"


@pytest.mark.parametrize(
    "network_class",
    [
        "none",
        pytest.param(
            "egress",
            marks=pytest.mark.skipif(
                shutil.which("pasta") is None, reason="requires the passt package"
            ),
        ),
    ],
)
def test_jail_gives_the_stdin_file_to_the_command(
    tmp_path: Path, network_class: str
) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    data = os.urandom(1024 * 1024)
    source = tmp_path / "prompt"
    source.write_bytes(data)
    output = tmp_path / "output"
    policy = replace(
        _policy(packet, output),
        network_class=network_class,
        allow_host_network=network_class == "host",
    )

    result = JailRunner().run(
        ["/bin/sh", "-c", "cat > /workspace/output/copy"],
        input_paths=(packet,),
        policy=policy,
        stdin_path=source,
    )

    assert result.returncode == 0, result.stderr
    assert (output / "copy").read_bytes() == data


def test_jailed_command_cannot_change_the_host_stdin_file(tmp_path: Path) -> None:
    """/proc/self/fd/0 can be reopened, so the jail must not hold the host file."""
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    source = tmp_path / "prompt"
    source.write_text("original")

    JailRunner().run(
        [
            "/bin/sh",
            "-c",
            "chmod u+w /proc/self/fd/0; echo changed > /proc/self/fd/0; true",
        ],
        input_paths=(packet,),
        policy=_policy(packet, tmp_path / "output"),
        stdin_path=source,
    )

    assert source.read_text() == "original"


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo", "missing"])
def test_jail_refuses_a_stdin_path_that_is_not_a_regular_file(
    tmp_path: Path, kind: str
) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    source = tmp_path / "prompt"
    if kind == "symlink":
        source.symlink_to(packet)
    elif kind == "directory":
        source.mkdir()
    elif kind == "fifo":
        os.mkfifo(source)

    with pytest.raises(PolicyError, match="stdin file"):
        JailRunner().run(
            ["/bin/true"],
            input_paths=(packet,),
            policy=_policy(packet, tmp_path / "output"),
            stdin_path=source,
        )


def test_a_stop_leaves_nothing_the_wrapper_starts_meanwhile() -> None:
    # bwrap and pasta fork while they set the jail up; a child forked between the
    # end of the walk and the wrapper's own end used to outlive the stop.
    marker = f"97{os.getpid()}"
    for _ in range(5):
        process = subprocess.Popen(
            ["/bin/sh", "-c", f"while :; do sleep {marker} & sleep 0.01; done"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        time.sleep(0.1)
        started = time.monotonic()
        try:
            _stop_jail(BoundedCapture(process))
            assert time.monotonic() - started < 4
            left = subprocess.run(["pgrep", "-f", f"^sleep {marker}$"], check=False)
            assert left.returncode == 1
        finally:
            subprocess.run(["pkill", "-f", f"^sleep {marker}$"], check=False)


_needs_bwrap = pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bwrap")
_EVERY_CLASS = ("none", "host", "egress", "allowlist")


def _class_policy_args(network_class: str) -> dict:
    """The extra policy fields a network class needs; skips without its tools."""
    if network_class in ("egress", "allowlist"):
        if not shutil.which("pasta") or not shutil.which("nft", path="/usr/sbin:/sbin"):
            pytest.skip("needs pasta and nft")
    if network_class == "host":
        return {"allow_host_network": True}
    if network_class == "allowlist":
        return {
            "allowed_hosts": ("api.example.com",),
            "proxy_port": 45681,
            "runtime_env": (("HTTPS_PROXY", "http://127.0.0.1:45681"),),
        }
    return {}


# Tries to create a file and a folder in every directory the author can see.
# /usr is one read-only bind of the host's; /proc and /sys are the kernel's.
_WRITABLE_PROBE = r"""
import os
for top, folders, _files in os.walk("/"):
    folders[:] = [f for f in folders
                  if os.path.join(top, f) not in ("/usr", "/proc", "/sys")]
    made = os.path.join(top, ".probe")
    try:
        os.close(os.open(made, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        continue
    os.unlink(made)
    print(top)
"""


@_needs_bwrap
@pytest.mark.parametrize("network_class", _EVERY_CLASS)
def test_only_the_output_and_scratch_folders_are_writable(
    tmp_path: Path, network_class: str
) -> None:
    extra = _class_policy_args(network_class)
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    home = tmp_path / "home"
    home.mkdir()
    extra["runtime_env"] = (*extra.get("runtime_env", ()), ("HOME", str(home)))
    policy = replace(
        _policy(packet, tmp_path / "output"),
        network_class=network_class,
        runtime_rw_binds=(home,),
        **extra,
    )

    result = JailRunner().run(
        ["/usr/bin/python3", "-c", _WRITABLE_PROBE],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr
    writable = set(result.stdout.split())
    scratch = {"/tmp", "/dev/shm", "/workspace/output", str(home)}
    assert scratch <= writable
    assert {
        folder
        for folder in writable - scratch
        if not folder.startswith(("/tmp/", "/dev/shm/"))
    } == set()


_SUPERVISOR = """
from pathlib import Path
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner
packet = Path({packet!r})
extra = {extra!r}
policy = AgentExecutionPolicy(
    (packet,), Path({output!r}), {network_class!r}, frozenset(), 1, 1, 1, 60, **extra
)
JailRunner().run(
    ["/bin/sh", "-c", ": > /workspace/output/started; exec sleep 30"],
    input_paths=(packet,),
    policy=policy,
)
"""


@_needs_bwrap
@pytest.mark.parametrize("victim", ["supervisor", "process-group"])
@pytest.mark.parametrize("network_class", _EVERY_CLASS)
def test_a_killed_supervisor_leaves_no_staged_copy(
    tmp_path: Path, network_class: str, victim: str
) -> None:
    extra = _class_policy_args(network_class)
    packet = tmp_path / "packet.json"
    packet.write_text("private")
    output = tmp_path / "output"
    temporary = tmp_path / "tmpdir"
    temporary.mkdir()
    # Another run's folder: not this supervisor's to remove.
    other = temporary / "zai-core-jail-other"
    other.mkdir()
    code = _SUPERVISOR.format(
        packet=str(packet),
        output=str(output),
        network_class=network_class,
        extra=extra,
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        env={**os.environ, "TMPDIR": str(temporary)},
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (output / "started").exists():
            assert process.poll() is None, "supervisor exited early"
            assert time.monotonic() < deadline, "the author never started"
            time.sleep(0.05)
        (staged,) = set(temporary.glob("zai-core-jail-*")) - {other}
        assert (staged / "inputs" / "packet.json").read_text() == "private"

        if victim == "supervisor":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)

        deadline = time.monotonic() + 10
        while staged.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not staged.exists()
        assert other.is_dir()
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


@pytest.mark.parametrize("swap", ["none", "symlink", "new-folder"])
def test_the_janitor_removes_only_the_folder_it_was_given(
    tmp_path: Path, swap: str
) -> None:
    staged = tmp_path / "zai-core-jail-x"
    staged.mkdir()
    (staged / "copy").write_text("private")
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file").write_text("keep")
    script = Path(jail.__file__).with_name("_janitor.py")
    janitor = subprocess.Popen(
        [sys.executable, "-I", "-S", str(script), str(staged)],
        stdin=subprocess.PIPE,
    )
    try:
        # It holds the folder open once it has identified it.
        deadline = time.monotonic() + 10
        held = Path(f"/proc/{janitor.pid}/fd")
        while not any(os.path.realpath(fd) == str(staged) for fd in held.iterdir()):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        if swap != "none":
            staged.rename(tmp_path / "moved")
            if swap == "symlink":
                staged.symlink_to(kept)
            else:
                staged.mkdir()
                (staged / "file").write_text("keep")

        janitor.communicate(timeout=10)

        assert (kept / "file").read_text() == "keep"
        if swap == "none":
            assert not staged.exists()
        else:
            assert (staged / "file").read_text() == "keep"
            assert (tmp_path / "moved" / "copy").exists()
    finally:
        janitor.kill()
        janitor.wait()


@_needs_bwrap
@pytest.mark.parametrize("network_class", _EVERY_CLASS)
def test_the_author_holds_no_capability(tmp_path: Path, network_class: str) -> None:
    """Also where pasta starts bwrap as uid 0 of its own user namespace."""
    extra = _class_policy_args(network_class)
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = replace(
        _policy(packet, tmp_path / "output"), network_class=network_class, **extra
    )

    result = JailRunner().run(
        ["/usr/bin/grep", "^Cap", "/proc/self/status"],
        input_paths=(packet,),
        policy=policy,
    )

    assert result.returncode == 0, result.stderr
    caps = dict(line.split() for line in result.stdout.splitlines())
    assert {name: int(value, 16) for name, value in caps.items()} == dict.fromkeys(
        ("CapInh:", "CapPrm:", "CapEff:", "CapBnd:", "CapAmb:"), 0
    )
