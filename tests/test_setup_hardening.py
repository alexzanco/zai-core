"""Regression tests for setup, the credential config and provenance."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from zai_core import claude_auth, provenance, setup_cli
from zai_core.sandbox.jail import PolicyError


def _keys(text: str) -> list[tuple[str, ...]]:
    """The mapping paths of a plain block-style YAML text."""
    paths, stack = [], []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        indent = len(line) - len(line.lstrip())
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, stripped.partition(":")[0]))
        paths.append(tuple(key for _indent, key in stack))
    return paths


@pytest.mark.parametrize("width", [2, 4])
def test_setup_keeps_the_files_indentation_and_other_keys(width: int) -> None:
    pad = " " * width
    before = (
        "defaultAssistant: claude\n"
        "assistants:\n"
        f"{pad}# mine\n"
        f"{pad}claude:\n{pad}{pad}model: a\n"
        f"{pad}codex:\n{pad}{pad}model: b\n"
        "worktree:\n  base: main\n"
    )
    snippet = setup_cli.archon_snippet("api-key", Path("/k"), None)
    after = setup_cli.patch_archon_config(before, snippet)
    assert after is not None
    assert f"\n{pad}claude-cli:\n{pad}{pad}auth: api-key\n" in after
    added = {p for p in _keys(after) if p[:2] == ("assistants", "claude-cli")}
    assert [p for p in _keys(after) if p not in added] == _keys(before)
    assert setup_cli.patch_archon_config(after, snippet) is None


@pytest.mark.parametrize(
    "text",
    [
        "assistants: {}\n",
        "assistants:\n    a:\n  b:\n",
        "assistants:\n\ta:\n",
        "assistants:\n- a\n",
        'assistants:\n    "claude-cli":\n        auth: x\n',
    ],
)
def test_setup_leaves_a_layout_it_cannot_be_sure_of(text: str) -> None:
    assert setup_cli.patch_archon_config(text, "  claude-cli:\n") is None


def test_setup_backup_keeps_the_original_mode(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(tmp_path / "config"))
    archon = tmp_path / "config.yaml"
    archon.write_text("assistants:\n  agy:\n    model: m\n")
    archon.chmod(0o600)
    key = tmp_path / "key"
    key.write_text("sk-ant-canary\n")
    key.chmod(0o600)
    previous = os.umask(0o002)
    try:
        assert (
            setup_cli.main(
                ["setup", "--non-interactive", "--skip-host-checks", "--yes",
                 "--auth", "api-key", "--api-key-file", str(key),
                 "--archon-config", str(archon)]
            )
            == 0
        )  # fmt: skip
    finally:
        os.umask(previous)
    backup = tmp_path / "config.yaml.zai-core-setup.bak"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "content",
    ['{"auth": "api-key",}', "", "\ufeff{}", '{"atuh": "api-key"}', "[]"],
)
def test_a_damaged_credential_config_is_an_error_not_no_relay(
    tmp_path: Path, monkeypatch, content: str
) -> None:
    monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(tmp_path))
    assert claude_auth.relay_credential() is None
    (tmp_path / "config.json").write_text(content, encoding="utf-8")
    with pytest.raises(PolicyError, match="config.json"):
        claude_auth.relay_credential()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("tracked", [False, True])
def test_code_sha_is_recorded_only_when_git_tracks_the_module(
    tmp_path: Path, monkeypatch, tracked: bool
) -> None:
    repo = tmp_path / "consumer"
    package = repo / ".venv/lib/zai_core"
    package.mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(repo))
    (repo / ".gitignore").write_text("" if tracked else ".venv/\n")
    shutil.copy(provenance.__file__, package / "provenance.py")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    monkeypatch.setattr(provenance, "__file__", str(package / "provenance.py"))
    assert ("zaiCoreCodeSha" in provenance.collect()) is tracked


def test_git_dir_in_the_environment_does_not_redirect_the_sha(
    tmp_path: Path, monkeypatch
) -> None:
    other = tmp_path / "other"
    _git(tmp_path, "init", "-q", str(other))
    _git(other, "commit", "-qm", "x", "--allow-empty")
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert provenance.git_state(plain) is None
