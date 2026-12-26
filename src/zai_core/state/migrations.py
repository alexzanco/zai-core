"""Private migrations for the framework-owned ``zai_*`` tables.

Migrations 001-004 are history: they create and evolve the tables under their
pre-0.8 ``zanco_*`` names, exactly as stores created by zanco 0.7 hold them.
Migration 005 renames every table and index to ``zai_*``, so a fresh store runs
001-005 and ends with the same schema as a migrated one.
"""
# ruff: noqa: E501

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from zai_core.errors import ValidationError

# Migration 001 is the executable DDL from contracts/stage-state.sql. Keep this
# independent from a consumer module's PRAGMA user_version migrations.
MIGRATION_001 = """
BEGIN;
CREATE TABLE zanco_schema_version (
    version     INTEGER NOT NULL PRIMARY KEY,
    applied_at  TEXT    NOT NULL
);

CREATE TABLE zanco_runs (
    id          TEXT    NOT NULL PRIMARY KEY,
    module      TEXT    NOT NULL,
    workflow    TEXT    NOT NULL,
    status      TEXT    NOT NULL
                CHECK (status IN ('running','complete','needs_review','failed')),
    created_at  TEXT    NOT NULL,
    finished_at TEXT,
    meta_json   TEXT
);

CREATE TABLE zanco_stage_attempts (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage       TEXT    NOT NULL,
    attempt     INTEGER NOT NULL CHECK (attempt >= 1),
    status      TEXT    NOT NULL
                CHECK (status IN ('running','green','red','error')),
    started_at  TEXT    NOT NULL,
    finished_at TEXT,
    UNIQUE (run_id, stage, attempt)
);

CREATE TABLE zanco_artifacts (
    id            INTEGER PRIMARY KEY,
    run_id        TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage         TEXT    NOT NULL,
    path          TEXT    NOT NULL,
    content_hash  TEXT    NOT NULL,
    byte_size     INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    committed_at  TEXT
);

CREATE INDEX zanco_artifacts_hash ON zanco_artifacts (stage, content_hash);

CREATE TABLE zanco_verdicts (
    id            INTEGER PRIMARY KEY,
    run_id        TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage         TEXT    NOT NULL,
    attempt       INTEGER NOT NULL,
    artifact_hash TEXT    NOT NULL,
    verdict       TEXT    NOT NULL
                  CHECK (verdict IN ('green','red','error')),
    report_json   TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);

CREATE INDEX zanco_verdicts_lookup
    ON zanco_verdicts (stage, artifact_hash, created_at DESC);

INSERT INTO zanco_schema_version (version, applied_at)
    VALUES (1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Migration 002 rebuilds the three lineage tables.  SQLite cannot remove the
# v1 `(run_id, stage, attempt)` uniqueness constraint with ALTER TABLE.
MIGRATION_002 = """
BEGIN;

ALTER TABLE zanco_stage_attempts RENAME TO zanco_stage_attempts_v1;
ALTER TABLE zanco_artifacts RENAME TO zanco_artifacts_v1;
ALTER TABLE zanco_verdicts RENAME TO zanco_verdicts_v1;
DROP INDEX zanco_artifacts_hash;
DROP INDEX zanco_verdicts_lookup;

CREATE TABLE zanco_stage_instances (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES zanco_runs(id),
    stage       TEXT NOT NULL,
    item_key    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (run_id, stage, item_key)
);

CREATE TABLE zanco_stage_attempts (
    id                INTEGER PRIMARY KEY,
    stage_instance_id INTEGER NOT NULL REFERENCES zanco_stage_instances(id),
    run_id            TEXT NOT NULL REFERENCES zanco_runs(id),
    stage             TEXT NOT NULL,
    attempt           INTEGER NOT NULL CHECK (attempt >= 1),
    attempt_kind      TEXT NOT NULL CHECK (attempt_kind IN ('authoritative','feedback')),
    status            TEXT NOT NULL CHECK (status IN ('running','green','red','error')),
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    recovery_reason   TEXT,
    UNIQUE (stage_instance_id, attempt)
);

CREATE TABLE zanco_artifacts (
    id                INTEGER PRIMARY KEY,
    stage_instance_id INTEGER NOT NULL REFERENCES zanco_stage_instances(id),
    attempt_id        INTEGER NOT NULL REFERENCES zanco_stage_attempts(id),
    run_id            TEXT NOT NULL REFERENCES zanco_runs(id),
    stage             TEXT NOT NULL,
    path              TEXT NOT NULL,
    content_hash      TEXT NOT NULL,
    byte_size         INTEGER NOT NULL,
    created_at        TEXT NOT NULL,
    committed_at      TEXT
);

