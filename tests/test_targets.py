"""Safe saving: only the exact judged bytes, never over unseen content."""

from __future__ import annotations

import errno
import functools
import os
import sqlite3
import sys
from pathlib import Path

import pytest

import zai_core as zc
from zai_core.errors import ValidationError
from zai_core.light import check, run
from zai_core.state import StageRuntime


def good(draft: zc.Draft) -> list[str]:
    return [] if draft.data.startswith(b"good") else ["not good"]


def never(_attempt: zc.Attempt) -> str:
    raise AssertionError("the producer must not be called")


def _run(tmp_path: Path, producer=lambda _a: "good", **kwargs):
    kwargs.setdefault("key", "job")
    kwargs.setdefault("checks", [good])
    kwargs.setdefault("store", tmp_path / "gate.db")
    kwargs.setdefault("save_to", tmp_path / "out" / "note.txt")
    return run(producer, **kwargs)


def _out(tmp_path: Path) -> Path:
    return tmp_path / "out" / "note.txt"


def test_a_passed_draft_is_saved_byte_for_byte(tmp_path: Path) -> None:
    result = _run(tmp_path, lambda _a: b"good\r\n\xff")

    assert result.status == "passed"
    assert _out(tmp_path).read_bytes() == b"good\r\n\xff"
    assert str(result).startswith(f"passed in round 1 of 3, saved {_out(tmp_path)}")
    assert os.listdir(tmp_path / "out") == ["note.txt"]


@pytest.mark.parametrize(
    "producer_answer, checks",
    [
        ("bad", [good]),
        ("good", [lambda _d: 1 / 0]),
        (RuntimeError(), [good]),
    ],
)
def test_nothing_is_written_unless_the_draft_passed(
    tmp_path: Path, producer_answer: object, checks: list
) -> None:
    def produce(_attempt: zc.Attempt) -> object:
        if isinstance(producer_answer, Exception):
            raise producer_answer
        return producer_answer

    result = _run(tmp_path, produce, checks=checks)

    assert result.status in ("rejected", "error")
    assert result.saved is None
    assert not _out(tmp_path).exists()


def test_an_existing_file_is_replaced_and_keeps_its_mode(tmp_path: Path) -> None:
    _out(tmp_path).parent.mkdir()
    _out(tmp_path).write_text("older")
    _out(tmp_path).chmod(0o604)

    assert _run(tmp_path).status == "passed"

    assert _out(tmp_path).read_text() == "good"
    assert _out(tmp_path).stat().st_mode & 0o777 == 0o604


def test_a_new_file_gets_the_usual_mode(tmp_path: Path) -> None:
    old = os.umask(0o027)
    try:
        _run(tmp_path)
    finally:
        os.umask(old)

    assert _out(tmp_path).stat().st_mode & 0o777 == 0o640


def _edit(path: Path) -> None:
    path.write_text("someone else's work")


def _delete(path: Path) -> None:
    path.unlink()


def _link(path: Path) -> None:
    other = path.with_name("other")
    other.write_text("older")
    path.unlink()
    path.symlink_to(other)


def _folder(path: Path) -> None:
    path.unlink()
    path.mkdir()


@pytest.mark.parametrize(
    "existed, meanwhile",
    [(True, _edit), (True, _delete), (False, _edit), (True, _link), (True, _folder)],
)
def test_a_destination_changed_during_the_job_is_left_alone(
    tmp_path: Path, existed: bool, meanwhile
) -> None:
    _out(tmp_path).parent.mkdir()
    if existed:
        _out(tmp_path).write_text("older")

    def produce(_attempt: zc.Attempt) -> str:
        meanwhile(_out(tmp_path))
        return "good"

    result = _run(tmp_path, produce)

    assert result.status in ("conflict", "error")
    assert (result.status == "conflict") == (meanwhile not in (_link, _folder))
    assert result.data == b"good"
    if meanwhile is _edit:
        assert _out(tmp_path).read_text() == "someone else's work"
    if meanwhile is _delete:
        assert not _out(tmp_path).exists()
    if meanwhile is _link:
        assert _out(tmp_path).is_symlink()
        assert _out(tmp_path).read_text() == "older"


