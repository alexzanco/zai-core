from __future__ import annotations

import sqlite3

import pytest

from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck, _run_gate
from zai_core.state import ensure_state_schema
from zai_core.state._ledger import open_run


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    open_run(conn, run_id="run-1", module="test", workflow="test")
    return conn


def test_filtered_run_executes_matches_without_cache_or_persistence(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    calls = []

    def passing(_raw, _ctx):
        calls.append("called")
        return []

    kwargs = {
        "module": "test",
        "stage": "curate",
        "run_id": "run-1",
        "attempt": 1,
        "artifact_path": artifact,
        "checks": [NamedCheck("schema", "deterministic", passing)],
        "kinds": {"deterministic"},
    }
    assert _run_gate(conn, **kwargs)[0] == "green"
    assert _run_gate(conn, **kwargs)[0] == "green"
    assert calls == ["called", "called"]
    assert conn.execute("SELECT COUNT(*) FROM zai_artifacts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 0


def test_empty_filter_result_raises(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    with pytest.raises(ValidationError, match="requested kinds"):
        _run_gate(
            conn,
            module="test",
            stage="curate",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=[NamedCheck("schema", "deterministic", lambda _raw, _ctx: [])],
            kinds={"llm"},
        )


def test_full_scope_run_persists_and_is_hash_idempotent(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    calls = 0

    def passing(_raw, _ctx):
        nonlocal calls
        calls += 1
        return []

    kwargs = {
        "module": "test",
        "stage": "curate",
        "run_id": "run-1",
        "attempt": 1,
        "artifact_path": artifact,
        "checks": [NamedCheck("schema", "deterministic", passing, cacheable=True)],
    }
    assert _run_gate(conn, **kwargs)[0] == "green"
    assert _run_gate(conn, **kwargs)[0] == "green"
    assert calls == 1
    assert conn.execute("SELECT COUNT(*) FROM zai_artifacts").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1
