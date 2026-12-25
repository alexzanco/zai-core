from __future__ import annotations

import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from test_judge import FakeAdapter, _rubric
from zai_core import provenance
from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck
from zai_core.judge import _run_judge
from zai_core.state import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageRuntime,
    ensure_state_schema,
)
from zai_core.state.migrations import MIGRATION_001, MIGRATION_002, MIGRATION_003


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    return conn


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def test_migration_004_then_005_add_nullable_column_and_keeps_old_attempts() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for script in (MIGRATION_001, MIGRATION_002, MIGRATION_003):
        conn.executescript(script)
    conn.execute(
        "INSERT INTO zanco_runs VALUES ('r', 'm', 'w', 'complete', 'x', 'y', NULL)"
    )
    conn.execute("INSERT INTO zanco_stage_instances VALUES (1,'r','s','k','x')")
    conn.execute(
        "INSERT INTO zanco_stage_attempts (stage_instance_id, run_id, stage, attempt,"
        " attempt_kind, status, started_at)"
        " VALUES (1,'r','s',1,'authoritative','green','x')"
    )
    conn.commit()
    ensure_state_schema(conn)
    row = conn.execute("SELECT provenance_json FROM zai_stage_attempts").fetchone()
    assert row[0] is None
    assert (
        conn.execute("SELECT MAX(version) FROM zai_schema_version").fetchone()[0] == 5
    )


