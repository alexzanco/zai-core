from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from pydantic import BaseModel

import zai_core.cli.module as module
from zai_core.cli.module import ModuleCapability, StageAdapter, StageBinding
from zai_core.errors import (
    FetchQualityError,
    GateRefusedError,
    IoError,
    ValidationError,
    ZaiCoreError,
)
from zai_core.state.runtime import StageEvaluationResult


class Config(BaseModel):
    pass


class Adapter:
    module = "fixture"
    workflow = "fixture-workflow"

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(":memory:")
        try:
            yield connection
        finally:
            connection.close()

    def resolve_run_id(self, *, stage: str, run_id: str | None, item_key: str) -> str:
        return run_id or f"manual-{item_key}"

    def bind(
        self, *, conn: sqlite3.Connection, stage: str, run_id: str, item_key: str
    ) -> StageBinding:
        return StageBinding(Path("/tmp/artifact"), ())


class FakeRuntime:
    verdict = "green"

    def __init__(self, _connection: sqlite3.Connection) -> None:
        pass

    def evaluate(self, request):
        assert request.run_id == "manual-__singleton__"
        assert request.stage == "curate"
        return StageEvaluationResult(self.verdict, {"verdict": self.verdict}, False)

    def report(self, **_kwargs):
        class Report:
            def as_dict(self):
                return {"verdicts": []}

        return Report()


def _capability() -> ModuleCapability:
    capability = ModuleCapability("fixture", config=Config, stages=("curate",))
    capability.dependency(StageAdapter, lambda _binding: Adapter())
    return capability


def _invoke(capability: ModuleCapability, args: list[str]) -> tuple[int, dict]:
    result = capability.cli().invoke([*args, "--json"])
    return result.exit_code, json.loads(result.stdout or result.stderr)


def test_gate_run_maps_green_and_red_to_declared_outcomes(monkeypatch) -> None:
    monkeypatch.setattr(module, "StageRuntime", FakeRuntime)
    capability = _capability()

    FakeRuntime.verdict = "green"
    green_code, green = _invoke(capability, ["gate", "run", "--stage", "curate"])
    FakeRuntime.verdict = "red"
    red_code, red = _invoke(capability, ["gate", "run", "--stage", "curate"])

    assert green_code == 0
    assert green["status"] == "ok"
    assert red_code == 1
    assert red["ok"] is True
    assert red["status"] == "red"


def test_gate_run_maps_error_to_vendor_failure(monkeypatch) -> None:
    monkeypatch.setattr(module, "StageRuntime", FakeRuntime)
    FakeRuntime.verdict = "error"

    code, payload = _invoke(_capability(), ["gate", "run", "--stage", "curate"])

    assert code == 9
    assert payload["error"]["code"] == "vendor_error"


class ExplainedErrorRuntime(FakeRuntime):
    """An errored verdict as the runtime really shapes it: checks with reasons."""

    verdict = "error"

    def evaluate(self, request):
        return StageEvaluationResult(
            "error",
            {
                "verdict": "error",
                "checks": [
                    {"id": "artifact-present", "status": "pass", "reasons": []},
                    {
                        "id": "discover-checks",
                        "status": "error",
                        "reasons": [
                            {
                                "code": "CHECK_EXECUTION_ERROR",
                                "message": (
                                    "Check 'discover-checks' raised RuntimeError: "
                                    "reachability probe unavailable for "
                                    "https://nuclearabbit.com/"
                                ),
                            }
                        ],
                    },
                ],
            },
            False,
        )


def test_gate_run_error_names_the_check_that_raised(monkeypatch) -> None:
    """An operator must not need a ledger query to learn what died.

    The verdict report already carries the failing check and its exception, and
    it is persisted regardless; raising a bare "stage check execution failed"
    threw the only copy the workflow log would ever show.
    """
    monkeypatch.setattr(module, "StageRuntime", ExplainedErrorRuntime)

    code, payload = _invoke(_capability(), ["gate", "run", "--stage", "curate"])

    assert code == 9
    assert payload["error"]["code"] == "vendor_error"
    message = payload["error"]["message"]
    assert "discover-checks" in message
    assert "nuclearabbit.com" in message


