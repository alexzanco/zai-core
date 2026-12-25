"""Decode AGY ``gen_metadata`` SQLite accounting into JSON-ready metrics."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


def _varint(data: bytes, index: int) -> tuple[int, int]:
    value = 0
    # A 64-bit varint is at most ten bytes.
    for shift in range(0, 70, 7):
        if index >= len(data):
            break
        byte = data[index]
        index += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, index
    raise ValueError("truncated protobuf varint")


def _fields(data: bytes) -> list[tuple[int, int | bytes | None]]:
    """The fields of one protobuf message; ValueError unless it parses to the end.

    A value is an int for a varint, bytes for a length-delimited field and None
    for the fixed-width types.
    """
    fields: list[tuple[int, int | bytes | None]] = []
    index = 0
    while index < len(data):
        key, index = _varint(data, index)
        field, wire_type = key >> 3, key & 7
        value: int | bytes | None = None
        if wire_type == 0:
            value, index = _varint(data, index)
        elif wire_type == 2:
            length, index = _varint(data, index)
            value = data[index : index + length]
            index += length
        elif wire_type in (1, 5):
            index += 8 if wire_type == 1 else 4
        else:
            raise ValueError("unsupported protobuf wire type")
        if field == 0 or index > len(data):
            raise ValueError("malformed protobuf message")
        fields.append((field, value))
    return fields


# Where a step's usage message sits in its gen_metadata blob.
_USAGE_PATH = (1, 17, 2)


def _step_usage(blob: bytes) -> dict[int, int] | None:
    """One step's token counts, or None when the blob holds none that can be read.

    The path is walked field by field: a byte scan reads the wrong bytes once a
    length needs more than one byte. Protobuf leaves zero values out, so a count
    missing beside the others is zero.
    """
    try:
        message = _fields(blob)
        for wanted in _USAGE_PATH:
            nested = next(
                (
                    value
                    for field, value in message
                    if field == wanted and isinstance(value, bytes)
                ),
                None,
            )
            if nested is None:
                return None
            message = _fields(nested)
    except ValueError:
        return None
    counts = {field: value for field, value in message if isinstance(value, int)}
    return counts if counts.keys() & {2, 3, 5} else None


def _steps(path: Path) -> list[dict[int, int]]:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT data FROM gen_metadata ORDER BY idx")
        return [
            usage
            for (blob,) in rows
            if isinstance(blob, bytes) and (usage := _step_usage(blob)) is not None
        ]
    finally:
        connection.close()


def collect(
    databases: Iterable[Path],
    session_node_map: Mapping[str, str] | None = None,
    node_metrics: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return normalized per-session metrics and totals for AGY conversations."""
    mapping = session_node_map or {}
    workflow_metrics = node_metrics or {}
    sessions: list[dict[str, Any]] = []
    for database in sorted(databases):
        steps = _steps(database)
        new_input = sum(step.get(2, 0) for step in steps)
        cached_input = sum(step.get(5, 0) for step in steps)
        output = sum(step.get(3, 0) for step in steps)
        node = mapping.get(database.stem)
        metrics = workflow_metrics.get(node or "", {})
        sessions.append(
            {
                "session_id": database.stem,
                "node": node,
                "new_input_tokens": new_input,
                "cached_input_tokens": cached_input,
                "output_tokens": output,
                "steps": len(steps),
                "peak_context_tokens": max(
                    (step.get(2, 0) + step.get(5, 0) for step in steps), default=0
                ),
                "tool_calls": metrics.get("tool_calls"),
                "tool_result_bytes": metrics.get("tool_result_bytes"),
                "termination_reason": metrics.get("termination_reason"),
            }
        )
    return {
        "sessions": sessions,
        "totals": {
            "new_input_tokens": sum(item["new_input_tokens"] for item in sessions),
            "cached_input_tokens": sum(
                item["cached_input_tokens"] for item in sessions
            ),
            "output_tokens": sum(item["output_tokens"] for item in sessions),
            "steps": sum(item["steps"] for item in sessions),
        },
    }


def workflow_metrics(
    archon_db: Path, workflow_run_id: str
) -> dict[str, dict[str, Any]]:
    """Read persisted tool and termination metrics for one Archon workflow run."""
    connection = sqlite3.connect(f"file:{archon_db}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT event_type, step_name, data "
            "FROM remote_agent_workflow_events "
            "WHERE workflow_run_id = ? ORDER BY created_at, id",
            (workflow_run_id,),
        )
        metrics: dict[str, dict[str, Any]] = {}
        for event_type, step_name, raw_data in rows:
            if not step_name:
                continue
            node = metrics.setdefault(
                step_name,
                {"tool_calls": 0, "tool_result_bytes": 0, "termination_reason": None},
            )
            try:
                data = json.loads(raw_data) if isinstance(raw_data, str) else {}
            except json.JSONDecodeError:
                data = {}
            if event_type == "tool_called":
                node["tool_calls"] += 1
            elif event_type == "tool_result":
                node["tool_result_bytes"] += int(data.get("tool_result_bytes", 0))
            elif event_type == "node_completed":
                node["termination_reason"] = data.get("stop_reason", "completed")
            elif event_type == "node_failed":
                node["termination_reason"] = data.get("error", "failed")
        return metrics
    finally:
        connection.close()
