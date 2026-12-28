"""Claude CLI judge adapter and the jailed author's env pass-through."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from zai_core.adapters import ADAPTERS, ClaudeCliAdapter, EngineRequest
from zai_core.claude_auth import claude_oauth_token
from zai_core.sandbox.supervisor import (
    SupervisorError,
    _author_runtime,
    _prepare_capture_root,
)

SCHEMA: dict[str, object] = {
    "type": "object",
    "required": ["status", "reasons"],
    "properties": {
        "status": {"enum": ["pass", "fail"]},
        "reasons": {"type": "array", "items": {}},
    },
}


@pytest.fixture(autouse=True)
def _no_host_token(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("CLAUDE_OAUTH_TOKEN_FILE", str(tmp_path / "no-token"))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN_FILE", raising=False)


def _request(tmp_path: Path) -> EngineRequest:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge")
    workdir = tmp_path / "judge"
    workdir.mkdir()
    return EngineRequest(
        prompt_path=prompt,
        input_paths=(),
        workdir=workdir,
        model="claude-opus-5-5",
        effort="high",
        output_schema=SCHEMA,
        timeout_s=120,
    )


def test_registered_as_claude() -> None:
    assert isinstance(ADAPTERS["claude"], ClaudeCliAdapter)


def test_argv_has_no_tools_no_persistence_and_inline_schema(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "claude"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    argv = list(ClaudeCliAdapter().argv(_request(tmp_path), "judge me"))
    assert argv[0] == str(binary.resolve())
    assert argv[argv.index("-p") + 1] == "--model"  # the prompt is on stdin
    assert "judge me" not in argv
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--tools") + 1] == ""
    assert "--no-session-persistence" in argv
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert "--dangerously-skip-permissions" not in argv


def test_token_from_env_or_private_file(tmp_path: Path, monkeypatch) -> None:
    assert claude_oauth_token() is None
    token = tmp_path / "token"
    token.write_text("sk-ant-oat01-file\n")
    token.chmod(0o644)
    monkeypatch.setenv("CLAUDE_OAUTH_TOKEN_FILE", str(token))
    assert claude_oauth_token() is None  # readable by others: refused
    token.chmod(0o600)
    assert claude_oauth_token() == "sk-ant-oat01-file"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-env")
    assert claude_oauth_token() == "sk-ant-oat01-env"


def test_prerequisites_refuse_without_token_and_pass_only_the_token(
    monkeypatch,
) -> None:
    refused = ClaudeCliAdapter().prerequisites()
    assert refused.refusal and "claude setup-token" in refused.refusal
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-x")
    ready = ClaudeCliAdapter().prerequisites()
    env = dict(ready.env)
    assert ready.refusal is None and not ready.rw_binds
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-x"
    assert env["IS_SANDBOX"] == "1"
    assert env["DISABLE_PROMPT_CACHING"] == "1"
    assert "ANTHROPIC_API_KEY" not in env


def test_structured_output_is_unwrapped_from_the_result_envelope() -> None:
    envelope = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "done",
        "structured_output": {"status": "pass", "reasons": []},
        "usage": {"input_tokens": 10},
    }
    output = ClaudeCliAdapter()._engine_output(json.dumps(envelope), SCHEMA)
    assert output == {"status": "pass", "reasons": []}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("API Error: 529 overloaded_error", 60.0),
        ("Claude AI usage limit reached|1764000000", 18000.0),
        ("everything fine", None),
    ],
)
def test_quota_retry_after(text: str, expected: float | None) -> None:
    assert ClaudeCliAdapter().quota_retry_after({"stdout": text}) == expected


def test_auth_failure_is_recognised() -> None:
    assert ClaudeCliAdapter().is_auth_failure(
        {"stdout": "Invalid API key · Please run /login"}
    )
    assert not ClaudeCliAdapter().is_auth_failure({"stdout": "ok"})


def _capture(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    return _prepare_capture_root(capture)


def test_pass_env_hands_only_allowlisted_variables_into_the_jail(
    tmp_path: Path, monkeypatch
) -> None:
    root = _capture(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-x")
    monkeypatch.setenv("IS_SANDBOX", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    _rw, _ro, env = _author_runtime(
        "egress", root, ("CLAUDE_CODE_OAUTH_TOKEN", "IS_SANDBOX")
    )
    env_map = dict(env)
    assert env_map["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-x"
    assert env_map["IS_SANDBOX"] == "1"
    assert "ANTHROPIC_API_KEY" not in env_map
    assert os.environ["ANTHROPIC_API_KEY"] not in env_map.values()


def test_pass_env_refuses_unlisted_missing_or_offline_variables(
    tmp_path: Path, monkeypatch
) -> None:
    root = _capture(tmp_path, monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(SupervisorError, match="not a passable"):
        _author_runtime("egress", root, ("ANTHROPIC_API_KEY",))
    with pytest.raises(SupervisorError, match="not set on the host"):
        _author_runtime("egress", root, ("CLAUDE_CODE_OAUTH_TOKEN",))
    with pytest.raises(SupervisorError, match="networked"):
        _author_runtime("none", None, ("IS_SANDBOX",))


def test_cli_error_envelope_becomes_an_error_with_its_message(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "claude"
    binary.write_text(
        "#!/bin/sh\n"
        'echo \'{"type":"result","subtype":"success","is_error":true,'
        '"result":"Not logged in · Please run /login"}\'\n'
        "exit 1\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    adapter = ClaudeCliAdapter()
    result = adapter.execute(_request(tmp_path))
    assert result.status == "error"
    assert result.engine_meta["error"] == "Not logged in · Please run /login"
    assert adapter.is_auth_failure(result.engine_meta)


def _relay_config(tmp_path: Path, monkeypatch, auth: str, name: str, secret: str):
    config = tmp_path / "zai-core-config"
    config.mkdir()
    (config / "config.json").write_text(json.dumps({"auth": auth}))
    key = config / name
    key.write_text(secret + "\n")
    key.chmod(0o600)
    monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(config))
    return key


def test_relayed_prerequisites_carry_no_credential_in_env(
    tmp_path: Path, monkeypatch
) -> None:
    secret = "sk-ant-canary-relay-prereq"
    key = _relay_config(tmp_path, monkeypatch, "api-key", "anthropic-api-key", secret)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-host")
    ready = ClaudeCliAdapter().prerequisites()
    assert ready.refusal is None
    assert ready.channel == "relay-api-key" and ready.detail == "ok"
    assert ready.credential is not None and ready.credential.path == key
    flat = json.dumps(ready.env)
    assert secret not in flat and "sk-ant-oat01-host" not in flat
    assert dict(ready.env)["IS_SANDBOX"] == "1"


def test_relayed_prerequisites_refuse_an_unsafe_credential_file(
    tmp_path: Path, monkeypatch
) -> None:
    key = _relay_config(tmp_path, monkeypatch, "api-key", "anthropic-api-key", "k")
    key.chmod(0o644)
    refused = ClaudeCliAdapter().prerequisites()
    assert refused.refusal and "group/other" in refused.refusal
    assert refused.credential is None


def test_subscription_relay_is_chosen_only_by_explicit_config(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "zai-core-config"
    config.mkdir()
    token = config / "claude-setup-token"
    token.write_text("sk-ant-oat01-x\n")
    token.chmod(0o600)
    monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(config))
    # The file alone selects nothing: still the original pass-through (refused
    # here for lack of a host token).
    assert ClaudeCliAdapter().prerequisites().credential is None
    (config / "config.json").write_text('{"auth": "claude-setup-token"}')
    chosen = ClaudeCliAdapter().prerequisites()
    assert chosen.channel == "relay-setup-token" and chosen.credential is not None
