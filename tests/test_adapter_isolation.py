from __future__ import annotations

import subprocess
import time
from pathlib import Path

from zai_core.adapters import AntigravityAdapter, EngineRequest, _run_with_tool_fuse
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner


def test_tool_fuse_timeout_handles_partial_line() -> None:
    child = [
        "python3",
        "-c",
        (
            "import sys,time; sys.stdout.write('{\"partial\": '); "
            "sys.stdout.flush(); time.sleep(60)"
        ),
    ]
    started = time.monotonic()

    try:
        _run_with_tool_fuse(child, Path("."), timeout_s=1)
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - started
    else:
        raise AssertionError("expected a subprocess timeout")

    assert 0.8 <= elapsed < 3


def test_tool_fuse_detects_tool_call_without_a_newline() -> None:
    child = [
        "python3",
        "-c",
        (
            'import sys,time; sys.stdout.write(\'{"type": "tool_call"\'); '
            "sys.stdout.flush(); time.sleep(60)"
        ),
    ]

    completed, blocked = _run_with_tool_fuse(child, Path("."), timeout_s=3)

    assert blocked is True
    assert completed.returncode != 0


def test_execution_policy_failure_is_an_error(monkeypatch, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    policy = AgentExecutionPolicy(
        allowed_inputs=(prompt,),
        output_path=tmp_path / "output",
        network_class="none",
        tool_names=frozenset(),
        max_tool_calls=0,
        max_result_bytes=1,
        max_cumulative_result_bytes=1,
        max_wall_time_s=2,
    )
    monkeypatch.setattr(
        "zai_core.adapters.JailRunner", lambda: JailRunner("/not/a/bwrap/binary")
    )
    adapter = AntigravityAdapter()

    result = adapter.execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "work",
            model="small",
            effort="medium",
            execution_policy=policy,
        )
    )

    assert result.status == "error"
    assert "PolicyError" in str(result.engine_meta["error"])


def test_a_truncated_jailed_judge_output_is_an_error(
    monkeypatch, tmp_path: Path
) -> None:
    """The dropped head cannot be searched for tool calls, so it is not trusted."""
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    policy = AgentExecutionPolicy(
        allowed_inputs=(prompt,),
        output_path=tmp_path / "output",
        network_class="none",
        tool_names=frozenset(),
        max_tool_calls=0,
        max_result_bytes=1,
        max_cumulative_result_bytes=1,
        max_wall_time_s=2,
    )
    stdout = (
        "[zai-core: output truncated, the first 9 bytes were dropped]\n"
        '{"verdict":"pass","findings":[]}'
    )

    class TruncatingRunner:
        def run(self, argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr("zai_core.adapters.JailRunner", TruncatingRunner)
    result = AntigravityAdapter().execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "work",
            model="small",
            effort="medium",
            execution_policy=policy,
        )
    )

    assert result.status == "error"
    assert result.output_json is None
