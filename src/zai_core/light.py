"""Run a producer, check what it made, and keep only drafts that passed.

Experimental: may change in a minor release.

Every draft's exact bytes are written to the store before anything looks at
them. Checks, the judge and the save all use those stored bytes. A job is named
by its `key` and its inputs, so running the same script again resumes it.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck
from zai_core.state import StageEvaluationRequest, StageRuntime, ensure_state_schema

Status = Literal["passed", "rejected", "error", "waiting", "conflict"]

_MODULE = "zai-light"
_STAGE = "gate"
_CODE = re.compile(r"^[A-Z][A-Z0-9_]*$")
# How long to wait for another job that is writing to the same store.
_STORE_WAIT_S = 120.0


@dataclass(frozen=True)
class Reason:
    """Why a draft did not pass. `code` is stable UPPER_SNAKE_CASE."""

    code: str
    message: str
    path: str | None = None

    def __str__(self) -> str:
        where = f" ({self.path})" if self.path else ""
        return f"{self.code}: {self.message}{where}"


@dataclass(frozen=True)
class Draft:
    """What a check or a judge sees: the stored bytes and the job's inputs."""

    data: bytes
    inputs: Mapping[str, str | bytes]

    @property
    def text(self) -> str:
        """The draft as UTF-8 text. Raises `UnicodeDecodeError` if it is not."""
        return self.data.decode("utf-8")


@dataclass(frozen=True)
class Attempt:
    """What the producer gets for one round."""

    round: int
    feedback: str
    reasons: tuple[Reason, ...] = ()


Check = Callable[[Draft], Sequence["str | Reason"]]
Producer = Callable[[Attempt], "str | bytes"]


@dataclass(frozen=True)
class Result:
    """How a job stands. A rejection is a result, not an exception."""

    status: Status
    store: str
    reasons: tuple[Reason, ...] = ()
    hash: str | None = None
    data: bytes | None = None
    round: int = 0
    max_rounds: int | None = None
    saved: str | None = None

    @property
    def text(self) -> str | None:
        """The draft as text, or None without a draft or if it is not UTF-8."""
        if self.data is None:
            return None
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def __str__(self) -> str:
        of = f" of {self.max_rounds}" if self.max_rounds else ""
        digest = f" ({self.hash})" if self.hash else ""
        if self.status == "passed":
            when = f" in round {self.round}{of}" if of else ""
            where = f"saved {self.saved}" if self.saved else "not saved (no save_to)"
            return f"passed{when}, {where}{digest}"
        if self.status == "rejected":
            after = f" after {self.round}{of} rounds" if of else ""
            head = f"rejected{after}, nothing saved"
        elif self.status == "waiting":
            head = "waiting for a decision, nothing saved"
        else:
            head = f"{self.status}, nothing saved"
        lines = [head, *(f"  {reason}" for reason in self.reasons)]
        if self.hash:
            lines.append(f"last draft kept in {self.store}{digest}")
        return "\n".join(lines)


class _Unreadable(Exception):
    """A stored draft or decision cannot be trusted."""


class _Busy(Exception):
    """Another process is working on this key."""


