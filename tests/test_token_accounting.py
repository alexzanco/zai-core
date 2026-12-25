from __future__ import annotations

import sqlite3
from pathlib import Path

from zai_core.token_accounting import collect, workflow_metrics


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        encoded.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(encoded)


def _nested(field: int, body: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(body)) + body


def _metadata(new: int, output: int, cached: int = 0, *, padding: int = 0) -> bytes:
    """A synthetic gen_metadata blob: the usage message at field path 1/17/2."""
    usage = b"".join(
        _varint(field << 3) + _varint(value)
        for field, value in ((1, 1020), (2, new), (3, output), (5, cached))
        if value  # protobuf leaves zero values out
    )
    if padding:
        usage += _nested(9, b"x" * padding)
    # Unrelated fields around the path, as a real message has them.
    step = _nested(3, b"other") + _nested(17, _nested(2, usage))
    return _nested(1, step) + _nested(4, b"trailer")


def test_collect_decodes_postmortem_gen_metadata_shape(tmp_path: Path) -> None:
    database = tmp_path / "session-1.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB)")
    connection.execute(
        "INSERT INTO gen_metadata VALUES (?, ?)", (1, _metadata(10, 3, 7))
    )
    connection.execute(
        "INSERT INTO gen_metadata VALUES (?, ?)", (2, _metadata(20, 5, 11))
    )
    connection.commit()
    connection.close()

    report = collect(
        [database],
        {"session-1": "curate-1"},
        {
            "curate-1": {
                "tool_calls": 2,
                "tool_result_bytes": 128,
                "termination_reason": "completed",
            }
        },
    )

    assert report["sessions"] == [
        {
            "session_id": "session-1",
            "node": "curate-1",
            "new_input_tokens": 30,
            "cached_input_tokens": 18,
            "output_tokens": 8,
            "steps": 2,
            "peak_context_tokens": 31,
            "tool_calls": 2,
            "tool_result_bytes": 128,
            "termination_reason": "completed",
        }
    ]


def test_workflow_metrics_reads_tool_bytes_and_termination(tmp_path: Path) -> None:
    database = tmp_path / "archon.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE remote_agent_workflow_events "
        "(id TEXT, workflow_run_id TEXT, event_type TEXT, step_name TEXT, "
        "data TEXT, created_at TEXT)"
    )
    events = [
        ("1", "run-1", "tool_called", "curate-1", "{}", "1"),
        ("2", "run-1", "tool_result", "curate-1", '{"tool_result_bytes": 12}', "2"),
        (
            "3",
            "run-1",
            "node_failed",
            "curate-1",
            '{"error": "BUDGET_EXCEEDED:max_tool_calls"}',
            "3",
        ),
    ]
    connection.executemany(
        "INSERT INTO remote_agent_workflow_events VALUES (?, ?, ?, ?, ?, ?)", events
    )
    connection.commit()
    connection.close()

    assert workflow_metrics(database, "run-1") == {
        "curate-1": {
            "tool_calls": 1,
            "tool_result_bytes": 12,
            "termination_reason": "BUDGET_EXCEEDED:max_tool_calls",
        }
    }


def _database(path: Path, *blobs: object) -> Path:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB)")
    connection.executemany(
        "INSERT INTO gen_metadata VALUES (?, ?)", list(enumerate(blobs))
    )
    connection.commit()
    connection.close()
    return path


def test_collect_counts_a_usage_message_of_128_bytes_or_more(tmp_path: Path) -> None:
    database = _database(
        tmp_path / "long.db", _metadata(300, 40, 5000, padding=200)
    )

    totals = collect([database])["totals"]

    assert totals["steps"] == 1
    assert totals["new_input_tokens"] == 300
    assert totals["output_tokens"] == 40
    assert totals["cached_input_tokens"] == 5000


def test_collect_skips_blobs_it_cannot_read(tmp_path: Path) -> None:
    good = _metadata(10, 3)
    database = _database(
        tmp_path / "mixed.db",
        good[:-20],  # truncated
        b"\xff" * 12,  # a varint that never ends
        b"\x00\x01",  # field number 0
        _nested(1, _nested(3, b"no usage here")),
        _nested(1, _nested(17, _nested(2, _nested(9, b"no counts")))),
        None,
        "text",
        good,
    )

    totals = collect([database])["totals"]

    assert totals["steps"] == 1
    assert totals["new_input_tokens"] == 10
    assert totals["cached_input_tokens"] == 0
