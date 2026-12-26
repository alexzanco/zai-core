"""The verdict, the judge and the commit all see one read of the artifact.

Artifacts live in author-writable directories. These tests pin the fix for
REV-L4-001 / REV-SEC2-001 (bytes swapped between the gate's hash and the
judge's read) and REV-P1-012 / REV-P1-008 (symlinked artifacts and a judge
workdir next to the artifact).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

import pytest

from test_judge import FakeAdapter, _rubric
from zai_core.adapters import ADAPTERS
from zai_core.errors import IoError, ValidationError
from zai_core.gate import NamedCheck, _judge_check, _run_gate
from zai_core.state import ensure_state_schema
from zai_core.state._ledger import commit_guard, open_run
from zai_core.state.fingerprint import (
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)

GOOD = b"good text the judge approves"
BAD = b"ATTACKER PAYLOAD"


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    open_run(conn, run_id="run-1", module="m", workflow="w")
    conn.commit()
    return conn


class RecordingAdapter(FakeAdapter):
    def execute(self, req):
        self.seen = b"".join(path.read_bytes() for path in req.input_paths)
        self.workdir_seen = req.workdir
        return super().execute(req)


def _judge(tmp_path, monkeypatch) -> tuple[NamedCheck, RecordingAdapter]:
    adapter = RecordingAdapter([("ok", {"status": "pass", "reasons": []})])
    monkeypatch.setitem(ADAPTERS, "fake", adapter)
    return NamedCheck("judge", "llm", _judge_check(_rubric(tmp_path), None)), adapter


def test_judge_sees_the_hashed_bytes_even_if_the_file_changes(
    tmp_path, monkeypatch
) -> None:
    artifact = tmp_path / "out" / "draft.md"
    artifact.parent.mkdir()
    artifact.write_bytes(GOOD)

    def swap(_raw: bytes, _ctx: dict) -> list:
        artifact.write_bytes(BAD)  # the author rewrites after the hash
        return []

    judge, adapter = _judge(tmp_path, monkeypatch)
    verdict, report = _run_gate(
        _conn(),
        module="m",
        stage="s",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[NamedCheck("swap", "deterministic", swap), judge],
    )
    assert verdict == "green"
    assert GOOD in adapter.seen and BAD not in adapter.seen
    # The verdict is bound to the bytes the judge saw.
    assert report["artifactHash"] == "sha256:" + hashlib.sha256(GOOD).hexdigest()


def test_judge_workdir_is_not_next_to_the_artifact(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "out" / "draft.md"
    artifact.parent.mkdir()
    artifact.write_bytes(GOOD)
    judge, adapter = _judge(tmp_path, monkeypatch)
    _verdict, report = _run_gate(
        _conn(),
        module="m",
        stage="s",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[judge],
    )
    assert artifact.parent not in adapter.workdir_seen.parents
    assert not (artifact.parent / "judge").exists()
    assert adapter.workdir_seen.parent.stat().st_mode & 0o777 == 0o700  # private
    judge_dir = Path(report["checks"][0]["judge"]["judgeDir"])
    assert judge_dir == adapter.workdir_seen.resolve()
    assert artifact.parent not in judge_dir.parents


def test_gate_refuses_a_symlinked_artifact(tmp_path) -> None:
    secret = tmp_path / "host-secret"
    secret.write_bytes(b"token")
    artifact = tmp_path / "out" / "draft.md"
    artifact.parent.mkdir()
    os.symlink(secret, artifact)
    with pytest.raises(IoError):
        _run_gate(
            _conn(),
            module="m",
            stage="s",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=[NamedCheck("ok", "deterministic", lambda _r, _c: [])],
        )


def test_commit_guard_refuses_a_symlinked_artifact(tmp_path) -> None:
    secret = tmp_path / "host-secret"
    secret.write_bytes(b"token")
    artifact = tmp_path / "draft.md"
    os.symlink(secret, artifact)
    checks = [NamedCheck("ok", "deterministic", lambda _r, _c: [])]
    with pytest.raises(IoError):
        commit_guard(
            _conn(),
            stage="s",
            artifact_path=artifact,
            domain_write=lambda _w, _raw: None,
            run_id="run-1",
            gate_definition_fingerprint=gate_definition_fingerprint(
                module="m", stage="s", checks=checks
            ),
            semantic_input_fingerprint=semantic_input_fingerprint({}),
        )


def test_gate_refuses_a_fifo_artifact(tmp_path) -> None:
    artifact = tmp_path / "draft.md"
    os.mkfifo(artifact)
    with pytest.raises(IoError):
        _run_gate(
            _conn(),
            module="m",
            stage="s",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=[NamedCheck("ok", "deterministic", lambda _r, _c: [])],
        )


def test_wrapper_overriding_the_artifact_path_is_refused(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "out" / "draft.md"
    artifact.parent.mkdir()
    artifact.write_bytes(GOOD)
    judge, _adapter = _judge(tmp_path, monkeypatch)
    inner = judge.fn.prepare

    def view_wrapper(_raw: bytes, ctx: dict) -> object:
        view = tmp_path / "view.md"
        view.write_bytes(b"view")
        return inner({**ctx, "artifact_path": str(view)})()

    _verdict, report = _run_gate(
        _conn(),
        module="m",
        stage="s",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[NamedCheck("judge", "llm", view_wrapper)],
    )
    assert report["verdict"] == "error"
    assert "transformed ctx['artifact_bytes']" in str(report["checks"])


def test_path_override_is_refused_even_without_bytes(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "draft.md"
    artifact.write_bytes(GOOD)
    other = tmp_path / "other.md"
    other.write_bytes(BAD)
    judge, _adapter = _judge(tmp_path, monkeypatch)
    ctx = {
        "artifact_path": other,
        "gate_artifact_path": artifact,
        "artifact_bytes": None,
    }
    with pytest.raises(ValidationError):
        judge.fn.prepare(ctx)


def test_report_refuses_a_symlinked_artifact(tmp_path) -> None:
    from zai_core.state import StageRuntime

    secret = tmp_path / "host-secret"
    secret.write_bytes(b"token")
    artifact = tmp_path / "draft.md"
    os.symlink(secret, artifact)
    with pytest.raises(IoError):
        StageRuntime(_conn()).report(run_id="run-1", stage="s", artifact_path=artifact)