CREATE TABLE zanco_verdicts (
    id                          INTEGER PRIMARY KEY,
    stage_instance_id           INTEGER NOT NULL REFERENCES zanco_stage_instances(id),
    attempt_id                  INTEGER NOT NULL REFERENCES zanco_stage_attempts(id),
    artifact_id                 INTEGER NOT NULL REFERENCES zanco_artifacts(id),
    run_id                      TEXT NOT NULL REFERENCES zanco_runs(id),
    stage                       TEXT NOT NULL,
    attempt                     INTEGER NOT NULL,
    artifact_hash               TEXT NOT NULL,
    gate_definition_fingerprint TEXT NOT NULL,
    semantic_input_fingerprint  TEXT NOT NULL,
    verdict                     TEXT NOT NULL CHECK (verdict IN ('green','red','error')),
    report_json                 TEXT NOT NULL,
    reused_from_verdict_id      INTEGER REFERENCES zanco_verdicts(id),
    created_at                  TEXT NOT NULL
);

INSERT INTO zanco_stage_instances (run_id, stage, item_key, created_at)
SELECT run_id, stage, '__singleton__', MIN(created_at) FROM (
    SELECT run_id, stage, started_at AS created_at FROM zanco_stage_attempts_v1
    UNION ALL SELECT run_id, stage, created_at FROM zanco_artifacts_v1
    UNION ALL SELECT run_id, stage, created_at FROM zanco_verdicts_v1
) GROUP BY run_id, stage;

INSERT INTO zanco_stage_attempts
    (id, stage_instance_id, run_id, stage, attempt, attempt_kind, status,
     started_at, finished_at, recovery_reason)
SELECT old.id, instance.id, old.run_id, old.stage, old.attempt, 'authoritative',
       CASE WHEN old.status = 'running' AND run.status != 'running' THEN 'error' ELSE old.status END,
       old.started_at,
       CASE WHEN old.status = 'running' AND run.status != 'running' THEN COALESCE(run.finished_at, old.started_at) ELSE old.finished_at END,
       CASE WHEN old.status = 'running' AND run.status != 'running'
            THEN 'recovered-interrupted-attempt-during-state-v2-migration' END
FROM zanco_stage_attempts_v1 old
JOIN zanco_stage_instances instance ON instance.run_id = old.run_id AND instance.stage = old.stage
JOIN zanco_runs run ON run.id = old.run_id;

-- A few historic stores recorded a verdict without an attempt.  Materialize a
-- terminal placeholder so every v2 verdict has relational lineage.
INSERT INTO zanco_stage_attempts
    (stage_instance_id, run_id, stage, attempt, attempt_kind, status, started_at, finished_at, recovery_reason)
SELECT instance.id, verdict.run_id, verdict.stage, verdict.attempt, 'feedback', 'error',
       verdict.created_at, verdict.created_at, 'legacy-verdict-without-attempt'
FROM zanco_verdicts_v1 verdict
JOIN zanco_stage_instances instance ON instance.run_id = verdict.run_id AND instance.stage = verdict.stage
LEFT JOIN zanco_stage_attempts attempt
  ON attempt.stage_instance_id = instance.id AND attempt.attempt = verdict.attempt
WHERE attempt.id IS NULL;

INSERT INTO zanco_artifacts
    (id, stage_instance_id, attempt_id, run_id, stage, path, content_hash, byte_size, created_at, committed_at)
SELECT old.id, instance.id,
       (SELECT attempt.id FROM zanco_stage_attempts attempt
        WHERE attempt.stage_instance_id = instance.id ORDER BY attempt.attempt DESC, attempt.id DESC LIMIT 1),
       old.run_id, old.stage, old.path, old.content_hash, old.byte_size, old.created_at, old.committed_at
FROM zanco_artifacts_v1 old
JOIN zanco_stage_instances instance ON instance.run_id = old.run_id AND instance.stage = old.stage;

INSERT INTO zanco_artifacts
    (stage_instance_id, attempt_id, run_id, stage, path, content_hash, byte_size, created_at)
SELECT instance.id, attempt.id, verdict.run_id, verdict.stage,
       'legacy://unlinked-verdict/' || verdict.id, verdict.artifact_hash, 0, verdict.created_at
FROM zanco_verdicts_v1 verdict
JOIN zanco_stage_instances instance ON instance.run_id = verdict.run_id AND instance.stage = verdict.stage
JOIN zanco_stage_attempts attempt ON attempt.stage_instance_id = instance.id AND attempt.attempt = verdict.attempt
LEFT JOIN zanco_artifacts artifact
  ON artifact.stage_instance_id = instance.id AND artifact.content_hash = verdict.artifact_hash
WHERE artifact.id IS NULL;

INSERT INTO zanco_verdicts
    (id, stage_instance_id, attempt_id, artifact_id, run_id, stage, attempt,
     artifact_hash, gate_definition_fingerprint, semantic_input_fingerprint,
     verdict, report_json, created_at)
