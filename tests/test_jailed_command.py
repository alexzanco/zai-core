"""`command(..., jail=)`: the producer runs inside the bubblewrap jail."""

from __future__ import annotations

import functools
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

import zai_core as zc
from test_host_allowlist import ANSWER, listed_host  # noqa: F401
from test_relay import REAL_KEY, FakeUpstream
from zai_core.errors import IoError, ResourceLimitError, ValidationError
from zai_core.sandbox import CredentialSpec, JailRunner, _producer, relay

PYTHON = "/usr/bin/python3"


def _works(argv: list[str]) -> bool:
    try:
        return subprocess.run(argv, capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_BWRAP = _works(
    ["bwrap", "--unshare-user", "--ro-bind", "/usr", "/usr", "--symlink"]
    + ["usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "/usr/bin/true"]
)
_NETWORK = bool(
    _BWRAP
    and shutil.which("pasta")
    and shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin")
)
needs_jail = pytest.mark.skipif(not _BWRAP, reason="needs bwrap, userns")
needs_network = pytest.mark.skipif(not _NETWORK, reason="needs bwrap, pasta, nft")


def _py(code: str, *arguments: str) -> list[str]:
    return [PYTHON, "-c", code, *arguments]


def _marker() -> str:
    """A `sleep` argument no other process has."""
    return f"47.{time.monotonic_ns()}"


def _running(marker: str) -> bool:
    found = subprocess.run(["pgrep", "-f", f"^sleep {marker}$"], capture_output=True)
    return found.returncode == 0


@pytest.fixture
def home_folder() -> Iterator[Path]:
    """A private folder in the real home folder, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix=".zai-core-test-", dir=Path.home()) as path:
        yield Path(path)


# -- refused before anything runs ---------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"cwd": "."},
        {"output": "/etc/passwd"},
        {"output": "../note.md"},
        {"output": "sub/../../note.md"},
        {"output": ""},
    ],
)
def test_a_wider_folder_cannot_be_asked_for(arguments: dict) -> None:
    with pytest.raises(ValidationError):
        zc.command(["true"], jail=zc.Jail(), **arguments)


@pytest.mark.parametrize("jail", [True, False, {}, "none"])
def test_anything_but_a_jail_is_refused(jail: object) -> None:
    with pytest.raises(ValidationError):
        zc.command(["true"], jail=jail)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "arguments",
    [
        {"inputs": "note.md"},
        {"hosts": "api.example.com"},
        {"hosts": ["*"]},
        {"hosts": ["127.0.0.1"]},
        {"env": {"ANTHROPIC_API_KEY": "x"}},
        {"env": {"ANTHROPIC_AUTH_TOKEN": "x"}},
        {"env": {"CLAUDE_CODE_OAUTH_TOKEN": "x"}},
        {"env": {"A=B": "x"}},
        {"credential": "anthropic-api-key:/nowhere"},
    ],
)
def test_a_jail_that_would_not_hold_is_refused(arguments: dict) -> None:
    with pytest.raises(ValidationError):
        zc.command(["true"], jail=zc.Jail(**arguments))


def test_the_credential_file_cannot_be_an_input(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text(REAL_KEY)
    key.chmod(0o600)
    (tmp_path / "alias").symlink_to(key)
    spec = CredentialSpec("anthropic-api-key", key)

    ask = zc.command(
        ["true"], jail=zc.Jail(inputs=[tmp_path / "alias"], credential=spec)
    )

    with pytest.raises(ValidationError, match="credential"):
        ask("p")


# -- fail closed --------------------------------------------------------------


def _marking(tmp_path: Path) -> list[str]:
    """A command that leaves a trace on the host if it ever runs there."""
    return _py("import sys; open(sys.argv[1], 'w')", str(tmp_path / "ran"))


def _refused_to_start(ask, tmp_path: Path, match: str) -> None:
    with pytest.raises(IoError, match=match) as raised:
        ask("p")
    assert raised.value.code == "jail-not-started"
    assert not (tmp_path / "ran").exists()


def test_without_bwrap_nothing_runs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        _producer, "JailRunner", functools.partial(JailRunner, "/no/bwrap")
    )

    _refused_to_start(zc.command(_marking(tmp_path), jail=zc.Jail()), tmp_path, "bwrap")


@pytest.mark.parametrize("tool", ["ZAI_CORE_PASTA_BIN", "ZAI_CORE_NFT_BIN"])
def test_without_a_network_tool_nothing_runs(
    tmp_path: Path, monkeypatch, tool: str
) -> None:
    for name in ("ZAI_CORE_PASTA_BIN", "ZAI_CORE_NFT_BIN"):
        monkeypatch.setenv(name, "/bin/true")
    monkeypatch.setenv(tool, "/no/tool")
    monkeypatch.setattr(
        _producer, "JailRunner", functools.partial(JailRunner, "/bin/true")
    )
    jail = zc.Jail(hosts=["api.example.com"])

    _refused_to_start(
        zc.command(_marking(tmp_path), jail=jail), tmp_path, tool.split("_")[2].lower()
    )


def test_a_bwrap_that_cannot_set_up_the_jail_is_typed(
    tmp_path: Path, monkeypatch
) -> None:
    broken = tmp_path / "bwrap"
    broken.write_text("#!/bin/sh\necho 'bwrap: setting up uid map' >&2\nexit 1\n")
    broken.chmod(0o755)
    monkeypatch.setattr(
        _producer, "JailRunner", functools.partial(JailRunner, str(broken))
    )

    _refused_to_start(
        zc.command(_marking(tmp_path), jail=zc.Jail()), tmp_path, "uid map"
    )


@pytest.mark.parametrize("what", ["input", "credential"])
def test_a_missing_file_stops_the_run(tmp_path: Path, what: str) -> None:
    missing = tmp_path / "missing"
    jail = (
        zc.Jail(inputs=[missing])
        if what == "input"
        else zc.Jail(credential=CredentialSpec("anthropic-api-key", missing))
    )

    _refused_to_start(zc.command(_marking(tmp_path), jail=jail), tmp_path, "missing")


def test_an_unknown_program_raises() -> None:
    with pytest.raises(IoError, match="no-such-program-here") as raised:
        zc.command(["no-such-program-here"], jail=zc.Jail())("p")

    assert raised.value.code == "producer-not-started"


# -- from inside a real jail --------------------------------------------------


@needs_jail
def test_the_answer_is_the_exact_bytes() -> None:
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    ask = zc.command(_py(echo), jail=zc.Jail())
    data = b"a\r\nb\rc\xff\x00" * 100_000

    assert ask(data) == data


@needs_jail
def test_a_placeholder_and_a_program_found_on_the_path() -> None:
    ask = zc.command(["echo", "say {prompt}"], jail=zc.Jail())

    assert ask("$(x)") == b"say $(x)\n"


@needs_jail
@pytest.mark.skipif(
    not os.path.realpath("/usr/bin/awk").startswith("/usr/")
    or "/etc/"
    not in (os.path.islink("/usr/bin/awk") and os.readlink("/usr/bin/awk") or ""),
    reason="needs /usr/bin/awk to link through /etc",
)
def test_a_program_linked_through_etc_starts() -> None:
    assert zc.command(["awk", "BEGIN { print 1 }"], jail=zc.Jail())("p") == b"1\n"


@needs_jail
def test_the_program_may_be_a_single_file_in_the_home_folder(
    home_folder: Path,
) -> None:
    tool = home_folder / "tool"
    tool.write_text('#!/bin/sh\nls "$(dirname "$0")"\n')
    tool.chmod(0o755)
    (home_folder / "neighbour").write_text("private")

    assert zc.command([tool], jail=zc.Jail())("p") == b"tool\n"


_LOOK = r"""
import json, os, sys
def attempt(run):
    try:
        return run()
    except OSError as exc:
        return "error: " + type(exc).__name__
def write(path):
    open(path, "w").write("changed")
    return "written"
out = {"cwd": os.getcwd(), "env": dict(os.environ)}
out["read"] = [attempt(lambda: open(path).read()) for path in sys.argv[1:]]
out["write"] = [attempt(lambda: write(path)) for path in [
    *sys.argv[1:], "/usr/probe", "/etc/probe", "/probe", "/workspace/probe",
    "/workspace/inputs/probe", "/workspace/inputs/note.txt",
]]
out["input"] = open("../inputs/note.txt").read()
out["inputs"] = sorted(os.listdir("/workspace/inputs"))
open("answer.json", "w").write(json.dumps(out))
"""


@needs_jail
def test_home_and_store_are_hidden_and_only_one_folder_is_writable(
    tmp_path: Path, home_folder: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ZAI_CORE_TEST_SECRET", "host-only")
    secret, store = home_folder / "secret", home_folder / "gate.db"
    secret.write_text("secret")
    store.write_text("store")
    unnamed = tmp_path / "unnamed"
    unnamed.write_text("unnamed")
    note = home_folder / "note.txt"
    note.write_text("the note")
    paths = [str(secret), str(store), str(unnamed)]
    ask = zc.command(
        _py(_LOOK, *paths),
        output="answer.json",
        jail=zc.Jail(inputs=[note], env={"MODE": "test"}),
    )

    seen = json.loads(ask("p"))

    assert [v for v in seen["read"] if not v.startswith("error: ")] == []
    # Everything after the named paths is a system or staged path.
    assert [v for v in seen["write"][3:] if not v.startswith("error: ")] == []
    assert seen["write"][:2] == ["error: FileNotFoundError"] * 2
    assert (secret.read_text(), store.read_text()) == ("secret", "store")
    assert unnamed.read_text() == "unnamed"
    assert note.read_text() == seen["input"] == "the note"
    assert seen["inputs"] == [".prompt", "note.txt"]
    assert seen["cwd"] == "/workspace/output"
    assert seen["env"]["MODE"] == "test"
    assert seen["env"]["HOME"] == "/tmp"
    assert "ZAI_CORE_TEST_SECRET" not in seen["env"]


@needs_jail
def test_every_run_starts_with_an_empty_folder() -> None:
    code = "import os; print(os.listdir('.')); open('left', 'w')"
    ask = zc.command(_py(code), jail=zc.Jail())

    assert ask("p") == ask("p") == b"[]\n"


@needs_jail
def test_inputs_with_the_same_name_are_refused(tmp_path: Path) -> None:
    paths = [tmp_path / "a" / "note", tmp_path / "b" / "note"]
    for path in paths:
        path.parent.mkdir()
        path.write_text("x")

    with pytest.raises(ValidationError, match="same name"):
        zc.command(["true"], jail=zc.Jail(inputs=paths))("p")


@needs_jail
@pytest.mark.parametrize(
    "code",
    [
        "import os; os.symlink({secret!r}, 'note.md')",
        "import os; os.symlink({folder!r}, 'sub')",
        "import os; os.mkfifo('note.md')",
        "pass",
    ],
)
def test_the_output_cannot_lead_out_of_the_jail(tmp_path: Path, code: str) -> None:
    secret = tmp_path / "secret"
    secret.write_text("secret")
    output = "sub/secret" if "'sub'" in code else "note.md"
    code = code.format(secret=str(secret), folder=str(tmp_path))

    with pytest.raises(IoError, match="Cannot read|leads out"):
        zc.command(_py(code), output=output, jail=zc.Jail())("p")

    assert secret.read_text() == "secret"


@needs_jail
@pytest.mark.parametrize(
    "code, error",
    [
        ("import sys; print('why', file=sys.stderr); sys.exit(3)", "exited 3: why"),
        ("print('x' * 2000)", "more than 1000 bytes"),
        ("while True: print('x' * 2000)", "more than 1000 bytes"),
        ("import sys\nwhile True: print('x' * 2000, file=sys.stderr)", "more than"),
        ("open('big', 'w').write('x' * 2000)", "larger than 1000"),
    ],
)
def test_a_failed_jailed_run_raises(code: str, error: str) -> None:
    output = "big" if "'big'" in code else None
    ask = zc.command(
        _py(code), output=output, timeout=20, max_bytes=1000, jail=zc.Jail()
    )

    with pytest.raises((IoError, ResourceLimitError), match=error):
        ask("p")


_SPAWN = r"""
import subprocess, sys, time
subprocess.Popen(["sleep", sys.argv[1]], start_new_session=True)
print("done", flush=True)
time.sleep(float(sys.argv[2]))
"""


def _jails() -> list[object]:
    return [
        pytest.param((), marks=needs_jail, id="no-network"),
        pytest.param(("api.example.com",), marks=needs_network, id="allowlist"),
    ]


@pytest.mark.parametrize("hosts", _jails())
@pytest.mark.parametrize("end", ["exit", "timeout", "flood"])
def test_no_process_outlives_the_run(hosts: tuple, end: str) -> None:
    marker = _marker()
    code = _SPAWN + ("while True: print('x' * 999)\n" if end == "flood" else "")
    ask = zc.command(
        _py(code, marker, "30" if end == "timeout" else "0.5"),
        timeout=3 if end == "timeout" else 20,
        max_bytes=10_000,
        jail=zc.Jail(hosts=hosts),
    )
    try:
        if end == "exit":
            assert ask("p") == b"done\n"
        else:
            with pytest.raises(IoError, match="did not finish|more than"):
                ask("p")
        assert not _running(marker)
    finally:
        subprocess.run(["pkill", "-f", f"^sleep {marker}$"], check=False)


@needs_jail
def test_many_children_are_gone_when_the_run_returns() -> None:
    marker = _marker()
    code = (
        "import subprocess, sys\n"
        "for _ in range(400): subprocess.Popen(['sleep', sys.argv[1]])\n"
    )
    try:
        zc.command(_py(code, marker), jail=zc.Jail(), timeout=60)("p")
        assert not _running(marker)
    finally:
        subprocess.run(["pkill", "-f", f"^sleep {marker}$"], check=False)


_CALLER = """
import zai_core as zc
zc.command(["sh", "-c", "sleep {marker}"], jail=zc.Jail(hosts={hosts!r}))("p")
"""


@pytest.mark.parametrize("hosts", _jails())
def test_a_killed_caller_leaves_no_process_and_no_folder(
    tmp_path: Path, hosts: tuple
) -> None:
    marker = _marker()
    process = subprocess.Popen(
        [sys.executable, "-c", _CALLER.format(marker=marker, hosts=list(hosts))],
        env={**os.environ, "TMPDIR": str(tmp_path)},
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not _running(marker):
            assert process.poll() is None, "the caller exited early"
            assert time.monotonic() < deadline, "the command never started"
            time.sleep(0.05)
        process.kill()
        process.wait(timeout=10)

        deadline = time.monotonic() + 10
        while _running(marker) or list(tmp_path.glob("zai-core-jail-*")):
            assert time.monotonic() < deadline, list(tmp_path.iterdir())
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        subprocess.run(["pkill", "-f", f"^sleep {marker}$"], check=False)


_NET = r"""
import json, os, socket, sys
def attempt(run):
    try:
        return run()
    except OSError as exc:
        return "error: " + type(exc).__name__
def direct(host, port):
    socket.create_connection((host, port), 3).close()
    return "connected"
def through_proxy(host):
    address = os.environ["HTTPS_PROXY"].rsplit("/", 1)[1].split(":")
    with socket.create_connection((address[0], int(address[1])), 5) as sock:
        sock.sendall(f"CONNECT {host}:443 HTTP/1.1\r\n\r\nhi".encode())
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
    return data.decode()
port = int(sys.argv[1])
out = {"blocked": {
    "public_ip": attempt(lambda: direct("1.1.1.1", 443)),
    "host_loopback": attempt(lambda: direct("127.0.0.1", port)),
    "host_address": attempt(lambda: direct(sys.argv[2], port)),
    "name_lookup": attempt(lambda: str(socket.getaddrinfo("example.com", 443))),
}}
if "HTTPS_PROXY" in os.environ:
    out["listed"] = attempt(lambda: through_proxy("api.example.com"))
    out["unlisted"] = attempt(lambda: through_proxy("example.org"))
print(json.dumps(out))
"""


def _host_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))  # sends nothing
        except OSError:
            return "127.0.0.1"
        return sock.getsockname()[0]


def _network_from_inside(jail: zc.Jail) -> dict:
    with socket.create_server(("0.0.0.0", 0)) as host_service:
        port = str(host_service.getsockname()[1])
        seen = json.loads(zc.command(_py(_NET, port, _host_address()), jail=jail)("p"))
    reached = {k: v for k, v in seen["blocked"].items() if not v.startswith("error: ")}
    assert reached == {}
    return seen


@needs_jail
def test_the_network_is_closed_by_default() -> None:
    assert "listed" not in _network_from_inside(zc.Jail())


@needs_network
def test_only_the_listed_host_is_reachable(listed_host) -> None:  # noqa: F811
    seen = _network_from_inside(zc.Jail(hosts=["api.example.com"]))

    assert seen["listed"].endswith(ANSWER.decode())
    assert seen["unlisted"].startswith("HTTP/1.1 403")
    assert listed_host == ["api.example.com"]


@needs_network
def test_a_failed_run_names_the_refused_hosts(listed_host) -> None:  # noqa: F811
    code = _NET + "raise SystemExit(1)\n"
    ask = zc.command(
        _py(code, "9", "127.0.0.1"), jail=zc.Jail(hosts=["api.example.com"])
    )

    with pytest.raises(IoError, match="refused hosts: example.org:443"):
        ask("p")


_RELAYED = r"""
import json, os, urllib.request
request = urllib.request.Request(
    os.environ["ANTHROPIC_BASE_URL"] + "/v1/models?limit=1",
    headers={"Authorization": "Bearer " + os.environ["ANTHROPIC_AUTH_TOKEN"]},
)
status = urllib.request.urlopen(request, timeout=5).status
print(json.dumps({"status": status, "env": dict(os.environ)}))
"""


@needs_network
def test_a_credential_stays_on_the_host(tmp_path: Path, monkeypatch) -> None:
    upstream = FakeUpstream()
    monkeypatch.setattr(
        relay,
        "CredentialRelay",
        functools.partial(relay.CredentialRelay, _upstream=upstream.url),
    )
    key = tmp_path / "key"
    key.write_text(REAL_KEY + "\n")
    key.chmod(0o600)
    jail = zc.Jail(credential=CredentialSpec("anthropic-api-key", key))
    try:
        answer = zc.command(_py(_RELAYED), jail=jail)("p").decode()
    finally:
        upstream.close()

    assert json.loads(answer)["status"] == 200
    assert REAL_KEY not in answer
    (hit,) = upstream.requests
    assert hit["headers"]["x-api-key"] == REAL_KEY


_STUB = r"""
import sys
text = open("/workspace/inputs/source.txt").read().strip()
feedback = sys.stdin.read()
open("note.md", "w").write(text + (" (checked)" if "CHECKED" in feedback else ""))
"""


@needs_jail
def test_run_rejects_and_then_accepts_a_jailed_producer(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_text("hello\n")
    ask = zc.command(_py(_STUB), output="note.md", jail=zc.Jail(inputs=[source]))
    threads = threading.active_count()

    def says_checked(draft: zc.Draft) -> list[str]:
        return [] if "(checked)" in draft.text else ["CHECKED is missing"]

    result = zc.run(
        lambda attempt: ask(attempt.feedback),
        key="k",
        checks=[says_checked],
        store=tmp_path / "gate.db",
        save_to=tmp_path / "out.md",
    )

    assert (result.status, result.round) == ("passed", 2), str(result)
    assert (tmp_path / "out.md").read_text() == "hello (checked)"
    assert threading.active_count() <= threads


def test_the_jail_loads_only_when_used() -> None:
    code = (
        "import sys, zai_core as zc; zc.command(['true']); zc.Jail(); "
        "print([m for m in sys.modules if m.startswith('zai_core.sandbox')])"
    )

    found = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert found.stdout == "[]\n"
