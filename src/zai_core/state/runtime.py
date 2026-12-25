"""The public, transaction-owning runtime for one gated stage instance."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from zai_core.errors import GateRefusedError, IoError, ValidationError
from zai_core.state._ledger import (
    SINGLETON_ITEM_KEY,
    RestrictedWriter,
    commit_guard,
    ensure_state_schema,
    fail_attempt,
    finish_attempt,
    finish_run,
    latest_verdict,
    open_run,
    provenance_json,
    read_artifact_bytes,
    recover_interrupted_attempts,
    stage_instance_id,
    start_attempt,
)
from zai_core.state.fingerprint import (
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)

if TYPE_CHECKING:
    from zai_core.gate import NamedCheck

EvaluationMode = Literal["authoritative", "feedback"]


def _declared_inputs(
    semantic_inputs: Mapping[str, str] | None, stage: str
) -> Mapping[str, str]:
    """Refuse a silent empty evaluation identity.

    A verdict is reused for unchanged bytes and identical inputs. When the
    inputs a check reads are left undeclared, a changed upstream fact reuses the
    old green and commit accepts it, so the declaration is required: ``{}``
    states that the checks read nothing outside the artifact.
    """
    if semantic_inputs is None:
        raise ValidationError(
            "semantic-inputs-required",
            f"Stage {stage!r} must declare semantic_inputs: a digest for every "
            "input outside the artifact bytes its checks read, or {} if none.",
        )
    return semantic_inputs


# How long evaluate() waits for another writer before it gives up on recording a
# result. The result may be a paid judge's, so this is far longer than SQLite's
# default.
_LOCK_WAIT_S = 120.0


def _retry_locked(action: Callable[[], object]) -> None:
    """Run one SQL transaction step, again for as long as the store is locked."""
    deadline = time.monotonic() + _LOCK_WAIT_S
    pause = 0.05
    while True:
        try:
            action()
            return
        except sqlite3.OperationalError as exc:
            busy = "locked" in str(exc) or "busy" in str(exc)
            if not busy or time.monotonic() >= deadline:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 1.0)


Verdict = Literal["green", "red", "error"]
DomainWrite = Callable[[RestrictedWriter, bytes], object]


@dataclass(frozen=True)
class StageEvaluationRequest:
    """Consumer-supplied semantics for one evaluation, without lifecycle details."""

    module: str
    workflow: str
    run_id: str
    stage: str
    artifact_path: Path
    checks: Sequence[NamedCheck]
    context: Mapping[str, object] = field(default_factory=dict)
    item_key: str = SINGLETON_ITEM_KEY
    # Required: every input outside the artifact bytes that a check reads
    # (ctx facts, upstream rows, judge docs). Pass {} to declare there are none.
    semantic_inputs: Mapping[str, str] | None = None
    force: bool = False
    mode: EvaluationMode = "authoritative"
    input_projection_revision: str = "v1"
    # Optional experiment provenance stored with the attempt: string
    # keys and values such as orchestratorRunId, authorModel, authorPromptSha256,
    # codeSha, codeDirty, operatorMinutes. Build it with zai_core.provenance.collect.
    provenance: Mapping[str, str] | None = None
    # Optional limit on authoritative attempts for this item and stage, counted
    # across all of the module's runs since the item's last commit.
    max_item_attempts: int | None = None
    # The artifact's bytes, when the caller already holds them. They are used
    # as they are and `artifact_path` only labels them: nothing is read.
    artifact_bytes: bytes | None = None


@dataclass(frozen=True)
class StageCommitRequest:
    """Commit a current green artifact through the runtime-owned identity guard."""

    module: str
    run_id: str
    stage: str
    artifact_path: Path
    checks: Sequence[NamedCheck]
    domain_write: DomainWrite
    item_key: str = SINGLETON_ITEM_KEY
    # Required: every input outside the artifact bytes that a check reads
    # (ctx facts, upstream rows, judge docs). Pass {} to declare there are none.
    semantic_inputs: Mapping[str, str] | None = None
    input_projection_revision: str = "v1"
    # As in `StageEvaluationRequest`: these bytes instead of the file.
    artifact_bytes: bytes | None = None


@dataclass(frozen=True)
class StageEvaluationResult:
    """A typed gate outcome; red and infrastructure-error are normal result values."""

    verdict: Verdict
    report: Mapping[str, object]
    reused: bool


@dataclass(frozen=True)
class StageReport:
    """Current artifact receipts and distinct historical reason codes."""

    stage: str
    artifact_path: str
    artifact_exists: bool
    artifact_hash: str | None
    artifact_id: int | None
    committed_at: str | None
    verdicts: tuple[Mapping[str, object], ...]
    verdict_lineage: tuple[Mapping[str, object], ...]
    truncated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "artifactPath": self.artifact_path,
            "artifactExists": self.artifact_exists,
            **({"artifactHash": self.artifact_hash} if self.artifact_hash else {}),
            **(
                {"artifactId": self.artifact_id} if self.artifact_id is not None else {}
            ),
            **({"committedAt": self.committed_at} if self.committed_at else {}),
            "verdicts": list(self.verdicts),
            "verdictLineage": list(self.verdict_lineage),
            **({"truncated": True} if self.truncated else {}),
        }


@dataclass(frozen=True)
class VerdictRecord:
    verdict: str
    created_at: str
    report: Mapping[str, object]


class StageRuntime:
    """Own framework state for evaluation, receipts, history, and guarded commits.

    A runtime requires an idle SQLite connection at entry.  It owns the short
    state-advancing transactions itself and never commits a caller's unrelated
    work.  Consumers provide domain semantics and writes, not attempts, rows,
    fingerprints, or transaction ordering.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        if conn.row_factory is not sqlite3.Row:
            raise ValidationError(
                "runtime-row-factory-required",
                "StageRuntime requires conn.row_factory = sqlite3.Row.",
            )
        self._conn = conn

    def evaluate(self, request: StageEvaluationRequest) -> StageEvaluationResult:
        """Evaluate feedback or persist one authoritative attempt atomically."""
        if request.mode not in {"authoritative", "feedback"}:
            raise ValidationError("invalid-evaluation-mode", "Unknown evaluation mode.")
        inputs = _declared_inputs(request.semantic_inputs, request.stage)
        provenance_json(request.provenance)  # refuse a malformed mapping up front
        limit = request.max_item_attempts
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValidationError(
                "invalid-max-item-attempts", "max_item_attempts must be at least 1."
            )
        self._require_idle_connection("evaluate")
        ensure_state_schema(self._conn)
        attempt = self._allocate_attempt(request)
        kinds = None if request.mode == "authoritative" else {"deterministic"}
        try:
            # Import lazily because runtime -> gate -> state is a real cycle.
            from zai_core.gate import _run_gate

            verdict, report = _run_gate(
                self._conn,
                module=request.module,
                stage=request.stage,
                run_id=request.run_id,
                attempt=attempt,
                artifact_path=request.artifact_path,
                checks=request.checks,
                ctx=request.context,
                force=request.force,
                kinds=kinds,
                item_key=request.item_key,
                semantic_inputs=inputs,
                input_projection_revision=request.input_projection_revision,
                _before_record=self._begin_recording,
                artifact_bytes=request.artifact_bytes,
            )
            self._begin_recording()
            finish_attempt(
                self._conn,
                run_id=request.run_id,
                stage=request.stage,
                attempt=attempt,
                status=verdict,
                item_key=request.item_key,
            )
            _retry_locked(lambda: self._conn.execute("COMMIT"))
        except Exception:
            if self._conn.in_transaction:
                self._conn.rollback()
            self._terminalize_failed_attempt(request, attempt)
            raise
        return StageEvaluationResult(
            verdict=verdict,
            report=report,
            reused=bool(report.get("reusedFromVerdictId")),
        )

    def commit(self, request: StageCommitRequest) -> object:
        """Atomically apply a domain write using exactly the evaluated bytes."""
        inputs = _declared_inputs(request.semantic_inputs, request.stage)
        definition = gate_definition_fingerprint(
            module=request.module,
            stage=request.stage,
            checks=request.checks,
            input_projection_revision=request.input_projection_revision,
        )
        return commit_guard(
            self._conn,
            stage=request.stage,
            artifact_path=request.artifact_path,
            run_id=request.run_id,
            item_key=request.item_key,
            gate_definition_fingerprint=definition,
            semantic_input_fingerprint=semantic_input_fingerprint(inputs),
            domain_write=request.domain_write,
            artifact_bytes=request.artifact_bytes,
        )

    def report(
        self,
        *,
        run_id: str,
        stage: str,
        artifact_path: Path,
        item_key: str = SINGLETON_ITEM_KEY,
        max_history: int = 50,
    ) -> StageReport:
        """Return current-byte receipts plus ordered, de-duplicated history."""
        if max_history < 0:
            raise ValidationError(
                "invalid-max-history", "max_history cannot be negative."
            )
        try:
            # Same single no-follow read as the gate: a symlinked or swapped
            # artifact never reports the hash of a host file.
            raw = read_artifact_bytes(artifact_path)
        except FileNotFoundError:
            return StageReport(
                stage, str(artifact_path), False, None, None, None, (), (), False
            )
        except OSError as exc:
            raise IoError(
                "artifact-read-failed",
                f"Could not read artifact {artifact_path}: {exc}",
            ) from exc
        artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
        rows = self._conn.execute(
            "SELECT v.artifact_hash, v.verdict, v.report_json, v.created_at, "
            "a.id AS artifact_id, a.committed_at "
            "FROM zai_verdicts v "
            "JOIN zai_artifacts a ON a.id = v.artifact_id "
            "JOIN zai_stage_instances i ON i.id = v.stage_instance_id "
            "WHERE i.run_id = ? AND i.stage = ? AND i.item_key = ? "
            "ORDER BY v.id DESC LIMIT ?",
            (run_id, stage, item_key, max_history + 1),
        ).fetchall()
        truncated = len(rows) > max_history
        rows = rows[:max_history]
        reports = [json.loads(str(row["report_json"])) for row in rows]
        matching = [
            (row, report)
            for row, report in zip(rows, reports, strict=True)
            if row["artifact_hash"] == artifact_hash
        ]
        seen_codes: set[str] = set()
        lineage: list[Mapping[str, object]] = []
        for row, report in zip(rows, reports, strict=True):
            reasons = _report_reasons(report)
            distinct = []
            for reason in reasons:
                code = reason.get("code")
                if isinstance(code, str) and code not in seen_codes:
                    seen_codes.add(code)
                    distinct.append(reason)
            if distinct or row["verdict"] != "green":
                lineage.append(
                    {
                        "artifactHash": row["artifact_hash"],
                        "verdict": row["verdict"],
                        "createdAt": row["created_at"],
                        "reasons": distinct,
                    }
                )
        current = matching[0][0] if matching else None
        return StageReport(
            stage=stage,
            artifact_path=str(artifact_path),
            artifact_exists=True,
            artifact_hash=artifact_hash,
            artifact_id=int(current["artifact_id"]) if current is not None else None,
            committed_at=str(current["committed_at"])
            if current is not None and current["committed_at"] is not None
            else None,
            verdicts=tuple(report for _row, report in matching),
            verdict_lineage=tuple(lineage),
            truncated=truncated,
        )

    def provenance_report(
        self, *, run_id: str, module: str | None = None
    ) -> tuple[Mapping[str, object], ...]:
        """Per committed artifact of a run: provenance, judges, tokens, attempts.

        One entry per committed artifact, oldest first. ``provenance`` is what the
        producing attempt stored (``{}`` if none). ``judges`` lists the llm checks
        of the verdict that admitted the artifact (the original evaluation when
        that verdict was reused), each with requested and reported models and
        token usage; ``judgeTokens`` sums them and ``judgeTokensAllVerdicts``
        sums every original judge evaluation of the stage instance, so a
        rejected draft's cost is not lost. ``tokenCoverage`` is
        ``usageReportedCalls / engineCalls``. ``attempts`` counts the instance's
        attempts by kind. Author-side usage is the consumer's to record in
        ``provenance``.
        """
        self._require_idle_connection("provenance_report")
        ensure_state_schema(self._conn)
        query = (
            "SELECT a.id, a.stage_instance_id, a.stage, a.path, a.content_hash, "
            "a.committed_at, i.item_key, r.module, r.workflow, "
            "p.provenance_json, p.attempt AS attempt_number "
            "FROM zai_artifacts a "
            "JOIN zai_stage_instances i ON i.id = a.stage_instance_id "
            "JOIN zai_runs r ON r.id = a.run_id "
            "JOIN zai_stage_attempts p ON p.id = a.attempt_id "
            "WHERE a.run_id = ? AND a.committed_at IS NOT NULL "
        )
        params: tuple[object, ...] = (run_id,)
        if module is not None:
            query += "AND r.module = ? "
            params += (module,)
        rows = self._conn.execute(query + "ORDER BY a.committed_at, a.id", params)
        entries = []
        for row in rows.fetchall():
            instance = int(row["stage_instance_id"])
            kinds = {
                str(kind): int(count)
                for kind, count in self._conn.execute(
                    "SELECT attempt_kind, COUNT(*) FROM zai_stage_attempts "
                    "WHERE stage_instance_id = ? GROUP BY attempt_kind",
                    (instance,),
                )
            }
            originals = self._conn.execute(
                "SELECT id, artifact_hash, verdict, report_json, "
                "reused_from_verdict_id FROM zai_verdicts "
                "WHERE stage_instance_id = ? ORDER BY id",
                (instance,),
            ).fetchall()
            by_id = {int(item["id"]): item for item in originals}
            admitting = None
            for item in reversed(originals):
                if item["artifact_hash"] == row["content_hash"]:
                    admitting = item
                    break
            while (
                admitting is not None
                and admitting["reused_from_verdict_id"] is not None
                and int(admitting["reused_from_verdict_id"]) in by_id
            ):
                admitting = by_id[int(admitting["reused_from_verdict_id"])]
            judges = _judges(admitting)
            everything = [
                judge
                for item in originals
                if item["reused_from_verdict_id"] is None
                for judge in _judges(item)
            ]
            entries.append(
                {
                    "stage": str(row["stage"]),
                    "itemKey": str(row["item_key"]),
                    "artifactPath": str(row["path"]),
                    "artifactHash": str(row["content_hash"]),
                    "committedAt": str(row["committed_at"]),
                    "module": str(row["module"]),
                    "workflow": str(row["workflow"]),
                    "provenance": json.loads(row["provenance_json"])
                    if row["provenance_json"]
                    else {},
                    "attempts": {
                        "total": sum(kinds.values()),
                        "authoritative": kinds.get("authoritative", 0),
                        "feedback": kinds.get("feedback", 0),
                    },
                    "judges": judges,
                    "judgeTokens": _usage_total(judges),
                    "judgeTokensAllVerdicts": _usage_total(everything),
                    "tokenCoverage": _coverage(everything),
                }
            )
        return tuple(entries)

    def verdict_history(
        self,
        *,
        run_id: str,
        stage: str,
        item_key: str = SINGLETON_ITEM_KEY,
        since: str | None = None,
        limit: int = 50,
    ) -> tuple[VerdictRecord, ...]:
        """Return each verdict for an item, newest first, with reasons intact."""
        if limit < 1:
            raise ValidationError("invalid-limit", "limit must be positive.")
        if since is not None:
            try:
                instant = datetime.fromisoformat(since)
            except ValueError as exc:
                raise ValidationError(
                    "invalid-since", "since must be an ISO-8601 timestamp."
                ) from exc
            if instant.utcoffset() is None:
                raise ValidationError(
                    "invalid-since",
                    "since must carry a UTC offset, such as +00:00 or Z.",
                )
            # Stored values are UTC isoformat() text, which sorts by instant
            # with or without microseconds ("+" sorts before ".").
            since = instant.astimezone(UTC).isoformat()
        query = (
            "SELECT v.verdict, v.created_at, v.report_json "
            "FROM zai_verdicts v "
            "JOIN zai_stage_instances i ON i.id = v.stage_instance_id "
            "WHERE i.run_id = ? AND i.stage = ? AND i.item_key = ? "
        )
        params: tuple[object, ...] = (run_id, stage, item_key)
        if since is not None:
            query += "AND v.created_at >= ? "
            params += (since,)
        query += "ORDER BY v.id DESC LIMIT ?"
        rows = self._conn.execute(query, (*params, limit)).fetchall()
        return tuple(
            VerdictRecord(
                verdict=str(row["verdict"]),
                created_at=str(row["created_at"]),
                report=json.loads(str(row["report_json"])),
            )
            for row in rows
        )

    def finish_run(self, run_id: str, *, module: str, status: str) -> None:
        """Close one of this module's runs and recover its running attempts.

        Inside a caller's transaction the change joins it and the caller
        commits; otherwise it is committed here.
        """
        owns = not self._conn.in_transaction
        if owns:
            ensure_state_schema(self._conn)
            self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT module FROM zai_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if row is not None and row["module"] != module:
                raise ValidationError(
                    "run-identity-mismatch",
                    f"Run {run_id!r} belongs to a different module.",
                )
            finish_run(self._conn, run_id, status)
            if owns:
                self._conn.commit()
        except Exception:
            if owns and self._conn.in_transaction:
                self._conn.rollback()
            raise

    def finish_running_runs(
        self,
        *,
        module: str,
        status: str = "failed",
        idle_for: timedelta | None = None,
    ) -> tuple[str, ...]:
        """Terminalize this module's running runs and recover their attempts.

        ``idle_for`` spares every run that was created, or started or finished
        an attempt, more recently than that. A check in progress writes nothing,
        so choose more than the longest evaluation.
        """
        self._require_idle_connection("finish_running_runs")
        ensure_state_schema(self._conn)
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                "SELECT id, created_at FROM zai_runs "
                "WHERE module = ? AND status = 'running' "
                "ORDER BY created_at DESC, id DESC",
                (module,),
            ).fetchall()
            run_ids = tuple(
                str(row["id"])
                for row in rows
                if idle_for is None or self._idle(row, idle_for)
            )
            for run_id in run_ids:
                finish_run(self._conn, run_id, status)
            self._conn.commit()
            return run_ids
        except Exception:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    def _idle(self, run: sqlite3.Row, idle_for: timedelta) -> bool:
        stamps = [str(run["created_at"])]
        for row in self._conn.execute(
            "SELECT started_at, finished_at FROM zai_stage_attempts WHERE run_id = ?",
            (run["id"],),
        ):
            stamps.extend(str(value) for value in row if value is not None)
        cutoff = datetime.now(UTC) - idle_for
        try:
            instants = [datetime.fromisoformat(stamp) for stamp in stamps]
        except ValueError:
            return False  # an unreadable age never closes a run
        return all(
            (at if at.tzinfo else at.replace(tzinfo=UTC)) <= cutoff for at in instants
        )

    def run_is_open(self, run_id: str, *, module: str) -> bool:
        """Return whether one module-owned workflow run remains active."""
        self._require_idle_connection("run_is_open")
        row = self._conn.execute(
            "SELECT 1 FROM zai_runs WHERE id = ? AND module = ? AND status = 'running'",
            (run_id, module),
        ).fetchone()
        return row is not None

    def latest_committed_run(
        self,
        *,
        module: str,
        stage: str,
        item_key: str = SINGLETON_ITEM_KEY,
    ) -> str | None:
        """Find the newest committed run for a stage without exposing framework rows."""
        row = self._conn.execute(
            "SELECT a.run_id FROM zai_artifacts a "
            "JOIN zai_stage_instances i ON i.id = a.stage_instance_id "
            "JOIN zai_runs r ON r.id = i.run_id "
            "WHERE r.module = ? AND i.stage = ? AND i.item_key = ? "
            "AND a.committed_at IS NOT NULL ORDER BY a.id DESC LIMIT 1",
            (module, stage, item_key),
        ).fetchone()
        if row is None:
            return None
        return str(row["run_id"])

    def _allocate_attempt(self, request: StageEvaluationRequest) -> int:
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            open_run(
                self._conn,
                run_id=request.run_id,
                module=request.module,
                workflow=request.workflow,
            )
            recover_interrupted_attempts(self._conn, run_id=request.run_id)
            instance = stage_instance_id(
                self._conn,
                run_id=request.run_id,
                stage=request.stage,
                item_key=request.item_key,
            )
            self._enforce_attempt_limit(request)
            # An earlier attempt still running was stranded by a crash or a
            # failed write. If it is in fact alive, finishing restores it.
            self._conn.execute(
                "UPDATE zai_stage_attempts SET status = 'error', finished_at = ?, "
                "recovery_reason = 'recovered-stranded-attempt' "
                "WHERE stage_instance_id = ? AND status = 'running'",
                (datetime.now(UTC).isoformat(), instance),
            )
            row = self._conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS attempt "
                "FROM zai_stage_attempts WHERE stage_instance_id = ?",
                (instance,),
            ).fetchone()
            current = row["attempt"]
            attempt = int(current) + 1
            start_attempt(
                self._conn,
                run_id=request.run_id,
                stage=request.stage,
                attempt=attempt,
                item_key=request.item_key,
                attempt_kind=request.mode,
                provenance=request.provenance,
            )
            self._conn.commit()
            return attempt
        except Exception:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    def _enforce_attempt_limit(self, request: StageEvaluationRequest) -> None:
        """Refuse an attempt over the item's limit unless it would cost nothing."""
        limit = request.max_item_attempts
        if limit is None or request.mode != "authoritative":
            return
        scope = (request.module, request.stage, request.item_key)
        used = self._conn.execute(
            "SELECT COUNT(*) FROM zai_stage_attempts p "
            "JOIN zai_stage_instances i ON i.id = p.stage_instance_id "
            "JOIN zai_runs r ON r.id = i.run_id "
            "WHERE r.module = ? AND i.stage = ? AND i.item_key = ? "
            "AND p.attempt_kind = 'authoritative' "
            "AND p.id > (SELECT COALESCE(MAX(a.attempt_id), 0) FROM zai_artifacts a "
            "  JOIN zai_stage_instances ci ON ci.id = a.stage_instance_id "
            "  JOIN zai_runs cr ON cr.id = ci.run_id "
            "  WHERE cr.module = ? AND ci.stage = ? AND ci.item_key = ? "
            "  AND a.committed_at IS NOT NULL) "
            "AND NOT EXISTS (SELECT 1 FROM zai_verdicts v "
            "  WHERE v.attempt_id = p.id AND v.reused_from_verdict_id IS NOT NULL)",
            scope + scope,
        ).fetchone()[0]
        if used < limit or self._has_reusable_verdict(request):
            return
        raise GateRefusedError(
            "item-attempt-limit",
            f"Item {request.item_key!r} has used {used} of {limit} attempts at "
            f"stage {request.stage!r} since its last commit.",
            {"used": used, "limit": limit},
        )

    def _has_reusable_verdict(self, request: StageEvaluationRequest) -> bool:
        if request.force:
            return False
        raw = request.artifact_bytes
        if raw is None:
            try:
                raw = read_artifact_bytes(request.artifact_path)
            except FileNotFoundError:
                raw = b""
            except OSError:
                return False
        existing = latest_verdict(
            self._conn,
            request.stage,
            f"sha256:{hashlib.sha256(raw).hexdigest()}",
            gate_definition_fingerprint=gate_definition_fingerprint(
                module=request.module,
                stage=request.stage,
                checks=request.checks,
                input_projection_revision=request.input_projection_revision,
            ),
            semantic_input_fingerprint=semantic_input_fingerprint(
                request.semantic_inputs
            ),
            run_id=request.run_id,
            item_key=request.item_key,
            settled_only=True,
        )
        return existing is not None

    def _begin_recording(self) -> None:
        """Take the write lock for the result, waiting out other writers."""
        if self._conn.in_transaction:
            return  # a check wrote through this connection; its writes join
        _retry_locked(lambda: self._conn.execute("BEGIN IMMEDIATE"))

    def _terminalize_failed_attempt(
        self, request: StageEvaluationRequest, attempt: int
    ) -> None:
        try:
            self._conn.execute("BEGIN")
            fail_attempt(
                self._conn,
                run_id=request.run_id,
                stage=request.stage,
                attempt=attempt,
                item_key=request.item_key,
                reason="evaluation-failed",
            )
            self._conn.commit()
        except Exception:
            # Preserve the original gate failure if bookkeeping cannot be written.
            if self._conn.in_transaction:
                self._conn.rollback()

    def _require_idle_connection(self, operation: str) -> None:
        if self._conn.in_transaction:
            raise ValidationError(
                "runtime-active-transaction",
                f"StageRuntime.{operation} requires a connection with no active "
                "transaction.",
            )


