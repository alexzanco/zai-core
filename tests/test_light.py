"""The light front door: `run` and `check`, the draft store and resume."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

import zai_core as zc
from zai_core.errors import ValidationError
from zai_core.light import check, run

JOB = Path(__file__).parent / "fixtures" / "light_job.py"


class Producer:
    """Hands out the given drafts in order and remembers what it was told."""

    def __init__(self, *drafts: object) -> None:
        self.drafts = list(drafts)
        self.attempts: list[zc.Attempt] = []

    def __call__(self, attempt: zc.Attempt) -> object:
        self.attempts.append(attempt)
        draft = self.drafts[len(self.attempts) - 1]
        if isinstance(draft, BaseException):
            raise draft
        return draft


def good(draft: zc.Draft) -> list[str]:
    return [] if draft.data.startswith(b"good") else ["not good"]


def never(_attempt: zc.Attempt) -> str:
    raise AssertionError("the producer must not be called")


def _run(tmp_path: Path, producer, **kwargs):
    kwargs.setdefault("key", "job")
    kwargs.setdefault("checks", [good])
    kwargs.setdefault("store", tmp_path / "gate.db")
    return run(producer, **kwargs)


def test_a_draft_that_passes_is_returned_and_stored(tmp_path: Path) -> None:
    result = _run(tmp_path, Producer("good one"))

    assert (result.status, result.round, result.max_rounds) == ("passed", 1, 3)
    assert result.data == b"good one"
    assert result.text == "good one"
    assert str(result).startswith("passed in round 1 of 3, not saved")
    with sqlite3.connect(tmp_path / "gate.db") as conn:
        rows = conn.execute("SELECT data FROM zai_drafts").fetchall()
    assert rows == [(b"good one",)]
    assert (tmp_path / "gate.db").stat().st_mode & 0o777 == 0o600


def test_a_rejection_goes_back_to_the_producer(tmp_path: Path) -> None:
    producer = Producer("bad", "good")

    result = _run(tmp_path, producer)

    assert (result.status, result.round) == ("passed", 2)
    assert [a.round for a in producer.attempts] == [1, 2]
    assert producer.attempts[0].feedback == ""
    assert producer.attempts[1].feedback == "CHECK_FAILED: not good"


def test_out_of_rounds_is_a_result_and_a_rerun_pays_nothing(tmp_path: Path) -> None:
    result = _run(tmp_path, Producer("bad 1", "bad 2"), max_rounds=2)

    assert (result.status, result.round, result.data) == ("rejected", 2, b"bad 2")
    assert str(result).startswith("rejected after 2 of 2 rounds, nothing saved\n")
    again = _run(tmp_path, never, max_rounds=2)
    assert (again.status, again.hash) == ("rejected", result.hash)


def test_the_round_limit_counts_drafts_of_earlier_processes(tmp_path: Path) -> None:
    _run(tmp_path, Producer("bad 1"), max_rounds=1)
    producer = Producer("bad 2", "bad 3")

    result = _run(tmp_path, producer, max_rounds=3)

    assert (result.status, result.round) == ("rejected", 3)
    assert [a.round for a in producer.attempts] == [2, 3]


def test_a_passed_job_asks_no_producer_again(tmp_path: Path) -> None:
    _run(tmp_path, Producer("good"))

    assert _run(tmp_path, never).status == "passed"


@pytest.mark.parametrize(
    "change", [{"inputs": {"page": "new"}}, {"key": "other"}, {"inputs": {}}]
)
def test_a_changed_key_or_input_is_a_new_job(tmp_path: Path, change: dict) -> None:
    _run(tmp_path, Producer("good old"), inputs={"page": "old"})
    producer = Producer("good new")

    result = _run(tmp_path, producer, **{"inputs": {"page": "old"}} | change)

    assert result.data == b"good new"
    assert len(producer.attempts) == 1


def test_checks_see_the_inputs_and_cannot_change_them(tmp_path: Path) -> None:
    def meddle(draft: zc.Draft) -> list[str]:
        with pytest.raises(TypeError):
            draft.inputs["page"] = "x"  # type: ignore[index]
        return [] if draft.inputs["page"] == "p" else ["wrong"]

    assert _run(
        tmp_path, Producer("d"), checks=[meddle], inputs={"page": "p"}
    ).status == ("passed")


def test_a_check_that_raises_is_an_error_and_keeps_the_draft(tmp_path: Path) -> None:
    def broken(_draft: zc.Draft) -> list[str]:
        raise OSError("no network")

    result = _run(tmp_path, Producer("good"), checks=[broken])

    assert (result.status, result.round) == ("error", 1)
    assert "no network" in result.reasons[0].message
    assert _run(tmp_path, never).status == "passed"


@pytest.mark.parametrize(
    "answer", [None, True, "a string", [1], [zc.Reason("lower", "x")], {"a": 1}]
)
def test_a_check_that_answers_nonsense_is_an_error(
    tmp_path: Path, answer: object
) -> None:
    result = _run(tmp_path, Producer("good"), checks=[good, lambda _d: answer])

    assert result.status == "error"


def test_a_producer_that_raises_uses_no_round(tmp_path: Path) -> None:
    result = _run(tmp_path, Producer(RuntimeError("boom")))

    assert (result.status, result.round, result.hash) == ("error", 0, None)
    assert result.reasons[0].code == "PRODUCER_ERROR"
    assert _run(tmp_path, Producer("good"), max_rounds=1).round == 1


def test_a_producer_that_returns_no_text_is_an_error(tmp_path: Path) -> None:
    assert _run(tmp_path, Producer(None)).status == "error"


def test_drafts_that_are_not_text_are_kept_as_they_are(tmp_path: Path) -> None:
    result = _run(tmp_path, Producer(b"good\xff\x00"))

    assert (result.status, result.data, result.text) == (
        "passed",
        b"good\xff\x00",
        None,
    )


def test_a_lone_surrogate_does_not_lose_the_draft(tmp_path: Path) -> None:
    result = _run(tmp_path, Producer("good \ud800"))

    assert (result.status, result.text) == ("passed", None)


def test_a_stored_draft_that_was_changed_is_never_passed(tmp_path: Path) -> None:
    _run(tmp_path, Producer("good"))
    with sqlite3.connect(tmp_path / "gate.db") as conn:
        conn.execute("UPDATE zai_drafts SET data = ?", (b"good but edited",))

    result = _run(tmp_path, never)

    assert (result.status, result.reasons[0].code) == ("error", "STORE_UNREADABLE")


def test_check_is_one_round_on_the_given_bytes(tmp_path: Path) -> None:
    kwargs = {"key": "w", "store": tmp_path / "gate.db", "checks": [good]}

    first = check(b"bad", **kwargs)
    same = check(b"bad", **kwargs)
    second = check(b"good", **kwargs)

    assert (first.status, first.round) == ("rejected", 1)
    assert same.round == 1
    assert (second.status, second.round, second.data) == ("passed", 2, b"good")
    assert str(first).startswith("rejected, nothing saved")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"key": ""},
        {"checks": []},
        {"max_rounds": 0},
        {"inputs": {"page": Path("x")}},
        {"store": ":memory:"},
    ],
)
def test_a_wrong_call_is_refused_before_anything_is_paid(
    tmp_path: Path, kwargs: dict
) -> None:
    with pytest.raises(ValidationError):
        _run(tmp_path, never, **kwargs)


# -- crashes and two processes ------------------------------------------------


def _job(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(JOB), str(tmp_path)],
        env=os.environ | env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _calls(tmp_path: Path, name: str) -> int:
    path = tmp_path / f"{name}.calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


@pytest.mark.parametrize("point", ["after-producer"])
def test_a_killed_job_repeats_no_finished_paid_call(tmp_path: Path, point: str) -> None:
    killed = _job(tmp_path, KILL_AT=point)
    assert killed.returncode == -signal.SIGKILL, killed.stderr

    done = _job(tmp_path)

    assert done.stdout.startswith("passed"), done.stderr
    assert _calls(tmp_path, "producer") == 1
    assert (tmp_path / "out.txt").read_text() == "good draft"
    assert sorted(p.name for p in tmp_path.glob(".out.txt*")) == []


@pytest.mark.parametrize("point", ["before-replace", "after-replace"])
def test_a_killed_replace_is_finished_by_the_next_run(
    tmp_path: Path, point: str
) -> None:
    (tmp_path / "out.txt").write_text("older")
    (tmp_path / "out.txt").chmod(0o640)

    assert _job(tmp_path, KILL_AT=point).returncode == -signal.SIGKILL
    assert (tmp_path / "out.txt").read_text() in ("older", "good draft")
    done = _job(tmp_path)

    assert done.stdout.startswith("passed"), done.stdout + done.stderr
    assert (tmp_path / "out.txt").read_text() == "good draft"
    assert (tmp_path / "out.txt").stat().st_mode & 0o777 == 0o640
    assert _calls(tmp_path, "producer") == 1


@pytest.mark.parametrize("point", ["before-save", "in-write"])
def test_a_killed_database_save_writes_once(tmp_path: Path, point: str) -> None:
    assert _job(tmp_path, TARGET="sqlite", KILL_AT=point).returncode == -signal.SIGKILL

    for _ in range(2):
        assert _job(tmp_path, TARGET="sqlite").stdout.startswith("passed")

    with sqlite3.connect(tmp_path / "gate.db") as conn:
        assert conn.execute("SELECT body FROM notes").fetchall() == [(b"good draft",)]
    assert _calls(tmp_path, "producer") == 1


def test_a_killed_callback_is_called_again_but_nothing_is_paid(
    tmp_path: Path,
) -> None:
    killed = _job(tmp_path, TARGET="callback", KILL_AT="after-callback")
    assert killed.returncode == -signal.SIGKILL

    for _ in range(2):
        assert _job(tmp_path, TARGET="callback").stdout.startswith("passed")

    assert _calls(tmp_path, "delivery") == 2
    assert _calls(tmp_path, "producer") == 1


def test_a_producer_killed_before_it_returns_is_called_again(tmp_path: Path) -> None:
    assert _job(tmp_path, KILL_AT="in-producer").returncode == -signal.SIGKILL

    assert _job(tmp_path).stdout.startswith("passed")
    assert _calls(tmp_path, "producer") == 2


def test_two_processes_with_one_key_do_not_both_pay(tmp_path: Path) -> None:
    first = subprocess.Popen(
        [sys.executable, str(JOB), str(tmp_path)],
        env=os.environ | {"WAIT_FOR": str(tmp_path / "go")},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(600):
            if _calls(tmp_path, "producer"):
                break
            time.sleep(0.05)

        second = _job(tmp_path)

        assert "BUSY" in second.stdout, second.stderr
        (tmp_path / "go").write_text("")
        assert first.communicate(timeout=60)[0].startswith("passed")
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
    assert _calls(tmp_path, "producer") == 1


def test_the_lock_of_a_killed_process_does_not_stay(tmp_path: Path) -> None:
    _job(tmp_path, KILL_AT="in-producer")

    assert "BUSY" not in _job(tmp_path).stdout
