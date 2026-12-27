"""`zai-core setup`: one guided command from a fresh machine to a protected setup.

It checks the host can build the jail, stores the one model credential the jail
will use (mode 0600, under ``~/.config/zai-core``), writes the Archon plugin config
after showing the diff, and explains what the credential relay does.

It never reads Claude Code's own login (``~/.claude/.credentials.json``): the
only credentials it handles are the ones the user hands it (a prompt, a file) or
that ``claude setup-token`` prints for the user to paste.
"""

from __future__ import annotations

import argparse
import difflib
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from zai_core import claude_auth
from zai_core.sandbox.jail import _NFT_ENV, _PASTA_ENV

AUTH_CHOICES = (claude_auth.AUTH_API_KEY, claude_auth.AUTH_SETUP_TOKEN_RELAY)

SUBSCRIPTION_NOTICE = """\
Subscription mode (opt-in, not the default)

  A setup token is your Claude subscription login. In this mode zai-core's relay
  substitutes it into the requests of the jailed Claude Code CLI. Anthropic's
  Claude Code legal page says third-party developers may not "route requests
  through Free, Pro, Max, or Ultra plan credentials on behalf of their users"
  or "collect, store, or intermediate Claude.ai credentials", and it allows an
  end user to sign in to the unmodified Claude Code binary with their own
  subscription. Whether a local relay for your own token is on the allowed side
  is not settled with Anthropic. Consumer plans are for individual,
  non-commercial use and unattended batches may be rate-limited or enforced
  against. An API key has none of these questions and is the recommended path.
"""

EXPLANATION = """\
What the credential relay does

  Your real credential stays in a private file on this machine. When a step
  runs, zai-core starts a small relay on this machine's loopback address. The
  jailed CLI is pointed at it and holds only a random per-run secret that
  works nowhere else. The relay forwards the Anthropic API requests and adds
  the real credential; it refuses every other path, host and method.
  So a prompt-injected step cannot read or steal your credential.

  What it does not do: while a step runs it can still spend your quota through
  the relay, and it can still send anything it can read to public hosts.
"""


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""


def _which(name: str, env_name: str | None = None, extra: str = "") -> str | None:
    if env_name and (override := os.environ.get(env_name)):
        return override if Path(override).is_file() else None
    path = os.pathsep.join(filter(None, [os.environ.get("PATH", ""), extra]))
    return shutil.which(name, path=path)


def host_checks() -> list[Check]:
    """Can this host build the jail? Each failure carries a concrete fix."""
    checks = []
    bwrap = _which("bwrap")
    checks.append(
        Check(
            "bubblewrap",
            bwrap is not None,
            bwrap or "not found",
            "Debian/Ubuntu: sudo apt install bubblewrap",
        )
    )
    pasta = _which("pasta", _PASTA_ENV)
    checks.append(
        Check(
            "pasta",
            pasta is not None,
            pasta or "not found",
            f"Debian/Ubuntu: sudo apt install passt (or set {_PASTA_ENV})",
        )
    )
    nft = _which("nft", _NFT_ENV, "/usr/sbin:/sbin")
    checks.append(
        Check(
            "nft",
            nft is not None,
            nft or "not found",
            f"Debian/Ubuntu: sudo apt install nftables (or set {_NFT_ENV})",
        )
    )
    if bwrap is not None:
        checks.append(_userns_check(bwrap))
    return checks


