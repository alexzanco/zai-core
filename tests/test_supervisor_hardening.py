"""Regression tests for the hardened supervisor and jail."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from test_supervisor import (
    _agy_capture,
    _agy_policy,
    _beat_command,
    _broker,
    _direct_agy_runner,
    _egress_run_policy,
    _execution_policy,
    _kill_strays,
    _needs_egress,
    _pids_with,
    _policy,
    _policy_base,
)
from zai_core.sandbox import supervisor
from zai_core.sandbox.jail import JailRunner, PolicyError
from zai_core.sandbox.supervisor import (
    SupervisorError,
    SupervisorPolicy,
    run_supervised,
)

_TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token"


@pytest.fixture(autouse=True)
def _private_runtime(monkeypatch) -> Iterator[None]:
    """Keep seed records out of the real runtime folder."""
    # Short: the broker socket below it must fit in AF_UNIX.
    with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
        yield


def _load(tmp_path: Path, **changes: object) -> SupervisorPolicy:
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**_policy_base(tmp_path), **changes}))
    return SupervisorPolicy.from_file(path)


@pytest.mark.parametrize("name", ["run_id", "stage", "item_key"])
@pytest.mark.parametrize("value", ["../../escaped", "a/b", "..", ".", "a\nb", "a\\b"])
def test_identity_that_is_not_a_path_segment_is_refused(
    tmp_path: Path, name: str, value: str
) -> None:
    with pytest.raises(SupervisorError, match=name):
        _load(tmp_path, **{name: value})
    with pytest.raises(SupervisorError, match=name):
        run_supervised(
            replace(_policy(tmp_path), **{name: value}),
            ["true"],
            broker_factory=_broker,
        )


@pytest.mark.parametrize(
    "value", ["__singleton__", "discover:run_1", "ext_0123abcd", "a-slug.de"]
)
def test_stored_item_key_shapes_are_accepted(tmp_path: Path, value: str) -> None:
    assert _load(tmp_path, item_key=value).item_key == value


def test_rw_output_outside_the_packet_folder_needs_a_declared_root(
    tmp_path: Path,
) -> None:
    other = tmp_path.parent / f"{tmp_path.name}-other"
    with pytest.raises(SupervisorError, match="output_root"):
        _load(tmp_path, rw_output=str(other / "out"))
    with pytest.raises(SupervisorError, match="output_root"):
        _load(tmp_path, rw_output=str(tmp_path))
    policy = _load(tmp_path, rw_output=str(other / "out"), output_root=str(other))
    assert policy.rw_output == (other / "out").resolve()


@pytest.mark.parametrize("where", ["home", "above", "ssh", "system", "project"])
def test_policy_refuses_a_broad_output_path(
    tmp_path: Path, monkeypatch, where: str
) -> None:
    home = tmp_path / "users" / "me"
    (home / ".ssh").mkdir(parents=True)
    (tmp_path / "project" / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    output = {
        "home": home,
        "above": home.parent,
        "ssh": home / ".ssh",
        "system": Path("/etc/zai"),
        "project": tmp_path / "project",
    }[where]
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    with pytest.raises(PolicyError, match="refusing output path"):
        _execution_policy(packet, output).validate()


def test_host_network_needs_an_explicit_opt_in(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="abstract unix sockets"):
        _load(tmp_path, net="host").execution_policy.validate()
    allowed = _load(tmp_path, net="host", allow_host_network=True)
    allowed.execution_policy.validate()
    with pytest.raises(SupervisorError, match="allow_host_network"):
        _load(tmp_path, net="host", allow_host_network="yes")


def test_seeded_login_is_in_the_capture_root_only_while_running(
    tmp_path: Path,
) -> None:
    source = tmp_path / "host-token"
    source.write_text("canary")
    capture, _ = _agy_capture(tmp_path)
    policy = _agy_policy(tmp_path)
    app = "author-home/.gemini/antigravity-cli"
    seen = tmp_path / "seen"
    script = tmp_path / "agent.py"
    script.write_text(
        "from pathlib import Path\n"
        f"app=Path({str(capture / app)!r})\n"
        f"Path({str(seen)!r}).write_text((app/'antigravity-oauth-token').read_text())\n"
        # agy 1.6 rewrites the login under longer names.
        "(app/'antigravity-oauth-token-unified').write_text('canary')\n"
        "(app/'antigravity-oauth-token-unified-session').write_text('')\n"
    )
    for reuse in (False, True):
        seen.unlink(missing_ok=True)
        result = run_supervised(
            policy,
            [str(script)],
            broker_factory=_broker,
            runner=_direct_agy_runner(),
            capture_root=capture,
            seed_files=() if reuse else (f"{source}:{_TOKEN}",),
            reuse_capture_root=reuse,
        )
        assert result.status == "ok", result.stderr
        assert seen.read_text() == "canary"
        assert list((capture / app).glob("*oauth*")) == []


def test_seeded_login_is_removed_when_the_run_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "host-token"
    source.write_text("canary")
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    result = run_supervised(
        _agy_policy(tmp_path),
        ["true"],
        capture_root=capture,
        seed_files=(f"{source}:{_TOKEN}",),
    )
    assert result.status == "SANDBOX_FAIL_CLOSED"  # no broker factory
    assert not (capture / "author-home" / _TOKEN).exists()


def test_a_link_planted_by_the_author_is_not_followed(tmp_path: Path) -> None:
    source = tmp_path / "host-token"
    source.write_text("canary")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "antigravity-oauth-token").write_text("host login")
    capture, _ = _agy_capture(tmp_path)
    app = capture / "author-home/.gemini/antigravity-cli"
    script = tmp_path / "agent.py"
    script.write_text(
        "import shutil,os\n"
        f"shutil.rmtree({str(app)!r}); os.symlink({str(victim)!r}, {str(app)!r})\n"
    )
    policy = _agy_policy(tmp_path)
    options = dict(
        broker_factory=_broker, runner=_direct_agy_runner(), capture_root=capture
    )
    run_supervised(policy, [str(script)], seed_files=(f"{source}:{_TOKEN}",), **options)
    assert (victim / "antigravity-oauth-token").read_text() == "host login"
    with pytest.raises(SupervisorError, match="seeded files"):
        run_supervised(policy, ["true"], reuse_capture_root=True, **options)
    assert (victim / "antigravity-oauth-token").read_text() == "host login"


def test_a_failed_setup_leaves_no_runtime_folder(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    with pytest.raises(SupervisorError, match="capture root"):
        run_supervised(
            _agy_policy(tmp_path),
            ["true"],
            broker_factory=_broker,
            capture_root=tmp_path / "missing",
        )
    assert list((runtime / "zai-core").iterdir()) == []


@pytest.mark.parametrize("text", ['{"run_id":1}', "not json", "[]", b"\xff"])
def test_a_bad_policy_is_a_status_line_and_exit_120(
    tmp_path: Path, capsys, text
) -> None:
    path = tmp_path / "policy.json"
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    code = supervisor.supervisor_main(
        _broker, argv=["run", "--policy", str(path), "--", "true"], prog="my-jail"
    )
    assert code == 120
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "SANDBOX_FAIL_CLOSED"
    assert "my-jail:" in captured.err


@pytest.mark.parametrize(
    ("engine", "name", "watched"),
    [
        ("agy", "renamed-cli", True),
        ("claude", "agy", False),
        (None, "renamed-cli", False),
    ],
)
def test_the_policy_engine_decides_stall_detection(
    tmp_path: Path, engine: str | None, name: str, watched: bool
) -> None:
    capture, _ = _agy_capture(tmp_path)
    program = tmp_path / name
    program.write_text("")
    options: dict[str, object] = {}

    class Recording(type(_direct_agy_runner())):
        def run(self, command, **kwargs):  # type: ignore[override]
            options.update(kwargs)
            return super().run(command, **kwargs)

    run_supervised(
        replace(_agy_policy(tmp_path), engine=engine),
        [str(program), "--print", "x"],
        broker_factory=_broker,
        runner=Recording(executable=sys.executable),
        capture_root=capture,
    )
    assert ("turn_complete" in options) is watched


@pytest.mark.parametrize("command", [["agy", "--print", "x"], ["/opt/bin/agy"]])
def test_agy_without_the_engine_key_is_refused(tmp_path: Path, command) -> None:
    with pytest.raises(SupervisorError, match="engine: agy"):
        run_supervised(
            replace(_agy_policy(tmp_path), engine=None),
            command,
            broker_factory=_broker,
        )


def test_an_unknown_engine_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SupervisorError, match="engine"):
        _load(tmp_path, engine="gemini")


def test_networked_jail_gets_its_own_hosts_file(tmp_path: Path) -> None:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = replace(_execution_policy(packet, tmp_path / "out", network_class="host"))
    result = JailRunner().run(
        ["/bin/cat", "/etc/hosts"], input_paths=(packet,), policy=policy
    )
    assert result.returncode == 0, result.stderr
    names = {name for line in result.stdout.splitlines() for name in line.split()[1:]}
    assert "localhost" in names
    assert names <= {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        os.uname().nodename,
    }


def _parent(pid: int) -> int:
    fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    return int(fields[1])


@_needs_egress
@pytest.mark.parametrize("network_class", ["egress", "allowlist"])
@pytest.mark.parametrize("victim", ["supervisor", "pasta", "group"])
def test_the_jail_dies_with_pasta_or_the_supervisor(
    tmp_path: Path, victim: str, network_class: str
) -> None:
    policy = _egress_run_policy(tmp_path, wall_s=60).execution_policy
    command = _beat_command(tmp_path)
    beat = policy.output_path / "beat"
    code = f"""
