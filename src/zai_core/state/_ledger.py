"""Framework-owned row-level stage state SQL. Not a consumer import path."""
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from zai_core.errors import GateRefusedError, IoError, ValidationError
from zai_core.state.migrations import ensure_state_schema, refuse_newer_store

_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
# What SQLite skips before the first keyword of a statement: blanks, empty
# statements and comments. execute() runs one statement, so that keyword
# decides whether it ends or opens a transaction. END is COMMIT.
_TRANSACTION_CONTROL_RE = re.compile(
    r"(?:[\s;\ufeff]|--[^\n]*|/\*(?:[^*]|\*(?!/))*(?:\*/|\Z))*"
    r"(?:BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b",
    re.I,
)
_RUN_STATUSES = {"running", "complete", "needs_review", "failed"}
_ATTEMPT_STATUSES = {"running", "green", "red", "error"}
_ATTEMPT_KINDS = {"authoritative", "feedback"}
_VERDICTS = {"green", "red", "error"}
SINGLETON_ITEM_KEY = "__singleton__"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _one_of(value: str, allowed: set[str], field: str) -> None:
    if value not in allowed:
        raise ValidationError(
            f"invalid-{field.replace('_', '-')}",
            f"{field} must be one of: {', '.join(sorted(allowed))}.",
        )


def _hash(value: str) -> None:
    if not _HASH_RE.fullmatch(value):
        raise ValidationError(
            "invalid-artifact-hash",
            "Artifact hashes must use sha256:<64 lowercase hex>.",
        )


_MAX_PROVENANCE_KEYS = 64
_MAX_PROVENANCE_VALUE = 1024


def provenance_json(provenance: Mapping[str, str] | None) -> str | None:
    """Validate experiment provenance and serialize it canonically (or None)."""
    if not provenance:
        return None
    if len(provenance) > _MAX_PROVENANCE_KEYS:
        raise ValidationError(
            "invalid-provenance",
            f"provenance holds at most {_MAX_PROVENANCE_KEYS} keys.",
        )
    for key, value in provenance.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise ValidationError(
                "invalid-provenance",
                "provenance maps non-empty string keys to string values.",
            )
        if len(value) > _MAX_PROVENANCE_VALUE:
            raise ValidationError(
                "invalid-provenance",
                f"provenance value for {key!r} exceeds {_MAX_PROVENANCE_VALUE} characters.",
            )
    return json.dumps(
        dict(provenance), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def open_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    module: str,
    workflow: str,
    meta: Mapping[str, object] | None = None,
) -> None:
    """Open an idempotent module-supplied workflow run."""
    ensure_state_schema(conn)
    conn.execute(
        "INSERT OR IGNORE INTO zai_runs "
        "(id, module, workflow, status, created_at, meta_json) "
        "VALUES (?, ?, ?, 'running', ?, ?)",
        (
            run_id,
            module,
            workflow,
            _now(),
            json.dumps(meta, sort_keys=True, separators=(",", ":")) if meta else None,
        ),
    )
    row = conn.execute(
        "SELECT module, workflow FROM zai_runs WHERE id = ?", (run_id,)
    ).fetchone()
    if row is None:  # pragma: no cover - protected by the insert above
        raise ValidationError("run-not-found", f"Run {run_id!r} does not exist.")
    if row["module"] != module or row["workflow"] != workflow:
        raise ValidationError(
            "run-identity-mismatch",
            f"Run {run_id!r} is already associated with a different module or workflow.",
        )


def finish_run(conn: sqlite3.Connection, run_id: str, status: str) -> None:
    _one_of(status, _RUN_STATUSES - {"running"}, "run_status")
    refuse_newer_store(conn)
    cursor = conn.execute(
        "UPDATE zai_runs SET status = ?, finished_at = ? WHERE id = ?",
        (status, _now(), run_id),
    )
    if cursor.rowcount == 0:
        raise ValidationError("run-not-found", f"Run {run_id!r} does not exist.")
    recover_interrupted_attempts(conn, run_id=run_id)


