"""`zai-core setup`: tmp config dir, fake binaries, canary secrets, no open prompts."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from zai_core import claude_auth, setup_cli
from zai_core.sandbox.relay import KIND_API_KEY, KIND_SETUP_TOKEN

KEY = "sk-ant-canary-SETUP-KEY-1a2b"
TOKEN = "sk-ant-oat-canary-SETUP-TOKEN-3c4d"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "config" / "zai-core"
    monkeypatch.setenv("ZAI_CORE_CONFIG_DIR", str(config))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ARCHON_HOME", raising=False)
    return tmp_path


def _secret_file(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / "secret-in"
    path.write_text(text + "\n")
    path.chmod(mode)
    return path


def _run(argv: list[str]) -> int:
    return setup_cli.main(["setup", "--non-interactive", "--skip-host-checks", *argv])


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_non_interactive_api_key_stores_0600_selects_relay_and_prints_no_secret(
    home, capsys
) -> None:
    archon = home / "archon.yaml"
    archon.write_text("defaultAssistant: agy\nassistants:\n  agy:\n    model: m\n")
    code = _run(
        [
            "--auth", "api-key",
            "--api-key-file", str(_secret_file(home, KEY)),
            "--archon-config", str(archon),
            "--yes",
        ]
    )  # fmt: skip
    out = capsys.readouterr()
    assert code == 0, out.err
    config = claude_auth.config_dir()
    key = config / "anthropic-api-key"
    assert key.read_text() == KEY + "\n" and _mode(key) == 0o600
    assert _mode(config) == 0o700
    assert json.loads((config / "config.json").read_text())["auth"] == "api-key"
    assert KEY not in out.out + out.err
    spec = claude_auth.relay_credential()
    assert spec is not None and spec.kind == KIND_API_KEY and spec.path == key
    patched = archon.read_text()
    assert "defaultAssistant: agy" in patched and "    model: m\n" in patched
    assert f"  claude-cli:\n    auth: api-key\n    apiKeyPath: {key}\n" in patched
    assert "supervisorBin" not in patched and KEY not in patched
    assert "supervisorBin" in out.out and "--supervisor PATH" in out.out
    assert (home / "archon.yaml.zai-core-setup.bak").exists()
    assert "relay" in out.out and "rotate" in out.out


def test_archon_config_is_not_written_without_consent(home, capsys) -> None:
    archon = home / "archon.yaml"
    original = "assistants:\n  agy:\n    model: m\n"
    archon.write_text(original)
    code = _run(
        ["--auth", "api-key", "--api-key-file", str(_secret_file(home, KEY)),
         "--archon-config", str(archon)]
    )  # fmt: skip
    assert code == 0
    assert archon.read_text() == original
    assert "proposed" in capsys.readouterr().out  # the diff was shown


def test_existing_claude_cli_block_is_left_alone() -> None:
    existing = "assistants:\n  claude-cli:\n    model: x\n"
    assert (
        setup_cli.patch_archon_config(existing, "  claude-cli:\n    auth: api-key\n")
        is None
    )
    assert setup_cli.patch_archon_config(None, "  claude-cli:\n    a: b\n") == (
        "assistants:\n  claude-cli:\n    a: b\n"
    )
    added = setup_cli.patch_archon_config("tiers: {}\n", "  claude-cli:\n    a: b\n")
    assert added == "tiers: {}\nassistants:\n  claude-cli:\n    a: b\n"


def test_subscription_requires_the_terms_flag_and_stays_opt_in(home, capsys) -> None:
    token = _secret_file(home, TOKEN)
    args = ["--auth", "claude-setup-token", "--setup-token-file", str(token),
            "--skip-archon-config"]  # fmt: skip
    assert _run(args) == 2
    assert not claude_auth.config_dir().exists()
    assert "--accept-subscription-terms" in capsys.readouterr().err
    assert _run([*args, "--accept-subscription-terms"]) == 0
    out = capsys.readouterr().out
    assert "not settled" in out and TOKEN not in out
    spec = claude_auth.relay_credential()
    assert spec is not None and spec.kind == KIND_SETUP_TOKEN
    assert _mode(spec.path) == 0o600 and spec.path.read_text() == TOKEN + "\n"


def test_non_interactive_never_prompts_and_names_what_is_missing(home, capsys) -> None:
    assert _run([]) == 2
    assert "--auth is required" in capsys.readouterr().err
    assert _run(["--auth", "api-key"]) == 2
    assert "--api-key-file" in capsys.readouterr().err


@pytest.mark.parametrize("mode", [0o644, 0o660])
def test_secret_files_readable_by_others_are_refused(home, capsys, mode) -> None:
    code = _run(["--auth", "api-key", "--api-key-file",
                 str(_secret_file(home, KEY, mode))])  # fmt: skip
    assert code == 2 and "readable by others" in capsys.readouterr().err
    assert not (claude_auth.config_dir() / "anthropic-api-key").exists()


def test_multiline_or_empty_secrets_are_refused(home, capsys) -> None:
    bad = home / "bad"
    bad.write_text("a\nb\n")
    bad.chmod(0o600)
    assert _run(["--auth", "api-key", "--api-key-file", str(bad)]) == 2
    assert "single token" in capsys.readouterr().err


def test_rotation_replaces_the_credential_atomically(home) -> None:
    first = _secret_file(home, "sk-ant-first")
    base = ["--auth", "api-key", "--skip-archon-config", "--api-key-file"]
    assert _run([*base, str(first)]) == 0
    first.write_text("sk-ant-second\n")
    assert _run([*base, str(first), "--yes"]) == 0
    key = claude_auth.config_dir() / "anthropic-api-key"
    assert key.read_text() == "sk-ant-second\n" and _mode(key) == 0o600
    assert not [
        p for p in key.parent.iterdir() if p.name.startswith(".zai-core-setup-")
    ]


def test_interactive_api_key_flow_uses_hidden_prompt(home, monkeypatch, capsys) -> None:
    answers = iter(["1"])  # menu choice
    monkeypatch.setattr("builtins.input", lambda *_a: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda *_a: KEY + "\n")
    args = setup_cli.build_parser().parse_args(
        ["setup", "--skip-host-checks", "--skip-archon-config"]
    )
    code = setup_cli.run_setup(
        args, setup_cli.Prompter(interactive=True, assume_yes=False)
    )
    out = capsys.readouterr().out
    assert code == 0 and KEY not in out
    assert (claude_auth.config_dir() / "anthropic-api-key").read_text() == KEY + "\n"
    assert "Which credential" in out


def test_interactive_subscription_runs_claude_setup_token_then_reads_paste(
    home, monkeypatch, tmp_path, capsys
) -> None:
    fake = tmp_path / "bin"
    fake.mkdir()
    marker = tmp_path / "claude-ran"
    claude = fake / "claude"
    claude.write_text(f'#!/bin/sh\necho "$@" > {marker}\necho "printed: {TOKEN}"\n')
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    answers = iter(["2", "yes"])
    monkeypatch.setattr("builtins.input", lambda *_a: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda *_a: TOKEN)
    args = setup_cli.build_parser().parse_args(
        ["setup", "--skip-host-checks", "--skip-archon-config"]
    )
    code = setup_cli.run_setup(
        args, setup_cli.Prompter(interactive=True, assume_yes=False)
    )
    assert code == 0
    assert marker.read_text().strip() == "setup-token"
    spec = claude_auth.relay_credential()
    assert spec is not None and spec.kind == KIND_SETUP_TOKEN
    assert capsys.readouterr().out.count("not settled") >= 1


def test_interactive_subscription_declined_changes_nothing(home, monkeypatch) -> None:
    answers = iter(["2", "no"])
    monkeypatch.setattr("builtins.input", lambda *_a: next(answers))
    args = setup_cli.build_parser().parse_args(
        ["setup", "--skip-host-checks", "--skip-archon-config"]
    )
    code = setup_cli.run_setup(
        args, setup_cli.Prompter(interactive=True, assume_yes=False)
    )
    assert code == 1 and not claude_auth.config_dir().exists()


def test_host_check_failures_stop_setup_with_fix_hints(
    home, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("PATH", str(home))  # nothing found
    monkeypatch.setenv("ZAI_CORE_PASTA_BIN", str(home / "nope"))
    monkeypatch.setenv("ZAI_CORE_NFT_BIN", str(home / "nope"))
    code = setup_cli.main(["setup", "--non-interactive", "--auth", "api-key",
                           "--api-key-file", str(_secret_file(home, KEY))])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 1
    assert "apt install bubblewrap" in out and "apt install passt" in out
    assert "apt install nftables" in out
    assert not claude_auth.config_dir().exists()


def test_setup_never_touches_claude_code_login_files(home, monkeypatch) -> None:
    login = home / "home" / ".claude" / ".credentials.json"
    login.parent.mkdir(parents=True)
    login.write_text("canary-login")
    login.chmod(0o000)  # any read attempt would raise
    try:
        assert _run(["--auth", "api-key", "--skip-archon-config",
                     "--api-key-file", str(_secret_file(home, KEY))]) == 0  # fmt: skip
    finally:
        login.chmod(0o600)
    assert login.read_text() == "canary-login"


def test_unknown_auth_in_config_fails_closed(home) -> None:
    config = claude_auth.config_dir()
    config.mkdir(parents=True)
    (config / "config.json").write_text('{"auth": "magic"}')
    from zai_core.sandbox.jail import PolicyError

    with pytest.raises(PolicyError, match="unknown auth"):
        claude_auth.relay_credential()


def _supervisor(folder: Path, mode: int = 0o755) -> Path:
    path = folder / "my supervisor"
    path.write_text("#!/bin/sh\n")
    path.chmod(mode)
    return path


def test_supervisor_flag_writes_supervisor_bin_as_an_absolute_path(
    home, monkeypatch, capsys
) -> None:
    supervisor = _supervisor(home)
    archon = home / "archon.yaml"
    monkeypatch.chdir(home)
    code = _run(
        ["--auth", "api-key", "--api-key-file", str(_secret_file(home, KEY)),
         "--archon-config", str(archon), "--yes", "--supervisor", supervisor.name]
    )  # fmt: skip
    assert code == 0, capsys.readouterr().err
    assert f'    supervisorBin: "{supervisor}"\n' in archon.read_text()
    assert "Set supervisorBin yourself" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [None, 0o644])
def test_a_supervisor_that_cannot_run_is_refused_before_anything_is_stored(
    home, capsys, mode
) -> None:
    supervisor = home / "absent" if mode is None else _supervisor(home, mode)
    code = _run(
        ["--auth", "api-key", "--api-key-file", str(_secret_file(home, KEY)),
         "--supervisor", str(supervisor)]
    )  # fmt: skip
    assert code == 2
    assert "--supervisor" in capsys.readouterr().err
    assert not claude_auth.config_dir().exists()


def test_without_a_supervisor_setup_says_how_one_becomes_trusted(home, capsys) -> None:
    code = _run(
        ["--auth", "api-key", "--api-key-file", str(_secret_file(home, KEY)),
         "--archon-config", str(home / "archon.yaml"), "--yes"]
    )  # fmt: skip
    assert code == 0
    out = capsys.readouterr().out
    assert "--supervisor" in out and "supervisorPaths" in out


def _linked_config(home, argv_target: str | None):
    """An Archon config that is a symlink into another folder (dotfiles)."""
    target = home / "dotfiles" / "archon.yaml"
    target.parent.mkdir()
    if argv_target is not None:
        target.write_text(argv_target)
        target.chmod(0o640)
    link = home / "archon" / "config.yaml"
    link.parent.mkdir()
    link.symlink_to(Path("..") / "dotfiles" / "archon.yaml")
    argv = [
        "--auth", "api-key",
        "--api-key-file", str(_secret_file(home, KEY)),
        "--archon-config", str(link),
        "--yes",
    ]  # fmt: skip
    return link, target, argv


def test_a_symlinked_archon_config_stays_a_link_and_its_target_changes(
    home, capsys
) -> None:
    original = "assistants:\n  agy:\n    model: m\n"
    link, target, argv = _linked_config(home, original)
    assert _run(argv) == 0
    assert link.is_symlink()
    assert "claude-cli:" in target.read_text() and _mode(target) == 0o640
    # The backup stays beside the link, not in the folder the target is in.
    backup = link.parent / "config.yaml.zai-core-setup.bak"
    assert backup.read_text() == original
    assert [p.name for p in target.parent.iterdir()] == ["archon.yaml"]
    assert str(target) in capsys.readouterr().out


def test_a_dangling_archon_config_link_creates_its_target(home) -> None:
    link, target, argv = _linked_config(home, None)
    assert _run(argv) == 0
    assert link.is_symlink()
    assert "claude-cli:" in target.read_text() and _mode(target) == 0o600


def test_a_looping_archon_config_link_is_refused_and_kept(home, capsys) -> None:
    link = home / "config.yaml"
    link.symlink_to("config.yaml")
    code = _run(
        [
            "--auth", "api-key",
            "--api-key-file", str(_secret_file(home, KEY)),
            "--archon-config", str(link),
            "--yes",
        ]
    )  # fmt: skip
    assert code == 2
    assert link.is_symlink()
    assert "link" in capsys.readouterr().err