def test_collect_reads_git_files_env_and_extra(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("a")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    prompt = tmp_path / "draft.md"
    prompt.write_text("author prompt")
    monkeypatch.setenv("WORKFLOW_ID", "archon-run-7")

    clean = provenance.collect(
        repo=repo,
        files={"authorPrompt": prompt},
        author_provider="claude",
        author_model="opus",
        extra={"operatorMinutes": "12"},
    )
    assert clean["orchestratorRunId"] == "archon-run-7"
    assert len(clean["codeSha"]) == 40 and clean["codeDirty"] == "false"
    assert clean["authorPromptSha256"].startswith("sha256:")
    assert clean["authorModel"] == "opus" and clean["operatorMinutes"] == "12"
    assert clean["zaiCoreVersion"]

    (repo / "a.txt").write_text("changed")
    assert provenance.collect(repo=repo)["codeDirty"] == "true"
    explicit = provenance.collect(orchestrator_run_id="x", run_id_env="NOPE")
    assert explicit["orchestratorRunId"] == "x"
    monkeypatch.delenv("WORKFLOW_ID")
    assert "orchestratorRunId" not in provenance.collect()
    assert "codeSha" not in provenance.collect(repo=tmp_path / "not-a-repo")


def test_collect_refuses_a_missing_file(tmp_path) -> None:
    with pytest.raises(ValidationError) as info:
        provenance.collect(files={"authorPrompt": tmp_path / "missing.md"})
    assert info.value.code == "provenance-file-unreadable"


def test_evaluate_refuses_malformed_provenance(tmp_path) -> None:
    artifact = tmp_path / "a.md"
    artifact.write_text("x")
    request = StageEvaluationRequest(
        module="m",
        workflow="w",
        run_id="r",
        stage="s",
        artifact_path=artifact,
        checks=(),
        semantic_inputs={},
        provenance={"authorModel": 3},  # type: ignore[dict-item]
    )
    with pytest.raises(ValidationError) as info:
        StageRuntime(_conn()).evaluate(request)
    assert info.value.code == "invalid-provenance"


def _judge_check(adapter: FakeAdapter, tmp_path: Path, samples: int = 1) -> NamedCheck:
    rubric = replace(_rubric(tmp_path), samples=samples)
    return NamedCheck(
        "honesty",
        "llm",
        lambda raw, ctx: _run_judge(
            rubric,
            ctx["artifact_path"],
            [],
            tmp_path / "work",
            {"fake": adapter},
            artifact_bytes=raw,
        ),
    )


def test_provenance_report_per_committed_artifact(tmp_path) -> None:
    artifact = tmp_path / "out.md"
    artifact.write_text("draft")
    usage = {"input_tokens": 10, "output_tokens": 5, "inner": {"cache": 2}}
    meta = {
        "isolation": "jail",
        "tokenUsage": usage,
        "reportedModels": ["small-2026"],
    }
    green = {"status": "pass", "reasons": []}
    adapter = FakeAdapter([("ok", green, meta), ("ok", green, meta)])
    check = _judge_check(adapter, tmp_path, samples=2)
    conn = _conn()
    conn.execute("CREATE TABLE domain (body BLOB)")
    conn.commit()
    runtime = StageRuntime(conn)
    prov = {"orchestratorRunId": "archon-1", "authorModel": "opus", "codeSha": "abc"}
    base = StageEvaluationRequest(
        module="m",
        workflow="w",
        run_id="run-1",
        stage="draft",
        item_key="i1",
        artifact_path=artifact,
        checks=(NamedCheck("shape", "deterministic", lambda _r, _c: []), check),
        semantic_inputs={},
        provenance=prov,
    )
    runtime.evaluate(replace(base, mode="feedback"))
    result = runtime.evaluate(base)
    assert result.verdict == "green"
    # Unchanged bytes and inputs reuse the verdict; no second engine call.
    assert runtime.evaluate(base).reused
    runtime.commit(
        StageCommitRequest(
            module="m",
            run_id="run-1",
            stage="draft",
            item_key="i1",
            artifact_path=artifact,
            checks=base.checks,
            semantic_inputs={},
            domain_write=lambda w, raw: w.execute(
                "INSERT INTO domain VALUES (?)", (raw,)
            ),
        )
    )

    (entry,) = runtime.provenance_report(run_id="run-1")
    assert entry["provenance"] == prov
    assert entry["attempts"] == {"total": 3, "authoritative": 2, "feedback": 1}
    (judge,) = entry["judges"]
    assert judge["requestedModel"] == "small"
    assert judge["reportedModels"] == ["small-2026"]
    assert entry["judgeTokens"] == {
        "input_tokens": 20,
        "output_tokens": 10,
        "inner": {"cache": 4},
    }
    assert entry["judgeTokensAllVerdicts"] == entry["judgeTokens"]
    assert entry["tokenCoverage"] == {"engineCalls": 2, "usageReportedCalls": 2}
    assert runtime.provenance_report(run_id="other") == ()


def test_legacy_attempt_without_provenance_reports_empty(tmp_path) -> None:
    artifact = tmp_path / "out.md"
    artifact.write_text("x")
    conn = _conn()
    runtime = StageRuntime(conn)
    check = NamedCheck("c", "deterministic", lambda _raw, _ctx: [])
    runtime.evaluate(
        StageEvaluationRequest(
            module="m",
            workflow="w",
            run_id="r",
            stage="s",
            artifact_path=artifact,
            checks=(check,),
            semantic_inputs={},
        )
    )
    runtime.commit(
        StageCommitRequest(
            module="m",
            run_id="r",
            stage="s",
            artifact_path=artifact,
            checks=(check,),
            semantic_inputs={},
            domain_write=lambda _w, _raw: 1,
        )
    )
    (entry,) = runtime.provenance_report(run_id="r")
    assert entry["provenance"] == {} and entry["judges"] == []


def test_judge_sums_usage_over_retries_and_keeps_per_sample(tmp_path) -> None:
    artifact = tmp_path / "artifact.md"
    artifact.write_text("draft")
    rubric = replace(_rubric(tmp_path), samples=2)
    bad = ("ok", {"status": "bogus"}, {"tokenUsage": {"input_tokens": 3}})
    good = (
        "ok",
        {"status": "pass", "reasons": []},
        {"tokenUsage": {"input_tokens": 4}, "reportedModels": ["m1"]},
    )
    adapter = FakeAdapter([bad, good, ("ok", good[1], {})])
    outcome = _run_judge(rubric, artifact, [], tmp_path / "w", {"fake": adapter})
    meta = outcome.judge_meta
    assert meta["tokenUsage"] == {"input_tokens": 7}
    assert meta["engineCalls"] == 3 and meta["usageReportedCalls"] == 2
    assert meta["reportedModels"] == ["m1"]
    assert sorted(u.get("input_tokens", 0) for u in meta["sampleTokenUsage"]) == [0, 7]


def test_claude_adapter_reports_model_usage_and_cost(tmp_path, monkeypatch) -> None:
    import json
    import os
    import stat

    from zai_core.adapters import ClaudeCliAdapter, EngineRequest

    envelope = {
        "type": "result",
        "is_error": False,
        "structured_output": {"status": "pass", "reasons": []},
        "usage": {"input_tokens": 10, "output_tokens": 2},
        "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 10}},
        "total_cost_usd": 0.01,
    }
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(f"#!/bin/sh\ncat <<'EOF'\n{json.dumps(envelope)}\nEOF\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")
    prompt = tmp_path / "p.md"
    prompt.write_text("hi")
    result = ClaudeCliAdapter().execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "w",
            model="sonnet",
            effort="low",
            output_schema=None,
            no_tools=False,
            timeout_s=20,
        )
    )
    assert result.engine_meta["reportedModels"] == ["claude-sonnet-5-5"]
    assert result.engine_meta["tokenUsage"]["input_tokens"] == 10
    assert result.engine_meta["totalCostUsd"] == 0.01
