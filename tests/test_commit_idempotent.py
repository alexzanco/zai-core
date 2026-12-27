"""commit_guard is idempotent per stage instance and artifact bytes (REV-P1-022)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from zai_core.errors import GateRefusedError, ValidationError
from zai_core.gate import NamedCheck
from zai_core.state import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    ensure_state_schema,
)
from zai_core.state.migrations import MIGRATIONS

CHECKS = [NamedCheck("present", "deterministic", lambda raw, ctx: [])]
INPUTS = {"source": "sha256:" + "1" * 64}


def _setup(tmp_path: Path) -> tuple[sqlite3.Connection, Path]:
    conn = sqlite3.connect(tmp_path / "state.db")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, body BLOB)")
    conn.commit()
    artifact = tmp_path / "artifact.json"
    artifact.write_text('{"ok": true}\n')
    return conn, artifact


def _evaluate(conn: sqlite3.Connection, artifact: Path, item: str = "i") -> None:
    result = StageRuntime(conn).evaluate(
        StageEvaluationRequest(
            module="m",
            workflow="w",
            run_id="r1",
            stage="s",
            item_key=item,
            artifact_path=artifact,
            checks=CHECKS,
            semantic_inputs=INPUTS,
        )
    )
    assert result.verdict == "green"


def _commit(conn, artifact, write, item: str = "i"):
    return StageRuntime(conn).commit(
        StageCommitRequest(
            module="m",
            run_id="r1",
            stage="s",
            item_key=item,
            artifact_path=artifact,
            checks=CHECKS,
            semantic_inputs=INPUTS,
            domain_write=write,
        )
    )


def _append(writer, raw: bytes) -> dict[str, object]:
    cursor = writer.execute("INSERT INTO events (body) VALUES (?)", (raw,))
    return {"eventId": int(cursor.lastrowid)}


def _events(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


def test_second_commit_returns_first_result_without_writing(tmp_path: Path) -> None:
    conn, artifact = _setup(tmp_path)
    _evaluate(conn, artifact)
    first = _commit(conn, artifact, _append)
    second = _commit(conn, artifact, _append)
    assert first == second == {"eventId": 1}
    assert _events(conn) == 1


def test_retry_after_reevaluation_is_still_one_write(tmp_path: Path) -> None:
    conn, artifact = _setup(tmp_path)
    _evaluate(conn, artifact)
    _commit(conn, artifact, _append)
    _evaluate(conn, artifact)  # e.g. a resumed workflow re-runs the gate
    assert _commit(conn, artifact, _append) == {"eventId": 1}
    assert _events(conn) == 1


def test_non_json_result_refuses_replay_instead_of_rewriting(tmp_path: Path) -> None:
    conn, artifact = _setup(tmp_path)
    _evaluate(conn, artifact)

    def write(writer, raw):
        writer.execute("INSERT INTO events (body) VALUES (?)", (raw,))
        return object()

    _commit(conn, artifact, write)
    with pytest.raises(GateRefusedError) as caught:
        _commit(conn, artifact, write)
    assert caught.value.code == "already-committed"
    assert _events(conn) == 1
    assert not conn.in_transaction


def test_changed_bytes_and_other_items_still_commit(tmp_path: Path) -> None:
    conn, artifact = _setup(tmp_path)
    _evaluate(conn, artifact)
    _commit(conn, artifact, _append)
    _evaluate(conn, artifact, item="j")
    assert _commit(conn, artifact, _append, item="j") == {"eventId": 2}
    artifact.write_text('{"ok": false}\n')
    _evaluate(conn, artifact)
    assert _commit(conn, artifact, _append) == {"eventId": 3}
    assert _events(conn) == 3


def test_undeclared_semantic_inputs_are_refused(tmp_path: Path) -> None:
    from zai_core.errors import ValidationError

    conn, artifact = _setup(tmp_path)
    request = StageEvaluationRequest(
        module="m",
        workflow="w",
        run_id="r1",
        stage="s",
        artifact_path=artifact,
        checks=CHECKS,
    )
    with pytest.raises(ValidationError) as caught:
        StageRuntime(conn).evaluate(request)
    assert caught.value.code == "semantic-inputs-required"
    with pytest.raises(ValidationError):
        StageRuntime(conn).commit(
            StageCommitRequest(
                module="m",
                run_id="r1",
                stage="s",
                artifact_path=artifact,
                checks=CHECKS,
                domain_write=_append,
            )
        )
    assert _events(conn) == 0


@pytest.mark.parametrize("applied", [0, 1, 4], ids=["never", "zanco-1", "zanco-4"])
def test_commit_on_a_store_without_the_schema_names_the_fix(tmp_path, applied) -> None:
    conn = sqlite3.connect(tmp_path / "state.db")
    conn.row_factory = sqlite3.Row
    for version in range(1, applied + 1):
        conn.executescript(MIGRATIONS[version])
    artifact = tmp_path / "artifact.json"
    artifact.write_text('{"ok": true}\n')
    with pytest.raises(ValidationError) as refused:
        _commit(conn, artifact, lambda writer, raw: None)
    assert refused.value.code == "state-schema-missing"
    assert "ensure_state_schema" in refused.value.message
    assert not conn.in_transaction
