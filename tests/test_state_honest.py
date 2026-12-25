"""Run records and verdicts that survive locks, crashes and misbehaving writes."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from zai_core.errors import GateRefusedError, ValidationError, ZaiCoreError
from zai_core.gate import NamedCheck
from zai_core.state import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    runtime,
)


def _connect(path: Path, **options: object) -> sqlite3.Connection:
    conn = sqlite3.connect(path, **options)  # type: ignore[arg-type]
    conn.row_factory = sqlite3.Row
    return conn


def _checks(fn=None) -> list[NamedCheck]:
    return [NamedCheck("c", "deterministic", fn or (lambda _raw, _ctx: []))]


def _artifact(tmp_path: Path, text: str = "x") -> Path:
    path = tmp_path / "artifact"
    path.write_text(text)
    return path


def _request(
    artifact: Path, run_id: str = "r", **extra: object
) -> StageEvaluationRequest:
    values: dict[str, object] = {
        "module": "m",
        "workflow": "w",
        "run_id": run_id,
        "stage": "s",
        "artifact_path": artifact,
        "checks": _checks(),
        "semantic_inputs": {},
    }
    values.update(extra)
    return StageEvaluationRequest(**values)  # type: ignore[arg-type]


def _attempts(conn: sqlite3.Connection) -> list[tuple[str, int, str, str | None]]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT run_id, attempt, status, recovery_reason "
            "FROM zai_stage_attempts ORDER BY id"
        )
    ]


# --- REV-L5-004: a lock while recording the verdict ---------------------------


@pytest.mark.parametrize("isolation_level", ["", None])
def test_a_verdict_is_recorded_once_the_lock_clears(
    tmp_path: Path, isolation_level: str | None
) -> None:
    path = tmp_path / "s.db"
    conn = _connect(path, timeout=0.05, isolation_level=isolation_level)
    holder = _connect(path, check_same_thread=False)
    calls = []

    def paid_check(_raw: bytes, _ctx: object) -> list[object]:
        calls.append(1)
        holder.execute("BEGIN IMMEDIATE")
        threading.Timer(0.5, holder.rollback).start()
        return []

    result = StageRuntime(conn).evaluate(
        _request(_artifact(tmp_path), checks=_checks(paid_check))
    )

    assert result.verdict == "green" and calls == [1]
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1
    assert _attempts(conn) == [("r", 1, "green", None)]


def test_an_attempt_left_running_is_recovered_by_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "_LOCK_WAIT_S", 0.2, raising=False)
    path = tmp_path / "s.db"
    conn = _connect(path, timeout=0.05)
    holder = _connect(path)

    def lock_for_good(_raw: bytes, _ctx: object) -> list[object]:
        holder.execute("BEGIN IMMEDIATE")
        return []

    artifact = _artifact(tmp_path)
    with pytest.raises(sqlite3.OperationalError):
        StageRuntime(conn).evaluate(_request(artifact, checks=_checks(lock_for_good)))
    holder.rollback()
    assert not conn.in_transaction
    assert _attempts(conn) == [("r", 1, "running", None)]

    StageRuntime(conn).evaluate(_request(artifact))

    assert _attempts(conn) == [
        ("r", 1, "error", "recovered-stranded-attempt"),
        ("r", 2, "green", None),
    ]


def test_a_recovered_attempt_that_was_still_alive_keeps_its_own_verdict(
    tmp_path: Path,
) -> None:
    path = tmp_path / "s.db"
    artifact = _artifact(tmp_path)

    def overtaken(_raw: bytes, _ctx: object) -> list[object]:
        StageRuntime(_connect(path)).evaluate(_request(artifact))
        return []

    StageRuntime(_connect(path)).evaluate(_request(artifact, checks=_checks(overtaken)))

    assert _attempts(_connect(path)) == [
        ("r", 1, "green", None),
        ("r", 2, "green", None),
    ]
