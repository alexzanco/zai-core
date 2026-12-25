from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from zai_core.adapters import ADAPTERS, AntigravityAdapter, EngineRequest
from zai_core.judge import JUDGE_JAIL_WALL_TIME_S, JUDGE_TIMEOUT_S
from zai_core.sandbox.jail import PolicyError


@pytest.fixture(autouse=True)
def stub_agy(monkeypatch, tmp_path) -> None:
    """These tests read the argv only, so a host without `agy` can run them."""
    stub = tmp_path / "bin" / "agy"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")


def _request(
    tmp_path, *, output_schema: dict[str, object] | None = None
) -> EngineRequest:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    return EngineRequest(
        prompt_path=prompt,
        input_paths=(),
        workdir=tmp_path / "judge",
        model="gemini-3.6-flash",
        effort="medium",
        output_schema=output_schema,
        timeout_s=120,
    )


def test_antigravity_argv_applies_declared_dispatch_and_schema(tmp_path) -> None:
    schema: dict[str, object] = {
        "type": "object",
        "required": ["status"],
        "properties": {"status": {"enum": ["pass", "fail"]}},
    }
    req = _request(tmp_path, output_schema=schema)
    req.workdir.mkdir()
    argv = list(AntigravityAdapter().argv(req, "judge"))

    assert argv[argv.index("--model") + 1] == "gemini-3.6-flash"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--output-format") + 1] == "json"
    schema_path = argv[argv.index("--json-schema") + 1]
    assert json.loads(Path(schema_path).read_text(encoding="utf-8")) == schema
    assert argv[argv.index("--print-timeout") + 1] == "115s"


def test_antigravity_print_timeout_leaves_the_jail_timeout_ladder_intact(
    tmp_path,
) -> None:
    req = _request(tmp_path)
    req = EngineRequest(
        prompt_path=req.prompt_path,
        input_paths=req.input_paths,
        workdir=req.workdir,
        model=req.model,
        effort=req.effort,
        timeout_s=JUDGE_TIMEOUT_S,
    )
    req.workdir.mkdir()
    argv = list(AntigravityAdapter().argv(req, "judge"))

    print_timeout = int(argv[argv.index("--print-timeout") + 1].removesuffix("s"))
    assert print_timeout < JUDGE_TIMEOUT_S < JUDGE_JAIL_WALL_TIME_S


def test_antigravity_argv_omits_schema_flag_without_schema(tmp_path) -> None:
    req = _request(tmp_path)
    req.workdir.mkdir()
    assert "--json-schema" not in AntigravityAdapter().argv(req, "judge")


def test_antigravity_refuses_schema_symlink_without_touching_victim(tmp_path) -> None:
    req = _request(tmp_path, output_schema={"type": "object"})
    req.workdir.mkdir()
    victim = tmp_path / "victim.json"
    victim.write_text("unchanged")
    (req.workdir / "antigravity-schema.json").symlink_to(victim)

    with pytest.raises(PolicyError, match="symlink"):
        AntigravityAdapter().argv(req, "judge")

    assert victim.read_text() == "unchanged"


def test_antigravity_refuses_missing_engine_binary(monkeypatch, tmp_path) -> None:
    req = _request(tmp_path)
    req.workdir.mkdir()
    monkeypatch.setattr("zai_core.adapters.shutil.which", lambda _name: None)

    with pytest.raises(PolicyError, match="agy"):
        AntigravityAdapter().argv(req, "judge")


def test_registered_adapters_are_antigravity_and_claude() -> None:
    assert set(ADAPTERS) == {"antigravity", "claude"}


def test_antigravity_unwraps_structured_output_without_parsing_response() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "required": ["status", "reasons"],
        "additionalProperties": False,
        "properties": {
            "status": {"enum": ["pass", "fail"]},
            "reasons": {"type": "array", "items": {"type": "object"}},
        },
    }
    stdout = json.dumps(
        {
            "status": "SUCCESS",
            "response": json.dumps(
                {"status": "pass", "reasons": [], "toolAction": "Finishing task"}
            ),
            "structured_output": {"status": "pass", "reasons": []},
        }
    )
    assert AntigravityAdapter()._engine_output(stdout, schema) == {
        "status": "pass",
        "reasons": [],
    }


def test_antigravity_returns_an_empty_structured_output_verbatim() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "required": ["status", "reasons"],
        "additionalProperties": False,
        "properties": {
            "status": {"enum": ["pass", "fail"]},
            "reasons": {"type": "array", "items": {"type": "object"}},
        },
    }
    adapter = AntigravityAdapter()

    assert (
        adapter._engine_output(
            json.dumps({"structured_output": {}, "num_turns": 1}), schema
        )
        == {}
    )
    assert adapter._engine_output(json.dumps({"num_turns": 1}), schema) == {
        "num_turns": 1
    }
