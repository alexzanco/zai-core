"""Opt-in integration guard for the real jailed agy invocation."""

from __future__ import annotations

import os

import pytest

from zai_core.judge import _run_judge
from zai_core.rubric import Rubric


@pytest.mark.skipif(not os.environ.get("ZAI_CORE_LIVE_ENGINE"), reason="live engine")
def test_live_antigravity_judge_returns_a_jailed_verdict(tmp_path) -> None:
    artifact = tmp_path / "artifact.txt"
    artifact.write_text(
        "This artifact makes no claim that it is complete.\n" * 512,
        encoding="utf-8",
    )
    rubric = Rubric(
        id="live-argv-guard",
        description="Verify the live judge invocation.",
        provider="antigravity",
        model="gemini-4-hydrogen",
        effort="low",
        codes=("MISSING_CLAIM",),
        scope="classify the supplied artifact only",
        upstream=(),
        earned_by="DECISIONS.md#2026-07-29",
        body="Fail only when the artifact claims it is complete.",
        file_hash="sha256:" + "0" * 64,
        path=tmp_path / "live-argv-guard.md",
        # A benign, operator-written artifact; agy is unsafe for untrusted ones.
        allow_unsafe_judge=True,
    )

    outcome = _run_judge(rubric, artifact, [], tmp_path / "judge")

    assert outcome.status in {"pass", "fail"}
    assert outcome.judge_meta["isolation"] == "jail"
    assert outcome.judge_meta["toolEvidence"]["toolCallBlocked"] is not True
    assert isinstance(outcome.reasons, tuple)
