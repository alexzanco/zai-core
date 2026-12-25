"""Brokered results reach the author only through closed, declared models."""

import json
from pathlib import Path
from typing import Any

import pytest

from zai_core.sandbox import (
    Arg,
    BrokerResult,
    CapabilitySpec,
    GateFeedback,
    GateReportFeedback,
    gate_feedback,
    report_feedback,
)
from zai_core.sandbox.broker import BrokerContext, BrokerDenied, CapabilityBroker
from zai_core.sandbox.broker_results import (
    BUILTIN_RESULTS,
    closed_schema_violations,
    gate_feedback,
    report_feedback,
)
from zai_core.sandbox.jail import AgentExecutionPolicy

# Broker URL checks resolve names; answer them without the network.
pytestmark = pytest.mark.usefixtures("fake_dns")

HASH = "sha256:" + "a" * 64


def _broker(
    tmp_path: Path,
    capabilities: dict[str, Any],
    declarations: tuple[CapabilitySpec, ...] = (),
) -> CapabilityBroker:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    policy = AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        tool_names=frozenset(capabilities),
        max_tool_calls=10,
        max_result_bytes=4096,
        max_cumulative_result_bytes=8192,
        max_wall_time_s=10,
    )
    return CapabilityBroker(
        context=BrokerContext(
            "run-1", "curate:ext-1", "ext-1", frozenset({"1"}), policy.output_path
        ),
        policy=policy,
        capabilities=capabilities,
        declarations=declarations,
    )


def _call(broker: CapabilityBroker, name: str, **arguments: object) -> dict:
    return broker.dispatch({"name": name, "arguments": arguments})


def _report(**overrides: object) -> dict[str, object]:
    return {
        "contractVersion": "zai-verdict.v1",
        "module": "ru-test",
        "stage": "curate",
        "runId": "run-1",
        "attempt": 2,
        "artifactPath": "/home/operator/projects/consumer/work/run-1/entity.json",
        "artifactHash": HASH,
        "createdAt": "2026-12-10T12:00:00+00:00",
        "verdict": "red",
        "checks": [
            {"id": "schema", "kind": "deterministic", "status": "pass", "reasons": []},
            {
                "id": "evidence",
                "kind": "deterministic",
                "status": "fail",
                "reasons": [
                    {
                        "code": "EXCERPT_NOT_VERBATIM",
                        "message": "Excerpt is not in source 1.",
                        "path": "/evidence/0",
                    }
                ],
                "durationMs": 4,
            },
            {
                "id": "source-honesty",
                "kind": "llm",
                "status": "skipped",
                "reasons": [],
                "judge": {"inputManifest": {"path": "/home/operator/x"}},
            },
        ],
        **overrides,
    }


def test_builtin_result_models_are_closed_all_the_way_down() -> None:
    for name, model in BUILTIN_RESULTS.items():
        assert closed_schema_violations(model) == [], name


def test_a_widened_consumer_result_is_denied_without_echoing_its_values(
    tmp_path: Path,
) -> None:
    broker = _broker(
        tmp_path,
        {
            "source.fetch": lambda url, kind: {
                "id": 7,
                "url": url,
                "raw_path": "/home/operator/projects/consumer/data/raw/7.html",
            },
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "x",
                "truncated": False,
            },
        },
    )
    with pytest.raises(BrokerDenied) as denied:
        _call(broker, "source.fetch", url="https://example.test", kind="page")
    message = str(denied.value)
    assert "raw_path: extra_forbidden" in message
    assert "/home/operator" not in message
    # The refused result neither registered its source nor spent byte budget.
    assert broker.budget_remaining()["bytes"] == 8192
    with pytest.raises(BrokerDenied, match="does not belong"):
        _call(broker, "source.get-slice", source_id="7", offset=0, limit=10)


def test_a_wrongly_typed_result_is_denied(tmp_path: Path) -> None:
    broker = _broker(
        tmp_path,
        {
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": None,
                "truncated": False,
            }
        },
    )
    with pytest.raises(BrokerDenied, match="text: string_type"):
        _call(broker, "source.get-slice", source_id="1", offset=0, limit=10)


def test_only_source_fetch_registers_a_readable_source(tmp_path: Path) -> None:
    class Listing(BrokerResult):
        id: str

    broker = _broker(
        tmp_path,
        {
            "page.list": lambda: {"id": "8"},
            "source.fetch": lambda url, kind: {"id": 9, "url": url},
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "x",
                "truncated": False,
            },
        },
        declarations=(CapabilitySpec("page.list", result=Listing),),
    )
    assert _call(broker, "page.list") == {"id": "8"}
    with pytest.raises(BrokerDenied, match="does not belong"):
        _call(broker, "source.get-slice", source_id="8", offset=0, limit=1)
    assert _call(broker, "source.fetch", url="https://example.test", kind="page") == {
        "id": 9,
        "url": "https://example.test",
    }
    assert _call(broker, "source.get-slice", source_id="9", offset=0, limit=1)[
        "text"
    ] == ("x")


