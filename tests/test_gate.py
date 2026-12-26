from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

import schema_subset
from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck, _run_gate, judge_check, judge_named_check
from zai_core.judge import JudgeOutcome
from zai_core.rubric import load_rubric
from zai_core.state import ensure_state_schema
from zai_core.state._ledger import open_run


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_state_schema(conn)
    open_run(conn, run_id="run-1", module="test-module", workflow="test")
    return conn


def test_judge_check_rejects_provider_absent_from_adapter_registry(tmp_path) -> None:
    rubric = tmp_path / "unknown.md"
    rubric.write_text(
        "---\ncontractVersion: zai-rubric.v1\nid: unknown\n"
        "description: test\nprovider: claude-code\nmodel: test\neffort: low\n"
        "codes: [TEST]\nearnedBy: DECISIONS.md#2026-07-29\n---\ntest\n"
    )
    with pytest.raises(ValidationError, match="available engine adapter") as raised:
        judge_check(rubric)
    assert raised.value.code == "invalid-rubric-provider"


def _validate(report: dict[str, object]) -> None:
    schema = json.loads(
        (Path(__file__).parents[1] / "contracts" / "verdict.schema.json").read_text()
    )
    schema_subset.check(report, schema)


def test_green_report_validates_and_is_idempotent(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    calls = 0

    def passing(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        nonlocal calls
        calls += 1
        return []

    kwargs = {
        "module": "test-module",
        "stage": "curate",
        "run_id": "run-1",
        "attempt": 1,
        "artifact_path": artifact,
        "checks": [NamedCheck("schema", "deterministic", passing, cacheable=True)],
    }
    verdict, report = _run_gate(conn, **kwargs)
    second_verdict, second = _run_gate(conn, **kwargs)
    assert verdict == second_verdict == "green"
    assert report["artifactHash"] == second["artifactHash"]
    assert second["runId"] == "run-1"
    assert calls == 1
    _validate(report)


def test_all_checks_run_and_reasons_accumulate(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    order: list[str] = []

    def fail_one(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        order.append("one")
        return [
            {
                "code": "FIRST_FAILURE",
                "message": "Fix the first field.",
                "path": "/a",
            }
        ]

    def fail_two(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        order.append("two")
        return [{"code": "SECOND_FAILURE", "message": "Fix the second field."}]

    verdict, report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[
            NamedCheck("first", "deterministic", fail_one),
            NamedCheck("second", "deterministic", fail_two),
        ],
    )
    assert verdict == "red"
    assert order == ["one", "two"]
    assert [item["status"] for item in report["checks"]] == ["fail", "fail"]
    _validate(report)


def test_exception_is_error_and_force_recomputes(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")

    def broken(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        raise RuntimeError("boom")

    kwargs = {
        "module": "test-module",
        "stage": "curate",
        "run_id": "run-1",
        "attempt": 1,
        "artifact_path": artifact,
        "checks": [NamedCheck("broken", "deterministic", broken)],
    }
    verdict, report = _run_gate(conn, **kwargs)
    assert verdict == "error"
    assert report["checks"][0]["status"] == "error"
    _run_gate(conn, **kwargs, force=True)
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 2
    _validate(report)


def test_added_failing_check_invalidates_cached_green(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    initial = [
        NamedCheck("initial", "deterministic", lambda _raw, _ctx: [], cacheable=True)
    ]
    assert (
        _run_gate(
            conn,
            module="test-module",
            stage="curate",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=initial,
        )[0]
        == "green"
    )
    called = False

    def newly_earned(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        nonlocal called
        called = True
        return [{"code": "NEW_RULE", "message": "A newly earned check failed."}]

    verdict, _report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=2,
        artifact_path=artifact,
        checks=[
            *initial,
            NamedCheck("new", "deterministic", newly_earned, cacheable=True),
        ],
    )
    assert verdict == "red"
    assert called is True


def test_cross_run_does_not_reuse_another_stage_instance(tmp_path) -> None:
    conn = _conn()
    open_run(conn, run_id="run-2", module="test-module", workflow="test")
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    calls = 0

    def passing(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        nonlocal calls
        calls += 1
        return []

    checks = [NamedCheck("schema", "deterministic", passing, cacheable=True)]
    assert (
        _run_gate(
            conn,
            module="test-module",
            stage="curate",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=checks,
        )[0]
        == "green"
    )
    verdict, report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-2",
        attempt=1,
        artifact_path=artifact,
        checks=checks,
    )
    receipt = conn.execute(
        "SELECT reused_from_verdict_id FROM zai_verdicts WHERE run_id = 'run-2'"
    ).fetchone()
    assert verdict == "green"
    assert report["runId"] == "run-2"
    assert calls == 2
    assert receipt["reused_from_verdict_id"] is None


def test_red_verdict_is_reused_and_error_is_retried(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    calls = 0

    def unstable(_raw, _ctx):
        nonlocal calls
        calls += 1
        return [{"code": "RED", "message": "First decision"}] if calls == 1 else []

    arguments = dict(
        module="test-module",
        stage="curate",
        run_id="run-1",
        artifact_path=artifact,
        checks=[NamedCheck("check", "deterministic", unstable)],
    )
    first, _ = _run_gate(conn, attempt=1, **arguments)
    second, report = _run_gate(conn, attempt=2, **arguments)
    rows = conn.execute(
        "SELECT id, reused_from_verdict_id FROM zai_verdicts ORDER BY id"
    ).fetchall()
    assert first == second == "red"
    assert calls == 1
    assert rows[1]["reused_from_verdict_id"] == rows[0]["id"]
    assert report["checks"][0]["reasons"][0]["code"] == "RED"
    _validate(report)

    def broken(_raw, _ctx):
        nonlocal calls
        calls += 1
        raise RuntimeError("temporary")

    error_args = {**arguments, "checks": [NamedCheck("error", "deterministic", broken)]}
    assert _run_gate(conn, attempt=3, **error_args)[0] == "error"
    assert _run_gate(conn, attempt=4, **error_args)[0] == "error"
    assert calls == 3


def test_changed_semantic_input_or_definition_does_not_reuse(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    calls = 0

    def check(_raw, _ctx):
        nonlocal calls
        calls += 1
        return []

    common = dict(
        module="test-module", stage="curate", run_id="run-1", artifact_path=artifact
    )
    base = [NamedCheck("check", "deterministic", check)]
    revised = [NamedCheck("check", "deterministic", check, revision="v2")]
    _run_gate(conn, attempt=1, checks=base, semantic_inputs={"source": "a"}, **common)
    _run_gate(conn, attempt=2, checks=base, semantic_inputs={"source": "b"}, **common)
    _run_gate(
        conn, attempt=3, checks=revised, semantic_inputs={"source": "b"}, **common
    )
    assert calls == 3


def test_llm_runs_after_green_and_carries_judge_meta(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    meta = {
        "provider": "fake",
        "model": "small",
        "effort": "medium",
        "rubricId": "judge",
        "rubricHash": "sha256:" + "0" * 64,
        "retried": False,
        "inputManifest": {
            "rubric": "sha256:" + "0" * 64,
            "artifact": "sha256:" + "1" * 64,
            "sources": [],
        },
        "inputManifestHash": "sha256:" + "2" * 64,
        "inputBytes": 100,
        "rawOutputPath": "fake.json",
        "durationMs": 1,
        "returncode": 0,
        "engineMeta": {},
    }
    verdict, report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[
            NamedCheck("schema", "deterministic", lambda _raw, _ctx: []),
            NamedCheck(
                "judge",
                "llm",
                lambda _raw, _ctx: JudgeOutcome("pass", (), meta),
            ),
        ],
    )
    assert verdict == "green"
    assert report["checks"][1]["judge"] == meta
    _validate(report)


def test_prepared_llm_checks_run_concurrently_in_order(tmp_path) -> None:
    import threading

    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    gate_thread = threading.get_ident()
    both_running = threading.Barrier(2, timeout=5)
    prepared_on = []

    def judge(name):
        def prepare(_ctx):
            # Consumers read their store here; it must stay on the gate thread.
            prepared_on.append(threading.get_ident())

            def call():
                both_running.wait()
                return JudgeOutcome("fail", ({"code": "BAD", "message": name},), {})

            return call

        def fn(raw, ctx):
            return prepare(ctx)()

        fn.prepare = prepare
        return NamedCheck(name, "llm", fn)

    verdict, report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[judge("first"), judge("second")],
    )
    assert verdict == "red"
    assert [check["id"] for check in report["checks"]] == ["first", "second"]
    assert prepared_on == [gate_thread, gate_thread]


def test_llm_is_skipped_after_deterministic_failure(tmp_path) -> None:
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")
    called = False

    def judge(_raw, _ctx):
        nonlocal called
        called = True

    verdict, report = _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[
            NamedCheck(
                "schema",
                "deterministic",
                lambda _raw, _ctx: [{"code": "BAD", "message": "bad"}],
            ),
            NamedCheck("judge", "llm", judge),
        ],
    )
    assert verdict == "red"
    assert report["checks"][1]["status"] == "skipped"
    assert called is False
    _validate(report)


@pytest.mark.parametrize("status", ["PASS", "skipped", "", None])
def test_an_unknown_judge_status_is_an_error_never_green(tmp_path, status) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}")

    verdict, report = _run_gate(
        _conn(),
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[
            NamedCheck("judge", "llm", lambda _raw, _ctx: JudgeOutcome(status, (), {}))
        ],
    )

    assert verdict == "error"
    assert report["checks"][0]["status"] == "error"
    assert "Unknown judge status" in report["checks"][0]["reasons"][0]["message"]


def _write_rubric(path: Path, body: str, model: str = "model-a") -> Path:
    path.write_text(
        "---\ncontractVersion: zai-rubric.v1\nid: honesty\ndescription: test\n"
        f"provider: claude\nmodel: {model}\neffort: low\ncodes: [FALSE_CLAIM]\n"
        f"earnedBy: DECISIONS.md#2026-07-29\n---\n{body}\n"
    )
    return path


def _by_hand(rubric: Path) -> NamedCheck:
    return NamedCheck("honesty", "llm", judge_check(rubric))


def _by_loaded_rubric(rubric: Path) -> NamedCheck:
    return NamedCheck("honesty", "llm", judge_check(load_rubric(rubric)))


def _by_name(rubric: Path) -> NamedCheck:
    return judge_named_check(rubric, fixture_ref="tests/test_gate.py")


@pytest.mark.parametrize("build", [_by_hand, _by_loaded_rubric, _by_name])
def test_stored_verdict_is_reused_until_the_rubric_or_model_changes(
    tmp_path, monkeypatch, build
) -> None:
    rubric = _write_rubric(tmp_path / "honesty.md", "Judge.")
    calls: list[str] = []

    def fake_run_judge(loaded, *_args, **_kwargs) -> JudgeOutcome:
        calls.append(loaded.model)
        return JudgeOutcome("pass", (), {})

    monkeypatch.setattr("zai_core.judge._run_judge", fake_run_judge)
    conn = _conn()
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")

    def run() -> None:
        _run_gate(
            conn,
            module="test-module",
            stage="curate",
            run_id="run-1",
            attempt=1,
            artifact_path=artifact,
            checks=[build(rubric)],
        )

    run()
    run()
    assert calls == ["model-a"]
    _write_rubric(rubric, "Judge strictly.")
    run()
    assert calls == ["model-a", "model-a"]
    _write_rubric(rubric, "Judge strictly.", model="model-b")
    run()
    assert calls == ["model-a", "model-a", "model-b"]
    run()
    assert len(calls) == 3


def test_a_swapped_judge_function_brings_its_own_identity(tmp_path) -> None:
    first = _by_name(_write_rubric(tmp_path / "honesty.md", "Judge."))
    other = load_rubric(tmp_path / "honesty.md")
    swapped = replace(first, fn=judge_check(replace(other, model="model-b")))
    assert (swapped.model, swapped.rubric_hash) == ("model-b", first.rubric_hash)


def _gate(tmp_path, conn, checks, **kwargs) -> tuple[str, dict[str, object]]:
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    return _run_gate(
        conn,
        module="test-module",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=checks,
        **kwargs,
    )


def test_force_bypasses_a_stored_verdict(tmp_path) -> None:
    calls: list[int] = []
    check = NamedCheck("c", "deterministic", lambda _r, _c: calls.append(1) or [])
    conn = _conn()
    _gate(tmp_path, conn, [check])
    _gate(tmp_path, conn, [check])
    assert len(calls) == 1
    _gate(tmp_path, conn, [check], force=True)
    assert len(calls) == 2


def test_a_partial_scope_run_neither_reuses_nor_stores(tmp_path) -> None:
    calls: list[int] = []
    check = NamedCheck("c", "deterministic", lambda _r, _c: calls.append(1) or [])
    conn = _conn()
    _gate(tmp_path, conn, [check])
    _gate(tmp_path, conn, [check], kinds={"deterministic"})
    assert len(calls) == 2
    assert conn.execute("SELECT COUNT(*) FROM zai_verdicts").fetchone()[0] == 1


@pytest.mark.parametrize(
    ("returned", "refusal"),
    [
        ({"code": "X"}, "must return a list"),
        (["X"], "must be an object"),
        ([{"code": "X", "message": "m", "extra": 1}], "Reason keys must be"),
        ([{"code": "lower", "message": "m"}], "UPPER_SNAKE_CASE"),
        ([{"message": "m"}], "UPPER_SNAKE_CASE"),
        ([{"code": "X", "message": ""}], "message cannot be empty"),
        ([{"code": "X"}], "message cannot be empty"),
        ([{"code": "X", "message": "m", "path": 1}], "path must be a string"),
    ],
)
def test_a_malformed_reason_is_an_error_not_a_verdict(
    tmp_path, returned, refusal
) -> None:
    check = NamedCheck("c", "deterministic", lambda _r, _c: returned)
    verdict, report = _gate(tmp_path, _conn(), [check])
    assert verdict == "error"
    [outcome] = report["checks"]
    assert outcome["reasons"][0]["code"] == "CHECK_EXECUTION_ERROR"
    assert refusal in outcome["reasons"][0]["message"]


@pytest.mark.parametrize(
    ("returned", "refusal"),
    [
        ([], "must return a JudgeOutcome"),
        (None, "must return a JudgeOutcome"),
        (JudgeOutcome("skipped", (), {}), "Unknown judge status"),
    ],
)
def test_a_judge_that_returns_no_verdict_is_an_error(
    tmp_path, returned, refusal
) -> None:
    check = NamedCheck("j", "llm", lambda _r, _c: returned)
    verdict, report = _gate(tmp_path, _conn(), [check])
    assert verdict == "error"
    assert refusal in report["checks"][0]["reasons"][0]["message"]


@pytest.mark.parametrize("failure", ["fail", "error"])
def test_a_deterministic_failure_skips_the_judge(tmp_path, failure) -> None:
    def check(_raw: bytes, _ctx: dict[str, object]) -> list[dict[str, str]]:
        if failure == "error":
            raise RuntimeError("boom")
        return [{"code": "BAD", "message": "bad"}]

    calls: list[int] = []
    judge = NamedCheck("j", "llm", lambda _r, _c: calls.append(1))
    _verdict, report = _gate(
        tmp_path, _conn(), [NamedCheck("d", "deterministic", check), judge]
    )
    assert calls == []
    assert [item["status"] for item in report["checks"]] == [failure, "skipped"]


def test_an_error_verdict_is_judged_again(tmp_path) -> None:
    calls: list[int] = []

    def broken(_raw: bytes, _ctx: dict[str, object]) -> object:
        calls.append(1)
        return JudgeOutcome("error", ({"code": "X", "message": "m"},), {})

    conn = _conn()
    _gate(tmp_path, conn, [NamedCheck("j", "llm", broken)])
    _gate(tmp_path, conn, [NamedCheck("j", "llm", broken)])
    assert len(calls) == 2
