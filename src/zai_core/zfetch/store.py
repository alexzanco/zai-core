"""Private SQLite store owned only by the standalone zfetch CLI.

Experimental: may change in a minor release.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from zai_core.atomic import write_bytes_atomic
from zai_core.errors import FetchQualityError, IoError, ValidationError
from zai_core.fetch import FetchResult
from zai_core.fetch.rawstore import raw_file, relative_raw_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    title TEXT,
    fetched_at TEXT NOT NULL,
    medium TEXT NOT NULL,
    language TEXT,
    content_hash TEXT NOT NULL,
    raw_path TEXT NOT NULL,
    error_kind TEXT,
    text TEXT NOT NULL
);
"""


def _switch_to_wal(conn: sqlite3.Connection) -> None:
    """SQLite does not apply the busy timeout to this switch, so wait here."""
    deadline = time.monotonic() + 5
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _connect(data_dir: Path) -> sqlite3.Connection:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(data_dir / "sources.sqlite")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        _switch_to_wal(conn)
        conn.executescript(SCHEMA)
        return conn
    except (OSError, sqlite3.Error) as exc:
        raise IoError(
            "store-open-failed",
            f"Could not open zfetch workspace at {data_dir}: {exc}",
        ) from exc


def _summary(row: sqlite3.Row | dict[str, object], *, existing: bool) -> dict:
    text = row["text"] or ""
    return {
        "existing": existing,
        "id": row["id"],
        "url": row["url"],
        "title": row["title"],
        "fetched_at": row["fetched_at"],
        "medium": row["medium"],
        "language": row["language"],
        "content_hash": row["content_hash"],
        "raw_path": row["raw_path"],
        "error_kind": row["error_kind"],
        "word_count": len(str(text).split()),
    }


def get_by_url(data_dir: Path, url: str) -> dict | None:
    conn = _connect(data_dir)
    try:
        row = conn.execute("SELECT * FROM sources WHERE url = ?", (url,)).fetchone()
        return _summary(row, existing=True) if row is not None else None
    finally:
        conn.close()


def _refuse_blocked(data_dir: Path, url: str, result: FetchResult) -> None:
    """Keep a block page's bytes for review, never as a source.

    See `contracts/fetch-receipt.md`: a rejected fetch has no source row.
    """
    path = relative_raw_path(result.content_hash, result.suffix)
    try:
        snapshot = raw_file(data_dir, result.content_hash, result.suffix)
        if not snapshot.exists():
            write_bytes_atomic(snapshot, result.content)
    except OSError as exc:
        raise IoError(
            "store-write-failed",
            f"Could not store fetched source in {data_dir}: {exc}",
        ) from exc
    raise FetchQualityError(
        "fetch-quality",
        f"Extraction blocked for {url}: the site answered with a block page.",
        {
            "url": url,
            "error_kind": result.error_kind,
            "content_hash": result.content_hash,
            "raw_path": path,
        },
    )


def store_result(data_dir: Path, url: str, result: FetchResult) -> dict:
    if result.error_kind == "blocked":
        _refuse_blocked(data_dir, url, result)
    conn = _connect(data_dir)
    path = relative_raw_path(result.content_hash, result.suffix)
    source: dict[str, object] = {
        "url": url,
        "title": result.title,
        "fetched_at": result.fetched_at,
        "medium": result.medium,
        "language": result.language,
        "content_hash": result.content_hash,
        "raw_path": path,
        "error_kind": result.error_kind,
        "text": result.text,
    }
    try:
        conn.execute("BEGIN")
        cursor = conn.execute(
            """
            INSERT INTO sources (
                url, title, fetched_at, medium, language, content_hash,
                raw_path, error_kind, text
            ) VALUES (
                :url, :title, :fetched_at, :medium, :language, :content_hash,
                :raw_path, :error_kind, :text
            )
            ON CONFLICT (url) DO UPDATE SET
                title = excluded.title, fetched_at = excluded.fetched_at,
                medium = excluded.medium, language = excluded.language,
                content_hash = excluded.content_hash,
                raw_path = excluded.raw_path, error_kind = excluded.error_kind,
                text = excluded.text
            RETURNING id
            """,
            source,
        )
        source_id = int(cursor.fetchone()[0])
        snapshot = raw_file(data_dir, result.content_hash, result.suffix)
        if not snapshot.exists():
            write_bytes_atomic(snapshot, result.content)
        conn.commit()
        return _summary({**source, "id": source_id}, existing=False)
    except (OSError, sqlite3.Error) as exc:
        conn.rollback()
        raise IoError(
            "store-write-failed",
            f"Could not store fetched source in {data_dir}: {exc}",
        ) from exc
    finally:
        conn.close()


def get_source(data_dir: Path, source_id: int) -> dict[str, object]:
    conn = _connect(data_dir)
    try:
        row = conn.execute(
            "SELECT * FROM sources WHERE id = ?",
            (source_id,),
        ).fetchone()
        if row is None:
            raise ValidationError(
                "source-not-found",
                f"Source {source_id} was not found. Run `zfetch list --json`.",
                help_command="zfetch list --json",
            )
        return dict(row)
    finally:
        conn.close()


def list_sources(data_dir: Path, *, limit: int) -> dict[str, object]:
    if limit < 1:
        raise ValidationError(
            "invalid-limit",
            "--limit must be a positive integer. Example: zfetch list --limit 20.",
            suggestion="zfetch list --limit 20",
        )
    conn = _connect(data_dir)
    try:
        rows = conn.execute(
            "SELECT * FROM sources ORDER BY id DESC LIMIT ?",
            (limit + 1,),
        ).fetchall()
        truncated = len(rows) > limit
        summaries = [_summary(row, existing=True) for row in rows[:limit]]
        return {
            "sources": summaries,
            "limit": limit,
            "truncated": truncated,
            "hint": (
                "Increase --limit or use `zfetch get <id> --json`."
                if truncated
                else None
            ),
        }
    finally:
        conn.close()
