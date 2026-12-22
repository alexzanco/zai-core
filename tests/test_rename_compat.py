"""Deprecated pre-0.8 (zanco) spellings that zai-core still accepts until 1.0."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zai_core import _env, claude_auth
from zai_core import rubric as rubric_module
from zai_core.errors import ValidationError
from zai_core.fetch import headed

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def test_getenv_prefers_the_new_name_then_the_deprecated_one(monkeypatch) -> None:
    monkeypatch.delenv("ZAI_CORE_X", raising=False)
    monkeypatch.delenv("ZANCO_X", raising=False)
    assert _env.getenv("ZAI_CORE_X") is None
    assert _env.getenv("ZAI_CORE_X", "d") == "d"
    monkeypatch.setenv("ZANCO_X", "old")
    assert _env.getenv("ZAI_CORE_X") == "old"
    monkeypatch.setenv("ZAI_CORE_X", "new")
    assert _env.getenv("ZAI_CORE_X") == "new"
    monkeypatch.setenv("ZAI_CORE_X", "")
    assert _env.getenv("ZAI_CORE_X") == "old"


def test_getenv_rejects_names_outside_the_prefix() -> None:
    with pytest.raises(ValueError):
        _env.getenv("HOME")


def test_config_dir_env_falls_back_to_the_deprecated_name(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("ZAI_CORE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("ZANCO_CONFIG_DIR", str(tmp_path / "old-env"))
    assert claude_auth.config_dir() == tmp_path / "old-env"


def test_config_dir_keeps_a_legacy_directory_until_a_new_one_exists(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("ZAI_CORE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(claude_auth, "DEFAULT_CONFIG_DIR", tmp_path / "zai-core")
    monkeypatch.setattr(claude_auth, "LEGACY_CONFIG_DIR", tmp_path / "zanco")
    assert claude_auth.config_dir() == tmp_path / "zai-core"  # neither exists
    (tmp_path / "zanco").mkdir()
    assert claude_auth.config_dir() == tmp_path / "zanco"
    (tmp_path / "zai-core").mkdir()
    assert claude_auth.config_dir() == tmp_path / "zai-core"


def test_headed_profile_keeps_a_legacy_profile(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ZAI_CORE_FETCH_CHROME_PROFILE", raising=False)
    monkeypatch.delenv("ZANCO_FETCH_CHROME_PROFILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    (tmp_path / "zanco" / "chrome-profile").mkdir(parents=True)
    assert headed.default_profile_dir() == tmp_path / "zanco" / "chrome-profile"
    (tmp_path / "zai-core" / "chrome-profile").mkdir(parents=True)
    assert headed.default_profile_dir() == tmp_path / "zai-core" / "chrome-profile"


@pytest.mark.parametrize("version", ["zai-rubric.v1", "zanco-rubric.v1"])
def test_rubric_accepts_the_new_and_the_old_contract_id(tmp_path, version) -> None:
    path = tmp_path / "honesty.md"
    path.write_text(
        f"---\ncontractVersion: {version}\nid: honesty\ndescription: d\n"
        "provider: antigravity\nmodel: haiku\neffort: medium\ncodes: [A]\n"
        "earnedBy: DECISIONS.md#2026-07-19-real-miss\n---\nBody.\n"
    )
    assert rubric_module.load_rubric(path).id == "honesty"


def test_rubric_still_rejects_an_unknown_contract_id(tmp_path) -> None:
    path = tmp_path / "honesty.md"
    path.write_text(
        "---\ncontractVersion: other-rubric.v1\nid: honesty\ndescription: d\n"
        "provider: antigravity\nmodel: haiku\neffort: medium\ncodes: [A]\n"
        "earnedBy: DECISIONS.md#2026-07-19-real-miss\n---\nBody.\n"
    )
    with pytest.raises(ValidationError):
        rubric_module.load_rubric(path)


@pytest.mark.parametrize(
    ("schema", "new"),
    [
        ("rubric.schema.json", "zai-rubric.v1"),
        ("verdict.schema.json", "zai-verdict.v1"),
    ],
)
def test_schemas_validate_stored_old_ids(schema, new) -> None:
    prop = json.loads((CONTRACTS / schema).read_text())["properties"]["contractVersion"]
    assert prop["enum"] == [new, new.replace("zai-", "zanco-")]


def test_the_jailed_stage_client_reads_new_then_old_names(monkeypatch) -> None:
    from zai_core.sandbox import client

    monkeypatch.delenv("ZAI_CORE_BROKER_SOCKET", raising=False)
    monkeypatch.setenv("ZANCO_BROKER_SOCKET", "/old.sock")
    assert client.getenv("ZAI_CORE_BROKER_SOCKET") == "/old.sock"
    monkeypatch.setenv("ZAI_CORE_BROKER_SOCKET", "/new.sock")
    assert client.getenv("ZAI_CORE_BROKER_SOCKET") == "/new.sock"
