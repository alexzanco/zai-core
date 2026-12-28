from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

import schema_subset
from zai_core.gate import NamedCheck
from zai_core.state import (
    StageEvaluationRequest,
    StageRuntime,
    _ledger,
    ensure_state_schema,
)
from zai_core.state.fingerprint import gate_definition_fingerprint
from zai_core.state.migrations import (
    MIGRATION_001,
    MIGRATION_002,
    MIGRATION_003,
    MIGRATION_004,
    MIGRATIONS,
)


def _v1_database_with_legacy_rows() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(MIGRATION_001)
    conn.execute(
        "INSERT INTO zanco_runs VALUES "
        "('terminal', 'module', 'flow', 'complete', '2026-01-01', "
        "'2026-01-02', NULL)"
    )
    conn.execute(
        "INSERT INTO zanco_runs VALUES "
        "('legacy', 'module', 'flow', 'running', '2026-01-01', NULL, NULL)"
    )
    conn.execute(
        "INSERT INTO zanco_stage_attempts VALUES "
        "(1, 'terminal', 'curate', 1, 'running', '2026-01-01', NULL)"
    )
    conn.execute(
        "INSERT INTO zanco_stage_attempts VALUES "
        "(2, 'terminal', 'curate', 2, 'green', '2026-01-01', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO zanco_artifacts VALUES "
        "(1, 'terminal', 'curate', 'artifact', ?, 3, '2026-01-01', NULL)",
        ("sha256:" + "a" * 64,),
    )
    conn.execute(
        "INSERT INTO zanco_verdicts VALUES "
        "(1, 'legacy', 'emit', 3, ?, 'green', '{}', '2026-01-01')",
        ("sha256:" + "b" * 64,),
    )
    conn.commit()
    return conn


def test_v1_migration_recovers_interrupted_attempts() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    recovered = conn.execute(
        "SELECT status, recovery_reason FROM zai_stage_attempts WHERE id = 1"
    ).fetchone()
    assert tuple(recovered) == (
        "error",
        "recovered-interrupted-attempt-during-state-v2-migration",
    )


def test_v1_migration_creates_placeholder_for_unlinked_verdict() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    placeholder = conn.execute(
        "SELECT recovery_reason FROM zai_stage_attempts WHERE run_id = 'legacy'"
    ).fetchone()
    assert placeholder[0] == "legacy-verdict-without-attempt"


def test_v1_migration_backfills_artifact_for_unlinked_verdict() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    artifact = conn.execute(
        "SELECT path FROM zai_artifacts WHERE content_hash = ?",
        ("sha256:" + "b" * 64,),
    ).fetchone()
    assert artifact[0] == "legacy://unlinked-verdict/1"


def test_v1_migration_marks_legacy_verdicts_unfingerprinted() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    verdict = conn.execute(
        "SELECT gate_definition_fingerprint, semantic_input_fingerprint "
        "FROM zai_verdicts WHERE id = 1"
    ).fetchone()
    assert tuple(verdict) == ("legacy-unfingerprinted", "legacy-unfingerprinted")


def test_v1_migration_reassigns_artifacts_to_highest_attempt() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    artifact_attempt = conn.execute(
        "SELECT attempt FROM zai_artifacts a "
        "JOIN zai_stage_attempts attempt ON attempt.id = a.attempt_id WHERE a.id = 1"
    ).fetchone()
    assert artifact_attempt[0] == 2


def test_v1_migration_preserves_foreign_key_cleanliness() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v1_migration_is_idempotent() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    ensure_state_schema(conn)
    assert (
        conn.execute("SELECT MAX(version) FROM zai_schema_version").fetchone()[0] == 6
    )


# --- migration 005: zanco_* -> zai_* -----------------------------------------

_OLD_TABLES = (
    "zanco_schema_version",
    "zanco_runs",
    "zanco_stage_instances",
    "zanco_stage_attempts",
    "zanco_artifacts",
    "zanco_verdicts",
)
_NEW_INDEXES = {
    "zai_artifacts_hash",
    "zai_artifacts_instance_hash",
    "zai_verdicts_evaluation_lookup",
    "zai_verdicts_attempt",
}
_RAW = b"green bytes"
_HASH = "sha256:" + hashlib.sha256(_RAW).hexdigest()
_GATE = gate_definition_fingerprint(module="m", stage="emit", checks=[])
_INPUT = "input-fp"


def _dump(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]


