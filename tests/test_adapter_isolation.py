from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from zai_core import adapters
from zai_core.adapters import AntigravityAdapter, ClaudeCliAdapter, EngineRequest
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner


def test_execution_policy_failure_is_an_error(monkeypatch, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    policy = AgentExecutionPolicy(
        allowed_inputs=(prompt,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset(),
        max_broker_calls=0,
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
        capability_names=frozenset(),
        max_broker_calls=0,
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


@pytest.mark.parametrize("jailed", [False, True])
def test_the_claude_prompt_goes_on_stdin_not_argv(
    monkeypatch, tmp_path: Path, jailed: bool
) -> None:
    """Every local user can read a command line, so the artifact stays off it."""
    stub = tmp_path / "claude"
    stub.write_text(
        "#!/usr/bin/python3\nimport json, sys\n"
        "print(json.dumps({'argv': sys.argv[1:],"
        " 'stdin': sys.stdin.buffer.read().decode()}))\n"
    )
    stub.chmod(0o755)
    monkeypatch.setattr("zai_core.adapters.shutil.which", lambda _name: str(stub))
    prompt = tmp_path / "prompt.md"
    prompt.write_text("SECRET-ARTIFACT-TEXT ümlaut 漢字", encoding="utf-8")

    class RecordingRunner:
        def run(self, argv, *, stdin_path=None, **_kwargs):
            with open(stdin_path or "/dev/null", "rb") as stdin:
                return subprocess.run(
                    argv,
                    stdin=stdin,
                    capture_output=True,
                    encoding="utf-8",
                    check=False,
                )

    monkeypatch.setattr("zai_core.adapters.JailRunner", RecordingRunner)
    result = ClaudeCliAdapter().execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "work",
            model="small",
            effort="medium",
            execution_policy=_policy(tmp_path, prompt) if jailed else None,
        )
    )

    sent = json.loads(result.raw_output_path.read_text(encoding="utf-8"))
    assert sent["stdin"] == prompt.read_text(encoding="utf-8")
    assert not any("SECRET" in argument for argument in sent["argv"])
    assert sent["argv"][0] == "-p"


def test_a_tool_call_without_a_jail_is_still_reported(
    monkeypatch, tmp_path: Path
) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    stdout = '{"type": "tool_call"}'
    monkeypatch.setattr(
        AntigravityAdapter,
        "argv",
        lambda _self, _req, _prompt: ["/bin/echo", stdout],
    )
    result = AntigravityAdapter().execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "work",
            model="small",
            effort="medium",
            no_tools=True,
        )
    )
    assert result.engine_meta["toolCallBlocked"] is True
    assert not hasattr(adapters, "_run_with_tool_fuse")


def _policy(tmp_path: Path, prompt: Path) -> AgentExecutionPolicy:
    return AgentExecutionPolicy(
        allowed_inputs=(prompt,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset(),
        max_broker_calls=0,
        max_result_bytes=1,
        max_cumulative_result_bytes=1,
        max_wall_time_s=20,
    )


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="requires bwrap")
def test_the_jailed_claude_call_reads_the_prompt_from_stdin(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        ClaudeCliAdapter, "argv", lambda _self, _req, _prompt: ["/bin/cat"]
    )
    prompt = tmp_path / "prompt.md"
    # Longer than one argv string may be.
    prompt.write_text('{"structured_output": "' + "ü" * 100_000 + '"}', "utf-8")
    result = ClaudeCliAdapter().execute(
        EngineRequest(
            prompt_path=prompt,
            input_paths=(prompt,),
            workdir=tmp_path / "work",
            model="small",
            effort="medium",
            execution_policy=_policy(tmp_path, prompt),
        )
    )
    assert result.engine_meta.get("error") is None
    assert result.raw_output_path.read_text("utf-8") == prompt.read_text("utf-8")
