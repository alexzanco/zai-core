from __future__ import annotations

import sqlite3

from zai_core.gate import NamedCheck, judge_named_check, run_gate
from zai_core.state import ensure_state_schema, open_run
from zai_core.state.fingerprint import (
    gate_definition_fingerprint,
    semantic_input_fingerprint,
)


def test_gate_definition_changes_for_check_revision_and_order() -> None:
    checks = [NamedCheck("one", "deterministic", lambda _raw, _ctx: [], cacheable=True)]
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
                cacheable=True,
            )
        ],
    )
    reordered = gate_definition_fingerprint(
        module="test",
        stage="curate",
        checks=[
            NamedCheck("two", "deterministic", lambda _raw, _ctx: [], cacheable=True),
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


def test_full_gate_reuses_exact_identity_even_without_cacheable_flag(tmp_path) -> None:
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
    run_gate(conn, **kwargs)
    run_gate(conn, **kwargs)
    assert calls == 1
