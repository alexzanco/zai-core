"""Deterministic, hash-keyed gate report accumulation."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from zai_core.errors import IoError, ValidationError
from zai_core.state._ledger import (
    latest_verdict,
    read_artifact_bytes,
    record_artifact,
    record_verdict,
)
from zai_core.state.fingerprint import (
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)

if TYPE_CHECKING:
    from zai_core.judge import JudgeSourceDoc
    from zai_core.rubric import Rubric

Reason = dict[str, str]
CheckFn = Callable[[bytes, dict[str, object]], object]
UpstreamDocsFn = Callable[[Mapping[str, object]], Sequence["JudgeSourceDoc"]]
_REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]*$")


@dataclass(frozen=True)
class NamedCheck:
    id: str
    kind: str
    fn: CheckFn
    revision: str = "v1"
    tier: str | None = None
    earned_by: str | None = None
    fixture_ref: str | None = None
    cacheable: bool = False
    rubric_hash: str | None = None
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    samples: int | None = None

    def __post_init__(self) -> None:
        # A judge function knows which rubric and model it runs. What it says
        # wins over the fields, so `replace(check, fn=...)` cannot keep the
        # identity of the judge it replaced.
        for name, value in getattr(self.fn, "rubric_identity", {}).items():
            object.__setattr__(self, name, value)
        if not self.id:
            raise ValidationError("invalid-check-id", "Check id cannot be empty.")
        if self.kind not in {"deterministic", "llm"}:
            raise ValidationError(
                "invalid-check-kind",
                "Check kind must be one of: deterministic, llm.",
            )
        if not self.revision:
            raise ValidationError(
                "invalid-check-revision", "Check revision cannot be empty."
            )


@dataclass(frozen=True)
class CheckOutcome:
    id: str
    kind: str
    status: str
    reasons: tuple[Reason, ...]
    duration_ms: int
    judge: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "reasons": list(self.reasons),
            "durationMs": self.duration_ms,
        }
        if self.judge is not None:
            result["judge"] = self.judge
        return result


def judge_check(
    rubric: str | Path | Rubric,
    upstream_docs_fn: UpstreamDocsFn | None = None,
) -> CheckFn:
    """Build a gate check backed by an earned rubric judge.

    `rubric` is a rubric file or a loaded `Rubric` (for one with a field
    replaced, such as the model). The returned function carries the rubric's
    hash, provider, model, effort and samples, which `NamedCheck` takes over, so
    a stored verdict is not reused after any of them changes.
    """
    from zai_core.adapters import ADAPTERS
    from zai_core.rubric import Rubric, load_rubric

    if not isinstance(rubric, Rubric):
        rubric = load_rubric(rubric)
    if rubric.provider not in ADAPTERS:
        raise ValidationError(
            "invalid-rubric-provider",
            "Rubric provider must name an available engine adapter.",
            valid_values=sorted(ADAPTERS),
        )
    return _judge_check(rubric, upstream_docs_fn)


def _judge_check(rubric: Rubric, upstream_docs_fn: UpstreamDocsFn | None) -> CheckFn:
    """Build a check from an already-loaded rubric to avoid duplicate reads."""
    from zai_core.judge import (
        _WORKDIR_PREFIX,
        _judge_base,
        _remove_old_workdirs,
        _run_judge,
    )

    def prepare(ctx: dict[str, object]) -> Callable[[], object]:
        # Upstream docs may read the consumer's store (a thread-bound SQLite
        # connection); only the engine call may run off the gate's thread.
        artifact_path = Path(str(ctx["artifact_path"]))
        artifact_bytes = ctx.get("artifact_bytes")
        if "gate_artifact_path" in ctx and artifact_path != Path(
            str(ctx["gate_artifact_path"])
        ):
            # A wrapper pointed the judge at another file. Re-reading a path
            # reopens the swap the gate's single read closes, so refuse it:
            # transform ctx["artifact_bytes"] instead.
            raise ValidationError(
                "judge-artifact-path-overridden",
                "Pass a transformed ctx['artifact_bytes'] to the judge instead of "
                "a different artifact_path.",
            )
        upstream = list(upstream_docs_fn(ctx)) if upstream_docs_fn else []

        # The judge's prompt and raw output never go next to the artifact: that
        # directory is often author-writable and author-readable. A fresh
        # private directory (0700) per call, kept for inspection until a later
        # call finds it older than JUDGE_WORKDIR_RETENTION_S.
        def call() -> object:
            base = _judge_base()
            _remove_old_workdirs(base)
            workdir = (
                Path(
                    tempfile.mkdtemp(prefix=f"{_WORKDIR_PREFIX}{rubric.id}-", dir=base)
                )
                / rubric.id
            )
            return _run_judge(
                rubric,
                artifact_path,
                upstream,
                workdir,
                artifact_bytes=artifact_bytes
                if isinstance(artifact_bytes, bytes)
                else None,
            )

        return call

    def check(_raw: bytes, ctx: dict[str, object]) -> object:
        return prepare(ctx)()

    check.prepare = prepare  # type: ignore[attr-defined]
    check.rubric_identity = {  # type: ignore[attr-defined]
        "rubric_hash": rubric.file_hash,
        "provider": rubric.provider,
        "model": rubric.model,
        "effort": rubric.effort,
        "samples": rubric.samples,
    }
    return check


def judge_named_check(
    rubric_path: str | Path,
    upstream_docs_fn: UpstreamDocsFn | None = None,
    *,
    fixture_ref: str,
    check_id: str | None = None,
) -> NamedCheck:
    """Build a fully fingerprinted LLM check from one earned rubric."""
    from zai_core.adapters import ADAPTERS
    from zai_core.rubric import load_rubric

    rubric = load_rubric(rubric_path)
    if rubric.provider not in ADAPTERS:
        raise ValidationError(
            "invalid-rubric-provider",
            "Rubric provider must name an available engine adapter.",
            valid_values=sorted(ADAPTERS),
        )
    return NamedCheck(
        check_id or rubric.id,
        "llm",
        _judge_check(rubric, upstream_docs_fn),
        revision=rubric.file_hash,
        tier="judgment",
        earned_by=rubric.earned_by,
        fixture_ref=fixture_ref,
        rubric_hash=rubric.file_hash,
        provider=rubric.provider,
        model=rubric.model,
        effort=rubric.effort,
        samples=rubric.samples,
    )


def _validate_reasons(reasons: object) -> list[Reason]:
    if not isinstance(reasons, list):
        raise ValidationError(
            "invalid-check-result", "Check functions must return a list of reasons."
        )
    result: list[Reason] = []
    for item in reasons:
        if not isinstance(item, dict):
            raise ValidationError(
                "invalid-check-reason", "Each check reason must be an object."
            )
        if set(item) - {"code", "message", "path"}:
            raise ValidationError(
                "invalid-check-reason",
                "Reason keys must be code, message, and optional path.",
            )
        code = item.get("code")
        message = item.get("message")
        if not isinstance(code, str) or not _REASON_CODE.fullmatch(code):
            raise ValidationError(
                "invalid-reason-code",
                "Reason code must be stable UPPER_SNAKE_CASE.",
            )
        if not isinstance(message, str) or not message:
            raise ValidationError(
                "invalid-reason-message", "Reason message cannot be empty."
            )
        if "path" in item and not isinstance(item["path"], str):
            raise ValidationError(
                "invalid-reason-path", "Reason path must be a string."
            )
        result.append(dict(item))
    return result


def _run_gate(
    conn: sqlite3.Connection,
    *,
    module: str,
    stage: str,
    run_id: str,
    attempt: int,
    artifact_path: str | Path,
    checks: Sequence[NamedCheck],
    ctx: Mapping[str, object] | None = None,
    force: bool = False,
    kinds: set[str] | None = None,
    item_key: str = "__singleton__",
    semantic_inputs: Mapping[str, str] | None = None,
    input_projection_revision: str = "v1",
    _before_record: Callable[[], None] = lambda: None,
    artifact_bytes: bytes | None = None,
) -> tuple[str, dict[str, object]]:
    """Run the checks on one artifact and persist a zai-verdict.v1 report.

    Deterministic checks all run; llm checks run only when none of those failed.
    A settled verdict of the same identity is reused unless `force` is set.
    """
    if attempt < 1:
        raise ValidationError("invalid-attempt", "Attempt must be at least 1.")
    if not checks:
        raise ValidationError("checks-required", "At least one check is required.")
    selected_checks = [
        check for check in checks if kinds is None or check.kind in kinds
    ]
    if not selected_checks:
        raise ValidationError(
            "checks-required", "At least one check must match the requested kinds."
        )
    full_scope = kinds is None
    path = Path(artifact_path)
    try:
        raw = artifact_bytes
        if raw is None:
            raw = read_artifact_bytes(path)
        artifact_exists = True
    except FileNotFoundError:
        # Module stage registries include an artifact-presence check. Treat the
        # absent draft as empty bytes so gate/report remains a verdict-shaped,
        # red feedback surface instead of an infrastructure error.
        raw = b""
        artifact_exists = False
    except OSError as exc:
        raise IoError(
            "artifact-read-failed", f"Could not read artifact {path}: {exc}"
        ) from exc
    artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    definition_fingerprint = gate_definition_fingerprint(
        module=module,
        stage=stage,
        checks=selected_checks,
        input_projection_revision=input_projection_revision,
    )
    inputs_fingerprint = semantic_input_fingerprint(semantic_inputs)
    if not force and full_scope:
        existing = latest_verdict(
            conn,
            stage,
            artifact_hash,
            gate_definition_fingerprint=definition_fingerprint,
            semantic_input_fingerprint=inputs_fingerprint,
            run_id=run_id,
            item_key=item_key,
            settled_only=True,
        )
        if existing is not None:
            same_execution = conn.execute(
                "SELECT 1 FROM zai_stage_instances "
                "WHERE id = ? AND run_id = ? AND stage = ? AND item_key = ?",
                (existing["stage_instance_id"], run_id, stage, item_key),
            ).fetchone()
            if same_execution is not None and int(existing["attempt"]) == attempt:
                return str(existing["verdict"]), json.loads(
                    str(existing["report_json"])
                )
            _before_record()
            artifact_id = record_artifact(
                conn,
                run_id=run_id,
                stage=stage,
                item_key=item_key,
                attempt=attempt,
                path=path,
                content_hash=artifact_hash,
                byte_size=len(raw),
            )
            report = json.loads(str(existing["report_json"]))
            report.update(
                {
                    "runId": run_id,
                    "attempt": attempt,
                    "artifactPath": str(path),
                    "createdAt": datetime.now(UTC).isoformat(),
                    "reusedFromVerdictId": int(existing["id"]),
                }
            )
            record_verdict(
                conn,
                run_id=run_id,
                stage=stage,
                item_key=item_key,
                attempt=attempt,
                artifact_hash=artifact_hash,
                artifact_id=artifact_id,
                verdict=str(existing["verdict"]),
                report=report,
                gate_definition_fingerprint=definition_fingerprint,
                semantic_input_fingerprint=inputs_fingerprint,
                reused_from_verdict_id=int(existing["id"]),
            )
            return str(existing["verdict"]), report

    outcomes: list[CheckOutcome] = []
    check_ctx = dict(ctx or {})
    check_ctx["artifact_exists"] = artifact_exists
    check_ctx["artifact_path"] = path
    # Every check, the judge included, sees exactly the bytes hashed above.
    check_ctx["artifact_bytes"] = raw
    check_ctx["gate_artifact_path"] = path
    check_ctx["stage"] = stage

    def execute(
        check: NamedCheck, call: Callable[[], object] | None = None
    ) -> CheckOutcome:
        started = time.perf_counter()
        judge_meta = None
        try:
            result = call() if call is not None else check.fn(raw, check_ctx)
            if check.kind == "llm":
                from zai_core.judge import JudgeOutcome

                if not isinstance(result, JudgeOutcome):
                    raise ValidationError(
                        "invalid-judge-result",
                        "LLM checks must return a JudgeOutcome.",
                    )
                reasons = _validate_reasons(list(result.reasons))
                judge_meta = result.judge_meta
                # "skipped" is the gate's own word, never a check's. Anything
                # unknown would be neither fail nor error below, so green.
                if result.status not in ("pass", "fail", "error"):
                    raise ValidationError(
                        "invalid-judge-status",
                        f"Unknown judge status {result.status!r}; a judge returns "
                        "pass, fail or error.",
                    )
                status = result.status
            else:
                reasons = _validate_reasons(result)
                status = "fail" if reasons else "pass"
        except Exception as exc:
            reasons = [
                {
                    "code": "CHECK_EXECUTION_ERROR",
                    "message": f"Check {check.id!r} raised {type(exc).__name__}: {exc}",
                }
            ]
            status = "error"
        duration = max(0, round((time.perf_counter() - started) * 1000))
        return CheckOutcome(
            check.id,
            check.kind,
            status,
            tuple(reasons),
            duration,
            judge_meta,
        )

    deterministic = [
        check for check in selected_checks if check.kind == "deterministic"
    ]
    llm = [check for check in selected_checks if check.kind == "llm"]
    outcomes.extend(execute(check) for check in deterministic)
    if any(item.status in {"fail", "error"} for item in outcomes):
        outcomes.extend(
            CheckOutcome(check.id, "llm", "skipped", (), 0) for check in llm
        )
    else:
        outcomes.extend(_execute_llm(llm, execute, check_ctx))

    if any(item.status == "error" for item in outcomes):
        verdict = "error"
    elif any(item.status == "fail" for item in outcomes):
        verdict = "red"
    else:
        verdict = "green"
    created_at = datetime.now(UTC).isoformat()
    report: dict[str, object] = {
        "contractVersion": "zai-verdict.v1",
        "module": module,
        "stage": stage,
        "runId": run_id,
        "attempt": attempt,
        "artifactPath": str(path),
        "artifactHash": artifact_hash,
        "createdAt": created_at,
        "verdict": verdict,
        "checks": [item.as_dict() for item in outcomes],
    }
    if full_scope:
        _before_record()
        artifact_id = record_artifact(
            conn,
            run_id=run_id,
            stage=stage,
            item_key=item_key,
            attempt=attempt,
            path=path,
            content_hash=artifact_hash,
            byte_size=len(raw),
        )
        record_verdict(
            conn,
            run_id=run_id,
            stage=stage,
            item_key=item_key,
            attempt=attempt,
            artifact_hash=artifact_hash,
            artifact_id=artifact_id,
            verdict=verdict,
            report=report,
            gate_definition_fingerprint=definition_fingerprint,
            semantic_input_fingerprint=inputs_fingerprint,
        )
    return verdict, report


def _execute_llm(
    checks: list[NamedCheck],
    execute: Callable[..., CheckOutcome],
    ctx: dict[str, object],
) -> list[CheckOutcome]:
    """Run judge checks concurrently; each is minutes of waiting on an engine."""
    calls: dict[int, Callable[[], object]] = {}
    for index, check in enumerate(checks):
        prepare = getattr(check.fn, "prepare", None)
        if prepare is None:
            continue
        try:
            calls[index] = prepare(ctx)
        except Exception:
            # Let execute() run the check inline and record the failure.
            continue
    results: dict[int, CheckOutcome] = {}
    if len(calls) > 1:
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            futures = {
                index: pool.submit(execute, checks[index], call)
                for index, call in calls.items()
            }
            results = {index: future.result() for index, future in futures.items()}
    else:
        # A single prepared judge runs inline; never prepare it a second time.
        results = {index: execute(checks[index], call) for index, call in calls.items()}
    return [
        results[index] if index in results else execute(check)
        for index, check in enumerate(checks)
    ]


__all__ = [
    "CheckOutcome",
    "NamedCheck",
    "judge_check",
    "judge_named_check",
]