def test_a_conflict_is_seen_before_another_round_is_paid(tmp_path: Path) -> None:
    _run(tmp_path, lambda _a: "bad", max_rounds=1)
    _out(tmp_path).parent.mkdir(exist_ok=True)
    _out(tmp_path).write_text("new")

    assert _run(tmp_path, never).status == "conflict"


def test_removing_the_new_file_resolves_the_conflict_without_paying(
    tmp_path: Path,
) -> None:
    def produce(_attempt: zc.Attempt) -> str:
        _out(tmp_path).parent.mkdir()
        _out(tmp_path).write_text("in the way")
        return "good"

    assert _run(tmp_path, produce).status == "conflict"
    _out(tmp_path).unlink()

    assert _run(tmp_path, never).status == "passed"
    assert _out(tmp_path).read_text() == "good"


def test_a_symlinked_destination_is_refused_before_anything_is_paid(
    tmp_path: Path,
) -> None:
    _out(tmp_path).parent.mkdir()
    _out(tmp_path).symlink_to(tmp_path / "elsewhere")

    result = _run(tmp_path, never)

    assert (result.status, result.reasons[0].code) == ("error", "TARGET_REFUSED")
    assert not (tmp_path / "elsewhere").exists()


def test_a_folder_that_was_swapped_for_a_link_is_a_conflict(tmp_path: Path) -> None:
    _out(tmp_path).parent.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    def produce(_attempt: zc.Attempt) -> str:
        _out(tmp_path).parent.rmdir()
        _out(tmp_path).parent.symlink_to(elsewhere)
        return "good"

    assert _run(tmp_path, produce).status == "conflict"
    assert os.listdir(elsewhere) == []


@pytest.mark.parametrize("change", [_edit, _delete])
def test_a_saved_job_is_not_written_again(tmp_path: Path, change) -> None:
    _run(tmp_path)
    assert _run(tmp_path, never).status == "passed"
    change(_out(tmp_path))

    result = _run(tmp_path, never)

    assert result.status == "conflict"
    assert not _out(tmp_path).exists() or _out(tmp_path).read_text() != "good"


def test_a_saved_job_refuses_another_destination_or_other_bytes(
    tmp_path: Path,
) -> None:
    _run(tmp_path)

    other = _run(tmp_path, never, save_to=tmp_path / "other")
    bytes_ = check(
        "good but different",
        key="job",
        checks=[good],
        store=tmp_path / "gate.db",
        save_to=_out(tmp_path),
    )

    assert other.reasons[0].code == bytes_.reasons[0].code == "ALREADY_SAVED"
    assert not (tmp_path / "other").exists()
    assert _out(tmp_path).read_text() == "good"


def test_a_job_that_passed_without_a_destination_can_be_saved_later(
    tmp_path: Path,
) -> None:
    assert _run(tmp_path, save_to=None).saved is None

    assert _run(tmp_path, never).status == "passed"
    assert _out(tmp_path).read_text() == "good"


@pytest.mark.parametrize("code", [errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS])
def test_a_file_system_without_hard_links_still_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    def no_links(*_args: object) -> None:
        raise OSError(code, "no hard links")

    monkeypatch.setattr("zai_core.targets.os.link", no_links)

    assert _run(tmp_path).status == "passed"
    assert os.listdir(tmp_path / "out") == ["note.txt"]


@pytest.mark.parametrize("code", [errno.EPERM, errno.EIO])
def test_a_failed_save_is_reported_and_finished_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(code, "disk trouble")

    with monkeypatch.context() as patch:
        patch.setattr("zai_core.targets.os.link", fail)
        patch.setattr("zai_core.targets.os.replace", fail)
        result = _run(tmp_path)

    assert (result.status, result.reasons[0].code) == ("error", "SAVE_FAILED")
    assert os.listdir(tmp_path / "out") == []
    assert _run(tmp_path, never).status == "passed"


@pytest.mark.parametrize("name", ["gate.db", "gate.db-journal"])
def test_the_store_is_not_a_destination(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValidationError):
        _run(tmp_path, never, save_to=tmp_path / name)


# -- the verdict, fail closed ---------------------------------------------------


