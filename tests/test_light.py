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


# -- judges ------------------------------------------------------------------


class Judge:
    def __init__(self, *answers: object, identity: str = "judge-1") -> None:
        self.answers = list(answers)
        self.identity = identity
        self.calls = 0

    def __call__(self, _draft: zc.Draft) -> object:
        answer = self.answers[self.calls]
        self.calls += 1
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_the_judge_rejects_with_reasons(tmp_path: Path) -> None:
    judge = Judge(zc.Verdict(False, ["too long"]), zc.Verdict(True))
    producer = Producer("good long", "good short")

    result = _run(tmp_path, producer, judge=judge)

    assert (result.status, result.round) == ("passed", 2)
    assert producer.attempts[1].feedback == "JUDGE_REJECTED: too long"


def test_a_judge_alone_can_gate(tmp_path: Path) -> None:
    result = _run(
        tmp_path, Producer("x"), checks=[], judge=Judge(zc.Verdict(False)), max_rounds=1
    )

    assert (result.status, result.reasons[0].code) == ("rejected", "JUDGE_REJECTED")


def test_the_judge_is_not_asked_when_a_check_fails(tmp_path: Path) -> None:
    judge = Judge()

    _run(tmp_path, Producer("bad"), judge=judge, max_rounds=1)

    assert judge.calls == 0


@pytest.mark.parametrize(
    "answer",
    [
        ConnectionError("unreachable"),
        True,
        "ok",
        {"ok": True},
        zc.Verdict("yes"),  # type: ignore[arg-type]
        zc.Verdict(True, ["but"]),
        zc.Verdict(False, "why"),
        zc.Verdict(False, [1]),  # type: ignore[list-item]
    ],
)
def test_a_judge_that_cannot_answer_is_an_error_and_nothing_is_saved(
    tmp_path: Path, answer: object
) -> None:
    out = tmp_path / "out.txt"

    result = _run(tmp_path, Producer("good"), judge=Judge(answer), save_to=out)

    assert (result.status, result.data) == ("error", b"good")
    assert not out.exists()
    again = _run(tmp_path, never, judge=Judge(zc.Verdict(True)), save_to=out)
    assert again.status == "passed"


def test_a_judge_is_asked_once_per_draft_and_identity(tmp_path: Path) -> None:
    first = Judge(zc.Verdict(True))
    _run(tmp_path, Producer("good"), judge=first)
    _run(tmp_path, never, judge=first)
    newer = Judge(zc.Verdict(False), identity="judge-2")

    result = _run(tmp_path, never, judge=newer, max_rounds=1)

    assert (first.calls, newer.calls, result.status) == (1, 1, "rejected")


@pytest.mark.parametrize("judge", [lambda _d: None, object()])
def test_a_judge_without_identity_is_refused(tmp_path: Path, judge) -> None:
    with pytest.raises(ValidationError):
        _run(tmp_path, never, judge=judge)


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE zai_decisions SET status = 'maybe'",
        "UPDATE zai_decisions SET reasons_json = '{'",
        "UPDATE zai_decisions SET reasons_json = '[1]'",
        "UPDATE zai_decisions SET status = 'fail'",
    ],
)
def test_an_unreadable_decision_saves_nothing_and_is_not_paid_again(
    tmp_path: Path, tamper: str
) -> None:
    judge = Judge(zc.Verdict(True))
    _run(tmp_path, Producer("good"), judge=judge)
    with sqlite3.connect(tmp_path / "gate.db") as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(tamper)

    result = _run(tmp_path, never, judge=judge, save_to=tmp_path / "out.txt")

    assert (result.status, result.reasons[0].code) == ("error", "STORE_UNREADABLE")
    assert not (tmp_path / "out.txt").exists()
    assert judge.calls == 1


# -- a human as judge ----------------------------------------------------------


def _human(tmp_path: Path, producer, **kwargs):
    return _run(
        tmp_path, producer, judge=zc.human, save_to=tmp_path / "out.txt", **kwargs
    )


def test_a_human_job_waits_and_saves_what_was_approved(tmp_path: Path) -> None:
    store = tmp_path / "gate.db"
    waiting = _human(tmp_path, Producer("good"))
    assert waiting.status == "waiting"
    assert _human(tmp_path, never).status == "waiting"
    assert not (tmp_path / "out.txt").exists()

    zc.approve(store, "job", waiting.hash)
    result = _human(tmp_path, never)

    assert result.status == "passed"
    assert (tmp_path / "out.txt").read_text() == "good"
    with pytest.raises(ValidationError, match="already saved"):
        zc.reject(store, "job", waiting.hash)


