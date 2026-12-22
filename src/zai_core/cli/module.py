"""zcap capability base class for stateful zai-core module CLIs."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Literal, Protocol

from pydantic import create_model
from zcap import Capability
from zcap.errors import ConfigError, VendorError, ZcapError
from zcap.operation import OperationOutcome

from zai_core.errors import ZaiCoreError
from zai_core.state import SINGLETON_ITEM_KEY
from zai_core.state.runtime import StageEvaluationRequest, StageRuntime

_MAX_REPORTED_FAILURES = 3
_MAX_REPORTED_FAILURE_CHARS = 400


def _execution_failure_message(report: Mapping[str, object]) -> str:
    """Name what raised, instead of only that something did.

    An errored verdict already carries the failing check and its exception text,
    and the report is persisted to `zai_verdicts` either way -- but this raise
    discarded it, so a workflow whose gate died on one flaky TLS handshake told
    its operator exactly "stage check execution failed" and nothing else. The
    cause was recoverable in a sentence and took a ledger query to read.

    Bounded like every other agent-facing string: the first few failures, each
    truncated, because the receipt in the store is the complete record.
    """
    checks = report.get("checks")
    details: list[str] = []
    if isinstance(checks, Sequence) and not isinstance(checks, str | bytes):
        for check in checks:
            if not isinstance(check, Mapping) or check.get("status") != "error":
                continue
            reasons = check.get("reasons")
            if not isinstance(reasons, Sequence) or isinstance(reasons, str | bytes):
                continue
            for reason in reasons:
                if not isinstance(reason, Mapping):
                    continue
                message = str(reason.get("message") or "").strip()
                if message:
                    details.append(message[:_MAX_REPORTED_FAILURE_CHARS])
    if not details:
        return "stage check execution failed"
    shown = details[:_MAX_REPORTED_FAILURES]
    suffix = (
        f" (+{len(details) - len(shown)} more)" if len(details) > len(shown) else ""
    )
    return "stage check execution failed: " + "; ".join(shown) + suffix


@dataclass(frozen=True)
class StageBinding:
    """The consumer-owned half of one stage evaluation."""

    artifact_path: Path
    checks: Sequence[object]
    context: Mapping[str, object] = field(default_factory=dict)
    # Required (StageRuntime refuses None): digests of every input outside the
    # artifact that the checks read, or {} to declare there are none.
    semantic_inputs: Mapping[str, str] | None = None
    input_projection_revision: str = "v1"
    # Optional experiment provenance (see zai_core.provenance.collect).
    provenance: Mapping[str, str] | None = None


class StageAdapter(Protocol):
    """Resolve consumer stage facts without owning framework lifecycle state."""

    module: str
    workflow: str

    def connect(self) -> AbstractContextManager[sqlite3.Connection]:
        """Yield one idle canonical connection for an invocation."""

    def resolve_run_id(self, *, stage: str, run_id: str | None, item_key: str) -> str:
        """Return the effective run identifier."""

    def bind(
        self, *, conn: sqlite3.Connection, stage: str, run_id: str, item_key: str
    ) -> StageBinding:
        """Return the domain facts required for an evaluation."""


class _StageArgs(Protocol):
    """Arguments shared by inherited stage operations."""

    stage: str
    run: str | None
    item_key: str | None


@contextmanager
def _bound(
    adapter: StageAdapter, args: _StageArgs
) -> Iterator[tuple[sqlite3.Connection, str, str, StageBinding]]:
    """Open one connection and resolve the run, item key, and stage binding."""
    item_key = args.item_key or SINGLETON_ITEM_KEY
    with adapter.connect() as conn:
        run_id = adapter.resolve_run_id(
            stage=args.stage, run_id=args.run, item_key=item_key
        )
        yield (
            conn,
            run_id,
            item_key,
            adapter.bind(conn=conn, stage=args.stage, run_id=run_id, item_key=item_key),
        )


class ModuleCapability(Capability):
    """Capability with inherited stage gate operations."""

    def __init__(self, capability: str, *, stages: tuple[str, ...], **kwargs) -> None:
        # zcap reserves exit 3 for its built-in not_found error (zcap a23f696);
        # a missing item keeps exiting 3 without a declaration here.
        exit_codes = {
            "red": 1,
            **kwargs.pop("exit_codes", {}),
        }
        super().__init__(capability, exit_codes=exit_codes, **kwargs)
        if not stages:
            raise ValueError("ModuleCapability requires at least one stage")
        stage_type = Literal.__getitem__(stages)
        run_args = create_model(
            "GateRunArgs",
            stage=(stage_type, ...),
            run=(str | None, None),
            item_key=(str | None, None),
            force=(bool, False),
            deterministic_only=(bool, False),
        )
        report_args = create_model(
            "GateReportArgs",
            stage=(stage_type, ...),
            run=(str | None, None),
            item_key=(str | None, None),
        )

        # Domain outcomes are derived from what this capability actually declared,
        # never from a hard-coded code list: emitting a status the capability did
        # not register gives zcap nothing to map.  Codes 3 and 4 are excluded
        # because they are transport errors to raise, not outcomes to return.
        outcome_statuses = {
            code: name for name, code in exit_codes.items() if code not in {3, 4}
        }

        def translate(error: ZaiCoreError) -> ZcapError | OperationOutcome:
            payload = error.payload or {"error": error.as_dict()}
            # GateRefusedError currently originates in consumer commit paths, but
            # adapters may surface it while resolving either inherited operation.
            status = outcome_statuses.get(error.exit_code)
            if status is not None:
                return OperationOutcome(payload, status=status)
            if error.exit_code == 4:
                return VendorError(error.message)
            if error.exit_code == 3:
                return ZcapError(error.message, code="not_found")
            return ConfigError(error.message)

        def translated(operation):
            @wraps(operation)
            def wrapper(*args, **kwargs):
                try:
                    return operation(*args, **kwargs)
                except ZaiCoreError as error:
                    outcome = translate(error)
                    if isinstance(outcome, OperationOutcome):
                        return outcome
                    raise outcome from error

            return wrapper

        @self.read(
            path=("gate", "run"),
            noncanonical_reason="run evaluates the declared stage gate.",
        )
        @translated
        def gate_run(args: run_args, adapter: StageAdapter) -> OperationOutcome:
            """Evaluate one stage and return its current verdict report."""
            with _bound(adapter, args) as (conn, run_id, item_key, binding):
                mode = "feedback" if args.deterministic_only else "authoritative"
                result = StageRuntime(conn).evaluate(
                    StageEvaluationRequest(
                        module=adapter.module,
                        workflow=adapter.workflow,
                        run_id=run_id,
                        stage=args.stage,
                        item_key=item_key,
                        artifact_path=binding.artifact_path,
                        checks=binding.checks,
                        context=binding.context,
                        semantic_inputs=binding.semantic_inputs,
                        input_projection_revision=binding.input_projection_revision,
                        force=args.force,
                        mode=mode,
                        provenance=binding.provenance,
                    )
                )
            if result.verdict == "error":
                raise VendorError(_execution_failure_message(result.report))
            return OperationOutcome(
                {**dict(result.report), "reused": result.reused},
                status="ok" if result.verdict == "green" else "red",
            )

        @self.read(
            path=("gate", "report"),
            noncanonical_reason="report reads stage gate receipts and history.",
        )
        @translated
        def gate_report(
            args: report_args, adapter: StageAdapter
        ) -> dict[str, object] | OperationOutcome:
            """Return receipts and history for one stage's current artifact."""
            with _bound(adapter, args) as (conn, run_id, item_key, binding):
                return (
                    StageRuntime(conn)
                    .report(
                        run_id=run_id,
                        stage=args.stage,
                        artifact_path=binding.artifact_path,
                        item_key=item_key,
                    )
                    .as_dict()
                )