@pytest.mark.parametrize(
    "tamper, status",
    [
        ("DELETE FROM zai_verdicts", "error"),
        ("UPDATE zai_verdicts SET report_json = '{'", "error"),
        ("UPDATE zai_verdicts SET report_json = '[]'", "error"),
        (
            "UPDATE zai_verdicts SET report_json = "
            "json_set(report_json, '$.artifactHash', 'sha256:00')",
            "error",
        ),
        ("UPDATE zai_verdicts SET verdict = 'perhaps'", "error"),
        ("UPDATE zai_verdicts SET verdict = 'error'", "error"),
        # A newer red verdict after the green one.
        ("UPDATE zai_verdicts SET verdict = 'red'", "rejected"),
    ],
)
def test_without_a_readable_green_verdict_nothing_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tamper: str, status: str
) -> None:
    evaluate = StageRuntime.evaluate

    def then_tamper(self: StageRuntime, request):
        outcome = evaluate(self, request)
        with self._conn:
            self._conn.execute("PRAGMA ignore_check_constraints = ON")
            self._conn.execute(tamper)
        return outcome

    monkeypatch.setattr(StageRuntime, "evaluate", then_tamper)

    result = _run(tmp_path)

    assert result.status == status
    assert not _out(tmp_path).exists()


# -- other targets --------------------------------------------------------------


def _insert(writer: zc.state.RestrictedWriter, data: bytes) -> None:
    writer.execute("INSERT INTO notes VALUES (?)", (data,))


def _notes(tmp_path: Path) -> list:
    with sqlite3.connect(tmp_path / "gate.db") as conn:
        return conn.execute("SELECT body FROM notes").fetchall()


def test_a_database_target_writes_with_the_receipt(tmp_path: Path) -> None:
    store = tmp_path / "gate.db"
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE notes (body BLOB)")
    target = zc.SqliteTarget(store, _insert)

    for _ in range(2):
        assert _run(tmp_path, save_to=target).status == "passed"

    assert _notes(tmp_path) == [(b"good",)]


def test_a_failing_database_write_leaves_no_row(tmp_path: Path) -> None:
    store = tmp_path / "gate.db"
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE notes (body BLOB)")

    def broken(writer: zc.state.RestrictedWriter, data: bytes) -> None:
        _insert(writer, data)
        raise RuntimeError("constraint")

    result = _run(tmp_path, save_to=zc.SqliteTarget(store, broken))

    assert (result.status, result.saved) == ("error", None)
    assert _notes(tmp_path) == []
    assert _run(tmp_path, never, save_to=zc.SqliteTarget(store, _insert)).saved
    assert _notes(tmp_path) == [(b"good",)]


def test_a_database_target_must_be_the_store(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        _run(tmp_path, never, save_to=zc.SqliteTarget(tmp_path / "other.db", _insert))


def test_a_callback_gets_the_bytes_and_their_hash(tmp_path: Path) -> None:
    calls = []

    result = _run(
        tmp_path,
        save_to=zc.CallbackTarget(
            lambda data, digest: calls.append((data, digest)), identity="calls"
        ),
    )

    assert calls == [(b"good", result.hash)]


def test_a_destination_without_a_name_needs_an_identity(tmp_path: Path) -> None:
    write = functools.partial(print, "staging")
    for bare in (write, lambda _data, _digest: None):
        with pytest.raises(ValidationError, match="identity="):
            zc.CallbackTarget(bare)
        with pytest.raises(ValidationError, match="identity="):
            zc.SqliteTarget(tmp_path / "gate.db", bare)

    assert _run(tmp_path, save_to=zc.CallbackTarget(write, identity="staging")).saved
    other = _run(tmp_path, never, save_to=zc.CallbackTarget(write, identity="prod"))
    assert (other.status, other.saved) != ("passed", "through prod")


@pytest.mark.skipif(
    sys.getfilesystemencoding() != "utf-8", reason="needs a UTF-8 file system encoding"
)
def test_a_name_as_long_as_the_file_system_allows_is_saved(tmp_path: Path) -> None:
    out = tmp_path / ("\u65e5" * 85)

    assert _run(tmp_path, save_to=out).status == "passed"
    assert out.read_bytes() == b"good"
