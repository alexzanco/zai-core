from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from zai_core.errors import GateRefusedError, ValidationError
from zai_core.state import (
    StageRuntime,
    VerdictRecord,
    commit_guard,
    ensure_state_schema,
    finish_attempt,
    finish_run,
    latest_verdict,
    open_run,
    record_artifact,
    record_verdict,
    start_attempt,
)
from zai_core.state.fingerprint import (
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_state_schema(conn)
    return conn


def test_schema_is_idempotent_and_independent_of_user_version() -> None:
    conn = _conn()
    conn.execute("PRAGMA user_version = 17")
    ensure_state_schema(conn)
    version = conn.execute("SELECT MAX(version) FROM zai_schema_version").fetchone()[0]
    assert version == 5
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 17


def test_run_attempt_artifact_and_verdict_crud(tmp_path) -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="test", workflow="test-flow", meta={"x": 1})
    start_attempt(conn, run_id="run-1", stage="curate", attempt=1)
    finish_attempt(conn, run_id="run-1", stage="curate", attempt=1, status="green")
    raw = b'{"ok":true}'
    artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    path = tmp_path / "artifact.json"
    path.write_bytes(raw)
    record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        path=path,
        content_hash=artifact_hash,
        byte_size=len(raw),
    )
    report = {"verdict": "green"}
    record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        artifact_hash=artifact_hash,
        verdict="green",
        report=report,
        gate_definition_fingerprint="test-gate",
        semantic_input_fingerprint="test-input",
    )
    row = latest_verdict(conn, "curate", artifact_hash)
    assert row is not None
    assert json.loads(row["report_json"]) == report
    finish_run(conn, "run-1", "complete")
    assert conn.execute("SELECT status FROM zai_runs").fetchone()[0] == "complete"


def test_verdict_history_keeps_each_report_and_filters_item_since_and_limit() -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="test", workflow="test")
    digest = f"sha256:{hashlib.sha256(b'raw').hexdigest()}"
    reason = {"code": "STILL_MISSING", "path": "/name"}
    for attempt, item_key, timestamp in (
        (1, "one", "2026-09-28T09:00:00+00:00"),
        (2, "one", "2026-09-28T10:00:00+00:00"),
        (3, "one", "2026-09-28T11:00:00+00:00"),
        (1, "two", "2026-09-28T12:00:00+00:00"),
    ):
        verdict_id = record_verdict(
            conn,
            run_id="run-1",
            stage="curate",
            item_key=item_key,
            attempt=attempt,
            artifact_hash=digest,
            verdict="red",
            report={"checks": [{"reasons": [reason]}]},
            gate_definition_fingerprint="gate",
            semantic_input_fingerprint="input",
        )
        conn.execute(
            "UPDATE zai_verdicts SET created_at = ? WHERE id = ?",
            (timestamp, verdict_id),
        )
    conn.commit()

    runtime = StageRuntime(conn)
    records = runtime.verdict_history(run_id="run-1", stage="curate", item_key="one")
    assert len(records) == 3
    assert all(isinstance(record, VerdictRecord) for record in records)
    assert [record.created_at for record in records] == [
        "2026-09-28T11:00:00+00:00",
        "2026-09-28T10:00:00+00:00",
        "2026-09-28T09:00:00+00:00",
    ]
    assert all(record.report["checks"][0]["reasons"] == [reason] for record in records)
    assert (
        len(
            runtime.verdict_history(
                run_id="run-1",
                stage="curate",
                item_key="one",
                since="2026-09-28T10:00:00+00:00",
            )
        )
        == 2
    )
    assert (
        len(
            runtime.verdict_history(
                run_id="run-1", stage="curate", item_key="one", limit=1
            )
        )
        == 1
    )
    with pytest.raises(ValidationError, match="limit"):
        runtime.verdict_history(run_id="run-1", stage="curate", limit=0)
    with pytest.raises(ValidationError, match="since"):
        runtime.verdict_history(run_id="run-1", stage="curate", since="'bad' OR 1=1")


