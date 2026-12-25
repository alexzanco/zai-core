"""Opening, migrating and refusing a state store (REV2-R1-001, REV-L2-006/007)."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck
from zai_core.state import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    ensure_state_schema,
)
from zai_core.state._ledger import finish_run
from zai_core.state.migrations import MIGRATIONS

_OPEN = """
import sqlite3, sys, time
from zai_core.state import ensure_state_schema
conn = sqlite3.connect(sys.argv[1])
conn.row_factory = sqlite3.Row
time.sleep(max(0.0, float(sys.argv[2]) - time.time()))
ensure_state_schema(conn)
"""


def _connect(path: Path | str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _old_store(path: Path) -> None:
    conn = sqlite3.connect(path)
    for version in (1, 2, 3, 4):
        conn.executescript(MIGRATIONS[version])
    conn.execute("INSERT INTO zanco_runs VALUES ('r','m','w','complete','t',NULL,NULL)")
    conn.executemany(
        "INSERT INTO zanco_stage_instances (run_id, stage, item_key, created_at) "
        "VALUES ('r','s',?,'t')",
        [(str(number),) for number in range(20_000)],
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize("kind", ["fresh", "old"])
def test_eight_processes_opening_one_store_at_once_all_succeed(
    tmp_path: Path, kind: str
) -> None:
    for round_number in range(3):
        path = tmp_path / f"{round_number}.db"
        if kind == "old":
            _old_store(path)
        start = str(time.time() + 1.5)
        processes = [
            subprocess.Popen(
                [sys.executable, "-c", _OPEN, str(path), start],
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(8)
        ]
        errors = [process.communicate(timeout=120)[1] for process in processes]
        assert [p.returncode for p in processes] == [0] * 8, errors
        conn = _connect(path)
        assert [
            row[0]
            for row in conn.execute(
                "SELECT version FROM zai_schema_version ORDER BY version"
            )
        ] == sorted(MIGRATIONS)
        conn.close()


def _newer_store(path: Path) -> sqlite3.Connection:
    conn = _connect(path)
    ensure_state_schema(conn)
    conn.execute("INSERT INTO zai_schema_version VALUES (99, 't')")
    conn.commit()
    return conn


def test_a_store_newer_than_the_library_is_refused(tmp_path: Path) -> None:
    conn = _newer_store(tmp_path / "s.db")
    artifact = tmp_path / "a"
    artifact.write_text("x")
    checks = [NamedCheck("c", "deterministic", lambda _raw, _ctx: [])]
    request = StageEvaluationRequest(
        module="m",
        workflow="w",
        run_id="r",
        stage="s",
        artifact_path=artifact,
        checks=checks,
        semantic_inputs={},
    )
    commit = StageCommitRequest(
        module="m",
        run_id="r",
        stage="s",
        artifact_path=artifact,
        checks=checks,
        domain_write=lambda _writer, _raw: None,
        semantic_inputs={},
    )
    runtime = StageRuntime(conn)
    for operation in (
        lambda: ensure_state_schema(conn),
        lambda: runtime.evaluate(request),
        lambda: runtime.commit(commit),
        lambda: runtime.finish_running_runs(module="m"),
        lambda: finish_run(conn, "r", "failed"),
    ):
        with pytest.raises(ValidationError) as refused:
            operation()
        assert refused.value.code == "state-schema-newer"
        assert "99" in str(refused.value) and str(max(MIGRATIONS)) in str(refused.value)
        conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM zai_runs").fetchone()[0] == 0


@pytest.mark.parametrize("enabled", [0, 1])
def test_the_callers_foreign_keys_setting_survives(
    tmp_path: Path, enabled: int
) -> None:
    path = tmp_path / "s.db"
    for _ in ("migrating", "already current"):
        conn = _connect(path)
        conn.execute(f"PRAGMA foreign_keys = {enabled}")
        conn.execute("PRAGMA busy_timeout = 1234")
        ensure_state_schema(conn)
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == enabled
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
        conn.close()


def test_a_failed_migration_leaves_the_old_schema_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.db"
    _old_store(path)
    monkeypatch.setitem(
        MIGRATIONS, 5, MIGRATIONS[5].replace("COMMIT;", "SELECT * FROM nope;\nCOMMIT;")
    )
    conn = _connect(path)
    with pytest.raises(sqlite3.OperationalError):
        ensure_state_schema(conn)
    assert not conn.in_transaction
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    assert (
        conn.execute("SELECT MAX(version) FROM zanco_schema_version").fetchone()[0] == 4
    )
