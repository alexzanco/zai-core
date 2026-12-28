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

from zai_core.errors import (
    GateRefusedError,
    IoError,
    ValidationError,
    ZaiCoreError,
)
from zai_core.gate import NamedCheck
from zai_core.state import (
    RestrictedWriter,
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    ensure_state_schema,
)
from zai_core.targets import Conflict, FileTarget, Target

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


@dataclass(frozen=True)
class Verdict:
    """A judge's decision. `ok` takes no reasons; a rejection says why."""

    ok: bool
    reasons: Sequence[str | Reason] = ()


Check = Callable[[Draft], Sequence["str | Reason"]]
Producer = Callable[[Attempt], "str | bytes"]
# Also needs an `identity: str` attribute. None means: not decided yet.
Judge = Callable[[Draft], "Verdict | None"]

_HUMAN = "human"


class _Human:
    """`judge=zc.human`: the job waits until `approve` or `reject`."""

    identity = _HUMAN

    def __call__(self, draft: Draft) -> None:
        return None


human = _Human()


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
    job: str | None = None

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
        if any(reason.code == "SAVE_FAILED" for reason in self.reasons):
            # A save can have happened before its record failed.
            head = "error, not recorded as saved (run again to finish)"
        elif self.status == "rejected":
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


def _printable[T: (str, str | None)](text: T) -> T:
    return text and text.encode("utf-8", "backslashreplace").decode("utf-8")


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
        # A lone surrogate from a draft cannot be stored or printed.
        reasons.append(
            Reason(item.code, _printable(item.message), _printable(item.path))
        )
    return tuple(reasons)


def _judge_reasons(value: object, code: str) -> tuple[Reason, ...]:
    if isinstance(value, (list, tuple)):
        value = [
            Reason(code, item) if isinstance(item, str) else item for item in value
        ]
    return _reasons(value)


