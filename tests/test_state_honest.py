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


def test_a_check_may_write_through_the_same_connection(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    conn.execute("CREATE TABLE seen (n INTEGER)")
    conn.commit()

    def check(_raw: bytes, _ctx: object) -> list[object]:
        conn.execute("INSERT INTO seen VALUES (1)")
        return []

    result = StageRuntime(conn).evaluate(
        _request(_artifact(tmp_path), checks=_checks(check))
    )

    assert result.verdict == "green" and not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 1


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


# --- REV-L5-021: transaction control inside domain_write ----------------------


def _green(tmp_path: Path) -> tuple[sqlite3.Connection, StageRuntime, Path]:
    conn = _connect(tmp_path / "s.db")
    conn.execute("CREATE TABLE dom (x UNIQUE)")
    conn.commit()
    artifact = _artifact(tmp_path)
    stage = StageRuntime(conn)
    stage.evaluate(_request(artifact))
    return conn, stage, artifact


def _commit(stage: StageRuntime, artifact: Path, write) -> object:
    return stage.commit(
        StageCommitRequest(
            module="m",
            run_id="r",
            stage="s",
            artifact_path=artifact,
            checks=_checks(),
            domain_write=write,
            semantic_inputs={},
        )
    )


def _rows(tmp_path: Path) -> int:
    return _connect(tmp_path / "s.db").execute("SELECT COUNT(*) FROM dom").fetchone()[0]


@pytest.mark.parametrize(
    "statement",
    [
        "END",
        "end transaction",
        "/* x */ COMMIT",
        "-- x\nCOMMIT",
        ";COMMIT",
        " /* a */ -- b\n /* c */ ROLLBACK",
    ],
)
@pytest.mark.parametrize("method", ["execute", "executemany"])
def test_disguised_transaction_control_is_refused(
    tmp_path: Path, statement: str, method: str
) -> None:
    _conn, stage, artifact = _green(tmp_path)

    def write(writer, _raw: bytes) -> None:
        writer.execute("INSERT INTO dom VALUES (1)")
        getattr(writer, method)(statement, () if method == "execute" else [()])

    with pytest.raises(ValidationError) as refused:
        _commit(stage, artifact, write)

    assert refused.value.code == "guard-transaction-control-forbidden"
    assert _rows(tmp_path) == 0


@pytest.mark.parametrize("ending", ["returns", "writes on", "raises"])
def test_a_domain_write_that_ends_the_transaction_is_reported(
    tmp_path: Path, ending: str
) -> None:
    _conn, stage, artifact = _green(tmp_path)

    def write(writer, _raw: bytes) -> None:
        writer.execute("INSERT INTO dom VALUES (1)").connection.commit()
        if ending == "writes on":
            writer.execute("INSERT INTO dom VALUES (2)")
        if ending == "raises":
            raise RuntimeError("after its own commit")

    with pytest.raises(ZaiCoreError) as refused:
        _commit(stage, artifact, write)

    assert refused.value.code == "guard-transaction-ended"
    assert _rows(tmp_path) == 1


def test_no_statement_runs_after_sqlite_rolled_the_transaction_back(
    tmp_path: Path,
) -> None:
    _conn, stage, artifact = _green(tmp_path)

    def write(writer, _raw: bytes) -> None:
        writer.execute("INSERT INTO dom VALUES (1)")
        try:
            writer.execute("INSERT OR ROLLBACK INTO dom VALUES (1)")
        except sqlite3.IntegrityError:
            pass
        writer.execute("INSERT INTO dom VALUES (2)")

    with pytest.raises(ValidationError) as refused:
        _commit(stage, artifact, write)

    assert refused.value.code == "guard-transaction-ended"
    assert _rows(tmp_path) == 0


# --- REV-P1-002: closing runs -------------------------------------------------


def _status(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(tuple(row) for row in conn.execute("SELECT id, status FROM zai_runs"))


def test_finish_run_closes_one_run(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    artifact = _artifact(tmp_path)
    stage.evaluate(_request(artifact, "a"))
    stage.evaluate(_request(artifact, "b"))

    stage.finish_run("a", module="m", status="complete")

    assert _status(conn) == {"a": "complete", "b": "running"}
    assert not conn.in_transaction
    for run_id, module, code in (
        ("missing", "m", "run-not-found"),
        ("b", "other", "run-identity-mismatch"),
    ):
        with pytest.raises(ValidationError) as refused:
            stage.finish_run(run_id, module=module, status="failed")
        assert refused.value.code == code
    assert _status(conn)["b"] == "running" and not conn.in_transaction


def test_finish_run_joins_the_callers_transaction(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    stage.evaluate(_request(_artifact(tmp_path)))

    conn.execute("BEGIN IMMEDIATE")
    stage.finish_run("r", module="m", status="needs_review")
    assert conn.in_transaction
    conn.rollback()

    assert _status(conn) == {"r": "running"}


def test_finish_running_runs_can_spare_recently_active_runs(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    artifact = _artifact(tmp_path)
    for run_id in ("idle", "old-but-working", "new"):
        stage.evaluate(_request(artifact, run_id))
    long_ago = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    conn.execute("UPDATE zai_runs SET created_at = ? WHERE id != 'new'", (long_ago,))
    conn.execute(
        "UPDATE zai_stage_attempts SET started_at = ?, finished_at = ? "
        "WHERE run_id = 'idle'",
        (long_ago, long_ago),
    )
    conn.commit()

    assert stage.finish_running_runs(module="m", idle_for=timedelta(days=1)) == (
        "idle",
    )
    assert _status(conn) == {
        "idle": "failed",
        "old-but-working": "running",
        "new": "running",
    }


# --- REV-L3-006: attempts per item across runs --------------------------------


def _red() -> list[NamedCheck]:
    return _checks(lambda _raw, _ctx: [{"code": "NO", "message": "no"}])


def _capped(artifact: Path, run_id: str, **extra: object) -> StageEvaluationRequest:
    extra.setdefault("checks", _red())
    return _request(artifact, run_id, item_key="item", max_item_attempts=2, **extra)


def test_the_attempt_limit_counts_across_runs(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    for number, run_id in enumerate(("a", "b")):
        stage.evaluate(_capped(_artifact(tmp_path, str(number)), run_id))

    with pytest.raises(GateRefusedError) as refused:
        stage.evaluate(_capped(_artifact(tmp_path, "third"), "c"))

    assert refused.value.code == "item-attempt-limit"
    assert len(_attempts(conn)) == 2 and "c" not in _status(conn)
    # Another item, and a free deterministic-only look, are not limited.
    stage.evaluate(_request(_artifact(tmp_path), "c", max_item_attempts=2))
    stage.evaluate(_capped(_artifact(tmp_path, "third"), "c", mode="feedback"))


def test_a_reused_verdict_is_neither_refused_nor_counted(tmp_path: Path) -> None:
    stage = StageRuntime(_connect(tmp_path / "s.db"))
    stage.evaluate(_capped(_artifact(tmp_path, "0"), "a"))
    for _ in range(3):
        assert stage.evaluate(_capped(_artifact(tmp_path, "0"), "a")).reused
    stage.evaluate(_capped(_artifact(tmp_path, "1"), "a"))

    assert stage.evaluate(_capped(_artifact(tmp_path, "1"), "a")).reused
    with pytest.raises(GateRefusedError):
        stage.evaluate(_capped(_artifact(tmp_path, "1"), "a", force=True))


def test_a_commit_starts_the_attempt_count_again(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    stage.evaluate(_capped(_artifact(tmp_path, "bad"), "a"))
    artifact = _artifact(tmp_path, "good")
    stage.evaluate(_capped(artifact, "a", checks=_checks()))
    stage.commit(
        StageCommitRequest(
            module="m",
            run_id="a",
            stage="s",
            item_key="item",
            artifact_path=artifact,
            checks=_checks(),
            domain_write=lambda _writer, _raw: None,
            semantic_inputs={},
        )
    )

    for number in range(2):
        stage.evaluate(_capped(_artifact(tmp_path, f"new{number}"), "b"))
    with pytest.raises(GateRefusedError):
        stage.evaluate(_capped(_artifact(tmp_path, "new2"), "b"))


@pytest.mark.parametrize("limit", [0, -1, True])
def test_a_meaningless_attempt_limit_is_refused(tmp_path: Path, limit: int) -> None:
    stage = StageRuntime(_connect(tmp_path / "s.db"))
    with pytest.raises(ValidationError) as refused:
        stage.evaluate(_request(_artifact(tmp_path), max_item_attempts=limit))
    assert refused.value.code == "invalid-max-item-attempts"


# --- REV-L5-014: behaviour the mutation run found undefended ------------------


def test_run_is_open_follows_the_run_status(tmp_path: Path) -> None:
    stage = StageRuntime(_connect(tmp_path / "s.db"))
    stage.evaluate(_request(_artifact(tmp_path)))

    assert stage.run_is_open("r", module="m") is True
    assert stage.run_is_open("r", module="other") is False
    assert stage.run_is_open("missing", module="m") is False
    stage.finish_run("r", module="m", status="complete")
    assert stage.run_is_open("r", module="m") is False


def test_an_unknown_evaluation_mode_is_refused(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    with pytest.raises(ValidationError) as refused:
        StageRuntime(conn).evaluate(_request(_artifact(tmp_path), mode="dry-run"))
    assert refused.value.code == "invalid-evaluation-mode"


def test_report_history_bounds(tmp_path: Path) -> None:
    stage = StageRuntime(_connect(tmp_path / "s.db"))
    artifact = _artifact(tmp_path)
    stage.evaluate(_request(artifact))
    stage.evaluate(_request(artifact, force=True))

    def report(limit: int):
        return stage.report(
            run_id="r", stage="s", artifact_path=artifact, max_history=limit
        )

    assert (len(report(2).verdicts), report(2).truncated) == (2, False)
    assert (len(report(1).verdicts), report(1).truncated) == (1, True)
    assert (len(report(0).verdicts), report(0).truncated) == (0, True)
    with pytest.raises(ValidationError):
        report(-1)


def test_lineage_keeps_rejections_and_names_each_reason_once(tmp_path: Path) -> None:
    stage = StageRuntime(_connect(tmp_path / "s.db"))
    for text in ("first", "second"):
        stage.evaluate(_request(_artifact(tmp_path, text), checks=_red()))
    artifact = _artifact(tmp_path, "third")
    stage.evaluate(_request(artifact))

    lineage = stage.report(
        run_id="r", stage="s", artifact_path=artifact
    ).verdict_lineage

    # Newest first: the clean green is left out; the older red stays in the
    # lineage although its reason was already named by the newer one.
    assert [entry["verdict"] for entry in lineage] == ["red", "red"]
    assert [[r["code"] for r in entry["reasons"]] for entry in lineage] == [["NO"], []]


def test_finish_running_runs_reports_its_failure(tmp_path: Path) -> None:
    conn = _connect(tmp_path / "s.db")
    stage = StageRuntime(conn)
    stage.evaluate(_request(_artifact(tmp_path)))

    with pytest.raises(ValidationError):
        stage.finish_running_runs(module="m", status="running")

    assert not conn.in_transaction and _status(conn) == {"r": "running"}
