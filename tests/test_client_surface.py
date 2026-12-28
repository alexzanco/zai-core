"""Regression for rehearsal steps 28/32/34: the mounted client is stage-scoped.

In the 2026-08-06 discovery rehearsal the author ran `brokerctl --help` and saw all
seven capability verbs — three of them belonging to the curate stage it did not
hold — then `cat`ed the client twice and read the whole wire protocol. The client
is readable by design; what it must never contain is another stage's vocabulary.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from zai_core.sandbox import client
from zai_core.sandbox.broker import Arg, BrokerContext, CapabilityBroker, CapabilitySpec
from zai_core.sandbox.broker_results import BrokerResult
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.jail import AgentExecutionPolicy

DISCOVERY_CAPABILITIES = frozenset(
    {"site.inspect", "site.discover", "gate.run", "gate.report"}
)
CURATION_CAPABILITIES = frozenset(
    {"source.fetch", "source.get-slice", "gate.run-deterministic"}
)
DISCOVERY_COMMANDS = ("site-inspect", "site-discover", "gate-run", "gate-report")
CURATION_COMMANDS = ("fetch-source", "get-source-slice", "run-gate")


class _Pages(BrokerResult):
    urls: list[str]


DECLARATIONS = (
    CapabilitySpec(
        "site.inspect",
        (Arg("url", str, positional=True),),
        command="site-inspect",
        result=_Pages,
    ),
    CapabilitySpec(
        "site.discover",
        (Arg("url", str, positional=True), Arg("limit", int, required=True)),
        command="site-discover",
        result=_Pages,
    ),
)


def _help(tmp_path: Path, names: frozenset[str]) -> str:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=names,
        max_broker_calls=1,
        max_result_bytes=4096,
        max_cumulative_result_bytes=4096,
        max_wall_time_s=10,
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run", "stage", "external", frozenset(), policy.output_path
        ),
        policy=policy,
        declarations=DECLARATIONS,
        capabilities={name: lambda **_args: {} for name in names},
    )
    stop = threading.Event()
    with BrokerServer(broker, tmp_path / "broker.sock") as server:
        worker = threading.Thread(target=server.serve_until, args=(stop,))
        worker.start()
        env = os.environ | {"ZAI_CORE_BROKER_SOCKET": str(server.socket_path)}
        result = subprocess.run(
            [sys.executable, str(client.__file__), "--help"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        stop.set()
        worker.join(timeout=1)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_help_exposes_only_discovery_capabilities(tmp_path: Path) -> None:
    output = _help(tmp_path, DISCOVERY_CAPABILITIES)
    assert all(name in output for name in DISCOVERY_COMMANDS)
    assert all(name not in output for name in CURATION_COMMANDS)


def test_help_exposes_only_curation_capabilities(tmp_path: Path) -> None:
    output = _help(tmp_path, CURATION_CAPABILITIES)
    assert all(name in output for name in CURATION_COMMANDS)
    assert all(name not in output for name in DISCOVERY_COMMANDS)


def test_client_source_has_no_cross_stage_capability_vocabulary() -> None:
    source = Path(client.__file__).read_text(encoding="utf-8")
    vocabulary = sorted(DISCOVERY_CAPABILITIES | CURATION_CAPABILITIES)
    assert not any(name in source for name in vocabulary)


def test_a_description_that_overruns_the_result_cap_names_its_real_reason(
    tmp_path: Path,
) -> None:
    """A too-small `max_result_bytes` must not read as a malformed description.

    `describe` shares the policy's result-byte cap: `BrokerServer._write_json`
    replaces any oversized payload with a refusal. Reporting that as "invalid
    capability description" would send the author hunting for the wrong fault —
    the same class of opaque error that cost the 2026-08-06 curate author 22
    minutes over one bad `--kind`.
    """
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=DISCOVERY_CAPABILITIES,
        max_broker_calls=1,
        max_result_bytes=64,
        max_cumulative_result_bytes=64,
        max_wall_time_s=10,
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run", "stage", "external", frozenset(), policy.output_path
        ),
        policy=policy,
        declarations=DECLARATIONS,
        capabilities={name: lambda **_args: {} for name in DISCOVERY_CAPABILITIES},
    )
    stop = threading.Event()
    with BrokerServer(broker, tmp_path / "broker.sock") as server:
        worker = threading.Thread(target=server.serve_until, args=(stop,))
        worker.start()
        env = os.environ | {"ZAI_CORE_BROKER_SOCKET": str(server.socket_path)}
        result = subprocess.run(
            [sys.executable, str(client.__file__), "site-inspect", "https://a.test"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        stop.set()
        worker.join(timeout=1)

    assert result.returncode == 3
    assert "byte budget" in result.stderr
    assert "invalid capability description" not in result.stderr


def test_production_result_caps_leave_room_for_the_full_description() -> None:
    """The smallest shipped cap must still fit the largest granted surface."""
    from zai_core.sandbox.broker import CAPABILITY_ARGUMENTS

    every_capability = sorted(CAPABILITY_ARGUMENTS)
    encoded = len(
        json.dumps(
            {
                "ok": True,
                "result": {
                    "capabilities": [
                        {
                            "name": capability,
                            "command": capability.replace(".", "-"),
                            "arguments": [
                                argument.describe()
                                for argument in CAPABILITY_ARGUMENTS[capability]
                            ],
                        }
                        for capability in every_capability
                    ]
                },
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    # Consumers ship result caps of 16_384 and 32_768.
    assert encoded < 16_384, (
        "the describe envelope no longer fits the smallest shipped result cap; "
        f"needs {encoded} bytes"
    )