def test_validation_precedes_sql_constraints() -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="test", workflow="test")
    with pytest.raises(ValidationError):
        start_attempt(conn, run_id="run-1", stage="x", attempt=0)
    with pytest.raises(ValidationError):
        record_verdict(
            conn,
            run_id="run-1",
            stage="x",
            attempt=1,
            artifact_hash="not-a-hash",
            verdict="green",
            report={},
            gate_definition_fingerprint="test-gate",
            semantic_input_fingerprint="test-input",
        )


def test_commit_guard_green_and_edit_after_green_refusal(tmp_path) -> None:
    conn = _conn()
    conn.execute("CREATE TABLE domain_rows (value TEXT NOT NULL)")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    path = tmp_path / "artifact"
    raw = b"green bytes"
    path.write_bytes(raw)
    artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    gate_fingerprint = gate_definition_fingerprint(
        module="test", stage="emit", checks=[]
    )
    input_fingerprint = semantic_input_fingerprint()
    artifact_id = record_artifact(
        conn,
        run_id="run-1",
        stage="emit",
        attempt=1,
        path=path,
        content_hash=artifact_hash,
        byte_size=len(raw),
    )
    record_verdict(
        conn,
        run_id="run-1",
        stage="emit",
        attempt=1,
        artifact_hash=artifact_hash,
        verdict="green",
        report={"verdict": "green"},
        artifact_id=artifact_id,
        gate_definition_fingerprint=gate_fingerprint,
        semantic_input_fingerprint=input_fingerprint,
    )
    conn.commit()

    commit_guard(
        conn,
        stage="emit",
        artifact_path=path,
        run_id="run-1",
        gate_definition_fingerprint=gate_fingerprint,
        semantic_input_fingerprint=input_fingerprint,
        domain_write=lambda db, _raw: db.execute(
            "INSERT INTO domain_rows (value) VALUES ('written')"
        ),
    )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 1
    assert (
        conn.execute("SELECT committed_at FROM zai_artifacts").fetchone()[0] is not None
    )

    path.write_bytes(raw + b"!")
    with pytest.raises(GateRefusedError):
        commit_guard(
            conn,
            stage="emit",
            artifact_path=path,
            run_id="run-1",
            gate_definition_fingerprint=gate_fingerprint,
            semantic_input_fingerprint=input_fingerprint,
            domain_write=lambda db, _raw: db.execute(
                "INSERT INTO domain_rows (value) VALUES ('bad')"
            ),
        )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 1


def test_commit_guard_refuses_red_or_missing(tmp_path) -> None:
    conn = _conn()
    conn.execute("CREATE TABLE domain_rows (value TEXT NOT NULL)")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    path = tmp_path / "artifact"
    path.write_bytes(b"red")
    digest = f"sha256:{hashlib.sha256(b'red').hexdigest()}"
    gate_fingerprint = gate_definition_fingerprint(
        module="test", stage="curate", checks=[]
    )
    input_fingerprint = semantic_input_fingerprint()
    artifact_id = record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        path=path,
        content_hash=digest,
        byte_size=3,
    )
    record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        artifact_hash=digest,
        verdict="red",
        report={"verdict": "red"},
        artifact_id=artifact_id,
        gate_definition_fingerprint=gate_fingerprint,
        semantic_input_fingerprint=input_fingerprint,
    )
    conn.commit()
    with pytest.raises(GateRefusedError):
        commit_guard(
            conn,
            stage="curate",
            artifact_path=path,
            run_id="run-1",
            gate_definition_fingerprint=gate_fingerprint,
            semantic_input_fingerprint=input_fingerprint,
            domain_write=lambda db, _raw: db.execute(
                "INSERT INTO domain_rows (value) VALUES ('bad')"
            ),
        )