def stage_instance_id(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    item_key: str = SINGLETON_ITEM_KEY,
) -> int:
    """Return the stable, first-class stage instance for a run item."""
    if not item_key:
        raise ValidationError("invalid-item-key", "item_key cannot be empty.")
    run = conn.execute("SELECT 1 FROM zai_runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise ValidationError("run-not-found", f"Run {run_id!r} does not exist.")
    conn.execute(
        "INSERT OR IGNORE INTO zai_stage_instances "
        "(run_id, stage, item_key, created_at) VALUES (?, ?, ?, ?)",
        (run_id, stage, item_key, _now()),
    )
    row = conn.execute(
        "SELECT id FROM zai_stage_instances WHERE run_id = ? AND stage = ? AND item_key = ?",
        (run_id, stage, item_key),
    ).fetchone()
    if row is None:  # pragma: no cover - protected by the insert above
        raise ValidationError(
            "stage-instance-not-found", "Stage instance could not be created."
        )
    return int(row["id"])


def _attempt_id(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    item_key: str,
    attempt: int,
    create_if_missing: bool = False,
) -> tuple[int, int]:
    instance = stage_instance_id(conn, run_id=run_id, stage=stage, item_key=item_key)
    row = conn.execute(
        "SELECT id FROM zai_stage_attempts WHERE stage_instance_id = ? AND attempt = ?",
        (instance, attempt),
    ).fetchone()
    if row is None and create_if_missing:
        cursor = conn.execute(
            "INSERT INTO zai_stage_attempts "
            "(stage_instance_id, run_id, stage, attempt, attempt_kind, status, started_at) "
            "VALUES (?, ?, ?, ?, 'authoritative', 'running', ?)",
            (instance, run_id, stage, attempt, _now()),
        )
        return instance, int(cursor.lastrowid)
    if row is None:
        raise ValidationError(
            "attempt-not-found",
            f"Attempt {attempt} for stage {stage!r} does not exist.",
        )
    return instance, int(row["id"])


def start_attempt(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    attempt: int,
    item_key: str = SINGLETON_ITEM_KEY,
    attempt_kind: str = "authoritative",
    provenance: Mapping[str, str] | None = None,
) -> int:
    if attempt < 1:
        raise ValidationError("invalid-attempt", "Attempt must be at least 1.")
    _one_of(attempt_kind, _ATTEMPT_KINDS, "attempt_kind")
    instance = stage_instance_id(conn, run_id=run_id, stage=stage, item_key=item_key)
    cursor = conn.execute(
        "INSERT INTO zai_stage_attempts "
        "(stage_instance_id, run_id, stage, attempt, attempt_kind, status, "
        "started_at, provenance_json) VALUES (?, ?, ?, ?, ?, 'running', ?, ?)",
        (
            instance,
            run_id,
            stage,
            attempt,
            attempt_kind,
            _now(),
            provenance_json(provenance),
        ),
    )
    return int(cursor.lastrowid)


def finish_attempt(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    attempt: int,
    status: str,
    item_key: str = SINGLETON_ITEM_KEY,
) -> None:
    _one_of(status, _ATTEMPT_STATUSES - {"running"}, "attempt_status")
    instance, _ = _attempt_id(
        conn, run_id=run_id, stage=stage, item_key=item_key, attempt=attempt
    )
    cursor = conn.execute(
        # An attempt that was recovered as stranded and then finishes was
        # alive after all, so the recovery note goes.
        "UPDATE zai_stage_attempts SET status = ?, finished_at = ?, "
        "recovery_reason = NULL WHERE stage_instance_id = ? AND attempt = ?",
        (status, _now(), instance, attempt),
    )
    if cursor.rowcount == 0:
        raise ValidationError("attempt-not-found", f"Attempt {attempt} does not exist.")


def recover_interrupted_attempts(
    conn: sqlite3.Connection, *, run_id: str | None = None
) -> int:
    """Terminalize attempts stranded running after their run became terminal."""
    cursor = conn.execute(
        "UPDATE zai_stage_attempts SET status = 'error', finished_at = ?, "
        "recovery_reason = 'recovered-interrupted-attempt' "
        "WHERE status = 'running' AND run_id IN "
        "(SELECT id FROM zai_runs WHERE status != 'running')"
        + (" AND run_id = ?" if run_id is not None else ""),
        ((_now(), run_id) if run_id is not None else (_now(),)),
    )
    return cursor.rowcount


def fail_attempt(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    attempt: int,
    item_key: str = SINGLETON_ITEM_KEY,
    reason: str,
) -> int:
    """Terminalize one running attempt whose evaluation raised. Returns rows changed."""
    cursor = conn.execute(
        "UPDATE zai_stage_attempts SET status = 'error', finished_at = ?, "
        "recovery_reason = ? WHERE run_id = ? AND stage = ? AND attempt = ? "
        "AND stage_instance_id = (SELECT id FROM zai_stage_instances "
        "WHERE run_id = ? AND stage = ? AND item_key = ?) AND status = 'running'",
        (
            _now(),
            reason,
            run_id,
            stage,
            attempt,
            run_id,
            stage,
            item_key,
        ),
    )
    return cursor.rowcount


def record_artifact(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    path: str | Path,
    content_hash: str,
    byte_size: int,
    attempt: int = 1,
    item_key: str = SINGLETON_ITEM_KEY,
) -> int:
    _hash(content_hash)
    if byte_size < 0:
        raise ValidationError("invalid-byte-size", "byte_size cannot be negative.")
    instance, attempt_id = _attempt_id(
        conn,
        run_id=run_id,
        stage=stage,
        item_key=item_key,
        attempt=attempt,
        create_if_missing=True,
    )
    cursor = conn.execute(
        "INSERT INTO zai_artifacts "
        "(stage_instance_id, attempt_id, run_id, stage, path, content_hash, byte_size, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            instance,
            attempt_id,
            run_id,
            stage,
            str(path),
            content_hash,
            byte_size,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def latest_verdict(
    conn: sqlite3.Connection,
    stage: str,
    artifact_hash: str,
    *,
    gate_definition_fingerprint: str | None = None,
    semantic_input_fingerprint: str | None = None,
    green_only: bool = False,
    run_id: str | None = None,
    item_key: str | None = None,
    settled_only: bool = False,
) -> sqlite3.Row | None:
    """Find a verdict by the full evaluation identity when fingerprints are set."""
    _hash(artifact_hash)
    where = ["stage = ?", "artifact_hash = ?"]
    params: list[str] = [stage, artifact_hash]
    if gate_definition_fingerprint is not None:
        where.append("gate_definition_fingerprint = ?")
        params.append(gate_definition_fingerprint)
    if semantic_input_fingerprint is not None:
        where.append("semantic_input_fingerprint = ?")
        params.append(semantic_input_fingerprint)
    if green_only:
        where.append("verdict = 'green'")
    if run_id is not None:
        where.append("run_id = ?")
        params.append(run_id)
    if item_key is not None:
        where.append(
            "stage_instance_id IN (SELECT id FROM zai_stage_instances WHERE item_key = ?)"
        )
        params.append(item_key)
    if settled_only:
        where.append("verdict IN ('green', 'red')")
    return conn.execute(
        "SELECT * FROM zai_verdicts WHERE "
        + " AND ".join(where)
        + " ORDER BY id DESC LIMIT 1",
        params,
    ).fetchone()


def record_verdict(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    stage: str,
    attempt: int,
    artifact_hash: str,
    verdict: str,
    report: Mapping[str, object],
    item_key: str = SINGLETON_ITEM_KEY,
    artifact_id: int | None = None,
    gate_definition_fingerprint: str,
    semantic_input_fingerprint: str,
    reused_from_verdict_id: int | None = None,
) -> int:
    _hash(artifact_hash)
    _one_of(verdict, _VERDICTS, "verdict")
    if attempt < 1:
        raise ValidationError("invalid-attempt", "Attempt must be at least 1.")
    instance, attempt_id = _attempt_id(
        conn,
        run_id=run_id,
        stage=stage,
        item_key=item_key,
        attempt=attempt,
        create_if_missing=True,
    )
    if artifact_id is None:
        artifact_id = record_artifact(
            conn,
            run_id=run_id,
            stage=stage,
            item_key=item_key,
            attempt=attempt,
            path="<unmaterialized-artifact>",
            content_hash=artifact_hash,
            byte_size=0,
        )
    artifact = conn.execute(
        "SELECT stage_instance_id, attempt_id, content_hash FROM zai_artifacts WHERE id = ?",
        (artifact_id,),
    ).fetchone()
    if (
        artifact is None
        or int(artifact["stage_instance_id"]) != instance
        or int(artifact["attempt_id"]) != attempt_id
        or str(artifact["content_hash"]) != artifact_hash
    ):
        raise ValidationError(
            "artifact-lineage-mismatch",
            "Verdict must reference its exact attempt artifact.",
        )
    cursor = conn.execute(
        "INSERT INTO zai_verdicts "
        "(stage_instance_id, attempt_id, artifact_id, run_id, stage, attempt, artifact_hash, "
        "gate_definition_fingerprint, semantic_input_fingerprint, verdict, report_json, "
        "reused_from_verdict_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            instance,
            attempt_id,
            artifact_id,
            run_id,
            stage,
            attempt,
            artifact_hash,
            gate_definition_fingerprint,
            semantic_input_fingerprint,
            verdict,
            json.dumps(
                report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ),
            reused_from_verdict_id,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _transaction_ended() -> ValidationError:
    return ValidationError(
        "guard-transaction-ended",
        "The commit guard's transaction ended inside domain_write; writes made "
        "before that may be committed without the artifact receipt.",
    )


class RestrictedWriter:
    """The callback's deliberately small view of a guard-owned connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, parameters: object = ()) -> sqlite3.Cursor:
        self._check(sql)
        return self._conn.execute(sql, parameters)

    def executemany(self, sql: str, parameters: object) -> sqlite3.Cursor:
        self._check(sql)
        return self._conn.executemany(sql, parameters)

    def _check(self, sql: str) -> None:
        if _TRANSACTION_CONTROL_RE.match(sql):
            raise ValidationError(
                "guard-transaction-control-forbidden",
                "The commit guard owns transaction control.",
            )
        # Without a transaction every statement would commit by itself.
        if not self._conn.in_transaction:
            raise _transaction_ended()


def read_artifact_bytes(path: str | Path) -> bytes:
    """Read an artifact exactly once, refusing symlinks and non-regular files.

    Artifacts often sit in a directory the author can write. Following a
    symlink there would let the author point trusted code at any host file,
    and re-reading the path would let it swap bytes between reads. Callers hash
    and use the bytes returned here; they never open the path again.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"artifact is not a regular file: {path}")
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


# Migration 005 gave the tables their zai_* names.
_FIRST_ZAI_TABLES_VERSION = 5


def commit_guard(
    conn: sqlite3.Connection,
    *,
    stage: str,
    artifact_path: str | Path,
    domain_write: Callable[[RestrictedWriter, bytes], object],
    run_id: str | None = None,
    item_key: str = SINGLETON_ITEM_KEY,
    gate_definition_fingerprint: str | None = None,
    semantic_input_fingerprint: str | None = None,
    artifact_bytes: bytes | None = None,
) -> object:
    """Atomically write exactly the captured green artifact bytes to the domain."""
    path = Path(artifact_path)
    raw = artifact_bytes
    if raw is None:
        try:
            raw = read_artifact_bytes(path)
        except OSError as exc:
            raise IoError(
                "artifact-read-failed", f"Could not read artifact {path}: {exc}"
            ) from exc
    artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    if (
        run_id is None
        or gate_definition_fingerprint is None
        or semantic_input_fingerprint is None
    ):
        raise GateRefusedError(
            "evaluation-identity-required",
            "commit_guard requires current run and evaluation fingerprints.",
        )
    if conn.in_transaction:
        raise ValidationError(
            "guard-active-transaction",
            "commit_guard requires a connection with no active transaction.",
        )
    try:
        conn.execute("BEGIN IMMEDIATE")
        if refuse_newer_store(conn) < _FIRST_ZAI_TABLES_VERSION:
            raise ValidationError(
                "state-schema-missing",
                "This store has no current state schema, so it holds no verdict. "
                "Call zai_core.state.ensure_state_schema(conn) or "
                "StageRuntime.evaluate on it first.",
            )
        instance = stage_instance_id(
            conn, run_id=run_id, stage=stage, item_key=item_key
        )
        # Idempotency: these bytes were already committed in this stage
        # instance (a retry after a crash past COMMIT, an Archon resume, or a
        # concurrent commit that won the IMMEDIATE lock). Never re-run the
        # domain write; hand back what the first commit returned.
        done = conn.execute(
            "SELECT id, committed_at, commit_result_json FROM zai_artifacts "
            "WHERE stage_instance_id = ? AND content_hash = ? "
            "AND committed_at IS NOT NULL ORDER BY id LIMIT 1",
            (instance, artifact_hash),
        ).fetchone()
        if done is not None:
            conn.rollback()
            if done["commit_result_json"] is None:
                raise GateRefusedError(
                    "already-committed",
                    "These bytes were already committed for this stage instance; "
                    "the first commit's result was not JSON and cannot be replayed.",
                    {
                        "artifactHash": artifact_hash,
                        "committedAt": done["committed_at"],
                    },
                )
            return json.loads(str(done["commit_result_json"]))
        row = conn.execute(
            "SELECT v.id, v.artifact_id, v.verdict FROM zai_verdicts v "
            "WHERE v.stage_instance_id = ? AND v.artifact_hash = ? "
            "AND v.gate_definition_fingerprint = ? AND v.semantic_input_fingerprint = ? "
            "ORDER BY v.id DESC LIMIT 1",
            (
                instance,
                artifact_hash,
                gate_definition_fingerprint,
                semantic_input_fingerprint,
            ),
        ).fetchone()
        if row is None:
            raise GateRefusedError(
                "green-verdict-required",
                "No matching current green verdict exists for the guarded bytes and evaluation identity.",
            )
        if row["verdict"] != "green":
            raise GateRefusedError(
                "green-verdict-superseded",
                "A newer non-green verdict supersedes the green verdict for these bytes.",
            )
        try:
            result = domain_write(RestrictedWriter(conn), raw)
        except Exception as exc:
            # SQLite itself rolls back on some errors; those stay as they are.
            if not conn.in_transaction and not isinstance(exc, sqlite3.Error):
                raise _transaction_ended() from exc
            raise
        if not conn.in_transaction:
            raise _transaction_ended()
        try:
            result_json: str | None = json.dumps(
                result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
        except (TypeError, ValueError):
            result_json = None
        artifact_id = int(row["artifact_id"])
        cursor = conn.execute(
            "UPDATE zai_artifacts SET committed_at = ?, commit_result_json = ? "
            "WHERE id = ?",
            (_now(), result_json, artifact_id),
        )
        if cursor.rowcount != 1:
            raise GateRefusedError(
                "artifact-not-found", "Green verdict has no exact artifact receipt."
            )
        conn.commit()
        return result
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
