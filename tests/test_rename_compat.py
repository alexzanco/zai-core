"""The pre-0.8 (zanco) spellings: what 0.13 refuses, and what still reads.

Inputs a person writes (variables, folders, rubrics) need the new names, and an
old one is named in the message. Data already stored keeps working.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from zai_core import claude_auth, setup_cli
from zai_core import rubric as rubric_module
from zai_core.adapters import ClaudeCliAdapter
from zai_core.errors import IoError, ValidationError
from zai_core.fetch import headed
from zai_core.sandbox import PolicyError, client

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def test_old_environment_variables_are_ignored(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ZAI_CORE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("ZANCO_CONFIG_DIR", str(tmp_path / "old-env"))
    assert claude_auth.config_dir() != tmp_path / "old-env"
    assert importlib.util.find_spec("zai_core._env") is None


def test_the_jailed_stage_client_ignores_the_old_socket_name(
    monkeypatch, capsys
) -> None:
    monkeypatch.delenv("ZAI_CORE_BROKER_SOCKET", raising=False)
    monkeypatch.setenv("ZANCO_BROKER_SOCKET", "/old.sock")
    assert client.main([]) == 2
    assert "ZAI_CORE_BROKER_SOCKET is required" in capsys.readouterr().err


@pytest.fixture
def old_config(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """Only the old config folder exists."""
    new, old = tmp_path / "zai-core", tmp_path / "zanco"
    old.mkdir()
    monkeypatch.delenv("ZAI_CORE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(claude_auth, "DEFAULT_CONFIG_DIR", new)
    monkeypatch.setattr(claude_auth, "LEGACY_CONFIG_DIR", old)
    monkeypatch.delenv(claude_auth.TOKEN_ENV, raising=False)
    monkeypatch.setenv(claude_auth.TOKEN_FILE_ENV, str(tmp_path / "no-token"))
    return new, old


def test_the_old_config_folder_is_not_read_or_moved(old_config) -> None:
    new, old = old_config
    assert claude_auth.config_dir() == new
    assert old.is_dir() and not new.exists()


def test_an_old_relay_selection_is_refused_when_the_new_folder_lacks_one(
    old_config,
) -> None:
    new, old = old_config
    new.mkdir()
    assert claude_auth.relay_credential() is None
    (old / "config.json").write_text('{"auth": "api-key"}')

    with pytest.raises(PolicyError, match="has no config.json"):
        claude_auth.relay_credential()


def test_an_old_relay_selection_is_refused_with_the_move(
    old_config, monkeypatch
) -> None:
    new, old = old_config
    (old / "config.json").write_text('{"auth": "api-key"}')
    # A host setup token must not stand in: it would enter the jail unrelayed.
    monkeypatch.setenv(claude_auth.TOKEN_ENV, "host-token")

    with pytest.raises(PolicyError, match="mv "):
        claude_auth.relay_credential()
    prereq = ClaudeCliAdapter().prerequisites()

    assert prereq.refusal is not None
    assert f"mv {old} {new}" in prereq.refusal
    assert prereq.env == ()


def test_the_no_credential_error_names_the_move(old_config) -> None:
    new, old = old_config
    refusal = ClaudeCliAdapter().prerequisites().refusal
    assert refusal is not None and f"mv {old} {new}" in refusal


def test_setup_says_what_to_move(old_config, tmp_path, capsys) -> None:
    new, old = old_config
    key = tmp_path / "key"
    key.write_text("sk-ant-api03-" + "x" * 40)
    key.chmod(0o600)

    code = setup_cli.main(
        [
            "setup",
            "--non-interactive",
            "--skip-host-checks",
            "--skip-archon-config",
            "--auth",
            "api-key",
            "--api-key-file",
            str(key),
        ]
    )

    assert code == 0
    assert f"mv {old} {new}" in capsys.readouterr().out
    assert old.is_dir()


@pytest.mark.parametrize("state", ["new config", "configured"])
def test_no_move_is_asked_for_once_the_new_folder_is_used(
    old_config, monkeypatch, state
) -> None:
    new, old = old_config
    (old / "config.json").write_text('{"auth": "api-key"}')
    if state == "new config":
        new.mkdir()
        (new / "config.json").write_text('{"auth": "api-key"}')
    else:
        monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(new))
        assert claude_auth.relay_credential() is None
    assert claude_auth.legacy_config_hint() is None


@pytest.fixture
def old_profile(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """Only the old headed-Chrome profile exists."""
    old = tmp_path / "zanco" / "chrome-profile"
    old.mkdir(parents=True)
    monkeypatch.delenv("ZAI_CORE_FETCH_CHROME_PROFILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    return tmp_path / "zai-core" / "chrome-profile", old


def test_a_headed_render_refuses_to_drop_the_old_profile(old_profile) -> None:
    new, old = old_profile
    policy = headed.HeadedFetch(hosts={"example.org"})
    assert headed.default_profile_dir() == new

    with pytest.raises(IoError) as refused:
        headed.render_headed("https://example.org/", policy)

    assert refused.value.code == "headed-profile-moved"
    assert f"mv {old} {new}" in refused.value.message
    assert old.is_dir() and not new.exists()


def _rubric_file(tmp_path: Path, version: str) -> Path:
    path = tmp_path / "honesty.md"
    path.write_text(
        f"---\ncontractVersion: {version}\nid: honesty\ndescription: d\n"
        "provider: antigravity\nmodel: haiku\neffort: medium\ncodes: [A]\n"
        "earnedBy: DECISIONS.md#2026-07-19-real-miss\n---\nBody.\n"
    )
    return path


def test_rubric_accepts_the_contract_id(tmp_path) -> None:
    path = _rubric_file(tmp_path, "zai-rubric.v1")
    assert rubric_module.load_rubric(path).id == "honesty"


@pytest.mark.parametrize("version", ["zanco-rubric.v1", "other-rubric.v1"])
def test_rubric_refuses_other_contract_ids_and_names_the_right_one(
    tmp_path, version
) -> None:
    with pytest.raises(ValidationError) as refused:
        rubric_module.load_rubric(_rubric_file(tmp_path, version))
    assert refused.value.code == "invalid-rubric-version"
    assert "zai-rubric.v1" in refused.value.message


def test_rubric_schema_takes_the_contract_id_only() -> None:
    schema = json.loads((CONTRACTS / "rubric.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["contractVersion"]["enum"] == ["zai-rubric.v1"]


def test_verdict_schema_still_validates_stored_old_ids() -> None:
    schema = json.loads((CONTRACTS / "verdict.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["contractVersion"]["enum"] == [
        "zai-verdict.v1",
        "zanco-verdict.v1",
    ]
