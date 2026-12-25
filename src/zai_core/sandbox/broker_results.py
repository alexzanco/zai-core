"""Closed result models for brokered capabilities.

The author is the untrusted party, and the broker is the only path from trusted
host code into its context. A consumer handler that widens its return value (a
stack trace, an absolute host path, a database row with internal columns) would
otherwise reach the author unchecked. Every brokered capability therefore has a
result model, and the broker delivers only what that model accepts.

Every model is closed all the way down: unknown keys are refused rather than
dropped, so a widened result fails loudly in tests instead of being trimmed
silently in production. `closed_schema_violations` is the structural check
`CapabilitySpec` applies to consumer models.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["green", "red", "error"]


class BrokerResult(BaseModel):
    """Base for brokered results: unknown keys are refused, never forwarded."""

    model_config = ConfigDict(extra="forbid")


class GateReason(BrokerResult):
    """One reason, exactly as `contracts/verdict.schema.json` defines it."""

    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    message: str = Field(min_length=1)
    path: str | None = None


class FailingCheck(BrokerResult):
    id: str
    status: Literal["fail", "error"]
    reasons: list[GateReason]


class GateFeedback(BrokerResult):
    """What an author needs from a verdict: failing checks and their reasons.

    The full report (every passing check, judge input manifests, hashes and the
    host artifact path) stays in the ledger. Returned whole it cost 7-15 KB per
    gate call, and a resumed author re-sends each one on every later step.
    """

    verdict: Verdict
    attempt: int | None = None
    artifactHash: str | None = None
    failing: list[FailingCheck] = []
    passed: int = 0
    skipped: list[str] = []


class LineageEntry(BrokerResult):
    artifactHash: str
    verdict: Verdict
    createdAt: str
    reasons: list[GateReason]


class GateReportFeedback(BrokerResult):
    """A stage report for the author: receipts and verdicts, no host path."""

    stage: str
    artifactExists: bool
    artifactHash: str | None = None
    artifactId: int | None = None
    committedAt: str | None = None
    verdicts: list[GateFeedback]
    verdictLineage: list[LineageEntry]
    truncated: bool = False


class SourceFetchResult(BrokerResult):
    """One fetched source, or why it could not be fetched (`ok: false`).

    `id` is what the author cites as `sourceId`, and the only value that adds a
    source to the stage instance's readable set. `contentHash` and `fetchedAt`
    are the provenance an author cites for a source; host-side details (where
    the snapshot is stored, receipts, fetch diagnostics) stay out.
    """

    ok: bool = True
    id: int | str | None = None
    url: str
    kind: str | None = None
    title: str | None = None
    errorKind: str | None = None
    existing: bool | None = None
    contentHash: str | None = None
    fetchedAt: str | None = None
    language: str | None = None
    medium: str | None = None
    words: int | None = Field(default=None, ge=0)
    chars: int | None = Field(default=None, ge=0)
    error: str | None = None
    # Set once the consumer's advisory fetch budget is spent; the fetch still ran.
    budgetWarning: str | None = None


class SourceSlice(BrokerResult):
    sourceId: str
    offset: int = Field(ge=0)
    text: str
    truncated: bool
    nextOffset: int | None = None


BUILTIN_RESULTS: Mapping[str, type[BaseModel]] = {
    "source.fetch": SourceFetchResult,
    "source.get-slice": SourceSlice,
    "gate.run-deterministic": GateFeedback,
    "gate.run": GateFeedback,
    "gate.report": GateReportFeedback,
}


# Reasons whose message is text from an exception or the engine: host paths and
# other internals the author has no business reading.
_INTERNAL_CODES = frozenset(
    {
        "CHECK_EXECUTION_ERROR",
        "JUDGE_EXECUTION_ERROR",
        "JUDGE_ENGINE_UNAUTHENTICATED",
        "JUDGE_UNSAFE_WORKDIR",
    }
)
_RAISED = re.compile(r"(Check .+? raised [A-Za-z_]\w*):")


def _author_reasons(reasons: object, check_id: object = None) -> object:
    """Keep the check id and error type of an internal error, drop its text."""
    if not isinstance(reasons, list):
        return reasons
    result = []
    for reason in reasons:
        if isinstance(reason, Mapping) and reason.get("code") in _INTERNAL_CODES:
            code = str(reason["code"])
            raised = _RAISED.match(str(reason.get("message", "")))
            subject = "A check" if check_id is None else f"Check {check_id!r}"
            message = (
                f"{raised.group(1)}."
                if code == "CHECK_EXECUTION_ERROR" and raised
                else f"{subject} could not run ({code})."
            )
            reason = {"code": code, "message": message}
        result.append(reason)
    return result


def gate_feedback(report: Mapping[str, object]) -> dict[str, object]:
    """Project a `zai-verdict.v1` report onto `GateFeedback`.

    A report without checks (an error short of evaluation) keeps its verdict.
    """
    checks = report.get("checks")
    checks = (
        [check for check in checks if isinstance(check, Mapping)]
        if isinstance(checks, list)
        else []
    )
    return {
        "verdict": report.get("verdict"),
        "attempt": report.get("attempt"),
        "artifactHash": report.get("artifactHash"),
        "failing": [
            {
                "id": check.get("id"),
                "status": check.get("status"),
                "reasons": _author_reasons(check.get("reasons"), check.get("id")),
            }
            for check in checks
            if check.get("status") in {"fail", "error"}
        ],
        "passed": sum(1 for check in checks if check.get("status") == "pass"),
        "skipped": [
            check.get("id") for check in checks if check.get("status") == "skipped"
        ],
    }


def report_feedback(report: Mapping[str, object]) -> dict[str, object]:
    """Project `StageReport.as_dict()` onto `GateReportFeedback`."""
    verdicts = report.get("verdicts")
    projected = {
        key: value
        for key, value in report.items()
        if key not in {"artifactPath", "verdicts"}
    }
    projected["verdicts"] = [
        gate_feedback(verdict)
        for verdict in (verdicts if isinstance(verdicts, list) else [])
        if isinstance(verdict, Mapping)
    ]
    lineage = projected.get("verdictLineage")
    if isinstance(lineage, list):
        projected["verdictLineage"] = [
            {**entry, "reasons": _author_reasons(entry.get("reasons"))}
            if isinstance(entry, Mapping)
            else entry
            for entry in lineage
        ]
    return projected


def closed_schema_violations(model: type[BaseModel]) -> list[str]:
    """Return the JSON-schema locations where `model` would accept unknown data.

    An object must set `additionalProperties: false`; a free-form mapping
    (`dict[str, ...]`) or an untyped value (`Any`) is open by construction.
    """
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})
    violations: list[str] = []

    def visit(node: object, where: str) -> None:
        if not isinstance(node, Mapping):
            return
        if "$ref" in node:
            return
        branches = [
            (key, item)
            for key in ("anyOf", "oneOf", "allOf")
            for item in node.get(key, [])
        ]
        if not branches and not any(key in node for key in ("type", "enum", "const")):
            violations.append(f"{where}: untyped value")
            return
        for key, item in branches:
            visit(item, f"{where}.{key}")
        if node.get("type") == "object":
            if node.get("additionalProperties") is not False:
                violations.append(f"{where}: open object")
            for name, child in node.get("properties", {}).items():
                visit(child, f"{where}.{name}")
        if node.get("type") == "array":
            if "items" not in node:
                violations.append(f"{where}: untyped array")
            else:
                visit(node["items"], f"{where}[]")

    visit(schema, model.__name__)
    for name, definition in definitions.items():
        visit(definition, name)
    return violations


__all__ = [
    "BUILTIN_RESULTS",
    "BrokerResult",
    "FailingCheck",
    "GateFeedback",
    "GateReason",
    "GateReportFeedback",
    "LineageEntry",
    "SourceFetchResult",
    "SourceSlice",
    "closed_schema_violations",
    "gate_feedback",
    "report_feedback",
]