def test_commit_guard_owns_transaction_and_captured_bytes(tmp_path) -> None:
    conn = _conn()
    conn.execute("CREATE TABLE domain_rows (value TEXT NOT NULL)")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    raw = b'{"captured":true}'
    path = tmp_path / "artifact.json"
    path.write_bytes(raw)
    artifact_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    gate_fingerprint = gate_definition_fingerprint(
        module="test", stage="curate", checks=[]
    )
    input_fingerprint = semantic_input_fingerprint()
    artifact_id = record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        path=path,
        content_hash=artifact_hash,
        byte_size=len(raw),
    )
    record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        artifact_hash=artifact_hash,
        artifact_id=artifact_id,
        verdict="green",
        report={"verdict": "green"},
        gate_definition_fingerprint=gate_fingerprint,
        semantic_input_fingerprint=input_fingerprint,
    )
    conn.commit()

    def write(writer, captured: bytes) -> None:
        assert captured == raw
        writer.execute(
            "INSERT INTO domain_rows (value) VALUES (?)", (captured.decode(),)
        )
        with pytest.raises(ValidationError, match="owns transaction"):
            writer.execute("COMMIT")
        raise RuntimeError("domain write failed")

    with pytest.raises(RuntimeError, match="domain write failed"):
        commit_guard(
            conn,
            stage="curate",
            artifact_path=path,
            run_id="run-1",
            gate_definition_fingerprint=gate_fingerprint,
            semantic_input_fingerprint=input_fingerprint,
            domain_write=write,
        )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 0
    assert conn.execute("SELECT committed_at FROM zai_artifacts").fetchone()[0] is None


def test_ensure_state_schema_never_commits_caller_work() -> None:
    conn = _conn()
    conn.execute("CREATE TABLE scratch (value TEXT)")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO scratch VALUES ('uncommitted')")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM scratch").fetchone()[0] == 0


def test_ensure_state_schema_refuses_pending_migration_in_transaction() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValidationError, match="no active transaction") as exc:
        ensure_state_schema(conn)
    assert exc.value.code == "schema-migration-in-transaction"


def test_commit_guard_refuses_a_superseded_green(tmp_path) -> None:
    conn = _conn()
    conn.execute("CREATE TABLE domain_rows (value TEXT NOT NULL)")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    path = tmp_path / "artifact"
    raw = b"same bytes"
    path.write_bytes(raw)
    digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    artifact_id = record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        path=path,
        content_hash=digest,
        byte_size=len(raw),
    )
    identity = {
        "gate_definition_fingerprint": "gate",
        "semantic_input_fingerprint": "input",
    }
    record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=1,
        artifact_hash=digest,
        artifact_id=artifact_id,
        verdict="green",
        report={},
        **identity,
    )
    second_artifact = record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=2,
        path=path,
        content_hash=digest,
        byte_size=len(raw),
    )
    record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        attempt=2,
        artifact_hash=digest,
        artifact_id=second_artifact,
        verdict="red",
        report={},
        **identity,
    )
    conn.commit()

    with pytest.raises(GateRefusedError) as exc:
        commit_guard(
            conn,
            stage="curate",
            artifact_path=path,
            run_id="run-1",
            domain_write=lambda db, _raw: db.execute(
                "INSERT INTO domain_rows VALUES ('bad')"
            ),
            **identity,
        )
    assert exc.value.code == "green-verdict-superseded"
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 0


def test_stage_instance_requires_an_existing_run() -> None:
    from zai_core.state import stage_instance_id

    with pytest.raises(ValidationError) as exc:
        stage_instance_id(_conn(), run_id="missing", stage="curate")
    assert exc.value.code == "run-not-found"


def test_ensure_state_schema_enables_foreign_keys() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_open_run_refuses_a_foreign_module_reusing_a_run_id() -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="first", workflow="workflow")
    with pytest.raises(ValidationError) as exc:
        open_run(conn, run_id="run-1", module="second", workflow="workflow")
    assert exc.value.code == "run-identity-mismatch"


def test_raw_helper_emits_a_deprecation_warning() -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="test", workflow="test")
    with pytest.warns(DeprecationWarning):
        start_attempt(conn, run_id="run-1", stage="curate", attempt=1)