def test_unset_optional_keys_are_not_added_to_the_delivered_result(
    tmp_path: Path,
) -> None:
    broker = _broker(
        tmp_path,
        {"source.fetch": lambda url, kind: {"id": 3, "url": url, "title": None}},
    )
    assert _call(broker, "source.fetch", url="https://example.test", kind="page") == {
        "id": 3,
        "url": "https://example.test",
        "title": None,
    }


def test_gate_results_must_be_author_feedback_not_the_full_report(
    tmp_path: Path,
) -> None:
    full = _broker(tmp_path, {"gate.run-deterministic": _report})
    with pytest.raises(BrokerDenied, match="extra_forbidden"):
        _call(full, "gate.run-deterministic")

    trimmed = _broker(
        tmp_path, {"gate.run-deterministic": lambda: gate_feedback(_report())}
    )
    assert _call(trimmed, "gate.run-deterministic") == {
        "verdict": "red",
        "attempt": 2,
        "artifactHash": HASH,
        "failing": [
            {
                "id": "evidence",
                "status": "fail",
                "reasons": [
                    {
                        "code": "EXCERPT_NOT_VERBATIM",
                        "message": "Excerpt is not in source 1.",
                        "path": "/evidence/0",
                    }
                ],
            }
        ],
        "passed": 1,
        "skipped": ["source-honesty"],
    }


def test_gate_feedback_keeps_the_verdict_of_a_report_without_checks() -> None:
    assert GateFeedback.model_validate(gate_feedback({"verdict": "error"})).verdict == (
        "error"
    )


def test_report_feedback_drops_the_host_artifact_path() -> None:
    stage_report = {
        "stage": "curate",
        "artifactPath": "/home/operator/projects/consumer/work/run-1/entity.json",
        "artifactExists": True,
        "artifactHash": HASH,
        "verdicts": [_report()],
        "verdictLineage": [
            {
                "artifactHash": HASH,
                "verdict": "red",
                "createdAt": "2026-12-10T12:00:00+00:00",
                "reasons": [{"code": "EXCERPT_NOT_VERBATIM", "message": "Not there."}],
            }
        ],
    }
    projected = GateReportFeedback.model_validate(report_feedback(stage_report))
    dumped = projected.model_dump_json()
    assert "/home/operator" not in dumped
    assert projected.verdicts[0].failing[0].id == "evidence"


@pytest.mark.parametrize(
    "fields",
    [
        {"payload": (dict[str, str], ...)},
        {"payload": (Any, ...)},
        {"payload": (list, ...)},
    ],
)
def test_a_declared_result_model_must_be_closed(fields: dict[str, Any]) -> None:
    from pydantic import create_model

    model = create_model("Open", __base__=BrokerResult, **fields)
    with pytest.raises(ValueError, match="result model is not closed"):
        CapabilitySpec("page.list", result=model)


def test_a_model_that_allows_extra_keys_is_refused() -> None:
    from pydantic import BaseModel, ConfigDict

    class Permissive(BaseModel):
        model_config = ConfigDict(extra="allow")
        url: str

    with pytest.raises(ValueError, match="open object"):
        CapabilitySpec("page.list", result=Permissive)


def test_a_declaration_needs_a_result_model() -> None:
    with pytest.raises(TypeError):
        CapabilitySpec("page.list", (Arg("url", str),))  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="pydantic model"):
        CapabilitySpec("page.list", result=dict)  # type: ignore[arg-type]


def test_author_gets_check_id_and_error_type_not_exception_text() -> None:
    secret = "/home/someone/private-store/missing.txt"
    raised = {
        "code": "CHECK_EXECUTION_ERROR",
        "message": f"Check 'cites' raised FileNotFoundError: no such file: {secret}",
    }
    judged = {
        "code": "JUDGE_EXECUTION_ERROR",
        "message": f"Could not prepare judge input: {secret}",
    }
    checks = [
        {"id": "cites", "status": "error", "reasons": [raised]},
        {"id": "honesty", "status": "error", "reasons": [judged]},
    ]
    feedback = gate_feedback({"verdict": "error", "checks": checks})
    report = report_feedback(
        {
            "stage": "s",
            "artifactExists": True,
            "verdicts": [{"verdict": "error", "checks": checks}],
            "verdictLineage": [
                {
                    "artifactHash": "sha256:x",
                    "verdict": "error",
                    "createdAt": "now",
                    "reasons": [raised, judged],
                }
            ],
        }
    )
    assert secret not in json.dumps([feedback, report])
    assert [item["reasons"][0]["message"] for item in feedback["failing"]] == [
        "Check 'cites' raised FileNotFoundError.",
        "Check 'honesty' could not run (JUDGE_EXECUTION_ERROR).",
    ]
    assert [r["message"] for r in report["verdictLineage"][0]["reasons"]] == [
        "Check 'cites' raised FileNotFoundError.",
        "A check could not run (JUDGE_EXECUTION_ERROR).",
    ]
    # The stored report keeps the full text for the operator.
    assert secret in raised["message"]