def test_a_human_rejection_starts_a_new_round(tmp_path: Path) -> None:
    store = tmp_path / "gate.db"
    waiting = _human(tmp_path, Producer("good one"))
    zc.reject(store, "job", waiting.hash, ["say more"])
    producer = Producer("good two")

    second = _human(tmp_path, producer)

    assert (second.status, second.round) == ("waiting", 2)
    assert producer.attempts[0].feedback == "REJECTED_BY_PERSON: say more"
    with pytest.raises(ValidationError):
        zc.approve(store, "job", waiting.hash)
    assert not (tmp_path / "out.txt").exists()


def test_a_human_rejection_holds_when_the_judge_is_removed(tmp_path: Path) -> None:
    waiting = _human(tmp_path, Producer("good"))
    zc.reject(tmp_path / "gate.db", "job", waiting.hash)

    result = _run(tmp_path, never, max_rounds=1, save_to=tmp_path / "out.txt")

    assert result.status == "rejected"
    assert not (tmp_path / "out.txt").exists()


@pytest.mark.parametrize("key, digest", [("job", "sha256:00"), ("other", None)])
def test_a_human_approves_only_a_draft_that_is_there(
    tmp_path: Path, key: str, digest: str | None
) -> None:
    waiting = _human(tmp_path, Producer("good"))

    with pytest.raises(ValidationError):
        zc.approve(tmp_path / "gate.db", key, digest or waiting.hash)
    with pytest.raises(ValidationError):
        zc.approve(tmp_path / "no.db", key, waiting.hash)


def test_a_person_answers_a_judge_that_left_it_open(tmp_path: Path) -> None:
    judge = Judge(None)
    waiting = _run(tmp_path, Producer("good"), judge=judge)
    assert waiting.status == "waiting"
    zc.approve(tmp_path / "gate.db", "job", waiting.hash)

    assert _run(tmp_path, never, judge=judge).status == "passed"
    assert judge.calls == 1


def test_an_approval_does_not_overrule_a_judge(tmp_path: Path) -> None:
    judge = Judge(zc.Verdict(False))
    rejected = _run(tmp_path, Producer("good"), judge=judge, max_rounds=1)
    zc.approve(tmp_path / "gate.db", "job", rejected.hash)

    assert _run(tmp_path, never, judge=judge, max_rounds=1).status == "rejected"


def test_a_decision_belongs_to_the_job_the_person_saw(tmp_path: Path) -> None:
    store = tmp_path / "gate.db"
    old = _human(tmp_path, Producer("good"), inputs={"page": "old"})
    new = _human(tmp_path, Producer("good"), inputs={"page": "new"})
    assert old.hash == new.hash

    with pytest.raises(ValidationError, match="job="):
        zc.approve(store, "job", old.hash)
    zc.approve(store, "job", old.hash, job=old.job)

    assert _human(tmp_path, never, inputs={"page": "new"}).status == "waiting"
    assert _human(tmp_path, never, inputs={"page": "old"}).status == "passed"


def test_a_reason_that_cannot_be_printed_is_escaped(tmp_path: Path) -> None:
    result = _run(
        tmp_path, Producer("good"), checks=[lambda _d: ["bad \ud800"]], max_rounds=1
    )

    assert (result.status, result.reasons[0].message) == ("rejected", "bad \\ud800")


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
    assert _calls(tmp_path, "judge") == 1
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
    assert _calls(tmp_path, "judge") == 1


def test_a_judge_killed_before_it_returns_is_called_again(tmp_path: Path) -> None:
    assert _job(tmp_path, KILL_AT="in-judge").returncode == -signal.SIGKILL

    assert _job(tmp_path).stdout.startswith("passed")
    assert (_calls(tmp_path, "producer"), _calls(tmp_path, "judge")) == (1, 2)


def test_the_lock_of_a_killed_process_does_not_stay(tmp_path: Path) -> None:
    _job(tmp_path, KILL_AT="in-producer")

    assert "BUSY" not in _job(tmp_path).stdout
