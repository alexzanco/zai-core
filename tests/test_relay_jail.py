"""Credential relay wiring: policy, pasta argv, supervisor, and a real jail."""

from __future__ import annotations

import functools
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

import zai_core.sandbox.supervisor as supervisor
from test_relay import REAL_KEY, REAL_TOKEN, FakeUpstream  # noqa: F401
from test_supervisor import _broker, _execution_policy, _policy
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner, PolicyError
from zai_core.sandbox.relay import CredentialRelay, CredentialSpec, relay_env
from zai_core.sandbox.supervisor import (
    SupervisorError,
    SupervisorPolicy,
    run_supervised,
)

CANARY = "zai-core-canary-RELAY-5e6b"


def _relay_policy(tmp_path: Path, network_class: str = "egress", **kw):
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    base = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class=network_class,
        capability_names=frozenset(),
        max_broker_calls=1,
        max_result_bytes=1024,
        max_cumulative_result_bytes=1024,
        max_wall_time_s=20,
    )
    return replace(
        base,
        relay_port=45678,
        runtime_env=relay_env(45678, CANARY),
        **kw,
    )


def test_pasta_forwards_exactly_the_relay_port(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", "/bin/true")
    monkeypatch.setenv("ZAI_CORE_NFT_BIN", "/bin/true")
    staged = tmp_path / "in"
    staged.mkdir()
    policy = _relay_policy(tmp_path)
    argv = JailRunner().argv(
        ["/bin/true"], staged_inputs=staged, output_path=tmp_path, policy=policy
    )
    pasta_args = argv[: argv.index("--")]
    assert pasta_args[pasta_args.index("-T") + 1] == "45678"
    assert pasta_args[pasta_args.index("-t") + 1] == "none"
    assert not any(CANARY in part for part in argv), "secret must not be in argv"
    assert JailRunner().env(policy)["ANTHROPIC_AUTH_TOKEN"] == CANARY
    # Without a relay nothing is forwarded.
    plain = replace(policy, relay_port=None, runtime_env=())
    argv = JailRunner().argv(
        ["/bin/true"], staged_inputs=staged, output_path=tmp_path, policy=plain
    )
    assert argv[argv.index("-T") + 1] == "none"


@pytest.mark.parametrize("network_class", ["none", "host"])
def test_relay_refuses_none_and_host_networks(tmp_path, network_class):
    with pytest.raises(PolicyError, match="'egress'"):
        _relay_policy(tmp_path, network_class).validate()


@pytest.mark.parametrize(
    "name", ["CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY"]
)
def test_relay_refuses_a_real_credential_in_the_same_env(tmp_path, name):
    policy = _relay_policy(tmp_path)
    policy = replace(policy, runtime_env=(*policy.runtime_env, (name, REAL_KEY)))
    with pytest.raises(PolicyError, match=name):
        policy.validate()


def test_relay_env_must_point_at_the_relay(tmp_path):
    policy = _relay_policy(tmp_path)
    wrong = replace(policy, runtime_env=relay_env(1111, CANARY))
    with pytest.raises(PolicyError, match="ANTHROPIC_BASE_URL"):
        wrong.validate()
    with pytest.raises(PolicyError, match="relay port"):
        replace(policy, relay_port=22).validate()


def _policy_file(tmp_path: Path, **extra: object) -> SupervisorPolicy:
    from test_supervisor import _policy_base

    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**_policy_base(tmp_path), **extra}))
    return SupervisorPolicy.from_file(path)


def test_policy_credential_parses_and_validates(tmp_path):
    cred = {"kind": "claude-setup-token", "path": "/k"}
    parsed = _policy_file(tmp_path, net=True, credential=cred)
    assert parsed.credential == CredentialSpec("claude-setup-token", Path("/k"))
    with pytest.raises(SupervisorError, match="credential"):
        _policy_file(tmp_path, net=True, credential={"kind": "x", "path": "/k"})


@pytest.mark.parametrize("net", [False, "host"])
def test_supervisor_refuses_credential_without_egress(tmp_path, net):
    policy = _policy_file(
        tmp_path, net=net, credential={"kind": "anthropic-api-key", "path": "/k"}
    )
    with pytest.raises(SupervisorError, match="egress"):
        run_supervised(policy, ["/bin/true"], broker_factory=_broker)