def _sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _as_bytes(value: object, what: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        # A lone surrogate is kept, so that paid output is never lost here. The
        # text checks then refuse the bytes.
        return value.encode("utf-8", "surrogatepass")
    raise TypeError(f"{what} must be str or bytes, not {type(value).__name__}")


def _reasons(value: object) -> tuple[Reason, ...]:
    """What a check returned, refusing anything that is not a list of reasons."""
    if not isinstance(value, (list, tuple)):
        raise TypeError(
            f"a check must return a list of reasons, not {type(value).__name__}"
        )
    reasons = []
    for item in value:
        if isinstance(item, str):
            item = Reason("CHECK_FAILED", item)
        if not (
            isinstance(item, Reason)
            and isinstance(item.code, str)
            and _CODE.fullmatch(item.code)
            and isinstance(item.message, str)
            and item.message
            and (item.path is None or isinstance(item.path, str))
        ):
            raise TypeError(f"not a reason: {item!r}")
        reasons.append(item)
    return tuple(reasons)


def _reason_dict(reason: Reason) -> dict[str, str]:
    result = {"code": reason.code, "message": reason.message}
    if reason.path is not None:
        result["path"] = reason.path
    return result


@contextlib.contextmanager
def _key_lock(store: Path, key: str) -> Iterator[None]:
    """One process per key. The kernel drops the lock when its owner dies."""
    folder = Path(f"{os.path.realpath(store)}.locks")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
    # The file stays: removing it would let two processes lock two files.
    fd = os.open(folder / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise _Busy from None
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _connect(store: Path) -> Iterator[sqlite3.Connection]:
    store.parent.mkdir(parents=True, exist_ok=True)
    # Drafts may hold personal data, so a new store is private to its owner.
    with contextlib.suppress(FileExistsError):
        os.close(os.open(store, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    conn = sqlite3.connect(store, timeout=_STORE_WAIT_S)
    try:
        conn.row_factory = sqlite3.Row
        ensure_state_schema(conn)
        conn.execute("PRAGMA foreign_keys = ON")
        # A finished paid step must survive a power cut too.
        conn.execute("PRAGMA synchronous = FULL")
        yield conn
    finally:
        conn.close()


def _store_path(store: str | os.PathLike[str]) -> Path:
    if str(store) in ("", ":memory:") or str(store).startswith("file:"):
        raise ValidationError(
            "store-not-a-file", "store must be a file: resuming needs it on disk."
        )
    return Path(store)


@dataclass(frozen=True)
class _StoredDraft:
    round: int
    hash: str
    data: bytes


class _Job:
    """One key with one set of inputs, inside an open store."""

    def __init__(
        self,
        *,
        key: str,
        inputs: Mapping[str, str | bytes] | None,
        checks: Sequence[Check],
    ) -> None:
        if not isinstance(key, str) or not key:
            raise ValidationError("invalid-key", "key must be a non-empty string.")
        self.key = key
        self.inputs = dict(inputs or {})
        hashes = {}
        for name, value in self.inputs.items():
            if not isinstance(name, str) or not isinstance(value, (str, bytes)):
                raise ValidationError(
                    "invalid-inputs",
                    "inputs maps names to str or bytes: pass a file's content, "
                    "not its path.",
                )
            hashes[name] = _sha256(_as_bytes(value, name))
        self.input_hashes = hashes
        identity = json.dumps([key, hashes], sort_keys=True)
        self.run_id = f"light:{hashlib.sha256(identity.encode()).hexdigest()}"
        self.checks = list(checks)
        for check in self.checks:
            if not callable(check):
                raise ValidationError("invalid-check", f"{check!r} is not a function.")
        if not self.checks:
            raise ValidationError(
                "checks-required", "Without a check or a judge nothing is gated."
            )
        self.store = ""
        self.conn: sqlite3.Connection
        self.max_rounds: int | None = None

    # -- the store ----------------------------------------------------------

    def latest_draft(self) -> _StoredDraft | None:
        row = self.conn.execute(
            "SELECT round, content_hash, data FROM zai_drafts "
            "WHERE run_id = ? ORDER BY round DESC LIMIT 1",
            (self.run_id,),
        ).fetchone()
        if row is None:
            return None
        data = row["data"]
        if not isinstance(data, bytes) or _sha256(data) != row["content_hash"]:
            raise _Unreadable("the stored draft does not match its hash")
        return _StoredDraft(int(row["round"]), str(row["content_hash"]), data)

    def add_draft(self, data: bytes) -> _StoredDraft:
        number = self.conn.execute(
            "SELECT COALESCE(MAX(round), 0) + 1 FROM zai_drafts WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()[0]
        digest = _sha256(data)
        with self.conn:
            self.conn.execute(
                "INSERT INTO zai_drafts "
                "(run_id, key, round, content_hash, data, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (self.run_id, self.key, number, digest, data, _now()),
            )
        return _StoredDraft(int(number), digest, data)

    # -- one round ----------------------------------------------------------

    def result(
        self,
        status: Status,
        draft: _StoredDraft | None = None,
        reasons: Sequence[Reason] = (),
        saved: str | None = None,
    ) -> Result:
        return Result(
            status,
            self.store,
            tuple(reasons),
            draft.hash if draft else None,
            draft.data if draft else None,
            draft.round if draft else 0,
            self.max_rounds,
            saved,
        )

    def draft_view(self, data: bytes) -> Draft:
        return Draft(data, MappingProxyType(dict(self.inputs)))

    def run_checks(self, data: bytes) -> list[tuple[NamedCheck, bool]]:
        """Run every check now; return each outcome as a check the gate replays.

        The gate records what these functions did. The flag says whether one
        passed.
        """
        outcomes = []
        for number, check in enumerate(self.checks, 1):
            name = str(
                getattr(check, "name", None)
                or getattr(check, "__name__", None)
                or type(check).__name__
            )
            try:
                reasons = _reasons(check(self.draft_view(data)))
            except Exception as exc:
                outcomes.append((_replay(f"{number}-{name}", error=exc), False))
            else:
                replay = _replay(f"{number}-{name}", reasons=reasons)
                outcomes.append((replay, not reasons))
        return outcomes

    def evaluate(self, draft: _StoredDraft) -> Result:
        named = [check for check, _ in self.run_checks(draft.data)]
        return self.record(draft, named)

    def record(self, draft: _StoredDraft, named: Sequence[NamedCheck]) -> Result:
        """Write the verdict through `StageRuntime` and say what it means."""
        outcome = StageRuntime(self.conn).evaluate(
            StageEvaluationRequest(
                module=_MODULE,
                workflow=_MODULE,
                run_id=self.run_id,
                stage=_STAGE,
                item_key=self.key,
                artifact_path=Path(f"draft-{draft.round}"),
                artifact_bytes=draft.data,
                checks=named,
                semantic_inputs=self.input_hashes,
                # The checks just ran: an older verdict must not stand in.
                force=True,
            )
        )
        reasons = [
            Reason(item["code"], item["message"], item.get("path"))
            for check in outcome.report["checks"]
            for item in check["reasons"]
        ]
        status: Status = {"green": "passed", "red": "rejected"}.get(
            outcome.verdict, "error"
        )
        return self.result(status, draft, reasons)


def _replay(
    check_id: str,
    *,
    reasons: Sequence[Reason] = (),
    error: Exception | None = None,
    revision: str = "v1",
) -> NamedCheck:
    def replay(_raw: bytes, _ctx: dict[str, object]) -> object:
        if error is not None:
            raise error
        return [_reason_dict(reason) for reason in reasons]

    return NamedCheck(check_id, "deterministic", replay, revision=revision)


def _in_store(
    job: _Job, store: str | os.PathLike[str], work: Callable[[], Result]
) -> Result:
    path = _store_path(store)
    job.store = str(store)
    try:
        with _key_lock(path, job.key), _connect(path) as conn:
            job.conn = conn
            try:
                return work()
            except _Unreadable as exc:
                return job.result(
                    "error", reasons=[Reason("STORE_UNREADABLE", str(exc))]
                )
    except _Busy:
        busy = Reason("BUSY", f"another process is working on key {job.key!r}")
        return job.result("error", reasons=[busy])


def run(
    producer: Producer,
    *,
    key: str,
    store: str | os.PathLike[str],
    inputs: Mapping[str, str | bytes] | None = None,
    checks: Sequence[Check] = (),
    max_rounds: int = 3,
) -> Result:
    """Produce, check and repeat with the reasons until a draft passes.

    Running it again with the same `key` and `inputs` resumes the job: a stored
    draft is checked again before the producer is asked for another one.
    """
    if type(max_rounds) is not int or max_rounds < 1:
        raise ValidationError("invalid-max-rounds", "max_rounds must be at least 1.")
    job = _Job(key=key, inputs=inputs, checks=checks)
    job.max_rounds = max_rounds

    def work() -> Result:
        draft = job.latest_draft()
        reasons: tuple[Reason, ...] = ()
        while True:
            if draft is not None:
                result = job.evaluate(draft)
                if result.status != "rejected" or draft.round >= max_rounds:
                    return result
                reasons = result.reasons
            attempt = Attempt(
                (draft.round if draft else 0) + 1,
                "\n".join(map(str, reasons)),
                reasons,
            )
            try:
                data = _as_bytes(producer(attempt), "the producer's output")
            except Exception as exc:
                failed = Reason("PRODUCER_ERROR", f"{type(exc).__name__}: {exc}")
                return job.result("error", draft, [failed])
            draft = job.add_draft(data)

    return _in_store(job, store, work)


def check(
    data: str | bytes,
    *,
    key: str,
    store: str | os.PathLike[str],
    inputs: Mapping[str, str | bytes] | None = None,
    checks: Sequence[Check] = (),
) -> Result:
    """One round on a draft you already have, when something else owns the loop."""
    try:
        data = _as_bytes(data, "data")
    except TypeError as exc:
        raise ValidationError("invalid-data", str(exc)) from exc
    job = _Job(key=key, inputs=inputs, checks=checks)

    def work() -> Result:
        draft = job.latest_draft()
        if draft is None or draft.data != data:
            draft = job.add_draft(data)
        return job.evaluate(draft)

    return _in_store(job, store, work)


__all__ = ["Attempt", "Draft", "Reason", "Result", "check", "run"]
