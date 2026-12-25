-- zanco stage-state schema, migration 001 (contract: zanco-state.v1)
--
-- These tables live INSIDE each module's canonical SQLite store
-- (data/providers.sqlite, data/kb.sqlite, ...), prefixed zanco_ and
-- owned/migrated exclusively by the zanco library. Module migrations
-- never touch them; zanco migrations never touch module tables.
--
-- THE INVARIANT (the whole point):
--   A state-advancing module verb (commit/ingest/emit/create) must, in
--   ONE transaction:
--     1. hash the artifact bytes it is about to ingest;
--     2. verify the newest zanco_verdicts row for (module, stage,
--        artifact_hash) has verdict = 'green';
--     3. perform its write and stamp zanco_artifacts.committed_at.
--   If any step fails: typed non-zero exit, nothing written.
--   The library provides this as the commit-refusal helper; modules
--   must not reimplement it.

CREATE TABLE zanco_schema_version (
    version     INTEGER NOT NULL PRIMARY KEY,
    applied_at  TEXT    NOT NULL              -- UTC ISO-8601
);

CREATE TABLE zanco_runs (
    id          TEXT    NOT NULL PRIMARY KEY, -- module-supplied run id
    module      TEXT    NOT NULL,             -- 'billing', 'docs', ...
    workflow    TEXT    NOT NULL,             -- e.g. 'example-curate'
    status      TEXT    NOT NULL              -- running|complete|needs_review|failed
                CHECK (status IN ('running','complete','needs_review','failed')),
    created_at  TEXT    NOT NULL,
    finished_at TEXT,
    meta_json   TEXT                          -- module-defined, small; not domain state
);

CREATE TABLE zanco_stage_attempts (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage       TEXT    NOT NULL,
    attempt     INTEGER NOT NULL CHECK (attempt >= 1),
    status      TEXT    NOT NULL              -- running|green|red|error
                CHECK (status IN ('running','green','red','error')),
    started_at  TEXT    NOT NULL,
    finished_at TEXT,
    UNIQUE (run_id, stage, attempt)
);

CREATE TABLE zanco_artifacts (
    id            INTEGER PRIMARY KEY,
    run_id        TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage         TEXT    NOT NULL,
    path          TEXT    NOT NULL,           -- repo-relative, under work/
    content_hash  TEXT    NOT NULL,           -- 'sha256:<64 hex>'
    byte_size     INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    committed_at  TEXT                        -- set by the commit verb, same
                                              -- transaction as the domain write;
                                              -- NULL = draft, never committed
);

CREATE INDEX zanco_artifacts_hash ON zanco_artifacts (stage, content_hash);

CREATE TABLE zanco_verdicts (
    id            INTEGER PRIMARY KEY,
    run_id        TEXT    NOT NULL REFERENCES zanco_runs(id),
    stage         TEXT    NOT NULL,
    attempt       INTEGER NOT NULL,
    artifact_hash TEXT    NOT NULL,           -- 'sha256:<64 hex>'
    verdict       TEXT    NOT NULL
                  CHECK (verdict IN ('green','red','error')),
    report_json   TEXT    NOT NULL,           -- full zanco-verdict.v1 report
    created_at    TEXT    NOT NULL
);

-- The commit-refusal lookup: newest verdict for these three wins.
CREATE INDEX zanco_verdicts_lookup
    ON zanco_verdicts (stage, artifact_hash, created_at DESC);

INSERT INTO zanco_schema_version (version, applied_at)
    VALUES (1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
