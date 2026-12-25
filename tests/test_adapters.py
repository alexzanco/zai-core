from __future__ import annotations

import subprocess

import pytest

from zai_core.adapters import AntigravityAdapter, EngineRequest, _valid
from zai_core.sandbox.jail import PolicyError


def _request(tmp_path):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    return EngineRequest(
        prompt_path=prompt,
        input_paths=(),
        workdir=tmp_path / "judge",
        model="small",
        effort="medium",
        output_schema={
            "type": "object",
            "required": ["status"],
            "additionalProperties": False,
            "properties": {"status": {"enum": ["pass"]}},
        },
    )


@pytest.fixture
def agy(monkeypatch, tmp_path) -> AntigravityAdapter:
    binary = tmp_path / "agy"
    binary.touch()
    monkeypatch.setattr("zai_core.adapters.shutil.which", lambda _name: str(binary))
    return AntigravityAdapter()


def test_extracts_balanced_json_and_captures_raw(monkeypatch, tmp_path, agy) -> None:
    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            [], 0, 'prose ```json\n{"status":"pass"}\n```', ""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = agy.execute(_request(tmp_path))
    assert result.status == "ok"
    assert result.output_json == {"status": "pass"}
    assert "prose" in result.raw_output_path.read_text()


def test_schema_failure_is_malformed_and_process_failure_is_error(
    monkeypatch, tmp_path, agy
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, '{"status":"fail"}', ""
        ),
    )
    assert agy.execute(_request(tmp_path)).status == "malformed"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 2, "raw", "bad"),
    )
    result = agy.execute(_request(tmp_path))
    assert result.status == "error"
    assert result.raw_output_path.read_text() == "raw"


def test_invalid_schema_is_an_error_and_still_captures_raw(
    monkeypatch, tmp_path, agy
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "{}", ""),
    )
    request = _request(tmp_path)
    request = EngineRequest(**{**request.__dict__, "output_schema": {"type": "array"}})

    result = agy.execute(request)

    assert result.status == "error"
    assert result.raw_output_path.read_text() == "{}"


def test_generic_schema_validator_honors_types_and_bounds() -> None:
    assert _valid(True, {"type": "boolean"})
    assert not _valid(True, {"type": "number"})
    assert not _valid([], {"type": "array", "items": {}, "minItems": 1})
    assert not _valid("", {"type": "string", "minLength": 1})
    with pytest.raises(ValueError, match="items"):
        _valid([], {"type": "array"})


def test_antigravity_prerequisites_refuse_without_token_file(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    prereqs = AntigravityAdapter().prerequisites()

    assert prereqs.channel == "token-file"
    assert prereqs.detail == "missing-token"
    assert prereqs.refusal is not None


def test_antigravity_prerequisites_accept_the_unified_login(
    tmp_path, monkeypatch
) -> None:
    unified = (
        tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified"
    )
    unified.parent.mkdir(parents=True)
    unified.write_text("{}")
    monkeypatch.setenv("HOME", str(tmp_path))

    assert AntigravityAdapter().prerequisites().detail == "ok"

    # A symlinked login stays refused under either name.
    unified.rename(tmp_path / "elsewhere")
    unified.symlink_to(tmp_path / "elsewhere")
    assert AntigravityAdapter().prerequisites().detail == "missing-token"


def test_antigravity_prerequisites_never_pass_the_session_bus(
    tmp_path, monkeypatch
) -> None:
    token = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_text("{}")
    bus = tmp_path / "bus"
    bus.touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")

    prereqs = AntigravityAdapter().prerequisites()

    assert prereqs.detail == "ok"
    assert prereqs.refusal is None
    assert prereqs.rw_binds == ()
    assert prereqs.env == ()


def test_adapter_refuses_symlinked_workdir(tmp_path, agy) -> None:
    target = tmp_path / "target"
    target.mkdir()
    request = _request(tmp_path)
    request = EngineRequest(**{**request.__dict__, "workdir": tmp_path / "judge-link"})
    request.workdir.symlink_to(target, target_is_directory=True)
    with pytest.raises(PolicyError, match="non-symlink"):
        agy.execute(request)


def test_adapter_refuses_symlinked_raw_output(monkeypatch, tmp_path, agy) -> None:
    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 0, '{"status":"pass"}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("zai_core.adapters.time.time_ns", lambda: 1)
    request = _request(tmp_path)
    request.workdir.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("unchanged")
    (request.workdir / "antigravity-1.json").symlink_to(victim)

    with pytest.raises(PolicyError, match="symlink"):
        agy.execute(request)
    assert victim.read_text() == "unchanged"
