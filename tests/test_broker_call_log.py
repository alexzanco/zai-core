"""The broker's optional call log (REV-P1-021)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from zai_core.sandbox.broker import BrokerContext, BrokerDenied, CapabilityBroker
from zai_core.sandbox.jail import AgentExecutionPolicy


def _broker(tmp_path: Path, **extra: object) -> CapabilityBroker:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset({"gate.run-deterministic"}),
        max_broker_calls=4,
        max_result_bytes=128,
        max_cumulative_result_bytes=256,
        max_wall_time_s=10,
    )

    def gate() -> dict[str, object]:
        return {"verdict": "green"}

    return CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="curate:ext-1",
            external_id="ext-1",
            source_ids=frozenset(),
            output_path=policy.output_path,
        ),
        policy=dataclasses.replace(policy),
        capabilities={"gate.run-deterministic": gate},
        **extra,  # type: ignore[arg-type]
    )


def _call(name: str) -> dict[str, object]:
    return {"name": name, "arguments": {"external_id": "ext-1", "run_id": "run-1"}}


def test_every_request_is_logged_with_its_outcome(tmp_path: Path) -> None:
    entries: list[dict[str, object]] = []
    broker = _broker(tmp_path, call_log=entries.append)

    broker.dispatch(_call("gate.run-deterministic"))
    with pytest.raises(BrokerDenied):
        broker.dispatch(_call("source.fetch"))

    assert [(e["capability"], e["ok"]) for e in entries] == [
        ("gate.run-deterministic", True),
        ("source.fetch", False),
    ]
    assert entries[0]["runId"] == "run-1" and entries[0]["externalId"] == "ext-1"
    assert entries[0]["arguments"] == _call("x")["arguments"]
    assert entries[0]["at"] and "error" not in entries[0]
    assert "not allowed by policy" in str(entries[1]["error"])


def test_a_failing_log_does_not_fail_the_call(tmp_path: Path) -> None:
    def broken(_entry: object) -> None:
        raise OSError("disk full")

    broker = _broker(tmp_path, call_log=broken)

    with pytest.warns(RuntimeWarning, match="call log"):
        assert broker.dispatch(_call("gate.run-deterministic")) == {"verdict": "green"}