def test_deprecation_shims_delegate_to_the_ledger() -> None:
    import zai_core.state
    from zai_core.state import _ledger

    assert zai_core.state.start_attempt.__wrapped__ is _ledger.start_attempt
    assert zai_core.state.finish_attempt.__wrapped__ is _ledger.finish_attempt
    assert (
        zai_core.state.recover_interrupted_attempts.__wrapped__
        is _ledger.recover_interrupted_attempts
    )
    assert zai_core.state.record_artifact.__wrapped__ is _ledger.record_artifact
    assert zai_core.state.latest_verdict.__wrapped__ is _ledger.latest_verdict
    assert zai_core.state.record_verdict.__wrapped__ is _ledger.record_verdict


def _record(conn, verdict: str, created_at: str, **kwargs) -> None:
    kwargs.setdefault("attempt", 1)
    verdict_id = record_verdict(
        conn,
        run_id="run-1",
        stage="curate",
        verdict=verdict,
        report={"verdict": verdict},
        gate_definition_fingerprint="gate",
        semantic_input_fingerprint="input",
        **kwargs,
    )
    conn.execute(
        "UPDATE zai_verdicts SET created_at = ? WHERE id = ?", (created_at, verdict_id)
    )


def test_a_clock_stepped_back_does_not_revive_an_older_green(tmp_path) -> None:
    conn = _conn()
    conn.execute("CREATE TABLE domain_rows (value TEXT NOT NULL)")
    open_run(conn, run_id="run-1", module="test", workflow="test")
    path = tmp_path / "artifact"
    path.write_bytes(b"same bytes")
    digest = f"sha256:{hashlib.sha256(b'same bytes').hexdigest()}"
    artifact_id = record_artifact(
        conn,
        run_id="run-1",
        stage="curate",
        path=path,
        content_hash=digest,
        byte_size=10,
    )
    _record(
        conn,
        "green",
        "2026-09-28T11:00:00+00:00",
        artifact_hash=digest,
        artifact_id=artifact_id,
    )
    _record(
        conn,
        "red",
        "2026-09-28T10:00:00+00:00",
        artifact_hash=digest,
        artifact_id=artifact_id,
    )
    conn.commit()

    assert latest_verdict(conn, "curate", digest)["verdict"] == "red"
    history = StageRuntime(conn).verdict_history(run_id="run-1", stage="curate")
    assert [record.verdict for record in history] == ["red", "green"]
    report = StageRuntime(conn).report(
        run_id="run-1", stage="curate", artifact_path=path
    )
    assert [entry["verdict"] for entry in report.verdicts] == ["red", "green"]
    with pytest.raises(GateRefusedError):
        commit_guard(
            conn,
            stage="curate",
            artifact_path=path,
            run_id="run-1",
            gate_definition_fingerprint="gate",
            semantic_input_fingerprint="input",
            domain_write=lambda db, _raw: db.execute(
                "INSERT INTO domain_rows VALUES ('bad')"
            ),
        )


@pytest.mark.parametrize(
    ("since", "expected"),
    [
        ("2026-09-28T13:00:00+03:00", 2),
        ("2026-09-28T05:00:00-05:00", 2),
        ("2026-09-28T10:00:00Z", 2),
        # Stored values omit the microseconds when they are zero.
        ("2026-09-28T10:00:00.000001+00:00", 1),
        ("2026-09-28T09:59:59.999999+00:00", 2),
    ],
)
def test_history_since_compares_instants_not_text(since: str, expected: int) -> None:
    conn = _conn()
    open_run(conn, run_id="run-1", module="test", workflow="test")
    digest = f"sha256:{hashlib.sha256(b'raw').hexdigest()}"
    for attempt, timestamp in (
        (1, "2026-09-28T10:00:00+00:00"),
        (2, "2026-09-28T10:00:00.500000+00:00"),
    ):
        _record(conn, "red", timestamp, artifact_hash=digest, attempt=attempt)
    conn.commit()

    records = StageRuntime(conn).verdict_history(
        run_id="run-1", stage="curate", since=since
    )

    assert len(records) == expected


def test_history_refuses_a_since_without_an_offset() -> None:
    with pytest.raises(ValidationError, match="offset"):
        StageRuntime(_conn()).verdict_history(
            run_id="run-1", stage="curate", since="2026-09-28T10:00:00"
        )
