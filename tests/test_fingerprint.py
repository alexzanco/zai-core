from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from zai_core.gate import NamedCheck, _run_gate, judge_named_check
from zai_core.judge import _judge_output_schema, _prompt_text
from zai_core.rubric import Rubric
from zai_core.state import ensure_state_schema
from zai_core.state._ledger import open_run
from zai_core.state.fingerprint import (
    _JUDGE_RUNTIME_REVISION,
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)


def test_gate_definition_changes_for_check_revision_and_order() -> None:
    checks = [NamedCheck("one", "deterministic", lambda _raw, _ctx: [])]
    initial = gate_definition_fingerprint(module="test", stage="curate", checks=checks)
    revised = gate_definition_fingerprint(
        module="test",
        stage="curate",
        checks=[
            NamedCheck(
                "one",
                "deterministic",
                lambda _raw, _ctx: [],
                revision="v2",
            )
        ],
    )
    reordered = gate_definition_fingerprint(
        module="test",
        stage="curate",
        checks=[
            NamedCheck("two", "deterministic", lambda _raw, _ctx: []),
            checks[0],
        ],
    )
    assert initial != revised != reordered


def test_gate_definition_changes_for_governance_metadata() -> None:
    base = NamedCheck(
        "one",
        "deterministic",
        lambda _raw, _ctx: [],
        revision="v1",
        tier="schema",
        earned_by="DECISIONS.md#2026-07-19-miss",
        fixture_ref="tests/test_fingerprint.py",
    )
    initial = gate_definition_fingerprint(module="test", stage="curate", checks=[base])
    changed = NamedCheck(
        base.id,
        base.kind,
        base.fn,
        revision=base.revision,
        tier="integrity",
        earned_by=base.earned_by,
        fixture_ref=base.fixture_ref,
    )
    assert initial != gate_definition_fingerprint(
        module="test", stage="curate", checks=[changed]
    )


def test_judge_named_check_tracks_rubric_body_in_its_fingerprint(tmp_path) -> None:
    path = tmp_path / "honesty.md"
    frontmatter = """---
contractVersion: zai-rubric.v1
id: honesty
description: Test rubric.
provider: antigravity
model: haiku
effort: medium
codes: [FALSE_CLAIM]
earnedBy: DECISIONS.md#2026-07-19-test-miss
---
"""
    path.write_text(frontmatter + "First body.\n")
    first = judge_named_check(path, fixture_ref="tests/test_fingerprint.py")
    path.write_text(frontmatter + "Second body.\n")
    second = judge_named_check(path, fixture_ref="tests/test_fingerprint.py")

    assert first.tier == "judgment"
    assert first.earned_by == "DECISIONS.md#2026-07-19-test-miss"
    assert first.fixture_ref == "tests/test_fingerprint.py"
    first_fingerprint = gate_definition_fingerprint(
        module="test", stage="curate", checks=[first]
    )
    second_fingerprint = gate_definition_fingerprint(
        module="test", stage="curate", checks=[second]
    )
    assert first_fingerprint != second_fingerprint


def test_semantic_inputs_are_sorted_and_change_identity() -> None:
    first = semantic_input_fingerprint(
        {"taxonomy": "sha256:" + "a" * 64, "source": "sha256:" + "b" * 64}
    )
    reordered = semantic_input_fingerprint(
        {"source": "sha256:" + "b" * 64, "taxonomy": "sha256:" + "a" * 64}
    )
    changed = semantic_input_fingerprint(
        {"taxonomy": "sha256:" + "c" * 64, "source": "sha256:" + "b" * 64}
    )
    assert first == reordered
    assert first != changed


def test_full_gate_reuses_exact_identity(tmp_path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_state_schema(conn)
    open_run(conn, run_id="run-1", module="test", workflow="test")
    artifact = tmp_path / "artifact.json"
    artifact.write_bytes(b"{}")
    calls = 0

    def check(_raw, _ctx):
        nonlocal calls
        calls += 1
        return []

    kwargs = dict(
        module="test",
        stage="curate",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[NamedCheck("check", "deterministic", check)],
    )
    _run_gate(conn, **kwargs)
    _run_gate(conn, **kwargs)
    assert calls == 1


def test_only_llm_checks_carry_the_judge_runtime_revision(monkeypatch) -> None:
    def fingerprint(kind: str) -> str:
        return gate_definition_fingerprint(
            module="m", stage="s", checks=[{"id": "c", "kind": kind}]
        )

    before = fingerprint("llm"), fingerprint("deterministic")
    assert (fingerprint("llm"), fingerprint("deterministic")) == before
    monkeypatch.setattr(
        "zai_core.state.fingerprint._JUDGE_RUNTIME_REVISION", "judge.next"
    )
    assert fingerprint("llm") != before[0]
    assert fingerprint("deterministic") == before[1]


def test_deterministic_fingerprint_did_not_change() -> None:
    """A gate without a judge must keep its stored verdicts across the upgrade."""
    assert gate_definition_fingerprint(
        module="m", stage="s", checks=[{"id": "c", "kind": "deterministic"}]
    ) == ("sha256:29d0a185765dba2fef9e826d1c06722c34eb2ae7d796065cda84e97ea5492318")


def test_judge_prompt_changes_need_a_runtime_revision_bump() -> None:
    """Edited the prompt or output schema? Bump the revision, then both values."""
    rubric = Rubric(
        id="pinned",
        description="d",
        provider="claude",
        model="m",
        effort="low",
        codes=("FALSE_CLAIM",),
        scope="scope",
        upstream=(),
        earned_by="miss",
        body="Judge.",
        file_hash="sha256:" + "0" * 64,
        path=Path("pinned.md"),
    )
    text = _prompt_text(rubric, b"{}") + json.dumps(
        _judge_output_schema(rubric.codes), sort_keys=True
    )
    assert (_JUDGE_RUNTIME_REVISION, hashlib.sha256(text.encode()).hexdigest()) == (
        "judge.v1",
        "2b30e43112f1123a0f1b5d4269f1c1a0a1bf1df7dfdbe67ce130b3064bedd888",
    )


def test_a_check_has_no_cacheable_field() -> None:
    # It did nothing: a verdict is reused by identity, whatever it said.
    with pytest.raises(TypeError, match="cacheable"):
        NamedCheck("one", "deterministic", lambda _raw, _ctx: [], cacheable=True)
