"""Where the host keeps the Claude Code token that jailed sessions use.

A jailed `claude` gets a long-lived token from `claude setup-token`, passed as
CLAUDE_CODE_OAUTH_TOKEN. It never gets a copy of the host's own login: that
login refreshes and rotates its refresh token, so a jailed copy could log the
host session out.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from pathlib import Path

from zai_core.sandbox.jail import PolicyError
from zai_core.sandbox.relay import KIND_API_KEY, KIND_SETUP_TOKEN, CredentialSpec

TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
# Archon deletes every CLAUDE_CODE_* variable except auth ones before it runs
# nodes (strip-cwd-env.ts), so the file setting has its own prefix; the
# CLAUDE_CODE_ spelling is still read for direct use.
TOKEN_FILE_ENV = "CLAUDE_OAUTH_TOKEN_FILE"
LEGACY_TOKEN_FILE_ENV = "CLAUDE_CODE_OAUTH_TOKEN_FILE"
DEFAULT_TOKEN_FILE = Path("~/.config/claude/oauth-token")
SETUP_HINT = (
    "Run `claude setup-token` and save the token on one line in "
    f"{DEFAULT_TOKEN_FILE} (chmod 600), or set {TOKEN_ENV}."
)


# `zai-core setup` stores relayed credentials here. A credential in this directory
# never enters a jail: the host-side relay (zai_core.sandbox.relay) injects it.
CONFIG_DIR_ENV = "ZAI_CORE_CONFIG_DIR"
DEFAULT_CONFIG_DIR = Path("~/.config/zai-core")
# Where versions before 0.8 kept it. Never read: only named in messages, so that
# the operator can move it. Credential files are never moved or copied.
LEGACY_CONFIG_DIR = Path("~/.config/zanco")
API_KEY_FILE_NAME = "anthropic-api-key"
SETUP_TOKEN_FILE_NAME = "claude-setup-token"
CONFIG_FILE_NAME = "config.json"
# Values of "auth" in config.json.
AUTH_API_KEY = "api-key"
# Opt-in. Relaying a subscription token is not settled against Anthropic's
# terms; see SECURITY.md.
AUTH_SETUP_TOKEN_RELAY = "claude-setup-token"


def config_dir() -> Path:
    configured = os.environ.get(CONFIG_DIR_ENV)
    if configured:
        return Path(configured).expanduser()
    return DEFAULT_CONFIG_DIR.expanduser()


def legacy_config_hint() -> str | None:
    """What to move, when the pre-0.8 config folder holds what the new one lacks."""
    if os.environ.get(CONFIG_DIR_ENV):
        return None
    new, old = DEFAULT_CONFIG_DIR.expanduser(), LEGACY_CONFIG_DIR.expanduser()
    if not old.exists():
        return None
    change = f"change the paths under {old} in your Archon config."
    if not new.exists():
        return (
            f"zai-core no longer reads {old}. Move it with "
            f"`mv {shlex.quote(str(old))} {shlex.quote(str(new))}` and {change}"
        )
    if (old / CONFIG_FILE_NAME).exists() and not (new / CONFIG_FILE_NAME).exists():
        return (
            f"zai-core no longer reads {old}, and {new} has no {CONFIG_FILE_NAME}. "
            f"Move the files of the old folder there and {change} If you no "
            f"longer want them, delete {old / CONFIG_FILE_NAME}."
        )
    return None


def relay_credential() -> CredentialSpec | None:
    """The credential `zai-core setup` chose for relaying, or None for pass-through.

    A `config.json` that is only in the pre-0.8 folder raises `PolicyError`.

    None, only when there is no config.json, keeps the original behaviour (the
    setup token enters the jail), which is unprotected. A file that cannot be
    read or names no `auth` raises `PolicyError`. The selection is explicit: files
    in the config directory alone select nothing, so choosing the subscription
    relay is never implicit.
    """
    path = config_dir() / CONFIG_FILE_NAME
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError as exc:
        if not path.is_symlink():
            hint = legacy_config_hint()
            if hint and (LEGACY_CONFIG_DIR.expanduser() / CONFIG_FILE_NAME).exists():
                # Returning None would pass the real token into the jail.
                raise PolicyError(hint) from exc
            return None
        raise PolicyError(f"{path} is a broken link; run `zai-core setup`") from exc
    except (OSError, ValueError) as exc:
        # Never "no relay": that would pass the real credential into the jail.
        raise PolicyError(
            f"cannot read {path}: {exc}; fix it or run `zai-core setup`"
        ) from exc
    auth = raw.get("auth") if isinstance(raw, dict) else None
    if auth == AUTH_API_KEY:
        return CredentialSpec(KIND_API_KEY, config_dir() / API_KEY_FILE_NAME)
    if auth == AUTH_SETUP_TOKEN_RELAY:
        return CredentialSpec(KIND_SETUP_TOKEN, config_dir() / SETUP_TOKEN_FILE_NAME)
    if auth is None:
        raise PolicyError(f'{path} has no "auth" key; run `zai-core setup`')
    raise PolicyError(f"unknown auth {auth!r} in {path}")


def token_file() -> Path:
    return Path(
        os.environ.get(TOKEN_FILE_ENV)
        or os.environ.get(LEGACY_TOKEN_FILE_ENV)
        or DEFAULT_TOKEN_FILE
    ).expanduser()


def claude_oauth_token() -> str | None:
    """Return the setup token from the environment or the private token file."""
    if value := os.environ.get(TOKEN_ENV, "").strip():
        return value
    path = token_file()
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            # A token readable by other users is refused, not silently used.
            return None
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None
