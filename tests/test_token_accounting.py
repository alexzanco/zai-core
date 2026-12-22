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


def _metadata(new: int, output: int, cached: int = 0) -> bytes:
    fields = b"".join(
        _varint(field << 3) + _varint(value)
        for field, value in ((1, 1020), (2, new), (3, output), (5, cached))
    )
    return b"prefix\x12" + bytes((len(fields),)) + fields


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