def test_supervisor_refuses_pass_env_of_a_real_credential(tmp_path):
    policy = _policy_file(
        tmp_path, net=True, credential={"kind": "claude-setup-token", "path": "/k"}
    )
    with pytest.raises(SupervisorError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        run_supervised(
            policy,
            ["/bin/true"],
            broker_factory=_broker,
            pass_env=["CLAUDE_CODE_OAUTH_TOKEN"],
        )


def test_supervisor_fails_closed_on_a_bad_credential_file(tmp_path):
    key = tmp_path / "key"
    key.write_text(REAL_KEY)
    key.chmod(0o644)
    base = _policy(tmp_path)
    policy = replace(
        base,
        execution_policy=_execution_policy(
            base.packet, base.rw_output, network_class="egress"
        ),
        credential=CredentialSpec("anthropic-api-key", key),
    )
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    result = run_supervised(
        policy, ["/bin/true"], broker_factory=_broker, capture_root=capture
    )
    assert result.status == "SANDBOX_FAIL_CLOSED"
    assert "group/other" in result.stderr
    assert REAL_KEY not in result.stderr


def _jail_available() -> bool:
    if not (shutil.which("pasta") and shutil.which("bwrap")):
        return False
    if not shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin"):
        return False
    probe = subprocess.run(
        [
            "bwrap",
            "--unshare-user",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "/usr/bin/true",
        ],
        capture_output=True,
    )
    return probe.returncode == 0


_AUTHOR = r"""
import json, os, urllib.request, urllib.error
out = {"env": sorted(os.environ)}
NEEDLE = "canary-" + "REAL"  # not literal: this script is in /proc/*/cmdline
base = os.environ["ANTHROPIC_BASE_URL"]
def call(token):
    req = urllib.request.Request(base + "/v1/models?limit=1")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        return urllib.request.urlopen(req, timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__
out["no_secret"] = call(None)
out["with_secret"] = call(os.environ["ANTHROPIC_AUTH_TOKEN"])
# Any other host-loopback port must stay unreachable.
import socket
port = int(base.rsplit(":", 1)[1])
other = []
for p in (port + 1, port - 1):
    try:
        socket.create_connection(("127.0.0.1", p), timeout=1).close()
        other.append(p)
    except OSError:
        pass
out["other_ports_reachable"] = other
leaks = [k for k, v in os.environ.items() if v and (NEEDLE in v)]
out["real_in_env"] = leaks
hits = []
for root in (os.environ["HOME"], "/workspace", "/tmp", "/run"):
    for dp, _d, fs in os.walk(root):
        for f in fs:
            try:
                path = os.path.join(dp, f)
                if NEEDLE in open(path, errors="ignore").read(65536):
                    hits.append(os.path.join(dp, f))
            except OSError:
                pass
out["real_in_files"] = hits
for pid in filter(str.isdigit, os.listdir("/proc")):
    for name in ("environ", "cmdline"):
        try:
            if NEEDLE.encode() in open(f"/proc/{pid}/{name}", "rb").read():
                hits.append(f"/proc/{pid}/{name}")
        except OSError:
            pass
out["real_in_files"] = hits
open("/workspace/output/result.json", "w").write(json.dumps(out))
"""


@pytest.mark.skipif(not _jail_available(), reason="needs bwrap, pasta, nft, userns")
@pytest.mark.parametrize(
    ("kind", "secret"),
    [("anthropic-api-key", REAL_KEY), ("claude-setup-token", REAL_TOKEN)],
)
def test_real_jail_reaches_only_the_relay_and_holds_no_credential(
    tmp_path, monkeypatch, kind, secret
):
    upstream = FakeUpstream()
    monkeypatch.setattr(
        supervisor,
        "CredentialRelay",
        functools.partial(CredentialRelay, _upstream=upstream.url),
    )
    cred = tmp_path / "cred"
    cred.write_text(secret + "\n")
    cred.chmod(0o600)
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    base = _policy(tmp_path)
    policy = replace(
        base,
        execution_policy=_execution_policy(
            base.packet, base.rw_output, network_class="egress"
        ),
        credential=CredentialSpec(kind, cred),
    )
    try:
        result = run_supervised(
            policy,
            ["/usr/bin/python3", "-c", _AUTHOR],
            broker_factory=_broker,
            capture_root=capture,
        )
    finally:
        upstream.close()
    assert result.status == "ok", result.stdout + result.stderr
    seen = json.loads((tmp_path / "output" / "result.json").read_text())
    assert seen["no_secret"] == 403
    assert seen["with_secret"] == 200
    assert seen["other_ports_reachable"] == []
    assert seen["real_in_env"] == [] and seen["real_in_files"] == []
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in seen["env"]
    assert "ANTHROPIC_API_KEY" not in seen["env"]
    (hit,) = upstream.requests  # only the authorised call reached the upstream
    headers = hit["headers"]
    if kind == "anthropic-api-key":
        assert headers["x-api-key"] == secret
    else:
        assert headers["authorization"] == f"Bearer {secret}"
    assert secret not in result.stdout + result.stderr
