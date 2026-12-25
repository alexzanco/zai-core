"""The one owner of agy's private file formats.

agy documents none of these. Everything zai-core knows about them lives here:
the login files, the transcript and the token accounting in the conversation
database. An unrecognised format raises `UnknownAgyFormat`; it is never read as
"nothing happened" or "no tokens".
"""

from __future__ import annotations

from collections.abc import Mapping

# Relative to HOME.
APP_DIR = ".gemini/antigravity-cli"
# The login agy reads. AGY 1.6 rewrites it under a longer name (plus an empty
# "-session" companion), so every name with this prefix is a copy of the login.
TOKEN_NAME = "antigravity-oauth-token"
UNIFIED_TOKEN_NAME = f"{TOKEN_NAME}-unified"
# Below APP_DIR/brain/<conversation>.
TRANSCRIPT_PARTS = (".system_generated", "logs", "transcript_full.jsonl")

# Complete transcript rows after which none looking like agy's means the format
# changed.
UNKNOWN_FORMAT_ROWS = 4

# Where a step's usage message sits in its gen_metadata blob.
_USAGE_PATH = (1, 17, 2)


class UnknownAgyFormat(ValueError):
    """agy wrote a file this version of zai-core cannot read."""


def is_transcript_row(row: object) -> bool:
    """Whether a parsed JSONL line has the shape of an agy transcript row."""
    return isinstance(row, Mapping) and isinstance(row.get("source"), str)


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


def _usage_message(blob: bytes) -> list[tuple[int, int | bytes | None]] | None:
    """The fields of one step's usage message; None when the blob has none.

    The path is walked field by field: a byte scan reads the wrong bytes once a
    length needs more than one byte.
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
    return message


def has_usage_message(blob: bytes) -> bool:
    """Whether the blob has the known layout, with or without token counts."""
    return _usage_message(blob) is not None


def step_usage(blob: bytes) -> dict[int, int] | None:
    """One step's token counts, or None when it has none.

    Protobuf leaves zero values out, so a count missing beside the others is
    zero, and a step that used no tokens has no count at all. Field 2 is new
    input, 3 output, 5 cached.
    """
    message = _usage_message(blob)
    if message is None:
        return None
    counts = {field: value for field, value in message if isinstance(value, int)}
    return counts if counts.keys() & {2, 3, 5} else None