def _store_decision(
    conn: sqlite3.Connection,
    run_id: str,
    digest: str,
    judge: str,
    reasons: Sequence[Reason],
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO zai_decisions "
            "(run_id, content_hash, judge, status, reasons_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                run_id,
                digest,
                judge,
                "fail" if reasons else "pass",
                json.dumps([_reason_dict(reason) for reason in reasons]),
                _now(),
            ),
        )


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
        save_to: str | os.PathLike[str] | Target | None,
        judge: Judge | None,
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
        for check in self.checks:
            for name in getattr(check, "inputs_needed", ()):
                if name not in self.inputs:
                    raise ValidationError(
                        "unknown-input", f"A check reads input {name!r}: pass it."
                    )
        if judge is not None:
            identity = getattr(judge, "identity", None)
            if not callable(judge) or not isinstance(identity, str) or not identity:
                raise ValidationError(
                    "invalid-judge",
                    "A judge is a function with a non-empty `identity` string; a "
                    "new identity means drafts are judged again.",
                )
            for name in getattr(judge, "inputs_needed", ()):
                if name not in self.inputs:
                    raise ValidationError(
                        "unknown-input", f"The judge reads input {name!r}: pass it."
                    )
        self.judge = judge
        if not self.checks and judge is None:
            raise ValidationError(
                "checks-required", "Without a check or a judge nothing is gated."
            )
        if save_to is None or isinstance(save_to, Target):
            self.target = save_to
        else:
            self.target = FileTarget(save_to)
        # The destination's state and folder when this job first saw it.
        self.before = self.parent = ""
        self.store = ""
        self.conn: sqlite3.Connection
        self.max_rounds: int | None = None

    # -- the store ----------------------------------------------------------

    def latest_draft(self) -> _StoredDraft | None:
        return self._draft("", ())

    def _draft(self, where: str, values: tuple[str, ...]) -> _StoredDraft | None:
        row = self.conn.execute(
            "SELECT round, content_hash, data FROM zai_drafts "
            f"WHERE run_id = ? {where} ORDER BY round DESC LIMIT 1",
            (self.run_id, *values),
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

    def saved_job(self, data: bytes | None) -> Result | None:
        """How a job that already saved stands: it is never written again."""
        row = self.conn.execute(
            "SELECT target, saved_hash FROM zai_saves "
            "WHERE run_id = ? AND saved_hash IS NOT NULL",
            (self.run_id,),
        ).fetchone()
        if row is None:
            return None
        draft = self._draft("AND content_hash = ?", (row["saved_hash"],))
        if draft is None:
            raise _Unreadable("the saved draft is missing")
        where = str(row["target"]).partition(":")[2]
        if self.target and self.target.identity != row["target"]:
            other = f"this job already saved to {where}; use a new key"
            return self.result("error", reasons=[Reason("ALREADY_SAVED", other)])
        if data is not None and data != draft.data:
            other = "this job already saved other bytes; use a new key"
            return self.result("error", reasons=[Reason("ALREADY_SAVED", other)])
        if self.target:
            where = self.target.shown
            problem = self.target.lost(draft.hash)
            if problem:
                reason = Reason("DESTINATION_CHANGED", problem)
                return self.result("conflict", draft, [reason])
        return self.result("passed", draft, saved=where)

    def prepare_target(self) -> None:
        """Record the destination's state before anything is paid for."""
        if self.target is None:
            return
        state = self.target.prepare(Path(self.store))
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO zai_saves "
                "(run_id, target, before_state, parent) VALUES (?, ?, ?, ?)",
                (self.run_id, self.target.identity, *state),
            )
        row = self.conn.execute(
            "SELECT before_state, parent FROM zai_saves "
            "WHERE run_id = ? AND target = ?",
            (self.run_id, self.target.identity),
        ).fetchone()
        self.before, self.parent = str(row["before_state"]), str(row["parent"])

    def conflict(self, draft: _StoredDraft | None) -> Result | None:
        """A conflict already visible, so that nothing more is paid for."""
        if self.target is None:
            return None
        digest = draft.hash if draft else None
        problem = self.target.changed(self.before, self.parent, digest)
        if problem is None:
            return None
        reason = Reason("DESTINATION_CHANGED", problem)
        return self.result("conflict", draft, [reason])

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
            self.run_id,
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
        outcomes = self.run_checks(draft.data)
        named = [check for check, _ in outcomes]
        # The judge only sees drafts that every check passed.
        if all(passed for _, passed in outcomes):
            veto = self.decision(draft, _HUMAN)
            identity = self.judge.identity if self.judge else _HUMAN
            if veto:
                # A person's "no" holds, whatever judge the script uses now.
                named.append(_replay("judge", reasons=veto, revision=identity))
            elif self.judge is not None:
                reasons = self.decision(draft, identity)
                if reasons is None:
                    # A person's "yes" answers a judge that left it open. It does
                    # not overrule a judge that said no.
                    reasons = veto
                if reasons is None:
                    blocked = self.conflict(draft)
                    if blocked:
                        return blocked
                    try:
                        reasons = self.ask_judge(draft)
                    except Exception as exc:
                        named.append(_replay("judge", error=exc, revision=identity))
                        return self.record(draft, named)
                    if reasons is None:
                        return self.result("waiting", draft)
                named.append(_replay("judge", reasons=reasons, revision=identity))
        return self.record(draft, named)

    def decision(self, draft: _StoredDraft, judge: str) -> tuple[Reason, ...] | None:
        """The stored decision: its reasons (none for a pass), or None."""
        row = self.conn.execute(
            "SELECT status, reasons_json FROM zai_decisions "
            "WHERE run_id = ? AND content_hash = ? AND judge = ? "
            "ORDER BY id DESC LIMIT 1",
            (self.run_id, draft.hash, judge),
        ).fetchone()
        if row is None:
            return None
        try:
            reasons = _reasons(
                [Reason(**item) for item in json.loads(row["reasons_json"])]
            )
        except (TypeError, ValueError):
            raise _Unreadable("a stored decision cannot be read") from None
        expected = {"pass": False, "fail": True}.get(row["status"])
        if expected is None or expected != bool(reasons):
            raise _Unreadable("a stored decision cannot be read")
        return reasons

    def ask_judge(self, draft: _StoredDraft) -> tuple[Reason, ...] | None:
        """Call the judge and store what it says before anything else happens."""
        assert self.judge is not None
        verdict = self.judge(self.draft_view(draft.data))
        if verdict is None:
            return None
        if not isinstance(verdict, Verdict) or type(verdict.ok) is not bool:
            raise TypeError(f"a judge must return a Verdict or None, not {verdict!r}")
        reasons = _judge_reasons(verdict.reasons, "JUDGE_REJECTED")
        if verdict.ok and reasons:
            raise TypeError("a judge said ok and gave reasons against the draft")
        if not verdict.ok and not reasons:
            reasons = (Reason("JUDGE_REJECTED", "the judge rejected the draft"),)
        _store_decision(
            self.conn, self.run_id, draft.hash, self.judge.identity, reasons
        )
        return reasons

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
        if status == "passed" and self.target is not None:
            return self.save(draft, named)
        return self.result(status, draft, reasons)

    # -- saving -------------------------------------------------------------

    def save(self, draft: _StoredDraft, named: Sequence[NamedCheck]) -> Result:
        """Write the judged bytes inside `StageRuntime`'s guarded commit."""
        target = self.target
        assert target is not None
        wrote = False

        def write(writer: RestrictedWriter, data: bytes) -> None:
            nonlocal wrote
            self.require_readable_verdict(writer, draft.hash)
            target.write(writer, data, draft.hash, self.before, self.parent)
            writer.execute(
                "UPDATE zai_saves SET saved_hash = ?, saved_at = ? "
                "WHERE run_id = ? AND target = ?",
                (draft.hash, _now(), self.run_id, target.identity),
            )
            wrote = True

        def failed(status: Status, code: str, message: str) -> Result:
            return self.result(status, draft, [Reason(code, message)])

        try:
            StageRuntime(self.conn).commit(
                StageCommitRequest(
                    module=_MODULE,
                    run_id=self.run_id,
                    stage=_STAGE,
                    item_key=self.key,
                    artifact_path=Path(f"draft-{draft.round}"),
                    artifact_bytes=draft.data,
                    checks=named,
                    semantic_inputs=self.input_hashes,
                    domain_write=write,
                )
            )
        except Conflict as exc:
            return failed("conflict", "DESTINATION_CHANGED", str(exc))
        except GateRefusedError as exc:
            row = self.newest_verdict(self.conn)
            red = row is not None and row["verdict"] == "red"
            return failed("rejected" if red else "error", "SAVE_REFUSED", exc.message)
        except _Unreadable:
            raise
        except ZaiCoreError as exc:
            return failed("error", "SAVE_FAILED", f"{exc.code}: {exc.message}")
        except Exception as exc:
            return failed("error", "SAVE_FAILED", f"{type(exc).__name__}: {exc}")
        if not wrote:
            return failed("error", "STORE_UNREADABLE", "a commit without its record")
        return self.result("passed", draft, saved=target.shown)

    def newest_verdict(
        self, conn: sqlite3.Connection | RestrictedWriter
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT v.verdict, v.report_json FROM zai_verdicts v "
            "JOIN zai_stage_instances i ON i.id = v.stage_instance_id "
            "WHERE i.run_id = ? AND i.stage = ? AND i.item_key = ? "
            "ORDER BY v.id DESC LIMIT 1",
            (self.run_id, _STAGE, self.key),
        ).fetchone()

    def require_readable_verdict(self, writer: RestrictedWriter, digest: str) -> None:
        """The guard reads the verdict column; the report must agree with it."""
        row = self.newest_verdict(writer)
        try:
            report = json.loads(row["report_json"])
            agrees = report["verdict"] == "green" and report["artifactHash"] == digest
        except (TypeError, ValueError, KeyError):
            agrees = False
        if not agrees:
            raise _Unreadable("the stored verdict report does not match the draft")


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
            except IoError as exc:
                reason = Reason("TARGET_REFUSED", f"{exc.code}: {exc.message}")
                return job.result("error", reasons=[reason])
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
    judge: Judge | None = None,
    save_to: str | os.PathLike[str] | Target | None = None,
    max_rounds: int = 3,
) -> Result:
    """Produce, check and repeat with the reasons until a draft passes.

    Running it again with the same `key` and `inputs` resumes the job: a stored
    draft is checked again before the producer is asked for another one.
    """
    if type(max_rounds) is not int or max_rounds < 1:
        raise ValidationError("invalid-max-rounds", "max_rounds must be at least 1.")
    job = _Job(key=key, inputs=inputs, checks=checks, judge=judge, save_to=save_to)
    job.max_rounds = max_rounds

    def work() -> Result:
        saved = job.saved_job(None)
        if saved:
            return saved
        job.prepare_target()
        draft = job.latest_draft()
        reasons: tuple[Reason, ...] = ()
        while True:
            if draft is not None:
                result = job.evaluate(draft)
                if result.status != "rejected" or draft.round >= max_rounds:
                    return result
                reasons = result.reasons
            blocked = job.conflict(draft)
            if blocked:
                return blocked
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
    judge: Judge | None = None,
    save_to: str | os.PathLike[str] | Target | None = None,
) -> Result:
    """One round on a draft you already have, when something else owns the loop."""
    try:
        data = _as_bytes(data, "data")
    except TypeError as exc:
        raise ValidationError("invalid-data", str(exc)) from exc
    job = _Job(key=key, inputs=inputs, checks=checks, judge=judge, save_to=save_to)

    def work() -> Result:
        saved = job.saved_job(data)
        if saved:
            return saved
        job.prepare_target()
        draft = job.latest_draft()
        if draft is None or draft.data != data:
            draft = job.add_draft(data)
        return job.evaluate(draft)

    return _in_store(job, store, work)