def _userns_check(bwrap: str) -> Check:
    """Run a trivial bwrap: it fails when unprivileged user namespaces are blocked."""
    try:
        probe = subprocess.run(
            [
                bwrap,
                "--unshare-user",
                "--ro-bind",
                "/usr",
                "/usr",
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "/usr/bin/true",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Check("user namespaces", False, f"probe failed: {exc}")
    if probe.returncode == 0:
        return Check("user namespaces", True, "unprivileged bwrap works")
    restricted = _read("/proc/sys/kernel/apparmor_restrict_unprivileged_userns") == "1"
    fix = (
        "AppArmor restricts unprivileged user namespaces here (Ubuntu 24.04+). "
        "Install the bubblewrap profile (sudo apt install apparmor-profiles) or "
        "allow it for /usr/bin/bwrap with an AppArmor profile that grants 'userns,'."
        if restricted
        else "Enable them: sudo sysctl kernel.unprivileged_userns_clone=1 "
        "(and check user.max_user_namespaces is above 0)."
    )
    return Check("user namespaces", False, probe.stderr.strip()[:200], fix)


def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def write_private(path: Path, text: str) -> None:
    """Atomic 0600 write: the secret is never visible with looser permissions."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".zai-core-setup-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class SetupError(Exception):
    """A setup step cannot continue; the message is shown to the user."""


def _clean_secret(value: str, label: str) -> str:
    value = value.strip()
    if not value or len(value) > 4096 or any(c.isspace() for c in value):
        raise SetupError(f"{label} must be a single token on one line")
    if not value.isprintable():
        raise SetupError(f"{label} contains unprintable characters")
    return value


def _read_secret_file(path: Path, label: str) -> str:
    try:
        info = path.lstat()
    except OSError as exc:
        raise SetupError(f"{label} file is unavailable: {path}") from exc
    if path.is_symlink() or not path.is_file():
        raise SetupError(f"{label} file must be a regular, non-symlink file: {path}")
    if info.st_mode & 0o077:
        raise SetupError(f"{label} file is readable by others; chmod 600 {path}")
    return _clean_secret(path.read_text(encoding="utf-8"), label)


SUPERVISOR_NOTE = """\
No supervisor is configured yet, so the plugin refuses jailed nodes. Set
supervisorBin to your own supervisor executable, the one that gives the jail its
broker: run `zai-core setup --supervisor PATH`, or add the key by hand.
The plugin runs only a supervisor this config trusts: the supervisorBin file, or
an executable below a supervisorPaths folder. supervisor_bin on a node does not
grant that trust. `zai-core-sandbox` alone has no broker and refuses every run.
See docs/jailed-node.md."""


def archon_snippet(
    auth: str,
    key_path: Path | None,
    token_path: Path | None,
    supervisor: Path | None = None,
) -> str:
    lines = ["  claude-cli:"]
    if auth == claude_auth.AUTH_API_KEY:
        lines += ["    auth: api-key", f"    apiKeyPath: {key_path}"]
    else:
        lines += ["    auth: subscription-relay", f"    oauthTokenPath: {token_path}"]
    if supervisor is not None:
        # A JSON string is a YAML string, whatever the path contains.
        lines.append(f"    supervisorBin: {json.dumps(str(supervisor))}")
    return "\n".join(lines) + "\n"


def _supervisor_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser().absolute()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise SetupError(f"--supervisor must be an executable file: {path}")
    return path


def patch_archon_config(existing: str | None, snippet: str) -> str | None:
    """Add the claude-cli block to Archon's config; None when it needs a human.

    Conservative on purpose: no YAML round trip (it would drop comments). The
    block is inserted with the indentation the file already uses, so no other
    key moves. If an ``assistants.claude-cli`` entry exists it is left alone, and
    so is a file whose layout this cannot be sure of.
    """
    if existing is None:
        return "assistants:\n" + snippet
    lines = existing.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.startswith("assistants:")]
    if not starts:
        tail = "" if existing.endswith("\n") or not existing else "\n"
        return existing + tail + "assistants:\n" + snippet
    index = starts[0]
    if len(starts) > 1 or lines[index].rstrip() != "assistants:":
        return None  # duplicate, flow style or trailing content: do not guess
    width = None
    for line in lines[index + 1 :]:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if line[indent] == "\t":
            return None
        if indent == 0:
            if text.startswith("-") and width is None:
                return None  # a list, not a mapping
            break
        if width is None:
            width = indent
        if indent < width:
            return None
        if indent == width:
            key = text.partition(":")[0].strip().strip("\"'")
            if key == "claude-cli" or text.startswith(("-", "{", "<<")):
                return None
    width = width or 2
    block = "".join(
        " " * (width * ((len(line) - len(line.lstrip(" "))) // 2)) + line.lstrip(" ")
        for line in snippet.splitlines(keepends=True)
    )
    newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
    head = lines[index].rstrip("\r\n") + newline
    return "".join(
        [*lines[:index], head, block.replace("\n", newline), *lines[index + 1 :]]
    )


class Prompter:
    """All user interaction, so tests and non-interactive runs never block."""

    def __init__(self, interactive: bool, assume_yes: bool) -> None:
        self.interactive = interactive
        self.assume_yes = assume_yes

    def say(self, text: str = "") -> None:
        print(text)

    def confirm(self, question: str, default: bool = False) -> bool:
        if self.assume_yes:
            return True
        if not self.interactive:
            return default
        answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not answer else answer in {"y", "yes"}

    def choose(self, question: str, options: Sequence[str]) -> int:
        self.say(question)
        for number, option in enumerate(options, 1):
            self.say(f"  {number}) {option}")
        while True:
            answer = input("> ").strip()
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
            self.say(f"Enter 1 to {len(options)}.")

    def secret(self, question: str) -> str:
        return getpass.getpass(question)


def run_setup(args: argparse.Namespace, ui: Prompter) -> int:
    ui.say("zai-core setup\n")
    supervisor = _supervisor_path(args.supervisor)
    # 1. host checks
    if args.skip_host_checks:
        ui.say("Host checks skipped (--skip-host-checks).")
    else:
        ui.say("Checking this machine can build the jail:")
        checks = host_checks()
        for check in checks:
            ui.say(f"  [{'ok' if check.ok else 'FAIL'}] {check.name}: {check.detail}")
            if not check.ok and check.fix:
                ui.say(f"         fix: {check.fix}")
        if not all(check.ok for check in checks):
            ui.say("\nFix the failures above and run `zai-core setup` again.")
            return 1
    ui.say("")

    # 2. which credential
    if hint := claude_auth.legacy_config_hint():
        ui.say(hint + "\n")
    auth = args.auth
    if auth is None:
        if not ui.interactive:
            raise SetupError("--auth is required with --non-interactive")
        ui.say(
            "Which credential should jailed steps use?\n"
            "  API key (recommended): billed per token to your Anthropic Console\n"
            "  account. The jail never holds it. No terms questions."
        )
        ui.say(
            "  Claude subscription (setup token, opt-in): uses your plan's limits,\n"
            "  but relaying it is not settled with Anthropic's terms."
        )
        auth = AUTH_CHOICES[
            ui.choose("Choose:", ["API key (recommended)", "Claude subscription"])
        ]
    if auth == claude_auth.AUTH_SETUP_TOKEN_RELAY:
        ui.say("\n" + SUBSCRIPTION_NOTICE)
        if args.accept_subscription_terms:
            ui.say("Notice accepted with --accept-subscription-terms.")
        elif ui.interactive:
            if input("Type 'yes' to use subscription mode anyway: ").strip() != "yes":
                ui.say("Not enabled. Run `zai-core setup` again and pick the API key.")
                return 1
        else:
            raise SetupError(
                "subscription mode needs --accept-subscription-terms (read the notice)"
            )

    config = claude_auth.config_dir()
    key_path = config / claude_auth.API_KEY_FILE_NAME
    token_path = config / claude_auth.SETUP_TOKEN_FILE_NAME
    if auth == claude_auth.AUTH_API_KEY:
        secret = _get_api_key(args, ui)
        target = key_path
    else:
        secret = _get_setup_token(args, ui)
        target = token_path
    if target.exists() and not ui.confirm(f"Replace the existing {target}?", True):
        ui.say("Kept the existing credential file.")
    else:
        write_private(target, secret + "\n")
        ui.say(f"Stored the credential in {target} (mode 600).")
    del secret
    write_private(
        config / claude_auth.CONFIG_FILE_NAME,
        json.dumps({"version": 1, "auth": auth}) + "\n",
    )

    # 3. Archon plugin config
    _archon_config(args, ui, auth, key_path, token_path, supervisor)

    # 4. summary
    ui.say("\n" + EXPLANATION)
    ui.say("Where things are")
    ui.say(f"  credential:  {target}")
    ui.say(f"  selection:   {config / claude_auth.CONFIG_FILE_NAME} (auth: {auth})")
    ui.say("  Jailed steps get ANTHROPIC_BASE_URL and a per-run secret, nothing else.")
    ui.say("\nTo rotate or switch: run `zai-core setup` again.")
    ui.say("Files in this folder never select a mode on their own; config.json does.")
    return 0


def _get_api_key(args: argparse.Namespace, ui: Prompter) -> str:
    if args.api_key_file:
        return _read_secret_file(Path(args.api_key_file).expanduser(), "API key")
    if not ui.interactive:
        raise SetupError("--api-key-file is required with --non-interactive")
    return _clean_secret(
        ui.secret("Paste your Anthropic API key (input is hidden): "), "API key"
    )


def _get_setup_token(args: argparse.Namespace, ui: Prompter) -> str:
    if args.setup_token_file:
        return _read_secret_file(
            Path(args.setup_token_file).expanduser(), "setup token"
        )
    if not ui.interactive:
        raise SetupError("--setup-token-file is required with --non-interactive")
    claude = shutil.which("claude")
    if claude is None:
        raise SetupError("`claude` is not on PATH; install Claude Code first")
    ui.say("Running `claude setup-token`; complete the sign-in in your browser.")
    ui.say("It prints a token. Paste it below.")
    # The user's terminal is inherited: the CLI's own sign-in flow is untouched
    # and zai-core never sees its output or Claude Code's own stored login.
    subprocess.run([claude, "setup-token"], check=False)
    return _clean_secret(
        ui.secret("Paste the setup token (input is hidden): "), "setup token"
    )


def _archon_config(
    args: argparse.Namespace,
    ui: Prompter,
    auth: str,
    key_path: Path,
    token_path: Path,
    supervisor: Path | None,
) -> None:
    if args.skip_archon_config:
        return
    path = Path(
        args.archon_config
        or Path(os.environ.get("ARCHON_HOME") or "~/.archon").expanduser()
        / "config.yaml"
    ).expanduser()
    # Replacing a symlink would turn it into a regular file and leave the file
    # it names (a dotfiles repository, say) unchanged. Write the target.
    destination = Path(os.path.realpath(path))
    if destination.is_symlink():
        raise SetupError(f"cannot follow the link {path}: it loops")
    snippet = archon_snippet(auth, key_path, token_path, supervisor)
    try:
        # newline="" keeps CRLF files as they are.
        existing = None
        if path.exists():
            with path.open(encoding="utf-8", newline="") as handle:
                existing = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise SetupError(f"cannot read {path}: {exc}") from exc
    updated = patch_archon_config(existing, snippet)
    ui.say(f"\nArchon plugin config ({path}):")
    if path.is_symlink():
        ui.say(f"  A link: the change goes to {destination}")
    if updated is None:
        ui.say(
            "  Not edited: assistants.claude-cli exists already, or the layout is "
            "one setup\n  will not change. Set these keys under assistants yourself:"
        )
        ui.say(snippet)
        _say_supervisor_note(ui, supervisor)
        return
    diff = difflib.unified_diff(
        (existing or "").splitlines(keepends=True),
        updated.splitlines(keepends=True),
        fromfile=str(path),
        tofile=f"{path} (proposed)",
    )
    ui.say("".join(diff) or snippet)
    if not ui.confirm("Write this change?", False):
        ui.say("Config not changed. Add the snippet above when you are ready.")
        _say_supervisor_note(ui, supervisor)
        return
    mode = path.stat().st_mode & 0o777 if existing is not None else 0o600
    if existing is not None:
        backup = path.with_name(path.name + ".zai-core-setup.bak")
        # Never more readable than the original: it can hold secrets.
        write_private(backup, existing)
        os.chmod(backup, mode)
        ui.say(f"Backed up the previous file to {backup}")
    write_private(destination, updated)
    os.chmod(destination, mode)
    ui.say("Wrote the plugin config.")
    _say_supervisor_note(ui, supervisor)


def _say_supervisor_note(ui: Prompter, supervisor: Path | None) -> None:
    if supervisor is None:
        ui.say(SUPERVISOR_NOTE)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="zai-core")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser(
        "setup", help="guided setup: host checks, credential, plugin config"
    )
    setup.add_argument("--non-interactive", action="store_true")
    setup.add_argument("--yes", action="store_true", help="answer yes to prompts")
    setup.add_argument("--auth", choices=AUTH_CHOICES)
    setup.add_argument("--api-key-file", help="read the API key from this 0600 file")
    setup.add_argument(
        "--setup-token-file", help="read the setup token from this 0600 file"
    )
    setup.add_argument(
        "--accept-subscription-terms",
        action="store_true",
        help="acknowledge the subscription-mode notice (required non-interactively)",
    )
    setup.add_argument("--archon-config", help="Archon config.yaml (default ~/.archon)")
    setup.add_argument(
        "--supervisor",
        metavar="PATH",
        help="your supervisor executable; written as supervisorBin, which trusts it",
    )
    setup.add_argument("--skip-archon-config", action="store_true")
    setup.add_argument("--skip-host-checks", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ui = Prompter(
        interactive=not args.non_interactive and sys.stdin.isatty(),
        assume_yes=args.yes,
    )
    if not args.non_interactive and not sys.stdin.isatty():
        print("zai-core setup needs a terminal; use --non-interactive in scripts.")
        return 2
    try:
        return run_setup(args, ui)
    except SetupError as exc:
        print(f"zai-core setup: {exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nzai-core setup: cancelled", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