SELECT old.id, instance.id, attempt.id,
       (SELECT artifact.id FROM zanco_artifacts artifact
        WHERE artifact.stage_instance_id = instance.id AND artifact.content_hash = old.artifact_hash
        ORDER BY artifact.id DESC LIMIT 1),
       old.run_id, old.stage, old.attempt, old.artifact_hash,
       'legacy-unfingerprinted', 'legacy-unfingerprinted', old.verdict,
       old.report_json, old.created_at
FROM zanco_verdicts_v1 old
JOIN zanco_stage_instances instance ON instance.run_id = old.run_id AND instance.stage = old.stage
JOIN zanco_stage_attempts attempt ON attempt.stage_instance_id = instance.id AND attempt.attempt = old.attempt;

DROP TABLE zanco_verdicts_v1;
DROP TABLE zanco_artifacts_v1;
DROP TABLE zanco_stage_attempts_v1;
CREATE INDEX zanco_artifacts_hash ON zanco_artifacts (stage, content_hash);
CREATE INDEX zanco_verdicts_evaluation_lookup
    ON zanco_verdicts (stage, artifact_hash, gate_definition_fingerprint,
                        semantic_input_fingerprint, created_at DESC);
CREATE INDEX zanco_verdicts_attempt ON zanco_verdicts (attempt_id);
INSERT INTO zanco_schema_version (version, applied_at)
    VALUES (2, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Migration 003 makes commit_guard idempotent: the guard records the domain
# write's JSON result next to committed_at, and a repeated commit of the same
# bytes in the same stage instance returns it instead of writing again.
MIGRATION_003 = """
BEGIN;
ALTER TABLE zanco_artifacts ADD COLUMN commit_result_json TEXT;
CREATE INDEX zanco_artifacts_instance_hash
    ON zanco_artifacts (stage_instance_id, content_hash);
INSERT INTO zanco_schema_version (version, applied_at)
    VALUES (3, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Migration 004 stores experiment provenance (author model, prompt hash, code
# SHAs, orchestrator run id) as JSON next to each attempt. NULL for attempts
# recorded before 0.7.0 or evaluated without provenance.
MIGRATION_004 = """
BEGIN;
ALTER TABLE zanco_stage_attempts ADD COLUMN provenance_json TEXT;
INSERT INTO zanco_schema_version (version, applied_at)
    VALUES (4, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Migration 005 renames the framework tables and indexes from zanco_* to zai_*
# (library rename to zai-core, 0.8.0). ALTER TABLE ... RENAME rewrites the
# foreign-key references in the child tables (legacy_alter_table is OFF); there
# are no triggers or views. SQLite cannot rename an index, so each is dropped
# and recreated with its unchanged definition. The version table is renamed in
# the same transaction and gets version 5 under its new name. ensure_state_schema
# detects a pre-005 store by the presence of zanco_schema_version.
MIGRATION_005 = """
BEGIN;
ALTER TABLE zanco_schema_version RENAME TO zai_schema_version;
ALTER TABLE zanco_runs RENAME TO zai_runs;
ALTER TABLE zanco_stage_instances RENAME TO zai_stage_instances;
ALTER TABLE zanco_stage_attempts RENAME TO zai_stage_attempts;
ALTER TABLE zanco_artifacts RENAME TO zai_artifacts;
ALTER TABLE zanco_verdicts RENAME TO zai_verdicts;
DROP INDEX zanco_artifacts_hash;
DROP INDEX zanco_artifacts_instance_hash;
DROP INDEX zanco_verdicts_evaluation_lookup;
DROP INDEX zanco_verdicts_attempt;
CREATE INDEX zai_artifacts_hash ON zai_artifacts (stage, content_hash);
CREATE INDEX zai_artifacts_instance_hash
    ON zai_artifacts (stage_instance_id, content_hash);
CREATE INDEX zai_verdicts_evaluation_lookup
    ON zai_verdicts (stage, artifact_hash, gate_definition_fingerprint,
                     semantic_input_fingerprint, created_at DESC);
CREATE INDEX zai_verdicts_attempt ON zai_verdicts (attempt_id);
INSERT INTO zai_schema_version (version, applied_at)
    VALUES (5, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Migration 006 adds the tables of the light `run`/`check` front door: every
# draft's exact bytes, the cached judge and human decisions, and the state of
# each save destination. It only adds tables.
MIGRATION_006 = """
BEGIN;
CREATE TABLE zai_drafts (
    id           INTEGER PRIMARY KEY,
    run_id       TEXT    NOT NULL,
    key          TEXT    NOT NULL,
    round        INTEGER NOT NULL CHECK (round >= 1),
    content_hash TEXT    NOT NULL,
    data         BLOB    NOT NULL,
    created_at   TEXT    NOT NULL,
    UNIQUE (run_id, round)
);
CREATE INDEX zai_drafts_key ON zai_drafts (key, content_hash);
CREATE TABLE zai_decisions (
    id           INTEGER PRIMARY KEY,
    run_id       TEXT    NOT NULL,
    content_hash TEXT    NOT NULL,
    judge        TEXT    NOT NULL,
    status       TEXT    NOT NULL CHECK (status IN ('pass','fail')),
    reasons_json TEXT    NOT NULL,
    created_at   TEXT    NOT NULL
);
CREATE INDEX zai_decisions_lookup ON zai_decisions (run_id, content_hash);
CREATE TABLE zai_saves (
    run_id       TEXT NOT NULL,
    target       TEXT NOT NULL,
    before_state TEXT NOT NULL,
    parent       TEXT NOT NULL,
    saved_hash   TEXT,
    saved_at     TEXT,
    PRIMARY KEY (run_id, target)
);
INSERT INTO zai_schema_version (version, applied_at)
    VALUES (6, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
COMMIT;
"""

# Another process may be migrating a large store when this one arrives.
_MIGRATION_WAIT_MS = 30_000

MIGRATIONS = {
    1: MIGRATION_001,
    2: MIGRATION_002,
    3: MIGRATION_003,
    4: MIGRATION_004,
    5: MIGRATION_005,
    6: MIGRATION_006,
}


def _stored_version(conn: sqlite3.Connection) -> int:
    """Highest applied migration, from whichever version table the store has.

    A pre-005 store only has ``zanco_schema_version`` (migration 005 renames it
    to ``zai_schema_version``); a migrated or fresh store has the new one.
    """
    for table in ("zai_schema_version", "zanco_schema_version"):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if exists:
            return int(conn.execute(f"SELECT MAX(version) FROM {table}").fetchone()[0])
    return 0


def refuse_newer_store(conn: sqlite3.Connection) -> int:
    """Return the stored schema version, refusing one this library doesn't know."""
    current = _stored_version(conn)
    if current > max(MIGRATIONS):
        raise ValidationError(
            "state-schema-newer",
            f"This store has state schema version {current}; this zai-core knows "
            f"versions up to {max(MIGRATIONS)}. Upgrade zai-core to use it.",
        )
    return current


def _statements(script: str) -> Iterator[str]:
    """Split a migration into statements, without its own BEGIN and COMMIT.

    ``executescript`` commits whatever transaction is open before it runs, so
    it can't run inside the lock under which the version is checked.
    """
    pending = ""
    # A semicolon ends a statement only outside strings and comments.
    for piece in script.split(";")[:-1]:
        pending += piece + ";"
        if sqlite3.complete_statement(pending):
            statement = pending.strip()
            if statement not in ("BEGIN;", "COMMIT;"):
                yield statement
            pending = ""


def _version_snapshot(conn: sqlite3.Connection) -> int:
    """Read the version while no other process can rename the table under us."""
    if conn.in_transaction:
        return refuse_newer_store(conn)
    conn.execute("BEGIN")
    try:
        return refuse_newer_store(conn)
    finally:
        conn.execute("ROLLBACK")


def _apply_next_migration(conn: sqlite3.Connection) -> bool:
    """Apply one pending migration; False when another process left none."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = refuse_newer_store(conn)
        pending = [version for version in sorted(MIGRATIONS) if version > current]
        if pending:
            for statement in _statements(MIGRATIONS[pending[0]]):
                conn.execute(statement)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return bool(pending)


def ensure_state_schema(conn: sqlite3.Connection) -> None:
    """Apply pending migrations without touching PRAGMA user_version.

    Stores written by zanco 0.7 (``zanco_*`` tables, schema version 1-4) are
    upgraded in place; each migration is one transaction, so a failure leaves
    the previous schema intact. Processes opening one store at once take turns:
    the version is read again under the write lock. A store newer than this
    library is refused (``state-schema-newer``). The connection's
    ``foreign_keys`` and ``busy_timeout`` settings are left as they were.
    """
    if conn.row_factory is not sqlite3.Row:
        raise ValidationError(
            "state-row-factory-required",
            "zai_core.state requires conn.row_factory = sqlite3.Row.",
        )
    timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    conn.execute(f"PRAGMA busy_timeout = {max(timeout, _MIGRATION_WAIT_MS)}")
    try:
        if _version_snapshot(conn) == max(MIGRATIONS):
            return
        if conn.in_transaction:
            raise ValidationError(
                "schema-migration-in-transaction",
                "Schema migration requires a connection with no active transaction.",
            )
        # Both pragmas are no-ops inside a transaction, so set them outside.
        foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            while _apply_next_migration(conn):
                pass
        finally:
            conn.execute(f"PRAGMA foreign_keys = {foreign_keys}")
    finally:
        conn.execute(f"PRAGMA busy_timeout = {timeout}")