def approve(
    store: str | os.PathLike[str],
    key: str,
    hash: str,  # noqa: A002
    *,
    job: str | None = None,
) -> None:
    """Pass the waiting draft with this hash. The next `run` saves it.

    The hash is what the person saw (`result.hash`). The same draft can wait
    under one key for two different inputs: then give `job` (`result.job`). The
    library does not check who calls this.
    """
    _decide(store, key, hash, (), job)


def reject(
    store: str | os.PathLike[str],
    key: str,
    hash: str,  # noqa: A002
    reasons: Sequence[str | Reason] = (),
    *,
    job: str | None = None,
) -> None:
    """Reject the draft with this hash. The next `run` asks for another one."""
    try:
        given = _judge_reasons(reasons, "REJECTED_BY_PERSON")
    except TypeError as exc:
        raise ValidationError("invalid-reasons", str(exc)) from exc
    default = (Reason("REJECTED_BY_PERSON", "a person rejected the draft"),)
    _decide(store, key, hash, given or default, job)


def _decide(
    store: str | os.PathLike[str],
    key: str,
    digest: str,
    reasons: Sequence[Reason],
    job: str | None,
) -> None:
    path = _store_path(store)
    if not path.is_file():
        raise ValidationError("unknown-store", f"There is no store at {path}.")
    try:
        with _key_lock(path, key), _connect(path) as conn:
            # The jobs under this key whose latest draft this is.
            jobs = {
                row["run_id"]: bool(row["saved"])
                for row in conn.execute(
                    "SELECT run_id, EXISTS (SELECT 1 FROM zai_saves AS s WHERE "
                    "s.run_id = d.run_id AND s.saved_hash IS NOT NULL) AS saved "
                    "FROM zai_drafts AS d WHERE key = ? AND content_hash = ? "
                    "AND round = (SELECT MAX(round) FROM zai_drafts "
                    "WHERE run_id = d.run_id)",
                    (key, digest),
                )
                if job in (None, row["run_id"])
            }
            if not jobs:
                raise ValidationError(
                    "unknown-draft",
                    f"No job under key {key!r} has {digest} as its latest draft.",
                )
            unsaved = [run_id for run_id, saved in jobs.items() if not saved]
            if not unsaved:
                raise ValidationError("already-saved", "This job has already saved.")
            if len(unsaved) > 1:
                raise ValidationError(
                    "ambiguous-draft",
                    f"{len(unsaved)} jobs under key {key!r}, with different inputs, "
                    "have this draft. Give job=, the `job` of the result you mean.",
                )
            _store_decision(conn, unsaved[0], digest, _HUMAN, reasons)
    except _Busy:
        raise IoError("busy", f"Another process is working on key {key!r}.") from None


__all__ = [
    "Attempt",
    "Draft",
    "Reason",
    "Result",
    "Verdict",
    "approve",
    "check",
    "human",
    "reject",
    "run",
]