from pathlib import Path
from zai_core.sandbox.host_proxy import proxy_env
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner
allowlist = {{}} if {network_class!r} == "egress" else dict(
    allowed_hosts=("api.example.com",), proxy_port=45679, runtime_env=proxy_env(45679)
)
packet = Path({str(policy.allowed_inputs[0])!r})
policy = AgentExecutionPolicy(
    (packet,), Path({str(policy.output_path)!r}), {network_class!r}, frozenset(),
    1, 1, 1, 60,
    **allowlist
)
JailRunner().run({command!r}, input_paths=(packet,), policy=policy)
"""
    # Its own group, but only the one process is killed.
    process = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while not beat.exists():
            assert process.poll() is None, "supervisor exited early"
            assert time.monotonic() < deadline, "the author never started"
            time.sleep(0.05)
        if victim == "supervisor":
            process.kill()
        elif victim == "group":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            pasta = [
                pid
                for pid in _pids_with(command[-1])
                if Path(f"/proc/{pid}/comm").read_text().startswith("pasta")
            ]
            assert len(pasta) == 1
            os.kill(pasta[0], signal.SIGKILL)
        process.wait(timeout=20)
        time.sleep(1)
        size = beat.stat().st_size
        time.sleep(0.5)
        assert beat.stat().st_size == size, "the author kept writing"
        assert _pids_with(command[-1]) == []
    finally:
        process.kill()
        _kill_strays(command[-1])