def _judges(verdict_row: sqlite3.Row | None) -> list[dict[str, object]]:
    """The llm checks of one stored verdict, as requested/reported/usage records."""
    if verdict_row is None:
        return []
    report = json.loads(str(verdict_row["report_json"]))
    judges: list[dict[str, object]] = []
    for check in report.get("checks", []) if isinstance(report, dict) else []:
        meta = check.get("judge") if isinstance(check, Mapping) else None
        if not isinstance(meta, Mapping):
            continue
        usage = meta.get("tokenUsage")
        judges.append(
            {
                "checkId": check.get("id"),
                "status": check.get("status"),
                "provider": meta.get("provider"),
                "requestedModel": meta.get("model"),
                "reportedModels": list(meta.get("reportedModels") or []),
                "tokenUsage": dict(usage) if isinstance(usage, Mapping) else {},
                "engineCalls": int(meta.get("engineCalls") or 0),
                "usageReportedCalls": int(meta.get("usageReportedCalls") or 0),
                "samples": int(meta.get("samplesRequested") or 1),
            }
        )
    return judges


def _usage_total(judges: Sequence[Mapping[str, object]]) -> dict[str, object]:
    from zai_core.judge import _sum_usage

    total: dict[str, object] = {}
    for judge in judges:
        usage = judge.get("tokenUsage")
        if isinstance(usage, Mapping):
            total = _sum_usage(total, usage)
    return total


def _coverage(judges: Sequence[Mapping[str, object]]) -> dict[str, int]:
    return {
        "engineCalls": sum(int(j["engineCalls"]) for j in judges),  # type: ignore[call-overload]
        "usageReportedCalls": sum(int(j["usageReportedCalls"]) for j in judges),  # type: ignore[call-overload]
    }


def _report_reasons(report: Mapping[str, object]) -> list[Mapping[str, object]]:
    reasons: list[Mapping[str, object]] = []
    for reason in report.get("reasons", report.get("rejection_reasons", [])):
        if isinstance(reason, Mapping):
            reasons.append(reason)
    checks = report.get("checks", [])
    if isinstance(checks, list):
        for check in checks:
            if isinstance(check, Mapping):
                values = check.get("reasons", [])
                if isinstance(values, list):
                    reasons.extend(item for item in values if isinstance(item, Mapping))
    return reasons


__all__ = [
    "EvaluationMode",
    "StageCommitRequest",
    "StageEvaluationRequest",
    "StageEvaluationResult",
    "StageReport",
    "StageRuntime",
    "Verdict",
]