def test_gate_run_error_without_reasons_keeps_the_bare_message(monkeypatch) -> None:
    """A report that explains nothing must not produce a ragged message."""
    monkeypatch.setattr(module, "StageRuntime", FakeRuntime)
    FakeRuntime.verdict = "error"

    _, payload = _invoke(_capability(), ["gate", "run", "--stage", "curate"])

    assert payload["error"]["message"] == "stage check execution failed"


def test_execution_failure_message_is_bounded() -> None:
    """Bounded output is the contract, and the store holds the full receipt."""
    report = {
        "checks": [
            {
                "id": "many",
                "status": "error",
                "reasons": [
                    {"message": f"failure {index} " + "x" * 800} for index in range(6)
                ],
            }
        ]
    }

    message = module._execution_failure_message(report)

    assert message.count("failure ") == module._MAX_REPORTED_FAILURES
    assert "(+3 more)" in message
    assert "x" * 500 not in message


def test_gate_report_uses_same_adapter_binding(monkeypatch) -> None:
    monkeypatch.setattr(module, "StageRuntime", FakeRuntime)

    code, payload = _invoke(_capability(), ["gate", "report", "--stage", "curate"])

    assert code == 0
    assert payload["result"] == {"verdicts": []}


@pytest.mark.parametrize(
    ("error", "expected_code", "expected_status", "expected_error_code"),
    [
        (
            GateRefusedError("gate-refused", "gate refused", {"reason": "red"}),
            1,
            "red",
            None,
        ),
        (ValidationError("invalid", "invalid input"), 2, None, "invalid_input"),
        (IoError("io", "io failed"), 9, None, "vendor_error"),
        (
            FetchQualityError("quality", "quality failed", {"reason": "quality"}),
            11,
            "fetch_quality",
            None,
        ),
        (ZaiCoreError("unknown", "unknown failed"), 9, None, "vendor_error"),
    ],
)
def test_module_capability_maps_every_declared_exit_code(
    error, expected_code, expected_status, expected_error_code
) -> None:
    class RaisingAdapter(Adapter):
        def bind(self, **_kwargs) -> StageBinding:
            raise error

    capability = ModuleCapability(
        "fixture",
        config=Config,
        stages=("curate",),
        exit_codes={"fetch_quality": 11},
    )
    capability.dependency(StageAdapter, lambda _binding: RaisingAdapter())

    for operation in ("run", "report"):
        code, payload = _invoke(capability, ["gate", operation, "--stage", "curate"])

        assert code == expected_code
        if expected_status is not None:
            assert payload["status"] == expected_status
        else:
            assert payload["error"]["code"] == expected_error_code


def test_module_capability_only_declares_framework_exit_codes() -> None:
    bare = ModuleCapability("bare", config=Config, stages=("curate",))
    fetcher = ModuleCapability(
        "fetcher",
        config=Config,
        stages=("curate",),
        exit_codes={"fetch_quality": 11},
    )

    # zcap reserves not_found/3 itself (zcap a23f696).
    assert bare._outcome_exit_codes == {"red": 1}
    assert fetcher._outcome_exit_codes == {
        "red": 1,
        "fetch_quality": 11,
    }


def test_undeclared_domain_status_is_never_emitted() -> None:
    """A capability must not answer with a status it did not register."""

    class RaisingAdapter(Adapter):
        def bind(self, **_kwargs) -> StageBinding:
            raise FetchQualityError("quality", "quality failed", {"reason": "quality"})

    # This capability does NOT declare fetch_quality, so exit code 11 has no status
    # to map onto and must degrade to a plain error rather than an unmappable one.
    bare = ModuleCapability("bare", config=Config, stages=("curate",))
    bare.dependency(StageAdapter, lambda _binding: RaisingAdapter())

    code, payload = _invoke(bare, ["gate", "run", "--stage", "curate"])

    assert "status" not in payload or payload["status"] != "fetch_quality"
    assert payload["error"]["code"] == "invalid_input"
    assert code == 2
