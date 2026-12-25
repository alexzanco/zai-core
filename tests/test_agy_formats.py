"""agy's private formats: one owner, and unknown ones fail loudly."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from test_supervisor import (
    _agy_capture,
)
from zai_core import token_accounting
from zai_core._agy import UnknownAgyFormat
from zai_core.sandbox.turn_probe import AgyTurnProbe


def test_a_transcript_in_an_unknown_format_fails_loudly(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        "".join(json.dumps({"seq": i, "kind": "reply"}) + "\n" for i in range(5))
    )
    with pytest.raises(UnknownAgyFormat, match="transcript format"):
        AgyTurnProbe(capture)()


def test_token_accounting_refuses_an_unreadable_database(tmp_path: Path) -> None:
    database = tmp_path / "session.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB)")
    connection.execute("INSERT INTO gen_metadata VALUES (1, ?)", (b"\x0a\x02hi",))
    connection.commit()
    connection.close()
    with pytest.raises(UnknownAgyFormat, match="gen_metadata"):
        token_accounting.collect([database])