def _v4_store(path: str = ":memory:") -> sqlite3.Connection:
    """A store exactly as zanco 0.7 leaves it: zanco_* tables, version 4."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    for script in (MIGRATION_001, MIGRATION_002, MIGRATION_003, MIGRATION_004):
        conn.executescript(script)
    conn.execute(
        "INSERT INTO zanco_runs VALUES ('run-1','m','w','running','t0',NULL,'{}')"
    )
    conn.execute(
        "INSERT INTO zanco_stage_instances"
        " VALUES (1,'run-1','emit','__singleton__','t0')"
    )
    conn.execute(
        "INSERT INTO zanco_stage_attempts (id, stage_instance_id, run_id, stage,"
        " attempt, attempt_kind, status, started_at, finished_at, recovery_reason,"
        " provenance_json) VALUES (1,1,'run-1','emit',1,'authoritative','green',"
        "'t0','t1',NULL,'{\"authorModel\":\"x\"}')"
    )
    conn.execute(
        "INSERT INTO zanco_artifacts (id, stage_instance_id, attempt_id, run_id,"
        " stage, path, content_hash, byte_size, created_at, committed_at,"
        " commit_result_json) VALUES (1,1,1,'run-1','emit','a.txt',?,?,'t0',NULL,"
        "'{\"ok\":1}')",
        (_HASH, len(_RAW)),
    )
    conn.execute(
        "INSERT INTO zanco_verdicts VALUES (1,1,1,1,'run-1','emit',1,?,?,?,'green',"
        "'{\"verdict\":\"green\"}',NULL,'t1')",
        (_HASH, _GATE, _INPUT),
    )
    conn.commit()
    return conn


def _objects(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall()


def _assert_fully_renamed(conn: sqlite3.Connection) -> None:
    for row in _objects(conn):
        assert "zanco" not in row["name"], row["name"]
        assert "zanco" not in (row["sql"] or ""), row["sql"]
    names = {r["name"] for r in _objects(conn) if r["type"] == "index"}
    assert _NEW_INDEXES <= names
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v4_store_migrates_to_zai_tables_with_every_row_intact() -> None:
    conn = _v4_store()
    before = {t: _dump(conn, t) for t in _OLD_TABLES}
    ensure_state_schema(conn)
    _assert_fully_renamed(conn)
    for old in _OLD_TABLES[1:]:
        assert _dump(conn, old.replace("zanco_", "zai_")) == before[old]
    versions = [
        r[0] for r in conn.execute("SELECT version FROM zai_schema_version ORDER BY 1")
    ]
    assert versions == [1, 2, 3, 4, 5, 6]
    assert [r[0] for r in conn.execute("SELECT version FROM zai_schema_version")] == [
        r[0] for r in before["zanco_schema_version"]
    ] + [5, 6]
    # Columns added by migrations 003 and 004 survived the rename.
    assert (
        conn.execute("SELECT provenance_json FROM zai_stage_attempts").fetchone()[0]
        == '{"authorModel":"x"}'
    )
    assert (
        conn.execute("SELECT commit_result_json FROM zai_artifacts").fetchone()[0]
        == '{"ok":1}'
    )


def test_renamed_foreign_keys_still_enforce_and_cascade_refs() -> None:
    conn = _v4_store()
    ensure_state_schema(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO zai_stage_instances (run_id, stage, item_key, created_at)"
            " VALUES ('no-such-run','s','k','t')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM zai_runs WHERE id = 'run-1'")


def test_migrated_store_serves_evaluation_lookup_and_commit_guard(
    tmp_path: Path,
) -> None:
    conn = _v4_store()
    ensure_state_schema(conn)
    found = _ledger.latest_verdict(
        conn,
        "emit",
        _HASH,
        gate_definition_fingerprint=_GATE,
        semantic_input_fingerprint=_INPUT,
        green_only=True,
    )
    assert found is not None and found["id"] == 1
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM zai_verdicts WHERE stage = 'emit'"
        " AND artifact_hash = ? AND gate_definition_fingerprint = ?"
        " AND semantic_input_fingerprint = ?",
        (_HASH, _GATE, _INPUT),
    ).fetchall()
    assert "zai_verdicts_evaluation_lookup" in " ".join(str(tuple(r)) for r in plan)

    artifact = tmp_path / "a.txt"
    artifact.write_bytes(_RAW)
    conn.execute("CREATE TABLE domain_rows (value TEXT)")
    conn.execute("UPDATE zai_artifacts SET path = ?", (str(artifact),))
    conn.commit()
    _ledger.commit_guard(
        conn,
        stage="emit",
        artifact_path=artifact,
        run_id="run-1",
        gate_definition_fingerprint=_GATE,
        semantic_input_fingerprint=_INPUT,
        domain_write=lambda db, _raw: db.execute(
            "INSERT INTO domain_rows VALUES ('written')"
        ),
    )
    assert conn.execute("SELECT COUNT(*) FROM domain_rows").fetchone()[0] == 1
    assert conn.execute("SELECT committed_at FROM zai_artifacts").fetchone()[0]


def test_v1_store_migrates_through_to_zai_tables() -> None:
    conn = _v1_database_with_legacy_rows()
    ensure_state_schema(conn)
    _assert_fully_renamed(conn)
    assert conn.execute("SELECT COUNT(*) FROM zai_runs").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1
    assert (
        conn.execute("SELECT MAX(version) FROM zai_schema_version").fetchone()[0] == 6
    )


def test_fresh_store_has_only_zai_objects() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    _assert_fully_renamed(conn)
    assert max(MIGRATIONS) == 6


def test_rerun_after_005_is_a_no_op() -> None:
    conn = _v4_store()
    ensure_state_schema(conn)
    snapshot = (_objects(conn), _dump(conn, "zai_schema_version"))
    ensure_state_schema(conn)
    ensure_state_schema(conn)
    assert (_objects(conn), _dump(conn, "zai_schema_version")) == snapshot


def test_a_failed_005_leaves_the_old_schema_untouched(
    tmp_path: Path, monkeypatch
) -> None:
    path = str(tmp_path / "state.sqlite")
    conn = _v4_store(path)
    before = (_objects(conn), {t: _dump(conn, t) for t in _OLD_TABLES})
    broken = (
        "BEGIN;"
        " ALTER TABLE zanco_schema_version RENAME TO zai_schema_version;"
        " ALTER TABLE zanco_runs RENAME TO zai_runs;"
        " DROP INDEX zanco_artifacts_hash;"
        " SELECT * FROM table_that_does_not_exist;"
        " COMMIT;"
    )
    monkeypatch.setitem(MIGRATIONS, 5, broken)
    with pytest.raises(sqlite3.OperationalError):
        ensure_state_schema(conn)
    assert not conn.in_transaction
    assert (_objects(conn), {t: _dump(conn, t) for t in _OLD_TABLES}) == before
    conn.close()

    # A fresh connection sees the same pre-005 store, and the real 005 applies.
    monkeypatch.undo()
    again = sqlite3.connect(path)
    again.row_factory = sqlite3.Row
    assert {r["name"] for r in _objects(again)} == {r["name"] for r in before[0]}
    ensure_state_schema(again)
    _assert_fully_renamed(again)
    assert again.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1


# Computed by zai-core 0.12.0 for one deterministic check "present", module "m",
# stage "emit" and no semantic inputs. Stored verdicts carry values like these.
_STORED_GATE = "sha256:d6c5eef96ef2c2fae452b02b5a6570bbdeaa360d4f05f023f9d4f7796b36fba6"
_STORED_INPUT = (
    "sha256:b3b3b109b0367ad30fbac38ea33c306e893f4b11b694efab946bf791214e09ea"
)


def test_a_verdict_stored_by_an_old_library_is_read_and_reused(tmp_path: Path) -> None:
    artifact = tmp_path / "a.txt"
    artifact.write_bytes(_RAW)
    report = {
        "contractVersion": "zanco-verdict.v1",
        "module": "m",
        "stage": "emit",
        "runId": "run-1",
        "attempt": 1,
        "artifactPath": str(artifact),
        "artifactHash": _HASH,
        "createdAt": "2026-01-01T00:00:00+00:00",
        "verdict": "green",
        "checks": [
            {
                "id": "present",
                "kind": "deterministic",
                "status": "pass",
                "reasons": [],
                "durationMs": 1,
            }
        ],
    }
    conn = _v4_store()
    conn.execute(
        "UPDATE zanco_verdicts SET report_json = ?,"
        " gate_definition_fingerprint = ?, semantic_input_fingerprint = ?",
        (json.dumps(report), _STORED_GATE, _STORED_INPUT),
    )
    conn.commit()
    schema = json.loads(
        (Path(__file__).parents[1] / "contracts/verdict.schema.json").read_text(
            encoding="utf-8"
        )
    )

    def never(*_: object) -> list:
        raise AssertionError("a stored green must be reused")

    result = StageRuntime(conn).evaluate(
        StageEvaluationRequest(
            module="m",
            workflow="w",
            run_id="run-1",
            stage="emit",
            item_key="__singleton__",
            artifact_path=artifact,
            checks=[NamedCheck("present", "deterministic", never)],
            semantic_inputs={},
        )
    )

    assert result.verdict == "green" and result.reused
    assert result.report["contractVersion"] == "zanco-verdict.v1"
    schema_subset.check(dict(result.report), schema)
