from __future__ import annotations

import sqlite3
import threading
import warnings
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from zai_core.errors import GateRefusedError, ValidationError
from zai_core.gate import NamedCheck
from zai_core.judge import JudgeOutcome
from zai_core.state import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    ensure_state_schema,
)


def _connection(path: Path | str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    ensure_state_schema(conn)
    return conn


def _request(
    path: Path, *, run_id: str = "run-1", item_key: str = "item-1"
) -> StageEvaluationRequest:
    return StageEvaluationRequest(
        semantic_inputs={},
        module="test",
        workflow="test-workflow",
        run_id=run_id,
        stage="curate",
        item_key=item_key,
        artifact_path=path,
        checks=(
            NamedCheck("valid", "deterministic", lambda _raw, _ctx: [], cacheable=True),
        ),
    )


def test_public_runtime_interface_owns_evaluate_report_and_commit(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    conn.execute("CREATE TABLE domain_rows (body BLOB NOT NULL)")
    conn.commit()
    runtime = StageRuntime(conn)

    result = runtime.evaluate(_request(artifact))
    report = runtime.report(
        run_id="run-1", stage="curate", item_key="item-1", artifact_path=artifact
    )
    runtime.commit(
        StageCommitRequest(
            semantic_inputs={},
            module="test",
            run_id="run-1",
            stage="curate",
            item_key="item-1",
            artifact_path=artifact,
            checks=(NamedCheck("valid", "deterministic", lambda _raw, _ctx: []),),
            domain_write=lambda writer, raw: writer.execute(
                "INSERT INTO domain_rows VALUES (?)", (raw,)
            ),
        )
    )

    assert result.verdict == "green"
    assert report.artifact_hash
    assert conn.execute("SELECT body FROM domain_rows").fetchone()[0] == b"{}"
    assert (
        runtime.report(
            run_id="run-1", stage="curate", item_key="item-1", artifact_path=artifact
        ).committed_at
        is not None
    )


def test_stage_runtime_evaluate_emits_no_deprecation_warnings(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    conn.execute("CREATE TABLE domain_rows (body BLOB NOT NULL)")
    conn.commit()
    runtime = StageRuntime(conn)

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        runtime.evaluate(_request(artifact))
        runtime.report(
            run_id="run-1", stage="curate", item_key="item-1", artifact_path=artifact
        )
        runtime.commit(
            StageCommitRequest(
                semantic_inputs={},
                module="test",
                run_id="run-1",
                stage="curate",
                item_key="item-1",
                artifact_path=artifact,
                checks=_request(artifact).checks,
                domain_write=lambda writer, raw: writer.execute(
                    "INSERT INTO domain_rows VALUES (?)", (raw,)
                ),
            )
        )
        runtime.finish_running_runs(module="test")

    assert not [
        warning for warning in captured if warning.category is DeprecationWarning
    ]


def test_raw_lifecycle_helpers_still_emit_deprecation_warnings(tmp_path: Path) -> None:
    from zai_core.state import (
        finish_attempt,
        latest_verdict,
        open_run,
        record_artifact,
        record_verdict,
        recover_interrupted_attempts,
        start_attempt,
    )

    raw = b"{}"
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(raw)
    artifact_hash = "sha256:" + __import__("hashlib").sha256(raw).hexdigest()
    conn = _connection()
    open_run(conn, run_id="run-1", module="test", workflow="test")
    with pytest.warns(DeprecationWarning):
        start_attempt(conn, run_id="run-1", stage="curate", attempt=1)
    with pytest.warns(DeprecationWarning):
        finish_attempt(conn, run_id="run-1", stage="curate", attempt=1, status="green")
    with pytest.warns(DeprecationWarning):
        record_artifact(
            conn,
            run_id="run-1",
            stage="curate",
            path=artifact,
            content_hash=artifact_hash,
            byte_size=len(raw),
            attempt=1,
        )
    with pytest.warns(DeprecationWarning):
        record_verdict(
            conn,
            run_id="run-1",
            stage="curate",
            attempt=1,
            artifact_hash=artifact_hash,
            verdict="green",
            report={},
            gate_definition_fingerprint="gate",
            semantic_input_fingerprint="input",
        )
    with pytest.warns(DeprecationWarning):
        latest_verdict(conn, "curate", artifact_hash)
    with pytest.warns(DeprecationWarning):
        recover_interrupted_attempts(conn)


def test_evaluate_terminalizes_its_attempt_when_the_gate_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    runtime = StageRuntime(conn)

    def fail_gate(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("gate failed")

    monkeypatch.setattr("zai_core.gate.run_gate", fail_gate)
    with pytest.raises(RuntimeError, match="gate failed"):
        runtime.evaluate(_request(artifact))

    attempt = conn.execute(
        "SELECT status, recovery_reason, finished_at FROM zai_stage_attempts"
    ).fetchone()
    assert tuple(attempt[:2]) == ("error", "evaluation-failed")
    assert datetime.fromisoformat(attempt["finished_at"]).utcoffset() == UTC.utcoffset(
        None
    )
    assert conn.execute("SELECT status FROM zai_runs").fetchone()[0] == "running"


def test_report_bounds_history_and_marks_truncation(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    runtime = StageRuntime(_connection())

    for _ in range(60):
        runtime.evaluate(_request(artifact))

    report = runtime.report(
        run_id="run-1",
        stage="curate",
        item_key="item-1",
        artifact_path=artifact,
        max_history=50,
    )
    assert len(report.verdicts) <= 50
    assert len(report.verdict_lineage) <= 50
    assert report.truncated is True
    assert report.as_dict()["truncated"] is True


def test_feedback_is_non_persisting_but_authoritative_persists(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    runtime = StageRuntime(conn)

    feedback = runtime.evaluate(replace(_request(artifact), mode="feedback"))
    authoritative = runtime.evaluate(_request(artifact))

    assert feedback.verdict == authoritative.verdict == "green"
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1
    kinds = [
        row[0] for row in conn.execute("SELECT attempt_kind FROM zai_stage_attempts")
    ]
    assert kinds == ["feedback", "authoritative"]


def test_identical_judged_artifact_reuses_green_instead_of_flipping_red(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "draft.mdx"
    artifact.write_text("Unchanged draft")
    conn = _connection()
    runtime = StageRuntime(conn)
    calls = 0

    def unstable_judge(_raw: bytes, _ctx: dict[str, object]) -> JudgeOutcome:
        nonlocal calls
        calls += 1
        if calls == 1:
            return JudgeOutcome("pass", (), {})
        return JudgeOutcome(
            "fail", ({"code": "LANGUAGE", "message": "Re-rolled failure"},), {}
        )

    request = replace(
        _request(artifact),
        stage="draft",
        checks=(
            NamedCheck("present", "deterministic", lambda _raw, _ctx: []),
            NamedCheck("draft-language", "llm", unstable_judge),
        ),
        semantic_inputs={"brief": "sha256:" + "b" * 64},
    )
    first = runtime.evaluate(request)
    second = runtime.evaluate(request)
    rows = conn.execute(
        "SELECT id, verdict, reused_from_verdict_id, artifact_hash, "
        "gate_definition_fingerprint, semantic_input_fingerprint "
        "FROM zai_verdicts ORDER BY id"
    ).fetchall()
    assert first.verdict == second.verdict == "green"
    assert second.reused is True
    assert calls == 1
    assert all(
        rows[0][key] == rows[1][key]
        for key in (
            "artifact_hash",
            "gate_definition_fingerprint",
            "semantic_input_fingerprint",
        )
    )
    assert rows[1]["reused_from_verdict_id"] == rows[0]["id"]
    assert second.report["reusedFromVerdictId"] == rows[0]["id"]


def test_runtime_refuses_active_transaction_and_preserves_unrelated_work(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    runtime = StageRuntime(conn)
    conn.execute("CREATE TABLE domain_rows (value TEXT)")
    conn.execute("INSERT INTO domain_rows VALUES ('unrelated')")

    with pytest.raises(ValidationError, match="no active transaction"):
        runtime.evaluate(_request(artifact))
    assert conn.execute("SELECT value FROM domain_rows").fetchone()[0] == "unrelated"
    conn.rollback()
    runtime.evaluate(_request(artifact))
    conn.execute("INSERT INTO domain_rows VALUES ('unrelated')")
    with pytest.raises(ValidationError, match="no active transaction"):
        runtime.commit(
            StageCommitRequest(
                semantic_inputs={},
                module="test",
                run_id="run-1",
                stage="curate",
                item_key="item-1",
                artifact_path=artifact,
                checks=(NamedCheck("valid", "deterministic", lambda _raw, _ctx: []),),
                domain_write=lambda _writer, _raw: None,
            )
        )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 1


def test_commit_rejects_toctou_replacement_and_rolls_back(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    conn.execute("CREATE TABLE domain_rows (value TEXT)")
    conn.commit()
    runtime = StageRuntime(conn)
    runtime.evaluate(_request(artifact))
    artifact.write_bytes(b'{"changed":true}')

    with pytest.raises(GateRefusedError):
        runtime.commit(
            StageCommitRequest(
                semantic_inputs={},
                module="test",
                run_id="run-1",
                stage="curate",
                item_key="item-1",
                artifact_path=artifact,
                checks=(NamedCheck("valid", "deterministic", lambda _raw, _ctx: []),),
                domain_write=lambda writer, _raw: writer.execute(
                    "INSERT INTO domain_rows VALUES ('bad')"
                ),
            )
        )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 0


def test_attempt_allocation_is_serialized_across_connections(tmp_path: Path) -> None:
    database = tmp_path / "state.sqlite"
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    _connection(database).close()
    barrier = threading.Barrier(2)
    failures: list[Exception] = []

    def evaluate() -> None:
        try:
            conn = _connection(database)
            barrier.wait()
            StageRuntime(conn).evaluate(_request(artifact))
            conn.close()
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    threads = [threading.Thread(target=evaluate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not failures
    conn = _connection(database)
    attempts = conn.execute("SELECT attempt FROM zai_stage_attempts ORDER BY attempt")
    assert [row[0] for row in attempts] == [1, 2]


def test_runtime_requires_a_row_factory() -> None:
    with pytest.raises(ValidationError) as exc:
        StageRuntime(sqlite3.connect(":memory:"))
    assert exc.value.code == "runtime-row-factory-required"


def test_report_succeeds_on_the_contracted_connection(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    runtime = StageRuntime(_connection())
    runtime.evaluate(_request(artifact))
    assert runtime.report(
        run_id="run-1", stage="curate", item_key="item-1", artifact_path=artifact
    ).artifact_hash


def test_latest_committed_run_is_scoped_by_module_and_item_key(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    conn = _connection()
    conn.execute("CREATE TABLE domain_rows (body BLOB NOT NULL)")
    conn.commit()
    runtime = StageRuntime(conn)
    for module, run_id in (("one", "run-one"), ("two", "run-two")):
        request = replace(_request(artifact, run_id=run_id), module=module)
        runtime.evaluate(request)
        runtime.commit(
            StageCommitRequest(
                semantic_inputs={},
                module=module,
                run_id=run_id,
                stage="curate",
                item_key="item-1",
                artifact_path=artifact,
                checks=request.checks,
                domain_write=lambda writer, raw: writer.execute(
                    "INSERT INTO domain_rows VALUES (?)", (raw,)
                ),
            )
        )
    assert (
        runtime.latest_committed_run(module="one", stage="curate", item_key="item-1")
        == "run-one"
    )
    assert (
        runtime.latest_committed_run(module="two", stage="curate", item_key="item-1")
        == "run-two"
    )
